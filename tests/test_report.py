import unittest

from cutting_force import CutInputs, estimate
import materials
import report


class TestReport(unittest.TestCase):
    def test_payload_groups_and_flags(self):
        rows = []
        for k, m in materials.MATERIALS.items():
            i = CutInputs(10, 4, 0.05, 5, 3, m["kc11"], m["mc"], spindle_rpm=8000)
            rows.append((k, i, estimate(i), False, False))
        sp = report.setup_payload("S", rows)
        self.assertEqual(len(sp["ops"]), len(rows))
        self.assertGreaterEqual(sp["worst"], 0)
        self.assertLess(sp["worst"], len(rows))
        self.assertEqual(
            sp["ops"][sp["worst"]]["fres_nom"],
            max(o["fres_nom"] for o in sp["ops"]),
        )

    def test_empty_setup_payload(self):
        sp = report.setup_payload("Empty", [])
        self.assertEqual(sp["worst"], -1)
        self.assertEqual(sp["ops"], [])

    def test_payload_marks_estimated(self):
        i = CutInputs(10, 4, 0.05, 5, 3, 850, 0.23, spindle_rpm=8000)
        sp = report.setup_payload("S", [("finish", i, estimate(i), True, True)])
        self.assertTrue(sp["ops"][0]["ae_est"])
        self.assertTrue(sp["ops"][0]["ap_est"])

    @unittest.expectedFailure
    def test_fr_and_fa_are_rake_banded(self):
        i = CutInputs(
            10, 4, 0.05, 5, 3, 850, 0.23,
            spindle_rpm=8000, rake_min_deg=12, rake_max_deg=20,
        )
        op = report.op_payload("Slot", i, estimate(i), False, False)
        self.assertIsInstance(op["fr"], list)
        self.assertEqual(len(op["fr"]), 2)
        self.assertLess(op["fr"][0], op["fr"][1])
        self.assertIsInstance(op["fa"], list)
        self.assertEqual(len(op["fa"]), 2)
        self.assertLess(op["fa"][0], op["fa"][1])


if __name__ == "__main__":
    unittest.main()
