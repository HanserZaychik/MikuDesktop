"""Pace desktop bubbles, handle stream/reply routing, and play optional voice clips."""
import inspect
import math
import time

from PySide6.QtCore import QObject, Qt, QTimer

from api_protocol import normalize_emotion
from chat_stickers import CACHE, cache_sticker
from miku_core.contracts import controller_settings
from miku_core.dnd_policy import (
    build_dnd_snapshot,
    is_audio_suppressed,
    is_bubble_suppressed,
)
from miku_core.runtime_log import log_exception_throttled
from speech_pipeline import has_real_method


_EMOTION_DEFAULT_GESTURES: dict[str, str] = {
    "happy": "hop",
    "shy": "shy",
    "curious": "curious",
    "gentle": "nod",
}


def _extract_result_emotion(payload) -> str | None:
    if not isinstance(payload, dict):
        return None
    for key in ("ai_emotion", "emotion"):
        norm = normalize_emotion(payload.get(key))
        if norm is not None:
            return norm
    return None


def _fn_accepts_kwarg(fn, name: str) -> bool | None:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return None
    params = sig.parameters
    if name in params:
        return True
    return any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())


def _call_with_optional_emotion(fn, *args, emotion: str | None = None, **kwargs):
    if emotion is None:
        return fn(*args, **kwargs)
    accepts = _fn_accepts_kwarg(fn, "emotion")
    if accepts is True:
        return fn(*args, emotion=emotion, **kwargs)
    if accepts is False:
        return fn(*args, **kwargs)
    try:
        return fn(*args, emotion=emotion, **kwargs)
    except TypeError:
        return fn(*args, **kwargs)


def _apply_pet_emotion(c, emotion: str | None, *, duration: float = 4.6) -> bool:
    """安全驱动桌宠 AI 微表情：依次探测 pet.skin_pipeline / pet / pet.motion 的 set_ai_emotion，不存在时静默跳过。"""
    norm = normalize_emotion(emotion)
    if not norm or c.closing:
        return False
    pet = c.pet
    if pet is None:
        return False
    candidates = (
        getattr(pet, "skin_pipeline", None),
        pet,
        getattr(pet, "motion", None),
    )
    for target in candidates:
        if target is None or not has_real_method(target, "set_ai_emotion"):
            continue
        fn = getattr(target, "set_ai_emotion", None)
        if not callable(fn):
            continue
        try:
            fn(norm, duration=duration)
            return True
        except TypeError:
            try:
                fn(norm, duration)
                return True
            except TypeError:
                try:
                    fn(norm)
                    return True
                except Exception:
                    return False
        except Exception:
            return False
    return False


def normalize_vision_images(images) -> list[dict]:
    """将 dict 或 data URL 字符串列表规范化为 desktop_connection Vision 字典载荷（最多 3 张）。"""
    result: list[dict] = []
    for item in (images or ()):
        if len(result) >= 3:
            break
        if isinstance(item, dict):
            mime = str(item.get("mime") or "image/jpeg").strip().lower()
            raw_b64 = str(item.get("data_b64") or "").strip()
            if not raw_b64 and isinstance(item.get("data_url"), str):
                raw_b64 = item["data_url"].split(",", 1)[-1].strip()
            if raw_b64:
                result.append({"mime": mime, "data_b64": raw_b64, "name": str(item.get("name") or item.get("label") or "")})
        elif isinstance(item, str) and item.strip():
            raw = item.strip()
            mime = "image/jpeg"
            b64 = raw
            if raw.lower().startswith("data:") and ";base64," in raw[:64].lower():
                header, b64 = raw.split(",", 1)
                mime = header[5:].split(";", 1)[0].strip().lower() or "image/jpeg"
            if b64.strip():
                result.append({"mime": mime, "data_b64": b64.strip(), "name": ""})
    return result


