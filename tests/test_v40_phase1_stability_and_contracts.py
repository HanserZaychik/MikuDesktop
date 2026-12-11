# -*- coding: utf-8 -*-
"""MikuDesktop v4.0 Phase 1 (P1-A) 专项单元测试：
1. desktop_connection._worker() 与 api_http_sse.execute_chat_http_request() 异常全兜底、零 busy 假死与 api_key 绝对脱敏；
2. Bridge.stop() 真实 join 后台线程、及时退出与释放 SQLite/临时目录资源；
3. app_bootstrap.shutdown_controller() 严格先停 bridge 再停 journal_tracker，且顶层保持零 PySide6/零业务模块红线；
4. miku_core.memory_embeddings.search_semantic_memories() 在同步 HTTP 期间不持有 SQLite 写锁（并发写连接零阻塞）；
5. app_meta / diag_bundle DEFAULT_APP_VERSION == "v4.0"、controller_state 与 contracts 零 PySide6 依赖及幂等性；
6. pyproject.toml 标准库 tomllib 解析与 tools/check_quality.py 正反例门禁实测。
"""
from __future__ import annotations

import ast
from contextlib import closing
import importlib.util
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
import zipfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import api_http_sse
import app_bootstrap
from desktop_memory import DesktopMemory, OWNER, SPACE
import miku_core.app_meta as app_meta
import miku_core.contracts as contracts
import miku_core.controller_state as controller_state
import miku_core.diag_bundle as diag_bundle
import miku_core.memory_embeddings as mem_emb
import miku_core.runtime_log as runtime_log

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication
    import desktop_connection
    from settings_store import Store


def _load_check_quality_module():
    spec = importlib.util.spec_from_file_location("miku_check_quality_test", str(ROOT / "tools" / "check_quality.py"))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeHTTPResp:
    def __init__(self, body: bytes, *, status: int = 200, content_type: str = "application/json"):
        self._stream = io.BytesIO(body)
        self.status = status
        self.headers = {
            "Content-Type": content_type,
            "Content-Length": str(len(body)),
        }

    def read(self, n: int = -1) -> bytes:
        return self._stream.read(n)

    def close(self) -> None:
        self._stream.close()


