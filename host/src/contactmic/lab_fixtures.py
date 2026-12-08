"""Deterministic, explicitly synthetic vibration fixtures; never device fallbacks."""
from __future__ import annotations

import hashlib
import math

FIXTURE_VERSION = "cm010.fixtures.1"
FIXTURE_NAMES = ("tones", "impulses", "chirp", "machinery", "taps", "scrape",
                 "gaps", "drift", "clipping", "reset", "irregular", "alias")


def fixture_data(name="tones", *, duration_s=8.0, rate_hz=1024.0, seed=17):
    """Return Recording constructor fields with an explicit fixture manifest.

    All three axes are simultaneous *synthetic* samples. Stock CM-006/009 remains
    selected-axis only; this fixture is not a new physical acquisition profile.
    """
    from .lab_analysis import _numpy
    np = _numpy()
    if name not in FIXTURE_NAMES:
        raise ValueError(f"unknown fixture {name!r}; choose {', '.join(FIXTURE_NAMES)}")
    if not math.isfinite(duration_s) or not 0.1 <= duration_s <= 600:
        raise ValueError("fixture duration must be 0.1..600 seconds")
    if not math.isfinite(rate_hz) or not 32 <= rate_hz <= 48000:
        raise ValueError("synthetic sample rate must be 32..48000 Hz")
    n = int(round(duration_s * rate_hz))
    if not 8 <= n <= 2000000:
        raise ValueError("fixture must have 8..2000000 rows")
    if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed <= 0xffffffff:
        raise ValueError("seed must be an unsigned 32-bit integer")
    indices = np.arange(n, dtype=np.int64)
    t = indices.astype(float) / rate_hz
    actual_rate = rate_hz
    if name == "drift":
        actual_rate = rate_hz * 1.005
        t = indices.astype(float) / actual_rate
    if name == "irregular":
        t = t + 0.2 * np.sin(indices * 0.73) / rate_hz
    frequency, fundamental = min(64.0, rate_hz / 8), min(32.0, rate_hz / 16)
    rng = np.random.Generator(np.random.PCG64(seed))
    primary = 8192 * np.sin(2 * np.pi * frequency * t)
    truth = {"primary_frequency_hz": frequency, "primary_peak_counts": 8192,
             "sample_rate_hz": actual_rate, "missing_source_intervals": 0,
             "invalid_rows": 0, "clock_resets": 0, "markers_s": []}
    if name in ("impulses", "taps"):
        primary = np.zeros(n)
        markers = [m for m in (duration_s * 0.2, duration_s * 0.5, duration_s * 0.8)
                   if m + 0.1 < duration_s]
        aligned = []
        for marker in markers:
            index = int(round(marker * actual_rate))
            aligned.append(float(t[index]))
            if name == "impulses":
                primary[index] = 14000
            else:
                elapsed = t[index:] - t[index]
                primary[index:] += 14000 * np.exp(-elapsed / 0.08) * np.cos(2 * np.pi * frequency * elapsed)
        truth.update(primary_frequency_hz=None if name == "impulses" else frequency,
                     primary_peak_counts=14000, markers_s=aligned,
                     decay_time_constant_s=0.08 if name == "taps" else None)
    elif name == "chirp":
        low, high = min(12.0, rate_hz / 16), min(300.0, 0.4 * rate_hz)
        slope = (high - low) / duration_s
        primary = 10000 * np.sin(2 * np.pi * (low * t + 0.5 * slope * t * t))
        truth.update(primary_frequency_hz=None, chirp_start_hz=low, chirp_end_hz=high,
                     chirp_slope_hz_per_s=slope, primary_peak_counts=10000)
    elif name == "machinery":
        primary = (7000 * np.sin(2 * np.pi * fundamental * t)
                   + 2400 * np.sin(2 * np.pi * 2 * fundamental * t)
                   + 1200 * np.sin(2 * np.pi * 3 * fundamental * t)
                   + 100 * rng.standard_normal(n))
        truth.update(primary_frequency_hz=fundamental, primary_peak_counts=7000,
                     harmonics_hz=[fundamental, 2 * fundamental, 3 * fundamental],
                     interpretation="synthetic periodic mixture, not a labelled machine-condition recording")
    elif name == "scrape":
        modulation = 0.25 + 0.75 * np.sin(np.pi * t / duration_s) ** 2
        primary = 2500 * rng.standard_normal(n) * modulation
        truth.update(primary_frequency_hz=None, primary_peak_counts=None,
                     interpretation="synthetic amplitude-modulated broadband noise; scrape identity unvalidated")
    elif name == "clipping":
        primary = 50000 * np.sin(2 * np.pi * frequency * t)
        truth.update(primary_peak_counts=50000, input_exceeds_int16=True)
    elif name == "alias":
        original = actual_rate - frequency
        primary = 8192 * np.sin(2 * np.pi * original * t)
        truth.update(original_continuous_frequency_hz=original, alias_frequency_hz=frequency,
                     interpretation="intentional sampled alias; raw data alone cannot recover the original frequency")
    x = np.column_stack((primary + 1200, 0.5 * primary - 300,
                         0.7 * primary + 700 * np.sin(2 * np.pi * min(96, actual_rate / 6) * t)))
    values = np.clip(np.rint(x), -32768, 32767).astype(np.int16)
    valid, ids = np.ones(n, dtype=bool), np.zeros(n, dtype=np.int64)
    if name == "gaps":
        gap_start, gap_length = n // 3, min(17, max(1, n // 30))
        keep = np.ones(n, dtype=bool)
        keep[gap_start:gap_start + gap_length] = False
        valid[min(n - 1, 2 * n // 3):min(n, 2 * n // 3 + 5)] = False
        t, values, indices, valid, ids = (v[keep] for v in (t, values, indices, valid, ids))
        truth.update(missing_source_intervals=gap_length, invalid_rows=int(np.count_nonzero(~valid)))
    elif name == "reset":
        midpoint = n // 2
        t[midpoint:] -= t[midpoint]
        indices[midpoint:] -= indices[midpoint]
        ids[midpoint:] = 1
        truth.update(clock_resets=1, generation_boundaries=1)
    manifest = {"schema": "contactmic.lab.fixture.v1", "generator_version": FIXTURE_VERSION,
                "name": name, "seed": seed, "requested_duration_s": duration_s,
                "requested_rate_hz": rate_hz, "sample_rows": len(t), "synthetic": True,
                "truth": truth,
                "values_le_i16_sha256": hashlib.sha256(values.astype("<i2", copy=False).tobytes()).hexdigest(),
                "times_le_f64_sha256": hashlib.sha256(t.astype("<f8", copy=False).tobytes()).hexdigest(),
                "numpy_version": np.__version__, "physical_evidence": False}
    return {"times_s": t, "values": values, "axes": ("x", "y", "z"),
            "source_indices": indices, "valid_mask": valid, "segment_ids": ids,
            "metadata": {"source_kind": "synthetic", "label": f"SYNTHETIC DEMO — {name}",
                         "signal_kind": "acceleration_counts", "units": "counts",
                         "physical_profile": "synthetic fixture; no board/profile acceptance",
                         "nominal_rate_hz": rate_hz, "measured_rate_hz": actual_rate,
                         "output_rate_hz": None, "timebase": "synthetic", "range_g": 2,
                         "fixture": manifest, "calibration": None}}


def make_fixture(name="tones", *, duration_s=8.0, rate_hz=1024.0, seed=17):
    from .lab_session import Recording
    return Recording(**fixture_data(name, duration_s=duration_s, rate_hz=rate_hz, seed=seed))
