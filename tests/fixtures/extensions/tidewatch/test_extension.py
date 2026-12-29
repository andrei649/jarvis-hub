import unittest

from main import call, command, on_event, register


class TideWatchTest(unittest.TestCase):
    def test_the_declared_surface(self):
        self.assertEqual(register()["tools"], ["tidewatch.highest"])

    def test_the_handlers(self):
        self.assertEqual(call("tidewatch.highest", {"levels": [1, 3, 2]})["highest"], 3)
        self.assertEqual(command("tide_report", "noon"), "tide_report: NOON")
        self.assertIsNone(on_event("tool.completed", {"event": "tool.completed"}))
