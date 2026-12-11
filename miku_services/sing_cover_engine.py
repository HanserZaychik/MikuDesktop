"""本机初音 SVC 翻唱回环 HTTP 客户端、异步任务轮询与子进程托管层。

安全与解耦契约：
- 纯标准库 urllib.request，零第三方 requests / numpy / torch 依赖；
- 复用 miku_core.local_service_utils 的回环校验、免代理 urlopen、有界读取与 Windows Job Object，
  严格拦截任何非回环地址防 SSRF，托管本机可选 local_sing_server.py 零黑框、退出彻底回收。
"""
from __future__ import annotations

import math
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
import uuid
import wave

from PySide6.QtCore import QObject, QTimer, Signal

import app_paths
from miku_core.local_service_utils import (
    CREATE_NO_WINDOW as _CREATE_NO_WINDOW,
    WinJobObject as _WinJobObject,
    build_clean_subprocess_env as _build_clean_subprocess_env,
    rotate_local_log as _rotate_local_log,
)
from miku_core.runtime_log import log_exception_throttled
from miku_services.sing_cover_http import (
    DEFAULT_LOCAL_SING_URL as DEFAULT_LOCAL_SING_URL,
    _LOOPBACK_ONLY_ERROR as _LOOPBACK_ONLY_ERROR,
    _MAX_ERROR_HTTP_BYTES as _MAX_ERROR_HTTP_BYTES,
    _MAX_JSON_HTTP_BYTES as _MAX_JSON_HTTP_BYTES,
    _ORIG_URLOPEN as _ORIG_URLOPEN,
    _SAFE_TRACK_ID_RE as _SAFE_TRACK_ID_RE,
    _SING_HEALTH_SIGNATURE_KEYS as _SING_HEALTH_SIGNATURE_KEYS,
    _STAGE_LABELS as _STAGE_LABELS,
    _STAGE_PROGRESS_FALLBACK as _STAGE_PROGRESS_FALLBACK,
    _build_sing_headers as _build_sing_headers,
    _clamp_pitch_shift as _clamp_pitch_shift,
    _ensure_loopback_base as _ensure_loopback_base,
    _is_unc_or_device_path as _is_unc_or_device_path,
    _normalize_pitch_param as _normalize_pitch_param,
    _parse_finite_float as _parse_finite_float,
    _parse_loopback_sing_host_port as _parse_loopback_sing_host_port,
    _parse_optional_pitch as _parse_optional_pitch,
    _read_bounded_http as _read_bounded_http,
    _read_http_error_detail as _read_http_error_detail,
    _urlopen_local_aware as _urlopen_local_aware,
    _validate_remix_params as _validate_remix_params,
    cancel_cover_job as cancel_cover_job,
    check_local_sing_health as check_local_sing_health,
    delete_remote_cover as delete_remote_cover,
    fetch_remote_library as fetch_remote_library,
    normalize_local_sing_url as normalize_local_sing_url,
    poll_cover_job as poll_cover_job,
    remix_cover_track as remix_cover_track,
    submit_cover_job as submit_cover_job,
    try_shutdown_loopback_sing as try_shutdown_loopback_sing,
)
from miku_services.sing_cover_capture import SUPPORTED_PLAIN_AUDIO_EXTS, cleanup_capture_tmp, is_supported_plain_audio
from miku_services.sing_cover_store import SingCoverStore
from miku_services.voice_text_and_pack import _sanitize_error


def _resolve_local_sing_launch(
    service_dir: str | Path | None = None,
    *,
    app_dir: Path | None = None,
    data_dir: Path | None = None,
) -> tuple[Path, Path, Path] | None:
    """按优先级定位本机翻唱服务目录（设置值 -> data/local_sing_dir.txt -> 环境变量 -> local_sing），返回 (python_exe, server_py, work_dir)。"""
    raw_candidates: list[str] = []
    if service_dir and str(service_dir).strip():
        raw_candidates.append(str(service_dir).strip())
    if data_dir is not None:
        hint_file = Path(data_dir) / "local_sing_dir.txt"
        if hint_file.is_file():
            try:
                hint_val = hint_file.read_text(encoding="utf-8-sig").strip()
                if hint_val:
                    raw_candidates.append(hint_val)
            except OSError:
                pass
    env_dir = (os.environ.get("MIKU_LOCAL_SING_DIR") or "").strip()
    if env_dir:
        raw_candidates.append(env_dir)
    base_app = Path(app_dir) if app_dir is not None else app_paths.app_root()
    raw_candidates.append(str(base_app / "local_sing"))

    for raw_cand in raw_candidates:
        if _is_unc_or_device_path(raw_cand):
            continue
        cand = Path(raw_cand)
        try:
            if not cand.is_dir():
                continue
            work_dir = cand.resolve()
            server_py = work_dir / "local_sing_server.py"
            if not server_py.is_file():
                continue
            venv_py = work_dir / ".venv" / "Scripts" / "python.exe"
            if venv_py.is_file():
                py_exe = venv_py
            else:
                venv_py_posix = work_dir / ".venv" / "bin" / "python"
                if venv_py_posix.is_file():
                    py_exe = venv_py_posix
                elif not getattr(sys, "frozen", False) and sys.executable:
                    py_exe = Path(sys.executable)
                else:
                    continue
            return py_exe, server_py, work_dir
        except OSError:
            continue
    return None


