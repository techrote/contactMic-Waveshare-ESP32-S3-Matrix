"""Optional timebase-aware laboratory DSP. All output is explicitly derived.

Raw samples remain unmodified. Gaps and clock-reset segments remain visible.
NumPy is lazy-loaded; importing the legacy host package needs no lab dependency.
"""
from __future__ import annotations
from dataclasses import asdict, dataclass
import math
from typing import Any, Iterator, Sequence

ALGORITHM_VERSION = "cm010-dsp-1"

def _numpy():
    try:
        import numpy as np
    except ImportError as exc:
        raise RuntimeError("Laboratory DSP needs the optional contactmic-host[lab] dependencies") from exc
    return np

def _finite(value, name, *, minimum=0.0, maximum=1_000_000.0):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number")
    value = float(value)
    if not math.isfinite(value) or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be in {minimum:g}..{maximum:g}")
    return value

@dataclass(frozen=True)
class DSPConfig:
    axis: str | None = None  # Z if present, otherwise first recorded channel.
    weights: tuple[float, ...] | None = None
    highpass_hz: float = 20.0
    lowpass_hz: float | None = None  # auto = .4*min rates; 0 explicitly bypasses.
    fir_taps: int = 129
    anti_alias_min_db: float = 40.0
    output_rate_hz: float = 48000.0
    gain: float = 1.0
    interpolate_gap_samples: int = 0
    max_output_samples: int = 5_000_000
    max_input_samples: int = 2_000_000
    def validate(self):
        if self.axis is not None and not isinstance(self.axis, str):
            raise ValueError("axis must name a recorded channel, mean, magnitude, or projection")
        _finite(self.highpass_hz, "highpass_hz")
        if self.lowpass_hz is not None:
            _finite(self.lowpass_hz, "lowpass_hz")
        _finite(self.output_rate_hz, "output_rate_hz", minimum=1, maximum=192000)
        _finite(self.gain, "gain", maximum=10000)
        _finite(self.anti_alias_min_db, "anti_alias_min_db", minimum=20, maximum=100)
        if type(self.fir_taps) is not int or not 3 <= self.fir_taps <= 2049 or self.fir_taps % 2 == 0:
            raise ValueError("fir_taps must be odd and between 3 and 2049")
        if type(self.interpolate_gap_samples) is not int or not 0 <= self.interpolate_gap_samples <= 32:
            raise ValueError("listening interpolation is bounded to 0..32 missing source samples")
        for name in ("max_output_samples", "max_input_samples"):
            value = getattr(self, name)
            if type(value) is not int or not 1 <= value <= 100_000_000:
                raise ValueError(f"{name} must be an integer between 1 and 100000000")
        if self.weights is not None:
            if not 1 <= len(self.weights) <= 16:
                raise ValueError("projection requires 1..16 weights")
            for weight in self.weights:
                _finite(weight, "projection weight", minimum=-100, maximum=100)

@dataclass
class DSPResult:
    times_s: Any
    values: Any
    valid_mask: Any
    interpolated_mask: Any
    segment_ids: Any
    diagnostics: dict

@dataclass
class _Run:
    times_s: Any
    values: Any
    gap_influence: tuple[tuple[float, float], ...]

@dataclass
class _Epoch:
    segment_id: int
    start_s: float
    stop_s: float
    output_samples: int
    runs: list[_Run]

