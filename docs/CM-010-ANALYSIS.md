# CM-010 scientific analysis and reproducible fixtures

Disposition: **experimental software / physical acquisition and audio acceptance
HOLD**. This module adds an offline measurement laboratory. It changes no sensor
register, BLE byte, source-loss denominator, acquisition profile or USB default.
The unchanged MEDIUM feasibility result remains in
[CM-009-ACQUISITION-REVIEW.md](CM-009-ACQUISITION-REVIEW.md).

## An executable recording-to-analysis workflow

Install the host's optional `lab` extra. NumPy is optional and imported only when
analysis is requested; importing the base host package does not need it. No
analysis function opens Bluetooth, USB, serial or audio devices. A fixture must
be explicitly requested and is never substituted for a missing physical source.

```python
import json
from contactmic.lab_fixtures import make_fixture
from contactmic.lab_session import save_recording, load_recording
from contactmic.lab_analysis import AnalysisConfig, analyze_recording, compare_analyses

# A new filename is required. The session retains indexes, invalid rows,
# timestamps, source type, generator truth, configuration and byte hashes.
save_recording("synthetic-gaps.cmlab", make_fixture("gaps"))
recording = load_recording("synthetic-gaps.cmlab")
report = analyze_recording(recording, AnalysisConfig(nperseg=512))
with open("synthetic-gaps-analysis.json", "x", encoding="utf-8") as output:
    json.dump(report, output, indent=2, allow_nan=False)
```

Real recordings use the same `Recording` adapter after strict capture/import
validation. The original attachment bytes and immutable `.cmlab` session remain
the authority. Analysis reports are derived products, identified by
`cm010.analysis.4`, their complete configuration and the export's source hashes.
An analysis report does not replace the raw recording or the physical evidence
runner. Keep failed physical attempts and use distinct output names.

The array API is `analyze_samples(times_s, values, source_indices=...,
valid_mask=..., segment_ids=..., axes=..., metadata=..., config=...)`. Values are
N by C, or one-dimensional for one axis. Simultaneous rows are required for
cross-axis correlation. The stock firmware still transports one selected axis;
sequential X/Y/Z recordings cannot be reinterpreted as simultaneous channels.

## Source identity, timing and units

The result separates `source.source_rate_hz`, `source.nominal_source_rate_hz`,
`source.audio_rate_hz` and `timing.analysis_rate_hz`. The last is the reciprocal
of the median positive adjacent timestamp interval on contiguous valid rows.
It is an analysis grid derived from the supplied timebase. Its existence does
not independently establish the physical DRDY rate.

| Input or requested view | Displayed units and meaning |
| --- | --- |
| Original acceleration counts, default | `counts`; original signed sensor amplitudes |
| Explicit `unit_mode="nominal_g"` | `nominal g`; `counts * range_g / 32768`, uncalibrated |
| Explicit `unit_mode="calibrated"` | `g` or `m/s^2`; operator-supplied per-axis coefficients and basis |
| Native USB PCM | `pcm16`; previously processed/resampled audio, never raw acceleration |
| Synthetic fixture | `counts`, prominently identified as synthetic in metadata/report/UI |

Calibrated conversion requires original `acceleration_counts`, units `counts`,
and a calibration entry for every axis. Each entry has `scale`, `offset`, `units`
and nonempty `basis`; the calculation is `(counts - offset) * scale`. The basis
is retained, not independently certified. All channels must have the same output
units. No values are inferred from a board name, nominal ODR or amplitude in a
WAV. USB PCM is refused as calibration input because its DSP/gain/resampling
history does not preserve the required raw-count interpretation.

Example of explicitly declared coefficients, **not an actual calibration**:

```json
{"z":{"scale":0.002,"offset":10,"units":"m/s^2",
      "basis":"synthetic coefficient oracle; no physical calibration"}}
```

Statistics and exports never claim acoustic SPL, absolute pickup sensitivity,
flat contact response or certified sensor bandwidth. The same mount, axis,
range, processing and excitation must be controlled before interpreting a
between-recording amplitude change physically. A repeatable low-frequency
fixture is relative excitation; it is not a sensitivity/response calibration.

### Missing intervals and clock boundaries

An index jump preserves its exact missing-index count; an invalid mask excludes
the indicated row; a timestamp or index regression splits a segment. Explicit
generation changes also split it. No spectral window, event comparison or
waveform bin crosses these boundaries. No zero/held/interpolated measurements
are inserted. `interpolated_measurements` is always zero.

