# -*- coding: utf-8 -*-
"""MikuDesktop v4.2 Phase 1 (P1-C) 专项单元测试：
1. miku_core/music_title.py 纯标准库零 PySide6 边界、多平台标题清洗与防误伤保护、浏览器音乐启发式判定；
2. tools/watch_qq_music.ps1 & control_qq_music.ps1：Get-MediaAppPriority 逐字节一致、默认拦截浏览器、
   -AllowBrowser / all_with_browser 低优先级（35 < 60）放行浏览器与 B 站、.Artist / .PlaybackType JSON 字段输出；
3. QQMusicMonitor & MusicCoordinator：artist 透传修复 8+ 首消歧 V 家曲、music_browser_smtc 热更新、
   非音乐浏览器视频静默过滤、切歌 TTS 清洗歌名、翻唱「边听边学」自动预填歌名与歌手、
   desktop_state 通用「正在播放」、memory_journal & sing_cover_store 按清洗后曲名聚合；
4. miku_core/vocaloid_eggs.py：64 首纯正日 V/中 V 经典库、三层防误报、三重内存冷却与 SPECIAL_DAY_SONG_LINES；
5. miku_render/vocaloid_fx.py & pet_skin_pipeline.py：汉服（春装/冬装）唱歌常驻轻音符像素 alpha <= 0.22、
   严格左右外侧通道零遮脸、关闭零拷贝、睡衣平歌零额外拷贝。
"""
from __future__ import annotations

import ast
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from agenda import Agenda
from audio_beat_meter import SongIntensityTracker
from desktop_memory import DesktopMemory
from desktop_state import DesktopState, summary_text
from miku_core.memory_journal import (
    ensure_journal_schema,
    query_period_summary,
    query_top_song_for_day,
    record_activity_rows,
)
from miku_core.music_title import clean_music_title, is_browser_media_app, is_likely_browser_music
from miku_core.vocaloid_eggs import (
    SPECIAL_DAY_SONG_LINES,
    VOCALOID_CLASSICS,
    VocaloidEggRecognizer,
)
from miku_render.vocaloid_fx import (
    MAX_HANFU_AMBIENT_ALPHA,
    apply_vocaloid_overlays,
    paint_hanfu_ambient_notes,
)
from miku_services.sing_cover_store import SingCoverStore
from mini_player import MiniPlayer
from motion import Pose
from music_coordinator import MusicCoordinator
from pet_skin_pipeline import PetSkinPipeline
from qq_music_monitor import QQMusicMonitor, TrackInfo, is_supported_music_app, process_names_from_app_id
from qq_music_sync import friendly_app_name
from rig import PuppetRenderer


