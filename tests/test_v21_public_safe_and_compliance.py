# -*- coding: utf-8 -*-
"""MikuDesktop v2.1 GitHub 公开合规化与 --public-safe 缺失资产全链路优雅降级端到端验收测试。"""
from __future__ import annotations

from datetime import datetime
import importlib.util
import json
import os
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]

import offline_companion as oc
import sing_audio
import skin_manifest as sm

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication
    import main
    from onboarding_dialog import OnboardingDialog


def _make_pruned_public_assets(dst: Path) -> Path:
    """在临时目录构造一份无 voice_pack / 无 spring-hum.wav / 无 skins/pajama 但保留汉服+冬装的精简资产目录。"""
    src = ROOT / "assets"
    dst.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src / "skin_manifest.json", dst / "skin_manifest.json")
    winter_dst = dst / "skins" / "winter_hanfu"
    winter_dst.mkdir(parents=True, exist_ok=True)
    winter_src = src / "skins" / "winter_hanfu"
    for item in winter_src.iterdir():
        if item.is_file() and item.name not in ("swing-cels.zip", "swing_seat_body.webp"):
            shutil.copy2(item, winter_dst / item.name)
    return dst


class V21ComplianceDocsAndRulesTests(unittest.TestCase):
    """验证 LICENSE、THIRD_PARTY_LICENSES.txt、README、说明书与 .gitignore 合规要件。"""

    def test_license_and_third_party_notices_complete(self):
        lic = (ROOT / "LICENSE").read_text(encoding="utf-8")
        self.assertIn("MIT License", lic)
        self.assertIn("Piapro Character License", lic)
        self.assertIn("非商业", lic)

        tp_root = (ROOT / "THIRD_PARTY_LICENSES.txt").read_text(encoding="utf-8")
        tp_docs = (ROOT / "docs" / "THIRD_PARTY_LICENSES.txt").read_text(encoding="utf-8")
        self.assertEqual(tp_root, tp_docs)
        for token in (
            "LGPL",
            "PySide6",
            "onedir",
            "download.qt.io",
            "IPA Font License",
            "SIL",
            "Open-Meteo",
            "OpenStreetMap",
            "HanserZaychik/MikuDesktop/issues",
        ):
            self.assertIn(token, tp_root, f"THIRD_PARTY_LICENSES.txt 缺少关键合规要素: {token}")

        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("Piapro Character License", readme)
        self.assertIn("IPA Font License", readme)
        self.assertIn("HanserZaychik/MikuDesktop/issues", readme)
        self.assertNotIn("\u90eb\u90fd", readme)

        manual = (ROOT / "docs" / "安装与使用说明书.md").read_text(encoding="utf-8")
        self.assertIn("Piapro Character License", manual)
        self.assertIn("HanserZaychik/MikuDesktop/issues", manual)
        self.assertIn("v2.1", manual)
        for dev_jargon in ("ruff", "basedpyright", "ctypes", "GetWindowTextW", "release-card"):
            self.assertNotIn(dev_jargon, manual)

    def test_gitignore_covers_models_voice_pack_stickers_and_public_release(self):
        gi = (ROOT / ".gitignore").read_text(encoding="utf-8")
        for rule in (
            "data/",
            "demo_video/",
            "release/",
            "build/",
            "art-source/",
            "*.ckpt",
            "*.pth",
            "*.index",
            "*.onnx",
            "assets/voice_pack/",
            "local_tts_dir.txt",
            "local_sing_dir.txt",
            "表情包/",
            "release/github_public/",
        ):
            self.assertIn(rule, gi, f".gitignore 缺少规则: {rule}")