`missing_index_intervals` counts only visible internal gaps in the selected
recording. Missing leading/trailing intervals, missed physical edges, and any
loss upstream of the available metadata may be unknown. It is not a replacement
for CM-009's matched-source-counter denominator. Full unsigned 64-bit indexes
are compared exactly, including values above 2^63; a reset is not a gigantic gap.

For derived PCM, the index domain is explicitly `output_frame` and
`source_missing_intervals` is **null**, even if every output frame is present.
Source losses need the original CDC telemetry and acquisition audit. For
`index_reconstructed` timebases, the report says that per-conversion jitter is
unknown: an exactly uniform reconstructed grid does not prove an exactly uniform
physical clock.

If indexes are unavailable, intervals above 1.5 times the median positive step
split an observable time hole. The exact missing-source count remains unknown.
Shorter irregular intervals remain visible to the spectral timing check below.

## Time-domain measurements

Per-axis statistics include valid count, mean, RMS, AC RMS after mean removal,
absolute peak, peak-to-peak, median, 5th/95th percentiles, crest factor, kurtosis,
and `1.4826022185 * median(abs(x - median(x)))`. That last statistic is a
Gaussian-scaled MAD estimator; it is not an asserted noise distribution or a
diagnostic threshold. Every valid observed sample carries equal weight. Missing
time carries no invented amplitude and irregularly sampled statistics are
sample-weighted, not automatically time-weighted.

Signed-16 rail observations count values at or beyond -32768/32767 in native
count/PCM inputs. Rail observations indicate possible saturation; values away
from those rails cannot establish that upstream analog clipping was absent.

Waveform output uses bounded min/max/RMS bins with original start/end times,
sample counts and segment IDs. It is a display summary, not a decimated
measurement stream. RMS envelopes use non-overlapping blocks, nominally 20 ms,
after subtracting each contiguous segment's median. Invalid/gapped regions are
excluded. Display reduction counts omitted bins explicitly.

Exploratory transient markers use envelope levels above the largest of
`median + 6*MAD`, `3*median`, and a small numerical floor. Adjacent marked blocks
join only within one contiguous segment. The report retains the threshold,
method, peak time and any omitted markers. These markers are analysis aids;
they are not a validated tap detector or physical alert policy.

## FFT, PSD, spectrogram and frequency uncertainty

Default analysis uses 512-sample periodic Hann windows, 50% overlap and constant
mean detrending. A rectangular window and no detrending are explicit choices.
Windows retain the original sample sequence, with no compacted gap, interpolation
or zero padding. For the chosen analysis rate `fs`, every adjacent interval in
each window must satisfy `abs(dt*fs - 1) <= jitter_tolerance`; the default
numerical tolerance is 1%. Rejected windows are counted. This tolerance is an
approximation policy for spectral analysis, **not a physical timing acceptance
limit**. Inspect actual jitter, reconstructed-time caveats and usable windows.
Substantial irregularity returns `irregular_timing` and no fabricated FFT.

For a window `w`, unnormalised real DFT `X`, and one-sided multiplier `c`:

```text
PSD[k] = c[k] * abs(X[k])^2 / (fs * sum(w^2))
peak_amplitude[k] = c[k] * abs(X[k]) / sum(w)
bin_spacing = fs/N
ENBW = fs * sum(w^2) / sum(w)^2
```

`c` is two at ordinary positive frequencies, one at DC, and one at Nyquist only
for even N. For odd N the last positive bin is doubled. PSD is the mean of all
admitted window periodograms, with units `input_units^2/Hz`. Integrated power is
the sum of PSD bins times bin spacing; for rectangular windows it agrees with
the appropriate time-domain mean-square by Parseval. Hann windows report
window-weighted power rather than promising equality to every transient's
unweighted RMS. Coherent-gain peak amplitude is exact for a bin-centred tone;
the stored multi-window quantity is the RMS across window peak amplitudes. It
is not a broadband-noise amplitude or an off-bin correction.

The final positive FFT bin is included in peak picking and marked `spectral_edge`.
Even-length Nyquist bins are distinguished from odd-length final bins; their
one-sided scaling remains different. Endpoint peaks retain sampling/alias ambiguity.

The spectrogram contains admitted window centres, PSD columns, frequencies and
segment IDs. Display column thinning is reported separately from the PSD
estimator. By default the PSD uses all available windows; if the explicit work
limit is reached it uses a deterministic subset and reports the stride and
number skipped. Discrete peak bins retain bin spacing. No unvalidated sub-bin
frequency precision is invented. The physical timebase/calibration may impose
additional uncertainty beyond bin spacing.

`harmonic_inspection(spectrum, fundamental_hz)` samples user-selected harmonics
and reports actual bin error. A strong peak is not proof of a structural
resonance: excitation, coupling, mounting and transfer-function evidence are
needed. The result explicitly keeps `resonance_confirmed=false`.

