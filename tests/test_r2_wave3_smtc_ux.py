"""R2-Wave 3A 回归测试：全平台 SMTC 播放器友好映射、MiniPlayer 原生升级、8 秒暂停待机与常听单曲彩蛋。"""
from datetime import date, datetime
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from PySide6.QtCore import QEvent, QPointF
from PySide6.QtGui import QEnterEvent
from PySide6.QtWidgets import QApplication, QWidget

from agenda import Agenda
from desktop_memory import DesktopMemory
from desktop_state import DesktopState, summary_text
import main
from mini_player import MiniPlayer
from music_coordinator import MusicCoordinator
from qq_music_monitor import TrackInfo, friendly_app_name
from qq_music_sync import QQMusicSync
from qq_player_fixture import install_qq_fixtures


def _mean_visible_alpha(image) -> float:
    """计算 QImage 中所有非完全透明像素的平均 alpha（用于客观检验图标灰态/低透明绘制）。"""
    total = 0
    count = 0
    for y in range(image.height()):
        for x in range(image.width()):
            alpha = image.pixelColor(x, y).alpha()
            if alpha > 0:
                total += alpha
                count += 1
    return (total / count) if count else 0.0


class FriendlyAppNameTests(unittest.TestCase):
    """覆盖 25+ 主流播放器 / 浏览器映射、词边界防误判与未知 AUMID 清洗。"""

    def test_maps_25_plus_mainstream_players_and_browsers(self):
        cases = (
            (r"C:\Program Files (x86)\Tencent\QQMusic\QQMusic.exe", "QQ 音乐"),
            (r"C:\Program Files\Netease\CloudMusic\cloudmusic.exe", "网易云音乐"),
            ("NeteaseCloudMusic", "网易云音乐"),
            ("163Music.exe", "网易云音乐"),
            (r"C:\KuGou\KGMusic\KuGou.exe", "酷狗音乐"),
            ("KwMusic.exe", "酷我音乐"),
            ("KuWoMusic", "酷我音乐"),
            ("SodaMusic.exe", "汽水音乐"),
            ("Qishui.exe", "汽水音乐"),
            ("MiguMusic.exe", "咪咕音乐"),
            ("SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify", "Spotify"),
            ("AppleInc.AppleMusicWin_nzyj5cx40ttqa!App", "Apple Music"),
            ("AppleInc.iTunes_nzyj5cx40ttqa!iTunes", "Apple Music"),
            ("PotPlayerMini64.exe", "PotPlayer"),
            ("foobar2000.exe", "foobar2000"),
            ("MusicBee.exe", "MusicBee"),
            ("AIMP.exe", "AIMP"),
            ("AIMP4.exe", "AIMP"),
            ("vlc.exe", "VLC"),
            ("mpv.exe", "mpv"),
            ("MSEdge", "Edge 浏览器"),
            ("Microsoft.MicrosoftEdge.Stable_8wekyb3d8bbwe!App", "Edge 浏览器"),
            ("Chrome", "Chrome 浏览器"),
            ("GoogleChrome.exe", "Chrome 浏览器"),
            ("Firefox", "Firefox 浏览器"),
            ("Mozilla.Firefox_n80bbvh6b1yt2!App", "Firefox 浏览器"),
            ("Brave", "Brave 浏览器"),
            ("OperaStable", "Opera 浏览器"),
            ("Vivaldi.exe", "Vivaldi 浏览器"),
            ("QQBrowser.exe", "QQ 浏览器"),
            ("bilibili.exe", "哔哩哔哩"),
            ("com.squirrel.YesPlayMusic.YesPlayMusic", "YesPlayMusic"),
            ("lx-music-desktop.exe", "洛雪音乐"),
            ("Listen1.exe", "Listen 1"),
            ("AlgerMusic.exe", "AlgerMusic"),
            ("TIDAL.exe", "TIDAL"),
            ("com.github.th-ch.youtube-music", "YouTube Music"),
            ("Microsoft.ZuneMusic_8wekyb3d8bbwe!Microsoft.ZuneMusic", "Windows 媒体播放器"),
            ("Winamp.exe", "Winamp"),
            ("Kodi.exe", "Kodi"),
            ("SoundCloud.exe", "SoundCloud"),
            ("Ximalaya.exe", "喜马拉雅"),
        )
        distinct_labels = set()
        for raw, expected in cases:
            with self.subTest(raw=raw):
                actual = friendly_app_name(raw)
                self.assertEqual(actual, expected)
                distinct_labels.add(actual)
        self.assertGreaterEqual(len(distinct_labels), 30)

    def test_cleans_unknown_aumids_and_avoids_short_token_false_positives(self):
        self.assertEqual(friendly_app_name(r"C:\Apps\WaveBox\WaveBox.exe"), "WaveBox")
        self.assertEqual(friendly_app_name("AcmeCorp.RetroDeck_8wekyb3d8bbwe!App"), "RetroDeck")
        self.assertEqual(friendly_app_name("AcmeCorp.SomePkg_zpdnekdrzrea0!CoolSynth"), "CoolSynth")
        self.assertEqual(friendly_app_name("com.squirrel.MoonFM.MoonFM"), "MoonFM")
        # 词边界防误伤：KnowledgeApp 不应被误判为 Edge，SearchTool 不应被误判为 Arc
        self.assertEqual(friendly_app_name("Acme.KnowledgeApp_8wekyb3d8bbwe!App"), "KnowledgeApp")
        self.assertEqual(friendly_app_name(r"C:\Tools\SearchTool.exe"), "SearchTool")
        # 空值 / 空白 / 纯哈希回退 default
        self.assertEqual(friendly_app_name("", default="当前播放器"), "当前播放器")
        self.assertEqual(friendly_app_name("   ", default="QQ 音乐"), "QQ 音乐")
        self.assertEqual(friendly_app_name("308046B0AF4A39CB", default="当前播放器"), "当前播放器")