@dataclass
class SignalPlan:
    """Bounded source-sized preparation, then bounded output blocks.

    Invalid output is NaN plus a mask, never fabricated sensor zeroes. The
    listening writer must explicitly count any silence used to encode absence.
    """
    epochs: list[_Epoch]
    config: DSPConfig
    diagnostics: dict
    def iter_blocks(self, block_size=32768) -> Iterator[DSPResult]:
        np = _numpy()
        if type(block_size) is not int or not 1 <= block_size <= 1048576:
            raise ValueError("block_size must be an integer between 1 and 1048576")
        for epoch in self.epochs:
            for start in range(0, epoch.output_samples, block_size):
                stop = min(epoch.output_samples, start + block_size)
                times = epoch.start_s + np.arange(start, stop, dtype=np.float64) / self.config.output_rate_hz
                values = np.full(stop - start, np.nan)
                valid = np.zeros(stop - start, dtype=bool)
                interpolated = np.zeros(stop - start, dtype=bool)
                for run in epoch.runs:
                    if run.times_s[-1] < times[0] or run.times_s[0] > times[-1]:
                        continue
                    keep = (times >= run.times_s[0]) & (times <= run.times_s[-1])
                    if not np.any(keep):
                        continue
                    values[keep] = np.interp(times[keep], run.times_s, run.values)
                    valid[keep] = True
                    for left, right in run.gap_influence:
                        interpolated |= keep & (times >= left) & (times <= right)
                yield DSPResult(times, values, valid, interpolated,
                                np.full(stop - start, epoch.segment_id, dtype=np.int64), self.diagnostics)

def unwrap_counter_ticks(ticks: Sequence[int], *, bits=32, segment_ids=None):
    """Unwrap within explicitly declared reset epochs; never guess a reset.

    Duplicates and forward steps of >=half a modulus are ambiguous and refused.
    Epochs restart at zero; callers retain IDs and supply the actual tick units.
    This does not assume what QMI timestamps count while shadow-locked.
    """
    if type(bits) is not int or not 2 <= bits <= 63:
        raise ValueError("counter width must be 2..63 bits")
    if len(ticks) > 2_000_000:
        raise ValueError("counter sequence exceeds bounded input size")
    segments = [0] * len(ticks) if segment_ids is None else segment_ids
    if len(segments) != len(ticks):
        raise ValueError("segment_ids length mismatch")
    modulus = 1 << bits
    result, used = [], set()
    previous = previous_segment = None
    total = 0
    for value, segment in zip(ticks, segments):
        if type(value) is not int or not 0 <= value < modulus:
            raise ValueError("counter tick outside declared unsigned width")
        if type(segment) is not int or segment < 0:
            raise ValueError("segment IDs must be nonnegative integers")
        if segment != previous_segment:
            if segment in used:
                raise ValueError("a clock-reset segment cannot recur later")
            used.add(segment)
            total = 0
        else:
            delta = (value - previous) % modulus
            if delta == 0 or delta >= modulus // 2:
                raise ValueError("counter regression/reset or ambiguous forward gap; split the clock epoch")
            total += delta
        result.append(total)
        previous, previous_segment = value, segment
    return tuple(result)

def select_axis(values, axes, axis=None, weights=None):
    """Combine only simultaneously recorded channels; preserve their units."""
    np = _numpy()
    data = np.asarray(values, dtype=np.float64)
    if data.ndim == 1:
        data = data[:, None]
    if data.ndim != 2 or not 1 <= data.shape[1] <= 16 or len(axes) != data.shape[1]:
        raise ValueError("values must be N by recorded-axis-count (1..16)")
    if len(set(axes)) != len(axes) or any(not isinstance(x, str) or not x for x in axes):
        raise ValueError("axis names must be nonempty and unique")
    axis = axis if axis is not None else "z" if "z" in axes else axes[0]
    if axis in axes:
        return data[:, tuple(axes).index(axis)].copy(), dict(axis=axis, combination="recorded axis")
    if axis == "mean":
        return np.mean(data, axis=1), dict(axis=axis, combination="mean of simultaneous channels")
    if axis == "magnitude":
        return np.linalg.norm(data, axis=1), dict(axis=axis, combination="nonlinear Euclidean magnitude",
            warning="Magnitude changes spectra and includes gravity/bias; it is not a measured axis.")
    if axis == "projection":
        if weights is None or len(weights) != data.shape[1]:
            raise ValueError("projection requires one explicit weight per recorded axis")
        w = np.asarray(weights, dtype=np.float64)
        if not np.all(np.isfinite(w)) or not np.any(w):
            raise ValueError("projection weights must be finite and not all zero")
        return data @ w, dict(axis=axis, weights=w.tolist(), combination="explicit linear combination; weights not silently normalized")
    raise ValueError(f"axis {axis!r} is not recorded; available axes: {tuple(axes)}")

