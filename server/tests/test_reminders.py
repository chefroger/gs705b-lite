import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from reminders import parse_reminder, reminder_reply


class ReminderCommandsTest(unittest.TestCase):
    def setUp(self):
        self.local = ZoneInfo("Asia/Shanghai")
        self.now = datetime(2026, 12, 19, 13, 30, tzinfo=self.local)

    def test_relative_duration_and_names(self):
        self.assertEqual(parse_reminder("请帮我倒计时５分钟，煮面。", self.now), {
            "action": "add", "kind": "timer", "seconds": 300, "label": "煮面",
        })
        self.assertEqual(parse_reminder("一个半小时后提醒我关火。", self.now)["seconds"], 5400)
        self.assertEqual(parse_reminder("设置一个五分钟的计时器", self.now)["seconds"], 300)
        self.assertIsInstance(parse_reminder("倒计时999小时", self.now), str)
        self.assertIsNone(parse_reminder("今天天气怎么样", self.now))

    def test_wall_time_and_daylight_savings(self):
        due = parse_reminder("明天早上七点半提醒我起床", self.now)["due"]
        self.assertEqual(datetime.fromtimestamp(due, self.local),
                         datetime(2026, 12, 20, 7, 30, tzinfo=self.local))
        due = parse_reminder("晚上八点提醒我收衣服", self.now)["due"]
        self.assertEqual(datetime.fromtimestamp(due, self.local).hour, 20)
        self.assertIsInstance(parse_reminder("今天早上八点提醒我开会", self.now), str)
        london = ZoneInfo("Europe/London")
        now = datetime(2026, 3, 28, 10, tzinfo=london)
        self.assertIsInstance(parse_reminder("明天上午一点半提醒我", now), str)
        due = parse_reminder("明天上午八点提醒我", now)["due"]
        self.assertEqual(datetime.fromtimestamp(due, ZoneInfo("UTC")).hour, 7)

    def test_cancel_and_acknowledgment(self):
        self.assertEqual(parse_reminder("取消煮面计时器", self.now), {
            "action": "cancel", "kind": "timer", "label": "煮面",
        })
        self.assertEqual(parse_reminder("取消提醒关火", self.now)["label"], "关火")
        self.assertEqual(parse_reminder("取消所有计时器", self.now)["action"], "cancel_all")
        self.assertEqual(parse_reminder("还有几个提醒", self.now), {"action": "list"})
        self.assertIn("请先查询", reminder_reply({"action": "add"}, {}, self.now))
        self.assertIn("5分钟", reminder_reply({"action": "list"}, {"status": "ok", "count": 2, "seconds": 300}, self.now))
