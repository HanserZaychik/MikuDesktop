"""纯 ctypes Windows WASAPI Loopback「边听边学」系统音频采集器、静音裁切与明文音频校验（零 numpy）。

合规与安全边界：
- 绝不接触、扫描或尝试解密 QQ 音乐 / 网易云 / 酷狗等平台加密音频文件（.qmc* / .mgg / .mflac / .ncm / .kgm 等）；
- 仅支持系统播放实时回环采集（流式写入私有临时 WAV，绝不长驻内存）与用户主动选择的普通无加密音频；
- 单次采集硬上限 360 秒（6 分钟），支持随时提前结束（如 30–60 秒副歌）与取消后立即释放 COM 并删除临时文件。
"""
from __future__ import annotations

from array import array
from collections.abc import Callable
import ctypes
from ctypes import wintypes
import math
import os
from pathlib import Path
import re
import sys
import threading
import time
import uuid
import wave

import audio_beat_meter as _abm
from miku_core.runtime_log import log_exception_throttled
from miku_core.win_com_utils import (
    CLSCTX_ALL,
    GUID,
    S_OK,
    com_method,
    com_mta_scope,
    com_release,
)


MAX_CAPTURE_SECONDS = 360.0
DEFAULT_SILENCE_THRESHOLD_RMS = 0.008
DEFAULT_SILENCE_PAD_SEC = 0.25

SUPPORTED_PLAIN_AUDIO_EXTS = frozenset({".wav", ".mp3", ".m4a", ".flac", ".ogg"})
ENCRYPTED_AUDIO_EXTS = frozenset({
    ".qmc",
    ".qmc0",
    ".qmc2",
    ".qmc3",
    ".qmc4",
    ".qmc6",
    ".qmc8",
    ".qmcflac",
    ".qmcogg",
    ".mgg",
    ".mgg0",
    ".mgg1",
    ".mggl",
    ".mflac",
    ".mflac0",
    ".mmp4",
    ".ncm",
    ".kgm",
    ".kgma",
    ".vpr",
    ".kwm",
    ".tm0",
    ".tm2",
    ".tm3",
    ".tm6",
    ".bkcflac",
    ".bkcmp3",
    ".bkcwav",
})
_ENCRYPTED_EXT_PREFIXES = (".qmc", ".mgg", ".mflac", ".kgm", ".bkc")
_ENCRYPTED_AUDIO_MAGICS = (
    b"CTENFDAM",  # 网易云 .ncm
    b"KGM",
    b"VPR",
    b"yeelion-kuwo",  # 酷我 .kwm
    b"\x7c\xd5\x32\xeb\x86\x02\x7f\x4b",  # 酷狗 .kgm
    b"\x05\x28\xbc\x96\xe9\xe4\x5a\x43",  # 酷狗 .vpr
)
_WINDOWS_RESERVED_DEVICE_RE = re.compile(r"(?i)^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\.|$)")

ENCRYPTED_AUDIO_MESSAGE = "不支持加密音频文件，请使用边听边学录制或导入普通无加密音频"
UNSUPPORTED_AUDIO_MESSAGE = "仅支持普通无加密音频格式（.wav / .mp3 / .m4a / .flac / .ogg）"
UNC_OR_DEVICE_PATH_MESSAGE = "出于安全限制，不支持网络共享路径（UNC）或系统设备路径音频"

_CAPTURE_POLL_SEC = 0.015
_WINDOW_SEC = 0.025
_MAX_SAMPLES_PER_WINDOW = 128


def _is_unc_or_device_path(raw: str) -> bool:
    """拦截 UNC 网络路径（\\\\ / //）、设备路径（\\\\?\\ / \\\\.\\）及 Windows 保留设备名。"""
    text = str(raw or "").strip()
    if not text or "\x00" in text:
        return True
    if text.startswith(("\\\\", "//")):
        return True
    for seg in re.split(r"[\\/]+", text):
        if seg and _WINDOWS_RESERVED_DEVICE_RE.match(seg):
            return True
    return False