def design_lowpass(sample_rate_hz, cutoff_hz, taps=129):
    """Unit-DC-gain Blackman-windowed sinc FIR, without a SciPy dependency."""
    np = _numpy()
    rate = _finite(sample_rate_hz, "sample_rate_hz", minimum=1, maximum=192000)
    cutoff = _finite(cutoff_hz, "cutoff_hz", maximum=rate / 2)
    if not 0 < cutoff < rate / 2:
        raise ValueError("low-pass cutoff must be strictly between DC and source Nyquist")
    if type(taps) is not int or not 3 <= taps <= 2049 or taps % 2 == 0:
        raise ValueError("FIR taps must be odd and in 3..2049")
    k = np.arange(taps, dtype=np.float64) - (taps - 1) / 2
    h = (2 * cutoff / rate) * np.sinc((2 * cutoff / rate) * k) * np.blackman(taps)
    return h / np.sum(h)

def filter_response(coefficients, sample_rate_hz, *, highpass_hz=0.0, points=513):
    """Digital transfer function, distinct from unknown physical contact response.

    Exact FIR + one-pole response is reported separately from the ideal baseband
    sinc-squared envelope of linear interpolation. No brick-wall reconstruction.
    """
    np = _numpy()
    rate = _finite(sample_rate_hz, "sample_rate_hz", minimum=1, maximum=192000)
    hp = _finite(highpass_hz, "highpass_hz", maximum=rate / 2)
    if hp >= rate / 2:
        raise ValueError("high-pass cutoff must be below source Nyquist")
    if type(points) is not int or not 3 <= points <= 4097:
        raise ValueError("response points must be 3..4097")
    h = np.asarray(coefficients, dtype=np.float64)
    if h.ndim != 1 or not 1 <= len(h) <= 2049 or not np.all(np.isfinite(h)):
        raise ValueError("FIR coefficient vector invalid")
    freq = np.linspace(0, rate / 2, points)
    phase = 2 * np.pi * freq / rate
    response = np.exp(-1j * np.outer(phase, np.arange(len(h)))) @ h
    if hp:
        a = math.exp(-2 * math.pi * hp / rate)
        z = np.exp(-1j * phase)
        response *= ((1 + a) / 2) * (1 - z) / (1 - a * z)
    amplitude = np.abs(response)
    interpolation = np.sinc(freq / rate) ** 2
    passband = freq[amplitude * interpolation >= 10 ** (-1 / 20)]
    return dict(frequency_hz=freq.tolist(), amplitude_ratio=amplitude.tolist(),
                magnitude_db=(20 * np.log10(np.maximum(amplitude, 1e-15))).tolist(),
                linear_interpolation_ideal_baseband_ratio=interpolation.tolist(),
                digital_baseband_minus_1db_interval_hz=[float(passband[0]), float(passband[-1])] if len(passband) else None,
                linear_phase_fir_group_delay_s=(len(h) - 1) / (2 * rate),
                highpass_phase="frequency dependent" if hp else "bypassed",
                claim="digital response only; physical contact/sensor response uncalibrated")

def _timebase(times, indices, declared_rate):
    np = _numpy()
    if len(times) < 2:
        if declared_rate is None:
            raise ValueError("one-sample segment requires declared waveform rate")
        return dict(rate_hz=declared_rate, rate_estimation="declared, too few timestamps",
                    drift_ppm=None, jitter_p95_s=None, jitter_max_s=None)
    x = (indices - indices[0]).astype(np.float64)
    y = times - times[0]
    xc, yc = x - np.mean(x), y - np.mean(y)
    slope = float(np.dot(xc, yc) / np.dot(xc, xc))
    if not math.isfinite(slope) or slope <= 0:
        raise ValueError("non-positive fitted source clock")
    rate = 1 / slope
    _finite(rate, "fitted source rate", minimum=1, maximum=192000)
    residual = y - (slope * x + float(np.mean(y) - slope * np.mean(x)))
    return dict(rate_hz=rate, rate_estimation="least-squares timestamp/source-index slope",
                drift_ppm=None if declared_rate is None else (rate / declared_rate - 1) * 1_000_000,
                jitter_p95_s=float(np.percentile(np.abs(residual), 95)),
                jitter_max_s=float(np.max(np.abs(residual))),
                interval_jitter_max_s=float(np.max(np.abs(np.diff(times) - slope * np.diff(indices)))))