class MusicTitleCleanerAndBrowserHeuristicTests(unittest.TestCase):
    """测试纯标准库标题清洗器、误伤保护、幂等性、浏览器过滤及零 PySide6 边界。"""

    def test_music_title_module_is_pure_stdlib_zero_pyside6(self):
        path = ROOT / "miku_core" / "music_title.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        self.assertNotIn("PySide6", imported)
        self.assertNotIn("numpy", imported)

        code = (
            "import sys; import miku_core.music_title; "
            "qt = [m for m in sys.modules if m == 'PySide6' or m.startswith('PySide6.')]; "
            "assert not qt, f'unexpected Qt import: {qt}'"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

    def test_clean_music_title_strips_all_platform_and_quality_noise(self):
        cases = (
            ("千本樱 - 哔哩哔哩", "千本樱"),
            ("千本樱_哔哩哔哩_bilibili", "千本樱"),
            ("千本樱_bilibili", "千本樱"),
            ("千本樱 - YouTube", "千本樱"),
            ("Tell Your World - YouTube Music", "Tell Your World"),
            ("深海少女 - 网易云音乐", "深海少女"),
            ("世界第一的公主殿下 - QQ音乐", "世界第一的公主殿下"),
            ("Ghost Rule | Spotify", "Ghost Rule"),
            ("ODDS&ENDS - Apple Music", "ODDS&ENDS"),
            ("【4K60FPS】千本樱 [4K] [Hi-Res] [1080P] [无损]", "千本樱"),
            ("Tell Your World (Official MV) (Official Music Video) - YouTube", "Tell Your World"),
            ("Rolling Girl Official Audio - YouTube", "Rolling Girl"),
            ("【高音质】深海少女 [中文字幕] P1 (1/3) BV1xx411c7mD - 哔哩哔哩", "深海少女"),
            ("BV1ab411c7mD 砂之行星【4K60FPS / 无损 / 中文字幕】_哔哩哔哩_bilibili", "砂之行星"),
        )
        for raw, expected in cases:
            with self.subTest(raw=raw):
                cleaned = clean_music_title(raw)
                self.assertEqual(cleaned, expected)
                # 严格幂等
                self.assertEqual(clean_music_title(cleaned), cleaned)

    def test_clean_music_title_preserves_real_song_names_and_empty_fallback(self):
        protected = (
            "39",
            "39 Music!",
            "ODDS&ENDS",
            "1/6 -out of the gravity-",
            "Tell Your World",
            "千本樱",
            "ROKI",
            "HIBANA",
            "千本樱 (feat. 初音ミク)",
            "千本樱（初音版）",
            "Melt (feat. Hatsune Miku)",
            "39 (feat. 初音ミク)",
        )
        for title in protected:
            with self.subTest(title=title):
                self.assertEqual(clean_music_title(title), title)
                self.assertEqual(clean_music_title(clean_music_title(title)), title)

        # 带噪词的真实歌名剥离噪词后依然完整保留歌名本体
        self.assertEqual(
            clean_music_title("1/6 -out of the gravity- (Official MV) - YouTube"),
            "1/6 -out of the gravity-",
        )
        self.assertEqual(clean_music_title("39 Music! [4K] - 哔哩哔哩"), "39 Music!")
        self.assertEqual(clean_music_title("ODDS&ENDS [Hi-Res] | Spotify"), "ODDS&ENDS")

        # 纯噪词清洗变空时必须回退原串，且同样幂等
        self.assertEqual(clean_music_title("【4K60FPS】"), "【4K60FPS】")
        self.assertEqual(clean_music_title(clean_music_title("【4K60FPS】")), "【4K60FPS】")
        self.assertEqual(clean_music_title("   "), "")

    def test_is_likely_browser_music_allows_music_and_blocks_non_music(self):
        positives = (
            ("随便一首歌", "", "music", "Chrome"),
            ("Melt", "ryo (supercell)", "video", "MSEdge"),
            ("千本樱 (Official MV) - YouTube", "", "video", "Chrome"),
            ("【初音未来】深海少女 - 哔哩哔哩", "", "video", "Chrome"),
            ("《晴天》- 网易云音乐", "", "", "MSEdge"),
            ("世界第一的公主殿下 现场 Live", "", "video", "Firefox"),
            ("Tell Your World - YouTube Music", "", "", "Chrome"),
            ("Vocaloid 经典串烧翻唱", "", "video", "bilibili.exe"),
        )
        for title, artist, pb, app in positives:
            with self.subTest(pos=title):
                self.assertTrue(
                    is_likely_browser_music(title, artist=artist, playback_type=pb, app_id=app),
                    f"应放行音乐浏览器会话: {title!r}",
                )

        negatives = (
            ("腾讯会议 - 季度评审会", "产品组", "", "Chrome"),
            ("每日站会会议", "团队", "video", "MSEdge"),
            ("Python 零基础教程 第 3 讲 - 哔哩哔哩", "某某老师", "video", "Chrome"),
            ("高数极限教学视频", "网课讲师", "video", "MSEdge"),
            ("新闻联播 20261209", "CCTV", "video", "Chrome"),
            ("某某游戏直播间 - 哔哩哔哩", "主播A", "video", "bilibili.exe"),
            ("新款笔记本深度评测开箱", "数码测评", "video", "Chrome"),
            ("今天去公园散步 - YouTube", "YouTube", "video", "Chrome"),
            ("随便逛逛", "", "video", "Chrome"),
            ("Tell Your World", "livetune", "music", "TencentMeeting.exe"),
            ("", "", "", "Chrome"),
        )
        for title, artist, pb, app in negatives:
            with self.subTest(neg=title, app=app):
                self.assertFalse(
                    is_likely_browser_music(title, artist=artist, playback_type=pb, app_id=app),
                    f"应拦截非音乐浏览器会话: {title!r} ({app})",
                )


class PowerShellSmtcBrowserAndMetadataTests(unittest.TestCase):
    """验证 PS1 脚本浏览器受控优先级、双脚本一致及 .Artist / .PlaybackType 输出。"""

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell 5.1 校验")
    def test_ps1_allow_browser_priority_and_track_sample_fields(self):
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        ps = r"""
$ErrorActionPreference = 'Stop'
$texts = @{}
foreach ($scriptName in @('watch_qq_music.ps1', 'control_qq_music.ps1')) {
    $tokens = $null
    $errors = $null
    $tree = [Management.Automation.Language.Parser]::ParseFile($scriptName, [ref]$tokens, [ref]$errors)
    if ($errors.Count) { throw "parse error in $scriptName" }
    $fn = $tree.Find({ param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Get-MediaAppPriority' }, $true)
    $texts[$scriptName] = $fn.Extent.Text
}
if ($texts['watch_qq_music.ps1'] -cne $texts['control_qq_music.ps1']) {
    throw 'Get-MediaAppPriority differs between watch_qq_music.ps1 and control_qq_music.ps1'
}

$tokens = $null; $errors = $null
$tree = [Management.Automation.Language.Parser]::ParseFile('watch_qq_music.ps1', [ref]$tokens, [ref]$errors)
foreach ($fnName in @('Test-QQMusicAppId', 'Test-IgnoredMediaAppId', 'Get-MediaAppPriority', 'Select-MusicSession', 'Get-TrackSample')) {
    $fn = $tree.Find({ param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $fnName }, $true)
    if ($null -eq $fn) { throw "missing $fnName" }
    . ([scriptblock]::Create($fn.Extent.Text))
}

# 1. 默认关闭浏览器时，专用播放器=30，浏览器/B站=0
if ((Get-MediaAppPriority 'QQMusic.exe') -ne 30) { throw 'default dedicated != 30' }
if ((Get-MediaAppPriority 'Chrome') -ne 0) { throw 'default chrome != 0' }
if ((Get-MediaAppPriority 'bilibili.exe') -ne 0) { throw 'default bilibili != 0' }

# 2. 开启浏览器时，专用播放器=60 (>=50)，各浏览器/B站=35 (<50)，非音乐视频/会议仍=0
if ((Get-MediaAppPriority 'QQMusic.exe' $true) -lt 50) { throw 'browser-mode dedicated < 50' }
if ((Get-MediaAppPriority 'SpotifyAB.SpotifyMusic!Spotify' $true) -lt 50) { throw 'spotify < 50' }
foreach ($b in @('Chrome', 'MSEdge', 'Mozilla.Firefox_abc!App', 'brave.exe', 'OperaGX.exe', 'vivaldi.exe', 'arc.exe', 'bilibili.exe')) {
    if ((Get-MediaAppPriority $b $true) -ne 35) { throw "browser '$b' priority != 35" }
}
foreach ($ign in @('PotPlayerMini64.exe', 'vlc.exe', 'TencentMeeting.exe', 'Microsoft.WindowsAlarms_abc!App')) {
    if ((Get-MediaAppPriority $ign $true) -ne 0) { throw "ignored '$ign' leaked with AllowBrowser" }
}

function New-FakeSession([string]$AppId, [string]$Status) {
    $info = [PSCustomObject]@{ PlaybackStatus = $Status; PlaybackRate = 1.0; PlaybackType = 'Music' }
    $obj = [PSCustomObject]@{ SourceAppUserModelId = $AppId; _info = $info }
    $obj | Add-Member ScriptMethod GetPlaybackInfo { return $this._info }
    return $obj
}

# 3. 专用播放器 + 浏览器同时播放时，专用播放器（60）严格胜出
$both = @(
    (New-FakeSession 'Chrome' 'Playing'),
    (New-FakeSession 'SpotifyAB.SpotifyMusic_abc!Spotify' 'Playing')
)
$resBoth = Select-MusicSession $both 'all_with_browser' ''
if ($resBoth.source_app -notmatch 'Spotify') { throw "dedicated player should beat browser, got $($resBoth.source_app)" }

# 4. 仅浏览器播放时，all_with_browser / AllowBrowser=$true 放行，all 默认屏蔽，qq 始终屏蔽
$onlyChrome = @((New-FakeSession 'Chrome' 'Playing'))
if ((Select-MusicSession $onlyChrome 'all' '').state -ne 'absent') { throw 'all leaked Chrome' }
if ((Select-MusicSession $onlyChrome 'qq' '' $true).state -ne 'absent') { throw 'qq leaked Chrome' }
$resBrowser = Select-MusicSession $onlyChrome 'all' '' $true
if ($resBrowser.state -ne 'playing' -or $resBrowser.source_app -ne 'Chrome' -or $resBrowser.app_pri -ne 35) {
    throw "AllowBrowser missed Chrome: $($resBrowser | ConvertTo-Json -Compress)"
}

# 5. Get-TrackSample 输出 artist 与小写 playback_type，并保留全部旧字段
$clock = [Diagnostics.Stopwatch]::StartNew()
$fakeProps = [PSCustomObject]@{ Title = 'Melt - 哔哩哔哩'; Artist = 'ryo (supercell)'; PlaybackType = 'Music' }
$fakeTask = [PSCustomObject]@{ Result = $fakeProps }
$fakeTask | Add-Member ScriptMethod Wait { param($ms) return $true }
$mediaTask = [PSCustomObject]@{}
$mediaTask | Add-Member ScriptMethod Invoke { param($t, $a) return $fakeTask }
$mediaRead = @{ id=''; task=$null; started=0L }
$sess = New-FakeSession 'Chrome' 'Playing'
$sess | Add-Member ScriptMethod TryGetMediaPropertiesAsync { return $null }
$sess | Add-Member ScriptMethod GetTimelineProperties { return $null }
$jsonOut = Get-TrackSample $sess $sess._info 'playing' 'Chrome'
$parsed = $jsonOut | ConvertFrom-Json
if ($parsed.title -ne 'Melt - 哔哩哔哩') { throw "wrong title: $($parsed.title)" }
if ($parsed.artist -ne 'ryo (supercell)') { throw "wrong artist: $($parsed.artist)" }
if ($parsed.playback_type -ne 'music') { throw "wrong playback_type: $($parsed.playback_type)" }
if ($parsed.source_app -ne 'Chrome') { throw "wrong source_app: $($parsed.source_app)" }
"""
        proc = subprocess.run(
            [str(shell), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", ps],
            cwd=str(ROOT / "tools"),
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))


class MonitorCoordinatorAndConsumersTests(unittest.TestCase):
    """验证 SMTC artist 透传、浏览器过滤、8 首消歧 V 家曲、清理后歌名全链路消费。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_monitor_cleans_title_passes_artist_and_filters_browser_sessions(self):
        self.assertFalse(is_supported_music_app("Chrome"))
        self.assertTrue(is_supported_music_app("Chrome", allow_browser=True))
        self.assertTrue(is_browser_media_app("bilibili.exe"))
        self.assertEqual(process_names_from_app_id("Chrome", "all"), set())
        self.assertIn("chrome", process_names_from_app_id("Chrome", "all", allow_browser=True))
        self.assertIn("bilibili", process_names_from_app_id("bilibili.exe", "all", allow_browser=True))
        self.assertEqual(friendly_app_name("QianQianMusic.exe"), "千千音乐")
        self.assertEqual(friendly_app_name("BodianMusic.exe"), "波点音乐")

        mon = QQMusicMonitor(source_mode="all", allow_browser=False)
        self.addCleanup(mon.stop)

        # 1) 专用播放器传入带噪歌名 + artist + playback_type -> 自动清洗 title 并保留 raw_title / artist / playback_type
        sample_ded = json.dumps({
            "state": "playing",
            "title": "Melt (Official MV) [4K] - YouTube",
            "artist": "ryo (supercell)",
            "playback_type": "music",
            "duration": 258.0,
            "position": 12.0,
            "rate": 1.0,
            "source_app": "SpotifyAB.SpotifyMusic_abc!Spotify",
        }).encode("utf-8")
        self.assertTrue(mon._accept_line(sample_ded))
        self.assertEqual(mon.state, "playing")
        self.assertEqual(mon.track.title, "Melt")
        self.assertEqual(mon.track.raw_title, "Melt (Official MV) [4K] - YouTube")
        self.assertEqual(mon.track.artist, "ryo (supercell)")
        self.assertEqual(mon.track.playback_type, "music")

        # 2) allow_browser=False 时即使收到浏览器音乐也拦截为 absent
        sample_browser_music = json.dumps({
            "state": "playing",
            "title": "千本樱【4K60FPS】 - 哔哩哔哩",
            "artist": "黒うさP",
            "playback_type": "video",
            "duration": 244.0,
            "position": 5.0,
            "rate": 1.0,
            "source_app": "Chrome",
        }).encode("utf-8")
        self.assertTrue(mon._accept_line(sample_browser_music))
        self.assertEqual(mon.state, "absent")

        # 3) allow_browser=True 时：浏览器音乐放行并清洗标题；非音乐网课/新闻拦截为 absent
        mon.set_allow_browser(True)
        self.assertTrue(mon._accept_line(sample_browser_music))
        self.assertEqual(mon.state, "playing")
        self.assertEqual(mon.track.title, "千本樱")
        self.assertEqual(mon.track.artist, "黒うさP")

        sample_browser_news = json.dumps({
            "state": "playing",
            "title": "新闻联播 20261209 - 哔哩哔哩",
            "artist": "CCTV",
            "playback_type": "video",
            "duration": 1800.0,
            "position": 60.0,
            "rate": 1.0,
            "source_app": "Chrome",
        }).encode("utf-8")
        self.assertTrue(mon._accept_line(sample_browser_news))
        self.assertEqual(mon.state, "absent")
        # 被过滤后收到裸 "playing" 心跳也不得抖动回 playing
        self.assertTrue(mon._accept_line(b"playing"))
        self.assertEqual(mon.state, "absent")

        # 再次放行音乐后关闭 allow_browser -> 立即退出为 absent
        self.assertTrue(mon._accept_line(sample_browser_music))
        self.assertEqual(mon.state, "playing")
        mon.set_allow_browser(False)
        self.assertEqual(mon.state, "absent")

    def test_smtc_artist_passthrough_fixes_8_disambiguated_vocaloid_songs_and_tts_clean_title(self):
        voice_events: list[tuple[str, dict]] = []
        bubble_shown: list[str] = []

        class _FakeMonitor:
            def __init__(self, _parent=None):
                self.state = "playing"
                self.track = TrackInfo("", 0.0, 0.0)
                self.source_mode = "all"
                self.allow_browser = False
                self.playback_changed = MagicMock()
                self.track_changed = MagicMock()

            def set_music_source(self, mode):
                self.source_mode = mode

            def set_allow_browser(self, flag):
                self.allow_browser = bool(flag)

            def start(self):
                pass

            def stop(self):
                pass

        class _FakeControls:
            def __init__(self, _parent=None):
                self.capabilities = set()
                self.capabilities_changed = MagicMock()
                self.volume_changed = MagicMock()
                self.failed = MagicMock()

            def close(self):
                pass

        class _FakePlaylist:
            def __init__(self, _parent=None):
                self.finished = MagicMock()

            def close(self):
                pass

        with tempfile.TemporaryDirectory(prefix="miku-v42-p1-coord-") as tmp:
            data_dir = Path(tmp)
            mem = DesktopMemory(data_dir)
            mem.record_activity("2026-12-08", {
                "千本樱 - 哔哩哔哩": 90.0,
                "千本樱 [4K]": 120.0,
                "深海少女": 150.0,
            })

            settings = {
                "music_source": "all",
                "music_browser_smtc": False,
                "active_mode": "sing",
                "volume": 65,
            }
            ctrl = SimpleNamespace(
                closing=False,
                manual_hidden=False,
                speech_suppressed=False,
                paused=False,
                active_mode="sing",
                voice_until=0.0,
                args=SimpleNamespace(smoke_test=True),
                store=SimpleNamespace(root=data_dir, settings=settings),
                desktop_state=DesktopState(),
                bridge=SimpleNamespace(busy=False),
                delivery=SimpleNamespace(active=False),
                panel=SimpleNamespace(status=SimpleNamespace(setText=lambda _t: None)),
                pet=SimpleNamespace(
                    isVisible=lambda: True,
                    is_pajama=False,
                    pajama_renderer=None,
                    talk_until=0.0,
                    assets_dir=ROOT / "assets",
                    bubble=SimpleNamespace(
                        isVisible=lambda: False,
                        say=lambda text, _s=6, animate_mouth=False: bubble_shown.append(text),
                    ),
                ),
                local_now=lambda: datetime(2026, 12, 9, 20, 0),
                play_voice_event=lambda cat, **kw: (voice_events.append((cat, kw)), True)[1],
            )
            mc = MusicCoordinator(
                ctrl,
                monitor_cls=_FakeMonitor,
                controls_cls=_FakeControls,
                playlist_cls=_FakePlaylist,
            )
            self.addCleanup(mc.shutdown)

            # 1) music_browser_smtc 随 sync_observer 热更新
            self.assertFalse(mc.monitor.allow_browser)
            settings["music_browser_smtc"] = True
            mc.sync_observer()
            self.assertTrue(mc.monitor.allow_browser)

            # 2) Top-1 常听曲目按清洗后曲名聚合（90+120=210 > 150 -> 千本樱）
            self.assertEqual(mc._query_top_journal_song(), "千本樱")
            mc.on_track_changed(TrackInfo("千本樱 [4K] - 哔哩哔哩", 1.0, 240.0, 1.0, source_app="Chrome"))
            self.assertTrue(bubble_shown and "千本樱" in bubble_shown[-1])
            self.assertNotIn("哔哩哔哩", bubble_shown[-1])

            # 3) 8 首依赖 artist 消歧的经典 V 家曲目全链路命中（每首重置冷却后验证）
            disambig_8 = (
                ("Melt [4K] - YouTube", "ryo (supercell)", "melt"),
                ("39 - 哔哩哔哩", "sasakure.UK x DECO*27", "39_music"),
                ("KING (Official MV)", "Kanaria", "king"),
                ("Vampire [1080P]", "DECO*27", "vampire"),
                ("Blessing - YouTube", "halyosy", "blessing"),
                ("Hand in Hand | Spotify", "livetune", "hand_in_hand"),
                ("火花 - 网易云音乐", "DECO*27", "hibana"),
                ("Meltdown - YouTube", "iroha(sasaki)", "meltdown"),
            )
            for raw_title, artist, expected_id in disambig_8:
                with self.subTest(song=expected_id):
                    mc.vocaloid_eggs.reset_cooldowns()
                    before = len(bubble_shown)
                    mc.on_track_changed(
                        TrackInfo(raw_title, 2.0, 210.0, 1.0, source_app="Spotify", artist=artist)
                    )
                    self.assertEqual(len(bubble_shown), before + 1, f"artist 透传应命中消歧曲 {expected_id}")

            # 4) 切歌普通非 V 家曲目时 TTS 只念清洗后干净歌名，绝不念出 "- 哔哩哔哩" 或 "[4K]"
            voice_events.clear()
            mc.on_track_changed(
                TrackInfo(
                    "晴天【4K60FPS】[无损] - 哔哩哔哩",
                    1.0,
                    269.0,
                    1.0,
                    source_app="Chrome",
                    artist="周杰伦",
                )
            )
            switch_evs = [kw.get("text", "") for cat, kw in voice_events if cat == "music_switch"]
            self.assertEqual(len(switch_evs), 1)
            self.assertIn("《晴天》", switch_evs[0])
            self.assertNotIn("哔哩哔哩", switch_evs[0])
            self.assertNotIn("4K", switch_evs[0])

            # 5) 翻唱「边听边学」弹窗自动预填清洗后歌名与 artist
            mc.monitor.track = TrackInfo(
                "晴天【4K60FPS】 - 哔哩哔哩",
                1.0,
                269.0,
                1.0,
                source_app="Chrome",
                artist="周杰伦",
            )
            mc.cover_manager = SimpleNamespace(capture_dir=data_dir / "cap")
            captured_kwargs: dict = {}

            class _FakeDialog:
                def __init__(self, **kw):
                    captured_kwargs.update(kw)
                    self.cover_submitted = MagicMock()
                    self.finished = MagicMock()

                def show(self):
                    pass

                def raise_(self):
                    pass

                def activateWindow(self):
                    pass

                def close(self):
                    pass

            with patch("sing_cover_ui.LearnCoverDialog", _FakeDialog):
                mc.open_learn_cover_dialog()
            self.assertEqual(captured_kwargs.get("initial_title"), "晴天")
            self.assertEqual(captured_kwargs.get("initial_artist"), "周杰伦")

    def test_desktop_state_mini_player_journal_and_cover_store_consume_clean_titles(self):
        wall = datetime(2026, 12, 9, 14, 0)
        with tempfile.TemporaryDirectory(prefix="miku-v42-p1-consumers-") as tmp:
            root = Path(tmp)
            agenda = Agenda(root)
            st = DesktopState()
            st.observe_music("playing", "千本樱 [4K] - 哔哩哔哩", 10.0, source_app="Chrome")
            self.assertEqual(st.active_title, "千本樱")

            # 无来源时使用通用「正在播放」，不再硬编码「QQ音乐正在播放」
            snap_no_src = st.snapshot(12.0, wall, "sing", "playing", "晴天 (Official MV) - YouTube", agenda)
            facts_no_src = json.loads(summary_text({"desktop": snap_no_src}))
            self.assertEqual(facts_no_src.get("正在播放"), "晴天")
            self.assertNotIn("QQ音乐正在播放", facts_no_src)

            # 有来源时保留播放器名并清洗标题
            snap_sp = st.snapshot(
                14.0, wall, "sing", "playing", "ODDS&ENDS | Spotify", agenda,
                music_source_app="SpotifyAB.SpotifyMusic!Spotify",
            )
            facts_sp = json.loads(summary_text({"desktop": snap_sp}))
            self.assertEqual(facts_sp.get("Spotify正在播放"), "ODDS&ENDS")

            # memory_journal 按清洗后曲名聚合写入与查询
            from contextlib import closing, contextmanager

            db_path = root / "journal.sqlite3"
            with closing(sqlite3.connect(db_path)) as conn:
                ensure_journal_schema(conn)
                record_activity_rows(conn, "2026-12-09", {
                    "千本樱 - 哔哩哔哩": 100.0,
                    "千本樱 [4K]": 80.0,
                    "深海少女 (Official MV)": 150.0,
                })
                conn.commit()
                top_day = query_top_song_for_day(conn, "2026-12-09")
                self.assertEqual(top_day, ("千本樱", 180.0))

                @contextmanager
                def _open_ctx():
                    conn.row_factory = sqlite3.Row
                    yield conn, None

                # 构造缺失 memory_cards 表以外的最小查询环境
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS memory_cards "
                    "(id TEXT, space TEXT, owner TEXT, status TEXT, title TEXT, content TEXT, source TEXT, created REAL, updated REAL)"
                )
                summary = query_period_summary(root, db_path, _open_ctx, "2026-12-09", "2026-12-09")
                self.assertEqual(summary["top_songs"][0], ("千本樱", 180.0))
                self.assertEqual(summary["top_songs"][1], ("深海少女", 150.0))

            # SingCoverStore 自动清洗入库标题与模糊查询
            store = SingCoverStore(root / "covers_data")
            wav_file = root / "demo.wav"
            wav_file.write_bytes(b"RIFF")
            tr = store.add_track(title="千本樱【4K60FPS】 - 哔哩哔哩", artist="黒うさP", audio_path=wav_file)
            self.assertEqual(tr.title, "千本樱")
            found = store.find_by_query("千本樱 (Official MV) - YouTube")
            self.assertIsNotNone(found)
            self.assertEqual(found.id, tr.id)

            # MiniPlayer 展示清洗后的标题与歌手 tooltip
            from PySide6.QtWidgets import QWidget

            host = QWidget()
            self.addCleanup(host.deleteLater)
            mp = MiniPlayer(host)
            self.addCleanup(mp.deleteLater)
            mp.set_track(TrackInfo("Tell Your World (Official MV) - YouTube", 10.0, 240.0, 1.0, source_app="Chrome", artist="livetune"))
            self.assertEqual(mp._full_title, "Tell Your World")
            self.assertEqual(mp.title.toolTip(), "Tell Your World — livetune")


class ExpandedVocaloidCatalogTests(unittest.TestCase):
    """验证 60+ 首纯正 V 家曲目库、三层防误报、三重冷却与纪念日专属词。"""

    def test_catalog_has_60_plus_authentic_songs_and_special_day_lines(self):
        self.assertGreaterEqual(len(VOCALOID_CLASSICS), 60)
        ids = [s.song_id for s in VOCALOID_CLASSICS]
        self.assertEqual(len(set(ids)), len(VOCALOID_CLASSICS))

        rec = VocaloidEggRecognizer()
        for song in VOCALOID_CLASSICS:
            self.assertEqual(len(song.lines), 2, f"{song.song_id} 应配置 2 条温柔克制台词")
            all_aliases = song.distinctive_aliases + song.standalone_or_context_aliases + song.context_required_aliases
            self.assertTrue(all_aliases)
            artist = song.producers[0] if song.producers else "初音ミク"
            hit = rec.identify(all_aliases[0], artist=artist)
            self.assertIsNotNone(hit, f"{song.song_id} 首别名未能识别")
            self.assertEqual(hit[0].song_id, song.song_id)

        # 新扩容日 V 与中 V 正例命中
        new_positives = (
            ("里表恋人", "", "two_faced_lovers"),
            ("阳炎眩乱", "", "kagerou_daze"),
            ("Lagtrain", "", "lagtrain"),
            ("神っぽいな", "", "god_ish"),
            ("Mesmerizer", "", "mesmerizer"),
            ("拼凑的断音", "", "patchwork_staccato"),
            ("明日的夜空哨戒班", "", "night_sky_patrol"),
            ("心做し", "", "kokoronashi"),
            ("1/6 -out of the gravity-", "", "one_sixth_gravity"),
            ("普通DISCO", "", "putong_disco"),
            ("权御天下", "", "quanyu_tianxia"),
            ("九九八十一", "", "jiujiu_bashiyi"),
            ("霜雪千年", "", "shuangxue_qiannian"),
            ("达拉崩吧", "", "dalabengba"),
            ("勾指起誓", "", "gouzhi_qishi"),
            ("Phony", "ツミキ", "phony"),
            ("Monitoring", "DECO*27", "monitoring"),
            ("Venom", "Kairiki Bear", "venom"),
            ("Glow", "keeno", "glow"),
        )
        for title, artist, expected_id in new_positives:
            with self.subTest(pos=title):
                hit = rec.identify(title, artist=artist)
                self.assertIsNotNone(hit, f"期望命中 {expected_id}")
                self.assertEqual(hit[0].song_id, expected_id)

        # 新增短词/日常英文词防误报
        new_negatives = (
            ("Phony", ""),
            ("Phony Love", "Pop Singer"),
            ("Monitoring", ""),
            ("System Monitoring", ""),
            ("Venom", "Eminem"),
            ("Salamander", "Nature Doc"),
            ("Glow", "Ed Sheeran"),
            ("Charles", "Ray Charles"),
            ("Donut Hole", "Baking Show"),
            ("催眠术", "魔术表演"),
            ("真实之口", "罗马旅游"),
            ("Teo", "Some Pop Artist"),
        )
        for title, artist in new_negatives:
            with self.subTest(neg=title, artist=artist):
                self.assertIsNone(rec.identify(title, artist=artist))

        # 纪念日专属词：08-31 初音生日 & 03-09 39 Day 均已填充且可正确抽取
        self.assertIn("miku_birthday", SPECIAL_DAY_SONG_LINES)
        self.assertIn("miku_39_day", SPECIAL_DAY_SONG_LINES)
        self.assertTrue(SPECIAL_DAY_SONG_LINES["miku_birthday"])
        self.assertTrue(SPECIAL_DAY_SONG_LINES["miku_39_day"])

        bday_hit = rec.match("Tell Your World", now=1000.0, day_iso="2026-08-31", special_day_key="miku_birthday")
        self.assertIsNotNone(bday_hit)
        self.assertIn(bday_hit.line, SPECIAL_DAY_SONG_LINES["miku_birthday"]["tell_your_world"])

        rec.reset_cooldowns()
        day39_hit = rec.match("39 Music!", now=2000.0, day_iso="2026-03-09", special_day_key="miku_39_day")
        self.assertIsNotNone(day39_hit)
        self.assertIn(day39_hit.line, SPECIAL_DAY_SONG_LINES["miku_39_day"]["39_music"])


class HanfuAmbientNotesAndPajamaZeroCopyTests(unittest.TestCase):
    """验证汉服（春装/冬装）唱歌常驻轻音符像素 alpha <= 0.22、零遮脸、关闭零拷贝及睡衣平歌零拷贝。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.assets = ROOT / "assets"
        cls.puppet = PuppetRenderer(cls.assets)

    def test_hanfu_ambient_notes_alpha_cap_outer_lanes_zero_face_occlusion_and_audio_breathing(self):
        self.assertAlmostEqual(MAX_HANFU_AMBIENT_ALPHA, 0.22, places=4)
        w, h = 270, 284

        for skin in ("kimono", "winter_hanfu"):
            max_alpha = 0
            total_drawn = 0
            left_pixels = 0
            right_pixels = 0
            for phase in (0.0, 0.8, 1.85, 3.2, 5.1):
                img = QImage(w, h, QImage.Format_ARGB32_Premultiplied)
                img.fill(Qt.transparent)
                with QPainter(img) as p:
                    ok = paint_hanfu_ambient_notes(p, w, h, phase, sound_level=1.0, enabled=True, skin_key=skin)
                self.assertTrue(ok)
                for y in range(h):
                    for x in range(w):
                        c = img.pixelColor(x, y)
                        a = c.alpha()
                        if a <= 0:
                            continue
                        total_drawn += 1
                        if a > max_alpha:
                            max_alpha = a
                        # 严格校验所有绘制像素仅落于左右外侧通道 [0.105w..0.22w] 或 [0.78w..0.895w]，面部中心区绝对 0 像素
                        x_norm = x / float(w)
                        if 0.24 <= x_norm <= 0.76:
                            self.fail(f"{skin} 轻音符渗入头脸/主体区: x_norm={x_norm:.3f}, y={y}, alpha={a}")
                        if x_norm < 0.24:
                            left_pixels += 1
                        elif x_norm > 0.76:
                            right_pixels += 1
            self.assertGreater(total_drawn, 80)
            self.assertGreater(left_pixels, 20)
            self.assertGreater(right_pixels, 20)
            self.assertLessEqual(
                max_alpha / 255.0,
                0.22 + 1e-6,
                f"{skin} 轻音符像素 alpha={max_alpha / 255.0:.4f} 超出 0.22 硬封顶",
            )

        # 音频电平呼吸：sound_level=1.0 的像素最大 alpha 严格大于 sound_level=0.0
        def _max_alpha_for_level(lvl: float) -> int:
            img = QImage(w, h, QImage.Format_ARGB32_Premultiplied)
            img.fill(Qt.transparent)
            with QPainter(img) as p:
                paint_hanfu_ambient_notes(p, w, h, 1.85, sound_level=lvl, enabled=True, skin_key="kimono")
            return max(img.pixelColor(x, y).alpha() for y in range(h) for x in range(w))

        self.assertGreater(_max_alpha_for_level(1.0), _max_alpha_for_level(0.0))

        # 睡衣与关闭开关时严格零绘制且零拷贝
        base = QImage(64, 64, QImage.Format_ARGB32_Premultiplied)
        base.fill(Qt.transparent)
        self.assertIs(
            apply_vocaloid_overlays(base, phase=1.2, skin_key="kimono", stage_fx_enabled=False, ambient_notes=True),
            base,
        )
        self.assertIs(
            apply_vocaloid_overlays(base, phase=1.2, skin_key="pajama", stage_fx_enabled=True, ambient_notes=True, chorus_mix=0.0),
            base,
        )
        with QPainter(base) as p:
            self.assertFalse(paint_hanfu_ambient_notes(p, 64, 64, 1.2, enabled=True, skin_key="pajama"))
            self.assertFalse(paint_hanfu_ambient_notes(p, 64, 64, 1.2, enabled=False, skin_key="kimono"))

    def test_pipeline_hanfu_flat_sing_draws_ambient_notes_while_pajama_flat_sing_zero_copy(self):
        base_pajama_img = QImage(200, 214, QImage.Format_ARGB32_Premultiplied)
        base_pajama_img.fill(Qt.transparent)

        class _ZeroCopyPajama:
            def render_singing(self, *_a, **_kw):
                return base_pajama_img

        class _TransparentHanfuStage:
            def render(self, size, *_a, **_kw):
                img = QImage(size, size + 14, QImage.Format_ARGB32_Premultiplied)
                img.fill(Qt.transparent)
                return img

        settings = {"daylight_lighting": False, "music_beat_reactive": True, "sing_stage_fx": True}
        controller = SimpleNamespace(
            store=SimpleNamespace(settings=settings),
            local_now=lambda: datetime(2026, 12, 9, 14, 0),
            active_mode="sing",
            transition_kind="",
            activity_elapsed=lambda _now: 1.85,
            voice_until=0.0,
            ambience=SimpleNamespace(umbrella=0.0),
            closing=False,
            animation_paused=False,
            qq_monitor=None,
            music=SimpleNamespace(
                intensity_tracker=SongIntensityTracker(),
                local_cover_audio_sample=lambda _now=None: (0.25, 0.0),
            ),
        )

        # 1) 睡衣平歌（ballad，chorus_mix == 0）：严格零拷贝直接返回同一 QImage 对象
        pajama_pet = SimpleNamespace(
            controller=controller,
            is_pajama=True,
            skin_key="pajama",
            pajama_renderer=_ZeroCopyPajama(),
            renderer=self.puppet,
            base_renderer=self.puppet,
            comfort=SimpleNamespace(renderer=lambda r: r, clear_costume_cache=lambda: None),
            hand_fan=SimpleNamespace(lift=0.0, reset=lambda: None),
            weather_visible=lambda: False,
            width=lambda: 200,
            x=lambda: 0.0,
            world_x=0.0,
            phase=0.5,
            pose=Pose(),
            devicePixelRatioF=lambda: 1.0,
            talk_until=0.0,
            bubble=SimpleNamespace(isVisible=lambda: False),
            motion=None,
            isVisible=lambda: True,
            prepare_activity=lambda: _TransparentHanfuStage(),
        )
        pajama_pipe = PetSkinPipeline(pajama_pet, assets_dir=self.assets)
        pajama_frame = pajama_pipe.activity_frame(10.0)
        self.assertIs(pajama_frame, base_pajama_img, "睡衣平歌态不得触发离屏拷贝")

        # 2) 汉服（春装/冬装）平歌（ballad，chorus_mix == 0）：sing_stage_fx=True 绘制常驻轻音符；False 严格零绘制
        for skin in ("kimono", "winter_hanfu"):
            hanfu_pet = SimpleNamespace(
                controller=controller,
                is_pajama=False,
                skin_key=skin,
                pajama_renderer=None,
                renderer=self.puppet,
                base_renderer=self.puppet,
                comfort=SimpleNamespace(renderer=lambda r: r, clear_costume_cache=lambda: None),
                hand_fan=SimpleNamespace(lift=0.0, reset=lambda: None),
                weather_visible=lambda: False,
                width=lambda: 200,
                x=lambda: 0.0,
                world_x=0.0,
                phase=0.5,
                pose=Pose(),
                devicePixelRatioF=lambda: 1.0,
                talk_until=0.0,
                bubble=SimpleNamespace(isVisible=lambda: False),
                motion=None,
                isVisible=lambda: True,
                prepare_activity=lambda: _TransparentHanfuStage(),
            )
            hanfu_pipe = PetSkinPipeline(hanfu_pet, assets_dir=self.assets)
            settings["sing_stage_fx"] = True
            frame_on = hanfu_pipe.activity_frame(10.0)
            self.assertNotEqual(
                bytes(frame_on.constBits()),
                b"\x00" * frame_on.sizeInBytes(),
                f"{skin} 平歌开启 sing_stage_fx 应绘出常驻轻音符",
            )
            settings["sing_stage_fx"] = False
            frame_off = hanfu_pipe.activity_frame(10.1)
            self.assertEqual(
                bytes(frame_off.constBits()),
                b"\x00" * frame_off.sizeInBytes(),
                f"{skin} 关闭 sing_stage_fx 必须严格零绘制",
            )


if __name__ == "__main__":
    unittest.main()