For genuinely irregular timestamps, `irregular_spectrum(times, values,
frequencies)` explicitly fits a constant, cosine and sine at each requested
frequency using actual times. It reports amplitude, residual variance reduction
and conditioning. Ill-conditioned fits abstain. It is **not PSD** and does not
invent a unique Nyquist frequency or remove sampling-window aliases. Reset
timelines must first be selected into a single clock generation.

The scaling follows the definitions in the primary
[SciPy Welch documentation](https://docs.scipy.org/doc/scipy/reference/generated/scipy.signal.welch.html),
[SciPy spectral-analysis guide](https://docs.scipy.org/doc/scipy/tutorial/signal.html#spectral-analysis),
and [NumPy real-DFT documentation](https://numpy.org/doc/stable/reference/generated/numpy.fft.rfft.html).
The implementation uses NumPy's FFT; SciPy is an independent optional oracle,
not a runtime dependency of the laboratory.

## Comparison, repeated events and abstaining signatures

`compare_analyses(left, right)` presents AC-RMS ratios/dB changes only when the
declared signal type, units, calibration basis and range match. It reports peak
frequency shifts separately. Spectral cosine comparison requires identical
frequency grids; no hidden interpolation of measurements is performed.

`compare_events(times, values, markers_s, before_s=..., after_s=...)` aligns each
marker to the nearest actually observed sample. Alignment error is retained.
Windows spanning a gap, invalid sample or generation boundary are rejected;
substantially irregular windows are rejected. Accepted mean-centred waveforms,
their average and normalized pairwise correlations are returned. No resampling
is used to make events seem more alike. Zero-variation pairs have null
correlation, not fabricated perfect agreement.

Cross-axis correlation uses only simultaneous valid rows, subtracting a separate
mean within every contiguous segment before pooling covariance and energies.
This prevents reset/gap-dependent static offsets from manufacturing vibration
correlation. Constant segments contribute no variation; a zero-variation pair
returns null. `mean_rule`, `continuous_segments` and contributing paired sample
count make the statistic explicit. Sequential single-axis captures require
controlled repeated experiments and remain distinct recordings. The synthetic three-axis fixture is labelled as such.

Signature output always retains `label="unknown"` and
`diagnostic_claim=false`. It can show interpretable *shape hints*: narrowband /
periodic-like, impulsive / tap-like, or broadband / scrape-or-noise-like. It
abstains on insufficient contiguous data, clipping, discontinuities or no
variation. No archived physically labelled training set or condition-monitoring
validation was available. The hints cannot identify a machine fault, contact
material or real tap/scrape class reliably.

## Fixed synthetic fixture programme

`make_fixture(name, duration_s=8, rate_hz=1024, seed=17)` creates only a requested
fixture. Its deliberately non-hardware default 1024 Hz avoids conflating test
sample rate with SAFE/MEDIUM/HIGH. Every manifest includes generator version,
NumPy version, seed, expected truths, row count and SHA-256 identities of the
generated little-endian int16 values and float64 timestamp bytes.

| Fixture | Ground truth or fault being exercised |
| --- | --- |
| `tones` | Known 64 Hz primary amplitude, DC offsets, correlated axes and a second Z tone |
| `impulses` | Three explicit single-sample impulses and exact event markers |
| `chirp` | Known linear phase/frequency sweep |
| `machinery` | Synthetic 32/64/96 Hz mixture with seeded noise; no machine-condition label |
| `taps` | Explicit exponentially decaying synthetic oscillations and event times |
| `scrape` | Seeded amplitude-modulated broadband noise; real scrape identity unvalidated |
| `gaps` | Seventeen removed source intervals plus five invalid rows at default length |
| `drift` | Actual synthetic clock 0.5% faster than declared nominal |
| `clipping` | Input exceeds int16 rails; preserved saturated values |
| `reset` | New clock/index segment halfway through the session |
| `irregular` | Deterministic timestamp jitter that invalidates uniform FFT windows |
| `alias` | A sampled high-frequency sinusoid indistinguishable from its alias |

The alias fixture is a negative control: filtering after sampling cannot recover
an already-aliased physical signal. Digital listening anti-alias rejection is a
separate DSP result and cannot certify the sensor's analog response.

## Reproducible checks and bounded work

The host tests include independent direct complex DFT sums, closed-form tone
amplitude/energy, odd/even endpoint normalization, impulse Parseval, Hann gain
and ENBW, gaps, jitter, drift, resets, full-u64 indexes, units, calibration,
USB-source distinction, repeated-event exclusion and malformed/resource limits.
They run with the installed host package and require no hardware. Base installs
without NumPy skip only the optional laboratory analysis tests.

For an additional independent oracle, install the optional reference dependency
`scipy==1.17.0` alongside the laboratory's `numpy==2.3.5`, then run:

```sh
python -I tools/cm010_analysis_reference.py --large
```

This checks twenty explicit Welch combinations against SciPy and one irregular
floating-mean frequency fit. `--large` adds a **synthetic** 600,000-row/600-second
case; it is not the physical 600-second MEDIUM gate. The JSON retains every case,
actual dependency versions and tested source hashes. The observed reconstructed-candidate result is summarized in
`evidence/cm010/analysis-reference-001.json`. Its full per-case stdout was written
before the executor became unavailable; only values actually observed in tool
output are transcribed into that compact summary. Run the tool to obtain a new
complete receipt. Later source revisions need their own tests and receipt
rather than inheriting the earlier SHA.

Default limits are two million loaded rows, twenty thousand contiguous segments,
twenty thousand spectral windows, 1600 waveform/envelope display bins, 240
spectrogram columns (also capped at 262144 frequency/column cells), 1000 transient
markers, and 128 repeated-event markers. Skipped display/analysis work is counted;
overlarge selections and excessive fragmentation fail explicitly. Timestamps
outside +/-1e12 seconds fail before interval or midpoint arithmetic; this numerical
input envelope admits ordinary Unix epochs and recording-relative time. Foreign
epochs must be explicitly rebased with original provenance preserved, rather than
silently repaired. Long files can
be streamed or selected through the recording API. Array analysis is bounded by
the chosen selection, not an unlimited streaming FFT. No test claims constant
physical capture latency from these host limits.

No private raw physical recordings were supplied to this mission. Committed
CM-009 reports are historical reported observations, not replayable physical
waveforms. They remain unmodified, and all hardware gates stay HOLD.

## Subsequent adversarial correction and repeated numerical verification

The `cm010.analysis.2` follow-up includes final-bin/Nyquist peak detection,
explicit finite-timestamp overflow refusal, segment-demeaned cross-axis
correlation and index-reset signature abstention. Six additional regressions
exercise direct-DFT endpoint amplitude, large finite timestamps, ordinary Unix
epochs, false reset-offset correlation, opposite signals across reset biases,
and signature abstention. This correction was first published while the executor
was offline, then verified after it became available: **all 38 installed-package
analysis tests passed** under Python 3.12.16 with NumPy 2.3.5 and isolated imports.
The independently repeated SciPy 1.17.0 comparison passed all 21 cases. Maximum
absolute PSD disagreement was `1.7763568394002505e-15` in the synthetic input's
squared units per Hz. The 600,000-row synthetic case completed in 3.3724 seconds
in this particular shared executor, with a 50 Hz peak error of
`1.6697754290362354e-11` Hz and bounded plot output. This elapsed time is an
observation of that run, not a performance or physical acquisition guarantee.

The complete per-case receipt is `evidence/cm010/analysis-reference-002.json`;
`evidence/cm010/analysis-installed-provenance-002.json` records the actual
noneditable installation and source hashes. The tested analysis module SHA-256
is `285c7c4a53529c4a9124d8f35afa499ce39d68dffc960d32f0ead3533d275d76`,
from source commit `59a40439423c22312501945c500920d507813aff`. These receipts
qualify the local analysis correction only. Parent integration and hosted CI
must still qualify their own exact candidate; hardware remains HOLD. The
original compact receipt 001 is preserved without rewriting its older identity.


## Recording and selection provenance

`analyze_recording` adds a `provenance` object to its numeric result. Loaded
recordings carry the original `.cmlab` byte SHA-256, original path, selected time
interval, completion/interruption status and available source identities. The
SHA-256 must have exactly 64 hexadecimal digits; no hash is invented for an
in-memory fixture. Nested provenance is copied so later user-interface edits
cannot alter a result already computed. The adapter labels a supplied hash as
caller-declared: it does not itself reopen the file or authenticate metadata.
The report exporter must compare this hash with the actual source bytes it
includes. An external or in-memory result without a hash remains explicitly
unbound. This does not establish physical acquisition acceptance.

The `cm010.analysis.3` correction changes this adapter only; all numerical
analysis methods remain unchanged. The independent reference receipt 002
continues to describe the exact prior analysis module hash. The installed
analysis tests for revision 3 additionally check selected/interrupted-file
provenance, detached nested metadata, unbound fixtures, invalid hash refusal and
equality of numerical output with the direct array interface. All **41 tests
passed** in the isolated noneditable Python 3.12.16 installation with NumPy
2.3.5. The complete output and installed source hashes are retained in
`evidence/cm010/analysis-tests-003.log` and
`evidence/cm010/analysis-installed-provenance-003.json`.


## Comparison input identities

The `cm010.analysis.4` follow-up retains detached left/right input descriptors
in `compare_analyses(...)["inputs"]`: analysis schema and version, complete
analysis settings, source basis, and recording provenance with each selection.
Array-only analyses are explicitly unbound and receive no invented file hash.
Numeric comparisons retain their existing unit/basis compatibility checks. The
comparison does not authenticate source data or establish physical acceptance;
the exact referenced source recordings and settings must be retained for replay.

Two focused regressions check distinct recording hashes/selections and FFT
settings, nested-data detachment, and unbound array comparison with a known 2:1
amplitude ratio. The executor became available before publication, and all
**43 installed-package tests passed** with isolated imports in Python 3.12.16
and NumPy 2.3.5. The full output and source hashes are
`evidence/cm010/analysis-tests-004.log` and
`evidence/cm010/analysis-installed-provenance-004.json`. The parent integration
still needs its own exact-source hosted CI. The prior 41-test log and independent
reference receipts remain attributable to their exact older source hashes,
without being re-labelled for this revision.


## Integrated recording, DSP, listening and report reference

Run the complete, hardware-free reference from an installed laboratory package:

```sh
python -I tools/cm010_workflow_reference.py --output cm010-workflow-new-attempt
```

The new directory retains five labelled synthetic raw recordings, analysis and
processing settings, a 48 kHz derived listening WAV with its exact support mask,
and a deterministic report pair containing the original raw recording bytes.
Every case outcome is retained in `receipt.json`, together with the actual
installed module hashes, Python/NumPy versions and an artifact inventory. Existing
output directories are refused. A failed case remains failed while independent
cases continue. No device API is opened, and the reference needs no SciPy.

The first executed integrated workflow passed all five cases with Python 3.12.16
and NumPy 2.3.5. The exact installed integration module hashes are recorded in
`evidence/cm010/workflow-reference-001.json` and
`evidence/cm010/workflow-installed-provenance-001.json`. The tool was run from a
noneditable installation built from a disposable copy of the parent source; its
identity is the recorded module hashes, not an assumed clean Git commit.

| Synthetic experiment | Observed result | Meaning and limit |
| --- | --- | --- |
| 64 Hz tone and axis alternative | X fundamental 8191.9512 counts; Y/X AC RMS 0.4999667 | Integer-rounded fixture truth is 8192 peak counts and 0.5 axis ratio; no physical calibration. |
| High-pass, FIR and twofold interpolation | 7753.6134 output counts; independent transfer prediction differs by 8.19e-12 counts | Closed-form high-pass, independently generated Blackman/sinc FIR and exact twofold interpolation reference; 0.0625 s FIR lookahead is algorithmic only. |
| Impulses | All three known sample times retained; same-rate bypass error zero; integrated-PSD energy error 2.33e-10 counts squared | Direct discrete energy and repeated-event checks; no contact impulse-response certification. |
| Gaps and invalid rows | 17 missing intervals plus 5 invalid rows remain 22 unsupported derived frames | Zero measurement interpolation; derived physical source-loss count stays unknown. |
| Synthetic clock drift | 1029.12 Hz fitted, 5000 ppm relative to nominal 1024 Hz | Timestamp/index consistency only; drift relative to the already declared measured fixture rate is zero. |
| 2 kHz to 250 Hz downsampling | 129 taps refused at 28.256 dB conservative rejection; 257 taps accepted at 58.361 dB | Digital FIR criterion only. A deliberately unfiltered mathematical control aliases the 400 Hz input to 100 Hz at 4000.142 counts; the admitted path leaves 0.06285 counts at that frequency. |

The selected tone's two report exports had identical SHA-256 and passed manifest
verification. The original raw byte identity and selected interval remained
bound to the report. The separate listening WAV had 143954 PCM16 output frames,
including 6000 explicitly counted filter-boundary silence frames, zero clipping,
zero requested gap interpolation and zero recovered physical samples. Its 48 kHz
header is an output cadence; the fixture source is 1024 Hz and physical response
remains unknown.

The first package-install setup attempt failed with ENOSPC before any experiment
case ran. The subsequent disposable-source install and the five-case run passed;
`evidence/cm010/workflow-execution-attempts-001.json` retains both setup outcomes.
These software experiments do not replace the physical MEDIUM, lifecycle,
contact-response or native-device recording gates. Parent hosted CI must rerun
the tool on its own final source identity.
