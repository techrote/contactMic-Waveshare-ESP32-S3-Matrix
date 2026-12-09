#!/usr/bin/env python3
"""Independent SciPy numerical oracle; offline only, no source-path injection.

Run using an installed contactmic-host[lab] environment. scipy==1.17.0 is an
optional oracle dependency, not a ContactMic runtime dependency. JSON includes
actual dependency versions, tested source hashes and every attempted case.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
import platform
import sys
import time


def run_reference(large=False):
    import numpy as np
    import scipy
    from scipy import signal
    from contactmic import lab_analysis, lab_fixtures
    from contactmic.lab_analysis import AnalysisConfig, analyze_samples

    fs = 1024.0
    rng = np.random.Generator(np.random.PCG64(101))
    t = np.arange(8192) / fs
    signals = {
        "noise": rng.standard_normal(len(t)),
        "off_bin_tone": 4 * np.sin(2 * np.pi * 64.7 * t),
        "dc_plus_harmonics": 7 + 3 * np.sin(2 * np.pi * 32 * t) + np.cos(2 * np.pi * 96 * t),
        "nyquist": (-1.0) ** np.arange(len(t)),
        "impulse": np.eye(1, len(t), 1024, dtype=float).reshape(-1) * 30,
    }
    rows = []
    for n in (255, 512):
        for window in ("hann", "rectangular"):
            for name, y in signals.items():
                config = AnalysisConfig(nperseg=n, window=window)
                started = time.perf_counter()
                own = analyze_samples(t, y, config=config)["axes"]["z"]["spectrum"]
                # SciPy generates its own periodic Hann; it does not consume our
                # window coefficients or spectra. Same explicit estimator settings.
                step = round(n * (1 - config.overlap))
                f, expected = signal.welch(y, fs=fs,
                    window="hann" if window == "hann" else "boxcar", nperseg=n,
                    noverlap=n - step, nfft=n, detrend="constant", scaling="density")
                actual = np.asarray(own["psd"])
                max_absolute = float(np.max(np.abs(actual - expected)))
                scale = max(float(np.max(expected)), np.finfo(float).tiny)
                passed = bool(np.allclose(actual, expected, rtol=2e-11, atol=1e-12)
                              and np.array_equal(f, np.asarray(own["frequency_hz"])))
                rows.append({"name": name, "nperseg": n, "window": window,
                             "observed_windows": own["windows"], "max_absolute_psd_error": max_absolute,
                             "max_error_relative_to_peak": max_absolute / scale,
                             "status": "pass" if passed else "fail",
                             "elapsed_s": time.perf_counter() - started})
    irregular_t = t[:2048] + 0.2 * np.sin(np.arange(2048) * 0.71) / fs
    irregular_y = 4 + 3 * np.sin(2 * np.pi * 91 * irregular_t)
    grid = np.arange(89.0, 93.1, 0.5)
    fit = lab_analysis.irregular_spectrum(irregular_t, irregular_y, grid)
    scipy_power = signal.lombscargle(irregular_t, irregular_y, 2 * np.pi * grid,
                                    floating_mean=True, normalize=True)
    expected_best = float(grid[int(np.argmax(scipy_power))])
    own_best = max(fit["fits"], key=lambda row: row["explained_fraction"])
    rows.append({"name": "irregular_floating_mean_frequency", "expected_best_hz": expected_best,
                 "observed_best_hz": own_best["frequency_hz"], "observed_amplitude": own_best["amplitude_peak"],
                 "expected_amplitude": 3,
                 "status": "pass" if own_best["frequency_hz"] == expected_best == 91 and
                    math.isclose(own_best["amplitude_peak"], 3, rel_tol=1e-10) else "fail"})
    large_report = None
    if large:
        count = 600000
        lt = np.arange(count) / 1000
        ly = 3000 * np.sin(2 * np.pi * 50 * lt)
        started = time.perf_counter()
        config = AnalysisConfig(nperseg=1000, max_plot_points=1000, max_spectrogram_columns=100)
        report = analyze_samples(lt, ly, source_indices=np.arange(count), config=config)
        axis = report["axes"]["z"]
        large_report = {"source": "synthetic", "rows": count, "duration_s": count / 1000,
                        "elapsed_s": time.perf_counter() - started,
                        "waveform_points": len(axis["waveform"]),
                        "spectrogram_columns": len(axis["spectrogram"]["time_s"]),
                        "envelope_points": len(axis["envelope"]),
                        "json_bytes": len(json.dumps(report, allow_nan=False).encode()),
                        "frequency_error_hz": abs(axis["peaks"][0]["frequency_hz"] - 50),
                        "physical_acceptance": False}
        large_report["status"] = "pass" if (large_report["waveform_points"] <= 1000 and
            large_report["spectrogram_columns"] <= 100 and large_report["envelope_points"] <= 1000 and
            large_report["frequency_error_hz"] < 1e-6) else "fail"
    hashes = {module.__name__: hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()
              for module in (lab_analysis, lab_fixtures)}
    return {"schema": "contactmic.lab.reference.v1", "source": "explicit synthetic numerical experiment",
            "python": platform.python_version(), "numpy": np.__version__, "scipy": scipy.__version__,
            "analysis_version": lab_analysis.ANALYSIS_VERSION, "source_sha256": hashes,
            "cases": rows, "large_recording": large_report,
            "all_attempts_retained": True,
            "status": "pass" if all(row["status"] == "pass" for row in rows) and
                (large_report is None or large_report["status"] == "pass") else "fail",
            "physical_acceptance": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--large", action="store_true", help="include a 600-second synthetic bounded-display case")
    args = parser.parse_args(argv)
    try:
        result = run_reference(args.large)
    except (ImportError, ValueError, RuntimeError) as exc:
        print(f"analysis-reference: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True, allow_nan=False))
    return 0 if result["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