def dispatch_stream_preview(updater, payload, delta: str, full_text: str):
    """兼容单参数 (text)/(payload)、双参数 (delta, full_text) 及 phase/thinking_chars 流式渲染回调签名。"""
    text_arg = full_text if full_text else delta
    has_phase_meta = isinstance(payload, dict) and ("phase" in payload or "thinking_chars" in payload)
    phase = str(payload.get("phase") or "answer") if has_phase_meta else "answer"
    thinking_chars = int(payload.get("thinking_chars") or 0) if has_phase_meta else 0
    try:
        sig = inspect.signature(updater)
        params = [
            p for p in sig.parameters.values()
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
        has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        accepts_phase = ("phase" in sig.parameters) or has_varkw
    except (TypeError, ValueError):
        params, has_varargs, accepts_phase = [], True, False
    if not has_varargs and len(params) == 1 and params[0].name in ("payload", "event", "data"):
        updater(payload)
    elif not has_varargs and len(params) >= 2 and params[0].name == "delta":
        updater(delta, full_text)
    elif has_phase_meta and accepts_phase:
        updater(text_arg, phase=phase, thinking_chars=thinking_chars)
    else:
        updater(text_arg)


def handle_stream_delta(c, payload):
    """接收 Bridge 流式打字机增量（含思考态与首块情绪）并安全转发给 Panel.update_stream_preview、桌宠微表情与流式分句 TTS。"""
    if c.closing or not c.chat_available:
        return
    phase = "answer"
    req_id = None
    emotion = None
    if isinstance(payload, dict):
        req_id = payload.get("id")
        if isinstance(req_id, int) and req_id <= c.discarded_request:
            return
        kind = payload.get("kind")
        if kind not in (None, "", "chat"):
            return
        delta = str(payload.get("delta") or "")
        full_text = str(payload.get("text") or "")
        phase = str(payload.get("phase") or "answer")
        emotion = _extract_result_emotion(payload)
    else:
        delta = str(payload or "")
        full_text = delta
    if emotion:
        _apply_pet_emotion(c, emotion, duration=5.0)
    if not delta and not full_text and phase != "thinking":
        return
    updater = getattr(c.panel, "update_stream_preview", None)
    if callable(updater):
        dispatch_stream_preview(updater, payload, delta, full_text)
    if phase == "answer" and full_text.strip() and not is_audio_suppressed(build_dnd_snapshot(c)):
        vm = getattr(c, "voice_manager", None)
        if vm is not None and callable(vm.feed_stream_delta):
            _call_with_optional_emotion(vm.feed_stream_delta, req_id, full_text, emotion=emotion, phase=phase)


def save_controller_chat_message(
    c,
    role,
    text,
    source="chat",
    *,
    sticker=None,
    archive_quote=None,
    thinking=None,
    offline=False,
    images_count=0,
):
    try:
        has_extra = bool(
            (isinstance(thinking, str) and thinking.strip())
            or offline
            or (int(images_count or 0) > 0)
        )
        if has_extra and hasattr(c.store, "chat_history") and hasattr(c.store.chat_history, "append"):
            stamp = c.local_now().isoformat(timespec="seconds")
            record = {"role": role, "text": text, "source": source, "time": stamp}
            if sticker:
                record["sticker"] = sticker
            if role == "user" and archive_quote:
                record["archive_quote"] = archive_quote
            if isinstance(thinking, str) and thinking.strip():
                record["thinking"] = thinking.strip()
            if offline:
                record["offline"] = True
            if role == "user" and int(images_count or 0) > 0:
                record["images_count"] = int(images_count)
            c.store.chat_history.append(record)
        else:
            c.store.append(role, text, source, sticker, archive_quote=archive_quote, now=c.local_now())
    except OSError:
        c.panel.chat_hint.setText(c.store.chat_history.warning or "聊天记录写入失败，请检查本地存储空间和文件权限。")
        return False
    c.panel.chat_hint.setText(c.store.chat_history.warning or "这里显示最近 30 条消息。")
    return True


def handle_bridge_reply(c, result):
    """统一处理 probe/status/voice/chat/proactive 回复、零闪烁落盘与离线配置引导。"""
    request_id = result.get("id")
    if c.closing or not c.chat_available or (isinstance(request_id, int) and request_id <= c.discarded_request):
        return
    kind = result.get("kind")
    set_prompt = getattr(c.panel, "set_ai_setup_prompt", None)
    if kind == "probe":
        if result.get("ok") and result.get("model"):
            greeting = " ".join(str(result.get("text") or "").split())[:60]
            if greeting:
                c.panel.status.setText(f"连接成功 · {result['model']} · Miku：「{greeting}」")
                if c.active_mode == "normal" and not is_bubble_suppressed(build_dnd_snapshot(c)):
                    c.pet.set_pose("happy", 3, gesture=False)
                    c.pet.bubble.say(greeting, 6)
            else:
                c.panel.status.setText(f"连接成功 · {result['model']}")
            if callable(set_prompt):
                set_prompt(False)
        else:
            c.panel.status.setText(result.get("error", "未收到模型确认，请检查连接。"))
            if callable(set_prompt):
                set_prompt(True)
        return
    if c.active_mode == "sing" and kind not in ("chat", "status"):
        return
    had_stream_preview = False
    if kind == "chat":
        checker = getattr(c.panel, "has_active_stream_preview", None)
        had_stream_preview = bool(result.get("ok") and result.get("text") and callable(checker) and checker())
        c.panel.finish_quoted_turn(request_id, failed=not result.get("ok"))
    if kind == "status":
        if result.get("ok"):
            text = result.get("text") or "已读取对话配置 · 发送一句话即可连接模型"
            c.panel.status.setText(text)
            if callable(set_prompt):
                set_prompt(any(tok in text for tok in ("未配置", "未连接", "离线")))
        else:
            c.panel.status.setText(result.get("error", "暂未连接"))
            if callable(set_prompt):
                set_prompt(True)
        return
    if kind == "voice":
        allowed = not is_audio_suppressed(build_dnd_snapshot(c))
        if c.voice_origin == "proactive":
            allowed = allowed and c.unsolicited_allowed()
        if result.get("ok") and result.get("audio_path") and allowed and c.store.settings["voice"]:
            c.play_voice(result["audio_path"])
        elif not result.get("ok"):
            c.panel.status.setText("文字已收到，语音暂时不可用。")
        return
    if result.get("ok") and result.get("text"):
        try:
            c.delivery.start(result, stream_preview_shown=had_stream_preview)
        except TypeError:
            c.delivery.start(result)
        if kind == "chat":
            checker = getattr(c.panel, "has_active_stream_preview", None)
            if not had_stream_preview or (callable(checker) and checker()):
                c._clear_stream_preview()
            llm_mems = result.get("memories")
            if isinstance(llm_mems, list) and llm_mems:
                shell = getattr(c, "shell", None)
                cap_fn = getattr(shell, "capture_chat_memory", None) if shell is not None else None
                if callable(cap_fn):
                    last_payload = getattr(c, "_last_chat_payload", None) or {}
                    user_text = str(last_payload.get("text") or "").strip()
                    try:
                        cap_fn(user_text, llm_memories=llm_mems)
                    except TypeError:
                        pass
        if callable(set_prompt):
            set_prompt(bool(result.get("offline")))
    else:
        if kind == "chat":
            c._clear_stream_preview()
        error = result.get("error", "暂时没有连上聊天模型。")
        c.panel.status.setText(error)
        if callable(set_prompt):
            set_prompt(True)
        c.pet.set_pose("thinking", 3)
        if kind == "proactive" and c.last_event:
            if c.unsolicited_allowed():
                c.pet.bubble.say(c.last_event.fallback)
        elif c.active_mode == "normal" and not is_bubble_suppressed(build_dnd_snapshot(c)):
            c.pet.bubble.say("我还在这里，只是聊天连接暂时没跟上。可以在设置里检查连接。")
    c.last_event = None


class ReplyDelivery(QObject):
    VOICE_WAIT_MS = 6000

    def __init__(self, controller):
        super().__init__(controller if isinstance(controller, QObject) else None)
        self.controller = controller
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.timeout.connect(self._next)
        self.voice_timer = QTimer(self)
        self.voice_timer.setSingleShot(True)
        self.voice_timer.timeout.connect(self.discard_voice)
        self.ident = None
        self.voice_pending = set()
        self.audio = {}
        self.text_due = None
        self.cancel()

    @property
    def active(self):
        """Includes a scheduled bubble and a bubble still waiting for its voice."""
        return self.index < len(self.parts)

    def _clear_voice(self):
        self.voice_timer.stop()
        if self.voice_pending:
            self.controller.bridge.cancel_voice(self.ident)
        self.voice_pending.clear()
        self.audio.clear()

    def cancel(self):
        self._clear_voice()
        self.timer.stop()
        self.ident = None
        self.parts = []
        self.index = 0
        self.gesture = None
        self.emotion = None
        self.action_proposal = None
        self.text_due = None
        self.thinking = ""
        self.offline = False
        self._stream_commit = False
        self._full_text = ""
        self._pre_saved_indices = set()
        self._thinking_saved = False
        self._delivered_any = False
        self._song_mentions_recorded = False

    def discard_voice(self):
        """Continue the text timeline when reading is disabled or is too slow."""
        # A single-shot timer is already inactive when its timeout fires.
        resume = self.index in self.voice_pending
        waiting = resume and not self.timer.isActive()
        self._clear_voice()
        if waiting:
            self.timer.start(0)
        elif self.timer.isActive() and self.text_due is not None:
            self.timer.start(max(0, math.ceil(1000*(self.text_due - time.monotonic()))))
        self.text_due = None

    def start(self, result, *, stream_preview_shown=False):
        self.cancel()
        self.source = "proactive" if result.get("kind") == "proactive" else "chat"
        self.ident = result.get("id")
        self.gesture = result.get("gesture")
        self.emotion = _extract_result_emotion(result)
        self.thinking = str(result.get("thinking") or "").strip() if self.source == "chat" else ""
        self.offline = bool(result.get("offline"))
        self._full_text = str(result.get("text") or "").strip()
        self.action_proposal = result.get("action_proposal") if self.source == "chat" else None
        if self.emotion:
            _apply_pet_emotion(self.controller, self.emotion, duration=4.8)
        parts = result.get("parts")
        self.parts = parts if isinstance(parts, list) and parts else [{"type": "text", "text": result["text"]}]
        self.advertised = "voice_parts" in result
        self.voice_pending.update(i for i in result.get("voice_parts", [])
                                  if type(i) is int and 0 <= i < len(self.parts))
        self._stream_commit = bool(stream_preview_shown and self.source == "chat" and not self.voice_pending)
        self._next()
        if self.voice_pending:
            self.controller.bridge.prepare_voice(self.ident)
        elif self.source in ("chat", "proactive") and self._full_text:
            snap = build_dnd_snapshot(self.controller)
            if not is_audio_suppressed(snap):
                vm = getattr(self.controller, "voice_manager", None)
                if (
                    self.source == "chat"
                    and vm is not None
                    and vm.has_stream_turn(self.ident)
                ):
                    _call_with_optional_emotion(vm.finish_stream_speech, self.ident, self._full_text, emotion=self.emotion)
                else:
                    # 高频互动走离线语音包，AI 自由聊天与主动搭话按需走独立实时动态 TTS（服务未开/失败完全静默）
                    can_speak = True
                    if self.source == "proactive":
                        can_speak = bool(self.controller.unsolicited_allowed())
                        if can_speak:
                            checker = vm.has_realtime_tts if vm is not None else None
                            if callable(checker):
                                try:
                                    can_speak = bool(checker(source="proactive"))
                                except TypeError:
                                    can_speak = bool(checker())
                            elif isinstance(checker, bool):
                                can_speak = checker
                            else:
                                can_speak = bool(self.controller.voice_allowed())
                    if can_speak:
                        speak_fn = getattr(self.controller, "speak_chat_reply", None)
                        if callable(speak_fn):
                            if self.emotion and _fn_accepts_kwarg(speak_fn, "emotion") is True:
                                speak_fn(self._full_text, source=self.source, emotion=self.emotion)
                            else:
                                set_pending = getattr(vm, "set_pending_emotion", None) if vm is not None else None
                                if self.emotion and callable(set_pending):
                                    set_pending(self.emotion)
                                    try:
                                        speak_fn(self._full_text, source=self.source)
                                    finally:
                                        set_pending(None)
                                else:
                                    _call_with_optional_emotion(
                                        speak_fn,
                                        self._full_text,
                                        emotion=self.emotion,
                                        source=self.source,
                                    )

    def _will_use_realtime_tts(self, text: str = "") -> bool:
        """判断当前回复是否将交由实时动态 TTS 异步朗读，用于避免先静音空张嘴再二次张嘴。"""
        c = self.controller
        if self.voice_pending or self.source not in ("chat", "proactive"):
            return False
        if is_audio_suppressed(build_dnd_snapshot(c)):
            return False
        sample = (self._full_text or text or "").strip()
        if not sample:
            return False
        if self.source == "proactive" and not c.unsolicited_allowed():
            return False
        vm = getattr(c, "voice_manager", None)
        if vm is not None:
            checker = vm.has_realtime_tts
            if callable(checker):
                try:
                    enabled = bool(checker(source=self.source))
                except TypeError:
                    enabled = bool(checker())
            elif isinstance(checker, bool):
                enabled = checker
            else:
                enabled = False
            if not enabled:
                return False
            return bool(vm.will_speak_text(sample))
        settings = controller_settings(c)
        tts_mode = str(settings.get("tts_mode", "off") or "off").strip().lower()
        return tts_mode in ("local", "api") and bool(c.voice_allowed())

    def voice_ready(self, result):
        i = result.get("index")
        if result.get("id") != self.ident or type(i) is not int or i not in self.voice_pending:
            return
        if result.get("ok") and isinstance(result.get("audio_path"), str):
            self.audio[i] = result["audio_path"]
            self.voice_pending.discard(i)
        else:
            self.voice_pending.difference_update([ix for ix in self.voice_pending if ix >= i])
        if self.voice_timer.isActive() and i == self.index:
            self.voice_timer.stop()
            self._next()

    def _next(self):
        c = self.controller
        self.text_due = None
        if (c.closing or not c.chat_available
                or (self.source == "proactive" and not c.unsolicited_allowed())):
            self.cancel()
            return
        index = self.index
        if index >= len(self.parts):
            return
        snap = build_dnd_snapshot(c)
        visible = c.active_mode == "normal" and not is_bubble_suppressed(snap)
        if is_audio_suppressed(snap) or not c.voice_allowed():
            self._clear_voice()
        if index in self.voice_pending:
            self.voice_timer.start(self.VOICE_WAIT_MS)
            return

        part = self.parts[index]
        self.index += 1
        path = self.audio.pop(index, None)
        delivered, duration = self._present(part, visible, path) if isinstance(part, dict) else (False, 0.)
        if delivered:
            self._delivered_any = True
            c.bridge.presented(self.ident, index)
        if self.index < len(self.parts):
            following = self.parts[self.index]
            delay = following.get("delay_ms") if isinstance(following, dict) else None
            delay = max(0, min(delay, 10000)) if type(delay) is int else 1000
            if delivered and visible and not (c.panel.isVisible() and c.panel.tabs.currentIndex() == 0):
                reading_ms = 1900 if part["type"] == "sticker" else min(4200, 1100 + 48 * len(part["text"]))
                delay = max(delay, reading_ms)
            if duration*1000 > delay:
                self.text_due = time.monotonic() + delay/1000
                delay = math.ceil(duration*1000)
            self.timer.start(delay)
        else:
            if self._delivered_any:
                self._record_song_mentions()
            if self.action_proposal is not None:
                proposal, self.action_proposal = self.action_proposal, None
                if proposal.get("type") == "sing_mode":
                    song_query = str(proposal.get("song_query") or "").strip()
                    played_local = False
                    if song_query:
                        music = getattr(c, "music", None)
                        play_by_query = getattr(music, "play_local_cover_by_query", None) if music is not None else None
                        if callable(play_by_query):
                            try:
                                played_local = bool(play_by_query(song_query))
                            except Exception:
                                played_local = False
                    if not played_local and hasattr(c, "trigger_chat_sing_mode"):
                        c.trigger_chat_sing_mode()
                elif hasattr(c.panel, "show_action_proposal"):
                    c.panel.show_action_proposal(proposal)

    def _record_song_mentions(self):
        """回复交付完毕后登记正文中提及的曲目冷却，防止未切歌时反复复读。"""
        if self._song_mentions_recorded or self.source not in ("chat", "proactive"):
            return
        text = (self._full_text or "").strip()
        if not text:
            return
        self._song_mentions_recorded = True
        c = self.controller
        now = time.monotonic()
        ds = getattr(c, "desktop_state", None)
        if ds is None or not has_real_method(ds, "note_reply_text"):
            return
        try:
            matched = ds.note_reply_text(text, now)
        except Exception as exc:
            log_exception_throttled(
                "chat_delivery",
                "note_reply_song_mention",
                exc,
                context="记录回复提及曲目冷却失败",
                interval=60.0,
            )
            return
        if not isinstance(matched, (list, tuple, set)) or not matched:
            return
        engine = getattr(c, "engine", None)
        if engine is None or not has_real_method(engine, "mark_song_mentioned"):
            return
        for title in matched:
            if not isinstance(title, str) or not title.strip():
                continue
            try:
                engine.mark_song_mentioned(title, now)
            except Exception as exc:
                log_exception_throttled(
                    "chat_delivery",
                    "engine_mark_song_mentioned",
                    exc,
                    context="同步行为引擎曲目冷却失败",
                    interval=60.0,
                )

    def _save_assistant(self, text, *, sticker=None, thinking=None, offline=False):
        c = self.controller
        if thinking or offline:
            try:
                return c.save_chat_message(
                    "assistant",
                    text,
                    self.source,
                    sticker=sticker,
                    thinking=thinking,
                    offline=offline,
                )
            except TypeError:
                pass
        return c.save_chat_message("assistant", text, self.source, sticker=sticker)

    def _status_text(self, saved: bool) -> str:
        if not saved:
            return "已收到 Miku 的回复，暂未写入聊天记录。"
        if self.offline:
            return "● 离线陪伴模式 · 配置 AI API 可解锁完整对话"
        return "● 已连接你的 Miku · 继续聊吧"

    def _present(self, part, visible, path):
        c = self.controller
        part_index = self.index - 1
        sticker = None

        # 流式预览已展示正文时，首帧一次性平滑落盘完整文字并收起预览槽，彻底消除闪烁与正文蒸发感；
        # 桌面头顶气泡仍按原有分段节奏逐句温柔播报。
        if self._stream_commit and self.index == 1:
            text_indices = [
                i for i, item in enumerate(self.parts)
                if isinstance(item, dict)
                and item.get("type") == "text"
                and isinstance(item.get("text"), str)
                and item["text"].strip()
            ]
            if text_indices:
                combined = "\n".join(self.parts[i]["text"].strip() for i in text_indices)
                pre_saved = self._save_assistant(
                    combined,
                    thinking=self.thinking or None,
                    offline=self.offline,
                )
                self._thinking_saved = True
                if pre_saved:
                    self._pre_saved_indices.update(text_indices)
                c.panel.redraw()
                c.panel.status.setText(self._status_text(pre_saved))

        if part.get("type") == "text":
            text = part.get("text")
            if not isinstance(text, str) or not text.strip():
                return False, 0.
        elif part.get("type") == "sticker":
            sticker = cache_sticker(
                part.get("path"),
                c.store.settings.get("bot_root", ""),
                c.store.root,
                sticker_dir=c.store.settings.get("sticker_dir", ""),
            )
            if not sticker:
                return False, 0.
            label = part.get("label")
            text = "[表情] " + (label.strip()[:100] if isinstance(label, str) and label.strip() else "Miku")
        else:
            return False, 0.

        if part_index in self._pre_saved_indices and sticker is None:
            saved = True
        else:
            thinking_arg = self.thinking if (sticker is None and self.thinking and not self._thinking_saved) else None
            saved = self._save_assistant(
                text,
                sticker=sticker,
                thinking=thinking_arg,
                offline=self.offline,
            )
            if sticker is None and thinking_arg:
                self._thinking_saved = True
            c.panel.redraw()
            c.panel.status.setText(self._status_text(saved))
        duration = 0.
        if visible:
            if self.index == 1:
                self._react()
            if sticker:
                c.pet.bubble.show_sticker(c.store.root / CACHE / sticker, text)
            else:
                # Playback, the mouth clock and the matching text start in the
                # same Qt callback. A later clip can never replace this one early.
                if path and not is_audio_suppressed(build_dnd_snapshot(c)):
                    duration = c.play_voice(path) or 0.
                waiting_realtime_tts = (not path) and self._will_use_realtime_tts(text)
                if waiting_realtime_tts:
                    animate = False
                else:
                    animate = not duration and (self.advertised or not c.store.settings["voice"] or c.paused)
                seconds = max(duration + .15, min(30, max(10, len(text)*.24))) if duration else None
                c.pet.bubble.say(text, seconds, animate_mouth=animate)
        return saved or visible, duration

    def _react(self):
        c = self.controller
        if c.paused or c.pet.press is not None or c.pet.dragging or c.feedback_action is not None:
            return
        gesture = self.gesture
        if not gesture and self.emotion in _EMOTION_DEFAULT_GESTURES:
            gesture = _EMOTION_DEFAULT_GESTURES[self.emotion]
        expression = "happy" if gesture in ("greet", "hop") else "thinking" if gesture == "curious" else "idle"
        c.pet.set_pose(expression, 2.5, gesture=False)
        if gesture in ("nod", "hop", "bow", "shy", "greet", "curious"):
            c.pet.perform_action(gesture)
