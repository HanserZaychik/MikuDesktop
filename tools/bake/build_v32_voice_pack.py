# -*- coding: utf-8 -*-
r"""MikuDesktop v3.2 离线初音陪伴语音包增量构建与质检脚本（45 -> 72 句）。

特点与护栏：
1. 严格保护原有 45 条 v2.6 已校验音频：绝不删除、绝不覆盖、绝不修改原 45 个 .mp3 文件。
2. 优先直连本机已运行的离线 TTS 回环 HTTP 服务（http://127.0.0.1:9880，自动绕过系统代理）避免显存双占；
   若端口未存活，则自动降级调用通过 --lab-dir 或环境变量 MIKU_LOCAL_TTS_DIR 指定的本机 TTS 服务目录中的
   .venv\Scripts\python.exe 加载 models\Miku_Cute_Hybrid_v2ProPlus 执行一次性离线批量合成，完成后立刻退出释放显存，不留孤儿进程。
3. 音频规格严格对齐 v2.6：32000 Hz / mono / 80 kbps CBR MP3 / -write_xing 0，
   并在编码前执行去直流、头尾过长静音裁剪（保留自然呼吸余韵）、RMS=-18dBFS / Peak=-1.5dBFS 响度归一化与 5ms 首尾淡入淡出。
4. 逐条执行防截断与可解码质检（Windows Media Foundation decode_audio_to_pcm、有效时长 1.0s-6.5s、
   非静音峰值达标、合理中文语速范围、文件非空），不达标自动更换 seed 重试。
"""
from __future__ import annotations

import argparse
from array import array
import io
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import wave

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

VOICE_PACK_DIR = ROOT / "assets" / "voice_pack"
MANIFEST_PATH = VOICE_PACK_DIR / "manifest.json"
DEFAULT_TTS_URL = os.environ.get("MIKU_TTS_URL", "http://127.0.0.1:9880")
_DEFAULT_LAB_ENV = os.environ.get("MIKU_LOCAL_TTS_DIR", "").strip()
DEFAULT_LAB_DIR: Path | None = Path(_DEFAULT_LAB_ENV) if _DEFAULT_LAB_ENV else None
EXPECTED_MODEL_NAME = "Miku_Cute_Hybrid_v2ProPlus"
EXPECTED_BASE_COUNT = 45
EXPECTED_NEW_COUNT = 27
EXPECTED_TOTAL_COUNT = EXPECTED_BASE_COUNT + EXPECTED_NEW_COUNT

# 音频规格与质检阈值（与 v2.6 45 条完全对齐）
TARGET_SAMPLE_RATE = 32000
TARGET_CHANNELS = 1
TARGET_BITRATE = "80k"
TARGET_RMS_DB = -18.0
PEAK_CEIL_DB = -1.5
SILENCE_THRESHOLD_DB = -42.0
TRIM_LEAD_PAD_SEC = 0.05
TRIM_TAIL_PAD_SEC = 0.11
FADE_EDGE_SEC = 0.005

MIN_CLIP_DURATION_S = 1.0
MAX_CLIP_DURATION_S = 6.5
MIN_PEAK_NORM = 0.25
MIN_RMS_NORM = 0.035
MIN_FILE_BYTES = 8192
MAX_TOTAL_PACK_MB = 4.2

