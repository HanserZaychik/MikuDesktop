"""R2-Wave 1B 回归测试：SQLite WAL 与原子写盘、每日花笺 4 连修复、日程跨零点与 5 分钟稍后提醒、状态同步与帧率/坐标收口。"""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, QRect, Qt
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication, QWidget

from agenda import Agenda
import agenda_editor
from agenda_reminder import ReminderPopup
from agenda_ui import AgendaWindows
import autonomy_scheduler
from autonomy_scheduler import AdaptiveFrameScheduler, step_pet_daily_frame
from chat_archive import ChatArchiveDialog, _SearchTask
from chat_history import ChatHistory
from christmas_stocking import GIFT_SECONDS
from daily_lot import DailyLotStore, FlowerLot
from daily_lot_ui import DailyLotDialog
import desktop_memory
from desktop_memory import DesktopMemory, OWNER
import local_memory_index
from local_memory_index import LocalMemoryIndex
import main
from motion import Pose
import screen_edge
import settings_store
from settings_store import atomic_write_text


class StorageAndSqliteConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="miku-r2w1-store-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_atomic_write_text_retries_permission_error_and_cleans_tmp(self):
        target = self.root / "sample.json"
        real_replace = Path.replace
        calls = {"n": 0}

        def flaky(self_path, dst):
            calls["n"] += 1
            if calls["n"] <= 2:
                raise PermissionError("antivirus lock")
            return real_replace(self_path, dst)

        with patch.object(Path, "replace", autospec=True, side_effect=flaky), \
                patch.object(settings_store.time, "sleep") as mock_sleep:
            atomic_write_text(target, '{"ok": true}')
        self.assertEqual(calls["n"], 3)
        self.assertEqual(mock_sleep.call_count, 2)
        self.assertEqual(target.read_text(encoding="utf-8"), '{"ok": true}')
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_sqlite_wal_busy_timeout_and_schema_cache_prevent_repeated_ddl(self):
        mem = DesktopMemory(self.root, "")
        mem.add("首次建表并写入记忆")

        with closing(sqlite3.connect(mem.path)) as db:
            mode = db.execute("PRAGMA journal_mode").fetchone()[0]
            self.assertEqual(str(mode).lower(), "wal")

        # 二次打开命中进程级缓存：不再重复执行 LocalMemoryIndex._init_schema 或 journal DDL
        with patch.object(LocalMemoryIndex, "_init_schema", side_effect=AssertionError("不应重复跑索引 DDL")):
            _, rows, _ = mem.page()
            self.assertEqual(len(rows), 1)
            self.assertIn("首次建表", rows[0]["content"])

        # 聊天归档库同样启用 WAL 模式
        history = ChatHistory(self.root)
        history.append({"role": "user", "text": "测试 WAL 归档", "time": "2026-11-20T12:00:00"})
        with closing(sqlite3.connect(history.archive_path)) as db:
            mode = db.execute("PRAGMA journal_mode").fetchone()[0]
            self.assertEqual(str(mode).lower(), "wal")

        # 若外部删库重建同一路径，缓存只读探测到表缺失后应自动重建不抛 no such table
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(mem.path) + suffix)
            p.unlink(missing_ok=True)
        mem.add("删库重建后依然正常")
        self.assertEqual(len(mem.page()[1]), 1)

    def test_local_memory_index_no_trigger_double_write_and_fts_operational_error_fallback(self):
        db_path = self.root / "fts_upgrade.sqlite3"
        with closing(sqlite3.connect(db_path)) as db:
            idx = LocalMemoryIndex(db, "desktop_private")
            self.assertTrue(idx.fts)
            # 确认触发器不再往 memory_fts 写原始文本（无 INSERT INTO memory_fts）
            trigs = dict(
                db.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger'").fetchall()
            )
            self.assertTrue({"memory_cards_ai", "memory_cards_au", "memory_cards_ad"} <= set(trigs))
            self.assertNotIn("INSERT INTO MEMORY_FTS", trigs["memory_cards_ai"].upper())
            self.assertNotIn("INSERT INTO MEMORY_FTS", trigs["memory_cards_au"].upper())

            ident = idx.put(OWNER, kind="preference", title="喜好", content="最喜欢冰镇蜜桃乌龙茶。", source="s/peach")
            db.commit()
            terms_row = db.execute("SELECT terms FROM memory_fts WHERE id=?", (ident,)).fetchone()
            self.assertIsNotNone(terms_row)
            # 确认存储的是空格分隔的 Bigram 词元而非整句原文
            self.assertIn("蜜桃", terms_row[0])
            self.assertIn("乌龙", terms_row[0])
            self.assertNotIn("最喜欢冰镇蜜桃乌龙茶。", terms_row[0])

            # 物理删除 memory_cards 时 AFTER DELETE 触发器仍清理孤儿 FTS 行
            db.execute("DELETE FROM memory_cards WHERE id=?", (ident,))
            db.commit()
            self.assertEqual(db.execute("SELECT count(*) FROM memory_fts WHERE id=?", (ident,)).fetchone()[0], 0)

        # 模拟 FTS5 MATCH 抛 OperationalError，search() 应自动降级到 _like_candidates 正常返回中文命中
        with closing(sqlite3.connect(":memory:")) as db:
            idx = LocalMemoryIndex(db, "desktop_private")
            idx.put(OWNER, kind="news", title="近况", content="周五下午要去参加声学研讨会。", source="s/conf")
            db.commit()
            db.execute("DROP TABLE memory_fts")
            db.commit()
            # 此时 idx.fts 仍为 True，MATCH 将触发 OperationalError 并自动降级 LIKE
            hits = idx.search(OWNER, "声学研讨会", pinned=False, limit=4)
            self.assertEqual(len(hits), 1)
            self.assertIn("声学研讨会", hits[0]["content"])

    def test_remember_lot_recovers_after_user_deletes_tombstone(self):
        mem = DesktopMemory(self.root, "")
        text = "【每日花笺 · 2026-06-01】茉莉（上上签 · 清澈自在）：小窗一缕微凉香。 宜：泡冷泡茶。"
        first_id = mem.remember_lot("2026-06-01", text)
        # 幂等重存返回同一 id
        self.assertEqual(mem.remember_lot("2026-06-01", text), first_id)

        # 用户在记忆手账中删除该花笺（留下 deleted 墓碑）
        row = mem.page()[1][0]
        mem.change(row, delete=True)
        self.assertEqual(mem.page()[1], [])

        # 再次记入手账：自动绕过墓碑成功落盘不抛 OSError，且二次调用仍保持幂等
        second_id = mem.remember_lot("2026-06-01", text)
        self.assertNotEqual(second_id, first_id)
        self.assertEqual(mem.remember_lot("2026-06-01", text), second_id)
        rows = mem.page()[1]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], second_id)