def anti_alias_rejection(coefficients, sample_rate_hz, output_rate_hz):
    """Conservative continuous-frequency FIR bound above output Nyquist.

    The centered FIR has |dH/d(angular frequency)| <= sum|k*h[k]|.
    A dense FFT grid plus the exact lower band edge therefore bounds an
    inter-grid maximum by adding this Lipschitz constant times half a grid
    interval. This is a digital-filter bound, not sensor anti-alias proof.
    """
    np = _numpy()
    h = np.asarray(coefficients, dtype=np.float64)
    if h.ndim != 1 or not 1 <= len(h) <= 2049 or not np.all(np.isfinite(h)):
        raise ValueError("FIR coefficient vector invalid")
    rate = _finite(sample_rate_hz, "sample_rate_hz", minimum=1, maximum=192000)
    output = _finite(output_rate_hz, "output_rate_hz", minimum=1, maximum=192000)
    if output >= rate * (1 - 1e-9):
        return dict(required=False, reason="no reduction of the derived uniform grid rate")
    nfft = 65536
    frequencies = np.fft.rfftfreq(nfft, 1 / rate)
    response = np.abs(np.fft.rfft(h, nfft))
    k = np.arange(len(h)) - (len(h) - 1) / 2
    at_boundary = abs(np.sum(h * np.exp(-1j * np.pi * output / rate * k)))
    sampled_max = max(float(np.max(response[frequencies >= output / 2])), float(at_boundary))
    derivative_bound = float(np.sum(np.abs(k * h)))
    upper = sampled_max + derivative_bound * math.pi / nfft + 1e-12
    if not math.isfinite(upper):
        raise ValueError("nonfinite FIR response bound")
    return dict(required=True, stopband_from_hz=output / 2, stopband_to_hz=rate / 2,
                sampled_stopband_amplitude=sampled_max,
                continuous_stopband_amplitude_upper_bound=upper,
                attenuation_reference="unit-DC-gain FIR only; excludes irregular gridding, high-pass and listening gain",
                sampled_peak_rejection_db=-20 * math.log10(max(sampled_max, 1e-15)),
                conservative_rejection_db=-20 * math.log10(max(upper, 1e-15)),
                grid_points=nfft // 2 + 1,
                method="FFT plus exact band edge and centered-FIR derivative bound",
                scope="uniform digital processing grid only; existing sensor aliases remain")

def _highpass(samples, rate, cutoff):
    np = _numpy()
    if not cutoff:
        return samples.copy()
    pole = math.exp(-2 * math.pi * cutoff / rate)
    feed = (1 + pole) / 2
    out = np.empty(len(samples), dtype=np.float64)
    out[0] = previous = 0.0  # First valid value initializes this run's bias.
    for i in range(1, len(samples)):
        previous = pole * previous + feed * (samples[i] - samples[i - 1])
        out[i] = previous
    return out

def _grid_count(start, stop, rate):
    count = (stop - start) * rate
    if not math.isfinite(count) or count < 0 or count > 2**53:
        raise ValueError("output time span cannot be represented safely")
    return int(math.floor(count + 1e-7)) + 1