def _is_encrypted_suffix(ext: str) -> bool:
    low = ext.strip().lower()
    return low in ENCRYPTED_AUDIO_EXTS or any(low.startswith(prefix) for prefix in _ENCRYPTED_EXT_PREFIXES)


def is_supported_plain_audio(path: str | os.PathLike[str] | None) -> tuple[bool, str]:
    """校验路径后缀与文件头魔数为受支持的普通无加密音频；严拒 UNC/设备路径与加密音频。"""
    if path is None:
        return False, UNSUPPORTED_AUDIO_MESSAGE
    raw = str(path).strip()
    if not raw:
        return False, UNSUPPORTED_AUDIO_MESSAGE
    if _is_unc_or_device_path(raw):
        return False, UNC_OR_DEVICE_PATH_MESSAGE
    p = Path(raw)
    # 扫描全部多后缀，拦截 song.qmc0.mp3 等伪装多后缀
    suffixes = [s.strip().lower() for s in p.suffixes]
    if any(_is_encrypted_suffix(s) for s in suffixes):
        return False, ENCRYPTED_AUDIO_MESSAGE
    ext = p.suffix.strip().lower()
    if not ext or ext not in SUPPORTED_PLAIN_AUDIO_EXTS:
        return False, UNSUPPORTED_AUDIO_MESSAGE
    # 文件实际存在时读取前 16 字节拦截已知加密魔数（不误杀单测写入的普通占位文件）
    try:
        if p.is_file():
            with p.open("rb") as fp:
                head = fp.read(16)
            if any(head.startswith(magic) for magic in _ENCRYPTED_AUDIO_MAGICS):
                return False, ENCRYPTED_AUDIO_MESSAGE
    except OSError:
        pass
    return True, ""