def _probe_wav_duration(path: Path) -> float:
    try:
        if path.is_file() and path.suffix.lower() == ".wav":
            with wave.open(str(path), "rb") as wf:
                sr = wf.getframerate()
                if sr > 0:
                    return round(wf.getnframes() / float(sr), 3)
    except (wave.Error, OSError, EOFError):
        pass
    return 0.0


class SingCoverManager(QObject):
    """本机初音 SVC 翻唱调度器：管理本地曲库、可选子进程托管与非阻塞 1.5s 异步练歌轮询。"""

    status_changed = Signal(str, int, str)
    job_finished = Signal(object)
    job_failed = Signal(str)
    job_cancelled = Signal(str)
    remix_finished = Signal(object)
    remix_failed = Signal(str)
    health_checked = Signal(bool, str)
    library_changed = Signal()

    _health_bridge = Signal(bool, str, object)
    _submit_bridge = Signal(int, bool, str, object, object)
    _poll_bridge = Signal(int, str, bool, str, object)
    _cancel_bridge = Signal(int, str, bool, str)
    _remix_bridge = Signal(int, str, bool, str, object)

    POLL_INTERVAL_MS = 1500
    MAX_CONSECUTIVE_POLL_ERRORS = 5

    def __init__(
        self,
        data_dir: str | os.PathLike[str] | None = None,
        *,
        base_url: str = DEFAULT_LOCAL_SING_URL,
        service_dir: str = "",
        enabled: bool = False,
        app_dir: Path | None = None,
        parent: QObject | None = None,
    ):
        super().__init__(parent)
        self.data_dir = Path(data_dir) if data_dir is not None else Path(tempfile.gettempdir()) / "miku_sing_data"
        self._app_dir = Path(app_dir) if app_dir is not None else app_paths.app_root()
        self.store = SingCoverStore(self.data_dir)
        self.capture_dir = self.data_dir / "sing_capture_tmp"
        self.enabled = bool(enabled)
        self.base_url = normalize_local_sing_url(base_url)
        self.service_dir = str(service_dir or "").strip()
        self.poll_interval_ms = self.POLL_INTERVAL_MS

        self._lock = threading.Lock()
        self._local_service_lock = threading.Lock()
        self._closed = False
        self._submit_seq = 0
        self._poll_gen = 0
        self._cancel_seq = 0
        self._remix_seq = 0
        self._service_gen = 0
        self._submitting = False
        self._polling_in_flight = False
        self._active_job: dict | None = None

        self._local_proc = None
        self._local_proc_url = ""
        self._local_proc_token = ""
        self._local_proc_log = None
        self._local_job = None

        self._poll_timer = QTimer(self)
        self._poll_timer.setSingleShot(True)
        self._poll_timer.timeout.connect(self._kick_poll)

        self._health_bridge.connect(self._on_health_bridge)
        self._submit_bridge.connect(self._on_submit_bridge)
        self._poll_bridge.connect(self._on_poll_bridge)
        self._cancel_bridge.connect(self._on_cancel_bridge)
        self._remix_bridge.connect(self._on_remix_bridge)

    def configure(
        self,
        *,
        enabled: bool | None = None,
        base_url: str | None = None,
        service_dir: str | None = None,
    ) -> None:
        if enabled is not None:
            self.enabled = bool(enabled)
        if base_url is not None:
            self.base_url = normalize_local_sing_url(base_url)
        if service_dir is not None:
            self.service_dir = str(service_dir or "").strip()
        if not self.enabled:
            self._submit_seq += 1
            self._poll_gen += 1
            self._poll_timer.stop()
            self._active_job = None
            self._submitting = False
            self._polling_in_flight = False
            self.stop_owned_service_async()

    def is_busy(self) -> bool:
        return bool(self._submitting or self._active_job is not None)

    def active_job_info(self) -> dict | None:
        return dict(self._active_job) if self._active_job is not None else None

    def _local_log_path(self) -> Path:
        return self.data_dir / "local_sing_server.log"

    def _token_for_url(self, base_url: str) -> str:
        norm = normalize_local_sing_url(base_url)
        with self._local_service_lock:
            proc = self._local_proc
            if proc is not None and proc.poll() is None and self._local_proc_url == norm:
                return self._local_proc_token
        return ""

    def _cleanup_exited_proc_locked(self) -> None:
        proc = self._local_proc
        if proc is not None and proc.poll() is None:
            return
        log_fp = self._local_proc_log
        job = self._local_job
        self._local_proc = None
        self._local_proc_url = ""
        self._local_proc_token = ""
        self._local_proc_log = None
        self._local_job = None
        if log_fp is not None:
            try:
                log_fp.close()
            except OSError:
                pass
        if job is not None:
            job.close()

    def _stop_detached_proc(
        self,
        proc,
        url: str,
        token: str,
        log_fp,
        job,
        *,
        expected_gen: int | None = None,
    ) -> None:
        if proc is not None and proc.poll() is None:
            allow_http_shutdown = True
            if expected_gen is not None:
                with self._local_service_lock:
                    allow_http_shutdown = self._service_gen == expected_gen
            if url and allow_http_shutdown:
                if token:
                    try_shutdown_loopback_sing(url, timeout=1.0, auth_token=token)
                else:
                    try_shutdown_loopback_sing(url, timeout=1.0)
            try:
                proc.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                try:
                    proc.terminate()
                    proc.wait(timeout=1.5)
                except Exception:
                    try:
                        proc.kill()
                        proc.wait(timeout=1.0)
                    except Exception as exc:
                        log_exception_throttled("sing_cover", "kill_proc", exc, context="强制终止本机翻唱子进程失败")
        if job is not None:
            job.close()
        if log_fp is not None:
            try:
                log_fp.close()
            except OSError:
                pass

    def _terminate_owned_proc_locked(self) -> None:
        proc = self._local_proc
        url = self._local_proc_url
        token = self._local_proc_token
        log_fp = self._local_proc_log
        job = self._local_job
        self._local_proc = None
        self._local_proc_url = ""
        self._local_proc_token = ""
        self._local_proc_log = None
        self._local_job = None
        self._stop_detached_proc(proc, url, token, log_fp, job)

    def stop_owned_service(self) -> None:
        """同步优雅关闭由桌宠拉起的本机翻唱子进程并回收 Job Object（退出时调用）。"""
        with self._local_service_lock:
            self._terminate_owned_proc_locked()

    def stop_owned_service_async(self) -> None:
        """在后台守护线程异步停服（带代次校验防误杀刚重拉起的服务），避免阻塞主界面线程。"""
        with self._local_service_lock:
            proc = self._local_proc
            url = self._local_proc_url
            token = self._local_proc_token
            log_fp = self._local_proc_log
            job = self._local_job
            gen = self._service_gen
            if proc is None and job is None and log_fp is None:
                return
            self._local_proc = None
            self._local_proc_url = ""
            self._local_proc_token = ""
            self._local_proc_log = None
            self._local_job = None

        threading.Thread(
            target=self._stop_detached_proc,
            args=(proc, url, token, log_fp, job),
            kwargs={"expected_gen": gen},
            name=f"MikuSingStopSvc-{gen}",
            daemon=True,
        ).start()

    def ensure_local_service_ready(
        self,
        *,
        base_url: str = "",
        service_dir: str = "",
        wait_timeout: float = 20.0,
    ) -> tuple[bool, str]:
        """若本机翻唱服务已在线则直接复用；否则在配置了有效服务目录时静默拉起并等待就绪。"""
        with self._lock:
            if self._closed:
                return False, "翻唱管理器已关闭"

        url = normalize_local_sing_url(base_url or self.base_url)
        hp = _parse_loopback_sing_host_port(url)
        if hp is None:
            return False, _LOOPBACK_ONLY_ERROR

        existing_tok = self._token_for_url(url)
        ok_now, msg_now, _ = (
            check_local_sing_health(url, timeout=1.2, auth_token=existing_tok)
            if existing_tok
            else check_local_sing_health(url, timeout=1.2)
        )
        if ok_now:
            return True, msg_now

        sdir = (service_dir or self.service_dir).strip()
        launch = _resolve_local_sing_launch(sdir, app_dir=self._app_dir, data_dir=self.data_dir)
        if launch is None:
            return False, msg_now or "无法连接本机翻唱服务，且未配置有效的本地服务目录（需含 local_sing_server.py）"

        py_exe, server_py, work_dir = launch
        host, port = hp

        with self._local_service_lock:
            with self._lock:
                if self._closed:
                    return False, "翻唱管理器已关闭"
            self._cleanup_exited_proc_locked()
            proc = self._local_proc
            if proc is not None and proc.poll() is None and self._local_proc_url != url:
                self._terminate_owned_proc_locked()
                proc = None

            if proc is None or proc.poll() is not None:
                log_fp = None
                job = None
                try:
                    log_path = self._local_log_path()
                    log_path.parent.mkdir(parents=True, exist_ok=True)
                    self.store.root.mkdir(parents=True, exist_ok=True)
                    _rotate_local_log(log_path)
                    log_fp = open(log_path, "ab")
                    proc_token = secrets.token_urlsafe(24)
                    child_env = _build_clean_subprocess_env({
                        "MIKU_SING_TOKEN": proc_token,
                        "MIKU_SING_ALLOWED_OUTPUT_DIRS": str(self.store.root.resolve()),
                    })
                    kwargs: dict = {
                        "cwd": str(work_dir),
                        "env": child_env,
                        "stdin": subprocess.DEVNULL,
                        "stdout": log_fp,
                        "stderr": subprocess.STDOUT,
                    }
                    if os.name == "nt":
                        kwargs["creationflags"] = _CREATE_NO_WINDOW
                    proc = subprocess.Popen(
                        [str(py_exe), str(server_py), "--host", host, "--port", str(port)],
                        **kwargs,
                    )
                    if os.name == "nt":
                        cand_job = _WinJobObject()
                        if cand_job.active and cand_job.assign_process(proc):
                            job = cand_job
                        else:
                            cand_job.close()
                    self._service_gen += 1
                    self._local_proc = proc
                    self._local_proc_url = url
                    self._local_proc_token = proc_token
                    self._local_proc_log = log_fp
                    self._local_job = job
                except OSError as exc:
                    log_exception_throttled("sing_cover", "spawn_sing", exc, context="拉起本机翻唱子进程失败")
                    if job is not None:
                        job.close()
                    if log_fp is not None:
                        try:
                            log_fp.close()
                        except OSError:
                            pass
                    return False, f"自动启动本机翻唱服务失败：{_sanitize_error(str(exc))}"

        deadline = time.monotonic() + max(0.5, float(wait_timeout))
        while time.monotonic() < deadline:
            with self._lock:
                if self._closed:
                    return False, "翻唱管理器已关闭"
            poll_tok = self._token_for_url(url)
            ok_poll, msg_poll, _ = (
                check_local_sing_health(url, timeout=1.2, auth_token=poll_tok)
                if poll_tok
                else check_local_sing_health(url, timeout=1.2)
            )
            if ok_poll:
                return True, msg_poll
            with self._local_service_lock:
                proc = self._local_proc
                exited = proc is not None and proc.poll() is not None
                code = proc.returncode if (proc is not None and exited) else None
                if exited:
                    self._cleanup_exited_proc_locked()
            if exited:
                return False, f"本机翻唱服务异常退出（退出码 {code}），请查看 data/local_sing_server.log"
            time.sleep(0.35)
        return False, "本机翻唱服务启动超时，模型可能仍在加载中，请稍后再试"

    def check_health_async(
        self,
        *,
        base_url: str = "",
        service_dir: str = "",
        auto_spawn: bool = False,
        callback=None,
    ) -> None:
        """在后台线程检测本机翻唱服务连通性，绝不阻塞主界面。"""
        url = normalize_local_sing_url(base_url or self.base_url)
        sdir = (service_dir or self.service_dir).strip()

        def _worker():
            if auto_spawn and (sdir or _resolve_local_sing_launch(sdir, app_dir=self._app_dir, data_dir=self.data_dir)):
                ok, msg = self.ensure_local_service_ready(base_url=url, service_dir=sdir, wait_timeout=15.0)
            else:
                tok = self._token_for_url(url)
                ok, msg, _ = (
                    check_local_sing_health(url, timeout=3.0, auth_token=tok)
                    if tok
                    else check_local_sing_health(url, timeout=3.0)
                )
            with self._lock:
                if self._closed:
                    return
            try:
                self._health_bridge.emit(bool(ok), str(msg or ""), callback)
            except RuntimeError:
                pass

        threading.Thread(target=_worker, name="MikuSingHealthCheck", daemon=True).start()

    def _on_health_bridge(self, ok: bool, msg: str, callback) -> None:
        with self._lock:
            if self._closed:
                return
        self.health_checked.emit(ok, msg)
        if callable(callback):
            try:
                callback(ok, msg)
            except Exception as exc:
                log_exception_throttled("sing_cover", "health_cb", exc, context="翻唱健康检查回调异常")

    def submit_cover_async(
        self,
        audio_path: str | os.PathLike[str],
        *,
        title: str = "",
        artist: str = "",
        pitch_shift: int | str = 0,
        from_capture: bool = False,
    ) -> tuple[bool, str]:
        """异步提交练歌任务并启动 1.5s 非阻塞进度轮询（兼容 pitch_shift='auto' 或 -12..+12）。"""
        with self._lock:
            if self._closed:
                return False, "翻唱管理器已关闭"
        if self.is_busy():
            return False, "Miku 正在认真练上一首歌，请等练完再提交新歌哦♪"

        valid, audio_err = is_supported_plain_audio(audio_path)
        if not valid:
            return False, audio_err

        src = Path(audio_path)
        if not src.is_file():
            return False, "找不到待练歌的音频文件"

        url = normalize_local_sing_url(self.base_url)
        if _parse_loopback_sing_host_port(url) is None:
            return False, _LOOPBACK_ONLY_ERROR

        pitch = _normalize_pitch_param(pitch_shift)

        clean_title = " ".join(str(title or "").split())[:120].strip() or src.stem
        clean_artist = " ".join(str(artist or "").split())[:80].strip()

        self._submit_seq += 1
        self._poll_gen += 1
        seq = self._submit_seq
        self._submitting = True
        self._polling_in_flight = False
        self.store.root.mkdir(parents=True, exist_ok=True)
        meta = {
            "title": clean_title,
            "artist": clean_artist,
            "source_path": str(src.resolve()),
            "pitch_shift": pitch,
            "from_capture": bool(from_capture),
            "base_url": url,
        }
        self.status_changed.emit("", 2, f"正在提交《{clean_title}》给 Miku…")

        def _worker():
            ok_ready, ready_msg = self.ensure_local_service_ready(
                base_url=url,
                service_dir=self.service_dir,
                wait_timeout=20.0,
            )
            if not ok_ready:
                ok, err, resp = False, ready_msg, {}
            else:
                tok = self._token_for_url(url)
                sub_kwargs: dict = {
                    "title": clean_title,
                    "artist": clean_artist,
                    "pitch_shift": pitch,
                    "output_dir": self.store.root,
                }
                if tok:
                    sub_kwargs["auth_token"] = tok
                ok, err, resp = submit_cover_job(url, src, **sub_kwargs)
            with self._lock:
                if self._closed:
                    return
            try:
                self._submit_bridge.emit(seq, bool(ok), str(err or ""), resp, meta)
            except RuntimeError:
                pass

        threading.Thread(target=_worker, name=f"MikuSingSubmit-{seq}", daemon=True).start()
        return True, ""

    def _on_submit_bridge(self, seq: int, ok: bool, err: str, resp: dict, meta: dict) -> None:
        with self._lock:
            if self._closed:
                return
        if not self.enabled or seq != self._submit_seq:
            return
        self._submitting = False
        if not ok:
            self.job_failed.emit(err or "提交练歌任务失败")
            return

        job_id = str(resp.get("job_id") or "").strip()
        if not job_id:
            self.job_failed.emit("翻唱服务未返回有效任务编号")
            return

        self._active_job = {
            "job_id": job_id,
            "title": meta["title"],
            "artist": meta["artist"],
            "source_path": meta["source_path"],
            "pitch_shift": meta["pitch_shift"],
            "from_capture": meta["from_capture"],
            "base_url": meta["base_url"],
            "status": str(resp.get("status") or "queued").lower(),
            "progress": int(resp.get("progress") or 5),
            "stage_label": str(resp.get("stage_label") or "已提交，排队练歌中…"),
            "recommended_pitch": _parse_optional_pitch(resp.get("recommended_pitch")),
            "f0_median_hz": _parse_finite_float(resp.get("f0_median_hz"), 0.0, lo=0.0, ndigits=2),
            "pitch_hint": str(resp.get("pitch_hint") or ""),
            "stem_cache_hit": bool(resp.get("stem_cache_hit", False)),
            "consecutive_errors": 0,
        }
        if self._active_job["status"] in ("done", "completed") and resp.get("output_path"):
            self._complete_active_job(resp)
            return

        self.status_changed.emit(
            job_id,
            self._active_job["progress"],
            self._active_job["stage_label"],
        )
        self._poll_timer.start(max(10, int(self.poll_interval_ms)))

    def _kick_poll(self) -> None:
        with self._lock:
            if self._closed:
                return
        if not self.enabled:
            return
        job = self._active_job
        if job is None or self._polling_in_flight:
            return
        self._polling_in_flight = True
        poll_gen = self._poll_gen
        job_id = job["job_id"]
        base_url = job["base_url"]

        def _worker():
            tok = self._token_for_url(base_url)
            ok, err, resp = (
                poll_cover_job(base_url, job_id, timeout=5.0, auth_token=tok)
                if tok
                else poll_cover_job(base_url, job_id, timeout=5.0)
            )
            with self._lock:
                if self._closed:
                    return
            try:
                self._poll_bridge.emit(poll_gen, job_id, bool(ok), str(err or ""), resp)
            except RuntimeError:
                pass

        threading.Thread(target=_worker, name=f"MikuSingPoll-{job_id[:8]}", daemon=True).start()

    def _on_poll_bridge(self, poll_gen: int, job_id: str, ok: bool, err: str, resp: dict) -> None:
        with self._lock:
            if self._closed:
                return
        if poll_gen == self._poll_gen:
            self._polling_in_flight = False
        else:
            # 旧代次轮询返回：绝不清除新代次的在途标记，若新任务定时器未启则补触发防假死
            if self.enabled and self._active_job is not None and not self._polling_in_flight and not self._poll_timer.isActive():
                self._kick_poll()
            return

        if not self.enabled:
            return

        job = self._active_job
        if job is None or job["job_id"] != job_id:
            if job is not None and not self._polling_in_flight and not self._poll_timer.isActive():
                self._kick_poll()
            return

        if not ok:
            job["consecutive_errors"] = int(job.get("consecutive_errors", 0)) + 1
            if job["consecutive_errors"] >= self.MAX_CONSECUTIVE_POLL_ERRORS:
                self._poll_timer.stop()
                self._active_job = None
                self.job_failed.emit(err or "连接本机翻唱服务中断，练歌未完成")
                return
            self._poll_timer.start(max(10, int(self.poll_interval_ms)))
            return

        job["consecutive_errors"] = 0
        status = str(resp.get("status") or "queued").lower()
        progress = int(resp.get("progress") or 0)
        label = str(resp.get("stage_label") or _STAGE_LABELS.get(status, "练歌中…"))
        job["status"] = status
        job["progress"] = progress
        job["stage_label"] = label
        if "recommended_pitch" in resp:
            job["recommended_pitch"] = _parse_optional_pitch(resp.get("recommended_pitch"))
        if "f0_median_hz" in resp:
            job["f0_median_hz"] = _parse_finite_float(resp.get("f0_median_hz"), 0.0, lo=0.0, ndigits=2)
        if "pitch_hint" in resp and resp.get("pitch_hint"):
            job["pitch_hint"] = str(resp.get("pitch_hint") or "")
        if "stem_cache_hit" in resp:
            job["stem_cache_hit"] = bool(resp.get("stem_cache_hit", False))
        if "pitch_shift" in resp and not isinstance(resp.get("pitch_shift"), bool):
            resolved_p = _parse_optional_pitch(resp.get("pitch_shift"))
            if resolved_p is not None and (status in ("converting", "mixing", "done") or job.get("pitch_shift") != "auto"):
                job["pitch_shift"] = resolved_p

        if status == "done":
            self._complete_active_job(resp)
            return
        if status == "cancelled":
            self._poll_timer.stop()
            self._active_job = None
            cancel_msg = str(resp.get("error") or resp.get("stage_label") or "已取消练歌")
            self.job_cancelled.emit(cancel_msg)
            return
        if status == "failed":
            self._poll_timer.stop()
            self._active_job = None
            fail_msg = str(resp.get("error") or "本机翻唱练歌失败")
            self.job_failed.emit(fail_msg)
            return

        self.status_changed.emit(job_id, progress, label)
        self._poll_timer.start(max(10, int(self.poll_interval_ms)))

    def cancel_active_job(self) -> tuple[bool, str]:
        """立即取消当前正在排队或执行中的练歌任务，并通知服务端终止子进程树释放显存。"""
        with self._lock:
            if self._closed:
                return False, "翻唱管理器已关闭"
        if not self.is_busy():
            return False, "当前没有正在进行的练歌任务"

        self._submit_seq += 1
        self._poll_gen += 1
        self._cancel_seq += 1
        cseq = self._cancel_seq
        self._poll_timer.stop()
        job = self._active_job
        self._active_job = None
        self._submitting = False
        self._polling_in_flight = False

        if job is None or not str(job.get("job_id") or "").strip():
            msg = "已取消练歌任务"
            self.job_cancelled.emit(msg)
            return True, msg

        job_id = str(job["job_id"])
        base_url = str(job.get("base_url") or self.base_url)
        self.status_changed.emit(job_id, 0, "正在取消练歌并释放显存…")

        def _worker():
            tok = self._token_for_url(base_url)
            ok, msg, _data = (
                cancel_cover_job(base_url, job_id, timeout=5.0, auth_token=tok)
                if tok
                else cancel_cover_job(base_url, job_id, timeout=5.0)
            )
            final_msg = msg if ok else (msg or "已取消本地练歌等待")
            with self._lock:
                if self._closed:
                    return
            try:
                self._cancel_bridge.emit(cseq, job_id, bool(ok), final_msg)
            except RuntimeError:
                pass

        threading.Thread(target=_worker, name=f"MikuSingCancel-{job_id[:8]}", daemon=True).start()
        return True, "正在取消练歌并释放显存…"

    def _on_cancel_bridge(self, cseq: int, _job_id: str, _ok: bool, msg: str) -> None:
        with self._lock:
            if self._closed:
                return
        if cseq != self._cancel_seq:
            return
        self.job_cancelled.emit(msg or "已取消练歌")

    def remix_track(
        self,
        track_id: str,
        *,
        vocal_gain_db: float = 0.0,
        inst_gain_db: float = 0.0,
        reverb_wet: float = 0.12,
    ) -> tuple[bool, str]:
        """异步触发指定曲目的 0.1s 纯 CPU 实时混音微调并原子更新曲库记录。"""
        with self._lock:
            if self._closed:
                return False, "翻唱管理器已关闭"
        tid = str(track_id or "").strip()
        if not tid or not _SAFE_TRACK_ID_RE.fullmatch(tid):
            return False, "曲目 ID 无效"
        if self.store.get_track(tid) is None:
            return False, "歌单中找不到该曲目"

        ok_p, params, err_p = _validate_remix_params(
            vocal_gain_db=vocal_gain_db,
            inst_gain_db=inst_gain_db,
            reverb_wet=reverb_wet,
        )
        if not ok_p:
            return False, err_p

        url = normalize_local_sing_url(self.base_url)
        if _parse_loopback_sing_host_port(url) is None:
            return False, _LOOPBACK_ONLY_ERROR

        self._remix_seq += 1
        rseq = self._remix_seq

        def _worker():
            tok = self._token_for_url(url)
            call_kwargs: dict[str, Any] = {
                "vocal_gain_db": params["vocal_gain_db"],
                "inst_gain_db": params["inst_gain_db"],
                "reverb_wet": params["reverb_wet"],
            }
            if tok:
                call_kwargs["auth_token"] = tok
            ok, err, resp = remix_cover_track(url, tid, **call_kwargs)
            if (
                not ok
                and "无法连接到本机翻唱服务" in err
                and (self.service_dir or _resolve_local_sing_launch(self.service_dir, app_dir=self._app_dir, data_dir=self.data_dir))
            ):
                ok_r, _ = self.ensure_local_service_ready(base_url=url, service_dir=self.service_dir, wait_timeout=15.0)
                if ok_r:
                    tok2 = self._token_for_url(url)
                    if tok2:
                        call_kwargs["auth_token"] = tok2
                    ok, err, resp = remix_cover_track(url, tid, **call_kwargs)
            with self._lock:
                if self._closed:
                    return
            try:
                self._remix_bridge.emit(rseq, tid, bool(ok), str(err or ""), resp)
            except RuntimeError:
                pass

        threading.Thread(target=_worker, name=f"MikuSingRemix-{tid[:8]}", daemon=True).start()
        return True, ""

    def _on_remix_bridge(self, rseq: int, track_id: str, ok: bool, err: str, resp: dict) -> None:
        with self._lock:
            if self._closed:
                return
        if rseq != self._remix_seq:
            return
        if not ok or not isinstance(resp, dict):
            self.remix_failed.emit(err or "实时混音微调失败")
            return

        audio_raw = str(resp.get("audio_path") or resp.get("output_path") or "").strip()
        if not audio_raw or _is_unc_or_device_path(audio_raw):
            self.remix_failed.emit("实时混音返回了不安全的音频路径")
            return
        out_path = Path(audio_raw)
        if out_path.suffix.lower() not in SUPPORTED_PLAIN_AUDIO_EXTS:
            self.remix_failed.emit("实时混音成品格式不受支持")
            return
        try:
            out_resolved = out_path.resolve()
            meta_resolved = self.store.meta_path.resolve()
        except OSError:
            self.remix_failed.emit("无法解析实时混音成品路径")
            return
        if os.path.normcase(str(out_resolved)) == os.path.normcase(str(meta_resolved)):
            self.remix_failed.emit("实时混音成品路径非法")
            return
        if not out_resolved.is_file():
            self.remix_failed.emit(f"找不到实时混音成品文件：{out_path.name}")
            return

        raw_rp = resp.get("remix_params")
        rp = raw_rp if isinstance(raw_rp, dict) else {}
        v_gain = _parse_finite_float(rp.get("vocal_gain_db", resp.get("vocal_gain_db")), 0.0, lo=-6.0, hi=6.0, ndigits=2)
        i_gain = _parse_finite_float(rp.get("inst_gain_db", resp.get("inst_gain_db")), 0.0, lo=-6.0, hi=6.0, ndigits=2)
        r_wet = _parse_finite_float(rp.get("reverb_wet", resp.get("reverb_wet")), 0.12, lo=0.0, hi=0.30, ndigits=4)
        try:
            mix_rev = max(0, int(resp.get("mix_rev") or 0))
        except (TypeError, ValueError, OverflowError):
            mix_rev = 0
        dur = _parse_finite_float(resp.get("duration_sec"), 0.0, lo=0.0, ndigits=3)

        updated = self.store.update_track_mix(
            track_id,
            audio_path=str(out_resolved),
            vocal_gain_db=v_gain,
            inst_gain_db=i_gain,
            reverb_wet=r_wet,
            mix_rev=mix_rev,
            can_remix=True,
            duration_sec=dur if dur > 0.0 else None,
        )
        if updated is None:
            self.remix_failed.emit("曲目已从歌单移除，无法应用混音")
            return
        self.library_changed.emit()
        self.remix_finished.emit(updated)

    def _preserve_capture_source(self, source_path: str, track_id: str, *, from_capture: bool) -> str:
        """若录音来源位于临时采集目录，转存至 sing_covers/sources/ 供后续调音高重练，并清理临时区。"""
        if not source_path or _is_unc_or_device_path(source_path):
            return ""
        src = Path(source_path)
        if not src.is_file():
            return ""
        raw_tid = str(track_id or "").strip()
        safe_tid = raw_tid if _SAFE_TRACK_ID_RE.fullmatch(raw_tid) else uuid.uuid4().hex[:12]
        src_ext = src.suffix.lower() if src.suffix.lower() in SUPPORTED_PLAIN_AUDIO_EXTS else ".wav"
        try:
            in_tmp = False
            try:
                src.resolve().relative_to(self.capture_dir.resolve())
                in_tmp = True
            except (ValueError, OSError):
                in_tmp = False
            if from_capture or in_tmp:
                sources_dir = self.store.root / "sources"
                sources_dir.mkdir(parents=True, exist_ok=True)
                sources_root_resolved = sources_dir.resolve()
                dst = (sources_dir / f"{safe_tid}_src{src_ext}").resolve()
                try:
                    dst.relative_to(sources_root_resolved)
                except ValueError:
                    return ""
                if in_tmp:
                    shutil.move(str(src), str(dst))
                else:
                    shutil.copy2(str(src), str(dst))
                return str(dst)
        except OSError as exc:
            log_exception_throttled("sing_cover", "preserve_src", exc, context="保存翻唱原音副本失败")
        return str(src.resolve())

    def _complete_active_job(self, resp: dict) -> None:
        self._poll_timer.stop()
        job = self._active_job
        self._active_job = None
        if job is None:
            return

        out_raw = str(resp.get("output_path") or "").strip()
        if not out_raw:
            self.job_failed.emit("翻唱任务完成但未返回成品音频路径")
            return
        if _is_unc_or_device_path(out_raw):
            self.job_failed.emit("翻唱成品音频路径不安全（拒绝 UNC/设备路径）")
            return
        out_path = Path(out_raw)
        if out_path.suffix.lower() not in SUPPORTED_PLAIN_AUDIO_EXTS:
            self.job_failed.emit("翻唱成品音频格式不受支持")
            return
        try:
            out_resolved = out_path.resolve()
            meta_resolved = self.store.meta_path.resolve()
        except OSError:
            self.job_failed.emit("无法解析翻唱成品音频路径")
            return
        if os.path.normcase(str(out_resolved)) == os.path.normcase(str(meta_resolved)):
            self.job_failed.emit("翻唱成品音频路径非法")
            return
        if not out_resolved.is_file():
            self.job_failed.emit(f"找不到翻唱成品音频：{out_path.name}")
            return

        raw_tid = str(resp.get("track_id") or resp.get("cover_id") or "").strip()
        safe_track_id = raw_tid if (raw_tid and _SAFE_TRACK_ID_RE.fullmatch(raw_tid)) else uuid.uuid4().hex[:12]

        duration = float(resp.get("duration_sec") or 0.0)
        if not math.isfinite(duration) or duration <= 0.0:
            duration = _probe_wav_duration(out_resolved)

        preserved_src = self._preserve_capture_source(
            job.get("source_path", ""),
            safe_track_id,
            from_capture=bool(job.get("from_capture", False)),
        )
        resp_pitch = _parse_optional_pitch(resp.get("pitch_shift"))
        final_pitch = resp_pitch if resp_pitch is not None else _clamp_pitch_shift(job.get("pitch_shift", 0))
        rec_pitch = _parse_optional_pitch(resp.get("recommended_pitch", job.get("recommended_pitch")))
        f0_hz = _parse_finite_float(resp.get("f0_median_hz", job.get("f0_median_hz")), 0.0, lo=0.0, ndigits=2)
        pitch_hint = str(resp.get("pitch_hint") or job.get("pitch_hint") or "").strip()[:160]
        vocal_gain = _parse_finite_float(resp.get("vocal_gain_db"), 0.0, lo=-6.0, hi=6.0, ndigits=2)
        inst_gain = _parse_finite_float(resp.get("inst_gain_db"), 0.0, lo=-6.0, hi=6.0, ndigits=2)
        reverb_wet = _parse_finite_float(resp.get("reverb_wet"), 0.12, lo=0.0, hi=0.30, ndigits=4)
        can_remix = bool(resp.get("can_remix", False))
        try:
            mix_rev = max(0, int(resp.get("mix_rev") or 0))
        except (TypeError, ValueError, OverflowError):
            mix_rev = 0
        track = self.store.add_track(
            title=job["title"],
            artist=job.get("artist", ""),
            audio_path=str(out_resolved),
            source_path=preserved_src,
            pitch_shift=final_pitch,
            duration_sec=duration,
            track_id=safe_track_id,
            f0_median_hz=f0_hz,
            recommended_pitch=rec_pitch,
            pitch_hint=pitch_hint,
            vocal_gain_db=vocal_gain,
            inst_gain_db=inst_gain,
            reverb_wet=reverb_wet,
            can_remix=can_remix,
            mix_rev=mix_rev,
        )
        self.status_changed.emit(job["job_id"], 100, "练会啦♪")
        self.library_changed.emit()
        self.job_finished.emit(track)

    def close(self) -> None:
        """退出时停轮询、优雅关闭托管子进程并清理 sing_capture_tmp 残留文件。"""
        with self._lock:
            self._closed = True
        self._submit_seq += 1
        self._poll_gen += 1
        self._poll_timer.stop()
        self._active_job = None
        self._submitting = False
        self._polling_in_flight = False
        self.stop_owned_service()
        cleanup_capture_tmp(self.capture_dir)