class AppMetaContractsAndStateTests(unittest.TestCase):
    """验证 app_meta、diag_bundle 默认版本、controller_state 与 contracts 的纯度与契约。"""

    def test_app_meta_and_diag_bundle_default_version_v40(self):
        self.assertEqual(app_meta.APP_NAME, "MikuDesktop")
        self.assertRegex(app_meta.APP_VERSION, r"^v\d+\.\d+(?:\.\d+)?$")
        self.assertRegex(app_meta.APP_SEMVER, r"^\d+\.\d+\.\d+$")
        self.assertEqual(app_meta.APP_DISPLAY_TITLE, "Miku · 花间小憩")
        self.assertEqual(diag_bundle.DEFAULT_APP_VERSION, app_meta.APP_VERSION)

        with tempfile.TemporaryDirectory(prefix="miku-v40-diag-") as tmp:
            root = Path(tmp)
            data_dir = root / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            out_zip = root / "diag.zip"
            with patch.object(diag_bundle, "_probe_loopback_tcp", return_value=False):
                diag_bundle.export_diagnostic_bundle(out_zip, data_dir, settings_dict={})
            with zipfile.ZipFile(out_zip, "r") as zf:
                env_summary = json.loads(zf.read("env_summary.json").decode("utf-8"))
            self.assertEqual(env_summary["app_version"], app_meta.APP_VERSION)

    def test_controller_runtime_state_idempotent_init_and_stub_helper(self):
        self.assertEqual(len(controller_state.CONTROLLER_RUNTIME_STATE_FIELDS), 17)
        required_fields = {
            "meeting_dnd_active",
            "meeting_dnd_kind",
            "focus_ambient_popover",
            "focus_desk_tier",
            "_pending_followup_card_id",
            "meeting_dnd_monitor",
            "asr_manager",
            "codex_dialog",
            "weekly_letter_dialog",
            "_companion_in_focus",
            "_sensor_polled_once",
            "mini_pause_until",
            "switch_from_focus_to_song",
            "data_dir_fallback",
        }
        self.assertTrue(required_fields <= set(controller_state.CONTROLLER_RUNTIME_STATE_FIELDS))

        # 不覆写已有非空值，补齐缺失字段，重复调用幂等，且跳过类级 property
        fake_dialog = object()

        class _ControllerWithProperty:
            def __init__(self):
                self.meeting_dnd_active = True
                self.meeting_dnd_kind = "zoom"
                self.focus_desk_tier = 3
                self.codex_dialog = fake_dialog
                self._prop_set_count = 0

            @property
            def mini_pause_until(self) -> float:
                return 42.0

            @mini_pause_until.setter
            def mini_pause_until(self, _value: float) -> None:
                self._prop_set_count += 1

        ctrl = _ControllerWithProperty()
        controller_state.init_controller_runtime_state(ctrl)
        controller_state.init_controller_runtime_state(ctrl)

        self.assertTrue(ctrl.meeting_dnd_active)
        self.assertEqual(ctrl.meeting_dnd_kind, "zoom")
        self.assertEqual(ctrl.focus_desk_tier, 3)
        self.assertIs(ctrl.codex_dialog, fake_dialog)
        self.assertEqual(ctrl._prop_set_count, 0, "不得覆写类级 @property")
        self.assertEqual(ctrl.mini_pause_until, 42.0)
        self.assertEqual(ctrl._pending_followup_card_id, "")
        self.assertIsNone(ctrl.asr_manager)
        self.assertIsNone(ctrl.weekly_letter_dialog)
        self.assertFalse(ctrl._companion_in_focus)
        self.assertFalse(ctrl._sensor_polled_once)
        self.assertFalse(ctrl.data_dir_fallback)

        # make_stub_controller_state 预填充全部 17 字段且支持任意测试覆盖
        stub = controller_state.make_stub_controller_state(
            focus_desk_tier=2,
            meeting_dnd_active=True,
            custom_extra="ok",
        )
        for name in controller_state.CONTROLLER_RUNTIME_STATE_FIELDS:
            self.assertTrue(hasattr(stub, name), f"stub 缺少字段 {name}")
        self.assertEqual(stub.focus_desk_tier, 2)
        self.assertTrue(stub.meeting_dnd_active)
        self.assertEqual(stub.custom_extra, "ok")

    def test_contracts_zero_runtime_overhead_and_zero_pyside6_in_subprocess(self):
        # AST 验证 4 个 Protocol 严格定义在 if TYPE_CHECKING: 分支内
        tree = ast.parse((ROOT / "miku_core" / "contracts.py").read_text(encoding="utf-8"))
        type_checking_classes: set[str] = set()
        top_level_classes: set[str] = set()
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                top_level_classes.add(node.name)
            elif isinstance(node, ast.If) and isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING":
                for sub in node.body:
                    if isinstance(sub, ast.ClassDef):
                        type_checking_classes.add(sub.name)

        expected = {"ControllerProtocol", "ShellProtocol", "PanelProtocol", "PetProtocol"}
        self.assertEqual(top_level_classes, set(), "Protocol 不得在运行期顶层定义")
        self.assertEqual(type_checking_classes, expected)
        self.assertEqual(set(contracts.PROTOCOL_NAMES), expected)

        # 独立子进程导入全部 3 个新核心模块，验证运行时零 PySide6 且零重型依赖
        probe = (
            "import json, sys\n"
            "import miku_core.app_meta\n"
            "import miku_core.controller_state\n"
            "import miku_core.contracts\n"
            "bad = [m for m in sys.modules if m.startswith(('PySide6', 'PyQt', 'numpy'))]\n"
            "print(json.dumps({'bad': bad, 'ver': miku_core.app_meta.APP_VERSION}))\n"
        )
        res = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        payload = json.loads(res.stdout.strip().splitlines()[-1])
        self.assertEqual(payload["bad"], [])
        self.assertEqual(payload["ver"], app_meta.APP_VERSION)