def _pcm_chunk_rms(raw_bytes: bytes, sampwidth: int, channels: int) -> float:
    """计算单个 PCM 分片的归一化 RMS（[0.0, 1.0]，零 numpy）。"""
    if not raw_bytes or sampwidth not in (1, 2, 4) or channels <= 0:
        return 0.0
    usable = len(raw_bytes) - (len(raw_bytes) % (sampwidth * channels))
    if usable <= 0:
        return 0.0
    view = memoryview(raw_bytes)[:usable]
    if sampwidth == 2:
        arr = array("h")
        arr.frombytes(view)
        if sys.byteorder != "little":
            arr.byteswap()
        scale = 1.0 / 32768.0
        bias = 0
    elif sampwidth == 1:
        arr = array("B")
        arr.frombytes(view)
        scale = 1.0 / 128.0
        bias = 128
    else:
        arr = array("i")
        arr.frombytes(view)
        if sys.byteorder != "little":
            arr.byteswap()
        scale = 1.0 / 2147483648.0
        bias = 0

    n = len(arr)
    if n <= 0:
        return 0.0
    stride = max(1, n // _MAX_SAMPLES_PER_WINDOW)
    if channels > 1 and stride > 1 and (stride % channels) == 0:
        stride -= 1
    sampled = arr[::stride]
    count = len(sampled)
    if count <= 0:
        return 0.0
    acc = 0.0
    if bias == 0:
        for val in sampled:
            acc += val * val
    else:
        for val in sampled:
            c = val - bias
            acc += c * c
    rms = math.sqrt(acc / float(count)) * scale
    return 1.0 if rms > 1.0 else rms


def _float32_bytes_to_int16_and_rms(raw_bytes: bytes, channels: int) -> tuple[bytes, float]:
    """将 WASAPI IEEE float32 PCM 块流式转为 16-bit LE PCM 并同步估算响度 RMS。"""
    usable = len(raw_bytes) - (len(raw_bytes) % 4)
    if usable <= 0:
        return b"", 0.0
    farr = array("f")
    farr.frombytes(memoryview(raw_bytes)[:usable])
    if sys.byteorder != "little":
        farr.byteswap()

    out = array("h")
    append = out.append
    n = len(farr)
    stride = max(1, n // _MAX_SAMPLES_PER_WINDOW)
    if channels > 1 and stride > 1 and (stride % channels) == 0:
        stride -= 1

    acc = 0.0
    acc_count = 0
    for idx, sample in enumerate(farr):
        if not math.isfinite(sample):
            sample = 0.0
        elif sample > 1.0:
            sample = 1.0
        elif sample < -1.0:
            sample = -1.0
        if (idx % stride) == 0:
            acc += sample * sample
            acc_count += 1
        ival = int(round(sample * 32767.0))
        if ival > 32767:
            ival = 32767
        elif ival < -32768:
            ival = -32768
        append(ival)

    if sys.byteorder != "little":
        out.byteswap()
    rms = math.sqrt(acc / float(acc_count)) if acc_count > 0 else 0.0
    return out.tobytes(), (1.0 if rms > 1.0 else rms)


def trim_wav_silence(
    src_path: str | os.PathLike[str],
    dst_path: str | os.PathLike[str],
    *,
    threshold_rms: float = DEFAULT_SILENCE_THRESHOLD_RMS,
    pad_sec: float = DEFAULT_SILENCE_PAD_SEC,
) -> tuple[bool, float, str]:
    """纯标准库流式裁切 WAV 头尾静音并保留柔和过渡；全静音或非法文件安全返回错误提示。"""
    src = Path(src_path)
    dst = Path(dst_path)
    if not src.is_file():
        return False, 0.0, "找不到待处理的录音文件"

    try:
        thr = max(0.0, float(threshold_rms))
    except (TypeError, ValueError):
        thr = DEFAULT_SILENCE_THRESHOLD_RMS
    try:
        pad = max(0.0, float(pad_sec))
    except (TypeError, ValueError):
        pad = DEFAULT_SILENCE_PAD_SEC

    try:
        with wave.open(str(src), "rb") as wf:
            if wf.getcomptype() != "NONE":
                return False, 0.0, "暂不支持压缩编码的 WAV 文件"
            channels = int(wf.getnchannels())
            sampwidth = int(wf.getsampwidth())
            sample_rate = int(wf.getframerate())
            total_frames = int(wf.getnframes())
            if channels <= 0 or sample_rate <= 0 or total_frames <= 0 or sampwidth not in (1, 2, 4):
                return False, 0.0, "录音文件格式无效或内容为空"

            win_frames = max(1, int(round(sample_rate * _WINDOW_SEC)))
            first_active: int | None = None
            last_active_end: int = 0
            frame_pos = 0

            while frame_pos < total_frames:
                to_read = min(win_frames, total_frames - frame_pos)
                chunk = wf.readframes(to_read)
                if not chunk:
                    break
                actual_frames = len(chunk) // (channels * sampwidth)
                if actual_frames <= 0:
                    break
                rms = _pcm_chunk_rms(chunk, sampwidth, channels)
                if rms >= thr:
                    if first_active is None:
                        first_active = frame_pos
                    last_active_end = frame_pos + actual_frames
                frame_pos += actual_frames

            if first_active is None or last_active_end <= first_active:
                return False, 0.0, "未检测到有效声音（内容几乎全为静音），请确认音乐正在播放且未静音"

            pad_frames = int(round(pad * sample_rate))
            start_frame = max(0, first_active - pad_frames)
            end_frame = min(total_frames, last_active_end + pad_frames)
            keep_frames = max(1, end_frame - start_frame)

            # 流式切片写出（若 src == dst 则先写同目录临时文件后原子替换）
            same_file = False
            try:
                same_file = src.resolve() == dst.resolve()
            except OSError:
                same_file = str(src) == str(dst)

            dst.parent.mkdir(parents=True, exist_ok=True)
            out_target = (
                dst.parent / f".{dst.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
                if same_file
                else dst
            )

            wf.setpos(start_frame)
            written_ok = False
            try:
                with wave.open(str(out_target), "wb") as out_wf:
                    out_wf.setnchannels(channels)
                    out_wf.setsampwidth(sampwidth)
                    out_wf.setframerate(sample_rate)
                    remaining = keep_frames
                    copy_block = 65536
                    while remaining > 0:
                        batch = min(copy_block, remaining)
                        data = wf.readframes(batch)
                        if not data:
                            break
                        out_wf.writeframes(data)
                        got = len(data) // (channels * sampwidth)
                        if got <= 0:
                            break
                        remaining -= got
                written_ok = True
            finally:
                if same_file and not written_ok:
                    try:
                        out_target.unlink(missing_ok=True)
                    except OSError:
                        pass

        if same_file:
            out_target.replace(dst)

        duration = keep_frames / float(sample_rate)
        return True, round(duration, 3), ""
    except (wave.Error, OSError, EOFError, ValueError) as exc:
        return False, 0.0, f"处理录音静音裁切失败：{exc}"


def cleanup_capture_tmp(capture_dir: str | os.PathLike[str]) -> int:
    """清理私有临时采集目录中的遗留临时 WAV 文件，返回删除数量。"""
    folder = Path(capture_dir)
    if not folder.is_dir():
        return 0
    removed = 0
    for item in folder.iterdir():
        if not item.is_file():
            continue
        if item.suffix.lower() in (".wav", ".tmp"):
            try:
                item.unlink(missing_ok=True)
                removed += 1
            except OSError:
                pass
    return removed


class WasapiLoopbackRecorder:
    """纯 ctypes Windows WASAPI Loopback「边听边学」流式录音器。

    - 边采边以标准 16-bit PCM WAV 写入本地私有临时目录 ``data/sing_capture_tmp/``，不占用高内存；
    - 支持单次最长 6 分钟自动封口、副歌随时提前停止、取消后立即释放 COM 并彻底删掉临时文件；
    - 非 Windows 或设备异常时优雅降级返回明确可读提示，绝不崩溃。
    """

    def __init__(
        self,
        capture_dir: str | os.PathLike[str] | None = None,
        *,
        max_seconds: float = MAX_CAPTURE_SECONDS,
    ):
        self._capture_dir = Path(capture_dir) if capture_dir is not None else Path("data") / "sing_capture_tmp"
        self._default_max_seconds = max(5.0, min(MAX_CAPTURE_SECONDS, float(max_seconds or MAX_CAPTURE_SECONDS)))
        self._lock = threading.Lock()
        self._stop_event: threading.Event | None = None
        self._cancel_event: threading.Event | None = None
        self._thread: threading.Thread | None = None
        self._recording = False
        self._cancelled = False
        self._auto_stopped = False
        self._started_at = 0.0
        self._max_seconds = self._default_max_seconds
        self._current_level = 0.0
        self._output_path: Path | None = None
        self._frames_written = 0
        self._sample_rate = 48000
        self._last_error = ""
        self._on_auto_stopped: Callable[[], None] | None = None

    @property
    def is_recording(self) -> bool:
        with self._lock:
            return bool(self._recording and self._thread is not None and self._thread.is_alive())

    @property
    def elapsed_seconds(self) -> float:
        with self._lock:
            if not self._recording:
                if self._frames_written > 0 and self._sample_rate > 0:
                    return self._frames_written / float(self._sample_rate)
                return 0.0
            return min(self._max_seconds, max(0.0, time.monotonic() - self._started_at))

    @property
    def max_seconds(self) -> float:
        with self._lock:
            return float(self._max_seconds)

    @property
    def current_level(self) -> float:
        with self._lock:
            return float(self._current_level)

    @property
    def last_error(self) -> str:
        with self._lock:
            return str(self._last_error)

    @property
    def output_path(self) -> Path | None:
        with self._lock:
            return self._output_path

    @property
    def auto_stopped(self) -> bool:
        with self._lock:
            return bool(self._auto_stopped)

    def start(
        self,
        output_dir: str | os.PathLike[str] | None = None,
        *,
        max_seconds: float | None = None,
        on_auto_stopped: Callable[[], None] | None = None,
    ) -> tuple[bool, str]:
        """启动系统扬声器 WASAPI Loopback 实时采集。"""
        if os.name != "nt" or _abm._ole32 is None:
            msg = "当前环境不支持 Windows WASAPI 边听边学采集，请直接导入普通无加密音频"
            with self._lock:
                self._last_error = msg
            return False, msg

        target_dir = Path(output_dir) if output_dir is not None else self._capture_dir
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            msg = f"无法创建临时录音目录：{exc}"
            with self._lock:
                self._last_error = msg
            return False, msg

        limit = self._default_max_seconds if max_seconds is None else max(5.0, min(MAX_CAPTURE_SECONDS, float(max_seconds)))
        wav_path = target_dir / f"sing_capture_{int(time.time())}_{uuid.uuid4().hex[:8]}.wav"

        with self._lock:
            if self._recording and self._thread is not None and self._thread.is_alive():
                return False, "当前正在录制中，请先结束或取消本次录制"
            stop_ev = threading.Event()
            cancel_ev = threading.Event()
            ready_ev = threading.Event()
            init_state = {"ok": False, "error": "初始化系统回环采集失败，请检查默认播放设备"}
            self._stop_event = stop_ev
            self._cancel_event = cancel_ev
            self._recording = True
            self._cancelled = False
            self._auto_stopped = False
            self._started_at = time.monotonic()
            self._max_seconds = limit
            self._current_level = 0.0
            self._output_path = wav_path
            self._frames_written = 0
            self._last_error = ""
            self._on_auto_stopped = on_auto_stopped
            thread = threading.Thread(
                target=self._capture_loop,
                args=(stop_ev, ready_ev, init_state, wav_path, limit, cancel_ev),
                name="MikuSingCoverCapture",
                daemon=True,
            )
            self._thread = thread

        try:
            thread.start()
        except Exception as exc:
            with self._lock:
                if self._stop_event is stop_ev:
                    self._recording = False
                    self._stop_event = None
                    self._cancel_event = None
                    self._thread = None
                    self._output_path = None
                self._last_error = f"启动边听边学采集线程失败：{exc}"
            self._safe_unlink(wav_path)
            return False, self._last_error

        ready_ev.wait(timeout=2.0)
        if not init_state["ok"]:
            stop_ev.set()
            cancel_ev.set()
            thread.join(timeout=1.0)
            self._safe_unlink(wav_path)
            err = str(init_state.get("error") or "无法启动系统播放回环采集，请检查音频输出设备")
            with self._lock:
                if self._stop_event is stop_ev:
                    self._recording = False
                    self._stop_event = None
                    self._cancel_event = None
                    self._thread = None
                    self._output_path = None
                self._last_error = err
            return False, err

        return True, ""

    def stop(
        self,
        *,
        trim_silence: bool = True,
        threshold_rms: float = DEFAULT_SILENCE_THRESHOLD_RMS,
        pad_sec: float = DEFAULT_SILENCE_PAD_SEC,
    ) -> tuple[bool, Path | None, float, str]:
        """停止录制并封口 WAV，默认自动裁切头尾静音；失败时清理临时文件并返回可读错误。"""
        with self._lock:
            stop_ev = self._stop_event
            thread = self._thread
            wav_path = self._output_path
            self._stop_event = None
            self._cancel_event = None
            self._thread = None
            self._recording = False
            self._current_level = 0.0
            self._on_auto_stopped = None

        if stop_ev is not None:
            stop_ev.set()
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)

        if wav_path is None or not wav_path.is_file():
            err = self.last_error or "未找到录音文件，请先开始边听边学录制"
            return False, None, 0.0, err

        with self._lock:
            frames = self._frames_written
            sr = self._sample_rate
            loop_err = self._last_error

        if frames <= 0 or sr <= 0:
            self._safe_unlink(wav_path)
            with self._lock:
                self._output_path = None
            return False, None, 0.0, loop_err or "未采集到系统播放音频，请确认歌曲正在播放且未静音"

        if trim_silence:
            ok, dur, trim_err = trim_wav_silence(
                wav_path,
                wav_path,
                threshold_rms=threshold_rms,
                pad_sec=pad_sec,
            )
            if not ok:
                self._safe_unlink(wav_path)
                with self._lock:
                    self._output_path = None
                    self._last_error = trim_err
                return False, None, 0.0, trim_err
            return True, wav_path, dur, ""

        return True, wav_path, round(frames / float(sr), 3), ""

    def cancel(self) -> None:
        """立即停止采集、释放全部 WASAPI COM 资源并彻底删除临时录音文件。"""
        with self._lock:
            self._cancelled = True
            stop_ev = self._stop_event
            cancel_ev = self._cancel_event
            thread = self._thread
            wav_path = self._output_path
            self._stop_event = None
            self._cancel_event = None
            self._thread = None
            self._recording = False
            self._current_level = 0.0
            self._output_path = None
            self._frames_written = 0
            self._on_auto_stopped = None

        if cancel_ev is not None:
            cancel_ev.set()
        if stop_ev is not None:
            stop_ev.set()
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        if wav_path is not None:
            self._safe_unlink(wav_path)

    close = cancel

    @staticmethod
    def _safe_unlink(path: Path | None) -> None:
        if path is None:
            return
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass

    def _capture_loop(
        self,
        stop_event: threading.Event,
        ready_event: threading.Event,
        init_state: dict,
        wav_path: Path,
        max_seconds: float,
        cancel_event: threading.Event | None = None,
    ) -> None:
        ole32 = _abm._ole32
        enum_ptr = ctypes.c_void_p()
        dev_ptr = ctypes.c_void_p()
        client_ptr = ctypes.c_void_p()
        capture_ptr = ctypes.c_void_p()
        pwfx = ctypes.c_void_p()
        started_client = False
        wf = None
        auto_cb = None

        try:
            if ole32 is None:
                init_state["error"] = "当前系统缺少 Windows COM 音频支持"
                return

            with com_mta_scope(ole32) as (com_ok, _hr_init):
                if not com_ok:
                    init_state["error"] = "音频组件 COM 初始化失败"
                    return
                try:
                    hr = ole32.CoCreateInstance(
                        ctypes.byref(_abm._CLSID_MMDeviceEnumerator),
                        None,
                        CLSCTX_ALL,
                        ctypes.byref(_abm._IID_IMMDeviceEnumerator),
                        ctypes.byref(enum_ptr),
                    )
                    if hr != S_OK or not enum_ptr.value:
                        init_state["error"] = "无法枚举系统音频输出设备"
                        return

                    hr = com_method(
                        enum_ptr, 4, ctypes.c_long, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)
                    )(enum_ptr, _abm._ERENDER, _abm._ECONSOLE, ctypes.byref(dev_ptr))
                    if hr != S_OK or not dev_ptr.value:
                        init_state["error"] = "未找到可用的默认扬声器/耳机输出设备"
                        return

                    hr = com_method(
                        dev_ptr,
                        3,
                        ctypes.c_long,
                        ctypes.POINTER(GUID),
                        wintypes.DWORD,
                        ctypes.c_void_p,
                        ctypes.POINTER(ctypes.c_void_p),
                    )(dev_ptr, ctypes.byref(_abm._IID_IAudioClient), CLSCTX_ALL, None, ctypes.byref(client_ptr))
                    if hr != S_OK or not client_ptr.value:
                        init_state["error"] = "激活系统音频回环客户端失败"
                        return

                    hr = com_method(client_ptr, 8, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(
                        client_ptr, ctypes.byref(pwfx)
                    )
                    if hr != S_OK or not pwfx.value:
                        init_state["error"] = "读取系统音频混音格式失败"
                        return

                    sample_kind, sample_rate, channels, block_align = _abm._inspect_mix_format(int(pwfx.value))
                    if sample_kind == "unsupported":
                        init_state["error"] = "当前系统音频输出格式不受回环采集支持，请直接导入普通音频文件"
                        return

                    hr = com_method(
                        client_ptr,
                        3,
                        ctypes.c_long,
                        ctypes.c_int,
                        wintypes.DWORD,
                        ctypes.c_int64,
                        ctypes.c_int64,
                        ctypes.c_void_p,
                        ctypes.c_void_p,
                    )(
                        client_ptr,
                        _abm._AUDCLNT_SHAREMODE_SHARED,
                        _abm._AUDCLNT_STREAMFLAGS_LOOPBACK,
                        1_000_000,
                        0,
                        pwfx,
                        None,
                    )
                    if hr != S_OK:
                        init_state["error"] = "初始化 WASAPI 回环采集流失败（请确认设备未被独占模式占用）"
                        return

                    hr = com_method(
                        client_ptr,
                        14,
                        ctypes.c_long,
                        ctypes.POINTER(GUID),
                        ctypes.POINTER(ctypes.c_void_p),
                    )(client_ptr, ctypes.byref(_abm._IID_IAudioCaptureClient), ctypes.byref(capture_ptr))
                    if hr != S_OK or not capture_ptr.value:
                        init_state["error"] = "获取系统音频采集接口失败"
                        return

                    wf = wave.open(str(wav_path), "wb")
                    wf.setnchannels(channels)
                    wf.setsampwidth(2)
                    wf.setframerate(sample_rate)

                    hr = com_method(client_ptr, 10, ctypes.c_long)(client_ptr)
                    if hr != S_OK:
                        init_state["error"] = "启动系统回环音频流失败"
                        return
                    started_client = True

                    with self._lock:
                        self._sample_rate = sample_rate
                        self._started_at = time.monotonic()

                    init_state["ok"] = True
                    init_state["error"] = ""
                    ready_event.set()

                    get_next_packet = com_method(capture_ptr, 5, ctypes.c_long, ctypes.POINTER(wintypes.UINT))
                    get_buffer = com_method(
                        capture_ptr,
                        3,
                        ctypes.c_long,
                        ctypes.POINTER(ctypes.c_void_p),
                        ctypes.POINTER(wintypes.UINT),
                        ctypes.POINTER(wintypes.DWORD),
                        ctypes.POINTER(ctypes.c_uint64),
                        ctypes.POINTER(ctypes.c_uint64),
                    )
                    release_buffer = com_method(capture_ptr, 4, ctypes.c_long, wintypes.UINT)

                    max_frames = int(round(max_seconds * sample_rate))
                    started_mono = time.monotonic()
                    frames_written = 0

                    while not stop_event.is_set():
                        if (time.monotonic() - started_mono) >= max_seconds or frames_written >= max_frames:
                            with self._lock:
                                self._auto_stopped = True
                                auto_cb = self._on_auto_stopped
                            break

                        packet_len = wintypes.UINT(0)
                        hr = get_next_packet(capture_ptr, ctypes.byref(packet_len))
                        if hr < 0:
                            with self._lock:
                                self._last_error = "系统音频设备发生变化，采集已停止"
                            break

                        got_any = False
                        while packet_len.value > 0 and not stop_event.is_set():
                            data_ptr = ctypes.c_void_p()
                            num_frames = wintypes.UINT(0)
                            flags = wintypes.DWORD(0)
                            dev_pos = ctypes.c_uint64(0)
                            qpc_pos = ctypes.c_uint64(0)
                            hr = get_buffer(
                                capture_ptr,
                                ctypes.byref(data_ptr),
                                ctypes.byref(num_frames),
                                ctypes.byref(flags),
                                ctypes.byref(dev_pos),
                                ctypes.byref(qpc_pos),
                            )
                            if hr < 0:
                                stop_event.set()
                                break
                            try:
                                n_frames = int(num_frames.value)
                                if n_frames > 0:
                                    got_any = True
                                    remain_frames = max_frames - frames_written
                                    if remain_frames <= 0:
                                        with self._lock:
                                            self._auto_stopped = True
                                            auto_cb = self._on_auto_stopped
                                        stop_event.set()
                                        break
                                    take_frames = min(n_frames, remain_frames)
                                    if (flags.value & _abm._AUDCLNT_BUFFERFLAGS_SILENT) or not data_ptr.value:
                                        pcm16 = bytes(take_frames * channels * 2)
                                        rms = 0.0
                                    else:
                                        byte_len = take_frames * block_align
                                        raw = ctypes.string_at(data_ptr.value, byte_len)
                                        if sample_kind == "float32":
                                            pcm16, rms = _float32_bytes_to_int16_and_rms(raw, channels)
                                        else:
                                            pcm16 = raw
                                            rms = _pcm_chunk_rms(pcm16, 2, channels)
                                    if pcm16:
                                        wf.writeframes(pcm16)
                                        frames_written += take_frames
                                        with self._lock:
                                            self._frames_written = frames_written
                                            self._current_level = min(1.0, rms * 2.5)
                            finally:
                                release_buffer(capture_ptr, num_frames.value)

                            if stop_event.is_set():
                                break
                            packet_len.value = 0
                            hr = get_next_packet(capture_ptr, ctypes.byref(packet_len))
                            if hr < 0:
                                stop_event.set()
                                break

                        if not got_any:
                            with self._lock:
                                self._current_level *= 0.72
                                if self._current_level < 0.005:
                                    self._current_level = 0.0

                        stop_event.wait(timeout=_CAPTURE_POLL_SEC)
                finally:
                    if started_client and client_ptr.value:
                        try:
                            com_method(client_ptr, 11, ctypes.c_long)(client_ptr)
                        except Exception as stop_exc:
                            log_exception_throttled(
                                "sing_cover_capture",
                                "wasapi_stop",
                                stop_exc,
                                context="停止 WASAPI Loopback 音频客户端失败",
                                interval=60.0,
                            )
                    com_release(capture_ptr)
                    com_release(client_ptr)
                    com_release(dev_ptr)
                    com_release(enum_ptr)
                    if pwfx.value and ole32 is not None:
                        try:
                            ole32.CoTaskMemFree(pwfx)
                        except Exception as free_exc:
                            log_exception_throttled(
                                "sing_cover_capture",
                                "cotaskmemfree",
                                free_exc,
                                context="释放 WASAPI 音频格式结构内存失败",
                                interval=60.0,
                            )
                        pwfx.value = None
        except Exception as exc:
            if not ready_event.is_set():
                init_state["error"] = f"边听边学采集初始化异常：{exc}"
            else:
                with self._lock:
                    self._last_error = f"边听边学采集过程中断：{exc}"
        finally:
            if not ready_event.is_set():
                ready_event.set()
            if wf is not None:
                try:
                    wf.close()
                except Exception as close_exc:
                    log_exception_throttled(
                        "sing_cover_capture",
                        "wav_close",
                        close_exc,
                        context="关闭边听边学临时 WAV 文件失败",
                        interval=60.0,
                    )
            with self._lock:
                is_current = self._stop_event is stop_event
                cancelled = bool(
                    (cancel_event is not None and cancel_event.is_set())
                    or (is_current and self._cancelled)
                )
                if is_current:
                    self._recording = False
                    self._current_level = 0.0
            if cancelled:
                self._safe_unlink(wav_path)
            if callable(auto_cb) and not cancelled:
                try:
                    auto_cb()
                except Exception as cb_exc:
                    log_exception_throttled(
                        "sing_cover_capture",
                        "auto_stop_cb",
                        cb_exc,
                        context="边听边学自动停止回调执行失败",
                        interval=60.0,
                    )
