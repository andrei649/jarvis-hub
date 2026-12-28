import json
import unittest

from main import channel, register

KEYS = {"bot_key": "stand-in"}


class LoopChatTest(unittest.TestCase):
    def test_a_page_of_messages(self):
        asked = channel("ext-loopchat-main", "poll", {"cursor": "7", "secrets": KEYS})
        self.assertEqual(asked["query"], {"after": "7"})
        body = json.dumps({"updates": [{"n": 8, "chat": "c", "from": "u", "text": "hi", "private": True}]})
        read = channel("ext-loopchat-main", "received", {"cursor": "7", "status": 200, "body": body})
        self.assertEqual((read["cursor"], read["messages"][0]["text"]), ("8", "hi"))

    def test_it_declares_its_channel(self):
        self.assertEqual(register()["channels"], ["ext-loopchat-main"])
