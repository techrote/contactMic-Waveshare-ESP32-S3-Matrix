"""Executable CM-010 acquisition bounds; never a hardware qualification.

The firmware and CM-009 audit are unchanged.  Arithmetic feasibility is only a
necessary condition and never authorizes undocumented register behavior.
"""
from __future__ import annotations
import argparse
from dataclasses import asdict, dataclass
from fractions import Fraction
import json
import math
from typing import Iterable
from .usb_acquisition_audit import register_read_bits

MAX_I2C_HZ = 400_000
MEDIUM_MISS_LIMIT = Fraction(1, 10_000)
REPORTED_MEDIUM_MILLIHZ = 3_569_987

def _nonnegative(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 1_000_000:
        raise ValueError(f"{name} must be finite and between 0 and 1000000")
    return float(value)

@dataclass(frozen=True)
class Sequence:
    name: str
    read_bytes: tuple[int, ...]
    authority: str
    lock_delay_us: float = 0.0
    discards_incoming: bool = False
    @property
    def scl_periods(self):
        return sum(register_read_bits(n) for n in self.read_bytes)

SEQUENCES = (
    Sequence("selected_axis", (2,), "accepted whole-read DRDY-high policy"),
    Sequence("optimistic_sparse_lock", (1, 2, 1), "hypothetical lower bound; sparse sequence NOT established by vendor", 2, True),
    Sequence("documented_z_through_gz_h", (1, 8), "QST Rev A 13.2.3 terminal burst; setup excluded", 2, True),
    Sequence("documented_y_through_gz_h", (1, 10), "QST Rev A 13.2.3 terminal burst; setup excluded", 2, True),
    Sequence("documented_x_through_gz_h", (1, 12), "QST Rev A 13.2.3 terminal burst; setup excluded", 2, True),
    Sequence("fifo_128_6dof_records", (1536,), "QST Rev A 8.7-8.9; read-mode entry/exit excluded", 0, True),
)

@dataclass(frozen=True)
class Overheads:
    """Assumed costs in microseconds; zero defaults are optimistic."""
    interrupt_and_schedule_us: float = 0.0
    driver_per_transaction_us: float = 0.0
    start_stop_bus_free_per_transaction_us: float = 0.0
    validity_checks_us: float = 0.0
    clock_stretch_per_transaction_us: float = 0.0
    def validate(self):
        for name, value in asdict(self).items():
            _nonnegative(value, name)

def evaluate_budget(*, source_rate_millihz=REPORTED_MEDIUM_MILLIHZ,
                    i2c_hz=MAX_I2C_HZ, overheads=None,
                    reported_drdy_high_us=106.0, duration_s=600):
    """Exact wire floor plus explicit costs; generous +1 completion at boundaries."""
    if type(i2c_hz) is not int or not 0 < i2c_hz <= MAX_I2C_HZ:
        raise ValueError("I2C clock must be positive and at most 400000 Hz")
    if type(source_rate_millihz) is not int or not 0 < source_rate_millihz <= 12_000_000:
        raise ValueError("source_rate_millihz must be positive and at most 12000000")
    if type(duration_s) is not int or not 1 <= duration_s <= 86400:
        raise ValueError("duration_s must be 1..86400 integer seconds")
    overheads = overheads or Overheads()
    overheads.validate()
    if reported_drdy_high_us is not None:
        _nonnegative(reported_drdy_high_us, "reported_drdy_high_us")
    period = Fraction(1_000_000_000, source_rate_millihz)
    conversions = source_rate_millihz * duration_s // 1000
    if conversions <= 0:
        raise ValueError("reference duration contains no source intervals; denominator unavailable")
    rows = []
    for sequence in SEQUENCES:
        wire = Fraction(sequence.scl_periods * 1_000_000, i2c_hz)
        n = len(sequence.read_bytes)
        extra = (overheads.interrupt_and_schedule_us + overheads.validity_checks_us
                 + n * (overheads.driver_per_transaction_us + overheads.start_stop_bus_free_per_transaction_us
                        + overheads.clock_stretch_per_transaction_us))
        service = float(wire) + extra + sequence.lock_delay_us
        capacity = 1_000_000 / service
        maximum_completions = int(duration_s * capacity) + 1
        misses = max(0, conversions - maximum_completions)
        row = dict(name=sequence.name, read_bytes=list(sequence.read_bytes),
                   scl_periods=sequence.scl_periods, wire_only_us=float(wire),
                   wire_only_max_transactions_hz=float(Fraction(i2c_hz, sequence.scl_periods)),
                   wire_only_unserved_fraction=float(max(Fraction(0), 1 - period / wire)),
                   assumed_extra_us=extra, lock_delay_us_if_not_already_locked=sequence.lock_delay_us,
                   service_us_with_assumptions=service, capacity_hz_with_assumptions=capacity,
                   unserved_fraction_floor_with_assumptions=max(0.0, 1 - float(period) / service),
                   fits_source_period_with_assumptions=service <= float(period),
                   sequence_authority=sequence.authority,
                   incoming_data_discarded_in_locked_or_fifo_read_state=sequence.discards_incoming)
        if sequence.name == "fifo_128_6dof_records":
            # A batch drain is not a single-axis sample read. Applying the
            # single-update formula to 128 records would falsely report ~99%
            # loss. Expose the read-mode discard bound for a complete batch.
            for key in ("wire_only_unserved_fraction", "unserved_fraction_floor_with_assumptions",
                        "fits_source_period_with_assumptions", "capacity_hz_with_assumptions"):
                row.pop(key)
            discarded = int(wire / period)
            row.update(minimum_updates_discarded_during_one_wire_only_drain=discarded,
                       record_bytes=12, records_per_drain=128,
                       max_batch_drains_hz_with_assumptions=capacity,
                       full_batch_best_phase_read_mode_loss_fraction=discarded / (128 + discarded))
        else:
            row["finite_window"] = dict(external_source_intervals=conversions,
                                        generous_max_completions=maximum_completions,
                                        minimum_unserved_intervals=misses,
                                        meets_medium_loss_necessary_condition=misses * 10000 <= conversions)
        if sequence.name == "selected_axis" and reported_drdy_high_us is not None:
            row.update(reported_drdy_high_us=reported_drdy_high_us,
                       wire_fits_reported_high_window=float(wire) <= reported_drdy_high_us,
                       assumed_path_fits_reported_high_window=service <= reported_drdy_high_us)
        rows.append(row)
    return dict(schema="contactmic.cm010.timing-budget.v1", physical_accepted=False,
                firmware_changed=False, source_rate_millihz=source_rate_millihz,
                source_rate_basis="caller reference; default is historical operator report",
                source_period_us=float(period), i2c_hz=i2c_hz, duration_s=duration_s,
                overhead_assumptions_us=asdict(overheads), medium_miss_limit_fraction=float(MEDIUM_MISS_LIMIT),
                sequences=rows, limits=[
                    "Feasible arithmetic does not establish coherent reads or hardware acceptance.",
                    "The reported pulse width is approximate historical polling, not an electrical trace.",
                    "Setup, extra polling, transitions and unknown delays are excluded.",
                    "Sparse locking remains hypothetical and unauthorized.",
                    "Independent source intervals never become successful reads or USB frames."])

def simulate_direct_window(*, source_rate_hz, intervals, high_window_us,
                           read_duration_us, schedule_delays_us: Iterable[float] = (0.0,),
                           i2c_error_intervals: Iterable[int] = ()):
    """Synthetic latest-pending-edge service under the complete-read-high rule.

    The independent conversion clock counts every update.  Older coalesced
    pending edges are lost.  Boundary equality is refused.  No electrical timing,
    hidden interrupt or RTOS scheduling behavior is inferred by this model.
    """
    rate = _nonnegative(source_rate_hz, "source_rate_hz")
    if not rate:
        raise ValueError("source_rate_hz must be positive")
    if type(intervals) is not int or not 1 <= intervals <= 2_000_000:
        raise ValueError("intervals must be 1..2000000")
    width = _nonnegative(high_window_us, "high_window_us")
    read_us = _nonnegative(read_duration_us, "read_duration_us")
    if read_us <= 0:
        raise ValueError("read_duration_us must be positive")
    delays = []
    for delay in schedule_delays_us:
        if len(delays) >= 100000:
            raise ValueError("too many schedule-delay assumptions")
        delays.append(_nonnegative(delay, "schedule delay"))
    if not delays:
        raise ValueError("schedule_delays_us must not be empty")
    errors = set()
    for index in i2c_error_intervals:
        if type(index) is not int or not 0 <= index < intervals:
            raise ValueError("I2C fault index outside synthetic run")
        errors.add(index)
    period = 1_000_000 / rate
    if width > period:
        raise ValueError("high window exceeds source period")
    next_index = wake = reads = coalesced = pre_window = post_window = i2c_errors = 0
    free_us = 0.0
    while next_index < intervals:
        start = max(next_index * period, free_us) + delays[wake % len(delays)]
        latest = min(intervals - 1, max(next_index, int(start / period)))
        coalesced += latest - next_index
        edge = latest * period
        wake += 1
        next_index = latest + 1
        if start >= edge + width:
            pre_window += 1
            free_us = start
            continue
        free_us = start + read_us
        if latest in errors:
            i2c_errors += 1
        elif free_us >= edge + width or free_us >= (latest + 1) * period:
            post_window += 1
        else:
            reads += 1
    misses = coalesced + pre_window + post_window + i2c_errors
    assert reads + misses == intervals
    return dict(schema="contactmic.cm010.direct-window-simulation.v1",
                source_type="synthetic scheduling model", physical_accepted=False,
                external_source_intervals=intervals, successful_reads=reads,
                missed_intervals=misses, miss_fraction=misses / intervals,
                coalesced_pending_intervals=coalesced, pre_window_failures=pre_window,
                post_window_failures=post_window, injected_i2c_failures=i2c_errors,
                service_wakes=wake, assumptions=dict(source_rate_hz=rate, high_window_us=width,
                    read_duration_us=read_us, schedule_delays_us=delays),
                limits="Deterministic supplied timing only; no unobserved-edge or physical timing claim.")

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-rate-millihz", type=int, default=REPORTED_MEDIUM_MILLIHZ)
    parser.add_argument("--i2c-hz", type=int, default=MAX_I2C_HZ)
    parser.add_argument("--duration", type=int, default=600)
    parser.add_argument("--schedule-us", type=float, default=0.0)
    parser.add_argument("--driver-us", type=float, default=0.0)
    parser.add_argument("--bus-overhead-us", type=float, default=0.0)
    parser.add_argument("--check-us", type=float, default=0.0)
    args = parser.parse_args(argv)
    try:
        report = evaluate_budget(source_rate_millihz=args.source_rate_millihz, i2c_hz=args.i2c_hz,
                                 duration_s=args.duration,
                                 overheads=Overheads(args.schedule_us, args.driver_us,
                                                     args.bus_overhead_us, args.check_us))
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2, sort_keys=True, allow_nan=False))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