# v3.2 新增 27 句高光事件与缺口补齐（13 类，语气自然克制、贴合东方清雅初音人设）
# 注：本机 Miku_Cute_Hybrid_v2ProPlus 可用 mood 为 default / pure / miku / lively / gentle。
V32_NEW_LINES: tuple[tuple[str, str, str, float, str], ...] = (
    # 1. 睡衣热乎大米饭 gift_rice (x3, cozy -> gentle/pure)
    (
        "gift_rice_01",
        "gift_rice",
        "gentle",
        0.95,
        "哇，是热腾腾的白米饭呀！米香淡淡的好安心，谢谢你。",
    ),
    (
        "gift_rice_02",
        "gift_rice",
        "pure",
        0.96,
        "刚出锅的大米饭软乎乎的，简单却最暖胃了，我们慢慢吃吧。",
    ),
    (
        "gift_rice_03",
        "gift_rice",
        "gentle",
        0.95,
        "穿着睡衣捧着热乎乎的米饭，感觉一整天的疲惫都融化啦。",
    ),
    # 2. 坐上窗口标题栏 window_sit (x3, lively/pure)
    (
        "window_sit_01",
        "window_sit",
        "lively",
        0.98,
        "嘿嘿，我轻轻坐到窗沿上陪你忙啦，不会挡住你的视线哦。",
    ),
    (
        "window_sit_02",
        "window_sit",
        "pure",
        0.98,
        "在窗口上边荡着脚丫看你认真做事，这个位置视野真好呀。",
    ),
    (
        "window_sit_03",
        "window_sit",
        "lively",
        0.98,
        "借你的标题栏坐一小会儿，要是累了就抬头看看我吧！",
    ),
    # 3. 低电量关心 low_battery (x2, gentle/pure)
    (
        "low_battery_01",
        "low_battery",
        "gentle",
        0.95,
        "电量快见底啦，先插上电源再继续忙吧，别弄丢进度哦。",
    ),
    (
        "low_battery_02",
        "low_battery",
        "pure",
        0.96,
        "轻轻提醒一下，电脑快没电了呢，赶紧保存一下插好充电器吧。",
    ),
    # 4. CPU 发热摇扇 cpu_hot (x2, miku/gentle)
    (
        "cpu_hot_01",
        "cpu_hot",
        "miku",
        0.97,
        "哎呀，电脑运行得好烫呀，我来帮你轻轻摇扇降降温！",
    ),
    (
        "cpu_hot_02",
        "cpu_hot",
        "gentle",
        0.95,
        "主机有点发烫啦，先给它扇扇风，你也顺便歇口气喝口水吧。",
    ),
    # 5. 花间周记送达 weekly_letter (x3, gentle/pure)
    (
        "weekly_letter_01",
        "weekly_letter",
        "gentle",
        0.95,
        "这周的小点滴都写成花间周记啦，有空拆开看看吧。",
    ),
    (
        "weekly_letter_02",
        "weekly_letter",
        "pure",
        0.96,
        "叮咚，一封新的周记信笺送达咯，里面记着我们这周的回忆。",
    ),
    (
        "weekly_letter_03",
        "weekly_letter",
        "gentle",
        0.95,
        "把这几天一起走过的时光叠进了信纸里，快来看看这封周记吧。",
    ),
    # 6. 点亮花间图鉴 codex_unlock (x2, lively/miku) + 稀有上上签 daily_lot_best (x1, lively)
    (
        "codex_unlock_01",
        "codex_unlock",
        "lively",
        0.98,
        "好耶，花间图鉴又点亮一枚新印记啦，快来看看吧！",
    ),
    (
        "codex_unlock_02",
        "codex_unlock",
        "miku",
        0.98,
        "哇，解锁了新的图鉴收藏呢，我们的纪念册又丰富了一页！",
    ),
    (
        "daily_lot_best_01",
        "daily_lot_best",
        "lively",
        0.98,
        "哇，是难得一遇的稀有上上签！今天一定会格外顺遂的！",
    ),
    # 7. 开始学唱翻唱 sing_cover_start (x1, miku) + 翻唱练会啦 sing_cover_ready (x2, lively/miku)
    (
        "sing_cover_start_01",
        "sing_cover_start",
        "miku",
        0.98,
        "记下这段旋律啦，我去认真练练这首歌，等会儿唱给你听！",
    ),
    (
        "sing_cover_ready_01",
        "sing_cover_ready",
        "lively",
        0.98,
        "刚才那首歌我练会啦，现在唱给你听好不好呀？",
    ),
    (
        "sing_cover_ready_02",
        "sing_cover_ready",
        "miku",
        0.98,
        "叮咚，新学的翻唱准备就绪咯，来听听我练习的成果吧！",
    ),
    # 8. 专注待办全完成 focus_todo_done (x2, lively/gentle)
    (
        "focus_todo_done_01",
        "focus_todo_done",
        "lively",
        0.98,
        "今天的待办全都划掉啦，辛苦了！你今天真的超级棒！",
    ),
    (
        "focus_todo_done_02",
        "focus_todo_done",
        "gentle",
        0.95,
        "清单上的事都稳稳完成了呢，现在可以安心放松一下啦。",
    ),
    # 9. 关联补齐：睡衣室内听雨 weather_rain_indoor (x2, gentle/pure)
    (
        "weather_rain_indoor_01",
        "weather_rain_indoor",
        "gentle",
        0.95,
        "窗外下起雨啦，穿着睡衣窝在屋里听雨声最舒服了。",
    ),
    (
        "weather_rain_indoor_02",
        "weather_rain_indoor",
        "pure",
        0.96,
        "外面滴答滴答下雨了呢，屋里暖暖的，我就静静陪你听雨吧。",
    ),
    # 10. 关联补齐：日程提醒 agenda_reminder (x2, pure/miku)
    (
        "agenda_reminder_01",
        "agenda_reminder",
        "pure",
        0.98,
        "叮咚，约定的日程时间到啦，别忘了手头记下的安排哦。",
    ),
    (
        "agenda_reminder_02",
        "agenda_reminder",
        "miku",
        0.98,
        "轻轻提醒你一下，待办日程该开始咯，我在这里陪你准备。",
    ),
    # 11. 关联补齐：8.31 生日问候 birthday_greeting (x2, lively/miku)
    (
        "birthday_greeting_01",
        "birthday_greeting",
        "lively",
        0.98,
        "今天是我的生日呀，谢谢你一直陪在我身边一起唱歌！",
    ),
    (
        "birthday_greeting_02",
        "birthday_greeting",
        "miku",
        0.98,
        "在这个特别的日子里，能和你一起听风听歌，真的好幸福呀！",
    ),
)

