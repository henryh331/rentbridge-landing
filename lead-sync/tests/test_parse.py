import sys, pathlib, unittest
sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))
import lead_sync

class T(unittest.TestCase):
    def test_parse(self):
        lead = lead_sync.parse_lead((pathlib.Path(__file__).parent / "sample_lead.html").read_text())
        self.assertEqual(lead["name"], "Test Lead")
        self.assertEqual(lead["email"], "test-lead@example.com")
        self.assertEqual(lead["phone"], "+15555550100")
        self.assertEqual(lead["lead_id"], "#AAA-111-B222")
        self.assertEqual(lead["location"], "Los Angeles, CA, 90049")
        self.assertEqual(lead["case_summary"]["cause of injury"], "Mental Injury")
        self.assertEqual(lead["description"], "Example description.")
        p = lead_sync.build_payload(lead)
        self.assertEqual(p["lead_source"], "Avvo")
    def test_lbm(self):
        lead = lead_sync.parse_lbm((pathlib.Path(__file__).parent / "sample_lbm.html").read_text())
        self.assertEqual((lead["name"], lead["email"], lead["phone"]), ("Test CALLER", "test-lead@example.com", "+15555550100"))
        self.assertEqual(lead["lead_id"], "LBM-150000001")
        p = lead_sync.build_payload(lead, lead_sync.SOURCES[1])
        self.assertEqual(p["lead_source"], "Legal Brand Marketing")
        self.assertEqual(p["lead_source_detail"], {"value": "LBM - Car Accident"})
        self.assertEqual(p["tags"], ["lead", "car-accident"])
        self.assertEqual(p["pipeline_id"], "b6a103e1-736a-4d5b-87b3-52abcd5160bc")
        self.assertEqual(p["priority"], "medium")
    def test_ilg(self):
        lead = lead_sync.parse_ilg((pathlib.Path(__file__).parent / "sample_ilg.html").read_text())
        self.assertEqual((lead["name"], lead["email"], lead["phone"]), ("Test", "test-lead@example.com", "+14085550100"))
        self.assertEqual(lead["location"], "Sacramento, California")
        p = lead_sync.build_payload(lead, lead_sync.SOURCES[2])
        self.assertEqual(p["lead_source"], "Injury Lead Gen")
    def test_subject_filter(self):
        import re
        r = lead_sync.CAR_SUBJECT_RE
        self.assertTrue(re.search(r, "(FREE LEAD) New Auto Accident Lead | Mike From Sacramento", re.I))
        self.assertTrue(re.search(r, "Legal Brand Marketing Auto Accident Lead", re.I))
        self.assertFalse(re.search(r, "Legal Brand Marketing Workers Compensation Lead", re.I))
        self.assertFalse(re.search(r, "Lead Refund Approval/Denial", re.I))
    def test_non_lead(self):
        self.assertIsNone(lead_sync.parse_lead("<p>hello</p>"))

unittest.main()
