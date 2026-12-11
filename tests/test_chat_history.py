from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sqlite3
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from chat_history import ChatHistory


class ChatHistoryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.active = self.root / "conversation.json"

    @staticmethod
    def row(i):
        return {"role": "user" if i % 2 else "assistant", "text": f"第 {i} 条♪",
                "time": "2026-11-19T20:00:00", "source": "chat", "extra": [i]}

    def seed(self, records):
        self.active.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")

    def test_migrate_all_legacy_records_and_preserve_duplicates(self):
        old = [self.row(i) for i in range(212)]
        old[28:31] = [old[27]] * 3
        self.seed(old)
        for _ in range(2):
            history = ChatHistory(self.root)
            self.assertEqual(history.warning, "")
            self.assertEqual(history.records, old[-30:])
            self.assertEqual(json.loads(self.active.read_text(encoding="utf-8")), old[-30:])
            self.assertEqual(history.archive_count, 182)
            self.assertEqual(history.archive_page(), old[-60:-30])
            self.assertEqual(history.archive_page(150, 32), old[:32])
            self.assertEqual(history.archive_page(190), [])

    def test_old_file_under_limit_is_readable_and_append_archives_only_overflow(self):
        old = [self.row(i) for i in range(30)]
        self.seed(old)
        history = ChatHistory(self.root)
        self.assertFalse(history.archive_path.exists())
        history.append(self.row(30))
        self.assertEqual(history.archive_page(), old[:1])
        self.assertEqual(history.records, old[1:] + [self.row(30)])
        self.assertEqual(history.records, ChatHistory(self.root).records)

    def test_committed_message_survives_interrupted_recent_file_replacement(self):
        old = [self.row(i) for i in range(31)]
        self.seed(old)
        history = ChatHistory(self.root)
        with patch.object(history, "_write_recent", side_effect=PermissionError):
            history.append(old[-1])
        self.assertTrue(history.warning)
        self.assertEqual(history.archive_count, 2)
        self.assertNotEqual(json.loads(self.active.read_text(encoding="utf-8")), history.records)
        recovered = ChatHistory(self.root)
        self.assertFalse(recovered.warning)
        self.assertEqual(recovered.archive_page() + recovered.records, old + [old[-1]])
        self.assertEqual(json.loads(self.active.read_text(encoding="utf-8")), recovered.records)

    def test_unreadable_legacy_never_overwritten_and_retry_after_repair(self):
        self.active.write_bytes(b"{broken")
        history = ChatHistory(self.root)
        self.assertEqual(history.records, [])
        self.assertTrue(history.warning)
        with self.assertRaises(OSError):
            history.append(self.row(1))
        self.assertEqual(self.active.read_bytes(), b"{broken")
        self.seed([self.row(0)])
        history.append(self.row(1))
        self.assertEqual(history.records, [self.row(0), self.row(1)])
        self.assertFalse(history.warning)

    def test_failed_database_commit_maintains_previous_snapshot_and_can_retry(self):
        class FailOnce(sqlite3.Connection):
            def commit(self):
                raise sqlite3.OperationalError("test rollback")
        history = ChatHistory(self.root)
        history.append(self.row(1))
        with patch.object(history, "_connect", side_effect=lambda: sqlite3.connect(history.archive_path, factory=FailOnce)):
            with self.assertRaises(OSError):
                history.append(self.row(2))
        self.assertEqual(history.records, [self.row(1)])
        history.append(self.row(2))
        self.assertEqual(ChatHistory(self.root).records, [self.row(1), self.row(2)])

    def test_two_writers_migrate_once_and_preserve_each_message(self):
        old = [self.row(i) for i in range(30)]
        self.seed(old)
        left, right = ChatHistory(self.root), ChatHistory(self.root)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(left.append, self.row(100))
            second = pool.submit(right.append, self.row(200))
            first.result()
            second.result()
        history = ChatHistory(self.root)
        self.assertEqual(history.archive_count, 2)
        self.assertEqual(history.archive_page() + history.records[:-2], old)
        self.assertCountEqual(history.records[-2:], [self.row(100), self.row(200)])
        self.assertEqual(json.loads(self.active.read_text(encoding="utf-8")), history.records)

    def test_search_matches_only_literal_body_text_in_stable_newest_first_pages(self):
        rows = [self.row(i) for i in range(65)]
        needle = "冬天🌸100%_('Miku').*"
        for i in (3, 34, 35, 62):
            rows[i]["text"] = f"<b>今天 {needle} & 明天</b>"
        rows[20]["source"] = needle
        rows[48]["text"] = "冬天🌸100AA('Miku').*"
        self.seed(rows)
        history = ChatHistory(self.root)
        hits = history.search_messages("  " + needle.upper() + " ", limit=2)
        self.assertEqual(hits, [(63, rows[62]), (36, rows[35])])
        history.append({"role": "user", "text": needle})
        self.assertEqual(history.search_messages(needle, before=hits[-1][0]), [(35, rows[34]), (4, rows[3])])
        self.assertEqual(history.search_messages(""), [])
        self.assertEqual(history.search_messages(" \t"), [])
        self.assertEqual(history.search_messages("16000", limit=0), [])

    def test_context_surrounds_exact_duplicate_across_archive_cut_and_extends_at_edges(self):
        rows = [self.row(i) for i in range(67)]
        rows[7] = rows[35] = {"role": "assistant", "text": "海风"}
        self.seed(rows)
        history = ChatHistory(self.root)
        hit, _ = history.search_messages("海风")[0]
        self.assertEqual(hit, 36)
        context = history.context_messages(hit)
        self.assertEqual(context, list(enumerate(rows[30:41], 31)))
        self.assertEqual(history.adjacent_messages(context[0][0], "older", 2),
                         [(29, rows[28]), (30, rows[29])])
        self.assertEqual(history.adjacent_messages(context[-1][0], "newer", 2),
                         [(42, rows[41]), (43, rows[42])])
        self.assertEqual(history.context_messages(1, 2), list(enumerate(rows[:3], 1)))
        self.assertEqual(history.context_messages(67, 2), list(enumerate(rows[-3:], 65)))
        self.assertEqual(history.context_messages(36, 0), [(36, rows[35])])
        self.assertEqual(history.context_messages(999), [])
        self.assertEqual(history.adjacent_messages(1, "older", 10), [])
        self.assertEqual(history.adjacent_messages(67, "newer", 10), [])

    def test_legacy_search_is_read_only_and_ids_survive_first_append(self):
        self.seed([self.row(i) for i in range(30)])
        before = self.active.read_bytes()
        history = ChatHistory(self.root)
        hit = history.search_messages("第 28 ")[0][0]
        context = history.context_messages(hit)
        self.assertEqual(history.adjacent_messages(hit, "newer"), [(30, self.row(29))])
        self.assertFalse(history.archive_path.exists())
        self.assertEqual(self.active.read_bytes(), before)
        history.append(self.row(30))
        self.assertEqual(history.context_messages(hit)[:-1], context)
        self.assertEqual(history.search_messages("第 28 ")[0][0], hit)

    def test_missing_database_during_search_is_not_silently_recreated(self):
        history = ChatHistory(self.root)
        history.append(self.row(1))
        history.archive_path.rename(self.root / "moved.sqlite3")
        with self.assertRaises(OSError):
            history.search_messages("任意")
        with self.assertRaises(OSError):
            history.context_messages(1)
        self.assertFalse(history.archive_path.exists())

    def test_background_legacy_search_keeps_its_snapshot_through_migration(self):
        rows = [self.row(i) for i in range(30)]
        self.seed(rows)
        history = ChatHistory(self.root)
        reading, resume = Event(), Event()

        def delayed_match(text):
            reading.set()
            if not resume.wait(5):
                raise TimeoutError("search test")
            return True

        with patch("chat_history.keyword_pattern") as pattern, ThreadPoolExecutor(max_workers=1) as pool:
            pattern.return_value.search.side_effect = delayed_match
            query = pool.submit(history.search_messages, "条")
            try:
                self.assertTrue(reading.wait(5))
                history.append(self.row(30))
            finally:
                resume.set()
            self.assertEqual(query.result(), list(reversed(list(enumerate(rows, 1)))))
        self.assertEqual(history.search_messages("条", limit=1), [(31, self.row(30))])
