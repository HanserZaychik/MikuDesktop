"""桌宠配置与本地持久化存储（从 main.py 拆分以降低核心模块耦合，零冷启动重型导入）。"""
from datetime import datetime
import math
import os
from pathlib import Path
import sys
import time


MODES = {"normal": "日常陪伴", "sing": "唱歌", "sleep": "睡觉"}
SKINS = {
    "auto": "按时段自动（冬装/睡衣）",
    "kimono": "花间汉服",
    "winter_hanfu": "明制冬装",
    "pajama": "居家睡衣（MV 联动）",
}
CHAT_BACKENDS = {
    "api": "通用对话 API（推荐）",
    "miku_bot": "本地 Miku_bot 目录",
    "auto": "自动（优先 API / 离线）",
}
MUSIC_SOURCES = {
    "all": "全部主流播放器（SMTC 通用）",
    "qq": "仅 QQ 音乐",
}
AUTONOMY_PACES = {
    "lively": "活泼 · 常动爱玩",
    "balanced": "适中 · 自然节奏（默认）",
    "calm": "悠闲 · 轻缓少动",
    "still": "几乎不动 · 仅轻呼吸",
}
AMBIENT_TRACKS = ("rain", "wind", "study", "fireplace", "night")
AMBIENT_MODES = ("off", "rain", "wind", "study", "fireplace", "night", "auto_weather", "random", "mixer")
DEFAULT_AMBIENT_MIX = {
    "rain": 60,
    "wind": 0,
    "study": 35,
    "fireplace": 0,
    "night": 0,
}
DEFAULT_AMBIENT_PRESETS = [
    {
        "name": "雨夜书房",
        "mix": {"rain": 65, "wind": 0, "study": 40, "fireplace": 0, "night": 0},
    },
    {
        "name": "林风炉火",
        "mix": {"rain": 0, "wind": 50, "study": 0, "fireplace": 65, "night": 0},
    },
    {
        "name": "夏夜静读",
        "mix": {"rain": 0, "wind": 25, "study": 35, "fireplace": 0, "night": 55},
    },
]


def _clone_json_value(value):
    """极速深拷贝 JSON 兼容配置对象，避免冷启动导入 copy 模块。"""
    if isinstance(value, dict):
        return {k: _clone_json_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clone_json_value(v) for v in value]
    return value


def normalize_ambient_mix(raw) -> dict[str, int]:
    """严格归一化 5 轨混音占比（0..100 整数），非法类型或缺失全部合法键时回退默认配比。"""
    if not isinstance(raw, dict):
        return dict(DEFAULT_AMBIENT_MIX)
    if not any(k in raw for k in AMBIENT_TRACKS):
        return dict(DEFAULT_AMBIENT_MIX)
    result: dict[str, int] = {}
    for k in AMBIENT_TRACKS:
        val = raw.get(k, 0)
        try:
            if isinstance(val, bool):
                raise TypeError
            num = int(round(float(val)))
            if not math.isfinite(num):
                raise ValueError
            result[k] = max(0, min(100, num))
        except (TypeError, ValueError, OverflowError):
            result[k] = 0
    return result


def normalize_ambient_presets(raw) -> list[dict]:
    """归一化并深拷贝白噪音调音台配方列表；非法或空输入时返回默认 3 套精调配方。"""
    if not isinstance(raw, (list, tuple)):
        return [{"name": p["name"], "mix": dict(p["mix"])} for p in DEFAULT_AMBIENT_PRESETS]
    cleaned: list[dict] = []
    seen_names: set[str] = set()
    for idx, item in enumerate(raw):
        if len(cleaned) >= 8:
            break
        if not isinstance(item, dict):
            continue
        raw_name = item.get("name", "")
        if not isinstance(raw_name, str):
            raw_name = ""
        name = " ".join(raw_name.split())[:12].strip()
        if not name:
            name = f"配方 {idx + 1}"
        if name in seen_names:
            continue
        seen_names.add(name)
        cleaned.append({
            "name": name,
            "mix": normalize_ambient_mix(item.get("mix")),
        })
    if not cleaned:
        return [{"name": p["name"], "mix": dict(p["mix"])} for p in DEFAULT_AMBIENT_PRESETS]
    return cleaned
