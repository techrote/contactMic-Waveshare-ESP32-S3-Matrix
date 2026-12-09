"""Offline vibration analysis with explicit timing, gaps, units and uncertainty.

No device I/O or hardware imports. NumPy is loaded only for analysis. Spectral
windows exclude invalid rows and never cross source gaps or generation resets.
Native measurements are not modified. Equations: docs/CM-010-ANALYSIS.md.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import math

ANALYSIS_VERSION = "cm010.analysis.4"
MAX_ABS_TIMESTAMP_S = 1e12


def _numpy():
    try:
        import numpy as np
    except ImportError as exc:
        raise RuntimeError("Analysis requires the optional lab extra: pip install 'contactmic-host[lab]'") from exc
    return np


@dataclass(frozen=True)
class AnalysisConfig:
    """Analysis settings, never acquisition configuration or physical limits."""
    nperseg: int = 512
    overlap: float = 0.5
    window: str = "hann"
    detrend: str = "constant"
    jitter_tolerance: float = 0.01
    max_plot_points: int = 1600
    max_spectrogram_columns: int = 240
    max_windows: int = 20000
    max_samples: int = 2000000
    max_segments: int = 20000
    max_peaks: int = 12
    peak_prominence_db: float = 6.0
    unit_mode: str = "native"
    envelope_ms: float = 20.0

    def __post_init__(self):
        for name, low, high in (("nperseg", 8, 65536), ("max_plot_points", 8, 20000),
                                ("max_spectrogram_columns", 1, 2000), ("max_windows", 1, 100000),
                                ("max_samples", 1, 10000000), ("max_segments", 1, 100000),
                                ("max_peaks", 1, 100)):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                raise ValueError(f"{name} must be an integer in {low}..{high}")
        for name, low, high in (("overlap", 0.0, 0.95), ("jitter_tolerance", 0.0, 0.1),
                                ("peak_prominence_db", 0.0, 120.0), ("envelope_ms", 0.1, 10000.0)):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
                raise ValueError(f"{name} must be finite and in {low}..{high}")
        if self.window not in ("hann", "rectangular"):
            raise ValueError("window must be hann or rectangular")
        if self.detrend not in ("constant", "none"):
            raise ValueError("detrend must be constant or none")
        if self.unit_mode not in ("native", "calibrated", "nominal_g"):
            raise ValueError("unit_mode must be native, calibrated or nominal_g")


def _prepare(times_s, values, source_indices, valid_mask, segment_ids, axes, config):
    np = _numpy()
    if np.iscomplexobj(values) or np.iscomplexobj(times_s):
        raise ValueError("complex timestamps or samples are not supported")
    t, x = np.asarray(times_s, dtype=np.float64), np.asarray(values, dtype=np.float64)
    if x.ndim == 1:
        x = x[:, None]
    if t.ndim != 1 or x.ndim != 2 or x.shape[0] != len(t):
        raise ValueError("times_s and samples must have matching row counts")
    if not 1 <= len(t) <= config.max_samples or not 1 <= x.shape[1] <= 16:
        raise ValueError("recording exceeds the explicit analysis sample/channel limit or is empty")
    axes = tuple(axes)
    if len(axes) != x.shape[1] or len(set(axes)) != len(axes) or any(
        not isinstance(a, str) or not a or len(a) > 32 for a in axes
    ):
        raise ValueError("one unique nonempty axis label is required per channel")
    valid = np.ones(len(t), dtype=bool) if valid_mask is None else np.asarray(valid_mask)
    if valid.shape != t.shape or valid.dtype.kind != "b":
        raise ValueError("valid_mask must contain one boolean per sample row")
    if not np.all(np.isfinite(t)) or not np.all(np.isfinite(x[valid])):
        raise ValueError("timestamps and valid samples must be finite")
    # Refuse unrepresentable remote epochs before subtraction or midpoint sums.
    # Ordinary Unix epochs and recording-relative seconds fit comfortably here.
    if np.any(np.abs(t) > MAX_ABS_TIMESTAMP_S):
        raise ValueError("timestamps exceed the numerical time envelope; supply epoch-relative seconds")
    if np.any(np.abs(x[valid]) > 1e100):
        raise ValueError("sample magnitudes exceed the numerical analysis envelope")
    indices = None
    if source_indices is not None:
        original = np.asarray(source_indices)
        if original.shape != t.shape or original.dtype.kind not in "iu" or np.any(original < 0):
            raise ValueError("source indices must be nonnegative 64-bit integers matching sample rows")
        indices = original.astype(np.uint64, copy=False)
    ids = np.zeros(len(t), dtype=np.int64) if segment_ids is None else np.asarray(segment_ids)
    if ids.shape != t.shape or ids.dtype.kind not in "iuUS":
        raise ValueError("segment_ids must contain one integer or string identity per row")
    dt, same = np.diff(t), ids[1:] == ids[:-1]
    di = np.diff(indices) if indices is not None else np.ones(len(t) - 1, dtype=np.int64)
    forward = indices[1:] > indices[:-1] if indices is not None else np.ones(len(t) - 1, dtype=bool)
    pair = valid[1:] & valid[:-1] & same & (dt > 0) & forward & (di == 1)
    median_dt = float(np.median(dt[pair])) if np.any(pair) else None
    rate = 1.0 / median_dt if median_dt and median_dt > 0 else None
    if rate is not None and (not math.isfinite(rate) or not 1e-6 <= rate <= 1e9):
        raise ValueError("timestamp interval exceeds numerical frequency envelope (1e-6..1e9 Hz)")
    # Without indexes, a time hole is observable but its exact missing count is unknown.
    time_holes = same & (dt > 1.5 * median_dt) if median_dt else np.zeros_like(same)
    connected = pair & ~time_holes
    runs, start = [], None
    for i in range(len(t)):
        if valid[i]:
            if start is None:
                start = i
            elif not connected[i - 1]:
                runs.append((start, i))
                start = i
        elif start is not None:
            runs.append((start, i))
            start = None
        if len(runs) > config.max_segments:
            raise ValueError("too many discontinuity segments; select a shorter analysis interval")
    if start is not None:
        runs.append((start, len(t)))
    if len(runs) > config.max_segments:
        raise ValueError("too many discontinuity segments; select a shorter analysis interval")
    gap_counts = di[(di > 1) & same & forward] - 1 if indices is not None else None
    jitter = np.abs(dt[pair] - median_dt) / median_dt if median_dt else np.array([])
    timing = {
        "sample_rows": len(t), "valid_rows": int(np.count_nonzero(valid)),
        "invalid_rows": int(np.count_nonzero(~valid)), "segments": len(runs),
        "generation_boundaries": int(np.count_nonzero(~same)),
        "clock_resets": int(np.count_nonzero((dt <= 0) & same)),
        "index_resets": int(np.count_nonzero(~forward & same)) if indices is not None else 0,
        "index_gap_events": len(gap_counts) if gap_counts is not None else None,
        "missing_index_intervals": sum(int(n) for n in gap_counts) if gap_counts is not None else None,
        "time_hole_events": int(np.count_nonzero(time_holes)),
        "median_interval_s": median_dt, "analysis_rate_hz": rate,
        "max_relative_interval_jitter": float(np.max(jitter)) if len(jitter) else None,
        "p95_relative_interval_jitter": float(np.quantile(jitter, 0.95)) if len(jitter) else None,
        "observed_contiguous_duration_s": float(np.sum(dt[connected])),
        "first_time_s": float(t[0]), "last_time_s": float(t[-1]), "interpolated_measurements": 0,
        "rate_basis": "median positive adjacent timestamp interval; no missing interval filling",
    }
    return t, x, valid, indices, runs, rate, timing


def _units(x, axes, metadata, mode):
    np = _numpy()
    native_units = str(metadata.get("units", "counts"))
    signal_kind = metadata.get("signal_kind", "acceleration_counts")
    source = {"kind": metadata.get("source_kind", "unspecified"),
              "label": metadata.get("label", metadata.get("source_kind", "unspecified source")),
              "signal_kind": signal_kind, "units": native_units, "basis": "native recorded values",
              "physical_profile": metadata.get("physical_profile"), "range_g": metadata.get("range_g"),
              "source_rate_hz": metadata.get("measured_rate_hz"),
              "nominal_source_rate_hz": metadata.get("nominal_rate_hz"),
              "audio_rate_hz": metadata.get("output_rate_hz"),
              "timebase": metadata.get("timebase", "unspecified"),
              "calibration": metadata.get("calibration"), "physical_bandwidth_hz": None}
    if mode == "native":
        return x, source
    if signal_kind != "acceleration_counts" or native_units != "counts":
        raise ValueError("counts conversion requires raw acceleration counts, never derived USB PCM")
    if mode == "nominal_g":
        range_g = metadata.get("range_g")
        if isinstance(range_g, bool) or range_g not in (2, 4, 8, 16):
            raise ValueError("nominal conversion requires explicit sensor range_g metadata")
        source.update(units="nominal g", basis="range_g / 32768; uncalibrated nominal conversion")
        return x * (range_g / 32768.0), source
    calibration = metadata.get("calibration")
    if not isinstance(calibration, dict):
        raise ValueError("calibrated conversion requires per-axis calibration metadata")
    converted, output_units = np.empty_like(x), set()
    for i, axis in enumerate(axes):
        entry = calibration.get(axis)
        if not isinstance(entry, dict) or not entry.get("basis"):
            raise ValueError(f"axis {axis} lacks a calibration basis")
        scale, offset = entry.get("scale"), entry.get("offset", 0.0)
        if (isinstance(scale, bool) or not isinstance(scale, (int, float)) or not math.isfinite(scale)
                or scale == 0 or abs(scale) > 1e100 or isinstance(offset, bool)
                or not isinstance(offset, (int, float)) or not math.isfinite(offset)
                or abs(offset) > 1e100 or entry.get("units") not in ("g", "m/s^2")):
            raise ValueError(f"invalid calibration coefficients/units for axis {axis}")
        converted[:, i] = (x[:, i] - offset) * scale
        output_units.add(entry["units"])
    if len(output_units) != 1:
        raise ValueError("all axes must share calibrated units for comparison")
    if np.any(np.abs(converted[np.isfinite(converted)]) > 1e100):
        raise ValueError("calibrated magnitudes exceed the numerical analysis envelope")
    source.update(units=output_units.pop(), basis="operator-supplied per-axis calibration; basis retained")
    return converted, source


def _statistics(values, raw_values, rail_limits):
    np = _numpy()
    if not len(values):
        return {"count": 0, "mean": None, "rms": None, "ac_rms": None, "peak": None,
                "peak_to_peak": None, "median": None, "mad_sigma": None,
                "crest_factor": None, "kurtosis": None, "rail_samples": 0}
    mean = float(np.mean(values))
    centered = values - mean
    rms, ac_rms = float(np.sqrt(np.mean(values * values))), float(np.sqrt(np.mean(centered * centered)))
    peak, median = float(np.max(np.abs(values))), float(np.median(values))
    rails = int(np.count_nonzero((raw_values <= rail_limits[0]) | (raw_values >= rail_limits[1]))) if rail_limits else 0
    return {"count": len(values), "mean": mean, "rms": rms, "ac_rms": ac_rms, "peak": peak,
            "peak_to_peak": float(np.ptp(values)), "minimum": float(np.min(values)), "maximum": float(np.max(values)),
            "median": median, "mad_sigma": 1.482602218505602 * float(np.median(np.abs(values - median))),
            "p05": float(np.quantile(values, 0.05)), "p95": float(np.quantile(values, 0.95)),
            "crest_factor": float(np.max(np.abs(centered))) / ac_rms if ac_rms else None,
            "kurtosis": float(np.mean((centered / ac_rms) ** 4)) if ac_rms else None,
            "rail_samples": rails, "rail_fraction": rails / len(values),
            "weighting": "each valid observed sample; gaps carry no inferred amplitude"}


def _waveform(t, x, runs, point_limit):
    np = _numpy()
    total = sum(b - a for a, b in runs)
    stride = max(1, math.ceil(total / point_limit))
    total_bins = sum(math.ceil((b - a) / stride) for a, b in runs)
    display_stride = max(1, math.ceil(total_bins / point_limit))
    points, ordinal = [], 0
    for segment, (a, b) in enumerate(runs):
        for start in range(a, b, stride):
            ordinal += 1
            if (ordinal - 1) % display_stride:
                continue
            end, y = min(start + stride, b), x[start:min(start + stride, b)]
            points.append({"t0_s": float(t[start]), "t1_s": float(t[end - 1]),
                           "min": float(np.min(y)), "max": float(np.max(y)),
                           "rms": float(np.sqrt(np.mean(y * y))), "count": len(y), "segment": segment})
    return points, total_bins - len(points)


def _spectral(t, x, runs, fs, config, units):
    np = _numpy()
    n = config.nperseg
    f = np.fft.rfftfreq(n, 1.0 / fs) if fs else np.array([])
    window = 0.5 - 0.5 * np.cos(2 * np.pi * np.arange(n) / n) if config.window == "hann" else np.ones(n)
    step = max(1, int(round(n * (1 - config.overlap))))
    candidates = sum(max(0, 1 + (b - a - n) // step) for a, b in runs)
    output = {"status": "insufficient_contiguous_samples", "frequency_hz": f.tolist(),
              "psd": [], "amplitude_peak": [], "windows": 0, "discarded_windows": 0,
              "candidate_windows": candidates, "resource_skipped_windows": 0,
              "units": f"{units}^2/Hz", "bin_spacing_hz": fs / n if fs else None,
              "window_samples": n, "window": config.window}
    gram = {"time_s": [], "frequency_hz": f.tolist(), "psd": [], "segment_ids": [],
            "units": f"{units}^2/Hz", "display_stride": 1}
    if not fs or not candidates:
        return output, gram
    selection_stride = max(1, math.ceil(candidates / config.max_windows))
    selected_candidates = math.ceil(candidates / selection_stride)
    display_columns = min(config.max_spectrogram_columns, max(1, 262144 // len(f)))
    display_stride = max(1, math.ceil(selected_candidates / display_columns))
    gram.update(display_stride=display_stride, column_limit=display_columns)
    sum_psd, sum_amplitude_squared = np.zeros(len(f)), np.zeros(len(f))
    window_sum, window_power = float(np.sum(window)), float(np.dot(window, window))
    factor = np.full(len(f), 2.0)
    factor[0] = 1.0
    if n % 2 == 0:
        factor[-1] = 1.0
    candidate_index = admitted = rejected = selected = 0
    for segment, (a, b) in enumerate(runs):
        for start in range(a, b - n + 1, step):
            current_index = candidate_index
            candidate_index += 1
            if current_index % selection_stride:
                continue
            selected += 1
            tt = t[start:start + n]
            if np.max(np.abs(np.diff(tt) * fs - 1.0)) > config.jitter_tolerance + 1e-12:
                rejected += 1
                continue
            y = x[start:start + n]
            if config.detrend == "constant":
                y = y - np.mean(y)
            transform = np.fft.rfft(y * window)
            psd = np.abs(transform) ** 2 * factor / (fs * window_power)
            amplitude = np.abs(transform) * factor / window_sum
            sum_psd += psd
            sum_amplitude_squared += amplitude ** 2
            if admitted % display_stride == 0 and len(gram["time_s"]) < display_columns:
                gram["time_s"].append(float((tt[0] + tt[-1]) / 2))
                gram["psd"].append(psd.tolist())
                gram["segment_ids"].append(segment)
            admitted += 1
    output.update(discarded_windows=rejected, resource_skipped_windows=candidates - selected,
                  selection_stride=selection_stride, status="ok" if admitted else "irregular_timing",
                  windows=admitted, enbw_hz=fs * window_power / window_sum ** 2,
                  coherent_gain=window_sum / n, detrend=config.detrend, grid_rate_hz=fs,
                  jitter_tolerance=config.jitter_tolerance, integrated_power=None,
                  amplitude_basis="RMS across windows of coherent-gain peak amplitudes; exact for bin-centered tones",
                  frequency_uncertainty_note="bin spacing and timestamp quality limit resolution; no absolute clock calibration")
    if admitted:
        psd = sum_psd / admitted
        output.update(psd=psd.tolist(), amplitude_peak=np.sqrt(sum_amplitude_squared / admitted).tolist(),
                      integrated_power=float(np.sum(psd) * fs / n))
    return output, gram


def _peaks(spectrum, config):
    np = _numpy()
    if spectrum["status"] != "ok":
        return []
    p, f = np.asarray(spectrum["psd"]), spectrum["frequency_hz"]
    if len(p) < 3 or not np.any(p[1:] > 0):
        return []
    floor = max(float(np.median(p[1:])), float(np.max(p)) * 1e-15, np.finfo(float).tiny)
    # The final one-sided bin is observable too. Even N has a Nyquist bin;
    # odd N ends below Nyquist. Neither requires a nonexistent right neighbour.
    candidates = [i for i in range(1, len(p)) if p[i] > p[i - 1]
                  and (i == len(p) - 1 or p[i] >= p[i + 1])
                  and 10 * math.log10(max(float(p[i]), floor) / floor) >= config.peak_prominence_db]
    candidates.sort(key=lambda i: (-p[i], i))
    output = []
    for i in candidates:
        if any(abs(i - row["bin"]) < 2 for row in output):
            continue
        output.append({"bin": i, "frequency_hz": f[i], "psd": float(p[i]),
                       "amplitude_peak": spectrum["amplitude_peak"][i],
                       "above_median_db": 10 * math.log10(float(p[i]) / floor),
                       "frequency_resolution_hz": spectrum["bin_spacing_hz"],
                       "spectral_edge": i == len(p) - 1,
                       "nyquist_bin": i == len(p) - 1 and spectrum["window_samples"] % 2 == 0})
        if len(output) >= config.max_peaks:
            break
    return output


def _envelope_events(t, x, runs, fs, config):
    np = _numpy()
    if not fs:
        return [], [], {"median_rms": None, "mad_rms": None, "threshold_rms": None}
    width = max(1, int(round(config.envelope_ms * fs / 1000)))
    total_blocks = sum(math.ceil((b - a) / width) for a, b in runs)
    levels, bounds, offset = np.empty(total_blocks), [], 0
    for segment, (a, b) in enumerate(runs):
        center = float(np.median(x[a:b]))
        y, starts = x[a:b] - center, np.arange(0, b - a, width)
        counts, count = np.minimum(width, b - a - starts), len(starts)
        levels[offset:offset + count] = np.sqrt(np.add.reduceat(y * y, starts) / counts)
        bounds.append((segment, a, b, offset, count, center))
        offset += count
    median = float(np.median(levels)) if len(levels) else 0.0
    mad = 1.482602218505602 * float(np.median(np.abs(levels - median))) if len(levels) else 0.0
    threshold = max(median + 6 * mad, median * 3, float(np.max(levels)) * 1e-10) if len(levels) else 0.0
    records, events, event_count = [], [], 0
    display_stride = max(1, math.ceil(total_blocks / config.max_plot_points))
    for segment, a, b, offset, count, center in bounds:
        for local in range((-offset) % display_stride, count, display_stride):
            start, end = a + local * width, min(a + (local + 1) * width, b)
            records.append({"time_s": float((t[start] + t[end - 1]) / 2),
                            "start_s": float(t[start]), "end_s": float(t[end - 1]),
                            "rms": float(levels[offset + local]),
                            "peak": float(np.max(np.abs(x[start:end] - center))),
                            "segment": segment, "count": end - start})
        active = levels[offset:offset + count] > threshold
        changes = np.diff(np.r_[False, active, False].astype(np.int8))
        for begin, end in zip(np.flatnonzero(changes == 1), np.flatnonzero(changes == -1)):
            event_count += 1
            if len(events) >= 1000:
                continue
            peak_local = int(begin + np.argmax(levels[offset + begin:offset + end]))
            pstart, pend = a + peak_local * width, min(a + (peak_local + 1) * width, b)
            events.append({"start_s": float(t[a + begin * width]),
                           "end_s": float(t[min(a + end * width, b) - 1]),
                           "peak_time_s": float((t[pstart] + t[pend - 1]) / 2),
                           "peak_rms": float(levels[offset + peak_local]), "segment": segment,
                           "label": "energy transient (heuristic)"})
    return records, events, {"median_rms": median, "mad_rms": mad, "threshold_rms": threshold,
                            "method": "median and Gaussian-scaled MAD of observed block RMS",
                            "omitted_display_blocks": total_blocks - len(records),
                            "omitted_transients": event_count - len(events)}


def _signature(stats, spectrum, peaks, events, timing):
    np = _numpy()
    result = {"label": "unknown", "hints": [], "reasons": [], "diagnostic_claim": False}
    if stats["count"] < 128 or spectrum["status"] != "ok":
        result["reasons"].append("Insufficient contiguous, sufficiently uniform observations.")
        return result
    if stats["rail_samples"]:
        result["reasons"].append("Rail values make unclipped signal shape uncertain.")
        return result
    if (timing["invalid_rows"] or timing["time_hole_events"] or timing["clock_resets"]
            or timing["generation_boundaries"] or timing["index_gap_events"] or timing["index_resets"]):
        result["reasons"].append("Discontinuities prevent a recording-wide signature inference.")
        return result
    if not stats["ac_rms"]:
        result["reasons"].append("No variation above the numerical constant-signal floor.")
        return result
    p = np.asarray(spectrum["psd"])[1:]
    if not len(p) or not np.any(p > 0):
        return result
    flatness = math.exp(float(np.mean(np.log(np.maximum(p, float(np.max(p)) * 1e-15))))) / float(np.mean(p))
    result["spectral_flatness"] = flatness
    if peaks:
        strongest, original = peaks[0], np.asarray(spectrum["psd"])
        i = strongest["bin"]
        concentration = float(np.sum(original[max(1, i - 1):i + 2]) / np.sum(original[1:]))
        result["dominant_band_power_fraction"] = concentration
        if concentration > 0.65 and strongest["above_median_db"] > 15:
            result["hints"].append("narrowband / periodic-like")
    if events and (stats["crest_factor"] or 0) > 4:
        result["hints"].append("impulsive / tap-like")
    if flatness > 0.25 and not events:
        result["hints"].append("broadband / scrape-or-noise-like")
    result["reasons"].append("Signal-shape hints have no validated machinery/material classifier or condition threshold.")
    return result


def analyze_samples(times_s, values, *, source_indices=None, valid_mask=None,
                    axes=("z",), metadata=None, segment_ids=None, config=None):
    """Analyze timestamps and observed N by C samples without altering native bytes.

    Invalid rows require a false validity mask; they may contain NaN in this array
    API. Timestamps must be finite. Resets are split, never concatenated for FFT.
    """
    np = _numpy()
    config, metadata, axes = config or AnalysisConfig(), dict(metadata or {}), tuple(axes)
    try:
        json.dumps(metadata, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError("analysis metadata must be finite JSON") from exc
    t, raw, valid, indices, runs, fs, timing = _prepare(times_s, values, source_indices, valid_mask, segment_ids, axes, config)
    x, source = _units(raw, axes, metadata, config.unit_mode)
    timing["index_domain"] = "output_frame" if source["signal_kind"] == "derived_audio" else "source_interval"
    timing["source_missing_intervals"] = timing["missing_index_intervals"] if timing["index_domain"] == "source_interval" else None
    rail_limits = (-32768, 32767) if metadata.get("units", "counts") in ("counts", "pcm16") else None
    result = {"schema": "contactmic.lab.analysis.v1", "version": ANALYSIS_VERSION,
              "config": asdict(config), "source": source, "timing": timing, "axes": {}, "cross_axis": {},
              "limitations": ["No physical bandwidth, absolute acoustic SPL, sensitivity or machinery diagnosis is established.",
                              "Frequency resolution is determined by admitted window length; output audio rate is not sensor rate.",
                              "Statistics describe observed samples only; missing intervals contribute no invented values."]}
    if source["signal_kind"] == "derived_audio":
        result["limitations"].append("Derived PCM includes prior processing/resampling; source losses and source timing need original telemetry.")
    if source["timebase"] == "index_reconstructed":
        result["limitations"].append("Timestamps are reconstructed from source indexes/session rate; per-conversion timing jitter is unknown.")
    if source["kind"] == "synthetic":
        result["limitations"].append("Explicit synthetic fixture; no physical sensor observation or acceptance evidence.")
    for channel, axis in enumerate(axes):
        y = x[:, channel]
        stats = _statistics(y[valid], raw[valid, channel], rail_limits)
        waveform, omitted = _waveform(t, y, runs, config.max_plot_points)
        spectrum, spectrogram = _spectral(t, y, runs, fs, config, source["units"])
        peaks = _peaks(spectrum, config)
        envelope, events, baseline = _envelope_events(t, y, runs, fs, config)
        result["axes"][axis] = {"statistics": stats, "waveform": waveform, "waveform_omitted_bins": omitted,
                                "spectrum": spectrum, "spectrogram": spectrogram, "peaks": peaks,
                                "envelope": envelope, "transients": events, "baseline": baseline,
                                "signature": _signature(stats, spectrum, peaks, events, timing)}
    for i, axis in enumerate(axes):
        for j in range(i + 1, len(axes)):
            numerator = energy_a = energy_b = 0.0
            paired_samples = 0
            for start, end in runs:
                if end - start < 2:
                    continue
                # Reset/gap offsets are not evidence of correlated vibration.
                # Demean each contiguous segment before combining covariance.
                a, b = x[start:end, i], x[start:end, j]
                aa, bb = a - np.mean(a), b - np.mean(b)
                numerator += float(np.dot(aa, bb))
                energy_a += float(np.dot(aa, aa))
                energy_b += float(np.dot(bb, bb))
                paired_samples += end - start
            denominator = math.sqrt(energy_a) * math.sqrt(energy_b)
            correlation = float(np.clip(numerator / denominator, -1, 1)) if denominator else None
            result["cross_axis"][f"{axis}:{axes[j]}"] = {
                "pearson_zero_lag": correlation, "paired_samples": paired_samples,
                "continuous_segments": len(runs), "mean_rule": "separate mean per contiguous segment",
                "basis": "segment-demeaned simultaneous valid rows; no sequential-axis or reset-offset equivalence"}
    return result


def analyze_recording(recording, config=None):
    """Analyze a Recording and retain its declared file/selection provenance.

    This adapter does not read a path or authenticate caller-supplied metadata.
    Report export compares recording_sha256 with the actual included file bytes.
    In-memory recordings have no file binding unless the caller supplies one.
    """
    metadata = dict(recording.metadata)
    recording_hash = metadata.get("original_file_sha256")
    if recording_hash is not None:
        if (not isinstance(recording_hash, str) or len(recording_hash) != 64
                or any(c not in "0123456789abcdefABCDEF" for c in recording_hash)):
            raise ValueError("original_file_sha256 must be a 64-digit hexadecimal SHA-256")
        recording_hash = recording_hash.lower()
    result = analyze_samples(recording.times_s, recording.values, axes=recording.axes,
                             source_indices=recording.source_indices, valid_mask=recording.valid_mask,
                             segment_ids=recording.segment_ids, metadata=metadata, config=config)
    identity_keys = ("source_kind", "signal_kind", "physical_profile", "timebase",
                     "firmware_identity", "device_session_id", "prepared_status",
                     "configuration", "fixture", "provenance")
    provenance = {
        "recording_sha256": recording_hash,
        "original_file": metadata.get("original_file"),
        "selection": metadata.get("selection"),
        "recording_status": metadata.get("recording_status"),
        "binding": "caller_declared_file_sha256" if recording_hash else "unbound_in_memory_recording",
        "source_identity": {key: metadata[key] for key in identity_keys if key in metadata},
    }
    # Detach nested selection/identity objects so a later UI edit cannot mutate
    # the provenance of an already computed analysis result.
    result["provenance"] = json.loads(json.dumps(provenance, allow_nan=False))
    return result


def compare_analyses(left, right):
    """Compare only matching signal/unit/calibration/range amplitude bases."""
    np = _numpy()
    comparable = all(left["source"].get(key) == right["source"].get(key)
                     for key in ("units", "basis", "signal_kind", "calibration", "range_g"))
    descriptors = {}
    for side, analysis in (("left", left), ("right", right)):
        descriptors[side] = {
            "analysis_schema": analysis.get("schema"),
            "analysis_version": analysis.get("version"),
            "configuration": analysis.get("config", {}),
            "source": analysis.get("source", {}),
            "provenance": analysis.get("provenance", {
                "recording_sha256": None, "binding": "unbound_array_analysis"}),
        }
    # Retain each input's own settings and source hash, without a live reference
    # to mutable UI dictionaries. Numeric comparison does not authenticate data.
    descriptors = json.loads(json.dumps(descriptors, allow_nan=False))
    output = {"schema": "contactmic.lab.comparison.v1", "amplitudes_comparable": comparable,
              "reason": "matching signal/unit/calibration/range basis" if comparable else "unit, signal, calibration or range basis differs",
              "inputs": descriptors, "axes": {}}
    for axis in sorted(set(left["axes"]) & set(right["axes"])):
        a, b = left["axes"][axis], right["axes"][axis]
        ar, br = a["statistics"]["ac_rms"], b["statistics"]["ac_rms"]
        ratio = br / ar if comparable and ar is not None and br is not None and ar > 0 else None
        af = a["peaks"][0]["frequency_hz"] if a["peaks"] else None
        bf = b["peaks"][0]["frequency_hz"] if b["peaks"] else None
        row = {"left_ac_rms": ar, "right_ac_rms": br, "ac_rms_ratio": ratio,
               "ac_rms_change_db": 20 * math.log10(ratio) if ratio and ratio > 0 else None,
               "left_dominant_hz": af, "right_dominant_hz": bf,
               "dominant_shift_hz": bf - af if af is not None and bf is not None else None,
               "spectral_cosine": None, "spectral_comparison": "unavailable or grids differ"}
        sa, sb = a["spectrum"], b["spectrum"]
        fa, fb = np.asarray(sa["frequency_hz"]), np.asarray(sb["frequency_hz"])
        if sa["status"] == sb["status"] == "ok" and fa.shape == fb.shape and np.allclose(fa, fb, rtol=1e-9, atol=1e-12):
            pa, pb = np.asarray(sa["psd"]), np.asarray(sb["psd"])
            norm = float(np.linalg.norm(pa) * np.linalg.norm(pb))
            row["spectral_cosine"] = float(np.clip(np.dot(pa, pb) / norm, 0, 1)) if norm else None
            row["spectral_comparison"] = "same frequency grid; normalized shape only"
        output["axes"][axis] = row
    return output


def harmonic_inspection(spectrum, fundamental_hz, max_harmonics=8):
    """Inspect user-selected harmonic bins; a peak is not automatically a resonance."""
    np = _numpy()
    if not isinstance(max_harmonics, int) or isinstance(max_harmonics, bool) or not 1 <= max_harmonics <= 64:
        raise ValueError("max_harmonics must be an integer in 1..64")
    if not math.isfinite(fundamental_hz) or fundamental_hz <= 0:
        raise ValueError("fundamental_hz must be positive and finite")
    if spectrum.get("status") != "ok":
        return {"status": "unavailable", "harmonics": []}
    frequency, power, rows = np.asarray(spectrum["frequency_hz"]), np.asarray(spectrum["psd"]), []
    for number in range(1, max_harmonics + 1):
        target = number * fundamental_hz
        if target > frequency[-1]:
            break
        index = int(np.argmin(np.abs(frequency - target)))
        rows.append({"order": number, "target_hz": target, "bin_hz": float(frequency[index]),
                     "frequency_error_hz": float(frequency[index] - target), "psd": float(power[index]),
                     "amplitude_peak": spectrum["amplitude_peak"][index]})
    return {"status": "inspection_only", "fundamental_hz": fundamental_hz, "harmonics": rows, "resonance_confirmed": False}


def irregular_spectrum(times_s, values, frequencies_hz, *, valid_mask=None, max_operations=20000000):
    """Floating-mean sin/cos fits on actual irregular timestamps, explicitly not PSD.

    Frequencies are caller supplied. No sampling-window aliases or physical
    Nyquist guarantee are removed by this descriptive least-squares calculation.
    """
    np = _numpy()
    if any(np.iscomplexobj(v) for v in (times_s, values, frequencies_hz)):
        raise ValueError("complex data are not supported")
    t, y, frequencies = (np.asarray(v, dtype=float) for v in (times_s, values, frequencies_hz))
    if t.ndim != 1 or y.shape != t.shape or frequencies.ndim != 1:
        raise ValueError("irregular spectrum requires one-dimensional timestamps, samples and frequency grid")
    mask = np.ones(len(t), dtype=bool) if valid_mask is None else np.asarray(valid_mask)
    if mask.shape != t.shape or mask.dtype.kind != "b":
        raise ValueError("invalid mask")
    t, y = t[mask], y[mask]
    if len(t) < 4 or not len(frequencies) or len(t) * len(frequencies) > max_operations:
        raise ValueError("insufficient observations or explicit irregular-fit work limit exceeded")
    if (not np.all(np.isfinite(t)) or not np.all(np.isfinite(y)) or not np.all(np.isfinite(frequencies))
            or np.any(frequencies <= 0) or np.any(np.abs(y) > 1e100)):
        raise ValueError("finite bounded samples/times and positive finite frequencies required")
    if np.any(np.abs(t) > MAX_ABS_TIMESTAMP_S):
        raise ValueError("timestamps exceed the numerical time envelope; supply epoch-relative seconds")
    if np.any(np.diff(t) <= 0):
        raise ValueError("select one clock generation for irregular spectrum")
    t = t - t[0]
    if np.max(frequencies) * t[-1] > 1e12:
        raise ValueError("frequency/time product exceeds the numerical phase envelope")
    residual0, rows = float(np.sum((y - np.mean(y)) ** 2)), []
    for frequency in frequencies:
        phase = 2 * np.pi * frequency * t
        design = np.column_stack((np.ones(len(t)), np.cos(phase), np.sin(phase)))
        coefficients, _, rank, singular = np.linalg.lstsq(design, y, rcond=None)
        condition = float(singular[0] / singular[-1]) if singular[-1] > 0 else None
        if rank < 3 or condition is None or condition > 1e8:
            rows.append({"frequency_hz": float(frequency), "amplitude_peak": None,
                         "explained_fraction": None, "condition": condition, "status": "ill_conditioned"})
            continue
        residual = float(np.sum((y - design @ coefficients) ** 2))
        rows.append({"frequency_hz": float(frequency), "amplitude_peak": float(np.hypot(*coefficients[1:])),
                     "explained_fraction": max(0.0, 1.0 - residual / residual0) if residual0 else None,
                     "condition": condition, "status": "ok"})
    return {"schema": "contactmic.lab.irregular-fit.v1", "method": "floating-mean sinusoidal least squares",
            "is_psd": False, "observed_samples": len(t), "fits": rows,
            "limitations": "No uniform Nyquist or alias rejection is inferred; sampling-window aliases can remain."}


def compare_events(times_s, values, markers_s, *, source_indices=None, valid_mask=None,
                   segment_ids=None, before_s=0.02, after_s=0.1):
    """Compare repeated events using integer-sample alignment, excluding gaps."""
    np = _numpy()
    if not all(math.isfinite(v) and 0 <= v <= 10 for v in (before_s, after_s)) or before_s + after_s <= 0:
        raise ValueError("event windows must be finite positive total duration, at most ten seconds each")
    markers = list(markers_s)
    if not 1 <= len(markers) <= 128 or not all(math.isfinite(v) for v in markers):
        raise ValueError("provide 1..128 finite marker times")
    t, x, valid, indices, runs, fs, timing = _prepare(times_s, values, source_indices, valid_mask,
                                                    segment_ids, ("event",), AnalysisConfig())
    if not fs or timing["clock_resets"] or timing["generation_boundaries"]:
        raise ValueError("event comparison needs one unambiguous clock generation")
    before, after = int(round(before_s * fs)), int(round(after_s * fs))
    if before + after < 2 or (before + after + 1) * len(markers) > 2000000:
        raise ValueError("event windows need at least two samples and at most two million total sample cells")
    accepted, rejected, windows = [], [], []
    for marker in markers:
        center = int(np.argmin(np.abs(t - marker)))
        a, b, error = center - before, center + after + 1, float(t[center] - marker)
        if abs(error) > 0.51 / fs or not any(a >= s and b <= e for s, e in runs):
            rejected.append({"marker_s": marker, "reason": "outside capture or window crosses missing/boundary samples"})
            continue
        if np.max(np.abs(np.diff(t[a:b]) * fs - 1)) > 0.01 + 1e-12:
            rejected.append({"marker_s": marker, "reason": "irregular sample timing"})
            continue
        y = x[a:b, 0]
        accepted.append({"marker_s": marker, "aligned_time_s": float(t[center]), "alignment_error_s": error})
        windows.append(y - np.mean(y))
    correlations = []
    for a in windows:
        row = []
        for b in windows:
            norm = float(np.linalg.norm(a) * np.linalg.norm(b))
            row.append(float(np.clip(np.dot(a, b) / norm, -1, 1)) if norm else None)
        correlations.append(row)
    return {"schema": "contactmic.lab.events.v1", "accepted": accepted, "rejected": rejected,
            "relative_time_s": (np.arange(-before, after + 1) / fs).tolist(),
            "aligned_centered_values": [v.tolist() for v in windows], "correlation": correlations,
            "mean_centered_values": np.mean(windows, axis=0).tolist() if windows else [],
            "alignment": "nearest observed sample, no resampling; errors reported for every event"}
