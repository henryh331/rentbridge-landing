import sys, pathlib, unittest
sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))
import lead_sync

class T(unittest.TestCase):
    def test_parse(self):
        lead = lead_sync.parse_lead((pathlib.Path(__file__).parent / "sample_lead.html").read_text())
        self.assertEqual(lead["name"], "Santiago Bazan")
        self.assertEqual(lead["email"], "zantibazan84@gmail.com")
        self.assertEqual(lead["phone"], "+13236782044")
        self.assertEqual(lead["lead_id"], "#8E3-2B3-C244")
        self.assertEqual(lead["location"], "Los Angeles, CA, 90049")
        self.assertEqual(lead["case_summary"]["cause of injury"], "Mental Injury")
        p = lead_sync.build_payload(lead)
        self.assertEqual(p["lead_source"], "Avvo")
    def test_non_lead(self):
        self.assertIsNone(lead_sync.parse_lead("<p>hello</p>"))

unittest.main()