class ShutdownOrderAndApiHttpRequestGuardTests(unittest.TestCase):
    """验证 shutdown_controller 停机顺序红线与 execute_chat_http_request 请求构造期异常全捕获。"""

    def test_shutdown_controller_stops_bridge_before_journal_tracker(self):
        events: list[str] = []

        def _rec(name: str):
            def _fn(*_a, **_kw):
                events.append(name)
            return _fn

        controller = SimpleNamespace(
            closing=False,
            pomodoro=SimpleNamespace(stop=_rec("pomodoro.stop")),
            ambient_sound=SimpleNamespace(close=_rec("ambient_sound.close")),
            ui_sfx=SimpleNamespace(close=_rec("ui_sfx.close")),
            shell=SimpleNamespace(
                close_overlays=_rec("shell.close_overlays"),
                disconnect_screens=_rec("shell.disconnect_screens"),
            ),
            _clear_stream_preview=_rec("_clear_stream_preview"),
            focus_mini_bar=None,
            focus_dialog=None,
            daily_lot_dialog=None,
            onboarding_dialog=None,
            festival_play=SimpleNamespace(halloween=SimpleNamespace(cancel=_rec("halloween.cancel"))),
            festival_scene=SimpleNamespace(set_festival=_rec("festival_scene.set_festival")),
            term_inscription=SimpleNamespace(set_term=_rec("term_inscription.set_term")),
            bridge=SimpleNamespace(stop=_rec("bridge.stop")),
            journal_tracker=SimpleNamespace(stop=_rec("journal_tracker.stop")),
            pet=SimpleNamespace(
                head_tap_timer=SimpleNamespace(stop=_rec("head_tap_timer.stop")),
                bubble=SimpleNamespace(
                    timer=SimpleNamespace(stop=_rec("bubble.timer.stop")),
                    hide=_rec("bubble.hide"),
                ),
                frame_scheduler=SimpleNamespace(pause=_rec("frame_scheduler.pause")),
                timer=object(),
                saved_position=lambda: [100, 200],
            ),
            ambience=SimpleNamespace(close=_rec("ambience.close")),
            panel=SimpleNamespace(season_demo=None),
            app=SimpleNamespace(
                removeEventFilter=_rec("app.removeEventFilter"),
                removeNativeEventFilter=_rec("app.removeNativeEventFilter"),
                sendPostedEvents=_rec("app.sendPostedEvents"),
            ),
            delivery=SimpleNamespace(cancel=_rec("delivery.cancel")),
            music=SimpleNamespace(shutdown=_rec("music.shutdown")),
            agenda_windows=SimpleNamespace(shutdown=_rec("agenda_windows.shutdown")),
            mode_epoch=0,
            suspend_activity=_rec("suspend_activity"),
            tick_timer=SimpleNamespace(stop=_rec("tick_timer.stop")),
            action_feedback_timer=SimpleNamespace(stop=_rec("action_feedback_timer.stop")),
            motion_preview=None,
            action_picker=None,
            hotkey=SimpleNamespace(close=_rec("hotkey.close")),
            stop_voice=_rec("stop_voice"),
            voice_manager=SimpleNamespace(close=_rec("voice_manager.close")),
            singing_audio=None,
            player=None,
            tray=SimpleNamespace(hide=_rec("tray.hide")),
            store=SimpleNamespace(settings={}),
            save_settings_safe=_rec("save_settings_safe"),
        )

        def _sym_loader(name: str):
            if name == "release_skin_resources":
                return _rec("release_skin_resources")
            raise KeyError(name)

        app_bootstrap.shutdown_controller(controller, _sym_loader, deferred_delete_event=52)

        self.assertEqual(events.count("bridge.stop"), 1)
        self.assertEqual(events.count("journal_tracker.stop"), 1)
        self.assertLess(
            events.index("bridge.stop"),
            events.index("journal_tracker.stop"),
            f"必须先停 bridge 再停 journal_tracker，实际顺序: {events}",
        )

        # 验证 app_bootstrap.py 顶层严格零 PySide6 与零业务模块导入
        tree = ast.parse((ROOT / "app_bootstrap.py").read_text(encoding="utf-8"))
        top_mods: set[str] = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                top_mods.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                top_mods.add(node.module.split(".")[0])
        self.assertEqual(top_mods, {"importlib", "pathlib", "sys"})

    def test_execute_chat_http_request_catches_build_time_errors_without_leaking_key(self):
        secret_key = "custom_no_prefix_secret_987654321"
        # 1) 不可 JSON 序列化参数（object()）
        res_json = api_http_sse.execute_chat_http_request(
            endpoint="https://api.example.com/v1/chat/completions",
            api_key=secret_key,
            model="gpt-4o-mini",
            messages=[{"role": "user", "content": object()}],  # type: ignore[list-item]
            max_tokens=128,
            is_o_series=False,
            want_stream=False,
            req_id=1,
            kind="chat",
        )
        self.assertFalse(res_json.get("ok"))
        self.assertTrue(res_json.get("error"))
        self.assertNotIn(secret_key, str(res_json))

        # 2) 非法 header 控制字符（换行注入）
        res_hdr = api_http_sse.execute_chat_http_request(
            endpoint="https://api.example.com/v1/chat/completions",
            api_key=f"{secret_key}\r\nX-Injected: 1",
            model="gpt-4o-mini",
            messages=[{"role": "user", "content": "hi"}],
            max_tokens=128,
            is_o_series=False,
            want_stream=False,
            req_id=2,
            kind="chat",
        )
        self.assertFalse(res_hdr.get("ok"))
        self.assertNotIn(secret_key, str(res_hdr))

        # 3) 非法 URL（缺少协议导致 urllib.request.Request 抛出 ValueError）
        res_url = api_http_sse.execute_chat_http_request(
            endpoint="not-a-valid-url-without-scheme",
            api_key=secret_key,
            model="gpt-4o-mini",
            messages=[{"role": "user", "content": "hi"}],
            max_tokens=128,
            is_o_series=False,
            want_stream=False,
            req_id=3,
            kind="chat",
        )
        self.assertFalse(res_url.get("ok"))
        self.assertNotIn(secret_key, str(res_url))