class V21PublicSafeRuntimeDegradationTests(unittest.TestCase):
    """验证缺失 voice_pack / spring-hum.wav / skins/pajama 时的全链路零崩溃优雅降级。"""

    def test_skin_manifest_skips_missing_pajama_at_20h_winter_and_summer(self):
        with tempfile.TemporaryDirectory(prefix="miku_pub_assets_") as td:
            assets = _make_pruned_public_assets(Path(td) / "assets")
            manifest = sm.load_skin_manifest(assets)
            self.assertFalse(sm.is_skin_available("pajama", assets, manifest=manifest))
            self.assertTrue(sm.is_skin_available("winter_hanfu", assets, manifest=manifest))

            # 12 月 21:00 无睡衣应稳稳留在明制冬装（不退化到春装）
            self.assertEqual(
                sm.resolve_skin_for_hour(21, "auto", month=12, assets_dir=assets, only_available=True),
                "winter_hanfu",
            )
            # 6 月 21:00 无睡衣应留在花间汉服
            self.assertEqual(
                sm.resolve_skin_for_hour(21, "auto", month=6, assets_dir=assets, only_available=True),
                "kimono",
            )

            avail = sm.available_skins_dict(assets, manifest=manifest)
            self.assertNotIn("pajama", avail)
            self.assertIn("kimono", avail)
            self.assertIn("winter_hanfu", avail)
            self.assertNotIn("睡衣", avail.get("auto", ""))
            self.assertNotIn("睡衣", sm.auto_mode_announce_hint(assets, manifest=manifest))
            self.assertNotIn("睡衣", sm.skin_choice_tooltip(assets, manifest=manifest))

            # 离线陪伴在无睡衣资产下不给换睡衣无效动作卡片
            eng = oc.OfflineCompanionEngine()
            reply = eng.reply("帮我换上居家睡衣吧", context={"assets_dir": assets}, now=datetime(2026, 12, 11, 21, 0))
            self.assertEqual(reply.get("actions", []), [])
            self.assertIn("汉服", str(reply.get("text", "")))

            # 缺 spring-hum.wav 时 SingAudio.start 返回 False 且不抛错
            sa = sing_audio.SingingAudio(assets)
            self.assertFalse(sa.has_song())
            self.assertFalse(sa.start(0.5))

    @unittest.skipUnless(HAS_QT, "需要 PySide6 运行公开安全版 UI 降级集成测试")
    def test_qt_controller_menu_settings_and_onboarding_graceful_without_pajama_and_voice_pack(self):
        app = QApplication.instance() or QApplication([])
        app.setQuitOnLastWindowClosed(False)
        with tempfile.TemporaryDirectory(prefix="miku_pub_qt_") as td:
            tmp = Path(td)
            pruned_assets = _make_pruned_public_assets(tmp / "assets")
            iso_data = tmp / "data"
            iso_data.mkdir(parents=True, exist_ok=True)
            # 模拟历史配置残留 skin="pajama"
            (iso_data / "settings.json").write_text(
                json.dumps({"skin": "pajama", "voice_pack_enabled": True, "tts_mode": "off"}),
                encoding="utf-8",
            )
            with patch.object(main.native, "IS_WINDOWS", False):
                args = SimpleNamespace(data_dir=iso_data, offline=True, smoke_test=True, show_panel=False)
                # 通过补丁隔离运行时资产探测到裁剪后的临时目录，绝不改动本地真实 assets/
                real_is_avail = sm.is_skin_available

                def _fake_avail(key, assets_root=None, manifest=None):
                    if key == "pajama":
                        return False
                    return real_is_avail(key, assets_root, manifest=manifest)

                import pet_skin_pipeline
                import miku_render.pet_skin_helpers as skin_helpers
                import chat_panel_settings_ui as settings_ui

                with (
                    patch.object(sm, "is_skin_available", side_effect=_fake_avail),
                    patch.object(pet_skin_pipeline, "is_skin_available", side_effect=_fake_avail),
                    patch.object(skin_helpers, "is_skin_available", side_effect=_fake_avail),
                    patch.object(settings_ui, "is_skin_available", side_effect=_fake_avail),
                    patch("miku_services.voice_text_and_pack.VoicePackCatalog.has_clips", return_value=False),
                ):
                    c = main.Controller(app, args, local_now=lambda: datetime(2026, 12, 11, 21, 0))
                    c.tick_timer.stop()
                    c.pet.timer.stop()
                    try:
                        # 1) 12 月 21:00 残留 pajama 平滑回落至 winter_hanfu，且再次 sync 零震荡
                        self.assertEqual(c.pet.skin_key, "winter_hanfu")
                        c.sync_skin_schedule()
                        self.assertEqual(c.pet.skin_key, "winter_hanfu")

                        # 2) 右键装扮菜单无睡衣项，且顶层菜单严格 10 项
                        self.assertNotIn("pajama", c.skin_actions)
                        top_non_sep = [a for a in c.menu.actions() if not a.isSeparator()]
                        self.assertEqual(len(top_non_sep), 10)

                        # 3) 高级与精简设置页隐藏睡衣行与离线语音包卡片，且精简视图不假勾选
                        p = c.panel
                        p.show()
                        app.processEvents()
                        skin_keys_adv = [p.skin_choice.itemData(i) for i in range(p.skin_choice.count())]
                        self.assertNotIn("pajama", skin_keys_adv)
                        self.assertTrue(p.voice_pack_card.isHidden())
                        self.assertTrue(p.pajama_sleep_style.isHidden())
                        self.assertFalse(p.simple_settings_view.voice_enabled.isChecked())
                        self.assertNotIn("离线语音包", p.simple_settings_view.voice_enabled.text())

                        # 4) 新手引导自适应隐藏睡衣与离线语音承诺
                        dlg = OnboardingDialog(c)
                        try:
                            ob_skins = [dlg.skin_choice.itemData(i) for i in range(dlg.skin_choice.count())]
                            self.assertNotIn("pajama", ob_skins)
                            self.assertNotIn("离线语音", dlg.ai_sub_label.text() if hasattr(dlg, "ai_sub_label") else "")
                        finally:
                            dlg.close()
                            dlg.deleteLater()
                    finally:
                        c.shutdown()
                        for w in (c.pet.bubble, c.pet, c.panel, c.menu, c.action_picker, c.motion_preview):
                            if w is not None:
                                w.hide()
                                w.deleteLater()
                        c.deleteLater()
                        app.processEvents()
                        app.sendPostedEvents(None, QEvent.DeferredDelete)


if __name__ == "__main__":
    unittest.main()
