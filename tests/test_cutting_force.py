import math
import unittest

from cutting_force import CutInputs, estimate


class TestCuttingForce(unittest.TestCase):
    def test_slot_vs_finish_force_ordering(self):
        slot = estimate(CutInputs(10, 4, 0.05, 10, 5, 850, 0.23, spindle_rpm=8000))
        fin = estimate(CutInputs(10, 4, 0.05, 0.5, 5, 850, 0.23, spindle_rpm=8000))
        self.assertGreater(slot.tangential_N, fin.tangential_N * 3)

    def test_thinner_chip_raises_kc(self):
        a = estimate(CutInputs(10, 4, 0.10, 5, 3, 850, 0.23))
        b = estimate(CutInputs(10, 4, 0.02, 5, 3, 850, 0.23))
        self.assertGreater(b.specific_force, a.specific_force)

    def test_steel_harder_than_alu(self):
        alu = estimate(CutInputs(10, 4, 0.05, 5, 3, kc11=850, mc=0.23))
        steel = estimate(CutInputs(10, 4, 0.05, 5, 3, kc11=2000, mc=0.26))
        self.assertGreater(steel.tangential_N, 2 * alu.tangential_N)

    def test_components_and_resultant(self):
        r = estimate(CutInputs(10, 4, 0.05, 5, 3, kc11=850, mc=0.23))
        self.assertGreater(r.radial_N, 0)
        self.assertGreater(r.axial_N, 0)
        self.assertGreater(r.resultant_N, max(r.tangential_N, r.radial_N, r.axial_N))

    def test_rake_band_lowers_force_with_more_rake(self):
        low = estimate(CutInputs(10, 4, 0.05, 5, 3, kc11=850, mc=0.23, rake_min_deg=0, rake_max_deg=6))
        high = estimate(CutInputs(10, 4, 0.05, 5, 3, kc11=850, mc=0.23, rake_min_deg=14, rake_max_deg=20))
        self.assertLess(high.band_hi, low.band_hi)
        self.assertLessEqual(low.band_lo, low.band_hi)
        self.assertLessEqual(high.band_lo, high.band_hi)

    def test_half_immersion_engagement_90_deg(self):
        r = estimate(CutInputs(10, 4, 0.05, 5, 2, 850, 0.23))
        self.assertAlmostEqual(r.engagement_deg, 90.0, places=6)
        self.assertEqual(r.cutting_power_W, 0.0)
        self.assertGreater(r.tangential_N, 0.0)
        self.assertEqual(r.band_lo, 1.0)
        self.assertEqual(r.band_hi, 1.0)

    def test_ae_greater_than_diameter_clamped_with_warning(self):
        r = estimate(CutInputs(10, 4, 0.05, 15, 2, 850, 0.23))
        self.assertTrue(any("clamped" in w for w in r.warnings))
        self.assertAlmostEqual(r.engagement_deg, 180.0, places=6)

    def test_zero_geometry_returns_zero_with_warning(self):
        r = estimate(CutInputs(0, 4, 0.05, 5, 2, 850, 0.23))
        self.assertEqual(r.tangential_N, 0.0)
        self.assertTrue(r.warnings)

    def test_vc_without_rpm_kinematics(self):
        r = estimate(CutInputs(10, 4, 0.05, 5, 2, 850, 0.23, cutting_speed_m_min=150.0))
        self.assertGreater(r.cutting_power_W, 0.0)
        self.assertGreater(r.mrr_cm3_min, 0.0)

    def test_negative_rpm_ignored_with_warning(self):
        r = estimate(CutInputs(10, 4, 0.05, 5, 2, 850, 0.23, spindle_rpm=-500))
        self.assertEqual(r.cutting_power_W, 0.0)
        self.assertTrue(any("spindle_rpm" in w for w in r.warnings))

    def test_deflection_l_cubed_scaling(self):
        r1 = estimate(CutInputs(10, 4, 0.05, 10, 2, 850, 0.23, spindle_rpm=8000, stickout_mm=40))
        r2 = estimate(CutInputs(10, 4, 0.05, 10, 2, 850, 0.23, spindle_rpm=8000, stickout_mm=80))
        self.assertGreater(r1.bending_N, r1.tangential_N)
        self.assertAlmostEqual(r2.deflection_um / r1.deflection_um, 8.0, places=2)

    def test_invalid_lead_angle_returns_zero_with_warning(self):
        for angle in (0.0, 180.0):
            r = estimate(CutInputs(10, 4, 0.05, 5, 2, 850, 0.23, lead_angle_deg=angle))
            self.assertEqual(r.tangential_N, 0.0)
            self.assertTrue(r.warnings)

    def test_non_positive_tool_modulus_returns_zero_deflection_with_warning(self):
        r = estimate(CutInputs(10, 4, 0.05, 5, 2, 850, 0.23, stickout_mm=40, tool_modulus_gpa=0.0))
        self.assertEqual(r.deflection_um, 0.0)
        self.assertTrue(r.warnings)

    def test_invalid_kienzle_params_return_zero_with_warning(self):
        r1 = estimate(CutInputs(10, 4, 0.05, 5, 2, kc11=0.0, mc=0.23))
        r2 = estimate(CutInputs(10, 4, 0.05, 5, 2, kc11=850.0, mc=-0.1))
        self.assertEqual(r1.tangential_N, 0.0)
        self.assertTrue(r1.warnings)
        self.assertEqual(r2.tangential_N, 0.0)
        self.assertTrue(r2.warnings)

    def test_peak_tooth_uses_chip_width_for_lead_angle(self):
        r = estimate(CutInputs(10, 4, 0.05, 5, 2, 850, 0.23, lead_angle_deg=45.0))
        sin_kr = math.sin(math.radians(45.0))
        h_max = 0.05 * sin_kr
        expected_peak = 850 * (h_max ** -0.23) * h_max * (2.0 / sin_kr)
        self.assertAlmostEqual(r.peak_tooth_N, expected_peak, places=4)


if __name__ == "__main__":
    unittest.main()
