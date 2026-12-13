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
        self.fresh = lambda entry, stage: None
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
        outreach.run_due(T0, self.send, self.nobody, crm=self.fresh)
        self.assertEqual(self.sent, [])

    def test_test_mode_redirects_and_schedule(self):
        os.environ["OUTREACH_MODE"] = "test"
        outreach.enroll("k", "Joanne", "real@example.com", now=T0)
        outreach.run_due(T0, self.send, self.nobody, crm=self.fresh); outreach.run_due(T0, self.send, self.nobody, crm=self.fresh)       # no double send
        outreach.run_due(T0 + dt.timedelta(days=3), self.send, self.nobody, crm=self.fresh)                  # nothing due
        outreach.run_due(T0 + dt.timedelta(days=4), self.send, self.nobody, crm=self.fresh)                  # day 4
        outreach.run_due(T0 + dt.timedelta(days=7), self.send, self.nobody, crm=self.fresh)                  # week 1
        outreach.run_due(T0 + dt.timedelta(days=30), self.send, self.nobody, crm=self.fresh)                 # done
        self.assertEqual(len(self.sent), 3)
        self.assertTrue(all(to == "demoashishbgs@gmail.com" for to, _, _ in self.sent))
        self.assertIn("Just wanted to check in", self.sent[1][2])
        self.assertIn("Are you still looking", self.sent[2][2])

    def test_live_goes_to_lead_and_skips_stale(self):
        os.environ["OUTREACH_MODE"] = "live"
        outreach.enroll("k", "Joanne", "real@example.com", now=T0)
        outreach.run_due(T0 + dt.timedelta(days=8), self.send, self.nobody, crm=self.fresh)  # script was down: send only latest
        self.assertEqual([(t, "Are you still" in b) for t, _, b in self.sent], [("real@example.com", True)])

    def test_reply_stops_followups(self):
        os.environ["OUTREACH_MODE"] = "live"
        outreach.enroll("k", "Joanne", "real@example.com", now=T0)
        outreach.run_due(T0, self.send, self.nobody, crm=self.fresh)                       # first email always goes
        outreach.run_due(T0 + dt.timedelta(days=4), self.send, lambda e, s: True, crm=self.fresh)  # lead replied
        outreach.run_due(T0 + dt.timedelta(days=7), self.send, self.nobody, crm=self.fresh)        # stays stopped
        self.assertEqual(len(self.sent), 1)
        self.assertIn("replied", outreach._load()["k"]["stopped"])

    def test_reply_check_failure_holds_followup(self):
        os.environ["OUTREACH_MODE"] = "live"
        outreach.enroll("k", "Joanne", "real@example.com", now=T0)
        outreach.run_due(T0, self.send, self.nobody, crm=self.fresh)
        def boom(e, s): raise OSError("imap down")
        outreach.run_due(T0 + dt.timedelta(days=4), self.send, boom, crm=self.fresh)       # held, not sent
        self.assertEqual(len(self.sent), 1)
        outreach.run_due(T0 + dt.timedelta(days=4), self.send, self.nobody, crm=self.fresh)  # retried later
        self.assertEqual(len(self.sent), 2)

    def test_workcomp_sequence(self):
        os.environ["OUTREACH_MODE"] = "live"
        outreach.enroll("w", "Mario Valdepena", "m@example.com", "workcomp", now=T0)
        for d in (0, 4, 7):
            outreach.run_due(T0 + dt.timedelta(days=d), self.send, self.nobody, crm=self.fresh)
        self.assertEqual(len(self.sent), 3)
        b = [x[2] for x in self.sent]
        self.assertTrue(b[0].startswith("Hi Mario,"))
        self.assertIn("8am to 10 pm", b[0]); self.assertTrue(b[0].endswith("Thank you,\nAccident Defenders"))
        self.assertIn("on the job", b[1]); self.assertIn("work injury", b[2])
        self.assertNotIn("car", b[0].lower().replace("carry", ""))

    def test_crm_contacted_stops_everything(self):
        os.environ["OUTREACH_MODE"] = "live"
        outreach.enroll("k", "Joanne", "real@example.com", "car", now=T0)
        outreach.run_due(T0, self.send, self.nobody, crm=lambda e, s: "CRM status is 'contacted'")
        outreach.run_due(T0 + dt.timedelta(days=4), self.send, self.nobody, crm=self.fresh)
        self.assertEqual(self.sent, [])
        self.assertIn("contacted", outreach._load()["k"]["stopped"])

    def test_crm_status_changes_midway(self):
        os.environ["OUTREACH_MODE"] = "live"
        outreach.enroll("k", "Joanne", "real@example.com", "car", now=T0)
        outreach.run_due(T0, self.send, self.nobody, crm=self.fresh)
        outreach.run_due(T0 + dt.timedelta(days=4), self.send, self.nobody, crm=lambda e, s: "CRM status is 'contacted'")
        outreach.run_due(T0 + dt.timedelta(days=7), self.send, self.nobody, crm=self.fresh)
        self.assertEqual(len(self.sent), 1)

    def test_crm_error_holds(self):
        os.environ["OUTREACH_MODE"] = "live"
        outreach.enroll("k", "Joanne", "real@example.com", "car", now=T0)
        def boom(e, s): raise OSError("api down")
        outreach.run_due(T0, self.send, self.nobody, crm=boom)
        self.assertEqual(self.sent, [])
        outreach.run_due(T0, self.send, self.nobody, crm=self.fresh)
        self.assertEqual(len(self.sent), 1)

    def test_crm_stop_reason_logic(self):
        import io, json as _json
        entry = {"email": "a@x.com", "sequence": "car", "column_id": None}
        def fake(records):
            class R(io.BytesIO):
                def __enter__(s): return s
                def __exit__(s, *a): pass
            return lambda req, timeout=0: R(_json.dumps({"data": records}).encode())
        col = outreach._DEFAULT_COLUMN["car"]
        orig = outreach.urllib.request.urlopen
        try:
            cases = [
                ([{"email": "a@x.com", "status": "lead", "column_id": col}], "immediate", None),
                ([{"email": "a@x.com", "status": "Contacted", "column_id": col}], "day4", "CRM status is 'contacted'"),
                ([{"email": "a@x.com", "status": "lead", "column_id": "other"}], "day4", "lead moved to another pipeline column"),
                ([{"email": "a@x.com", "status": "lead", "column_id": col, "do_not_email": True}], "day4", "marked do-not-email"),
                ([{"email": "a@x.com", "status": "lead", "column_id": col, "tags": ["lead", "Contacted"]}], "day4", "lead tagged 'contacted'"),
                ([{"email": "a@x.com", "status": "lead", "column_id": col, "tags": ["lead", "car-accident"]}], "day4", None),
                ([], "day4", "lead no longer in CRM"),
                ([], "immediate", None),
            ]
            for records, stage, expected in cases:
                outreach.urllib.request.urlopen = fake(records)
                self.assertEqual(outreach.crm_stop_reason(entry, stage), expected, (records, stage))
        finally:
            outreach.urllib.request.urlopen = orig

    def test_no_email_not_enrolled(self):
        self.assertFalse(outreach.enroll("k2", "X", "", now=T0))

unittest.main()