class MemoryEmbeddingsWriteLockTests(unittest.TestCase):
    """验证 search_semantic_memories 在同步 HTTP 期间绝对不持有 SQLite 写锁，且回写后立即释放事务。"""

    def setUp(self):
        mem_emb.reset_circuit_breaker()
        self.addCleanup(mem_emb.reset_circuit_breaker)

    def test_concurrent_writer_unblocked_during_http_fetch_and_clean_backfill(self):
        with tempfile.TemporaryDirectory(prefix="miku-v40-sqllock-") as tmp:
            root = Path(tmp)
            mem = DesktopMemory(root, "")
            card_id = mem.add("周末打算去镰仓海边看电车和落日。")

            # 故意删除 memory_embeddings 表，验证读阶段绝不跑 DDL，HTTP 期间零写锁，写阶段才建表回写
            with closing(sqlite3.connect(mem.path, timeout=5.0)) as setup_conn:
                setup_conn.execute("PRAGMA journal_mode=WAL")
                with setup_conn:
                    setup_conn.execute("DROP TABLE IF EXISTS memory_embeddings")

            concurrent_write_ok = False
            conn_in_tx_during_http: list[bool] = []

            with closing(sqlite3.connect(mem.path, timeout=5.0)) as read_conn:
                read_conn.execute("PRAGMA journal_mode=WAL")
                read_conn.execute("PRAGMA busy_timeout=5000")

                def _fake_fetch(texts, **_kw):
                    nonlocal concurrent_write_ok
                    conn_in_tx_during_http.append(bool(read_conn.in_transaction))
                    # 在同步 HTTP 阻塞期间，使用极短超时并发连接执行 BEGIN IMMEDIATE + INSERT + COMMIT
                    # 若 search_semantic_memories 持有写锁或未提交写事务，这里会立刻抛 OperationalError: database is locked
                    with closing(sqlite3.connect(mem.path, timeout=0.15, isolation_level=None)) as writer:
                        writer.execute("PRAGMA busy_timeout=150")
                        writer.execute("BEGIN IMMEDIATE")
                        writer.execute(
                            "INSERT OR IGNORE INTO journal_days(day) VALUES (?)",
                            ("2026-12-09",),
                        )
                        writer.execute("COMMIT")
                    concurrent_write_ok = True
                    return [mem_emb.normalize_vector([0.9, 0.2, 0.1, 0.0]) for _ in texts]

                cfg = {
                    "enabled": True,
                    "backend": "api",
                    "base_url": "https://api.openai.com/v1",
                    "api_key": "sk-test-lock-check",
                    "model": "text-embedding-3-small",
                }
                with patch.object(mem_emb, "fetch_embeddings", side_effect=_fake_fetch):
                    scores = mem_emb.search_semantic_memories(
                        read_conn,
                        SPACE,
                        OWNER,
                        "海边落日旅行",
                        cfg,
                        limit=4,
                        min_score=0.2,
                    )

                self.assertTrue(concurrent_write_ok, "HTTP 请求期间并发写连接应零阻塞成功提交")
                self.assertEqual(conn_in_tx_during_http, [False], "进入 HTTP 前连接不得处于未提交事务中")
                self.assertFalse(read_conn.in_transaction, "回写缓存后应立即提交并释放写锁")
                self.assertIn(card_id, scores)

            # 新独立连接确认回写数据与并发写入均已持久落盘
            with closing(sqlite3.connect(mem.path, timeout=2.0)) as verify_conn:
                day_row = verify_conn.execute("SELECT day FROM journal_days WHERE day='2026-12-09'").fetchone()
                emb_row = verify_conn.execute(
                    "SELECT model, dim FROM memory_embeddings WHERE card_id=?",
                    (card_id,),
                ).fetchone()
            self.assertEqual(day_row, ("2026-12-09",))
            self.assertEqual(emb_row, ("text-embedding-3-small", 4))