class MiniPlayerWave3UxTests(unittest.TestCase):
    """测试 MiniPlayer 动态来源名、柔和微标、禁音灰态与长歌名悬停跑马灯。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.pet = QWidget()
        self.pet.setGeometry(250, 300, 260, 274)
        self.pet.show()
        self.player = MiniPlayer(self.pet)
        self.player.present()
        self.app.processEvents()

    def tearDown(self):
        self.player.hide()
        self.pet.hide()
        self.pet.deleteLater()
        self.app.processEvents()

    def test_dynamic_source_label_replaces_hardcoded_qq_music_and_updates_badge(self):
        # 初始默认（all 模式，无来源）无硬编码「QQ 音乐」残留
        self.assertEqual(self.player.source_name, "当前播放器")
        self.assertEqual(self.player.volume.accessibleName(), "当前播放器音量")
        self.assertNotIn("QQ 音乐", self.player.previous.toolTip())
        self.assertNotIn("QQ 音乐", self.player.volume.toolTip())
        self.assertFalse(self.player.source_badge.isVisible())

        # 切到网易云音乐：Tooltip、无障碍名与柔和微标全同步
        self.player.set_playback_state("playing")
        self.player.set_controls({"pause"})
        self.assertEqual(self.player.set_source_label("cloudmusic.exe", "all"), "网易云音乐")
        self.assertEqual(self.player.volume.accessibleName(), "网易云音乐音量")
        self.assertEqual(self.player.previous.toolTip(), "网易云音乐暂不支持上一首")
        self.assertEqual(self.player.volume.toolTip(), "网易云音乐音量暂不可用")
        self.assertTrue(self.player.source_badge.isVisible())
        self.assertEqual(self.player.source_badge.text(), "网易云音乐")

        # 启用音量后提示反映动态播放器与当前百分比
        self.player.set_controls({"pause", "volume"})
        self.player.set_volume(65)
        self.assertEqual(self.player.volume.toolTip(), "网易云音乐音量 65%")
        self.assertEqual(self.player.speaker.toolTip(), "网易云音乐音量 65%")

        # 切到带 source_app 的 TrackInfo 自动识别 Spotify
        self.player.set_track(TrackInfo("Melt", 30.0, 240.0, 1.0, source_app="SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify"))
        self.assertEqual(self.player.source_name, "Spotify")
        self.assertEqual(self.player.source_badge.text(), "Spotify")

        # 暂停态柔显「已暂停」，且不破坏时间行纯净文本
        self.player.set_playback_state("paused")
        self.assertTrue(self.player.source_badge.isVisible())
        self.assertEqual(self.player.source_badge.text(), "已暂停")
        self.assertTrue(self.player.source_badge.property("paused"))
        self.assertIn("Spotify", self.player.source_badge.toolTip())
        self.assertEqual(self.player.time_label.text(), "0:30 / 4:00")

        # qq 模式空来源回退为「QQ 音乐」；all 模式空来源回退为「当前播放器」
        self.player.set_playback_state("playing")
        self.assertEqual(self.player.set_source_label("", "qq"), "QQ 音乐")
        self.assertEqual(self.player.source_badge.text(), "QQ 音乐")
        self.assertEqual(self.player.set_source_label("", "all"), "当前播放器")
        self.assertFalse(self.player.source_badge.isVisible())

    def test_speaker_icon_renders_dimmed_when_volume_disabled(self):
        # 初始音量不可用：喇叭呈低透明灰态
        self.assertFalse(self.player.volume.isEnabled())
        self.assertFalse(self.player.speaker.isEnabled())
        self.assertTrue(self.player._speaker_dimmed)
        disabled_img = self.player.speaker.pixmap().toImage()
        disabled_alpha = _mean_visible_alpha(disabled_img)

        # 启用音量后：喇叭恢复清晰不透明绘制
        self.player.set_controls({"volume"})
        self.player.set_volume(72)
        self.assertTrue(self.player.volume.isEnabled())
        self.assertTrue(self.player.speaker.isEnabled())
        self.assertFalse(self.player._speaker_dimmed)
        enabled_img = self.player.speaker.pixmap().toImage()
        enabled_alpha = _mean_visible_alpha(enabled_img)

        self.assertNotEqual(disabled_img, enabled_img)
        self.assertGreater(enabled_alpha, disabled_alpha * 1.6)

        # 失去音量能力时同步回到灰态
        self.player.set_controls(set())
        self.assertFalse(self.player.volume.isEnabled())
        self.assertTrue(self.player._speaker_dimmed)
        self.assertEqual(self.player.speaker.pixmap().toImage(), disabled_img)

    def test_long_title_hover_marquee_starts_and_resets_cleanly(self):
        # 短歌名悬停绝不启动跑马灯定时器
        self.player.set_track(TrackInfo("短歌名", 10.0, 120.0, 0.0))
        self.assertFalse(self.player.title.is_overflowing)
        enter = QEnterEvent(QPointF(10, 10), QPointF(10, 10), QPointF(10, 10))
        self.app.sendEvent(self.player, enter)
        self.assertFalse(self.player.title.is_marquee_active())
        self.app.sendEvent(self.player, QEvent(QEvent.Leave))

        # 长歌名静止态：省略展示、零常驻定时器
        long_title = "Tell Your World (feat. 初音ミク) - livetune Extended Special Mix"
        with patch("mini_player.time.monotonic", return_value=100.0) as clock:
            self.player.set_track(TrackInfo(long_title, 10.0, 210.0, 0.0))
            self.assertTrue(self.player.title.is_overflowing)
            self.assertIn("…", self.player.title.text())
            self.assertFalse(self.player.title.is_marquee_active())
            self.assertEqual(self.player.title.marquee_offset, 0.0)

            # 鼠标悬停进入：启动慢速跑马灯并随时间平滑推进
            self.app.sendEvent(self.player, QEnterEvent(QPointF(20, 12), QPointF(20, 12), QPointF(20, 12)))
            self.assertTrue(self.player.title.is_marquee_active())
            # 越过起步停顿并步进多帧
            for _ in range(10):
                clock.return_value += 0.05
                self.player.title._step_marquee()
            self.assertGreater(self.player.title.marquee_offset, 0.0)
            # 确认滚动态渲染正常不崩溃
            self.assertFalse(self.player.title.grab().isNull())

            # 鼠标移开：平滑复原至 0.0 后自动停掉定时器（零常驻 CPU 消耗）
            self.app.sendEvent(self.player, QEvent(QEvent.Leave))
            for _ in range(30):
                clock.return_value += 0.05
                if self.player.title.is_marquee_active():
                    self.player.title._step_marquee()
            self.assertEqual(self.player.title.marquee_offset, 0.0)
            self.assertFalse(self.player.title.is_marquee_active())

            # 隐藏窗口时也立即停止并复位
            self.app.sendEvent(self.player, QEnterEvent(QPointF(20, 12), QPointF(20, 12), QPointF(20, 12)))
            clock.return_value += 0.3
            self.player.title._step_marquee()
            self.assertTrue(self.player.title.is_marquee_active())
            self.player.hide()
            self.assertFalse(self.player.title.is_marquee_active())
            self.assertEqual(self.player.title.marquee_offset, 0.0)


class DesktopStateMusicSourceTests(unittest.TestCase):
    """测试 desktop_state.snapshot 真实播放器来源上下文与无参向下兼容。"""

    def test_snapshot_uses_real_player_name_and_preserves_legacy_fallback(self):
        wall = datetime(2026, 11, 20, 14, 0)
        with tempfile.TemporaryDirectory() as root:
            agenda = Agenda(root)
            state = DesktopState()

            # 1. 显式传入网易云音乐
            snap_ncm = state.snapshot(
                10.0, wall, "sing", "playing", "千本樱", agenda,
                music_source_app=r"C:\Program Files\Netease\CloudMusic\cloudmusic.exe",
            )
            facts_ncm = json.loads(summary_text({"desktop": snap_ncm}))
            self.assertEqual(facts_ncm.get("网易云音乐正在播放"), "千本樱")
            self.assertNotIn("QQ音乐正在播放", facts_ncm)

            # 2. 显式传入 Spotify
            snap_sp = state.snapshot(
                12.0, wall, "sing", "playing", "World is Mine", agenda,
                music_source_app="SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify",
            )
            facts_sp = json.loads(summary_text({"desktop": snap_sp}))
            self.assertEqual(facts_sp.get("Spotify正在播放"), "World is Mine")
            self.assertNotIn("QQ音乐正在播放", facts_sp)

            # 3. 无 music_source_app 且未观测来源时使用中性键名「正在播放」（不硬编码 QQ 音乐）
            snap_legacy = state.snapshot(15.0, wall, "sing", "playing", "旧测试曲目", agenda)
            facts_legacy = json.loads(summary_text({"desktop": snap_legacy}))
            self.assertEqual(facts_legacy.get("正在播放"), "旧测试曲目")
            self.assertNotIn("QQ音乐正在播放", facts_legacy)

            # 4. 通过 observe_music 记录来源后，不传 music_source_app 也能自动带出真实播放器名
            state.observe_music("playing", "星屑乌托邦", 20.0, source_app="SodaMusic.exe")
            snap_auto = state.snapshot(21.0, wall, "sing", "playing", "星屑乌托邦", agenda)
            facts_auto = json.loads(summary_text({"desktop": snap_auto}))
            self.assertEqual(facts_auto.get("汽水音乐正在播放"), "星屑乌托邦")


class PauseStandbyAndCoordinatorUxTests(unittest.TestCase):
    """测试 8 秒两阶段丝滑暂停待机、全平台温和点唱提示与 Top-1 单曲今日首播彩蛋。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.data = tempfile.TemporaryDirectory(dir=TESTS_DIR)
        self.addCleanup(self.data.cleanup)
        self.enterContext(patch.object(main.native, "IS_WINDOWS", False))
        self.monitor, self.playlist = install_qq_fixtures(self, main)
        fake_art = SimpleNamespace(
            ActivityRenderer=lambda _, puppet: SimpleNamespace(
                prepare=lambda mode: SimpleNamespace(render=lambda *a, **kw: main.QImage(16, 16, main.QImage.Format_ARGB32))
            )
        )
        self.enterContext(patch.dict(sys.modules, {"activity_art": fake_art}))

    def _make_controller(self, *, smoke_test=False, clock_dt=None):
        wall_box = [clock_dt or datetime(2026, 11, 19, 12, 0)]
        args = SimpleNamespace(data_dir=self.data.name, offline=True, smoke_test=smoke_test, show_panel=False)
        with patch.object(main.QTimer, "singleShot", lambda *a, **kw: None):
            c = main.Controller(self.app, args, local_now=lambda: wall_box[0])
        c.tick_timer.stop()
        c.pet.timer.stop()
        self.addCleanup(self._dispose_controller, c)
        return c, wall_box

    def _dispose_controller(self, c):
        c.shutdown()
        try:
            self.app.removeNativeEventFilter(c.hotkey)
        except Exception:
            pass
        for window in (c.pet.bubble, c.pet, c.panel, c.menu, c.motion_preview, c.action_picker):
            if window is not None:
                window.hide()
                window.deleteLater()
        c.deleteLater()
        self.app.processEvents()

    def test_two_stage_8s_pause_standby_state_machine(self):
        sync = QQMusicSync(pause_grace_seconds=8.0)
        self.assertEqual(sync.observe("playing", 0.0, allow_follow=True), "follow_sing")
        self.assertTrue(sync.singing)
        self.assertFalse(sync.paused_standby)

        # 暂停进入阶段 1（防抖期：0 ~ 1.2s）
        self.assertIsNone(sync.observe("paused", 10.0, allow_follow=True))
        self.assertAlmostEqual(sync.next_deadline, 11.2)
        self.assertFalse(sync.paused_standby)

        # 到达 1.2s 进入阶段 2（柔缓待机期：1.2s ~ 8.0s）
        self.assertIsNone(sync.poll(11.2, allow_follow=True))
        self.assertTrue(sync.singing)
        self.assertTrue(sync.paused_standby)
        self.assertTrue(sync.soft_pause)
        self.assertAlmostEqual(sync.next_deadline, 18.0)

        # 暂停 5 秒仍在唱歌待机
        self.assertIsNone(sync.poll(15.0, allow_follow=True))
        self.assertTrue(sync.singing)
        self.assertTrue(sync.paused_standby)

        # 恢复播放：0ms 丝滑续唱，不返回场景切换动作
        self.assertIsNone(sync.observe("playing", 15.5, allow_follow=True))
        self.assertTrue(sync.singing)
        self.assertFalse(sync.paused_standby)
        self.assertIsNone(sync.next_deadline)

        # 再次暂停并超过 8 秒：自然退回日常站立
        self.assertIsNone(sync.observe("paused", 20.0, allow_follow=True))
        self.assertIsNone(sync.poll(27.9, allow_follow=True))
        self.assertTrue(sync.singing)
        self.assertTrue(sync.paused_standby)
        self.assertEqual(sync.poll(28.0, allow_follow=True), "normal")
        self.assertFalse(sync.singing)
        self.assertFalse(sync.paused_standby)

    def test_runtime_coordinator_8s_pause_standby_and_mini_player_source_sync(self):
        c, _ = self._make_controller(smoke_test=False)
        self.assertEqual(c.qq_sync.pause_grace_seconds, 8.0)
        with patch.object(main.time, "monotonic", return_value=200.0) as clock:
            self.monitor.report_track(
                TrackInfo("World is Mine", 12.0, 240.0, 1.0, 200.0, "SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify")
            )
            self.monitor.report("playing")
            self.assertEqual(c.active_mode, "sing")
            self.assertTrue(c.mini_player.isVisible())
            self.assertEqual(c.mini_player.source_name, "Spotify")
            self.assertEqual(c.mini_player.source_badge.text(), "Spotify")
            epoch = c.mode_epoch

            # 暂停 5 秒：保持唱歌待机、不闪烁退场、小播放器保留并柔显「已暂停」
            clock.return_value = 205.0
            self.monitor.report("paused")
            clock.return_value = 210.0
            c.poll_qq_music()
            self.assertEqual(c.active_mode, "sing")
            self.assertEqual(c.mode_epoch, epoch)
            self.assertTrue(c.qq_sync.paused_standby)
            self.assertTrue(c.mini_player.isVisible())
            self.assertEqual(c.mini_player.source_badge.text(), "已暂停")

            # 5.5 秒恢复播放：0ms 丝滑续唱，不重建场景
            clock.return_value = 210.5
            self.monitor.report("playing")
            self.assertEqual(c.active_mode, "sing")
            self.assertEqual(c.mode_epoch, epoch)
            self.assertFalse(c.qq_sync.paused_standby)
            self.assertEqual(c.mini_player.source_badge.text(), "Spotify")

            # 再次暂停超过 8 秒（8.2 秒）：自然退回日常站立并收起外部暂停的小播放器
            clock.return_value = 220.0
            self.monitor.report("paused")
            clock.return_value = 228.2
            c.poll_qq_music()
            self.assertEqual(c.active_mode, "normal")
            self.assertFalse(c.mini_player.isVisible())

    def test_request_sing_gives_friendly_tip_in_all_mode_when_qq_missing(self):
        c, _ = self._make_controller(smoke_test=False)
        self.assertEqual(c.music.music_source, "all")

        # 1. 异步回传未找到 QQ 音乐客户端 -> 展示温柔全平台说明
        c.mode_actions["sing"].trigger()
        self.playlist.finished.emit(False, "未找到 QQ 音乐 Windows 客户端，可在「陪伴设置」中手动填写 QQMusic.exe 路径。")
        self.assertEqual(c.panel.status.text(), MusicCoordinator.ALL_MODE_NO_QQ_TIP)

        # 2. 同步启动失败且无 QQ 客户端 -> 同样展示温柔全平台说明
        self.playlist.start.return_value = False
        self.playlist.last_error = "未在本机找到有效的 QQMusic.exe"
        c.mode_actions["sing"].trigger()
        self.assertEqual(c.panel.status.text(), MusicCoordinator.ALL_MODE_NO_QQ_TIP)

        # 3. 安全限制报错绝不被掩盖
        self.playlist.last_error = "安全限制：禁止使用网络共享（UNC）或远程路径启动 QQ 音乐。"
        c.mode_actions["sing"].trigger()
        self.assertIn("安全限制", c.panel.status.text())

        # 4. qq 模式下保持原始 QQ 音乐提示
        c.store.settings["music_source"] = "qq"
        c.music.set_music_source("qq")
        self.playlist.last_error = "未找到 QQ 音乐 Windows 客户端"
        c.mode_actions["sing"].trigger()
        self.assertEqual(c.panel.status.text(), "未找到 QQ 音乐 Windows 客户端")

    def test_top_journal_song_first_play_easter_egg_once_per_day(self):
        mem = DesktopMemory(Path(self.data.name))
        mem.record_activity(date(2026, 11, 18), {"千本樱": 620.0, "Melt": 140.0})

        c, wall_box = self._make_controller(smoke_test=False, clock_dt=datetime(2026, 11, 19, 14, 0))
        c.pet.show()
        self.app.processEvents()

        with patch.object(c.music, "_show_egg_bubble", wraps=c.music._show_egg_bubble) as spy_bubble:
            # 1. 播放非 Top-1 单曲不触发彩蛋
            self.monitor.state = "playing"
            self.monitor.report_track(TrackInfo("Melt", 1.0, 200.0, 1.0, source_app="cloudmusic.exe"))
            self.monitor.report("playing")
            spy_bubble.assert_not_called()

            # 2. 今日首次播放 Top-1 常听单曲「千本樱」触发温柔彩蛋气泡
            self.monitor.report_track(TrackInfo("千本樱", 2.0, 244.0, 1.0, source_app="cloudmusic.exe"))
            self.assertEqual(spy_bubble.call_count, 1)
            egg_text = spy_bubble.call_args.args[0]
            self.assertIn("千本樱", egg_text)
            self.assertIn("最常循环", egg_text)
            self.assertTrue(c.pet.bubble.isVisible())

            # 3. 当天切歌后再切回「千本樱」绝不重复刷屏
            self.monitor.report_track(TrackInfo("Melt", 5.0, 200.0, 1.0, source_app="cloudmusic.exe"))
            self.monitor.report_track(TrackInfo("千本樱", 3.0, 244.0, 1.0, source_app="cloudmusic.exe"))
            self.assertEqual(spy_bubble.call_count, 1)

            # 4. 跨到次日首次播放「千本樱」再次温柔触发 1 次
            wall_box[0] = datetime(2026, 11, 20, 9, 30)
            self.monitor.report_track(TrackInfo("Melt", 6.0, 200.0, 1.0, source_app="cloudmusic.exe"))
            self.monitor.report_track(TrackInfo("千本樱", 1.0, 244.0, 1.0, source_app="cloudmusic.exe"))
            self.assertEqual(spy_bubble.call_count, 2)

    def test_top_song_egg_survives_initial_sing_transition_and_handles_db_errors(self):
        mem = DesktopMemory(Path(self.data.name))
        mem.record_activity(date(2026, 11, 18), {"星屑乌托邦": 900.0})

        c, _ = self._make_controller(smoke_test=False, clock_dt=datetime(2026, 11, 19, 16, 0))
        c.pet.show()
        self.app.processEvents()

        # 模拟真实 SMTC 首次起播：先收到 track_changed，紧接着 playback_changed("playing") 切换进入 sing 模式
        self.monitor.state = "playing"
        self.monitor.report_track(TrackInfo("星屑乌托邦", 0.5, 210.0, 1.0, source_app="SodaMusic.exe"))
        self.monitor.report("playing")
        self.assertEqual(c.active_mode, "sing")
        self.assertTrue(c.pet.bubble.isVisible())
        self.assertIn("星屑乌托邦", c.pet.bubble.label.text())

        # 查询 DesktopMemory 异常时应优雅吞错不影响切歌流程
        c.music._favorite_egg_day = ""
        c.music._favorite_song_cache = None
        with patch("desktop_memory.DesktopMemory", side_effect=OSError("disk busy")):
            self.monitor.report_track(TrackInfo("星屑乌托邦", 2.0, 210.0, 1.0, source_app="SodaMusic.exe"))
        self.assertEqual(c.active_mode, "sing")


if __name__ == "__main__":
    unittest.main()
