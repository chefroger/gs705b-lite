import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from vocab_review import due_words, next_review
from voice_tools import Notes, voice_intent


class VoiceToolsTest(unittest.TestCase):
    def test_commands_match_without_intercepting_news(self):
        self.assertEqual(voice_intent("早上好。"), ("brief", ""))
        self.assertEqual(voice_intent("复习昨天背错的词"), ("review", ""))
        self.assertEqual(voice_intent("复习昨天背错的单词。"), ("review", ""))
        self.assertEqual(voice_intent("记一下，明天带钥匙。"), ("note_add", "明天带钥匙"))
        self.assertEqual(voice_intent("读第二条便签"), ("note_read", "二"))
        self.assertIsNone(voice_intent("今天有什么新闻"))
        self.assertIsNone(voice_intent("复习措辞。"))

    def test_notes_keep_stable_numbers_and_support_readback(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "notes.json"
            now = datetime(2026, 12, 19, tzinfo=timezone.utc)
            self.assertIn("第1条", Notes(path).reply("note_add", "明天带钥匙", now))
            self.assertIn("钥匙", Notes(path).reply("note_list", "", now))
            self.assertIn("钥匙", Notes(path).reply("note_read", "一", now))
            self.assertIn("已删除", Notes(path).reply("note_delete", "一", now))
            self.assertIn("第2条", Notes(path).reply("note_add", "买鸡蛋", now))

    def test_wrong_words_are_migrated_and_spaced(self):
        today = date(2026, 12, 19)
        word = {"w": "example"}
        self.assertEqual(due_words([word], {}, today), [word])
        entry = next_review(today, None, correct=False)
        self.assertEqual(due_words([word], {"example": entry}, today), [])
        today += timedelta(days=1)
        self.assertEqual(due_words([word], {"example": entry}, today), [word])
        for span in (1, 3, 7):
            entry = next_review(today, entry, correct=True)
            self.assertEqual(entry["due"], (today + timedelta(days=span)).isoformat())
            self.assertEqual(next_review(today, entry, correct=True), entry)
            today += timedelta(days=span)
        self.assertIsNone(next_review(today, entry, correct=True))
