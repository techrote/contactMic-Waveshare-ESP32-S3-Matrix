# CM-010: acquisition feasibility and honest derived DSP

## Disposition

CONTACTMIC VIBROACOUSTIC-SIGNAL-INTELLIGENCE-001 / #18 is an experimental
laboratory extension based on CM-009 donor
48fce078529644882e2a0da77f062cc542ac6aa0. The accepted sensor driver,
acquisition policy, USB-only INT2 gate, BLE defaults, source-loss denominators,
firmware dependencies and physical gates are unchanged.

**MEDIUM remains acquisition-timing-blocked. USB and BLE physical acceptance
remain HOLD.** The added host tools are useful with explicitly synthetic
fixtures and provenance-bearing recordings. A successful host test, continuous
48 kHz WAV or synthetic ten-minute timeline is not a physical source result.

The original review, authority and operator procedure remain:

- [CM-009 acquisition review](CM-009-ACQUISITION-REVIEW.md).
- [CM-009 cloud handoff](CM-009-CLOUD-HANDOFF.md).
- [Committed historical physical report](../evidence/cm009/2026-10-16-qualification.md).
- [Hardware contract](rag/02-HARDWARE-CONTRACT.md) and
  [sampling contract](rag/03-SAMPLING-CONTRACT.md).

The cited historical source/ELF identities are reports, not accessible raw
recordings. No ignored workstation bundle, historical physical ELF or board was
accessed in this mission.

## Source-backed feasibility result

