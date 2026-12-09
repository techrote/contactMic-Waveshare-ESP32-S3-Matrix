#!/usr/bin/env python3
"""Installed, offline CM-010 workflow reference; every input is synthetic.

Run: python -I tools/cm010_workflow_reference.py --output NEW_DIRECTORY
The directory retains raw recordings, settings, derived listening audio, reports
and every case outcome. Existing output directories are never overwritten.
Only NumPy from contactmic-host[lab] is needed; no hardware APIs are opened.
"""
from __future__ import annotations

import argparse
import cmath
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import sys
import traceback
import wave
import zipfile

REFERENCE_VERSION = "cm010.workflow-reference.1"


def _write(path, value):
    with Path(path).open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, indent=2, sort_keys=True, allow_nan=False)
        handle.write("\n")


def _sha(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _expect(condition, message):
    if not condition:
        raise AssertionError(message)


def _independent_fir(rate, cutoff, taps):
    """Closed-form Blackman/windowed-sinc coefficients, no DSP helper calls."""
    coefficients = []
    middle = (taps - 1) / 2
    for n in range(taps):
        k = n - middle
        ideal = 2 * cutoff / rate if k == 0 else math.sin(2 * math.pi * cutoff * k / rate) / (math.pi * k)
        window = .42 - .5 * math.cos(2 * math.pi * n / (taps - 1)) + .08 * math.cos(4 * math.pi * n / (taps - 1))
        coefficients.append(ideal * window)
    total = sum(coefficients)
    return [value / total for value in coefficients]


def _response(coefficients, rate, frequency):
    return abs(sum(value * cmath.exp(-2j * math.pi * frequency * n / rate)
                   for n, value in enumerate(coefficients)))


def run_reference(output):
    import numpy as np
    from contactmic import lab_analysis, lab_dsp, lab_export, lab_fixtures, lab_listening, lab_session
    from contactmic.lab_analysis import AnalysisConfig, analyze_recording, analyze_samples, compare_analyses, compare_events
    from contactmic.lab_dsp import DSPConfig, process_signal, anti_alias_rejection
    from contactmic.lab_export import export_report, verify_export
    from contactmic.lab_fixtures import make_fixture
    from contactmic.lab_listening import export_listening, verify_listening
    from contactmic.lab_session import Recording, load_recording, save_recording, verify_recording

    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    cases = []
    bounded = dict(max_plot_points=256, max_spectrogram_columns=16, max_windows=256)

    def fit_amplitude(times, values, frequency):
        times, values = np.asarray(times), np.asarray(values)
        design = np.column_stack((np.ones(len(times)), np.cos(2 * np.pi * frequency * times),
                                  np.sin(2 * np.pi * frequency * times)))
        coefficients = np.linalg.lstsq(design, values, rcond=None)[0]
        return float(np.hypot(coefficients[1], coefficients[2]))

    def persist(name, recording):
        # These are deterministic fixture identities, not identities of physical runs.
        recording.metadata = {**recording.metadata, "session_id": REFERENCE_VERSION + ":" + name,
                              "created_utc": "2000-01-01T00:00:00+00:00",
                              "reference_fixture_identity": True}
        path = output / (name + ".cmlab")
        save_recording(path, recording)
        verified = verify_recording(path)
        _expect(verified["metadata"]["source_kind"] == "synthetic", "fixture lost its synthetic label")
        loaded = load_recording(path)
        np.testing.assert_array_equal(np.asarray(loaded.values), np.asarray(recording.values))
        np.testing.assert_array_equal(loaded.source_indices, recording.source_indices)
        np.testing.assert_array_equal(loaded.valid_mask, recording.valid_mask)
        np.testing.assert_array_equal(loaded.times_s, recording.times_s)
        return path, loaded

    def process(recording, config):
        return process_signal(recording.times_s, recording.values, axes=recording.axes,
            source_indices=recording.source_indices, valid_mask=recording.valid_mask,
            segment_ids=recording.segment_ids, metadata=recording.metadata, config=config)

    def derived_analysis(recording, processed, config):
        metadata = {**recording.metadata, "signal_kind": "derived_audio",
                    "units": recording.metadata["units"], "output_rate_hz": config.output_rate_hz,
                    "index_basis": "output_frame", "source_gap_observability": "unavailable",
                    "label": "SYNTHETIC DERIVED SIGNAL — input units retained; not physical samples",
                    "derived_from_recording_sha256": recording.metadata["original_file_sha256"],
                    "processing": asdict(config)}
        report = analyze_samples(processed.times_s, processed.values, axes=("x",),
            source_indices=np.arange(len(processed.values)), valid_mask=processed.valid_mask,
            segment_ids=processed.segment_ids, metadata=metadata,
            config=AnalysisConfig(nperseg=512, window="rectangular", **bounded))
        _expect(report["timing"]["source_missing_intervals"] is None,
                "derived output frames cannot establish physical source losses")
        return report

    def tones():
        path, _ = persist("synthetic-tones", make_fixture("tones", duration_s=4, rate_hz=1024, seed=17))
        original_hash = _sha(path)
        selected = load_recording(path, start_s=.5, end_s=3.5)
        raw = analyze_recording(selected, AnalysisConfig(nperseg=512, window="rectangular", **bounded))
        x = np.asarray(selected.values)[:, 0]
        t = np.asarray(selected.times_s)
        raw_amplitude = fit_amplitude(t, x, 64)
        _expect(len(t) == 3072 and abs(raw_amplitude - 8192) < 1,
                "selected raw tone disagrees with fixture ground truth")
        axis_ratio = raw["axes"]["y"]["statistics"]["ac_rms"] / raw["axes"]["x"]["statistics"]["ac_rms"]
        _expect(abs(axis_ratio - .5) < .0002, "synthetic simultaneous-axis amplitude ratio differs")
        config = DSPConfig(axis="x", highpass_hz=20, lowpass_hz=180, fir_taps=129, output_rate_hz=2048)
        processed = process(selected, config)
        keep = processed.valid_mask & (processed.times_s >= 1) & (processed.times_s < 3)
        observed = fit_amplitude(processed.times_s[keep], processed.values[keep], 64)
        coefficients = _independent_fir(1024, 180, 129)
        pole, z = math.exp(-2 * math.pi * 20 / 1024), cmath.exp(-2j * math.pi * 64 / 1024)
        highpass = abs(((1 + pole) / 2) * (1 - z) / (1 - pole * z))
        # Exact baseband amplitude for twofold linear interpolation of this tone.
        interpolation = (1 + math.cos(math.pi * 64 / 1024)) / 2
        expected = raw_amplitude * _response(coefficients, 1024, 64) * highpass * interpolation
        _expect(abs(observed - expected) < 1.5, "processed tone exceeds independent digital-response tolerance")
        derived = derived_analysis(selected, processed, config)
        comparison = compare_analyses(raw, derived)
        _expect(not comparison["amplitudes_comparable"],
                "raw measurement and derived signal must not be presented as the same measurement basis")
        bundle = {**raw, "workflow": {"derived_analysis": derived, "comparison": comparison,
                                     "dsp_diagnostics": processed.diagnostics}}
        _write(output / "tone-analysis.json", bundle)
        settings = {"analysis": raw["config"], "processing": asdict(config), "selection": selected.metadata["selection"]}
        first, second = output / "tone-report-a.zip", output / "tone-report-b.zip"
        export_report(path, first, analysis=bundle, settings=settings)
        export_report(path, second, analysis=bundle, settings=settings)
        verification = verify_export(first)
        _expect(verification["integrity"] == "verified" and _sha(first) == _sha(second),
                "identical report inputs did not produce identical verified ZIP bytes")
        with zipfile.ZipFile(first) as archive:
            receipt = json.loads(archive.read("receipt.json"))
            _expect(receipt["analysis_binding"] == "matched_source_sha256",
                    "export did not bind analysis to raw byte identity")
            _expect(receipt["analysis_selection"] == {"start_s": .5, "end_s": 3.5},
                    "export lost selected time interval")
            _expect(hashlib.sha256(archive.read("raw/source.cmlab")).hexdigest() == original_hash,
                    "export changed original raw recording bytes")
        listening_config = {**asdict(config), "output_rate_hz": 48000}
        listening = export_listening(path, output / "SYNTHETIC-derived-listening.wav",
            config=listening_config, selection={"start_s": .5, "end_s": 3.5})
        listening_check = verify_listening(listening["wav"])
        with wave.open(listening["wav"], "rb") as audio:
            _expect(audio.getframerate() == 48000 and audio.getnchannels() == 1 and audio.getsampwidth() == 2,
                    "derived listening WAV format differs")
        _expect(listening_check["physical_samples_recovered"] == 0 and _sha(path) == original_hash,
                "listening export changed source or claimed recovered physical samples")
        return {"units": "nominal raw counts; derived signal retains counts before explicit PCM16 conversion",
            "ground_truth": {"frequency_hz": 64, "primary_peak_counts": 8192, "y_over_x": .5},
            "selected_source_rows": len(t), "source_rate_hz": 1024,
            "raw_peak_counts": raw_amplitude, "observed_y_over_x_ac_rms": axis_ratio,
            "processed_peak_counts": observed, "independent_expected_peak_counts": expected,
            "absolute_processing_error_counts": abs(observed - expected), "tolerance_counts": 1.5,
            "algorithmic_fir_lookahead_s": processed.diagnostics["epochs"][0]["fir_lookahead_s"],
            "processed_grid_rate_hz": 2048, "listening_output_rate_hz": 48000,
            "listening_counts": listening["counts"], "listening_verified": listening_check["verified"],
            "raw_sha256": original_hash, "deterministic_report_sha256": _sha(first),
            "report_verification": verification, "raw_unchanged": True,
            "physical_bandwidth_hz": None, "physical_latency_s": None}

    def impulses():
        path, recording = persist("synthetic-impulses", make_fixture("impulses", duration_s=4, rate_hz=1024))
        before = _sha(path)
        t, values = np.asarray(recording.times_s), np.asarray(recording.values)[:, 0]
        truth = recording.metadata["fixture"]["truth"]
        observed = t[values != 1200]
        np.testing.assert_array_equal(observed, truth["markers_s"])
        config = DSPConfig(axis="x", highpass_hz=0, lowpass_hz=0, output_rate_hz=1024)
        processed = process(recording, config)
        _expect(bool(np.all(processed.valid_mask)), "same-rate bypass unexpectedly invalidated impulse samples")
        np.testing.assert_array_equal(processed.values, values)
        report = analyze_recording(recording, AnalysisConfig(nperseg=4096, window="rectangular", detrend="none", **bounded))
        exact_energy = sum(float(value) ** 2 for value in values) / len(values)
        error = abs(report["axes"]["x"]["spectrum"]["integrated_power"] - exact_energy)
        _expect(error < 1e-7, "impulse/DC Parseval comparison failed")
        events = compare_events(t, values, truth["markers_s"], source_indices=recording.source_indices,
                                valid_mask=recording.valid_mask, segment_ids=recording.segment_ids,
                                before_s=.01, after_s=.05)
        _expect(len(events["accepted"]) == 3 and not events["rejected"], "known impulse events failed alignment")
        _expect(all(abs(value - 1) < 1e-12 for row in events["correlation"] for value in row),
                "identical synthetic impulses did not compare identically")
        _write(output / "impulse-analysis.json", {"analysis": report, "events": events, "processing": asdict(config)})
        _expect(_sha(path) == before, "impulse processing changed raw bytes")
        return {"units": "counts", "ground_truth_marker_times_s": truth["markers_s"],
                "observed_marker_times_s": observed.tolist(), "same_rate_bypass_max_error_counts": 0,
                "independent_mean_square_counts_squared": exact_energy,
                "psd_integrated_energy_error_counts_squared": error, "accepted_repeated_events": 3,
                "raw_sha256": before, "physical_bandwidth_hz": None}

    def gaps():
        path, recording = persist("synthetic-gaps", make_fixture("gaps", duration_s=4, rate_hz=1024))
        before = _sha(path)
        report = analyze_recording(recording, AnalysisConfig(nperseg=512, **bounded))
        truth = recording.metadata["fixture"]["truth"]
        config = DSPConfig(axis="x", highpass_hz=0, lowpass_hz=0, output_rate_hz=1024, interpolate_gap_samples=0)
        processed = process(recording, config)
        expected_mask = np.zeros(4096, dtype=bool)
        expected_mask[np.asarray(recording.source_indices)] = recording.valid_mask
        np.testing.assert_array_equal(processed.valid_mask, expected_mask)
        _expect(report["timing"]["source_missing_intervals"] == truth["missing_source_intervals"] == 17,
                "raw gap count changed")
        _expect(report["timing"]["invalid_rows"] == truth["invalid_rows"] == 5, "invalid-row count changed")
        _expect(bool(np.all(np.isnan(processed.values[~processed.valid_mask]))), "absence was silently zero-filled")
        _expect(processed.diagnostics["listening_interpolated_missing_intervals"] == 0 and
                not bool(np.any(processed.interpolated_mask)), "unrequested interpolation occurred")
        derived = derived_analysis(recording, processed, config)
        _write(output / "gap-analysis.json", {"raw": report, "derived": derived, "processing": asdict(config)})
        _expect(_sha(path) == before, "gap processing changed raw bytes")
        return {"units": "counts", "ground_truth_missing_intervals": 17, "ground_truth_invalid_rows": 5,
                "observed_missing_intervals": report["timing"]["source_missing_intervals"],
                "derived_invalid_output_frames": int(np.count_nonzero(~processed.valid_mask)),
                "interpolated_measurements": 0, "derived_source_missing_intervals": derived["timing"]["source_missing_intervals"],
                "derived_valid_mask_sha256": hashlib.sha256(processed.valid_mask.tobytes()).hexdigest(),
                "raw_sha256": before, "physical_bandwidth_hz": None}

    def drift():
        path, recording = persist("synthetic-drift", make_fixture("drift", duration_s=4, rate_hz=1024))
        before = _sha(path)
        config = DSPConfig(axis="x", highpass_hz=0, lowpass_hz=0, output_rate_hz=2048)
        processed = process(recording, config)
        clock = processed.diagnostics["epochs"][0]["clock"]
        truth = recording.metadata["fixture"]["truth"]
        ppm_nominal = (clock["rate_hz"] / recording.metadata["nominal_rate_hz"] - 1) * 1e6
        _expect(abs(clock["rate_hz"] - truth["sample_rate_hz"]) < 1e-8 and abs(ppm_nominal - 5000) < 1e-6,
                "timestamp/source-index clock fit differs from injected synthetic drift")
        _expect(abs(clock["drift_ppm"]) < 1e-6,
                "DSP should compare with the already declared measured fixture rate")
        report = analyze_recording(recording, AnalysisConfig(nperseg=512, **bounded))
        _write(output / "drift-analysis.json", {"raw": report, "clock": clock, "processing": asdict(config)})
        _expect(_sha(path) == before, "drift processing changed raw bytes")
        return {"units": "counts", "nominal_fixture_rate_hz": 1024,
                "ground_truth_timestamp_rate_hz": truth["sample_rate_hz"],
                "fitted_timestamp_rate_hz": clock["rate_hz"], "injected_nominal_drift_ppm": 5000,
                "observed_relative_to_nominal_ppm": ppm_nominal,
                "relative_to_declared_measured_rate_ppm": clock["drift_ppm"],
                "physical_sensor_drift_measured": False, "raw_sha256": before,
                "physical_bandwidth_hz": None}

    def downsample():
        rate, count = 2000, 8000
        indices = np.arange(count)
        times = indices / rate
        values = np.rint(500 + 2000 * np.sin(2 * np.pi * 50 * times) +
                         4000 * np.sin(2 * np.pi * 400 * times)).astype(np.int16)
        metadata = {"source_kind": "synthetic", "signal_kind": "acceleration_counts",
                    "units": "counts", "timebase": "synthetic", "nominal_rate_hz": rate,
                    "measured_rate_hz": rate, "output_rate_hz": None, "calibration": None,
                    "physical_profile": "synthetic only; no physical acquisition profile",
                    "label": "SYNTHETIC anti-alias challenge",
                    "fixture": {"generator": REFERENCE_VERSION, "synthetic": True, "physical_evidence": False,
                        "truth": {"pass_tone_hz": 50, "pass_peak_counts": 2000,
                                  "stop_tone_hz": 400, "stop_peak_counts": 4000,
                                  "unfiltered_alias_hz": 100, "quantization_max_error_counts": .5}}}
        recording = Recording(times, values[:, None], ("x",), indices,
                              np.ones(count, dtype=bool), np.zeros(count, dtype=int), metadata)
        path, recording = persist("synthetic-downsample", recording)
        before = _sha(path)
        attempts = []
        for taps, expected in ((129, "refused"), (257, "accepted")):
            config = DSPConfig(axis="x", highpass_hz=0, lowpass_hz=100, fir_taps=taps,
                               anti_alias_min_db=40, output_rate_hz=250)
            independent = _independent_fir(rate, 100, taps)
            bound = anti_alias_rejection(independent, rate, 250)
            try:
                candidate = process(recording, config)
            except ValueError as exc:
                attempts.append({"fir_taps": taps, "expected": expected, "observed": "refused",
                                 "reason": str(exc), "conservative_rejection_db": bound["conservative_rejection_db"]})
                _expect(expected == "refused" and "anti-alias" in str(exc), "unexpected downsample refusal")
            else:
                attempts.append({"fir_taps": taps, "expected": expected, "observed": "accepted",
                                 "conservative_rejection_db": bound["conservative_rejection_db"]})
                _expect(expected == "accepted", "insufficient anti-alias filter was admitted")
                processed, accepted_config = candidate, config
        keep = processed.valid_mask & (processed.times_s >= .5) & (processed.times_s < 3.5)
        output_times, output_values = processed.times_s[keep], processed.values[keep]
        pass_amplitude = fit_amplitude(output_times, output_values, 50)
        alias_amplitude = fit_amplitude(output_times, output_values, 100)
        raw_values = np.asarray(recording.values)[:, 0]
        input_pass = fit_amplitude(recording.times_s, raw_values, 50)
        reference_kernel = _independent_fir(rate, 100, 257)
        expected_pass = input_pass * _response(reference_kernel, rate, 50)
        _expect(abs(pass_amplitude - expected_pass) < 2, "pass tone differs from independent FIR response")
        _expect(alias_amplitude < 2, "injected 400 Hz tone was not suppressed below count-scale tolerance")
        # A mathematical negative control, never an admitted acquisition/DSP mode.
        unsafe_times = np.asarray(recording.times_s)[::8]
        unsafe_values = raw_values[::8]
        negative_alias = fit_amplitude(unsafe_times, unsafe_values, 100)
        _expect(abs(negative_alias - 4000) < 2, "unfiltered decimation did not expose the expected alias")
        analysis = derived_analysis(recording, processed, accepted_config)
        _write(output / "downsample-analysis.json", {"derived": analysis, "attempts": attempts,
            "processing": asdict(accepted_config), "dsp_diagnostics": processed.diagnostics})
        _expect(_sha(path) == before, "downsampling changed raw source bytes")
        return {"units": "counts", "input_rate_hz": rate, "derived_output_rate_hz": 250,
                "ground_truth_pass_hz": 50, "ground_truth_stop_hz": 400, "alias_hz_without_filter": 100,
                "attempts": attempts, "observed_pass_peak_counts": pass_amplitude,
                "independent_expected_pass_counts": expected_pass, "pass_tolerance_counts": 2,
                "filtered_alias_peak_counts": alias_amplitude, "alias_tolerance_counts": 2,
                "negative_control_unfiltered_alias_peak_counts": negative_alias,
                "negative_control_scope": "mathematical decimation only; not an admitted application path",
                "attenuation_scope": "digital FIR and synthetic input only; no physical sensor anti-alias certification",
                "raw_sha256": before, "physical_bandwidth_hz": None}

    for name, case in (("tone_axis_filter_recording_report", tones), ("known_impulses", impulses),
                       ("gaps_and_invalid_rows", gaps), ("synthetic_clock_drift", drift),
                       ("downsample_filter_tradeoff", downsample)):
        try:
            result = case()
        except Exception as exc:
            result = {"status": "fail", "error": type(exc).__name__ + ": " + str(exc),
                      "traceback": traceback.format_exc()}
        else:
            result["status"] = "pass"
        cases.append({"name": name, **result})
    modules = (lab_analysis, lab_dsp, lab_export, lab_fixtures, lab_listening, lab_session)
    receipt = {"schema": "contactmic.lab.workflow-reference.v1", "reference_version": REFERENCE_VERSION,
        "created_utc": datetime.now(timezone.utc).isoformat(), "source": "explicit synthetic numerical workflow",
        "python": platform.python_version(), "numpy": np.__version__,
        "analysis_version": lab_analysis.ANALYSIS_VERSION, "dsp_version": lab_dsp.ALGORITHM_VERSION,
        "source_sha256": {module.__name__: _sha(module.__file__) for module in modules},
        "reference_script_sha256": _sha(__file__), "reported_ci_commit": os.environ.get("GITHUB_SHA"),
        "cases": cases, "all_attempts_retained": True,
        "status": "pass" if all(case["status"] == "pass" for case in cases) else "fail",
        "physical_acceptance": "HOLD", "physical_response": "unknown; no sensor, contact, USB or BLE hardware operated",
        "rate_boundary": "48 kHz listening is derived output cadence, not a physical source-rate or bandwidth claim",
        "artifacts": {path.name: {"sha256": _sha(path), "bytes": path.stat().st_size}
                      for path in sorted(output.iterdir()) if path.is_file()}}
    _write(output / "receipt.json", receipt)
    return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="new directory; retains every attempted case and artifact")
    args = parser.parse_args(argv)
    try:
        result = run_reference(args.output)
    except (ImportError, OSError, ValueError, RuntimeError) as exc:
        print("workflow-reference: " + type(exc).__name__ + ": " + str(exc), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True, allow_nan=False))
    return 0 if result["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
