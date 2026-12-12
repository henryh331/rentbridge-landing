import sys, os, pathlib, tempfile, unittest, datetime as dt
sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))
os.environ["OUTREACH_STATE_FILE"] = tempfile.mktemp(suffix=".json")
import outreach

T0 = dt.datetime(2026, 12, 12, tzinfo=dt.timezone.utc)

class T(unittest.TestCase):
    def setUp(self):
        pathlib.Path(os.environ["OUTREACH_STATE_FILE"]).unlink(missing_ok=True)
        self.sent = []
        self.nobody = lambda email, since: False
        self.send = lambda to, s, b: self.sent.append((to, s, b))

    def test_names(self):
        self.assertEqual(outreach.first_name("Mustafa SULIMAN"), "Mustafa")
        self.assertEqual(outreach.first_name("cora fowler"), "Cora")
        self.assertEqual(outreach.first_name("MARIO X"), "Mario")
        self.assertEqual(outreach.first_name(""), "there")

    def test_render(self):
        subj, body = outreach.render("immediate", "Joanne Smith")
        self.assertTrue(body.startswith("Hi Joanne,\n\nWe’re reaching out"))
        self.assertIn("immediate compensation", body)

    def test_dry_run_sends_nothing(self):
        os.environ["OUTREACH_MODE"] = "dry-run"
        outreach.enroll("k", "Joanne", "j@example.com", now=T0)
        outreach.run_due(T0, self.send, self.nobody)
        self.assertEqual(self.sent, [])

    def test_test_mode_redirects_and_schedule(self):
        os.environ["OUTREACH_MODE"] = "test"
        outreach.enroll("k", "Joanne", "real@example.com", now=T0)
        outreach.run_due(T0, self.send, self.nobody); outreach.run_due(T0, self.send, self.nobody)       # no double send
        outreach.run_due(T0 + dt.timedelta(days=3), self.send, self.nobody)                  # nothing due
        outreach.run_due(T0 + dt.timedelta(days=4), self.send, self.nobody)                  # day 4
        outreach.run_due(T0 + dt.timedelta(days=7), self.send, self.nobody)                  # week 1
        outreach.run_due(T0 + dt.timedelta(days=30), self.send, self.nobody)                 # done
        self.assertEqual(len(self.sent), 3)
        self.assertTrue(all(to == "demoashishbgs@gmail.com" for to, _, _ in self.sent))
        self.assertIn("Just wanted to check in", self.sent[1][2])
        self.assertIn("Are you still looking", self.sent[2][2])

    def test_live_goes_to_lead_and_skips_stale(self):
        os.environ["OUTREACH_MODE"] = "live"
        outreach.enroll("k", "Joanne", "real@example.com", now=T0)
        outreach.run_due(T0 + dt.timedelta(days=8), self.send, self.nobody)  # script was down: send only latest
        self.assertEqual([(t, "Are you still" in b) for t, _, b in self.sent], [("real@example.com", True)])

    def test_reply_stops_followups(self):
        os.environ["OUTREACH_MODE"] = "live"
        outreach.enroll("k", "Joanne", "real@example.com", now=T0)
        outreach.run_due(T0, self.send, self.nobody)                       # first email always goes
        outreach.run_due(T0 + dt.timedelta(days=4), self.send, lambda e, s: True)  # lead replied
        outreach.run_due(T0 + dt.timedelta(days=7), self.send, self.nobody)        # stays stopped
        self.assertEqual(len(self.sent), 1)
        self.assertIn("replied", outreach._load()["k"]["stopped"])

    def test_reply_check_failure_holds_followup(self):
        os.environ["OUTREACH_MODE"] = "live"
        outreach.enroll("k", "Joanne", "real@example.com", now=T0)
        outreach.run_due(T0, self.send, self.nobody)
        def boom(e, s): raise OSError("imap down")
        outreach.run_due(T0 + dt.timedelta(days=4), self.send, boom)       # held, not sent
        self.assertEqual(len(self.sent), 1)
        outreach.run_due(T0 + dt.timedelta(days=4), self.send, self.nobody)  # retried later
        self.assertEqual(len(self.sent), 2)

    def test_workcomp_sequence(self):
        os.environ["OUTREACH_MODE"] = "live"
        outreach.enroll("w", "Mario Valdepena", "m@example.com", "workcomp", now=T0)
        for d in (0, 4, 7):
            outreach.run_due(T0 + dt.timedelta(days=d), self.send, self.nobody)
        self.assertEqual(len(self.sent), 3)
        b = [x[2] for x in self.sent]
        self.assertTrue(b[0].startswith("Hi Mario,"))
        self.assertIn("8am to 10 pm", b[0]); self.assertTrue(b[0].endswith("Thank you,\nAccident Defenders"))
        self.assertIn("on the job", b[1]); self.assertIn("work injury", b[2])
        self.assertNotIn("car", b[0].lower().replace("carry", ""))

    def test_no_email_not_enrolled(self):
        self.assertFalse(outreach.enroll("k2", "X", "", now=T0))

unittest.main()