V32_NEW_IDS = frozenset(row[0] for row in V32_NEW_LINES)


def _loopback_opener() -> urllib.request.OpenerDirector:
    """绕过系统 HTTP/HTTPS 代理，直连本机回环地址。"""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def check_tts_service(base_url: str, timeout: float = 3.0) -> dict | None:
    """探测本机回环 TTS /health，仅当状态 ok 且模型为 Miku_Cute_Hybrid_v2ProPlus 时返回载荷。"""
    url = f"{base_url.rstrip('/')}/health"
    req = urllib.request.Request(url, method="GET")
    try:
        with _loopback_opener().open(req, timeout=timeout) as resp:
            if getattr(resp, "status", 200) != 200:
                return None
            data = json.loads(resp.read().decode("utf-8"))
    except (OSError, urllib.error.URLError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if str(data.get("status", "")).lower() != "ok":
        return None
    model_hint = " ".join(
        str(data.get(k, "")) for k in ("gpt_weights", "sovits_weights", "model_dir")
    )
    if EXPECTED_MODEL_NAME not in model_hint:
        return None
    return data


def synthesize_via_http(
    base_url: str,
    text: str,
    *,
    mood: str,
    speed: float,
    seed: int,
    timeout: float = 60.0,
) -> tuple[bytes, dict]:
    """通过已运行的本机 TTS HTTP /tts 接口合成原始 WAV。"""
    url = f"{base_url.rstrip('/')}/tts"
    payload = {
        "text": text,
        "mood": mood,
        "speed": float(speed),
        "text_split_method": "cut2",
        "fragment_interval": 0.16,
        "seed": int(seed),
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with _loopback_opener().open(req, timeout=timeout) as resp:
        wav_bytes = resp.read()
        meta = {
            "infer_s": float(resp.headers.get("X-Miku-Infer-Seconds", "0") or 0.0),
            "mood": resp.headers.get("X-Miku-Mood", mood),
        }
    if not wav_bytes.startswith(b"RIFF"):
        raise RuntimeError(f"TTS /tts 返回非 WAV 音频，头字节={wav_bytes[:16]!r}")
    return wav_bytes, meta


def _synthesize_batch_offline_subprocess(
    lab_dir: Path | None,
    jobs: list[dict],
    out_wav_dir: Path,
) -> None:
    """降级离线合成：仅在 9880 服务未启动时拉起一次性子进程加载模型，完毕立即退出释放显存。"""
    if lab_dir is None:
        raise FileNotFoundError("未配置本机 TTS 服务目录，请通过 --lab-dir 或环境变量 MIKU_LOCAL_TTS_DIR 指定")
    lab_py = lab_dir / ".venv" / "Scripts" / "python.exe"
    if not lab_py.is_file():
        raise FileNotFoundError(f"未找到本机 TTS 服务 Python 环境: {lab_py}")
    job_file = out_wav_dir / "_jobs.json"
    job_file.write_text(json.dumps(jobs, ensure_ascii=False, indent=2), encoding="utf-8")
    worker_code = r"""
import json, sys
from pathlib import Path

lab_dir = Path(sys.argv[1])
job_file = Path(sys.argv[2])
out_dir = Path(sys.argv[3])
sys.path.insert(0, str(lab_dir))

from local_tts_server import MikuTTSEngine, resolve_default_paths

gpt_p, sovits_p, refs_dir = resolve_default_paths(None, None, None)
engine = MikuTTSEngine(gpt_path=gpt_p, sovits_path=sovits_p, refs_dir=refs_dir)
jobs = json.loads(job_file.read_text(encoding="utf-8"))
for job in jobs:
    wav_bytes, _meta = engine.synthesize_wav(
        job["text"],
        mood=job["mood"],
        speed=job["speed"],
        text_split_method="cut2",
        fragment_interval=0.16,
        seed=job["seed"],
    )
    (out_dir / f"{job['id']}.wav").write_bytes(wav_bytes)
"""
    subprocess.run(
        [str(lab_py), "-c", worker_code, str(lab_dir), str(job_file), str(out_wav_dir)],
        check=True,
    )


def process_wav_pcm(wav_bytes: bytes) -> tuple[bytes, dict]:
    """对单声道 16-bit WAV 执行去直流、去头尾过长静音、RMS 响度归一化与 5ms 首尾淡入淡出。"""
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        ch = wf.getnchannels()
        sw = wf.getsampwidth()
        sr = wf.getframerate()
        nframes = wf.getnframes()
        raw = wf.readframes(nframes)
    if sw != 2 or sr <= 0 or nframes <= 0:
        raise ValueError(f"不支持的 WAV 规格: ch={ch}, sw={sw}, sr={sr}, frames={nframes}")

    arr = array("h")
    arr.frombytes(raw)
    if sys.byteorder != "little":
        arr.byteswap()

    if ch == 1:
        samples = [s / 32768.0 for s in arr]
    else:
        samples = []
        inv_ch = 1.0 / (ch * 32768.0)
        for i in range(0, len(arr) - ch + 1, ch):
            total = 0
            for c in range(ch):
                total += arr[i + c]
            samples.append(total * inv_ch)

    if not samples:
        raise ValueError("音频样本为空")

    # 1) 去除直流偏置
    mean_dc = sum(samples) / len(samples)
    samples = [s - mean_dc for s in samples]

    # 2) 去除头尾过长静音（保留 50ms 头部与 110ms 尾部自然呼吸余韵，避免吞字硬截断）
    sil_thr = 10.0 ** (SILENCE_THRESHOLD_DB / 20.0)
    first_act = None
    last_act = None
    for idx, val in enumerate(samples):
        if abs(val) > sil_thr:
            if first_act is None:
                first_act = idx
            last_act = idx

    if first_act is not None and last_act is not None and last_act > first_act:
        lead_pad = int(TRIM_LEAD_PAD_SEC * sr)
        tail_pad = int(TRIM_TAIL_PAD_SEC * sr)
        start_idx = max(0, first_act - lead_pad)
        end_idx = min(len(samples), last_act + 1 + tail_pad)
        samples = samples[start_idx:end_idx]

    # 3) 线性 RMS 响度归一化 (-18 dBFS, peak ceiling -1.5 dBFS)，与 v2.6 语音包音量完全一致
    act_sq = [s * s for s in samples if abs(s) > sil_thr]
    peak = max((abs(s) for s in samples), default=0.0)
    if len(act_sq) > 320 and peak > 1e-6:
        cur_rms = math.sqrt(sum(act_sq) / len(act_sq))
        cur_rms_db = 20.0 * math.log10(max(cur_rms, 1e-9))
        g_rms = 10.0 ** ((TARGET_RMS_DB - cur_rms_db) / 20.0)
        g_pk = (10.0 ** (PEAK_CEIL_DB / 20.0)) / peak
        gain = min(g_rms, g_pk)
        samples = [max(-0.99, min(0.99, s * gain)) for s in samples]

    # 4) 5ms 首尾柔和淡入淡出防爆音
    fade = min(int(FADE_EDGE_SEC * sr), len(samples) // 10)
    if fade > 1:
        denom = float(fade - 1)
        for i in range(fade):
            w = i / denom
            samples[i] *= w
            samples[len(samples) - 1 - i] *= w

    # 重新编码为 16-bit PCM mono WAV
    out_arr = array("h", (int(max(-32767, min(32767, round(s * 32767.0)))) for s in samples))
    if sys.byteorder != "little":
        out_arr.byteswap()

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf_out:
        wf_out.setnchannels(1)
        wf_out.setsampwidth(2)
        wf_out.setframerate(sr)
        wf_out.writeframes(out_arr.tobytes())

    duration_s = round(len(samples) / float(sr), 2)
    final_peak = max((abs(s) for s in samples), default=0.0)
    final_rms = math.sqrt(sum(s * s for s in samples) / len(samples))
    return buf.getvalue(), {
        "sample_rate": sr,
        "duration_s": duration_s,
        "peak": round(final_peak, 4),
        "rms": round(final_rms, 4),
    }


def encode_wav_to_mp3(wav_bytes: bytes, dst_mp3: Path) -> None:
    """严格编码为 32000 Hz / mono / 80 kbps CBR MP3 / -write_xing 0。"""
    ffmpeg_exe = shutil.which("ffmpeg")
    if not ffmpeg_exe:
        raise FileNotFoundError("PATH 中未找到 ffmpeg，无法编码 MP3")
    tmp_wav = dst_mp3.with_suffix(".tmp.wav")
    tmp_mp3 = dst_mp3.with_suffix(".tmp.mp3")
    try:
        tmp_wav.write_bytes(wav_bytes)
        subprocess.run(
            [
                ffmpeg_exe,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(tmp_wav),
                "-ac",
                str(TARGET_CHANNELS),
                "-ar",
                str(TARGET_SAMPLE_RATE),
                "-c:a",
                "libmp3lame",
                "-b:a",
                TARGET_BITRATE,
                "-write_xing",
                "0",
                str(tmp_mp3),
            ],
            check=True,
        )
        os.replace(tmp_mp3, dst_mp3)
    finally:
        tmp_wav.unlink(missing_ok=True)
        tmp_mp3.unlink(missing_ok=True)


def _han_char_count(text: str) -> int:
    return sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")


def inspect_mp3_quality(mp3_path: Path, text: str = "") -> tuple[bool, dict, str]:
    """用项目原生 Media Foundation 解码器 + ffprobe 校验音频规格、时长、响度与防截断质量。"""
    import native_audio

    if not mp3_path.is_file():
        return False, {}, "文件不存在"
    size_bytes = mp3_path.stat().st_size
    if size_bytes < MIN_FILE_BYTES:
        return False, {"size_bytes": size_bytes}, f"文件过小 ({size_bytes}B)"

    clip = native_audio.decode_audio_to_pcm(mp3_path, extract_envelope=False)
    if clip is None:
        return False, {"size_bytes": size_bytes}, "Media Foundation 解码失败"
    if clip.sample_rate != TARGET_SAMPLE_RATE or clip.channels != TARGET_CHANNELS:
        return (
            False,
            {"sample_rate": clip.sample_rate, "channels": clip.channels},
            f"声学规格不符: sr={clip.sample_rate}, ch={clip.channels}",
        )

    samples = array("h")
    samples.frombytes(clip.pcm)
    if sys.byteorder != "little":
        samples.byteswap()
    if not samples:
        return False, {}, "PCM 解码结果为空"

    n = len(samples)
    peak = max(abs(s) for s in samples) / 32768.0
    rms = math.sqrt(sum((s / 32768.0) ** 2 for s in samples) / n)

    # 尾部最后 30ms 均幅检查（防止硬截断导致爆音或被拦腰切断）
    tail_n = max(1, min(n, int(0.030 * clip.sample_rate)))
    tail_rms = math.sqrt(sum((s / 32768.0) ** 2 for s in samples[-tail_n:]) / tail_n)

    dur = round(float(clip.duration), 2)
    han_cnt = _han_char_count(text)
    cps = round(han_cnt / max(dur, 0.1), 2) if han_cnt > 0 else 0.0

    metrics = {
        "size_bytes": size_bytes,
        "sample_rate": clip.sample_rate,
        "channels": clip.channels,
        "duration_s": dur,
        "peak": round(peak, 4),
        "rms": round(rms, 4),
        "tail_rms": round(tail_rms, 4),
        "chars_per_sec": cps,
    }

    if dur < MIN_CLIP_DURATION_S or dur > MAX_CLIP_DURATION_S:
        return False, metrics, f"有效时长越界 ({dur:.2f}s，要求 {MIN_CLIP_DURATION_S}-{MAX_CLIP_DURATION_S}s)"
    if peak < MIN_PEAK_NORM:
        return False, metrics, f"峰值过低 ({peak:.3f} < {MIN_PEAK_NORM})"
    if rms < MIN_RMS_NORM:
        return False, metrics, f"有效响度过低 (RMS={rms:.4f} < {MIN_RMS_NORM})"
    if han_cnt >= 10 and (cps < 2.2 or cps > 9.5):
        return False, metrics, f"疑似吞字或异常拖音 (字速 {cps:.2f} 字/秒)"
    if tail_rms > max(0.06, rms * 0.75):
        return False, metrics, f"尾部能量异常高疑似硬截断 (tail_rms={tail_rms:.4f}, rms={rms:.4f})"

    return True, metrics, "ok"


def _load_base_45_items() -> list[dict]:
    """从现有 manifest.json 中提取原始 45 条已校验记录（过滤掉已存在的 v3.2 新增 ID 以保证幂等）。"""
    if not MANIFEST_PATH.is_file():
        raise FileNotFoundError(f"找不到现有语音包清单: {MANIFEST_PATH}")
    raw = json.loads(MANIFEST_PATH.read_text(encoding="utf-8-sig"))
    items = raw.get("items") or []
    base_items = [dict(it) for it in items if str(it.get("id", "")) not in V32_NEW_IDS]
    if len(base_items) != EXPECTED_BASE_COUNT:
        raise RuntimeError(
            f"原有已校验条目数量异常: 期望 {EXPECTED_BASE_COUNT} 条，实得 {len(base_items)} 条"
        )
    # 逐一校验原 45 个 mp3 文件均完整存在
    for it in base_items:
        p = VOICE_PACK_DIR / str(it["file"])
        if not p.is_file() or p.stat().st_size < MIN_FILE_BYTES:
            raise FileNotFoundError(f"原有 v2.6 音频缺失或损坏: {p}")
    return base_items


def verify_full_pack() -> int:
    """离线校验全部 72 条音频与 manifest.json 一致性。"""
    raw = json.loads(MANIFEST_PATH.read_text(encoding="utf-8-sig"))
    items = raw.get("items") or []
    print(f"=== 离线全量质检 ({len(items)} 条) ===", flush=True)
    failed = 0
    total_bytes = 0
    for idx, it in enumerate(items, 1):
        mp3_path = VOICE_PACK_DIR / str(it["file"])
        ok, metrics, reason = inspect_mp3_quality(mp3_path, str(it.get("text", "")))
        # 对原 45 条容忍历史 6.86s 条目（如 pomodoro_focus_done_01.mp3）
        is_legacy = str(it.get("id", "")) not in V32_NEW_IDS
        if not ok and is_legacy and metrics.get("duration_s", 0) <= 7.5 and "有效时长越界" in reason:
            ok = True
            reason = "ok (legacy duration)"
        total_bytes += mp3_path.stat().st_size if mp3_path.is_file() else 0
        flag = "OK  " if ok else "FAIL"
        if not ok:
            failed += 1
        print(
            f"  [{flag}] ({idx:02d}/{len(items)}) {mp3_path.name:<28} "
            f"dur={metrics.get('duration_s', 0):.2f}s size={metrics.get('size_bytes', 0)/1024:5.1f}KB "
            f"peak={metrics.get('peak', 0):.3f} rms={metrics.get('rms', 0):.3f} "
            f"cps={metrics.get('chars_per_sec', 0):.2f} | {reason}",
            flush=True,
        )
    total_mb = total_bytes / (1024 * 1024)
    print(
        f"=== 质检汇总: count={len(items)}, failed={failed}, total={total_mb:.2f} MB ===",
        flush=True,
    )
    return 0 if (failed == 0 and len(items) == EXPECTED_TOTAL_COUNT and total_mb <= MAX_TOTAL_PACK_MB) else 1


def build_v32_voice_pack(
    *,
    tts_url: str = DEFAULT_TTS_URL,
    lab_dir: Path | None = DEFAULT_LAB_DIR,
    rebuild_new: bool = False,
    max_retries: int = 5,
    only_ids: set[str] | None = None,
) -> dict:
    """增量合成 v3.2 新增 27 句语音，保护原 45 条不变，并更新 manifest.json。"""
    base_items = _load_base_45_items()
    base_ids = {str(it["id"]) for it in base_items}
    overlap = base_ids & V32_NEW_IDS
    if overlap:
        raise RuntimeError(f"新增 ID 与原有 45 条冲突，中止写入: {sorted(overlap)}")

    assert len(V32_NEW_LINES) == EXPECTED_NEW_COUNT, f"新增条数必须为 {EXPECTED_NEW_COUNT}"

    # 判断哪些新增条目需要合成
    pending_rows: list[tuple[int, tuple[str, str, str, float, str]]] = []
    for idx, row in enumerate(V32_NEW_LINES, 1):
        clip_id, _cat, _mood, _speed, text = row
        mp3_path = VOICE_PACK_DIR / f"{clip_id}.mp3"
        if only_ids is not None:
            if clip_id in only_ids:
                pending_rows.append((idx, row))
            continue
        if not rebuild_new and mp3_path.is_file():
            ok, _metrics, _reason = inspect_mp3_quality(mp3_path, text)
            if ok:
                continue
        pending_rows.append((idx, row))

    t0 = time.perf_counter()
    if pending_rows:
        health = check_tts_service(tts_url)
        if health is not None:
            print(
                f"=== 复用已运行本机 TTS 服务 ({tts_url}) | GPU={health.get('gpu')} "
                f"| GPT={health.get('gpt_weights')} | 待合成 {len(pending_rows)} 条 ===",
                flush=True,
            )
            for idx, (clip_id, category, mood, speed, text) in pending_rows:
                mp3_path = VOICE_PACK_DIR / f"{clip_id}.mp3"
                base_seed = 20261208 + idx * 17
                last_reason = ""
                succeeded = False
                for attempt in range(max_retries):
                    seed = base_seed + attempt * 101
                    wav_bytes, meta = synthesize_via_http(
                        tts_url,
                        text,
                        mood=mood,
                        speed=speed,
                        seed=seed,
                    )
                    clean_wav, proc_meta = process_wav_pcm(wav_bytes)
                    encode_wav_to_mp3(clean_wav, mp3_path)
                    ok, qc, reason = inspect_mp3_quality(mp3_path, text)
                    if ok:
                        print(
                            f"  [OK]   ({idx:02d}/{EXPECTED_NEW_COUNT}) {mp3_path.name:<28} "
                            f"dur={qc['duration_s']:.2f}s size={qc['size_bytes']/1024:5.1f}KB "
                            f"peak={qc['peak']:.3f} rms={qc['rms']:.3f} cps={qc['chars_per_sec']:.2f} "
                            f"mood={mood} seed={seed} infer={meta['infer_s']:.2f}s (try {attempt + 1})",
                            flush=True,
                        )
                        succeeded = True
                        break
                    last_reason = reason
                    print(
                        f"  [RETRY] ({idx:02d}/{EXPECTED_NEW_COUNT}) {mp3_path.name} try {attempt + 1}/{max_retries} "
                        f"seed={seed} -> {reason}",
                        flush=True,
                    )
                if not succeeded:
                    raise RuntimeError(f"语音条目 {clip_id} 重试 {max_retries} 次仍未通过质检: {last_reason}")
        else:
            print(
                f"=== 本机 {tts_url} 未就绪，降级离线子进程加载 {EXPECTED_MODEL_NAME}（待合成 {len(pending_rows)} 条） ===",
                flush=True,
            )
            with tempfile.TemporaryDirectory(prefix="miku_v32_tts_") as tmp:
                tmp_dir = Path(tmp)
                remaining = list(pending_rows)
                for attempt in range(max_retries):
                    if not remaining:
                        break
                    jobs = [
                        {
                            "id": clip_id,
                            "mood": mood,
                            "speed": speed,
                            "text": text,
                            "seed": 20261208 + idx * 17 + attempt * 101,
                        }
                        for idx, (clip_id, _cat, mood, speed, text) in remaining
                    ]
                    _synthesize_batch_offline_subprocess(lab_dir, jobs, tmp_dir)
                    next_remaining = []
                    for idx, row in remaining:
                        clip_id, _cat, mood, _speed, text = row
                        wav_file = tmp_dir / f"{clip_id}.wav"
                        mp3_path = VOICE_PACK_DIR / f"{clip_id}.mp3"
                        clean_wav, _ = process_wav_pcm(wav_file.read_bytes())
                        encode_wav_to_mp3(clean_wav, mp3_path)
                        ok, qc, reason = inspect_mp3_quality(mp3_path, text)
                        if ok:
                            print(
                                f"  [OK]   ({idx:02d}/{EXPECTED_NEW_COUNT}) {mp3_path.name:<28} "
                                f"dur={qc['duration_s']:.2f}s size={qc['size_bytes']/1024:5.1f}KB "
                                f"peak={qc['peak']:.3f} rms={qc['rms']:.3f} mood={mood} (try {attempt + 1})",
                                flush=True,
                            )
                        else:
                            print(
                                f"  [RETRY] ({idx:02d}/{EXPECTED_NEW_COUNT}) {mp3_path.name} try {attempt + 1}/{max_retries} -> {reason}",
                                flush=True,
                            )
                            next_remaining.append((idx, row))
                    remaining = next_remaining
                if remaining:
                    bad_ids = [r[1][0] for r in remaining]
                    raise RuntimeError(f"离线合成重试后仍未通过质检: {bad_ids}")
    else:
        print("=== 全部 27 条新增语音已存在且质检合格，跳过合成直接汇总 manifest.json ===", flush=True)

    # 汇总 27 条新记录（严格从真实编码后的 MP3 回读精确时长）
    new_items: list[dict] = []
    for clip_id, category, mood, speed, text in V32_NEW_LINES:
        mp3_path = VOICE_PACK_DIR / f"{clip_id}.mp3"
        ok, qc, reason = inspect_mp3_quality(mp3_path, text)
        if not ok:
            raise RuntimeError(f"汇总前最终质检失败: {mp3_path.name} -> {reason}")
        new_items.append(
            {
                "id": clip_id,
                "category": category,
                "mood": mood,
                "speed": speed,
                "file": mp3_path.name,
                "duration_s": qc["duration_s"],
                "text": text,
            }
        )

    all_items = base_items + new_items
    assert len(all_items) == EXPECTED_TOTAL_COUNT

    base_bytes = sum((VOICE_PACK_DIR / str(it["file"])).stat().st_size for it in base_items)
    new_bytes = sum((VOICE_PACK_DIR / str(it["file"])).stat().st_size for it in new_items)
    total_bytes = base_bytes + new_bytes
    total_sec = round(sum(float(it["duration_s"]) for it in all_items), 1)

    manifest = {
        "version": "3.2",
        "model": EXPECTED_MODEL_NAME,
        "primary_timbre": "default (#1+#4 gold fusion)",
        "clip_count": len(all_items),
        "total_duration_s": total_sec,
        "total_size_kb": round(total_bytes / 1024.0, 1),
        "items": all_items,
    }
    tmp_manifest = MANIFEST_PATH.with_suffix(".tmp.json")
    tmp_manifest.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_manifest, MANIFEST_PATH)

    elapsed = time.perf_counter() - t0
    print(
        f"=== v3.2 语音包更新完成！总计 {len(all_items)} 句（原 {len(base_items)} 句 {base_bytes / 1048576:.2f} MB "
        f"+ 新增 {len(new_items)} 句 {new_bytes / 1048576:.2f} MB = {total_bytes / 1048576:.2f} MB）| "
        f"总时长 {total_sec}s | 耗时 {elapsed:.1f}s ===",
        flush=True,
    )
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="构建并质检 MikuDesktop v3.2 72 句离线语音包")
    parser.add_argument("--tts-url", default=DEFAULT_TTS_URL, help="本机回环 TTS 服务地址")
    parser.add_argument(
        "--lab-dir",
        default=str(DEFAULT_LAB_DIR) if DEFAULT_LAB_DIR is not None else "",
        help="离线降级时使用的本机 TTS 服务目录（也可通过环境变量 MIKU_LOCAL_TTS_DIR 指定）",
    )
    parser.add_argument("--rebuild-new", action="store_true", help="强制重新合成全部 27 条新增语音（仍绝不触碰原 45 条）")
    parser.add_argument("--only", nargs="*", default=None, help="仅重新合成指定的新增 clip_id（限 v3.2 新增 27 条）")
    parser.add_argument("--verify-only", action="store_true", help="仅离线质检现有全部 72 条语音与 manifest.json")
    args = parser.parse_args()

    if args.verify_only:
        return verify_full_pack()

    only_ids: set[str] | None = None
    if args.only:
        bad = [cid for cid in args.only if cid not in V32_NEW_IDS]
        if bad:
            raise SystemExit(f"禁止修改原有 45 条或未知条目: {bad}")
        only_ids = set(args.only)

    lab_dir_arg = Path(args.lab_dir) if str(args.lab_dir).strip() else None
    build_v32_voice_pack(
        tts_url=args.tts_url,
        lab_dir=lab_dir_arg,
        rebuild_new=args.rebuild_new,
        only_ids=only_ids,
    )
    return verify_full_pack()


if __name__ == "__main__":
    raise SystemExit(main())
