"""Arithmetic oracles and synthetic scheduling; no hardware access."""
from fractions import Fraction
import unittest
from contactmic.timing_model import Overheads, evaluate_budget, simulate_direct_window
from contactmic.usb_acquisition_audit import budget

class TimingModelTests(unittest.TestCase):
    def test_historical_bounds_against_rational_oracle(self):
        report = evaluate_budget()
        rows = {r["name"]: r for r in report["sequences"]}
        expected = {"selected_axis": 45, "optimistic_sparse_lock": 117,
                    "documented_z_through_gz_h": 135, "documented_y_through_gz_h": 153,
                    "documented_x_through_gz_h": 171, "fifo_128_6dof_records": 13851}
        for name, clocks in expected.items():
            self.assertEqual(rows[name]["scl_periods"], clocks)
            self.assertEqual(rows[name]["wire_only_us"], float(Fraction(clocks * 1000000, 400000)))
        loss = 1 - Fraction(400000 * 1000, 117 * 3569987)
        self.assertAlmostEqual(rows["optimistic_sparse_lock"]["wire_only_unserved_fraction"], float(loss), places=14)
        self.assertGreater(float(loss), .0423)
        self.assertFalse(rows["selected_axis"]["wire_fits_reported_high_window"])
        self.assertFalse(rows["optimistic_sparse_lock"]["finite_window"]["meets_medium_loss_necessary_condition"])
        self.assertEqual(rows["fifo_128_6dof_records"]["minimum_updates_discarded_during_one_wire_only_drain"], 123)
        self.assertNotIn("wire_only_unserved_fraction", rows["fifo_128_6dof_records"])
        self.assertEqual(rows["fifo_128_6dof_records"]["full_batch_best_phase_read_mode_loss_fraction"], 123/251)
        self.assertFalse(report["physical_accepted"])

    def test_existing_cm009_audit_remains_consistent(self):
        old = budget()
        for row in evaluate_budget()["sequences"]:
            if row["name"] in old["transactions"]:
                self.assertEqual(old["transactions"][row["name"]]["wire_us_minimum"], row["wire_only_us"])

    def test_assumed_overheads_only_worsen_capacity(self):
        a = evaluate_budget()
        b = evaluate_budget(overheads=Overheads(4, 12, 3, 2, 1))
        for x, y in zip(a["sequences"], b["sequences"]):
            self.assertGreater(y["service_us_with_assumptions"], x["service_us_with_assumptions"])
            key = "capacity_hz_with_assumptions" if "capacity_hz_with_assumptions" in x else "max_batch_drains_hz_with_assumptions"
            self.assertLess(y[key], x[key])
        self.assertEqual(b["sequences"][1]["assumed_extra_us"], 54)

    def test_safe_arithmetic_never_promotes_physical_status(self):
        r = evaluate_budget(source_rate_millihz=895703, reported_drdy_high_us=400)
        self.assertTrue(r["sequences"][0]["wire_fits_reported_high_window"])
        self.assertFalse(r["physical_accepted"])
        self.assertFalse(r["firmware_changed"])

    def test_overclock_and_invalid_assumptions_rejected(self):
        for hz in (0, -1, 400001, True):
            with self.assertRaises(ValueError): evaluate_budget(i2c_hz=hz)
        for delay in (-1, float("nan"), float("inf"), 1e300):
            with self.assertRaises(ValueError): evaluate_budget(overheads=Overheads(driver_per_transaction_us=delay))

    def test_zero_reference_denominator_cannot_pass(self):
        with self.assertRaisesRegex(ValueError,"denominator"):
            evaluate_budget(source_rate_millihz=1,duration_s=1)

    def test_jitter_faults_and_source_denominator(self):
        args = dict(source_rate_hz=1000, intervals=1000, high_window_us=400, read_duration_us=225)
        self.assertEqual(simulate_direct_window(**args)["successful_reads"], 1000)
        r = simulate_direct_window(**args, schedule_delays_us=(0, 200))
        self.assertEqual(r["successful_reads"], 500)
        self.assertEqual(r["post_window_failures"], 500)
        r = simulate_direct_window(**args, i2c_error_intervals=(3, 44, 500))
        self.assertEqual(r["missed_intervals"], 3)
        self.assertEqual(r["injected_i2c_failures"], 3)
        r = simulate_direct_window(**args, schedule_delays_us=(2500, 0, 10))
        self.assertGreater(r["coalesced_pending_intervals"], 0)
        self.assertEqual(r["successful_reads"] + r["missed_intervals"], 1000)
        self.assertEqual(r["miss_fraction"], r["missed_intervals"] / 1000)

    def test_reported_medium_pulse_fails_even_wire_floor(self):
        r = simulate_direct_window(source_rate_hz=3569.987, intervals=20000,
                                   high_window_us=106, read_duration_us=112.5)
        self.assertEqual(r["successful_reads"], 0)
        self.assertEqual(r["missed_intervals"], 20000)
        self.assertFalse(r["physical_accepted"])

if __name__ == "__main__": unittest.main()
