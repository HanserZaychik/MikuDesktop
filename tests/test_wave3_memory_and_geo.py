"""Wave 3A 单元测试：内置 SQLite+FTS5 记忆引擎、便携态手账闭环、每日花笺真实保存反馈与离线城市经纬度表。"""
from contextlib import closing
from datetime import date, datetime
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtNetwork import QNetworkReply
from PySide6.QtWidgets import QApplication

from chat_history import ChatHistory
import cn_cities_geo
from cn_cities_geo import lookup_city
from daily_lot_ui import DailyLotDialog
from desktop_memory import DesktopMemory, OWNER, SPACE, _index_class
from local_memory_index import LocalMemoryIndex, tokens
from seasonal import SeasonalAmbience
from settings_store import Store


class LocalMemoryIndexTests(unittest.TestCase):
    def test_fts5_triggers_crud_chinese_bigrams_and_space_isolation(self):
        with closing(sqlite3.connect(":memory:")) as db:
            idx = LocalMemoryIndex(db, "desktop_private")
            other = LocalMemoryIndex(db, "qq_private")
            self.assertTrue(idx.fts)

            # 校验纯 SQL 触发器已建立
            triggers = {
                row[0]
                for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='trigger'"
                ).fetchall()
            }
            self.assertTrue({"memory_cards_ai", "memory_cards_au", "memory_cards_ad"} <= triggers)

            id1 = idx.put(OWNER, kind="preference", title="喜好", content="我最喜欢冰抹茶拿铁。", source="s/1", evidence="聊天")
            id2 = idx.put(OWNER, kind="news", title="近况", content="我周三下午要毕业答辩。", source="s/2", evidence="聊天")
            id3 = idx.put(OWNER, kind="note", title="手记", content="记得买鲜花。", source="s/3", evidence="手动")
            other.put(OWNER, kind="preference", title="喜好", content="外部空间的抹茶记录。", source="s/1", evidence="QQ")
            db.commit()

            # 中文关键词精准命中且空间严格隔离
            for kw, expected_id in (("抹茶", id1), ("答辩", id2), ("周三", id2), ("茶", id1)):
                hits = idx.search(OWNER, kw, pinned=False, limit=4)
                self.assertTrue(hits, msg=f"关键词 {kw!r} 应命中")
                self.assertEqual(hits[0]["id"], expected_id)
                self.assertTrue(all("外部空间" not in h["content"] for h in hits))

            # recent / list / update / history / rollback
            recent = idx.recent(OWNER, limit=2)
            self.assertEqual(len(recent), 2)
            idx.update(OWNER, id3, content="周三下课后顺路买向日葵。", pinned=True)
            db.commit()
            updated = idx.get(OWNER, id3)
            self.assertEqual(updated["version"], 2)
            self.assertEqual(updated["pinned"], 1)
            self.assertIn("向日葵", updated["content"])
            self.assertEqual(len(idx.history(OWNER, id3)), 2)

            # delete 后清理 FTS5 与版本，且同 source 不会复活
            idx.delete(OWNER, id1)
            db.commit()
            self.assertEqual(idx.search(OWNER, "抹茶", pinned=False), [])
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM memory_fts WHERE id=?", (id1,)).fetchone()[0], 0
            )
            idx.put(OWNER, kind="preference", title="喜好", content="我最喜欢冰抹茶拿铁。", source="s/1", evidence="重扫")
            db.commit()
            self.assertEqual(idx.search(OWNER, "抹茶", pinned=False), [])

            # forget 仅清空当前命名空间，不影响其他空间
            idx.forget(OWNER)
            db.commit()
            self.assertEqual(idx.list(OWNER), [])
            self.assertEqual(len(other.list(OWNER)), 1)

    def test_degraded_like_fallback_without_fts5_still_matches_chinese(self):
        with closing(sqlite3.connect(":memory:")) as db:
            idx = LocalMemoryIndex(db, "desktop_private")
            # 模拟无 FTS5 编译环境，强制走 SQL LIKE 检索分支
            idx.fts = False
            idx.put(OWNER, kind="preference", title="喜好", content="平时最爱喝宇治抹茶。", source="l/1", evidence="聊天")
            idx.put(OWNER, kind="promise", title="约定", content="周三晚上一起庆祝答辩顺利。", source="l/2", evidence="聊天")
            db.commit()

            for kw, expect_sub in (("抹茶", "宇治抹茶"), ("答辩", "答辩顺利"), ("周三", "周三晚上"), ("茶", "宇治抹茶")):
                hits = idx.search(OWNER, kw, pinned=False, limit=4)
                self.assertTrue(hits, msg=f"退化 LIKE 模式应命中 {kw!r}")
                self.assertIn(expect_sub, hits[0]["content"])

    def test_tokens_filters_stopwords_and_handles_mixed_text(self):
        toks = tokens("我们周三讨论Python答辩和抹茶")
        self.assertIn("周三", toks)
        self.assertIn("答辩", toks)
        self.assertIn("抹茶", toks)
        self.assertIn("python", toks)
        self.assertNotIn("我们", toks)


class PortableDesktopMemoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_empty_none_or_invalid_bot_root_falls_back_to_local_index(self):
        _index_class.cache_clear()
        self.assertIs(_index_class(""), LocalMemoryIndex)
        self.assertIs(_index_class(None), LocalMemoryIndex)
        self.assertIs(_index_class(str(self.root / "nonexistent_bot")), LocalMemoryIndex)

        mem = DesktopMemory(self.root, "")
        self.assertEqual(mem.bot_root, "")
        ident = mem.add("便携版无外仓直接记一笔")
        self.assertTrue(ident)
        stats, rows, more = mem.page()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["content"], "便携版无外仓直接记一笔")
        self.assertFalse(more)

    def test_portable_full_lifecycle_stats_search_and_recall_for_prompt(self):
        mem = DesktopMemory(self.root, "")

        # 1. 空目录无数据库时 recall_for_prompt 安全返回 [] 且不创建空库文件
        self.assertEqual(mem.recall_for_prompt("抹茶", limit=6), [])
        self.assertFalse(mem.path.exists())

        # 2. 同步聊天归档 + 写入手记 + 每日花笺 + 陪伴/听歌/专注统计
        history = ChatHistory(self.root)
        history.append({"role": "user", "text": "我最喜欢抹茶千层蛋糕。", "time": "2026-05-01T10:00:00", "source": "chat"})
        history.append({"role": "user", "text": "我周三要参加毕业答辩。", "time": "2026-05-02T14:30:00", "source": "chat"})
        mem.sync()

        note_id = mem.add("周五别忘了给窗台薄荷浇水。")
        lot_text = "【每日花笺 · 2026-05-02】早樱（上上签 · 温柔的开端）：风过枝头未留痕。 宜：轻快开局。"
        lot_id1 = mem.remember_lot("2026-05-02", lot_text)
        lot_id2 = mem.remember_lot("2026-05-02", lot_text)
        lot_id3 = mem.add(lot_text)  # 与 remember_lot 同文不重复入库
        self.assertEqual(lot_id1, lot_id2)
        self.assertEqual(lot_id1, lot_id3)

        # 活动天数、歌曲时长、番茄钟专注统计
        mem.record_activity(date(2026, 5, 1), {"千本樱": 120, "星屑乌托邦": 60})
        mem.record_activity(date(2026, 5, 3), {"千本樱": 90})
        mem.record_focus(date(2026, 5, 2), 25, "整理实验数据")
        mem.record_focus(date(2026, 5, 3), 35, "准备答辩讲稿")

        (first, days, top_song), rows, more = mem.page()
        self.assertEqual(first, "2026-05-01")
        self.assertEqual(days, 3)
        self.assertEqual(top_song, ("千本樱", 210.0))
        self.assertEqual(mem.focus_stats(), (2, 60))
        self.assertEqual(len(rows), 4)
        self.assertFalse(more)

        # 3. 置顶、编辑、乐观锁保护、中文搜索与删除
        target = next(r for r in rows if r["id"] == note_id)
        mem.change(target, content="周五晚上给窗台薄荷和迷迭香浇水。", pinned=True)
        with self.assertRaises(ValueError):
            mem.change(target, delete=True)

        search_rows = mem.page("迷迭香")[1]
        self.assertEqual(len(search_rows), 1)
        self.assertTrue(search_rows[0]["pinned"])

        # 4. recall_for_prompt 精准召回并附带置顶记忆
        prompt_matcha = mem.recall_for_prompt("我平时喜欢吃什么甜点？抹茶", limit=6)
        self.assertTrue(any("抹茶千层蛋糕" in line for line in prompt_matcha))
        self.assertTrue(any("迷迭香" in line for line in prompt_matcha))

        prompt_defense = mem.recall_for_prompt("周三答辩", limit=6)
        self.assertTrue(any("毕业答辩" in line for line in prompt_defense))

        prompt_limited = mem.recall_for_prompt("", limit=2)
        self.assertEqual(len(prompt_limited), 2)

        # 5. 删除条目生效且彻底移除 FTS5 记录
        mem.change(search_rows[0], delete=True)
        self.assertEqual(mem.page("迷迭香")[1], [])
        with closing(sqlite3.connect(mem.path)) as db:
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM memory_fts WHERE id=?", (note_id,)).fetchone()[0], 0
            )


class DailyLotSaveFeedbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.now = lambda: datetime(2026, 5, 10, 9, 30)

    def test_save_to_journal_succeeds_and_actually_persists_without_bot_root(self):
        dlg = DailyLotDialog(self.root, self.now)
        self.addCleanup(dlg.close)
        emitted = []
        dlg.save_to_journal_requested.connect(emitted.append)

        dlg.finish_draw()
        ok = dlg.save_to_journal()
        self.assertTrue(ok)
        self.assertTrue(dlg.current_record["saved_to_journal"])
        self.assertFalse(dlg.journal_button.isEnabled())
        self.assertEqual(dlg.journal_button.text(), "已记入手账")
        self.assertIn("已把今日花笺收进记忆手账", dlg.hint.text())
        self.assertEqual(len(emitted), 1)

        # 真正落盘到便携版 sqlite 手账，且模拟主窗口再次 add() 不会重复写入
        mem = DesktopMemory(self.root, "")
        mem.add(emitted[0])
        _, rows, _ = mem.page()
        self.assertEqual(len(rows), 1)
        self.assertIn(dlg.current_record["lot"].flower, rows[0]["content"])
        self.assertTrue(dlg.lot_store.today_record(self.now())["saved_to_journal"])

    def test_save_to_journal_reports_honest_error_when_memory_write_fails(self):
        dlg = DailyLotDialog(self.root, self.now)
        self.addCleanup(dlg.close)
        emitted = []
        dlg.save_to_journal_requested.connect(emitted.append)
        dlg.finish_draw()

        with patch.object(DesktopMemory, "remember_lot", side_effect=PermissionError("access denied")):
            ok = dlg.save_to_journal()

        self.assertFalse(ok)
        self.assertFalse(dlg.current_record["saved_to_journal"])
        self.assertTrue(dlg.journal_button.isEnabled())
        self.assertEqual(dlg.journal_button.text(), "记入手账")
        self.assertIn("保存失败", dlg.hint.text())
        self.assertIn("权限", dlg.hint.text())
        self.assertNotIn("收进记忆手账", dlg.hint.text())
        self.assertEqual(emitted, [])
        self.assertFalse(dlg.lot_store.today_record(self.now())["saved_to_journal"])

    def test_save_to_journal_reports_honest_error_when_saver_or_lot_store_returns_false(self):
        # 1. 自定义 journal_saver 返回 False
        dlg = DailyLotDialog(self.root, self.now, journal_saver=lambda _text: False)
        self.addCleanup(dlg.close)
        emitted = []
        dlg.save_to_journal_requested.connect(emitted.append)
        dlg.finish_draw()

        self.assertFalse(dlg.save_to_journal())
        self.assertFalse(dlg.current_record["saved_to_journal"])
        self.assertTrue(dlg.journal_button.isEnabled())
        self.assertIn("保存失败", dlg.hint.text())
        self.assertEqual(emitted, [])

        # 2. mark_saved_to_journal 返回 False 时同样不假报成功
        dlg2 = DailyLotDialog(self.root, self.now, journal_saver=lambda _text: True)
        self.addCleanup(dlg2.close)
        emitted2 = []
        dlg2.save_to_journal_requested.connect(emitted2.append)
        dlg2.finish_draw()
        with patch.object(dlg2.lot_store, "mark_saved_to_journal", return_value=False):
            self.assertFalse(dlg2.save_to_journal())
        self.assertFalse(dlg2.current_record["saved_to_journal"])
        self.assertTrue(dlg2.journal_button.isEnabled())
        self.assertIn("保存失败", dlg2.hint.text())
        self.assertEqual(emitted2, [])


class OfflineCitiesGeoAndSeasonalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_geo_module_size_and_comprehensive_city_lookup(self):
        geo_path = Path(cn_cities_geo.__file__)
        self.assertLess(geo_path.stat().st_size, 35 * 1024, "cn_cities_geo.py 体积必须小于 35 KB")

        # 全部 34 个省级行政区均可命中
        provinces = (
            "北京", "天津", "上海", "重庆", "河北", "山西", "内蒙古", "辽宁", "吉林", "黑龙江",
            "江苏", "浙江", "安徽", "福建", "江西", "山东", "河南", "湖北", "湖南", "广东",
            "广西", "海南", "四川", "贵州", "云南", "西藏", "陕西", "甘肃", "青海", "宁夏",
            "新疆", "台湾", "香港", "澳门",
        )
        for prov in provinces:
            hit = lookup_city(prov)
            self.assertIsNotNone(hit, msg=f"省级行政区 {prov} 未命中")
            lat, lon, name = hit
            self.assertTrue(-90 <= lat <= 90 and -180 <= lon <= 180)
            self.assertTrue(name)

        # 高频城市、带后缀、区县、简称、复合地名与海外热门城市
        cases = (
            ("北京", "北京市", 39.90, 116.41),
            ("北京市", "北京市", 39.90, 116.41),
            ("朝阳区", "北京市 · 朝阳区", 39.92, 116.44),
            ("北京市朝阳区", "北京市 · 朝阳区", 39.92, 116.44),
            ("朝阳市", "辽宁省 · 朝阳市", 41.57, 120.45),
            ("辽宁省朝阳市", "辽宁省 · 朝阳市", 41.57, 120.45),
            ("海淀", "北京市 · 海淀区", 39.96, 116.30),
            ("上海", "上海市", 31.23, 121.47),
            ("浦东", "上海市 · 浦东新区", 31.22, 121.54),
            ("上海浦东", "上海市 · 浦东新区", 31.22, 121.54),
            ("深圳", "广东省 · 深圳市", 22.54, 114.06),
            ("杭州", "浙江省 · 杭州市", 30.27, 120.15),
            ("余杭", "杭州市 · 余杭区", 30.28, 119.99),
            ("浙江省杭州市余杭区", "杭州市 · 余杭区", 30.28, 119.99),
            ("成都", "四川省 · 成都市", 30.57, 104.07),
            ("西安", "陕西省 · 西安市", 34.34, 108.94),
            ("南京", "江苏省 · 南京市", 32.06, 118.80),
            ("武汉", "湖北省 · 武汉市", 30.59, 114.31),
            ("长沙", "湖南省 · 长沙市", 28.23, 112.94),
            ("苏州", "江苏省 · 苏州市", 31.30, 120.59),
            ("昆山", "苏州市 · 昆山市", 31.39, 120.98),
            ("江苏省苏州市昆山市", "苏州市 · 昆山市", 31.39, 120.98),
            ("福州市鼓楼区", "福州市 · 鼓楼区", 26.08, 119.30),
            ("南京市鼓楼区", "南京市 · 鼓楼区", 32.07, 118.77),
            ("天津市河北区", "天津市 · 河北区", 39.15, 117.20),
            ("河北省", "河北省 · 石家庄市", 38.04, 114.51),
            ("吉林省", "吉林省 · 长春市", 43.82, 125.32),
            ("吉林市", "吉林省 · 吉林市", 43.84, 126.55),
            ("海南省", "海南省 · 海口市", 20.04, 110.20),
            ("海南藏族自治州", "青海省 · 海南藏族自治州", 36.29, 100.62),
            ("西双版纳", "云南省 · 西双版纳傣族自治州", 22.01, 100.80),
            ("札幌", "日本 · 札幌", 43.06, 141.35),
            ("东京", "日本 · 东京", 35.68, 139.65),
            ("东京都", "日本 · 东京", 35.68, 139.65),
            ("日本 · 京都", "日本 · 京都", 35.01, 135.77),
            ("纽约", "美国 · 纽约", 40.71, -74.01),
            ("伦敦", "英国 · 伦敦", 51.51, -0.13),
        )
        for query, expected_name, exp_lat, exp_lon in cases:
            with self.subTest(query=query):
                hit = lookup_city(query)
                self.assertEqual(hit, (exp_lat, exp_lon, expected_name))

        # 未知地名、未收录细分郊区与英文地名应返回 None 交由在线地理编码
        for unknown in ("", "   ", "火星城", "亚特兰蒂斯", "南京市溧水区", "Kyoto", "39.9, 116.4"):
            with self.subTest(unknown=unknown):
                self.assertIsNone(lookup_city(unknown))

    def test_seasonal_uses_offline_geo_without_calling_online_geocoding(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            ambience = SeasonalAmbience(store)
            self.addCleanup(ambience.close)
            manager = ambience.manager = Mock()
            replies = []

            def fake_get(_request):
                reply = Mock()
                reply.error.return_value = QNetworkReply.NoError
                reply.bytesAvailable.return_value = 256
                replies.append(reply)
                return reply

            manager.get.side_effect = fake_get

            for place, expected_resolved, expected_host in (
                ("朝阳区", "北京市 · 朝阳区", "weather.cma.cn"),
                ("余杭", "杭州市 · 余杭区", "weather.cma.cn"),
                ("札幌", "日本 · 札幌", "api.open-meteo.com"),
            ):
                with self.subTest(place=place):
                    manager.get.reset_mock()
                    store.settings.update(local_weather=True, weather_place=place)
                    ambience.configure()
                    # 必须直接请求实时天气接口（中国优先 CMA，海外 Open-Meteo），绝不发 geocoding / nominatim 请求
                    self.assertEqual(manager.get.call_count, 1)
                    url = manager.get.call_args.args[0].url()
                    self.assertEqual(url.host(), expected_host)
                    self.assertEqual(ambience.resolved, expected_resolved)

                    stamp = int(time.time())
                    if expected_host == "weather.cma.cn":
                        from datetime import datetime, timedelta, timezone
                        now_dt = datetime.now(timezone(timedelta(hours=8)))
                        replies[-1].readAll.return_value = json.dumps({
                            "code": 0,
                            "data": {
                                "location": {"id": "54433", "name": place, "timezone": 8},
                                "lastUpdate": now_dt.strftime("%Y/%m/%d %H:%M"),
                                "now": {"precipitation": 0.0, "temperature": 21.5, "windSpeed": 2.4},
                                "daily": [{"date": now_dt.strftime("%Y/%m/%d"), "dayCode": 0, "dayText": "晴", "nightCode": 0, "nightText": "晴"}],
                            },
                        }).encode("utf-8")
                    else:
                        replies[-1].readAll.return_value = json.dumps({
                            "current": {
                                "time": stamp,
                                "weather_code": 0,
                                "temperature_2m": 21.5,
                                "is_day": 1,
                                "wind_speed_10m": 2.4,
                            },
                            "current_units": {"temperature_2m": "°C", "wind_speed_10m": "m/s"},
                        }).encode("utf-8")
                    ambience._received(replies[-1], False)
                    self.assertIn(expected_resolved, ambience.status)
                    self.assertIn("21.5 °C", ambience.status)


if __name__ == "__main__":
    unittest.main()