_TTS_MODES = ("off", "local", "api")
_TTS_LOCAL_MOODS = ("auto", "default", "pure", "miku", "lively", "gentle")
_TTS_API_PROVIDERS = ("fish", "openai")
_ASR_MODES = ("off", "api", "local")
_SETTINGS_VIEW_MODES = ("simple", "advanced")
_PAJAMA_SLEEP_STYLES = ("q_nap", "illustration_bed")

_IS_FROZEN = bool(getattr(sys, "frozen", False))
_IS_WINDOWS = os.name == "nt"
_DPAPI_PREFIX = "dpapi:"
_CRYPTPROTECT_UI_FORBIDDEN = 0x01
_REPLACE_BACKOFFS = (0.02, 0.04, 0.08, 0.12, 0.16)


def atomic_write_text(path: Path, text: str, *, encoding: str = "utf-8", errors: str = "strict") -> None:
    """公共原子写盘：同目录随机临时文件 + flush + os.fsync + 遇 PermissionError 最多 5 次退避重试替换 + 清理临时文件。"""
    import uuid
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.parent / f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    replaced = False
    try:
        with open(temp, "w", encoding=encoding, errors=errors, newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        for attempt in range(len(_REPLACE_BACKOFFS) + 1):
            try:
                temp.replace(target)
                replaced = True
                break
            except PermissionError:
                if attempt >= len(_REPLACE_BACKOFFS):
                    raise
                time.sleep(_REPLACE_BACKOFFS[attempt])
    finally:
        if not replaced:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass


_dpapi_ready = False
_DATA_BLOB = None
_crypt32 = None
_kernel32 = None


def _ensure_dpapi():
    """惰性初始化 Windows DPAPI 绑定，避免冷启动阶段加载 ctypes 与 crypt32.dll。"""
    global _dpapi_ready, _DATA_BLOB, _crypt32, _kernel32
    if _dpapi_ready:
        return
    _dpapi_ready = True
    if not _IS_WINDOWS:
        return
    try:
        import ctypes
        from ctypes import wintypes

        class _Blob(ctypes.Structure):
            _fields_ = [
                ("cbData", wintypes.DWORD),
                ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
            ]

        c32 = ctypes.WinDLL("crypt32", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        c32.CryptProtectData.argtypes = [
            ctypes.POINTER(_Blob), wintypes.LPCWSTR, ctypes.POINTER(_Blob),
            wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(_Blob),
        ]
        c32.CryptProtectData.restype = wintypes.BOOL
        c32.CryptUnprotectData.argtypes = [
            ctypes.POINTER(_Blob), ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(_Blob),
            wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(_Blob),
        ]
        c32.CryptUnprotectData.restype = wintypes.BOOL
        k32.LocalFree.argtypes = [wintypes.HLOCAL]
        k32.LocalFree.restype = wintypes.HLOCAL
        _DATA_BLOB, _crypt32, _kernel32 = _Blob, c32, k32
    except OSError:
        _DATA_BLOB = _crypt32 = _kernel32 = None


def protect_secret(plaintext: str) -> str:
    """使用 Windows DPAPI 对敏感密钥加密并加上 ``dpapi:`` 前缀；非 Windows 或异常时原样返回。"""
    if not isinstance(plaintext, str) or not plaintext:
        return plaintext
    if plaintext.startswith(_DPAPI_PREFIX):
        return plaintext
    if not _IS_WINDOWS:
        return plaintext
    _ensure_dpapi()
    if _crypt32 is None or _kernel32 is None or _DATA_BLOB is None:
        return plaintext
    import base64
    import ctypes
    raw = plaintext.encode("utf-8")
    buf = ctypes.create_string_buffer(raw, len(raw))
    in_blob = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
    out_blob = _DATA_BLOB()
    try:
        ok = _crypt32.CryptProtectData(
            ctypes.byref(in_blob),
            None,
            None,
            None,
            None,
            _CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(out_blob),
        )
        if not ok or not out_blob.pbData:
            return plaintext
        cipher = ctypes.string_at(out_blob.pbData, out_blob.cbData)
        return _DPAPI_PREFIX + base64.b64encode(cipher).decode("ascii")
    except Exception as exc:
        from miku_core.runtime_log import log_exception_throttled
        log_exception_throttled("settings_store", "dpapi_encrypt_fallback", type(exc).__name__, context="DPAPI 加密异常已回退")
        return plaintext
    finally:
        if out_blob.pbData:
            _kernel32.LocalFree(ctypes.cast(out_blob.pbData, ctypes.c_void_p))


def unprotect_secret(stored: str) -> str:
    """解密带 ``dpapi:`` 前缀的密文；兼容历史明文，非 Windows 或异常时原样返回且不崩溃。"""
    if not isinstance(stored, str) or not stored:
        return stored
    if not stored.startswith(_DPAPI_PREFIX):
        return stored
    if not _IS_WINDOWS:
        return stored
    _ensure_dpapi()
    if _crypt32 is None or _kernel32 is None or _DATA_BLOB is None:
        return stored
    encoded = stored[len(_DPAPI_PREFIX):]
    if not encoded:
        return ""
    import base64
    import ctypes
    out_blob = _DATA_BLOB()
    try:
        cipher = base64.b64decode(encoded.encode("ascii"), validate=True)
        if not cipher:
            return stored
        buf = ctypes.create_string_buffer(cipher, len(cipher))
        in_blob = _DATA_BLOB(len(cipher), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
        ok = _crypt32.CryptUnprotectData(
            ctypes.byref(in_blob),
            None,
            None,
            None,
            None,
            _CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(out_blob),
        )
        if not ok or not out_blob.pbData:
            return stored
        return ctypes.string_at(out_blob.pbData, out_blob.cbData).decode("utf-8")
    except Exception as exc:
        from miku_core.runtime_log import log_exception_throttled
        log_exception_throttled("settings_store", "dpapi_decrypt_fallback", type(exc).__name__, context="DPAPI 解密异常已回退")
        return stored
    finally:
        if out_blob.pbData:
            _kernel32.LocalFree(ctypes.cast(out_blob.pbData, ctypes.c_void_p))


DEFAULTS = {
    # 对话连接设置（支持直接在陪伴设置中填写通用 OpenAI 兼容 API 或可选本地机器人目录）
    "chat_backend": "api" if _IS_FROZEN else "auto",
    "api_base_url": "",
    "api_key": "",
    "api_model": "",
    "api_system_prompt": "",
    "user_address_name": "你",
    "api_stream": True,
    "bot_root": "",
    # 设置页视图偏好与手账语义向量检索（默认关闭，按需开启）
    "settings_view_mode": "simple",
    "memory_embedding_enabled": False,
    "memory_embedding_model": "",
    # 会议 / 录屏自动免打扰（隐私优先默认关闭；常驻 IM 仅占麦触发）
    "meeting_auto_dnd": False,
    "meeting_dnd_include_im": True,
    # 音乐来源与 QQ 音乐自定义程序路径（留空自动查找）与专属歌单名称
    "music_source": "all",
    "music_browser_smtc": False,
    "qq_music_path": "",
    "qq_playlist_name": "Miku",
    "music_beat_reactive": True,
    "sing_stage_fx": True,
    # 聊天表情包目录（留空自动使用程序内置「表情包」文件夹）
    "sticker_dir": "",
    "skin": "auto",
    "pajama_sleep_style": "q_nap",
    "daylight_lighting": True,
    "size": 270,
    "roam": True,
    "autonomy_pace": "balanced",
    "proactive": True,
    "proactive_return": True,
    "proactive_chat": True,
    "interval_min": 18,
    "interval_max": 35,
    "quiet_hours": [0, 8],
    "break_after_minutes": 50,
    "voice": False,
    "volume": 65,
    "respect_fullscreen": True,
    "fullscreen_same_monitor": True,
    "fullscreen_other_monitor_quiet": True,
    "ambient_keep_in_fullscreen": True,
    "focus_agenda_silent": True,
    "gaze_follow": True,
    "idle_gestures": True,
    "window_sitting": True,
    "system_sensors": True,
    "context_awareness": False,
    "focus_typing_companion": True,
    "startup_greeting": "natural",
    "active_mode": "normal",
    "seasonal": True,
    "festivals": True,
    "local_weather": False,
    "weather_place": "",
    "sleep_date": None,
    "sleep_override_date": None,
    "onboarding_done": False,
    # 快捷键与工作模式
    "chat_hotkey": "Ctrl+Alt+M",
    "work_hotkey": "Ctrl+Alt+P",
    "ptt_hotkey": "Alt+V",
    # 番茄钟持久化配置与白噪音偏好
    "focus_minutes": 25,
    "short_break_minutes": 5,
    "long_break_minutes": 15,
    "focus_ambient": "off",
    "focus_ambient_volume": 35,
    "focus_ambient_mix": dict(DEFAULT_AMBIENT_MIX),
    "focus_ambient_presets": normalize_ambient_presets(DEFAULT_AMBIENT_PRESETS),
    "focus_desk_props_hidden": [],
    # 治愈微音效与互动彩蛋轻提示
    "ui_sfx": True,
    "interaction_tips_dismissed": False,
    # 离线语音包与实时 TTS 配置
    "voice_pack_enabled": True,
    "tts_mode": "off",
    "tts_local_url": "http://127.0.0.1:9880",
    "tts_local_service_dir": "",
    "tts_local_mood": "auto",
    "tts_local_speed": 0.98,
    "tts_api_provider": "fish",
    "tts_api_url": "",
    "tts_api_key": "",
    "tts_api_model": "",
    "tts_api_voice": "",
    "tts_reuse_chat_api": False,
    "tts_event_dynamic_local": True,
    "tts_event_dynamic_api": False,
    "tts_event_api_daily_limit": 30,
    "tts_event_local_sla_ms": 2200,
    "tts_event_api_sla_ms": 1800,
    "tts_event_warmup_enabled": True,
    # 按住说话（PTT）与语音识别（ASR）解耦配置
    "asr_mode": "off",
    "asr_api_url": "https://api.siliconflow.cn/v1/audio/transcriptions",
    "asr_api_key": "",
    "asr_api_model": "FunAudioLLM/SenseVoiceSmall",
    "asr_reuse_chat_api": False,
    "asr_local_url": "http://127.0.0.1:9881/v1/audio/transcriptions",
    "asr_local_service_dir": "",
    # 本机初音 SVC 翻唱与边听边学联动（纯自用解耦、默认关闭）
    "sing_local_enabled": False,
    "sing_local_url": "http://127.0.0.1:9882",
    "sing_local_service_dir": "",
    # 轻量无感版本检测（D9=A：默认关闭，开箱零静默外联）
    "update_check_auto": False,
    "update_check_last_at": 0,
    "update_ignored_version": "",
    "update_repo": "",
    "update_feed_url": "",
}

_INT_LIMITS = {
    "size": (160, 440),
    "volume": (0, 100),
    "interval_min": (1, 180),
    "interval_max": (1, 240),
    "break_after_minutes": (0, 180),
    "focus_minutes": (1, 240),
    "short_break_minutes": (1, 240),
    "long_break_minutes": (1, 240),
    "focus_ambient_volume": (0, 100),
    "tts_event_api_daily_limit": (0, 500),
    "tts_event_local_sla_ms": (450, 6000),
    "tts_event_api_sla_ms": (450, 6000),
}

_BOOL_KEYS = (
    "roam",
    "proactive",
    "proactive_return",
    "proactive_chat",
    "voice",
    "respect_fullscreen",
    "fullscreen_same_monitor",
    "fullscreen_other_monitor_quiet",
    "ambient_keep_in_fullscreen",
    "focus_agenda_silent",
    "music_browser_smtc",
    "api_stream",
    "onboarding_done",
    "gaze_follow",
    "idle_gestures",
    "window_sitting",
    "system_sensors",
    "context_awareness",
    "focus_typing_companion",
    "seasonal",
    "festivals",
    "local_weather",
    "ui_sfx",
    "interaction_tips_dismissed",
    "voice_pack_enabled",
    "music_beat_reactive",
    "sing_stage_fx",
    "daylight_lighting",
    "sing_local_enabled",
    "tts_reuse_chat_api",
    "tts_event_dynamic_local",
    "tts_event_dynamic_api",
    "tts_event_warmup_enabled",
    "asr_reuse_chat_api",
    "meeting_auto_dnd",
    "meeting_dnd_include_im",
    "memory_embedding_enabled",
    "update_check_auto",
)


class Store:
    """管理本机 settings.json、问候状态与聊天归档。"""

    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.settings = _clone_json_value(DEFAULTS)
        self.recovered_corrupt_path = None
        self.load()
        from chat_history import ChatHistory
        self.chat_history = ChatHistory(self.root)
        self.established = bool(self.records) or (self.root / "settings.json").is_file()
        self.companion_state = {}
        try:
            import json
            state = json.loads((self.root / "companion_state.json").read_text(encoding="utf-8-sig"))
            if isinstance(state, dict):
                self.companion_state = {
                    k: state[k]
                    for k in ("welcomed", "last_greeting_at", "last_greeting_text", "celebrated_milestones")
                    if k in state
                }
        except (OSError, ValueError, TypeError):
            pass

    def load(self):
        """从磁盘加载并严格校验归一化全部配置项（兼容老版 settings.json 无缝升级）。"""
        self.settings = _clone_json_value(DEFAULTS)
        settings_path = self.root / "settings.json"
        if settings_path.is_file():
            corrupt = False
            try:
                import json
                loaded = json.loads(settings_path.read_text(encoding="utf-8-sig"))
                if isinstance(loaded, dict):
                    self.settings.update(
                        {k: _clone_json_value(v) for k, v in loaded.items() if k in DEFAULTS or k == "position"}
                    )
                else:
                    corrupt = True
            except (ValueError, TypeError):
                corrupt = True
            except OSError:
                pass
            if corrupt:
                self.recovered_corrupt_path = self._backup_corrupt_settings(settings_path)
        self._normalize_settings()
        return self.settings

    def update(self, values: dict, *, save: bool = False):
        """合并更新白名单设置项、深拷贝并严格归一化校验，可选立即落盘。"""
        if isinstance(values, dict):
            for k, v in values.items():
                if k in DEFAULTS or k == "position":
                    self.settings[k] = _clone_json_value(v)
        self._normalize_settings()
        if save:
            self.save_settings()
        return self.settings

    def _normalize_settings(self):

        for key, limits in _INT_LIMITS.items():
            try:
                value = self.settings[key]
                if isinstance(value, bool):
                    raise TypeError
                self.settings[key] = max(limits[0], min(limits[1], int(value)))
            except (TypeError, ValueError, OverflowError):
                self.settings[key] = DEFAULTS[key]
        if self.settings["interval_max"] < self.settings["interval_min"]:
            self.settings["interval_max"] = self.settings["interval_min"]

        for key in _BOOL_KEYS:
            if not isinstance(self.settings[key], bool):
                self.settings[key] = DEFAULTS[key]

        raw_pace = self.settings.get("autonomy_pace")
        pace_key = raw_pace.strip().lower() if isinstance(raw_pace, str) else ""
        self.settings["autonomy_pace"] = pace_key if pace_key in AUTONOMY_PACES else DEFAULTS["autonomy_pace"]

        if not isinstance(self.settings["bot_root"], str):
            self.settings["bot_root"] = DEFAULTS["bot_root"]
        if self.settings.get("chat_backend") not in CHAT_BACKENDS:
            self.settings["chat_backend"] = DEFAULTS["chat_backend"]
        if self.settings.get("music_source") not in MUSIC_SOURCES:
            self.settings["music_source"] = DEFAULTS["music_source"]
        if (
            not isinstance(self.settings.get("settings_view_mode"), str)
            or self.settings["settings_view_mode"] not in _SETTINGS_VIEW_MODES
        ):
            self.settings["settings_view_mode"] = DEFAULTS["settings_view_mode"]
        for text_key in (
            "api_base_url",
            "api_key",
            "api_model",
            "api_system_prompt",
            "memory_embedding_model",
            "qq_music_path",
            "qq_playlist_name",
            "sticker_dir",
            "tts_local_url",
            "tts_local_service_dir",
            "tts_api_url",
            "tts_api_key",
            "tts_api_model",
            "tts_api_voice",
            "asr_api_url",
            "asr_api_key",
            "asr_api_model",
            "asr_local_url",
            "asr_local_service_dir",
            "sing_local_url",
            "sing_local_service_dir",
            "update_ignored_version",
            "update_repo",
            "update_feed_url",
        ):
            if not isinstance(self.settings.get(text_key), str):
                self.settings[text_key] = DEFAULTS[text_key]
        if self.settings["api_key"]:
            self.settings["api_key"] = unprotect_secret(self.settings["api_key"])
        if self.settings["tts_api_key"]:
            self.settings["tts_api_key"] = unprotect_secret(self.settings["tts_api_key"])
        if self.settings["asr_api_key"]:
            self.settings["asr_api_key"] = unprotect_secret(self.settings["asr_api_key"])
        self.settings["tts_local_service_dir"] = self.settings["tts_local_service_dir"].strip()[:1024]
        self.settings["asr_local_service_dir"] = self.settings["asr_local_service_dir"].strip()[:1024]
        self.settings["sing_local_service_dir"] = self.settings["sing_local_service_dir"].strip()[:1024]
        self.settings["sing_local_url"] = self.settings["sing_local_url"].strip()[:512] or DEFAULTS["sing_local_url"]
        self.settings["memory_embedding_model"] = self.settings["memory_embedding_model"].strip()[:160]
        self.settings["update_ignored_version"] = self.settings["update_ignored_version"].strip()[:32]
        self.settings["update_repo"] = self.settings["update_repo"].strip()[:160]
        self.settings["update_feed_url"] = self.settings["update_feed_url"].strip()[:512]
        try:
            raw_update_ts = self.settings["update_check_last_at"]
            if isinstance(raw_update_ts, bool):
                raise TypeError
            num_update_ts = float(raw_update_ts)
            if not math.isfinite(num_update_ts):
                raise ValueError
            self.settings["update_check_last_at"] = max(0, int(num_update_ts))
        except (TypeError, ValueError, OverflowError):
            self.settings["update_check_last_at"] = DEFAULTS["update_check_last_at"]
        if not isinstance(self.settings.get("asr_mode"), str) or self.settings["asr_mode"] not in _ASR_MODES:
            self.settings["asr_mode"] = DEFAULTS["asr_mode"]
        if not isinstance(self.settings.get("tts_mode"), str) or self.settings["tts_mode"] not in _TTS_MODES:
            self.settings["tts_mode"] = DEFAULTS["tts_mode"]
        if (
            not isinstance(self.settings.get("tts_local_mood"), str)
            or self.settings["tts_local_mood"] not in _TTS_LOCAL_MOODS
        ):
            self.settings["tts_local_mood"] = DEFAULTS["tts_local_mood"]
        if (
            not isinstance(self.settings.get("tts_api_provider"), str)
            or self.settings["tts_api_provider"] not in _TTS_API_PROVIDERS
        ):
            self.settings["tts_api_provider"] = DEFAULTS["tts_api_provider"]
        try:
            speed_raw = self.settings["tts_local_speed"]
            if isinstance(speed_raw, bool):
                raise TypeError
            speed_val = float(speed_raw)
            if not math.isfinite(speed_val):
                raise ValueError
            self.settings["tts_local_speed"] = round(max(0.65, min(1.35, speed_val)), 2)
        except (TypeError, ValueError, OverflowError):
            self.settings["tts_local_speed"] = DEFAULTS["tts_local_speed"]
        if not self.settings["qq_playlist_name"].strip():
            self.settings["qq_playlist_name"] = DEFAULTS["qq_playlist_name"]
        if not isinstance(self.settings["weather_place"], str):
            self.settings["weather_place"] = ""
        if self.settings["startup_greeting"] not in ("natural", "wave", "silent"):
            self.settings["startup_greeting"] = "natural"
        if self.settings["focus_ambient"] not in AMBIENT_MODES:
            self.settings["focus_ambient"] = "off"
        self.settings["focus_ambient_mix"] = normalize_ambient_mix(self.settings.get("focus_ambient_mix"))
        self.settings["focus_ambient_presets"] = normalize_ambient_presets(
            self.settings.get("focus_ambient_presets")
        )
        raw_hidden_props = self.settings.get("focus_desk_props_hidden")
        valid_prop_keys = ("tea_cup", "pen_holder", "succulent", "vinyl_player")
        if isinstance(raw_hidden_props, (list, tuple, set)):
            seen_p: list[str] = []
            for p_item in raw_hidden_props:
                ps = str(p_item or "").strip()
                if ps in valid_prop_keys and ps not in seen_p:
                    seen_p.append(ps)
            self.settings["focus_desk_props_hidden"] = seen_p
        else:
            self.settings["focus_desk_props_hidden"] = []
        from skin_manifest import normalize_skin_pref
        self.settings["skin"] = normalize_skin_pref(self.settings["skin"])
        if self.settings.get("pajama_sleep_style") not in _PAJAMA_SLEEP_STYLES:
            self.settings["pajama_sleep_style"] = DEFAULTS["pajama_sleep_style"]
        from miku_core.addressing import normalize_user_address
        self.settings["user_address_name"] = normalize_user_address(self.settings.get("user_address_name"))
        for hk_key in ("chat_hotkey", "work_hotkey", "ptt_hotkey"):
            if not isinstance(self.settings[hk_key], str) or len(self.settings[hk_key]) > 40:
                self.settings[hk_key] = DEFAULTS[hk_key]

        mode = self.settings["active_mode"]
        if not isinstance(mode, str) or mode not in MODES:
            self.settings["active_mode"] = "normal"

        quiet = self.settings["quiet_hours"]
        if quiet is not None and not (
            isinstance(quiet, (list, tuple))
            and len(quiet) == 2
            and all(isinstance(h, int) and not isinstance(h, bool) and 0 <= h < 24 for h in quiet)
        ):
            self.settings["quiet_hours"] = DEFAULTS["quiet_hours"]

        position = self.settings.get("position")
        if position is not None and not (
            isinstance(position, list)
            and len(position) == 2
            and all(isinstance(x, int) and not isinstance(x, bool) for x in position)
        ):
            self.settings.pop("position", None)

    def _backup_corrupt_settings(self, settings_path: Path) -> Path | None:
        """将损坏的 settings.json 备份为带时间戳的 .bak 文件，避免静默覆盖丢失用户配置。"""
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = self.root / f"settings.json.corrupt.{stamp}.bak"
        suffix = 1
        while backup.exists():
            backup = self.root / f"settings.json.corrupt.{stamp}.{suffix}.bak"
            suffix += 1
        try:
            settings_path.rename(backup)
            return backup
        except OSError:
            try:
                import shutil
                shutil.copy2(settings_path, backup)
                return backup
            except OSError:
                return None

    def write(self, name, value):
        import json
        payload = json.dumps(value, ensure_ascii=False, indent=2)
        atomic_write_text(self.root / name, payload, encoding="utf-8")

    def save_settings(self):
        self.settings["focus_ambient_mix"] = normalize_ambient_mix(self.settings.get("focus_ambient_mix"))
        self.settings["focus_ambient_presets"] = normalize_ambient_presets(
            self.settings.get("focus_ambient_presets")
        )
        raw_hidden_props = self.settings.get("focus_desk_props_hidden")
        valid_prop_keys = ("tea_cup", "pen_holder", "succulent", "vinyl_player")
        if isinstance(raw_hidden_props, (list, tuple, set)):
            seen_p: list[str] = []
            for p_item in raw_hidden_props:
                ps = str(p_item or "").strip()
                if ps in valid_prop_keys and ps not in seen_p:
                    seen_p.append(ps)
            self.settings["focus_desk_props_hidden"] = seen_p
        else:
            self.settings["focus_desk_props_hidden"] = []
        payload = _clone_json_value(self.settings)
        for secret_key in ("api_key", "tts_api_key", "asr_api_key"):
            secret = payload.get(secret_key)
            if isinstance(secret, str) and secret:
                payload[secret_key] = protect_secret(secret)
        self.write("settings.json", payload)

    @property
    def records(self):
        return self.chat_history.records

    def append(self, role, text, source="chat", sticker=None, *, archive_quote=None, now=None):
        stamp = (now or datetime.now()).isoformat(timespec="seconds")
        record = {"role": role, "text": text, "source": source, "time": stamp}
        if sticker:
            record["sticker"] = sticker
        if role == "user" and archive_quote:
            record["archive_quote"] = archive_quote
        self.chat_history.append(record)