class QtDialogAndSchedulerR2Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="miku-r2w1-ui-", dir=Path(__file__).parent)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        self._controllers = []

    def tearDown(self):
        for c in reversed(self._controllers):
            c.shutdown()
            for w in (
                c.pet.bubble, c.pet, c.panel, c.menu,
                c.action_picker, c.motion_preview, getattr(c, "onboarding_dialog", None),
            ):
                if w is not None:
                    w.hide()
                    w.deleteLater()
            c.deleteLater()
        self._controllers.clear()
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def _make_controller(self, *, local_now=None, data_dir=None):
        args = SimpleNamespace(
            data_dir=Path(data_dir or self.root),
            offline=True,
            smoke_test=True,
            show_panel=False,
        )
        c = main.Controller(self.app, args, local_now=local_now or (lambda: datetime(2026, 11, 20, 14, 0)))
        c.tick_timer.stop()
        c.pet.timer.stop()
        self._controllers.append(c)
        return c

    # ---- 1. ChatArchiveDialog 关闭取消任务与信号 RuntimeError 防护 ----

    def test_chat_archive_close_cancels_task_and_emit_guards_runtime_error(self):
        started = threading.Event()
        release = threading.Event()

        class SlowHistory:
            archive_count = 0
            root = self.root

            def indexed_archive_page(self, offset, limit):
                return []

            def search_messages(self, keyword, **kwargs):
                started.set()
                release.wait(2.0)
                return []

        dlg = ChatArchiveDialog(SlowHistory())
        dlg.show()
        self.app.processEvents()
        dlg.search_input.setText("测试")
        dlg._submit_search()
        self.assertTrue(started.wait(2.0))
        task = dlg._task
        self.assertIsNotNone(task)
        dlg.close()
        self.assertTrue(task.cancelled.is_set())
        release.set()

        # 直接验证 _SearchTask.run() 在 signals.finished.emit 抛 RuntimeError 时安静吞掉
        fake_task = _SearchTask(SimpleNamespace(search_messages=lambda *a, **kw: []), "k", None, None, 1, None, 10)
        with patch.object(fake_task.signals, "finished") as sig:
            sig.emit.side_effect = RuntimeError("Internal C++ object already deleted")
            fake_task.run()  # 不应抛异常

    # ---- 2. 每日花笺：OSError 保护、跨零点记入手账、单写防抢锁与 UI 主视觉 ----

    def test_daily_lot_oserror_guard_midnight_save_and_primary_button(self):
        clock = [datetime(2026, 5, 10, 23, 59, 50)]
        dlg = DailyLotDialog(self.root, lambda: clock[0])
        self.addCleanup(dlg.close)

        # finish_draw 写入失败时恢复按钮并提示，不崩溃
        with patch.object(dlg.lot_store, "draw_today", side_effect=PermissionError("readonly")):
            dlg.start_draw()
            dlg.finish_draw()
        self.assertTrue(dlg.draw_button.isEnabled())
        self.assertIn("权限", dlg.hint.text())

        # 23:59 抽签成功后，「记入手账」按钮成为 #primary 主视觉
        dlg.finish_draw()
        self.assertIsNotNone(dlg.current_record)
        self.assertEqual(dlg.current_record["day"], "2026-05-10")
        self.assertEqual(dlg.journal_button.objectName(), "primary")

        # 跨零点到次日 00:00:05 点击「记入手账」，按 record["day"] 标记应 100% 成功
        clock[0] = datetime(2026, 5, 11, 0, 0, 5)
        self.assertTrue(dlg.save_to_journal())
        self.assertTrue(dlg.current_record["saved_to_journal"])
        self.assertFalse(dlg.journal_button.isEnabled())
        self.assertTrue(dlg.lot_store.today_record(datetime(2026, 5, 10, 12, 0))["saved_to_journal"])

        # DailyLotStore.mark_saved_to_journal 兼容 str / date / datetime
        store = DailyLotStore(self.root)
        self.assertTrue(store.mark_saved_to_journal("2026-05-10"))
        self.assertTrue(store.mark_saved_to_journal(date(2026, 5, 10)))

        # 测试长宜/忌文案绘制不崩溃
        long_lot = FlowerLot(
            "test_long", "spring", "早樱", "花信", "上上签", "温柔",
            "风过枝头未留痕，好消息正沿着日光慢慢走近。",
            "整理桌面与待办清单并泡一杯温热的花茶再继续工作",
            "熬夜透支明天精神或者同时铺开太多没有边界的念头",
            "#d88a96",
        )
        dlg.canvas.set_record({"day": "2026-05-10", "lot": long_lot, "term": "立夏", "weather": "clear"})
        self.assertFalse(dlg.canvas.grab().isNull())

    def test_controller_daily_lot_journal_no_double_write(self):
        c = self._make_controller()
        c.open_daily_lot()
        dlg = c.daily_lot_dialog
        dlg.finish_draw()
        with patch.object(c.journal_tracker, "add_note") as mock_add_note:
            self.assertTrue(dlg.save_to_journal())
            mock_add_note.assert_not_called()
        # 确认已真实落盘到 DesktopMemory 且只有 1 条
        mem = DesktopMemory(c.store.root, c.store.settings.get("bot_root", ""))
        _, rows, _ = mem.page()
        self.assertEqual(len(rows), 1)
        self.assertIn(dlg.current_record["lot"].flower, rows[0]["content"])

    # ---- 3. 日程：5 分钟后再提醒、生日跨零点不强关、暂停/隐藏勿扰、编辑器 QSS ----

    def test_agenda_snooze_5min_and_birthday_survives_midnight(self):
        pet = QWidget()
        pet.resize(240, 240)
        pet.show()
        self.addCleanup(pet.close)
        self.addCleanup(pet.deleteLater)

        now = [datetime(2027, 8, 31, 23, 55, 0)]
        aw = AgendaWindows(self.root, lambda: now[0], pet)
        self.addCleanup(aw.shutdown)

        # 添加一条普通日程，先测试「5 分钟后再提醒」
        aw.agenda.add(datetime(2027, 8, 31, 23, 55), "整理明日汇报")
        aw.poll(suppressed=False)
        self.assertIsNotNone(aw.popup)
        # miku_birthday 的 when 是 00:00，排在前面；先测试生日弹窗的「5 分钟后再提醒」与跨零点保留
        self.assertEqual(aw.notice.kind, "miku_birthday")
        self.assertTrue(hasattr(aw.popup, "snooze"))
        self.assertEqual(aw.popup.snooze.text(), "5 分钟后再提醒")

        # 确认生日弹窗在展示期间跨零点（到 9 月 1 日 00:02）不被强行关闭
        bday_popup = aw.popup
        now[0] = datetime(2027, 9, 1, 0, 2, 0)
        aw.poll(suppressed=False)
        self.assertIs(aw.popup, bday_popup)
        self.assertTrue(aw.popup.isVisible())

        # 跨零点后点「知道啦」仍可正常确认落盘，并立刻切到下一条普通日程
        aw.popup.confirm.click()
        self.assertIsNotNone(aw.popup)
        self.assertEqual(aw.notice.kind, "event")
        self.assertEqual(aw.notice.text, "整理明日汇报")

        # 对普通日程点击「5 分钟后再提醒」：00:02 -> 暂缓至 00:07
        spy = QSignalSpy(aw.popup.snooze_requested)
        aw.popup.snooze.click()
        self.assertEqual(spy.count(), 1)
        self.assertIsNone(aw.popup)

        # 00:06（4 分钟后）仍处于暂缓期不弹出
        now[0] = datetime(2027, 9, 1, 0, 6, 0)
        aw.poll(suppressed=False)
        self.assertIsNone(aw.popup)

        # 00:07（5 分钟后）准时重新弹出
        now[0] = datetime(2027, 9, 1, 0, 7, 0)
        aw.poll(suppressed=False)
        self.assertIsNotNone(aw.popup)
        self.assertEqual(aw.notice.text, "整理明日汇报")
        aw.popup.confirm.click()
        self.assertIsNone(aw.popup)

        # 校验编辑器 QSS 已覆盖 drop-down / up-button / down-button
        for selector in ("QComboBox::drop-down", "QDateEdit::drop-down", "QTimeEdit::up-button", "QSpinBox::down-button"):
            self.assertIn(selector, agenda_editor.STYLE)

    def test_controller_agenda_poll_respects_paused_and_manual_hidden(self):
        wall = datetime(2027, 5, 10, 14, 0)
        c = self._make_controller(local_now=lambda: wall)
        c.agenda_windows.agenda.add(wall, "记得喝水")
        c.tick()
        self.assertIsNotNone(c.agenda_windows.popup)
        self.assertTrue(c.agenda_windows.popup.isVisible())

        # 开启安静陪伴（paused）应隐藏提醒弹窗
        c.toggle_pause()
        self.assertFalse(c.agenda_windows.popup.isVisible())
        c.toggle_pause()
        self.assertTrue(c.agenda_windows.popup.isVisible())

        # 手动隐藏桌宠应隐藏提醒弹窗
        c.set_hidden(True)
        self.assertFalse(c.agenda_windows.popup.isVisible())
        c.set_hidden(False)
        self.assertTrue(c.agenda_windows.popup.isVisible())

    # ---- 4. 状态双写覆盖修复、3 处自适应帧率缝隙、顶边坐标防悬空、屏幕监听清理、ActionPicker 去重与睡衣清编舞 ----

    def test_focus_settings_and_ambient_sync_to_panel_preventing_overwrite(self):
        c = self._make_controller()
        # 模拟用户在专注弹窗或迷你条修改了白噪音与番茄钟时长
        c.set_focus_ambient("rain", 72)
        c.save_focus_settings(40, 8, 20)

        self.assertEqual(c.panel.focus_ambient.currentData(), "rain")
        self.assertEqual(c.panel.focus_ambient_volume.value(), 72)
        self.assertEqual(c.panel.focus_ambient_volume_slider.value(), 72)
        self.assertEqual(c.panel.focus_minutes.value(), 40)
        self.assertEqual(c.panel.short_break_minutes.value(), 8)
        self.assertEqual(c.panel.long_break_minutes.value(), 20)

        # 随后用户在设置页修改无关项并点保存，不得把白噪音和专注时长覆盖回旧值
        c.panel.roam.setChecked(False)
        self.assertTrue(c.panel.save(refresh_connection=False))
        self.assertEqual(c.store.settings["focus_ambient"], "rain")
        self.assertEqual(c.store.settings["focus_ambient_volume"], 72)
        self.assertEqual(c.store.settings["focus_minutes"], 40)
        self.assertEqual(c.store.settings["short_break_minutes"], 8)
        self.assertEqual(c.store.settings["long_break_minutes"], 20)

    def test_adaptive_fps_three_gaps_stocking_had_pending_and_sit_interaction(self):
        # 1) 圣诞袜落礼动画 60fps 提频与动画期内保持 TIER_ACTIVE
        xmas_c = self._make_controller(local_now=lambda: datetime(2026, 12, 25, 2, 0))
        xmas_pet = xmas_c.pet
        xmas_pet.show()
        xmas_pet.timer.start(AdaptiveFrameScheduler.TIER_IDLE)
        far = QPoint(-5000, -5000)

        with patch.object(autonomy_scheduler.QCursor, "pos", return_value=far), \
                patch.object(main.time, "monotonic", return_value=5000.0) as clock:
            xmas_pet.frame_scheduler.last_active_at = 4900.0
            self.assertEqual(
                xmas_pet.frame_scheduler.decide_activity_interval(xmas_pet, 5000.0),
                AdaptiveFrameScheduler.TIER_IDLE,
            )
            with patch.object(xmas_c.festival_play.pet.frame_scheduler, "boost", wraps=xmas_pet.frame_scheduler.boost) as spy_boost:
                self.assertTrue(xmas_c.festival_play.fill_stocking())
                spy_boost.assert_called_once()
            # 动画播放期（0 < age < GIFT_SECONDS）返回 TIER_ACTIVE (16ms)
            self.assertEqual(
                xmas_pet.frame_scheduler.decide_activity_interval(xmas_pet, 5000.5),
                AdaptiveFrameScheduler.TIER_ACTIVE,
            )
            # 动画结束且超过静息保持期后降回 TIER_IDLE
            after = 5000.0 + GIFT_SECONDS + AdaptiveFrameScheduler.IDLE_HOLD_SECONDS + 1.0
            self.assertEqual(
                xmas_pet.frame_scheduler.decide_activity_interval(xmas_pet, after),
                AdaptiveFrameScheduler.TIER_IDLE,
            )

        # 2) step_pet_daily_frame 中 had_pending 在 finish_action_tick 清空前捕获，当帧保持 60fps
        c = self._make_controller()
        pet = c.pet
        pet.show()
        pet.timer.start(AdaptiveFrameScheduler.TIER_IDLE)
        pet.atmosphere = ""
        pet.until = pet.next_move = pet.next_pose = float("inf")
        pet.frame_scheduler.last_active_at = 6000.0
        base = Pose()
        pet.pose = base
        pet.pending_action = "nod"
        pet.pending_action_manual = True
        with patch.object(pet.motion, "update", return_value=base), \
                patch.object(pet, "daily_frame", return_value=main.QImage()), \
                patch.object(main.QCursor, "pos", return_value=far), \
                patch.object(autonomy_scheduler.QCursor, "pos", return_value=far):
            step_pet_daily_frame(pet, 6020.0, 0.016)
        self.assertEqual(pet.pending_action, "none")
        self.assertEqual(pet.timer.interval(), AdaptiveFrameScheduler.TIER_ACTIVE)

        # 3) 坐任务栏真实交互态 (press / comfort / action_mix / edge.play > 0.02) 返回 TIER_ACTIVE (60fps)，纯静息走 TIER_IDLE
        edge = screen_edge.EdgeDock("sit", pet.screen().name(), pet.pos(), pet.pos(), 7000.0)
        pet.edge = edge
        pet.pose = base
        pet.frame_scheduler.last_active_at = 7000.0
        with patch.object(autonomy_scheduler.QCursor, "pos", return_value=far):
            edge.play = 0.25
            self.assertEqual(
                pet.frame_scheduler.decide_edge_interval(pet, edge, 7010.0),
                AdaptiveFrameScheduler.TIER_ACTIVE,
            )
            edge.play = 0.0
            pet.press = QPoint(10, 10)
            self.assertEqual(
                pet.frame_scheduler.decide_edge_interval(pet, edge, 7010.0),
                AdaptiveFrameScheduler.TIER_ACTIVE,
            )
            pet.press = None
            self.assertEqual(
                pet.frame_scheduler.decide_edge_interval(pet, edge, 7020.0),
                AdaptiveFrameScheduler.TIER_IDLE,
            )

    def test_top_edge_saved_position_resets_safely_on_restart(self):
        profile = self.root / "swing_crash_profile"
        profile.mkdir()
        area = self.app.primaryScreen().availableGeometry()
        # 模拟在顶边秋千停靠时进程崩溃残留的天花板坐标
        (profile / "settings.json").write_text(
            json.dumps({"position": [area.left() + 300, area.top()]}),
            encoding="utf-8",
        )
        c = self._make_controller(data_dir=profile)
        self.assertIsNone(c.pet.edge)
        self.assertGreater(c.pet.y(), area.top() + 6)
        self.assertEqual(c.pet.y(), area.bottom() - c.pet.height() + 1)

    def test_unwatch_screen_action_picker_dedup_and_pajama_clears_manual_choreography(self):
        c = self._make_controller()
        c.set_skin("kimono", save=False, announce=False)
        # 1) screenRemoved 清理 _watched_screens 失效引用
        fake_screen = Mock()
        c.watch_screen(fake_screen)
        self.assertIn(fake_screen, c._watched_screens)
        c.unwatch_screen(fake_screen)
        self.assertNotIn(fake_screen, c._watched_screens)

        # 2) 首次在默认汉服皮肤下打开 ActionPicker，不应构建两次按钮
        import motion_preview
        orig_set_actions = motion_preview.ActionPicker.set_actions
        with patch.object(motion_preview.ActionPicker, "set_actions", autospec=True, side_effect=orig_set_actions) as spy_set:
            c.open_action_picker()
            self.assertEqual(spy_set.call_count, 1)
            # 再次打开同皮肤时也不应重复重建
            c.open_action_picker()
            self.assertEqual(spy_set.call_count, 1)

        # 3) 手动点播汉服编舞（auto_choreography=False）后切睡衣皮肤，必须强制清理编舞状态
        pet = c.pet
        pet.show()
        self.assertTrue(pet.perform_action("catch_petal", manual=True, interrupt=True))
        self.assertFalse(pet.auto_choreography)
        # 推进数帧进入真实编舞激活态
        pet.update_gestures(0.5, time.monotonic(), (0.0, 0.0), 0.0, False)
        pet.finish_action_tick()
        self.assertTrue(pet.motion.idle_choreography_active)

        actual = c.set_skin("pajama", save=False, announce=False)
        if actual == "pajama":
            self.assertFalse(pet.motion.idle_choreography_active)
            self.assertEqual(pet.pose.idle_visibility, 0.0)
            c.set_skin("kimono", save=False, announce=False)
            self.assertFalse(pet.motion.idle_choreography_active)


if __name__ == "__main__":
    unittest.main()