def prepare_signal(times_s, values, *, source_indices=None, valid_mask=None,
                   segment_ids=None, axes=("z",), metadata=None, config=None):
    """Validate timing and prepare derived runs without crossing unknown gaps.

    Derived PCM uses its output clock, not the sensor's rate. Clock resets need
    separate segment IDs. Explicit short-gap listening interpolation never
    recovers measurement and never changes the raw gap count.
    """
    np = _numpy()
    config = config or DSPConfig()
    if not isinstance(config, DSPConfig):
        raise ValueError("config must be DSPConfig")
    config.validate()
    metadata = dict(metadata or {})
    times = np.asarray(times_s, dtype=np.float64)
    if times.ndim != 1 or not 1 <= len(times) <= config.max_input_samples:
        raise ValueError("input sample count exceeds bounded DSP selection; select a smaller interval")
    if not np.all(np.isfinite(times)):
        raise ValueError("sample times must be finite")
    data = np.asarray(values, dtype=np.float64)
    if data.ndim == 1:
        data = data[:, None]
    if data.ndim != 2 or len(data) != len(times):
        raise ValueError("times/values shape mismatch")
    selected, axis_detail = select_axis(data, axes, config.axis, config.weights)
    valid = np.ones(len(times), dtype=bool) if valid_mask is None else np.asarray(valid_mask)
    if valid.dtype.kind != "b" or valid.shape != times.shape:
        raise ValueError("valid_mask must contain one boolean per input sample")
    if np.any(valid & ~np.all(np.isfinite(data), axis=1)) or np.any(valid & ~np.isfinite(selected)):
        raise ValueError("nonfinite values cannot be marked as valid measurements")
    if source_indices is None:
        indices = np.arange(len(times), dtype=np.int64)
    else:
        original = np.asarray(source_indices)
        if original.shape != times.shape or original.dtype.kind not in "iu":
            raise ValueError("source_indices must be a one-dimensional integer sequence")
        if np.any(original < 0) or np.any(original > np.iinfo(np.int64).max):
            raise ValueError("source_indices outside nonnegative signed-64 envelope")
        indices = original.astype(np.int64)
    segments = np.zeros(len(times), dtype=np.int64) if segment_ids is None else np.asarray(segment_ids)
    if segments.shape != times.shape or segments.dtype.kind not in "iu" or np.any(segments < 0):
        raise ValueError("segment_ids must contain one nonnegative integer per sample")
    if np.any(segments > np.iinfo(np.int64).max):
        raise ValueError("segment id exceeds signed-64 envelope")
    segments = segments.astype(np.int64)
    boundaries = np.r_[0, np.flatnonzero(np.diff(segments) != 0) + 1, len(times)]
    if len(boundaries) - 1 > 4096:
        raise ValueError("too many clock epochs in one selection (maximum 4096)")
    declared = (metadata.get("output_rate_hz") if metadata.get("timebase") in ("usb_output", "audio_output")
                or metadata.get("signal_kind") == "derived_audio"
                else metadata.get("measured_rate_hz") or metadata.get("nominal_rate_hz"))
    if declared is not None:
        declared = _finite(declared, "declared waveform rate", minimum=1, maximum=192000)
    epochs, epoch_reports, seen = [], [], set()
    total_output = raw_gaps = timestamp_breaks = fills = invalid = short = regularized_total = 0
    for lo, hi in zip(boundaries[:-1], boundaries[1:]):
        t, x, ids, ok = times[lo:hi], selected[lo:hi], indices[lo:hi], valid[lo:hi]
        segment = int(segments[lo])
        if segment in seen:
            raise ValueError("a clock-reset segment cannot recur later")
        seen.add(segment)
        if np.any(np.diff(t) <= 0):
            raise ValueError("clock regression/reset within segment; preserve a new segment boundary")
        if np.any(np.diff(ids) <= 0):
            raise ValueError("source indices must increase; explicitly unwrap or split resets")
        clock = _timebase(t, ids, declared)
        rate = clock["rate_hz"]
        if config.highpass_hz >= rate / 2:
            raise ValueError("high-pass cutoff must be below waveform Nyquist")
        cutoff = 0.4 * min(rate, config.output_rate_hz) if config.lowpass_hz is None else config.lowpass_hz
        if cutoff == 0:
            if config.output_rate_hz < rate * (1 - 1e-9):
                raise ValueError("downsampling requires anti-alias low-pass; bypass refused")
            kernel = np.ones(1)
        else:
            if not 0 < cutoff < min(rate, config.output_rate_hz) / 2:
                raise ValueError("low-pass cutoff must be below source and output Nyquist")
            if config.highpass_hz >= cutoff:
                raise ValueError("high-pass cutoff must be below low-pass cutoff")
            kernel = design_lowpass(rate, cutoff, config.fir_taps)
        half = (len(kernel) - 1) // 2
        padding_s = half / rate
        response = filter_response(kernel, rate, highpass_hz=config.highpass_hz, points=257)
        rejection = anti_alias_rejection(kernel, rate, config.output_rate_hz)
        if rejection["required"] and rejection["conservative_rejection_db"] < config.anti_alias_min_db:
            raise ValueError("configured FIR has insufficient anti-alias rejection; increase fir_taps or lower lowpass_hz")
        count = _grid_count(float(t[0]), float(t[-1]), config.output_rate_hz)
        if float(t[-1] - t[0]) > 7200 or count > 192000 * 7200 + 1:
            raise ValueError("DSP epoch exceeds two hours of output; select an interval")
        total_output += count
        invalid += int(np.count_nonzero(~ok))
        raw_gaps += int(np.sum(np.diff(ids) - 1)) if source_indices is not None else 0
        keep = np.flatnonzero(ok)
        runs = []
        if len(keep):
            kt, kx, ki = t[keep], x[keep], ids[keep]
            di, dt = np.diff(ki), np.diff(kt)
            # Processing segmentation only, not a hardware clock tolerance.
            timing_bad = np.abs(dt - di / rate) > 0.25 / rate
            timestamp_breaks += int(np.count_nonzero(timing_bad))
            can_fill = (di > 1) & (di <= config.interpolate_gap_samples + 1) & ~timing_bad & (source_indices is not None)
            split = timing_bad | ((di != 1) & ~can_fill)
            run_bounds = np.r_[0, np.flatnonzero(split) + 1, len(keep)]
            for a, b in zip(run_bounds[:-1], run_bounds[1:]):
                rt, rx = kt[a:b], kx[a:b]
                if len(rt) < 2:
                    short += 1
                    continue
                n = _grid_count(float(rt[0]), float(rt[-1]), rate)
                regularized_total += n
                if regularized_total > config.max_input_samples:
                    raise ValueError("regularization expansion exceeds bounded processing envelope")
                if n < len(kernel):
                    short += 1
                    continue
                grid = rt[0] + np.arange(n, dtype=np.float64) / rate
                regular = np.interp(grid, rt, rx)
                processed = _highpass(regular, rate, config.highpass_hz)
                filtered = np.convolve(processed, kernel, mode="valid") * config.gain
                centered = grid[half:len(grid) - half] if half else grid
                if not np.all(np.isfinite(filtered)):
                    raise ValueError("DSP numerical overflow; reduce magnitude/gain")
                influence = []
                for gap in np.flatnonzero(di[a:b - 1] > 1) + a:
                    fills += int(di[gap] - 1)
                    influence.append((float(kt[gap] - padding_s), float(kt[gap + 1] + padding_s)))
                runs.append(_Run(centered, filtered, tuple(influence)))
        epochs.append(_Epoch(segment, float(t[0]), float(t[-1]), count, runs))
        epoch_reports.append(dict(segment_id=segment, input_samples=len(t), output_samples=count,
            clock=clock, lowpass_hz=cutoff, fir_taps=len(kernel), digital_response=response,
            anti_alias_rejection=rejection,
            fir_lookahead_s=padding_s, linear_interpolation_lookahead_s=1 / rate,
            highpass_initialization="first valid value initializes bias independently in each run",
            highpass_approximate_5_time_constants_s=0 if not config.highpass_hz else 5 / (2 * math.pi * config.highpass_hz),
            supported_processing_runs=len(runs)))
    rails = None
    if metadata.get("units") in ("counts", "pcm16"):
        rails = {str(axis): int(np.count_nonzero(valid & ((data[:, j] <= -32768) | (data[:, j] >= 32767)))) for j, axis in enumerate(axes)}
    diagnostics = dict(schema="contactmic.cm010.dsp.v1", algorithm_version=ALGORITHM_VERSION,
        source_kind=metadata.get("source_kind", "unspecified"),
        input_signal_kind=metadata.get("signal_kind", "unspecified"), units=metadata.get("units", "unspecified"),
        physical_profile=metadata.get("physical_profile", "unspecified"),
        physical_source_rate_hz=metadata.get("measured_rate_hz"), input_waveform_declared_rate_hz=declared,
        derived_output_rate_hz=config.output_rate_hz, timebase=metadata.get("timebase", "unspecified"),
        timebase_drift_is_physical_measurement=False,
        drift_interpretation="index/timestamp consistency only; reconstructed, USB and synthetic clocks do not measure physical sensor drift",
        config=asdict(config), axis_processing=axis_detail, input_samples=len(times), output_samples=total_output,
        raw_index_gap_intervals=raw_gaps if source_indices is not None else None,
        invalid_input_samples=invalid, timestamp_processing_breaks=timestamp_breaks,
        listening_interpolated_missing_intervals=fills, short_runs_without_full_filter_support=short,
        raw_rail_observations_by_axis=rails, all_output_is_derived=True,
        output_signal_kind="derived_signal", output_index_domain="derived_output",
        output_units=metadata.get("units", "unspecified"),
        interpolated_mask_meaning="output influenced by explicit short-gap listening interpolation; never recovered measurement",
        invalid_output_policy="NaN and false valid_mask; PCM conversion must explicitly count silence",
        filter_boundary_policy="trim incomplete FIR support; no invented sensor zero-padding",
        physical_latency_s=None, physical_bandwidth_hz=None, epochs=epoch_reports,
        limits=["Raw arrays remain unchanged; all processed values are derived.",
                "Digital low-pass cannot remove aliases already present in acquired samples.",
                "Irregular timestamps are explicitly interpolated to a derived uniform grid before filtering.",
                "Linear interpolation has baseband droop and residual images; 48 kHz is only output cadence.",
                "Filter lookahead/settling is algorithmic, not measured device-to-host latency.",
                "No absolute acceleration, acoustic SPL, sensitivity or diagnostic condition claim is made."])
    return SignalPlan(epochs, config, diagnostics)

