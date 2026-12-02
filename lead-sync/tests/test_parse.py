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
    def test_non_lead(self):
        self.assertIsNone(lead_sync.parse_lead("<p>hello</p>"))

unittest.main()