The QST QMI8658C Rev A text was rechecked against sections 6.3, 13.2.3,
13.3 and 16.3. Direct URL opening initially failed; indexed primary PDF text
was then retrieved. No new visual verification of electrical waveforms is
claimed. The source remains [QST document 13-52-27 Rev A](https://www.qstcorp.com/upload/pdf/202210/13-52-27%20QMI8658C%20Datasheet%20Rev%20A%20(1).pdf).

For non-SyncSample reads the complete transaction must fit DRDY high.
SyncSample requires the documented setup and STATUSINT locking procedure;
with gyro enabled, the terminal byte is GZ_H. Updates arriving while locked
are discarded. The documented MEDIUM lock delay is 2 microseconds when the
lock is not already established. FIFO read mode also discards incoming data.
These mechanisms do not establish retention of every conversion.

The current ESP-IDF adapter already retains its I2C device handles. Its ISR
only records edges and wakes the acquisition task; sensor I/O remains under
one acquisition owner, with bounded transport consumption. Removing software
overhead cannot reduce the wire-only time below the admitted bus ceiling.
No source-backed correction was found that defeats those constraints.

The new installed module contactmic.timing_model extends the existing
contactmic.usb_acquisition_audit; it does not replace that audit or evaluator.

| Sequence | SCL periods | Wire-only floor at 400 kHz | Interpretation |
| --- | ---: | ---: | --- |
| Selected two-byte axis | 45 | 112.5 us | Already exceeds reported MEDIUM 100–106 us high pulse |
| Hypothetical sparse status + axis + GZ_H | 117 | 292.5 us | Optimistic unsupported shortcut, still too slow |
| Status + Z through GZ_H | 135 | 337.5 us | Documented terminal-burst cost |
| Status + Y through GZ_H | 153 | 382.5 us | Documented terminal-burst cost |
| Status + X through GZ_H | 171 | 427.5 us | Documented terminal-burst cost |
| 128 complete 6DOF FIFO records | 13,851 | 34,627.5 us | Incoming conversions discarded during read mode |

At the historical reported 3569.987 Hz reference, one MEDIUM interval is
approximately 280.113 us. Even the 117-clock hypothetical shortcut has a
3418.803-read/s wire-only capacity: at least 4.23485% of independent source
updates remain unserved over a long interval, before software overhead or
lock delay. The unchanged threshold is 0.01%.

The FIFO model deliberately distinguishes one 128-record batch from one
source sample. Its best-phase wire-only drain spans at least 123 additional
source updates; those are not concurrently stored. A full batch of 128
retained records plus those 123 discarded updates already has a 123/251
read-mode loss fraction, before other overhead. A fictitious one-sample-per-
batch denominator would misstate this result and is rejected by regression.

Run without devices:

    python -I -m contactmic.timing_model
    python -I -m contactmic.timing_model --schedule-us 4 --driver-us 12 --bus-overhead-us 3 --check-us 2

The output names all overhead assumptions. Zero overhead is an optimistic
lower bound, not a measurement. The fixed-duration calculation generously
allows one additional boundary completion. The synthetic scheduling model
separately accounts successful reads, coalesced pending edges, pre/post-window
failures and injected I2C errors against an independent conversion clock.
It cannot establish that every physical interrupt was observed.

## What would change the acquisition decision

A useful next vendor answer must apply to C silicon reporting revision 0x7C,
the actual 6DOF source policy and at most 400 kHz I2C. It must specify a
coherent acquisition sequence, latch/update boundaries and exact accounting
for all discarded conversions. A documented STOP-retained/current-address
sequence or applicable erratum could be investigated only after its semantics
are established. A same-named accel-only rate is not the existing MEDIUM
policy; FIFO and timestamps cannot silently redefine the denominator.

No new firmware rate profile is introduced here. Existing SAFE remains
available with its own unqualified status; its reported 32/9136 misses do not
certify MEDIUM. The host laboratory provides value without manufacturing a
second firmware profile whose practical validity could not be established.

After a supported correction exists, preserve the prior failed attempts,
build from an exact clean source, retain actual ELF/bin/config/tool hashes,
confirm the runtime identity, establish a credible fixed-MEDIUM short
preflight and apply both the existing evaluator and acquisition audit.
Only then proceed to the unchanged 600-second physical gate and affected
lifecycle/contact/native-recorder/axis/range tests. This document does not
authorize flashing, stimuli, physical operation or a new sustained attempt.

## Derived signal pipeline and interfaces

The optional NumPy laboratory path lives in contactmic.lab_dsp. The legacy
BLE/device DSP is unchanged. The new array API accepts the common Recording
fields: times_s, values, source_indices, valid_mask, segment_ids, axes and
metadata. It does not import the storage implementation.

    plan = prepare_signal(
        recording.times_s, recording.values,
        source_indices=recording.source_indices,
        valid_mask=recording.valid_mask,
        segment_ids=recording.segment_ids,
        axes=recording.axes, metadata=recording.metadata,
        config=DSPConfig(axis="z", highpass_hz=20, output_rate_hz=48000),
    )
    for block in plan.iter_blocks(block_size=32768):
        pcm, accounting = to_pcm16(block.values, block.valid_mask, full_scale=32768)

Axis selection only uses recorded channels. Mean and explicit weighted
projection are linear combinations of simultaneous channels. Euclidean
magnitude is explicitly nonlinear and can introduce spectral components;
it is not another physical axis. Calibration remains upstream and explicit.
The DSP preserves input units; PCM normalization is an explicit listening
step. For calibrated acceleration the caller must choose a full scale in
those units, rather than silently using an accelerometer sensitivity.

Processing performs timestamp/index validation, separate clock epochs,
explicit interpolation onto a derived uniform grid, a first-order high-pass,
a unit-DC-gain Blackman-windowed sinc FIR, then bounded linear output
interpolation. The measured timestamp/index slope determines processing
cadence. A declared rate remains a comparison reference. Synthetic,
index-reconstructed and USB-output clocks do not measure physical sensor
drift.

USB derived PCM is processed using its output clock. The physical source
rate remains separate metadata. Neither a 48 kHz output count nor a
continuous audio mask becomes a source-loss denominator.

## Gaps, resets and listening accounting

Missing source indices and explicit invalid rows have separate counters.
Default processing splits at them. It never joins two clock-reset segments,
manufactures valid raw rows or changes the recording. Complete FIR support
is required; unsupported filter edges remain NaN with a false output mask.
There is no zero-padding represented as acquired data.

Optional listening interpolation is limited to 0–32 missing source samples,
with default zero. Its mask includes the filter footprint influenced by the
fill. The original gap count remains unchanged. The PCM writer explicitly
counts invalid-output silence and clipping; physical_samples_recovered is
always zero. Ordinary rate conversion is derived even where that special
short-gap mask is false.

Clock-counter unwrapping is explicit within declared segments. Duplicate
ticks, regressions and ambiguous forward gaps of half a counter modulus or
more are rejected. A reset requires a new epoch. The helper makes no claim
about what the QMI counter counts during locking.

The common writer must preserve separate epochs and avoid silently joining
incompatible recording sessions. Listening exports are derived_audio with
PCM units and an output index domain, never raw acceleration recordings.

## Filter response, alias limits and algorithmic latency

The default FIR cutoff is 0.4 times the lesser processing/output rate.
The response report includes the exact FIR/high-pass amplitude response,
linear interpolation's ideal baseband sinc-squared envelope, a sampled
minus-1-dB digital baseband interval, FIR lookahead and high-pass settling.
Those properties describe this algorithm under its uniform-grid assumptions.
They are not sensitivity, physical bandwidth, acoustic SPL, contact
response or end-to-end latency measurements.

A cutoff below output Nyquist alone is insufficient. Every downsampled
configuration must meet an explicit FIR-only rejection target, default
40 dB. The check includes the exact stopband boundary, FFT grid endpoints
and a conservative inter-grid derivative bound. For centered coefficients,

    L = sum(abs((k - center) * h[k]))
    continuous_amplitude_upper_bound = sampled_max + L*pi/Nfft + numerical_margin

This bounds the FIR response between grid points. The receipt exposes
amplitude and dB bounds before any interpretation of listening gain.
Irregular-time gridding occurs before this FIR and remains a derived
approximation. Input analog aliases cannot be removed by later processing.

The 2000-to-250 Hz example makes the trade-off concrete. At a 100 Hz cutoff,
129 taps give only about 28.37 dB sampled rejection at output Nyquist and
are refused at the default 40 dB target. 257 taps have about 75.30 dB sampled
rejection, with the deliberately conservative continuous bound about
58.36 dB. Even lengths 128 and 256 are parameter-invalid: the current FIR
contract requires odd lengths. These values were independently checked by
direct DTFT arithmetic; exact Python/host results belong to the qualification
receipt for the published candidate.

At the synthetic/reference rate 895.703 Hz, the default 129-tap FIR needs
about 71.452 ms of lookahead, plus at most one source sample (1.116 ms) for
linear interpolation. The 20 Hz high-pass has about 39.789 ms for five
time constants. Its phase delay varies by frequency. An offline centered
FIR aligns timestamps by consuming future support; it does not make
physical latency zero. With the ideal interpolation-envelope convention,
the sampled default minus-1-dB interval was about 42.0–160.9 Hz. This is a
digital processing trade-off, not a certified sensor bandwidth.

Long listening output is emitted in bounded blocks. Source preparation is
bounded by max_input_samples (default two million); materializing output
is limited separately to five million samples. A larger source selection
requires subdivision. The streaming path can represent a long output
without retaining its entire PCM array, and never allocates proportional
to an arbitrary missing-index gap.

## Numerical verification and retained attempts

Run from an installed non-editable host environment:

    python -I -m unittest discover -s host/tests -p test_lab_dsp.py -v
    python -I -m unittest discover -s host/tests -p test_timing_model.py -v
    python -I tools/verify_host_install.py --source host

The tests use rational arithmetic, independent complex sums, closed-form
high-pass/interpolation response, known impulses/tones/chirps, a deliberately
aliased source pair, drift/jitter, gaps, resets, saturation and resource
bounds. A synthetic 600-second source exercises bounded output iteration;
it is not a physical capture or a substitute for the MEDIUM gate.

Local executable checkpoint a0cdb9662987b40aa7bb0c39ff3e064b48b84506 passed
16 DSP tests and seven timing tests under Python 3.12.16 / NumPy 2.3.5,
with verified non-editable installed source hashes. Two earlier alias
fixture comparisons failed at approximately 2.36e-12 and 2.17e-12 because
the independently evaluated sine arguments carried floating reduction
error; the explicit oracle tolerance became 4e-12, without changing the
algorithm or any physical threshold.

Subsequent review found and corrected the FIFO batch/sample reporting
mistake and inadequate anti-alias sufficiency check. Their new tests,
the independent high-pass/sweep checks and the long blockwise fixture
were added after the local executor became unavailable. At the time of
this documentation checkpoint those revisions require normal exact-head
Ubuntu/Windows CI; the earlier 23-test pass must not be applied to them
by inference. The parent evidence receipt records the actual later
outcome and exact source identity. No new physical evidence is claimed.

The executor subsequently returned. Installed, isolated verification of
`60d781711c5b036b50034df71439228b2dbb815e` passed **22 DSP tests and eight
timing tests** under Python 3.12.16 / NumPy 2.3.5, with a clean source tree
and matching installed module hashes. This includes the corrected FIFO
batch denominator, anti-alias rejection bound, two-hour duration cap and
USB/generic/synthetic derived-audio clock separation. The small
[qualification receipt](evidence/CM-010-ACQUISITION-DSP-2026-12-08.json)
retains exact source hashes, complete logs for this run, numerical results
and earlier-attempt qualifications. The 600-second synthetic block test
does not exercise a physical sensor, USB link or the MEDIUM acceptance
gate. Integrated Ubuntu/Windows CI remains a separate exact-head result.
