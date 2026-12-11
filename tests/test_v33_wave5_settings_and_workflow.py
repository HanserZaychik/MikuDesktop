# -*- coding: utf-8 -*-
"""MikuDesktop v3.3 Wave 5C 单元测试：简洁/高级双视图、语音一键复用对话 API、白噪音微面板与零标题读取会议免打扰。"""
from __future__ import annotations

import ast
from datetime import datetime
import importlib.util
import json
import os
from pathlib import Path
import re
import struct
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import asr_engine
from context_awareness import (
    ContextAwarenessMonitor,
    classify_process_name,
    poll_controller_context_and_companion,
    poll_controller_meeting_dnd,
)
from miku_core.meeting_dnd import (
    EXIT_HYSTERESIS_SECONDS,
    IM_MEETING_PROCESSES,
    MEETING_DND_CONSENT_TEXT,
    MEETING_DND_CONSENT_TITLE,
    STRONG_MEETING_RECORDING_PROCESSES,
    MeetingDndMonitor,
    evaluate_meeting_dnd_snapshot,
)
import native
from settings_store import DEFAULT_AMBIENT_PRESETS, DEFAULTS, Store
import voice_engine

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication, QLineEdit, QMessageBox, QScrollArea
    import chat_panel
    import main
    from miku_ui.focus_ambient_popover import FocusAmbientPopover
    from miku_ui.settings.voice_asr_sing_logic import resolve_chat_api_audio_preset


FORBIDDEN_SENSITIVE_APIS = (
    "GetWindowTextW",
    "GetWindowTextA",
    "InternalGetWindowText",
    "SetWindowsHookEx",
    "WH_KEYBOARD_LL",
    "WH_MOUSE_LL",
    "GetAsyncKeyState",
)


def _make_fake_wav_bytes() -> bytes:
    pcm = b"\x00\x00" * 1600
    data_len = len(pcm)
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + data_len,
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        16000,
        32000,
        2,
        16,
        b"data",
        data_len,
    )
    return header + pcm


def _pump_until(app: QApplication, predicate, timeout_ms: int = 2500) -> bool:
    deadline = time.monotonic() + timeout_ms / 1000.0
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(predicate())


