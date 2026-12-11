import asyncio
from contextlib import closing
from datetime import date
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

from bridge import Bridge
from chat_history import ChatHistory
from desktop_memory import DesktopMemory, OWNER, _index_class, extract_notes
from test_bridge import MockBackend

_BOT_ROOT_ENV = os.environ.get("MIKU_BOT_ROOT", "").strip()
BOT = Path(_BOT_ROOT_ENV) if _BOT_ROOT_ENV else Path("_unset_miku_bot_root_")
AVAILABLE = bool(_BOT_ROOT_ENV) and (BOT / "miku_bot/core/memory.py").is_file()


class NoteSelection(unittest.TestCase):
    def test_recognizes_user_statements_and_keeps_actual_wording(self):
        self.assertEqual(list(extract_notes("我不太喜欢草莓。明天我们一起听歌吧！")),
                         [("preference", "我不太喜欢草莓。"), ("promise", "明天我们一起听歌吧！")])
        self.assertEqual(list(extract_notes("我明天要答辩，你会来为我加油吗？")), [("news", "我明天要答辩")])
        self.assertEqual(list(extract_notes("我最喜欢什么？假如我最喜欢小葱。你好！")), [])
        self.assertEqual(list(extract_notes("请记住，把兔子的绰号写成翡翠。")), [("note", "把兔子的绰号写成翡翠。")])


@unittest.skipUnless(AVAILABLE, "需要本地 Miku_bot MemoryIndex")
class JournalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.memory = DesktopMemory(self.root, BOT)

    def test_chat_worker_recalls_past_archive_beyond_history_and_separates_spaces(self):
        history = ChatHistory(self.root)
        for idx in range(66):
            history.append({"role":"user" if idx==0 else "assistant", "text":"我最喜欢翡翠乌龙。" if not idx else "今天风很好。",
                            "time":f"2026-04-{1+idx%2:02d}T12:00:00", "source":"chat"})
        backend = MockBackend()
        bridge = Bridge(BOT, self.root, backend=backend)
        self.memory.sync()
        with closing(sqlite3.connect(self.memory.path)) as db, db:
            other = _index_class(str(BOT))(db, "qq_private")
            other.put(OWNER, kind="note", title="喜好", content="隔离的乌龙记忆", source="private", evidence="")
            self.assertTrue(other.fts)
        result = asyncio.run(bridge.handle({"id":1, "kind":"chat","text":"我平时喜欢喝什么茶？"}))
        self.assertTrue(result["ok"])
        prompt = backend.calls[-1][-1]["content"]
        self.assertIn("翡翠乌龙",prompt)
        self.assertNotIn("隔离",prompt)
        self.assertNotIn("翡翠乌龙",backend.calls[-1][0]["content"])
        self.assertEqual(len(bridge.history.rows),2)
        self.assertNotIn("翡翠乌龙",str(bridge.history.rows))
        stats, rows, more = self.memory.page()
        self.assertEqual(stats,("2026-04-01",2,None))
        self.assertEqual(len(rows),1)
        self.assertIn("第 1 条",rows[0]["evidence"])
        self.assertFalse(more)
        asyncio.run(bridge.close())

    def test_user_edits_win_over_reindex_and_removal_drops_all_versions(self):
        chat = ChatHistory(self.root)
        row = {"role":"user","text":"我很喜欢薄荷茶。","time":"2026-05-11T18:00:00"}
        chat.append(row)
        self.memory.sync()
        saved = self.memory.page()[1][0]
        self.memory.change(saved, content="现在偏爱茉莉花茶。", pinned=True)
        with self.assertRaises(ValueError):
            self.memory.change(saved, delete=True)
        chat.append(row)
        self.memory.sync()
        new = self.memory.page("茉莉")[1][0]
        self.assertTrue(new["pinned"])
        self.assertEqual(self.memory.recall("不相干的话题")[0]["记忆"],"现在偏爱茉莉花茶。")
        self.memory.change(new, delete=True)
        chat.append(row)
        self.memory.sync()
        self.assertEqual(self.memory.recall("薄荷茶"),[])
        self.assertEqual(self.memory.page()[1],[])
        with closing(sqlite3.connect(self.memory.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM memory_versions").fetchone()[0],0)
            self.assertEqual(db.execute("SELECT count(*) FROM memory_fts").fetchone()[0],0)

    def test_import_legacy_history_with_unknown_date_and_song_accumulation(self):
        (self.root/"desktop_history.json").write_text(json.dumps({"messages":[
            {"role":"user","content":"我正在学吉他。"},{"role":"assistant","content":"我最喜欢冰淇淋。"}]}))
        self.memory.sync()
        self.memory.sync()
        stats, notes, _ = self.memory.page()
        self.assertEqual(len(notes),1)
        self.assertEqual(notes[0]["created"],0)
        self.assertEqual(stats,(None,0,None))
        day = date(2026,7,1)
        self.memory.record_activity(day, {"初音未来": 40})
        self.memory.record_activity(day, {"初音未来": 30, "晚风": 45})
        self.memory.record_activity(date(2026,7,4),{})
        self.assertEqual(self.memory.page()[0],("2026-07-01",2,("初音未来",70)))
        ident = self.memory.add("周五先去花店")
        self.assertEqual(self.memory.page("花店")[1][0]["id"], ident)
        self.assertTrue(self.memory.page(size=1)[2])
        self.assertFalse(self.memory.page(offset=1,size=1)[2])
