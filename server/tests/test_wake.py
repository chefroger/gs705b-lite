import unittest

from wake import MAX_WAKE_PCM, WAKE_MAGIC, matches_wake_phrase, valid_wake_packet


class WakeRecognitionTest(unittest.TestCase):
    def test_only_standalone_wake_phrase(self):
        for transcript in ("你好，智伴。", "你好 智版！", "你好智班", "你好，主吧。", "你好，小智！"):
            with self.subTest(transcript=transcript):
                self.assertTrue(matches_wake_phrase(transcript))
        for transcript in ("今天天气怎么样", "你好，智伴，现在几点？", "我说了你好智伴", ""):
            with self.subTest(transcript=transcript):
                self.assertFalse(matches_wake_phrase(transcript))

    def test_short_fixed_format_audio(self):
        self.assertTrue(valid_wake_packet(WAKE_MAGIC + bytes(3200)))
        self.assertTrue(valid_wake_packet(WAKE_MAGIC + bytes(MAX_WAKE_PCM)))
        self.assertFalse(valid_wake_packet(WAKE_MAGIC + bytes(MAX_WAKE_PCM + 2)))
        self.assertFalse(valid_wake_packet(WAKE_MAGIC + bytes(6399)))
        self.assertFalse(valid_wake_packet(bytes(6400)))
