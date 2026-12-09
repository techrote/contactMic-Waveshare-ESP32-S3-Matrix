"""Independent numerical/reference and scientific-boundary checks for CM-010."""
import cmath
import json
import math
from types import SimpleNamespace
import unittest

try:
    import numpy as np
except ImportError:
    np = None

from contactmic.lab_analysis import (AnalysisConfig, analyze_recording, analyze_samples, compare_analyses,
                                    compare_events, harmonic_inspection, irregular_spectrum)
from contactmic.lab_fixtures import FIXTURE_NAMES, fixture_data


@unittest.skipIf(np is None, "optional lab dependency is not installed")
class ScientificAnalysisTests(unittest.TestCase):
    def analyze(self, x, rate=1024, *, config=None, **kwargs):
        return analyze_samples(np.arange(len(x)) / rate, x, config=config or AnalysisConfig(nperseg=512), **kwargs)

    def test_rectangular_bin_tone_amplitude_energy_and_units(self):
        n, fs, amplitude, frequency = 1024, 1024, 3.0, 128
        x = amplitude * np.sin(2 * np.pi * frequency * np.arange(n) / fs)
        axis = self.analyze(x, fs, config=AnalysisConfig(nperseg=n, window="rectangular"))["axes"]["z"]
        self.assertAlmostEqual(axis["statistics"]["rms"], amplitude / math.sqrt(2), places=12)
        self.assertAlmostEqual(axis["spectrum"]["integrated_power"], amplitude ** 2 / 2, places=12)
        self.assertAlmostEqual(axis["spectrum"]["amplitude_peak"][frequency], amplitude, places=12)
        self.assertAlmostEqual(axis["peaks"][0]["frequency_hz"], frequency)
        self.assertEqual(axis["spectrum"]["units"], "counts^2/Hz")
        self.assertEqual(axis["spectrum"]["bin_spacing_hz"], 1)

    def test_periodic_hann_coherent_gain_enbw_and_energy(self):
        x = 6 * np.sin(2 * np.pi * 64 * np.arange(4096) / 1024)
        spectrum = self.analyze(x)["axes"]["z"]["spectrum"]
        self.assertAlmostEqual(spectrum["coherent_gain"], 0.5)
        self.assertAlmostEqual(spectrum["enbw_hz"], 3)
        self.assertAlmostEqual(spectrum["bin_spacing_hz"], 2)
        self.assertAlmostEqual(spectrum["amplitude_peak"][32], 6, places=11)
        self.assertAlmostEqual(spectrum["integrated_power"], 18, places=10)

    def test_odd_dft_matches_independent_direct_sum_including_last_bin(self):
        n, fs = 63, 1008
        values = [math.sin(0.23 * i) + 0.7 * math.cos(0.91 * i) for i in range(n)]
        spectrum = self.analyze(values, fs, config=AnalysisConfig(nperseg=n, window="rectangular", detrend="none"))["axes"]["z"]["spectrum"]
        expected = []
        for k in range(n // 2 + 1):
            direct = sum(value * cmath.exp(-2j * math.pi * k * i / n) for i, value in enumerate(values))
            expected.append(abs(direct) ** 2 * (1 if k == 0 else 2) / (fs * n))
        np.testing.assert_allclose(spectrum["psd"], expected, rtol=2e-12, atol=2e-15)
        self.assertAlmostEqual(spectrum["integrated_power"], sum(v * v for v in values) / n, places=12)

    def test_even_nyquist_and_dc_are_not_doubled(self):
        values = 2 + 3 * (-1.0) ** np.arange(128)
        spectrum = self.analyze(values, 128, config=AnalysisConfig(nperseg=128, window="rectangular", detrend="none"))["axes"]["z"]["spectrum"]
        self.assertAlmostEqual(spectrum["psd"][0], 4)
        self.assertAlmostEqual(spectrum["psd"][-1], 9)
        self.assertAlmostEqual(spectrum["amplitude_peak"][0], 2)
        self.assertAlmostEqual(spectrum["amplitude_peak"][-1], 3)
        self.assertAlmostEqual(spectrum["integrated_power"], 13)

    def test_impulse_parseval_with_no_detrend(self):
        values = np.zeros(256)
        values[121] = 32
        spec = self.analyze(values, config=AnalysisConfig(nperseg=256, window="rectangular", detrend="none"))["axes"]["z"]["spectrum"]
        self.assertAlmostEqual(spec["integrated_power"], 4)
        self.assertAlmostEqual(spec["psd"][10], 2 * spec["psd"][0])

    def test_peak_resolution_and_no_unsupported_sub_bin_precision(self):
        peak = self.analyze(np.sin(2 * np.pi * 64.7 * np.arange(4096) / 1024))["axes"]["z"]["peaks"][0]
        self.assertIn(peak["frequency_hz"], (64, 66))
        self.assertEqual(peak["frequency_resolution_hz"], 2)

    def test_gap_never_compacted_into_a_valid_fft_window(self):
        indices = np.r_[np.arange(100), np.arange(300, 400)]
        report = analyze_samples(indices / 1000, np.sin(2 * np.pi * indices / 20), source_indices=indices,
                                 config=AnalysisConfig(nperseg=128))
        self.assertEqual(report["timing"]["missing_index_intervals"], 200)
        self.assertEqual(report["timing"]["segments"], 2)
        self.assertEqual(report["axes"]["z"]["spectrum"]["windows"], 0)
        self.assertEqual(report["axes"]["z"]["spectrum"]["status"], "insufficient_contiguous_samples")
        self.assertEqual(report["timing"]["interpolated_measurements"], 0)

    def test_invalid_row_excluded_without_imputation(self):
        x, mask = np.ones(512), np.ones(512, dtype=bool)
        x[255], mask[255] = np.nan, False
        report = self.analyze(x, config=AnalysisConfig(nperseg=128), valid_mask=mask)
        self.assertEqual(report["axes"]["z"]["statistics"]["count"], 511)
        self.assertEqual(report["axes"]["z"]["spectrum"]["windows"], 5)
        self.assertEqual(report["timing"]["invalid_rows"], 1)
        with self.assertRaises(ValueError):
            self.analyze(x)

    def test_irregular_fft_abstains_and_explicit_time_fit_recovers_tone(self):
        t = np.arange(1024) / 1024 + 0.2 * np.sin(np.arange(1024) * 0.7) / 1024
        y = 4 + 7 * np.sin(2 * np.pi * 80 * t)
        report = analyze_samples(t, y, config=AnalysisConfig(nperseg=256))
        self.assertEqual(report["axes"]["z"]["spectrum"]["status"], "irregular_timing")
        self.assertEqual(report["axes"]["z"]["signature"]["label"], "unknown")
        fit = irregular_spectrum(t, y, [78, 80, 82])
        best = max(fit["fits"], key=lambda f: f["explained_fraction"])
        self.assertEqual(best["frequency_hz"], 80)
        self.assertAlmostEqual(best["amplitude_peak"], 7, places=11)
        self.assertAlmostEqual(best["explained_fraction"], 1, places=12)
        self.assertFalse(fit["is_psd"])

    def test_drift_uses_timebase_not_declared_nominal_rate(self):
        t = np.arange(4000) / 1005
        report = analyze_samples(t, 10 * np.sin(2 * np.pi * 50.25 * t), metadata={"nominal_rate_hz": 1000},
                                 config=AnalysisConfig(nperseg=1000))
        self.assertAlmostEqual(report["timing"]["analysis_rate_hz"], 1005, places=8)
        self.assertAlmostEqual(report["axes"]["z"]["peaks"][0]["frequency_hz"], 50.25, places=8)
        self.assertEqual(report["source"]["nominal_source_rate_hz"], 1000)

    def test_clock_reset_and_generation_boundary_are_not_joined(self):
        t = np.r_[np.arange(300), np.arange(300)] / 1000
        y, ids = np.sin(2 * np.pi * 50 * t), np.r_[np.zeros(300, dtype=int), np.ones(300, dtype=int)]
        report = analyze_samples(t, y, segment_ids=ids, config=AnalysisConfig(nperseg=256))
        self.assertEqual(report["timing"]["generation_boundaries"], 1)
        self.assertEqual(report["timing"]["segments"], 2)
        self.assertEqual(report["axes"]["z"]["spectrum"]["windows"], 2)
        self.assertEqual(analyze_samples(t, y)["timing"]["clock_resets"], 1)

    def test_calibration_requires_explicit_coefficients_and_basis(self):
        x = np.array([10, 20, 30, 40] * 128)
        metadata = {"units": "counts", "signal_kind": "acceleration_counts",
                    "calibration": {"z": {"scale": 0.002, "offset": 10, "units": "m/s^2", "basis": "synthetic coefficient oracle"}}}
        result = self.analyze(x, metadata=metadata, config=AnalysisConfig(unit_mode="calibrated"))
        self.assertEqual(result["source"]["units"], "m/s^2")
        self.assertAlmostEqual(result["axes"]["z"]["statistics"]["mean"], 0.03)
        self.assertAlmostEqual(result["axes"]["z"]["statistics"]["peak"], 0.06)
        with self.assertRaises(ValueError):
            self.analyze(x, config=AnalysisConfig(unit_mode="calibrated"))
        metadata["calibration"]["z"].pop("basis")
        with self.assertRaises(ValueError):
            self.analyze(x, metadata=metadata, config=AnalysisConfig(unit_mode="calibrated"))

    def test_nominal_g_is_explicitly_uncalibrated(self):
        report = self.analyze(np.ones(512) * 16384, metadata={"range_g": 2}, config=AnalysisConfig(unit_mode="nominal_g"))
        self.assertEqual(report["source"]["units"], "nominal g")
        self.assertIn("uncalibrated", report["source"]["basis"])
        self.assertEqual(report["axes"]["z"]["statistics"]["mean"], 1)

    def test_usb_pcm_rate_and_unknown_source_gaps_remain_separate(self):
        metadata = {"source_kind": "usb_pcm", "signal_kind": "derived_audio", "units": "pcm16",
                    "measured_rate_hz": 895.703, "output_rate_hz": 48000, "timebase": "usb_output"}
        report = self.analyze(np.sin(np.arange(4096)), 48000, metadata=metadata, source_indices=np.arange(4096))
        self.assertEqual(report["source"]["source_rate_hz"], 895.703)
        self.assertEqual(report["source"]["audio_rate_hz"], 48000)
        self.assertIsNone(report["source"]["physical_bandwidth_hz"])
        self.assertIsNone(report["timing"]["source_missing_intervals"])
        with self.assertRaises(ValueError):
            self.analyze(np.ones(512), metadata=metadata, config=AnalysisConfig(unit_mode="calibrated"))

    def test_correlated_axes_and_constant_axis_abstention(self):
        a = np.sin(np.arange(1024))
        result = self.analyze(np.column_stack((a, -2 * a + 10, np.ones(len(a)))), axes=("x", "y", "z"))
        self.assertAlmostEqual(result["cross_axis"]["x:y"]["pearson_zero_lag"], -1)
        self.assertIsNone(result["cross_axis"]["x:z"]["pearson_zero_lag"])

    def test_clipping_rail_counts_and_signature_abstention(self):
        axis = self.analyze(np.r_[np.full(256, -32768), np.full(256, 32767)])["axes"]["z"]
        self.assertEqual(axis["statistics"]["rail_samples"], 512)
        self.assertEqual(axis["statistics"]["rail_fraction"], 1)
        self.assertEqual(axis["signature"]["label"], "unknown")
        self.assertFalse(axis["signature"]["diagnostic_claim"])

    def test_repeated_event_comparison_rejects_cross_gap_windows(self):
        t, y = np.arange(2048) / 1024, np.zeros(2048)
        y[512:532], y[1536:1556] = np.arange(20), np.arange(20) * 2
        result = compare_events(t, y, [0.5, 1.5], before_s=0.01, after_s=0.03)
        self.assertEqual(len(result["accepted"]), 2)
        self.assertAlmostEqual(result["correlation"][0][1], 1)
        keep = np.ones(2048, dtype=bool)
        keep[1520:1530] = False
        result = compare_events(t[keep], y[keep], [0.5, 1.5], source_indices=np.arange(2048)[keep], before_s=0.03)
        self.assertEqual(len(result["accepted"]), 1)
        self.assertEqual(len(result["rejected"]), 1)

    def test_comparison_scale_change_and_incompatible_units(self):
        x = np.sin(2 * np.pi * 64 * np.arange(4096) / 1024)
        left, right = self.analyze(x), self.analyze(x * 2)
        comparison = compare_analyses(left, right)
        self.assertTrue(comparison["amplitudes_comparable"])
        self.assertAlmostEqual(comparison["axes"]["z"]["ac_rms_change_db"], 6.020599913279624)
        self.assertAlmostEqual(comparison["axes"]["z"]["spectral_cosine"], 1)
        right["source"]["units"] = "m/s^2"
        comparison = compare_analyses(left, right)
        self.assertFalse(comparison["amplitudes_comparable"])
        self.assertIsNone(comparison["axes"]["z"]["ac_rms_ratio"])

    def test_harmonic_inspection_not_resonance_claim(self):
        t = np.arange(4096) / 1024
        spectrum = self.analyze(4 * np.sin(2 * np.pi * 32 * t) + 2 * np.sin(2 * np.pi * 64 * t))["axes"]["z"]["spectrum"]
        result = harmonic_inspection(spectrum, 32)
        self.assertAlmostEqual(result["harmonics"][0]["amplitude_peak"], 4)
        self.assertAlmostEqual(result["harmonics"][1]["amplitude_peak"], 2)
        self.assertFalse(result["resonance_confirmed"])

    def test_robust_baseline_transient_markers(self):
        t = np.arange(8192) / 1024
        x = 0.1 * np.sin(2 * np.pi * 80 * t)
        for center in (1024, 4096, 6144):
            x[center:center + 20] += 20 * np.sin(np.arange(20) * np.pi / 20)
        result = self.analyze(x)["axes"]["z"]
        self.assertGreaterEqual(len(result["transients"]), 3)
        self.assertLess(result["baseline"]["median_rms"], 0.1)
        self.assertGreater(result["statistics"]["crest_factor"], 4)

    def test_explicit_display_and_spectral_resource_limits(self):
        config = AnalysisConfig(nperseg=64, max_plot_points=100, max_spectrogram_columns=7, max_windows=20)
        axis = self.analyze(np.sin(np.arange(40000)), config=config)["axes"]["z"]
        self.assertLessEqual(len(axis["waveform"]), 100)
        self.assertLessEqual(len(axis["spectrogram"]["time_s"]), 7)
        self.assertLessEqual(axis["spectrum"]["windows"], 20)
        self.assertGreater(axis["spectrum"]["resource_skipped_windows"], 0)
        self.assertLessEqual(len(axis["envelope"]), 100)


    def test_final_positive_fft_bin_is_reported_with_correct_endpoint_scaling(self):
        # Independent direct DFT oracle at both one-sided endpoints. The odd
        # final bin has a negative-frequency partner; even Nyquist does not.
        for n, fs in ((64, 1024), (63, 1008)):
            with self.subTest(n=n):
                k, amplitude = n // 2, 3.25
                values = [amplitude * math.cos(2 * math.pi * k * i / n) for i in range(n)]
                direct = sum(value * cmath.exp(-2j * math.pi * k * i / n)
                             for i, value in enumerate(values))
                factor = 1 if n % 2 == 0 else 2
                expected_amplitude = factor * abs(direct) / n
                report = self.analyze(values, fs,
                    config=AnalysisConfig(nperseg=n, window="rectangular", detrend="none"))
                peak = report["axes"]["z"]["peaks"][0]
                self.assertEqual(peak["bin"], k)
                self.assertAlmostEqual(peak["frequency_hz"], fs * k / n)
                self.assertAlmostEqual(peak["amplitude_peak"], expected_amplitude, places=10)
                self.assertTrue(peak["spectral_edge"])
                self.assertEqual(peak["nyquist_bin"], n % 2 == 0)

    def test_huge_finite_timestamps_refused_before_numeric_overflow(self):
        for times in ([1e308] * 8, [-1e308, 1e308] * 4):
            with self.subTest(times=times), np.errstate(all="raise"):
                with self.assertRaisesRegex(ValueError, "numerical time envelope"):
                    analyze_samples(times, np.ones(8), config=AnalysisConfig(nperseg=8))
        with np.errstate(all="raise"), self.assertRaisesRegex(ValueError, "numerical time envelope"):
            irregular_spectrum([-1e308, 0, 1, 1e308], [1, 2, 3, 4], [1])

    def test_ordinary_unix_epoch_retains_finite_spectra_and_display(self):
        relative = np.arange(2048) / 1024
        times = 1800000000.0 + relative
        report = analyze_samples(times, np.sin(2 * np.pi * 64 * relative))
        self.assertEqual(report["timing"]["analysis_rate_hz"], 1024)
        self.assertEqual(report["axes"]["z"]["peaks"][0]["frequency_hz"], 64)
        json.dumps(report, allow_nan=False)

    def test_reset_offsets_do_not_manufacture_cross_axis_vibration_correlation(self):
        values = np.column_stack((np.r_[np.ones(256) * 10, np.ones(256) * 100],
                                  np.r_[np.ones(256) * 20, np.ones(256) * 500]))
        ids = np.r_[np.zeros(256, dtype=int), np.ones(256, dtype=int)]
        report = self.analyze(values, axes=("x", "y"), segment_ids=ids)
        correlation = report["cross_axis"]["x:y"]
        self.assertIsNone(correlation["pearson_zero_lag"])
        self.assertEqual(correlation["continuous_segments"], 2)
        self.assertEqual(correlation["mean_rule"], "separate mean per contiguous segment")

    def test_cross_axis_signal_survives_different_reset_biases(self):
        signal = np.sin(2 * np.pi * np.arange(512) / 32)
        bias = np.r_[np.zeros(256), np.ones(256) * 1000]
        values = np.column_stack((signal + bias, -2 * signal + 3 * bias))
        ids = np.r_[np.zeros(256, dtype=int), np.ones(256, dtype=int)]
        report = self.analyze(values, axes=("x", "y"), segment_ids=ids)
        self.assertAlmostEqual(report["cross_axis"]["x:y"]["pearson_zero_lag"], -1, places=12)

    def test_index_reset_forces_signature_abstention(self):
        values = np.sin(2 * np.pi * np.arange(2048) / 16)
        indices = np.r_[np.arange(1024), np.arange(1024)]
        report = self.analyze(values, source_indices=indices)
        self.assertEqual(report["timing"]["index_resets"], 1)
        self.assertEqual(report["axes"]["z"]["signature"]["hints"], [])
        self.assertTrue(any("Discontinuities" in reason
                            for reason in report["axes"]["z"]["signature"]["reasons"]))

    def test_json_output_contains_no_nan_or_numpy_objects(self):
        json.dumps(analyze_samples(**fixture_data("gaps")), allow_nan=False)
        json.dumps(self.analyze(np.ones(512)), allow_nan=False)

    def test_malformed_inputs_and_config_are_rejected(self):
        for config in (dict(nperseg=0), dict(nperseg=True), dict(overlap=1), dict(window="fake"),
                       dict(jitter_tolerance=float("nan")), dict(max_samples=0), dict(unit_mode="spl")):
            with self.subTest(config=config), self.assertRaises(ValueError):
                AnalysisConfig(**config)
        for args in (dict(times_s=[0, 1], values=[1]), dict(times_s=[0, float("nan")], values=[1, 2]),
                     dict(times_s=[0, 1], values=[1, complex(1, 2)]),
                     dict(times_s=[0, 1], values=[1, 2], source_indices=[0.0, 1.0]),
                     dict(times_s=[0, 1], values=[1, 2], valid_mask=[1, 1]),
                     dict(times_s=[0, 1], values=[[1, 2], [3, 4]], axes=("x", "x"))):
            with self.subTest(args=args), self.assertRaises(ValueError):
                analyze_samples(**args)

    def test_irregular_fit_bounds_and_reset_rejection(self):
        with self.assertRaises(ValueError):
            irregular_spectrum([0, 1, 0, 1], [1, 2, 3, 4], [1])
        with self.assertRaises(ValueError):
            irregular_spectrum(np.arange(100), np.ones(100), [1, 2], max_operations=100)
        with self.assertRaises(ValueError):
            irregular_spectrum(np.arange(100), np.ones(100), [0])

    def test_full_u64_indices_are_exact_and_reset_is_separate(self):
        indices = np.arange(512, dtype=np.uint64) + np.uint64(2**63 + 100)
        report = self.analyze(np.ones(512), source_indices=indices)
        self.assertEqual(report["timing"]["missing_index_intervals"], 0)
        indices[256:] = np.arange(256, dtype=np.uint64)
        report = self.analyze(np.ones(512), source_indices=indices)
        self.assertEqual(report["timing"]["index_resets"], 1)
        self.assertEqual(report["timing"]["missing_index_intervals"], 0)

    def test_fragmented_recording_has_an_explicit_resource_refusal(self):
        mask = np.arange(1000) % 2 == 0
        with self.assertRaisesRegex(ValueError, "discontinuity segments"):
            self.analyze(np.ones(1000), valid_mask=mask, config=AnalysisConfig(max_segments=10))

    def test_nonfinite_metadata_and_numerically_excessive_samples_refused(self):
        with self.assertRaises(ValueError):
            self.analyze(np.ones(512), metadata={"measured_rate_hz": float("inf")})
        with self.assertRaises(ValueError):
            self.analyze(np.full(512, 1e300))

    def test_range_mismatch_disables_amplitude_ratio(self):
        left = self.analyze(np.sin(np.arange(512)), metadata={"range_g": 2})
        right = self.analyze(np.sin(np.arange(512)), metadata={"range_g": 4})
        self.assertFalse(compare_analyses(left, right)["amplitudes_comparable"])

    def test_recording_adapter_preserves_selection_identity_without_numeric_change(self):
        data = fixture_data("tones", duration_s=1)
        data["metadata"].update({
            "original_file_sha256": "A7" * 32,
            "original_file": "/operator/selection.cmlab",
            "selection": {"start_s": 1.25, "end_s": 2.25},
            "recording_status": "interrupted",
            "firmware_identity": {"source_commit": "unknown", "elf_sha256": None},
        })
        reference = analyze_samples(**data)
        result = analyze_recording(SimpleNamespace(**data))
        provenance = result.pop("provenance")
        self.assertEqual(result, reference)
        self.assertEqual(provenance["recording_sha256"], "a7" * 32)
        self.assertEqual(provenance["selection"], {"start_s": 1.25, "end_s": 2.25})
        self.assertEqual(provenance["recording_status"], "interrupted")
        self.assertEqual(provenance["source_identity"]["source_kind"], "synthetic")
        self.assertEqual(provenance["source_identity"]["firmware_identity"]["source_commit"], "unknown")
        self.assertEqual(provenance["binding"], "caller_declared_file_sha256")
        data["metadata"]["selection"]["start_s"] = 100
        data["metadata"]["firmware_identity"]["source_commit"] = "changed later"
        self.assertEqual(provenance["selection"]["start_s"], 1.25)
        self.assertEqual(provenance["source_identity"]["firmware_identity"]["source_commit"], "unknown")

    def test_recording_adapter_keeps_in_memory_fixture_unbound(self):
        result = analyze_recording(SimpleNamespace(**fixture_data("tones", duration_s=1)))
        self.assertIsNone(result["provenance"]["recording_sha256"])
        self.assertIsNone(result["provenance"]["recording_status"])
        self.assertEqual(result["provenance"]["binding"], "unbound_in_memory_recording")
        self.assertFalse(result["provenance"]["source_identity"]["fixture"]["physical_evidence"])

    def test_recording_adapter_refuses_malformed_file_hash(self):
        for malformed in (True, 0, "1234", "z" * 64):
            with self.subTest(hash=malformed):
                data = fixture_data("tones", duration_s=1)
                data["metadata"]["original_file_sha256"] = malformed
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    analyze_recording(SimpleNamespace(**data))


    def test_comparison_retains_both_file_selections_and_analysis_settings(self):
        data_left = fixture_data("tones", duration_s=1)
        data_right = fixture_data("tones", duration_s=1)
        for data, digest, start in ((data_left, "11" * 32, 1), (data_right, "22" * 32, 3)):
            data["metadata"].update({
                "original_file_sha256": digest,
                "selection": {"start_s": start, "end_s": start + 1},
                "recording_status": "complete",
            })
        left = analyze_recording(SimpleNamespace(**data_left), AnalysisConfig(nperseg=128))
        right = analyze_recording(SimpleNamespace(**data_right), AnalysisConfig(nperseg=256))
        compared = compare_analyses(left, right)
        for side, digest, nperseg, start in (("left", "11" * 32, 128, 1), ("right", "22" * 32, 256, 3)):
            descriptor = compared["inputs"][side]
            self.assertEqual(descriptor["provenance"]["recording_sha256"], digest)
            self.assertEqual(descriptor["provenance"]["selection"]["start_s"], start)
            self.assertEqual(descriptor["configuration"]["nperseg"], nperseg)
            self.assertEqual(descriptor["analysis_version"], left["version"])
            self.assertEqual(descriptor["source"]["kind"], "synthetic")
        self.assertAlmostEqual(compared["axes"]["x"]["ac_rms_ratio"], 1.0)
        self.assertEqual(compared["axes"]["x"]["spectral_comparison"], "unavailable or grids differ")
        left["provenance"]["selection"]["start_s"] = 900
        right["config"]["nperseg"] = 900
        self.assertEqual(compared["inputs"]["left"]["provenance"]["selection"]["start_s"], 1)
        self.assertEqual(compared["inputs"]["right"]["configuration"]["nperseg"], 256)
        json.dumps(compared, allow_nan=False)

    def test_array_comparison_does_not_invent_file_provenance(self):
        left = self.analyze(np.sin(np.arange(512)))
        right = self.analyze(2 * np.sin(np.arange(512)))
        compared = compare_analyses(left, right)
        self.assertAlmostEqual(compared["axes"]["z"]["ac_rms_ratio"], 2.0)
        for descriptor in compared["inputs"].values():
            self.assertIsNone(descriptor["provenance"]["recording_sha256"])
            self.assertEqual(descriptor["provenance"]["binding"], "unbound_array_analysis")


@unittest.skipIf(np is None, "optional lab dependency is not installed")
class SyntheticFixtureTests(unittest.TestCase):
    def test_all_fixture_manifests_are_explicit_and_reproducible(self):
        for name in FIXTURE_NAMES:
            with self.subTest(name=name):
                first, second = fixture_data(name), fixture_data(name)
                self.assertEqual(first["metadata"]["fixture"], second["metadata"]["fixture"])
                self.assertEqual(first["metadata"]["source_kind"], "synthetic")
                self.assertFalse(first["metadata"]["fixture"]["physical_evidence"])
                self.assertIn("SYNTHETIC", first["metadata"]["label"])
                np.testing.assert_array_equal(first["values"], second["values"])
                json.dumps(analyze_samples(**first), allow_nan=False)

    def test_fixture_gap_truth_matches_observed_accounting(self):
        data = fixture_data("gaps")
        report, truth = analyze_samples(**data), data["metadata"]["fixture"]["truth"]
        self.assertEqual(report["timing"]["source_missing_intervals"], truth["missing_source_intervals"])
        self.assertEqual(report["timing"]["invalid_rows"], truth["invalid_rows"])

    def test_alias_fixture_exposes_the_ambiguity(self):
        data = fixture_data("alias")
        spectrum = analyze_samples(**data)["axes"]["x"]["spectrum"]
        peak, truth = spectrum["frequency_hz"][int(np.argmax(spectrum["psd"]))], data["metadata"]["fixture"]["truth"]
        self.assertEqual(peak, truth["alias_frequency_hz"])
        self.assertNotEqual(peak, truth["original_continuous_frequency_hz"])

    def test_fixture_limits(self):
        for kwargs in (dict(name="physical"), dict(duration_s=0), dict(rate_hz=0), dict(seed=-1), dict(duration_s=600, rate_hz=48000)):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                fixture_data(**kwargs)


if __name__ == "__main__":
    unittest.main()
