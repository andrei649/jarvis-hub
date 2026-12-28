"""Nerva runs these in the sealed container before it asks you for the install. Run them yourself with
``python -m unittest test_extension`` in this folder."""
import unittest

from main import call, command, on_event, register


class TideNotesTest(unittest.TestCase):
    def test_it_offers_what_the_descriptor_declares(self):
        self.assertEqual(register(), {"tools": ["tide_notes.turns"], "commands": ["tide_note"],
                                      "events": ["tool.completed"]})

    def test_it_finds_high_and_low_water(self):
        self.assertEqual(call("tide_notes.turns", {"levels": [1, 3, 2, 0.5, 4]})["turns"], [
            {"at": 1, "level": 3.0, "turn": "high"}, {"at": 3, "level": 0.5, "turn": "low"}])
        self.assertEqual(call("tide_notes.turns", {})["turns"], [])

    def test_the_command_answers_with_a_text(self):
        self.assertEqual(command("tide_note", "1, 3, 2"), "high water 3.0 at measurement 1")
        self.assertIn("No high or low water", command("tide_note", ""))

    def test_it_takes_the_event_it_asked_for(self):
        self.assertIsNone(on_event("tool.completed", {"tool": "calendar.read", "status": "ok"}))
        with self.assertRaises(ValueError):
            on_event("session.started", {})