class Wave5PrivacyAstAndStoreTests(unittest.TestCase):
    """AST/正则隐私零泄露审计、settings_store 新键与纯内存 MeetingDndMonitor 状态机测试。"""

    def test_ast_and_regex_privacy_zero_window_title_zero_disk_io_zero_qt(self):
        forbidden_lower = {name.lower() for name in FORBIDDEN_SENSITIVE_APIS}
        forbidden_io_modules = {"sqlite3", "shelve", "pickle"}
        forbidden_io_calls = {"open", "write_text", "write_bytes"}

        for rel in ("miku_core/meeting_dnd.py", "native.py", "context_awareness.py"):
            src = (ROOT / rel).read_text(encoding="utf-8")
            for api in FORBIDDEN_SENSITIVE_APIS:
                self.assertIsNone(
                    re.search(re.escape(api), src, flags=re.IGNORECASE),
                    f"{rel} 严禁出现任何敏感 API 标识: {api}",
                )
            tree = ast.parse(src)
            for node in ast.walk(tree):
                if isinstance(node, ast.Name):
                    self.assertNotIn(node.id.lower(), forbidden_lower, f"{rel} 禁止引用 {node.id}")
                    self.assertNotIn(node.id, forbidden_io_calls, f"{rel} 禁止磁盘写/读调用 {node.id}")
                elif isinstance(node, ast.Attribute):
                    self.assertNotIn(node.attr.lower(), forbidden_lower, f"{rel} 禁止属性 {node.attr}")
                    self.assertNotIn(node.attr, forbidden_io_calls, f"{rel} 禁止属性 I/O {node.attr}")
                elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                    low = node.value.lower()
                    for bad in forbidden_lower:
                        self.assertNotIn(bad, low, f"{rel} 字符串常量不得含 {bad}")
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        self.assertNotIn(top, forbidden_io_modules, f"{rel} 禁止导入 {top}")
                        if rel == "miku_core/meeting_dnd.py":
                            self.assertNotEqual(top, "PySide6", "meeting_dnd.py 必须 0 PySide6")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    top = node.module.split(".")[0]
                    self.assertNotIn(top, forbidden_io_modules, f"{rel} 禁止导入 {top}")
                    if rel == "miku_core/meeting_dnd.py":
                        self.assertNotEqual(top, "PySide6", "meeting_dnd.py 必须 0 PySide6")

    def test_settings_store_7_new_keys_defaults_normalization_and_roundtrip(self):
        self.assertEqual(DEFAULTS["settings_view_mode"], "simple")
        self.assertIs(DEFAULTS["tts_reuse_chat_api"], False)
        self.assertIs(DEFAULTS["asr_reuse_chat_api"], False)
        self.assertIs(DEFAULTS["meeting_auto_dnd"], False)
        self.assertIs(DEFAULTS["meeting_dnd_include_im"], True)
        self.assertIs(DEFAULTS["memory_embedding_enabled"], False)
        self.assertEqual(DEFAULTS["memory_embedding_model"], "")

        with tempfile.TemporaryDirectory(prefix="miku-v33w5-store-") as td:
            root = Path(td)
            # 非法值严格归一化回默认
            (root / "settings.json").write_text(
                json.dumps({
                    "settings_view_mode": "invalid_mode",
                    "tts_reuse_chat_api": "yes",
                    "asr_reuse_chat_api": 1,
                    "meeting_auto_dnd": "true",
                    "meeting_dnd_include_im": 0,
                    "memory_embedding_enabled": "on",
                    "memory_embedding_model": 12345,
                }),
                encoding="utf-8",
            )
            store = Store(root)
            self.assertEqual(store.settings["settings_view_mode"], "simple")
            self.assertIs(store.settings["tts_reuse_chat_api"], False)
            self.assertIs(store.settings["asr_reuse_chat_api"], False)
            self.assertIs(store.settings["meeting_auto_dnd"], False)
            self.assertIs(store.settings["meeting_dnd_include_im"], True)
            self.assertIs(store.settings["memory_embedding_enabled"], False)
            self.assertEqual(store.settings["memory_embedding_model"], "")

            # 正常值持久化往返
            store.update(
                {
                    "settings_view_mode": "advanced",
                    "tts_reuse_chat_api": True,
                    "asr_reuse_chat_api": True,
                    "meeting_auto_dnd": True,
                    "meeting_dnd_include_im": False,
                    "memory_embedding_enabled": True,
                    "memory_embedding_model": "  text-embedding-3-small  ",
                },
                save=True,
            )
            reloaded = Store(root)
            self.assertEqual(reloaded.settings["settings_view_mode"], "advanced")
            self.assertIs(reloaded.settings["tts_reuse_chat_api"], True)
            self.assertIs(reloaded.settings["asr_reuse_chat_api"], True)
            self.assertIs(reloaded.settings["meeting_auto_dnd"], True)
            self.assertIs(reloaded.settings["meeting_dnd_include_im"], False)
            self.assertIs(reloaded.settings["memory_embedding_enabled"], True)
            self.assertEqual(reloaded.settings["memory_embedding_model"], "text-embedding-3-small")

    def test_native_process_and_mic_readers_and_meeting_dnd_state_machine(self):
        # 1) Windows 实测 running_process_names 纯内存枚举返回当前 python 进程
        if os.name == "nt":
            procs = native.running_process_names()
            self.assertIsInstance(procs, frozenset)
            self.assertGreater(len(procs), 0)
            self.assertIn(Path(sys.executable).name.lower(), procs)
            mics = native.microphone_active_process_names()
            self.assertIsInstance(mics, frozenset)

        # 2) 非 Windows 安全回退空集合
        with patch.object(native, "IS_WINDOWS", False):
            self.assertEqual(native.running_process_names(), frozenset())
            self.assertEqual(native.microphone_active_process_names(), frozenset())

        # 3) 模拟只读注册表 ConsentStore\microphone\NonPackaged 解析
        fake_keys = {
            r"C:#Program Files#Feishu#Feishu.exe": {"LastUsedTimeStart": 133500000, "LastUsedTimeStop": 0},
            r"C:#Program Files#DingTalk#DingTalk.exe": {"LastUsedTimeStart": 133400000, "LastUsedTimeStop": 133409999},
            r"C:#Apps#Unused#Teams.exe": {"LastUsedTimeStart": 0, "LastUsedTimeStop": 0},
        }
        key_names = list(fake_keys.keys())

        class _FakeRegKey:
            def __init__(self, name):
                self.name = name

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        fake_winreg = SimpleNamespace(
            HKEY_CURRENT_USER=1,
            KEY_READ=0x20019,
            OpenKey=lambda _hive, subkey, _res=0, _acc=0: _FakeRegKey(subkey),
            EnumKey=lambda k, idx: key_names[idx] if idx < len(key_names) else (_ for _ in ()).throw(OSError("eof")),
            QueryValueEx=lambda k, val: (
                (fake_keys[k.name][val], 11)
                if k.name in fake_keys and val in fake_keys[k.name]
                else (_ for _ in ()).throw(OSError("missing"))
            ),
        )
        with patch.object(native, "IS_WINDOWS", True), patch.dict(sys.modules, {"winreg": fake_winreg}):
            active_mics = native.microphone_active_process_names()
        self.assertEqual(active_mics, frozenset({"feishu.exe"}))

        # 4) 白名单覆盖核验
        self.assertTrue({"wemeetapp.exe", "zoom.exe", "obs64.exe", "bandicam.exe"} <= STRONG_MEETING_RECORDING_PROCESSES)
        self.assertTrue({"dingtalk.exe", "feishu.exe", "lark.exe", "ms-teams.exe", "teams.exe", "wxwork.exe"} <= IM_MEETING_PROCESSES)

        # 5) MeetingDndMonitor：一级强信号直触 + 二级常驻 IM 无麦不误触/有麦触发 + 5.0 秒离开迟滞防抖
        procs_box = [set()]
        mics_box = [set()]
        mic_reads = [0]

        def _read_procs():
            return frozenset(procs_box[0])

        def _read_mics():
            mic_reads[0] += 1
            return frozenset(mics_box[0])

        mon = MeetingDndMonitor(process_reader=_read_procs, mic_reader=_read_mics)

        # 默认未开启：永不激活
        procs_box[0] = {"wemeetapp.exe"}
        self.assertFalse(mon.poll(10.0, enabled=False))

        # 一级强信号（腾讯会议）直接命中且无需查麦克风注册表
        self.assertTrue(mon.poll(10.0, enabled=True, include_im=False))
        self.assertEqual(mon.kind, "meeting")
        self.assertEqual(mic_reads[0], 0)

        # 进程离开：5.0s 迟滞期内保持免打扰
        procs_box[0] = set()
        self.assertTrue(mon.poll(12.0, enabled=True))  # absent_since = 12.0
        self.assertTrue(mon.poll(16.9, enabled=True))  # elapsed = 4.9 < 5.0
        # 若在迟滞期内重新回到 OBS 录屏，立即续期不退出
        procs_box[0] = {"obs64.exe"}
        self.assertTrue(mon.poll(16.95, enabled=True))
        self.assertEqual(mon.kind, "recording")

        # 再次离开并满 5.0 秒 -> 平滑退出
        procs_box[0] = set()
        self.assertTrue(mon.poll(20.0, enabled=True))  # absent_since = 20.0
        self.assertTrue(mon.poll(24.99, enabled=True))
        self.assertFalse(mon.poll(25.0, enabled=True))
        self.assertEqual(mon.kind, "")
        self.assertEqual(EXIT_HYSTERESIS_SECONDS, 5.0)

        # 二级常驻 IM：仅后台运行无占麦 -> 绝不误静音！
        procs_box[0] = {"feishu.exe", "dingtalk.exe", "wxwork.exe"}
        mics_box[0] = set()
        self.assertFalse(mon.poll(30.0, enabled=True, include_im=True))
        self.assertGreaterEqual(mic_reads[0], 1)

        # 二级常驻 IM 占麦 + include_im=False -> 不触发
        mics_box[0] = {"feishu.exe"}
        self.assertFalse(mon.poll(31.0, enabled=True, include_im=False))

        # 二级常驻 IM 占麦 + include_im=True -> 精准触发
        self.assertTrue(mon.poll(32.0, enabled=True, include_im=True))
        self.assertEqual(mon.kind, "im_mic")

        # 挂断麦克风后满 5 秒退出（即便飞书仍常驻后台）
        mics_box[0] = set()
        self.assertTrue(mon.poll(40.0, enabled=True, include_im=True))
        self.assertTrue(mon.poll(44.9, enabled=True, include_im=True))
        self.assertFalse(mon.poll(45.0, enabled=True, include_im=True))

        # 纯函数评估校验
        self.assertEqual(evaluate_meeting_dnd_snapshot(["OBS64.EXE"], []).kind, "recording")
        self.assertFalse(evaluate_meeting_dnd_snapshot(["teams.exe"], []).hit)
        self.assertEqual(evaluate_meeting_dnd_snapshot(["teams.exe"], ["teams.exe"]).kind, "im_mic")


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop PySide6 environment")
class Wave5SettingsVoicePopoverAndDndQtTests(unittest.TestCase):
    """覆盖双视图与零溢出红线、语音复用零明文拷贝、无焦点白噪音微面板与会议免打扰无损恢复。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyleSheet(main.STYLE)

    def setUp(self):
        self.temp = self.enterContext(
            tempfile.TemporaryDirectory(prefix="miku-v33w5-qt-", dir=Path(__file__).parent)
        )
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        args = SimpleNamespace(
            data_dir=Path(self.temp),
            offline=True,
            smoke_test=True,
            show_panel=False,
        )
        self.c = main.Controller(self.app, args, local_now=lambda: datetime(2026, 11, 20, 14, 0))
        self.c.tick_timer.stop()
        self.c.pet.timer.stop()
        self.addCleanup(self._dispose)

    def _dispose(self):
        c = self.c
        c.shutdown()
        self.app.removeNativeEventFilter(c.hotkey)
        for widget in (
            c.pet.bubble,
            c.pet,
            c.panel,
            c.menu,
            c.action_picker,
            c.motion_preview,
            c.focus_dialog,
            getattr(c, "focus_ambient_popover", None),
        ):
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        c.deleteLater()
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    # ---- 1. C15-1：简洁/高级双视图、双向同步、新开关隐私确认与 450x580 / 490x690 零溢出红线 ----

    def test_dual_view_switching_bidirectional_sync_new_switches_and_geometry_redlines(self):
        c, p = self.c, self.c.panel
        p.tabs.setCurrentIndex(1)
        p.show()
        self.app.processEvents()

        # 默认进入「常用精简」视图，顶部切换条高度 <= 28px，不标脏
        self.assertEqual(p.settings_view_stack.currentIndex(), 0)
        self.assertTrue(p.settings_simple_btn.isChecked())
        self.assertFalse(p.settings_advanced_btn.isChecked())
        self.assertLessEqual(p.settings_mode_bar.height(), 28)
        self.assertFalse(p.has_unsaved_settings())

        # SimpleSettingsView 控件全部挂有防滚轮守卫
        sv = p.simple_settings_view
        for w in (sv.skin_choice, sv.size_slider, sv.chat_backend, sv.focus_ambient, sv.focus_ambient_volume):
            self.assertTrue(bool(w.property("_miku_no_wheel_guarded")), f"精简页控件缺少滚轮守卫: {w}")

        # 双向同步：在精简页修改模型、白噪音与体型 -> 主控件即时联动且标脏
        sv.size_slider.setValue(312)
        self.assertEqual(p.size.value(), 312)
        sv.api_model.setText("gpt-4o-mini")
        self.assertEqual(p.api_model.text(), "gpt-4o-mini")
        sv.focus_ambient.setCurrentIndex(sv.focus_ambient.findData("rain"))
        self.assertEqual(p.focus_ambient.currentData(), "rain")
        sv.focus_ambient_volume.setValue(55)
        self.assertEqual(p.focus_ambient_volume.value(), 55)
        self.assertTrue(p.has_unsaved_settings())

        # 还原后精简页同步复位且清除脏态
        p.revert_unsaved_settings()
        self.assertFalse(p.has_unsaved_settings())
        self.assertEqual(sv.size_slider.value(), p.size.value())
        self.assertEqual(sv.api_model.text(), "")
        self.assertEqual(sv.focus_ambient.currentData(), "off")

        # 点击底部「展开全部 5 页签高级设置 →」切入高级视图并持久化偏好，不标脏
        sv.expand_advanced_button.click()
        self.app.processEvents()
        self.assertEqual(p.settings_view_stack.currentIndex(), 1)
        self.assertTrue(p.settings_advanced_btn.isChecked())
        self.assertEqual(c.store.settings["settings_view_mode"], "advanced")
        self.assertFalse(p.has_unsaved_settings())

        # 切回常用精简
        p.settings_simple_btn.click()
        self.app.processEvents()
        self.assertEqual(p.settings_view_stack.currentIndex(), 0)
        self.assertEqual(c.store.settings["settings_view_mode"], "simple")

        # 兼容桥：显式调用 p.settings_tabs.setCurrentIndex(0) 自动切至高级页且不标脏、不覆盖用户持久化偏好
        p.settings_tabs.setCurrentIndex(0)
        self.app.processEvents()
        self.assertEqual(p.settings_view_stack.currentIndex(), 1)
        self.assertFalse(p.has_unsaved_settings())

        # Tab 0 会议免打扰首次勾选弹隐私确认窗（取消回退不标脏，确认保持勾选）
        recorded_boxes = []

        class _FakeBox:
            Information = QMessageBox.Information
            AcceptRole = QMessageBox.AcceptRole
            RejectRole = QMessageBox.RejectRole
            action = "cancel"

            def __init__(self, parent=None):
                self.buttons = []
                self._clicked = None
                recorded_boxes.append(self)

            def setIcon(self, _icon):
                pass

            def setWindowTitle(self, title):
                self.title = title

            def setText(self, text):
                self.text = text

            def addButton(self, label, role):
                btn = SimpleNamespace(label=label, role=role)
                self.buttons.append(btn)
                return btn

            def setDefaultButton(self, btn):
                self.default_btn = btn

            def exec(self):
                want = "确认开启" if self.action == "confirm" else "取消"
                self._clicked = next(b for b in self.buttons if b.label == want)
                return 0

            def clickedButton(self):
                return self._clicked

        with patch.object(chat_panel, "QMessageBox", _FakeBox):
            _FakeBox.action = "cancel"
            p.meeting_auto_dnd.click()
            self.assertEqual(len(recorded_boxes), 1)
            self.assertEqual(recorded_boxes[-1].title, MEETING_DND_CONSENT_TITLE)
            self.assertEqual(recorded_boxes[-1].text, MEETING_DND_CONSENT_TEXT)
            self.assertIn("白名单", recorded_boxes[-1].text)
            self.assertFalse(p.meeting_auto_dnd.isChecked())
            self.assertFalse(p.meeting_dnd_include_im.isEnabled())
            self.assertFalse(p.has_unsaved_settings())

            _FakeBox.action = "confirm"
            p.meeting_auto_dnd.click()
            self.assertTrue(p.meeting_auto_dnd.isChecked())
            self.assertTrue(p.meeting_dnd_include_im.isEnabled())
            self.assertTrue(p.has_unsaved_settings())

        # Tab 1 手账向量检索折叠展开与保存
        p.settings_tabs.setCurrentIndex(1)
        self.app.processEvents()
        self.assertFalse(p.memory_embedding_box.isVisible())
        p.memory_embedding_enabled.setChecked(True)
        self.app.processEvents()
        self.assertTrue(p.memory_embedding_box.isVisible())
        p.memory_embedding_model.setText("BAAI/bge-m3")
        p.sing_stage_fx.setChecked(False)
        self.assertTrue(p.save(refresh_connection=False))
        reloaded = Store(c.store.root)
        self.assertTrue(reloaded.settings["meeting_auto_dnd"])
        self.assertTrue(reloaded.settings["memory_embedding_enabled"])
        self.assertEqual(reloaded.settings["memory_embedding_model"], "BAAI/bge-m3")
        self.assertFalse(reloaded.settings["sing_stage_fx"])

        # 450×580 最小窗：精简页与全部 5 个高级页签（含新开关展开态）严格零水平溢出
        p.resize(450, 580)
        p.set_settings_view_mode("simple", persist=False)
        self.app.processEvents()
        self.assertEqual(
            p.simple_settings_view.scroll_area.horizontalScrollBar().maximum(),
            0,
            "450x580 下「常用精简」视图出现水平滚动条",
        )
        p.tts_mode.setCurrentIndex(p.tts_mode.findData("api"))
        p.asr_mode.setCurrentIndex(p.asr_mode.findData("api"))
        for idx in range(p.settings_tabs.count()):
            p.settings_tabs.setCurrentIndex(idx)
            self.app.processEvents()
            scroll = p.settings_tabs.widget(idx)
            self.assertIsInstance(scroll, QScrollArea)
            self.assertEqual(
                scroll.horizontalScrollBar().maximum(),
                0,
                f"450x580 下高级设置 Tab {idx} 出现水平溢出",
            )

        # 490×690 默认窗：Tab 2「音乐白噪」严格零垂直溢出
        p.resize(490, 690)
        p.settings_tabs.setCurrentIndex(2)
        self.app.processEvents()
        self.assertEqual(
            p.settings_tabs.widget(2).verticalScrollBar().maximum(),
            0,
            "490x690 下 Tab 2「音乐白噪」出现垂直滚动条",
        )

    # ---- 2. C15-2：「一键复用对话 API」平台映射、零明文密钥复制与运行时动态解析 ----

    def test_voice_reuse_chat_api_presets_zero_key_copy_and_runtime_resolution(self):
        c, p = self.c, self.c.panel
        p.tabs.setCurrentIndex(1)
        p.show()
        self.app.processEvents()

        # 纯映射检查：OpenAI / 硅基流动 / 通用中转 / DeepSeek / Ollama / 空地址
        oai = resolve_chat_api_audio_preset("https://api.openai.com/v1")
        self.assertTrue(oai["supported"])
        self.assertEqual(oai["tts_provider"], "openai")
        self.assertEqual(oai["tts_model"], "tts-1")
        self.assertEqual(oai["tts_voice"], "nova")
        self.assertEqual(oai["tts_url"], "https://api.openai.com/v1/audio/speech")
        self.assertEqual(oai["asr_model"], "whisper-1")
        self.assertEqual(oai["asr_url"], "https://api.openai.com/v1/audio/transcriptions")

        sf = resolve_chat_api_audio_preset("https://api.siliconflow.cn/v1")
        self.assertTrue(sf["supported"])
        self.assertEqual(sf["tts_provider"], "openai")
        self.assertEqual(sf["tts_model"], "FunAudioLLM/CosyVoice2-0.5B")
        self.assertEqual(sf["asr_model"], "FunAudioLLM/SenseVoiceSmall")

        relay = resolve_chat_api_audio_preset("https://my-relay.example.com/v1")
        self.assertTrue(relay["supported"])
        self.assertEqual(relay["tts_url"], "https://my-relay.example.com/v1/audio/speech")
        self.assertEqual(relay["asr_url"], "https://my-relay.example.com/v1/audio/transcriptions")

        for unsup_url in ("https://api.deepseek.com/v1", "http://127.0.0.1:11434/v1", ""):
            res = resolve_chat_api_audio_preset(unsup_url)
            self.assertFalse(res["supported"])
            self.assertTrue(bool(res["message"]))

        # DeepSeek 温和提示且绝不覆盖已有语音配置
        p.settings_tabs.setCurrentIndex(1)
        p.api_base_url.setText("https://api.deepseek.com/v1")
        p.api_key.setText("sk-chat-master-secret-999")
        p.settings_tabs.setCurrentIndex(4)
        p.tts_api_url.setText("https://custom.voice/v1/tts")
        p.voice_reuse_chat_api_button.click()
        self.app.processEvents()
        self.assertFalse(p.tts_reuse_chat_api.isChecked())
        self.assertFalse(p.asr_reuse_chat_api.isChecked())
        self.assertEqual(p.tts_api_url.text(), "https://custom.voice/v1/tts")
        self.assertIn("DeepSeek", p.tts_status_label.text())

        # 切到 OpenAI 后一键复用：自动填模型/端点 + 绝不拷贝明文密钥 + 密钥框可见且只读
        p.api_base_url.setText("https://api.openai.com/v1")
        p.voice_reuse_chat_api_button.click()
        self.app.processEvents()
        self.assertTrue(p.tts_reuse_chat_api.isChecked())
        self.assertTrue(p.asr_reuse_chat_api.isChecked())
        self.assertEqual(p.tts_mode.currentData(), "api")
        self.assertEqual(p.asr_mode.currentData(), "api")
        self.assertEqual(p.tts_api_provider.currentData(), "openai")
        self.assertEqual(p.tts_api_model.text(), "tts-1")
        self.assertEqual(p.tts_api_voice.text(), "nova")
        self.assertEqual(p.asr_api_model.text(), "whisper-1")
        # 密钥零复制安全铁律
        self.assertEqual(p.tts_api_key.text(), "")
        self.assertEqual(p.asr_api_key.text(), "")
        self.assertTrue(p.tts_api_key.isReadOnly())
        self.assertTrue(p.asr_api_key.isReadOnly())
        self.assertIn("已自动复用对话 API 密钥", p.tts_api_key.placeholderText())
        self.assertIn("已自动复用对话 API 密钥", p.asr_api_key.placeholderText())
        self.assertTrue(p.tts_api_key.isVisible())
        self.assertTrue(p.save(refresh_connection=False))

        # 落盘校验：tts_api_key / asr_api_key 依然为空串，仅存复用布尔位
        reloaded = Store(c.store.root)
        self.assertTrue(reloaded.settings["tts_reuse_chat_api"])
        self.assertTrue(reloaded.settings["asr_reuse_chat_api"])
        self.assertEqual(reloaded.settings["tts_api_key"], "")
        self.assertEqual(reloaded.settings["asr_api_key"], "")
        self.assertEqual(reloaded.settings["api_key"], "sk-chat-master-secret-999")

        # 运行时动态解析：voice_engine 与 asr_engine 均零拷贝读取 api_key 与派生端点
        tts_resolved = voice_engine.resolve_effective_tts_api_config(c.store.settings)
        self.assertEqual(tts_resolved["api_provider"], "openai")
        self.assertEqual(tts_resolved["api_url"], "https://api.openai.com/v1/audio/speech")
        self.assertEqual(tts_resolved["api_key"], "sk-chat-master-secret-999")

        snap = c.voice_manager._tts_config_snapshot(c.store.settings, tts_mode="api", source="chat")
        self.assertEqual(snap["api_key"], "sk-chat-master-secret-999")
        self.assertEqual(snap["api_url"], "https://api.openai.com/v1/audio/speech")

        asr_url, asr_key, asr_model = asr_engine.resolve_effective_asr_api_config(c.store.settings)
        self.assertEqual(asr_url, "https://api.openai.com/v1/audio/transcriptions")
        self.assertEqual(asr_key, "sk-chat-master-secret-999")
        self.assertEqual(asr_model, "whisper-1")

        # 端到端 AsrManager.stop_ptt 动态使用对话 API 密钥（而非空的 asr_api_key）
        captured_asr = []

        class _FakeRec:
            def start(self):
                return True

            def stop(self):
                return SimpleNamespace(wav_bytes=_make_fake_wav_bytes(), duration_sec=1.0, is_silent=False)

        def _spy_transcribe(wav, **kwargs):
            captured_asr.append(dict(kwargs))
            return True, "语音复用成功"

        asr_mgr = asr_engine.AsrManager(c, recorder=_FakeRec(), transcribe_fn=_spy_transcribe)
        self.addCleanup(asr_mgr.close)
        got = []
        asr_mgr.transcribed.connect(got.append)
        self.assertTrue(asr_mgr.start_ptt())
        self.assertTrue(asr_mgr.stop_ptt(cancel=False))
        self.assertTrue(_pump_until(self.app, lambda: len(got) == 1))
        self.assertEqual(got, ["语音复用成功"])
        self.assertEqual(captured_asr[-1]["api_key"], "sk-chat-master-secret-999")
        self.assertEqual(captured_asr[-1]["url"], "https://api.openai.com/v1/audio/transcriptions")

    # ---- 3. C16-1：FocusAmbientPopover 无焦点标志、3 预设切换、滑块守卫与句柄登记 ----

    def test_focus_ambient_popover_non_focus_presets_volume_dismiss_and_shell_handles(self):
        c = self.c
        c.pomodoro.start()
        c.focus_mini_bar.present()
        self.app.processEvents()

        # 弹出微面板
        pop = c.scene_manager.toggle_focus_ambient_popover()
        self.assertIsInstance(pop, FocusAmbientPopover)
        self.app.processEvents()
        self.assertTrue(pop.isVisible())

        # 无焦点抢占标志与防滚轮守卫核验
        flags = pop.windowFlags()
        self.assertTrue(bool(flags & Qt.Tool))
        self.assertTrue(bool(flags & Qt.FramelessWindowHint))
        self.assertTrue(bool(flags & Qt.WindowStaysOnTopHint))
        self.assertTrue(bool(flags & Qt.WindowDoesNotAcceptFocus))
        self.assertTrue(pop.testAttribute(Qt.WA_ShowWithoutActivating))
        self.assertEqual(pop.focusPolicy(), Qt.NoFocus)
        self.assertEqual(pop.volume_slider.focusPolicy(), Qt.NoFocus)
        self.assertTrue(bool(pop.volume_slider.property("_miku_no_wheel_guarded")))

        # 完整纳入 own_window_handles 与 topmost_overlay_handles
        pop_hwnd = int(pop.winId())
        self.assertIn(pop_hwnd, c.own_window_handles())
        self.assertIn(pop_hwnd, c._topmost_overlay_handles())

        # 3 枚默认配方胶囊核验并点击第 2 套「林风炉火」
        self.assertEqual(len(pop.preset_buttons), 3)
        self.assertEqual(
            [b.text() for b in pop.preset_buttons],
            [item["name"] for item in DEFAULT_AMBIENT_PRESETS],
        )
        pop.preset_buttons[1].click()
        self.app.processEvents()
        self.assertEqual(c.store.settings["focus_ambient"], "mixer")
        self.assertEqual(c.store.settings["focus_ambient_mix"], DEFAULT_AMBIENT_PRESETS[1]["mix"])
        self.assertTrue(bool(pop.preset_buttons[1].property("active")))
        self.assertFalse(bool(pop.preset_buttons[0].property("active")))

        # 拖动滑块热同步白噪音音量
        pop.volume_slider.setValue(62)
        self.app.processEvents()
        self.assertEqual(c.store.settings["focus_ambient_volume"], 62)
        self.assertEqual(pop.volume_label.text(), "62%")

        # 静音速切与再次开启无损恢复
        pop.mute_button.click()
        self.app.processEvents()
        self.assertEqual(c.store.settings["focus_ambient"], "off")
        self.assertEqual(pop.mute_button.text(), "开启")
        pop.mute_button.click()
        self.app.processEvents()
        self.assertEqual(c.store.settings["focus_ambient"], "mixer")
        self.assertEqual(c.store.settings["focus_ambient_volume"], 62)

        # 应用失活自动收起且移出 own_window_handles
        pop.eventFilter(self.app, QEvent(QEvent.ApplicationDeactivate))
        self.app.processEvents()
        self.assertFalse(pop.isVisible())
        self.assertNotIn(pop_hwnd, c.own_window_handles())
        self.assertNotIn(pop_hwnd, c._topmost_overlay_handles())

        # 点击「细调多轨混音…」打开 FocusDialog 并自动展开多轨调音台
        c.scene_manager.toggle_focus_ambient_popover()
        self.assertTrue(pop.isVisible())
        pop.mixer_link_button.click()
        self.app.processEvents()
        self.assertFalse(pop.isVisible())
        self.assertIsNotNone(c.focus_dialog)
        self.assertTrue(c.focus_dialog.mixer_card.isVisible())

        # 验证右键翻唱菜单项已去掉多余省略号
        self.assertEqual(c.cover_library_action.text(), "Miku 翻唱歌单")
        self.assertEqual(c.cover_learn_action.text(), "边听边学新歌")

    # ---- 4. C16-2：进入会议免打扰静音白噪/语音/气泡且不改配置 + 退出 5 秒后 100% 无损恢复 ----

    def test_meeting_dnd_controller_integration_preserves_volumes_and_lossless_restore(self):
        c = self.c
        c.store.settings["meeting_auto_dnd"] = True
        c.store.settings["meeting_dnd_include_im"] = True
        c.store.settings["context_awareness"] = True
        c.store.settings["volume"] = 72
        c.store.settings["focus_ambient"] = "rain"
        c.store.settings["focus_ambient_volume"] = 48

        # 进入专注模式并起播白噪音（原配置音量 48%）
        c.pet.show()
        c.pomodoro.start()
        c.sync_focus_ambient()
        self.assertEqual(c.ambient_sound.playing_kind, "rain")
        self.assertTrue(c.pet.isVisible())

        # 确认 classify_process_name 仍保持 obs64.exe 历史契约
        self.assertEqual(classify_process_name("obs64.exe"), "creative")

        # 注入离线可控进程/占麦快照与上下文监测器
        procs_box = [{"obs64.exe"}]
        mics_box = [set()]
        c.meeting_dnd_monitor = MeetingDndMonitor(
            process_reader=lambda: frozenset(procs_box[0]),
            mic_reader=lambda: frozenset(mics_box[0]),
        )
        c.context_monitor = ContextAwarenessMonitor(reader=lambda: "obs64.exe")

        # 触发进入会议/录屏自动免打扰（专注模式下直接展示浮动气泡模拟进行中的提示）
        c.pet.bubble.label.setText("测试气泡")
        c.pet.bubble.show()
        self.assertTrue(c.pet.bubble.isVisible())
        scene, _cue = poll_controller_context_and_companion(c, 100.0)
        self.assertTrue(getattr(c, "meeting_dnd_active", False))
        # DND 期间 obs64.exe 绝不误报主动闲聊场景
        self.assertEqual(scene, "")
        self.assertEqual(c.context_monitor.current_scene(True), "")
        # 绝不复用隐藏 Miku 的 speech_suppressed，桌宠仍安静可见
        self.assertFalse(c.speech_suppressed)
        self.assertTrue(c.pet.isVisible())
        # 绝不篡改用户原始音量配置
        self.assertEqual(c.store.settings["volume"], 72)
        self.assertEqual(c.store.settings["focus_ambient"], "rain")
        self.assertEqual(c.store.settings["focus_ambient_volume"], 48)
        # 进入免打扰后：暂停白噪音、隐藏气泡、拦截语音/音效/提示条、托盘标示免打扰
        self.assertEqual(c.ambient_sound.playing_kind, "")
        self.assertFalse(c.pet.bubble.isVisible())
        self.assertFalse(c.voice_manager.can_play_voice(allow_in_focus=True))
        self.assertFalse(c.play_ui_sfx("gift_ding"))
        self.assertIsNone(c.shell.show_desktop_toast("不应弹出"))
        self.assertIn("会议/录屏自动免打扰中", c.tray.toolTip())

        # OBS 退出：4.9 秒内迟滞保持免打扰
        procs_box[0] = set()
        self.assertTrue(poll_controller_meeting_dnd(c, 110.0))
        self.assertTrue(poll_controller_meeting_dnd(c, 114.9))
        self.assertEqual(c.ambient_sound.playing_kind, "")

        # 满 5.0 秒退出免打扰 -> 原音量 48% 100% 无损恢复白噪音，托盘 tooltip 恢复正常！
        self.assertFalse(poll_controller_meeting_dnd(c, 115.0))
        self.assertFalse(c.meeting_dnd_active)
        self.assertEqual(c.store.settings["volume"], 72)
        self.assertEqual(c.store.settings["focus_ambient_volume"], 48)
        self.assertEqual(c.ambient_sound.playing_kind, "rain")
        self.assertTrue(c.voice_manager.can_play_voice(allow_in_focus=True))
        self.assertNotIn("会议/录屏自动免打扰中", c.tray.toolTip())


if __name__ == "__main__":
    unittest.main()
