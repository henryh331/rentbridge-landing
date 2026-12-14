import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import telegram_bot as tb


class ParseTests(unittest.TestCase):
    def test_email(self):
        self.assertEqual(tb.parse_command("move jane@example.com to contacted"),
                         {"email": "jane@example.com", "name": None, "pipeline": "car"})

    def test_name_with_email_in_parens_prefers_email(self):
        c = tb.parse_command("Move Jane Smith (jane@example.com) lead to contacted")
        self.assertEqual(c["email"], "jane@example.com")

    def test_name_only(self):
        c = tb.parse_command("change the status of Mustafa Khan to contacted")
        self.assertEqual((c["email"], c["name"]), (None, "Mustafa Khan"))

    def test_avvo(self):
        self.assertEqual(tb.parse_command("mark a@b.com as contacted avvo")["pipeline"], "avvo")

    def test_similar_wording(self):
        self.assertIsNotNone(tb.parse_command("set Bob Lee to contacted"))

    def test_not_a_command(self):
        self.assertIsNone(tb.parse_command("hello"))
        self.assertIsNone(tb.parse_command("what is the weather"))


class HandleTests(unittest.TestCase):
    LEAD = {"id": "L1", "name": "Jane Smith", "email": "jane@example.com"}

    def test_single_match_updates(self):
        with mock.patch.object(tb, "find_leads", return_value=[self.LEAD]), \
             mock.patch.object(tb, "mark_contacted") as mc:
            out = tb.handle_text("move jane@example.com to contacted")
        mc.assert_called_once_with("L1", "car")
        self.assertIn("moved to Contacted in Car Accident Leads", out)

    def test_no_match_changes_nothing(self):
        with mock.patch.object(tb, "find_leads", return_value=[]), \
             mock.patch.object(tb, "mark_contacted") as mc:
            out = tb.handle_text("move Nobody to contacted")
        mc.assert_not_called()
        self.assertIn("No lead found", out)

    def test_multiple_matches_asks(self):
        with mock.patch.object(tb, "find_leads", return_value=[self.LEAD, dict(self.LEAD, id="L2")]), \
             mock.patch.object(tb, "mark_contacted") as mc:
            out = tb.handle_text("move Jane to contacted")
        mc.assert_not_called()
        self.assertIn("2 leads match", out)


if __name__ == "__main__":
    unittest.main()