def process_signal(times_s, values, *, source_indices=None, valid_mask=None,
                   segment_ids=None, axes=("z",), metadata=None, config=None):
    """Materialize a bounded selection; prepare_signal streams larger outputs."""
    np = _numpy()
    plan = prepare_signal(times_s, values, source_indices=source_indices, valid_mask=valid_mask,
                          segment_ids=segment_ids, axes=axes, metadata=metadata, config=config)
    if plan.diagnostics["output_samples"] > plan.config.max_output_samples:
        raise ValueError("derived output exceeds materialization bound; select an interval or use prepare_signal.iter_blocks")
    blocks = list(plan.iter_blocks())
    return DSPResult(*(np.concatenate([getattr(b, name) for b in blocks]) for name in
                       ("times_s", "values", "valid_mask", "interpolated_mask", "segment_ids")), plan.diagnostics)

def to_pcm16(values, valid_mask, *, full_scale):
    """Explicit listening normalization with counted silence and clipping.

    Native counts/PCM16 use 32768. Calibrated data require the caller to choose
    a full-scale acceleration in the same units. No implicit calibration.
    """
    np = _numpy()
    scale = _finite(full_scale, "PCM full scale", minimum=1e-15, maximum=1e15)
    x, valid = np.asarray(values, dtype=np.float64), np.asarray(valid_mask)
    if x.ndim != 1 or valid.shape != x.shape or valid.dtype.kind != "b":
        raise ValueError("PCM values/mask must match as one-dimensional arrays")
    if np.any(valid & ~np.isfinite(x)):
        raise ValueError("nonfinite valid PCM input")
    normalized = np.where(valid, x / scale, 0.0)
    clipping = valid & ((normalized < -1) | (normalized > 32767 / 32768))
    pcm = np.rint(np.clip(normalized, -1.0, 32767 / 32768) * 32768).astype("<i2")
    return pcm, dict(all_audio_is_derived=True, full_scale_in_input_units=scale,
                     invalid_output_silence_samples=int(np.count_nonzero(~valid)),
                     clipped_output_samples=int(np.count_nonzero(clipping)),
                     pcm_samples=len(pcm), physical_samples_recovered=0)