@unittest.skipUnless(HAS_QT, "Run with MikuDesktop PySide6 environment")
class BridgeWorkerStabilityAndJoinTests(unittest.TestCase):
    """验证 Bridge 后台工作线程未捕获异常兜底、零 busy 假死、脱敏日志与 stop() 真实 join。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def tearDown(self):
        runtime_log.shutdown_runtime_logging()
        with runtime_log._THROTTLE_LOCK:
            runtime_log._THROTTLE_STATE.clear()

    def _run_bridge_chat(self, bridge, text: str = "你好呀", *, timeout_ms: int = 3000) -> list[dict]:
        got: list[dict] = []
        loop = QEventLoop()
        bridge.result.connect(lambda r: (got.append(r), loop.quit()))
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        timer.start(timeout_ms)
        try:
            self.assertTrue(bridge.send("chat", text))
            self.assertTrue(bridge.busy)
            loop.exec()
        finally:
            timer.stop()
        return got

    def test_worker_exceptions_never_hang_busy_and_never_leak_api_key(self):
        secret_key = "my_custom_plain_secret_token_884422"
        with tempfile.TemporaryDirectory(prefix="miku-v40-worker-") as tmp:
            root = Path(tmp)
            data_dir = root / "data"
            runtime_log.install_runtime_logging(data_dir, install_qt=False)

            store = Store(data_dir)
            store.settings.update(
                chat_backend="api",
                api_base_url="https://api.openai.com/v1",
                api_key=secret_key,
                api_model="gpt-4o-mini",
                api_stream=False,
            )

            scenarios = [
                (
                    "sticker_boom",
                    lambda b: patch.object(
                        b._sticker_engine,
                        "search_candidates",
                        side_effect=RuntimeError(f"sticker crash with {secret_key}"),
                    ),
                    lambda: patch.object(desktop_connection, "resolve_sticker_dir", return_value=root),
                ),
                (
                    "quote_boom",
                    lambda _b: patch.object(
                        desktop_connection,
                        "_format_archive_quote_block",
                        side_effect=ValueError(f"quote crash with {secret_key}"),
                    ),
                    None,
                ),
                (
                    "postprocess_boom",
                    lambda b: patch.object(
                        b,
                        "_build_api_result_payload",
                        side_effect=KeyError(f"payload crash with {secret_key}"),
                    ),
                    lambda: patch.object(
                        desktop_connection,
                        "execute_chat_http_request",
                        return_value={"ok": True, "reply_text": "hi", "reply_thinking": "", "actual_model": "gpt-4o-mini"},
                    ),
                ),
                (
                    "http_build_boom",
                    lambda _b: patch.object(
                        desktop_connection,
                        "execute_chat_http_request",
                        side_effect=TypeError(f"http build crash with {secret_key}"),
                    ),
                    None,
                ),
            ]

            for name, main_patch_fn, extra_patch_fn in scenarios:
                with self.subTest(scenario=name):
                    with runtime_log._THROTTLE_LOCK:
                        runtime_log._THROTTLE_STATE.clear()
                    bridge = desktop_connection.Bridge(store, offline=False)
                    self.addCleanup(bridge.stop)
                    t0 = time.monotonic()
                    if extra_patch_fn is not None:
                        with main_patch_fn(bridge), extra_patch_fn():
                            got = self._run_bridge_chat(bridge, f"测试-{name}")
                    else:
                        with main_patch_fn(bridge):
                            got = self._run_bridge_chat(bridge, f"测试-{name}")
                    elapsed = time.monotonic() - t0
                    self.assertLess(elapsed, 2.5, f"{name} 不应阻塞或等待 120s 超时")
                    self.assertFalse(bridge.busy, f"{name} 发生异常后 Bridge.busy 必须立即复位")
                    self.assertEqual(len(got), 1)
                    self.assertFalse(got[0]["ok"])
                    self.assertIn("意外异常", got[0]["error"])
                    self.assertNotIn(secret_key, json.dumps(got[0], ensure_ascii=False))
                    bridge.stop()

            runtime_log.shutdown_runtime_logging()
            log_file = data_dir / "runtime.log"
            self.assertTrue(log_file.is_file())
            log_text = log_file.read_text(encoding="utf-8")
            self.assertIn("api_worker_exc", log_text)
            self.assertNotIn(secret_key, log_text, "runtime.log 严禁泄露任何自定义 api_key")

    def test_bridge_stop_joins_active_worker_and_releases_sqlite_tempdir(self):
        # 在 Windows 上若后台线程仍持有 SQLite 连接，退出 TemporaryDirectory 会触发 PermissionError
        with tempfile.TemporaryDirectory(prefix="miku-v40-join-") as tmp:
            data_dir = Path(tmp) / "data"
            store = Store(data_dir)
            store.settings.update(
                chat_backend="api",
                api_base_url="https://api.openai.com/v1",
                api_key="sk-test-join",
                api_model="gpt-4o-mini",
                api_stream=False,
            )
            mem = DesktopMemory(store.root, "")
            mem.add("我喜欢晴天在窗台听音乐。")

            entered_http = threading.Event()
            worker_finished = threading.Event()
            db_handle_closed = threading.Event()

            def _blocking_http(**kwargs):
                cancel_ev = kwargs["cancel_event"]
                # 在后台线程打开并持有 SQLite 文件，收到取消后立即关闭，验证 stop() 会等待到它彻底释放
                conn = sqlite3.connect(mem.path, timeout=2.0)
                try:
                    conn.execute("SELECT COUNT(*) FROM memory_cards").fetchone()
                    entered_http.set()
                    cancel_ev.wait(timeout=3.0)
                    time.sleep(0.08)
                finally:
                    conn.close()
                    db_handle_closed.set()
                    worker_finished.set()
                return {"cancelled": True}

            bridge = desktop_connection.Bridge(store, offline=False)
            with patch.object(desktop_connection, "execute_chat_http_request", side_effect=_blocking_http):
                self.assertTrue(bridge.send("chat", "听音乐"))
                self.assertTrue(entered_http.wait(timeout=2.0), "后台线程未进入预期阶段")
                with bridge._api_lock:
                    active_thread = bridge._active_thread
                self.assertIsNotNone(active_thread)
                self.assertTrue(active_thread.is_alive())

                # 无参 bridge.stop() 必须保持 100% 兼容并真正 join 线程完成退出
                bridge.stop()

            self.assertTrue(worker_finished.is_set(), "bridge.stop() 必须等待后台线程收尾完成")
            self.assertTrue(db_handle_closed.is_set(), "bridge.stop() 返回前 SQLite 句柄应已释放")
            self.assertFalse(active_thread.is_alive(), "bridge.stop() 返回后不应残留活跃后台线程")
            self.assertIsNone(bridge._active_thread)

            # 同样验证离线轻陪伴后台线程也能被 stop() 正确登记并 join
            store_off = Store(Path(tmp) / "data_offline")
            store_off.settings.update(chat_backend="api", api_base_url="", api_key="", api_model="")
            entered_off = threading.Event()
            done_off = threading.Event()

            def _slow_offline_reply(*_a, **_kw):
                entered_off.set()
                time.sleep(0.12)
                done_off.set()
                return {"ok": True, "text": "hi"}

            bridge_off = desktop_connection.Bridge(store_off, offline=False)
            with patch.object(bridge_off._offline_engine, "reply", side_effect=_slow_offline_reply):
                self.assertTrue(bridge_off.send("chat", "早安"))
                self.assertTrue(entered_off.wait(timeout=2.0))
                with bridge_off._api_lock:
                    off_thread = bridge_off._active_thread
                self.assertIsNotNone(off_thread)
                bridge_off.stop(join_timeout=1.5)
            self.assertTrue(done_off.is_set())
            self.assertFalse(off_thread.is_alive())


class PyprojectAndQualityGateTests(unittest.TestCase):
    """验证 pyproject.toml 可解析与 tools/check_quality.py 正反例门禁全部生效。"""

    def test_pyproject_toml_parseable_with_tomllib(self):
        pyproject_path = ROOT / "pyproject.toml"
        self.assertTrue(pyproject_path.is_file())
        parsed = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))

        self.assertEqual(parsed["project"]["name"], "mikudesktop")
        self.assertEqual(parsed["project"]["version"], app_meta.APP_SEMVER)
        self.assertEqual(parsed["project"]["requires-python"], ">=3.11")
        dev_deps = parsed["project"]["optional-dependencies"]["dev"]
        self.assertTrue(any(d.startswith("ruff") for d in dev_deps))
        self.assertTrue(any(d.startswith("pyright") for d in dev_deps))
        self.assertEqual(parsed["tool"]["ruff"]["target-version"], "py313")
        self.assertEqual(parsed["tool"]["ruff"]["line-length"], 120)
        self.assertEqual(parsed["tool"]["pyright"]["typeCheckingMode"], "basic")

    def test_check_quality_cli_passes_on_repository_and_outputs_json(self):
        res = subprocess.run(
            [sys.executable, "-B", str(ROOT / "tools" / "check_quality.py"), "--json"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(
            res.returncode,
            0,
            f"tools/check_quality.py 门禁失败:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}",
        )
        data = json.loads(res.stdout)
        self.assertTrue(data["ok"])
        self.assertTrue(data["checks"]["line_budgets"]["ok"])
        self.assertTrue(data["checks"]["cold_boot"]["ok"])
        self.assertLess(data["checks"]["cold_boot"]["elapsed_ms"], 300.0)
        self.assertTrue(data["checks"]["privacy_redlines"]["ok"])
        self.assertEqual(data["checks"]["privacy_redlines"]["get_window_text_violations"], [])
        self.assertEqual(data["checks"]["privacy_redlines"]["miku_core_privacy_violations"], [])
        self.assertTrue(data["checks"]["core_zero_qt"]["ok"])
        self.assertEqual(data["checks"]["core_zero_qt"]["violations"], [])

    def test_check_quality_detects_violations_in_synthetic_workspace(self):
        cq = _load_check_quality_module()
        with tempfile.TemporaryDirectory(prefix="miku-v40-qg-neg-") as tmp:
            fake = Path(tmp)
            (fake / "main.py").write_text("\n" * 1500, encoding="utf-8")
            (fake / "voice_engine.py").write_text("x = 1\n", encoding="utf-8")
            (fake / "chat_panel.py").write_text("x = 1\n", encoding="utf-8")
            (fake / "bad_spy.py").write_text("def f(u32):\n    return u32.GetWindowTextW(1, 2, 3)\n", encoding="utf-8")
            (fake / "miku_core").mkdir()
            (fake / "miku_core" / "bad_core.py").write_text(
                "from PySide6.QtCore import QObject\nSECRET = 'sk-1234567890abcdef123456'\n",
                encoding="utf-8",
            )
            (fake / "miku_audio").mkdir()

            report = cq.run_quality_checks(fake, skip_cold_boot=True)
            self.assertFalse(report["ok"])
            self.assertFalse(report["checks"]["line_budgets"]["ok"])
            self.assertFalse(report["checks"]["privacy_redlines"]["ok"])
            self.assertTrue(report["checks"]["privacy_redlines"]["get_window_text_violations"])
            self.assertTrue(report["checks"]["privacy_redlines"]["miku_core_privacy_violations"])
            self.assertFalse(report["checks"]["core_zero_qt"]["ok"])


if __name__ == "__main__":
    unittest.main()
