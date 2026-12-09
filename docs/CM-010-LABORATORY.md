# CM-010 — experimental vibroacoustic laboratory

**Disposition: Draft / HOLD.** This is the CONTACTMIC —
VIBROACOUSTIC-SIGNAL-INTELLIGENCE-001 mission, tracked by
[issue #18](https://github.com/techrote/contactMic-Waveshare-ESP32-S3-Matrix/issues/18).
It integrates the unmerged CM-009 donor at
`48fce078529644882e2a0da77f062cc542ac6aa0`. It does not close CM-007, reopen
CM-008, merge #15/#17, change a firmware default, or authorize physical operation.

## Start with a complete offline experiment

Python 3.11–3.14 is supported by the pinned NumPy 2.3.5 laboratory dependency.
From a fresh checkout, create and activate a virtual environment using the
platform's normal Python instructions, then:

```sh
python -m pip install './host[lab]'
contactmic-lab demo synthetic-tones.cmlab --fixture tones --duration 8
contactmic-lab verify synthetic-tones.cmlab
contactmic-lab analyze synthetic-tones.cmlab --output tones-analysis.json
contactmic-lab listen synthetic-tones.cmlab derived-listening.wav
contactmic-lab export synthetic-tones.cmlab tones-report.zip --start 1 --end 5
contactmic-lab verify-export tones-report.zip
contactmic-lab --open synthetic-tones.cmlab
```

The demo is an explicit synthetic source. An unavailable device never becomes a
demo automatically. The desktop opens a token-protected loopback web application
and does not start scanning, playback, recording or flashing. Keep its console
open; Ctrl+C stops the server. The UI supports waveform selection, FFT/PSD and
spectrogram inspection, markers, event comparison, harmonic inspection,
side-by-side recordings, source/calibration metadata and downloadable reports.
Capture workers run separately from UI requests. Current live capture support
provides status/counters; quantitative plots inspect saved recordings.

For Windows, the scoped CI artifact contains **START-LAB.cmd** and the complete
**ContactMicLab/** directory. Extract both and run START-LAB.cmd; the packaged
evaluator includes Python and NumPy. Keep the runtime directory intact. The
source checkout also provides `setup-contactmic-lab.ps1` and
`launch-contactmic-lab.cmd`. The unsigned evaluator is an experimental build,
not a production installer. Its build receipt states the tested commit/tree,
resolved dependencies, package checks and hardware HOLD status. CI artifacts
are retained for seven days; source recipes remain in the repository.

## Source and measurement semantics

| Input | What is preserved | What it cannot establish |
| --- | --- | --- |
| Explicit synthetic fixture | Fixed seed, fixture truth, raw values, timestamps, indices and masks | Any physical sensor response or acceptance gate |
| BLE raw capture / archived BLE trace | Accepted signed sensor counts, source indices, measured session rate, prepared-session metadata, dequeued packet bytes and rejection diagnostics | Per-sample hardware timestamps, interrupt jitter, or trailing losses after the last received packet without source counters |
| Raw CSV with explicit metadata | All original bytes, units, axes, timestamps, source indices, invalid rows and reset segments | Provenance or calibration beyond the supplied evidence |
| Native CM-009 USB bundle | Original WAV, CDC/host/control logs, manifest and unchanged evaluation/audit results | Original accelerometer samples or positions of physical source gaps within resampled PCM |
| Generic PCM16 WAV | Original WAV and supplied metadata bytes, output frame positions and output rate | Native USB identity, accelerometer calibration or physical source timing |

Generic WAV imports use `derived_pcm/audio_output`. Explicitly synthetic WAVs
retain synthetic status. Only the CM-009 bundle importer can label an import
`usb_pcm/usb_output`. All are `derived_audio`, with canonical `pcm16` units.
WAV frame presence is not evidence of valid physical acquisition. A failed USB
bundle without a validated coherent generation is retained as an evidence-only
session with zero analyzable rows, including its original WAV if present.
Its report can still be exported. A validated window that fails its timing or
other thresholds keeps that failure; importing it cannot upgrade the verdict.

The current physical transport publishes one selected accelerometer axis per
session under the existing 6DOF policy. Three-axis analysis is available for
fixtures and suitably documented imports. Separate physical x/y/z captures are
separate experiments, not simultaneous cross-axis measurements.

The application distinguishes these rates throughout:

- Physical acquisition profile and measured **source rate**, when supported by
  source metadata. BLE index/rate time is reconstructed time, not a measured
  per-sample clock. USB source rate comes from the existing validated evaluator.
- Stored PCM **output rate**, such as 48,000 frames/s for UAC2. It does not
  replace the physical denominator or establish sensor bandwidth.
- Optional host-derived **listening rate**, independently selected in DSP.
  Interpolation and silence are transformations, never recovered measurements.

Absolute sensitivity, acoustic SPL, calibrated mechanical response, machine
fault diagnosis and physical usable bandwidth are not supplied by this change.
Nominal counts-to-g conversion remains explicitly uncalibrated. Per-axis
calibration requires declared coefficients, units and an identifiable basis;
see [analysis metadata](CM-010-ANALYSIS.md). Repeatable taps and low-frequency
fixtures are useful comparisons, not substitutes for calibration.

## Recording contract and recovery

The additive `.cmlab` format is SQLite application ID `0x434D4C42`, user version 1,
schema `contactmic.lab.session.v1`. It never changes BLE v1 or USB wire formats.
One file represents one capture generation. Sample blocks contain at most 4,096
rows: little-endian float64 time in seconds, uint64 source index, uint32 reset
segment, one-byte validity, and one float64 value per declared axis. Binary
layout is `<dQIB` followed by one to three `d` values. Signed integer sensor
counts are exactly representable in these fields.

Times and indices strictly increase within a segment. Explicit segment changes
represent clock resets; source-index jumps represent missing intervals. Invalid
rows remain present with a false mask and finite stored values. No missing
sample is silently inserted. Metadata declares source kind, signal kind, units,
timebase, rates, profile and identity. Acquisition freezes its interpretation
before the first sample. `physical_acceptance` is forced to HOLD.

Each block and original attachment has a SHA-256 identity. Events retain packet
acceptance/rejection, counters and lifecycle observations. Finalization seals
the ordered metadata/content inventory. SQLite FULL synchronization and DELETE
journaling commit sample blocks and counts together. Readers require DELETE journaling (WAL imports are refused), verify and inspect
one database snapshot; selected analysis records the exact source-file hash.
Hashes establish integrity and identity, not authorship or authenticity.

Creating, importing or exporting refuses an existing destination. A disconnect,
invalid packet, changed source, cancellation or interrupted save retains the
attempt with an incomplete status and reason. Loading incomplete evidence
requires `--allow-incomplete`. A stopped capture can be recovered into a new
file with `contactmic-lab recover ORIGINAL.cmlab RECOVERED.cmlab`; original DB
and rollback-journal hashes are checked before and after copying. Recovery
never upgrades the attempt to complete. Stop the original owner first.

Ingress overflow, malformed callbacks and packets discarded at shutdown have
separate diagnostics. Packet drops are not added to source misses as though
they were independent physical events. Only dequeued notifications retain raw
bytes; callback overflow and shutdown discard counts explicitly describe the
unretained boundary. Reconnection requires a fresh recording and generation.

Interactive loads are capped at two million rows, with a shorter selection
required above that bound. Streaming APIs process bounded blocks. Event reads
support ID-based pagination with a 16 MiB aggregate page budget; arbitrary files do not become unbounded lists.
FFT windows cannot cross gaps or resets. Display decimation is separate from
quantitative spectra. Large-file processing remains proportional to the bytes
that must be verified, including retained attachments.

## DSP, analysis and reproducible reports

The host DSP operates on the original time/index/mask contract and produces a
separate derived signal. Available operations include axis selection or declared
linear combinations, bias/DC removal, high-pass and FIR low-pass filtering,
bounded resampling, rate/drift diagnostics, clipping accounting and optional
explicit listening-gap interpolation. Unsupported anti-alias settings are
refused. A finite filter cannot undo aliases already present at the sensor.

Listening export writes PCM16 WAV, a `.wav.json` processing receipt and a
`.wav.mask.jsonl` run-length mask. Invalid output is silence, with invalid and
interpolated frame counts retained. Reset segments require explicit selection;
they are never silently joined. Calibrated units require an explicit listening
full-scale value. Filter/group delay and interpolation decisions are reported
separately from unknown physical sensor, transport and contact latency.

The analysis package provides waveform, RMS/peak/crest/rail statistics,
one-sided FFT/PSD, periodic-window normalization and ENBW, spectrograms,
spectral peaks, envelopes, robust baseline/transient markers, segment-aware
axis correlation, repeated-event comparison and harmonic inspection.
Irregular timing causes FFT abstention unless a suitable uniform segment is
available; explicit-time sinusoid fitting is separately supported. Interpretable
tap/scrape/periodic/resonant hints are heuristic descriptions with unknown or
abstention states, not validated diagnostic classes.

An export contains exact `raw/source.cmlab`, all raw indexed/masked CSV rows,
analysis, selection/configuration, markers, a receipt and SHA-256 inventory.
The analysis selection does not discard raw data from the archive. Bound
analysis must match the original recording hash; externally supplied unbound
analysis is explicitly labelled. Comparison results retain both input hashes,
selections, source bases, configurations and analysis versions. ZIP publication
is atomic and refuses overwrite; a failed export leaves its source untouched.

Useful explicit comparisons include `tones` versus `alias`, clean tones versus
`gaps` or `drift`, x/y/z and linear combinations, `impulses` versus `taps`, and
different FIR lengths or output rates. Use the known fixture manifests as
ground truth. Keep each configuration and each failed attempt. The independent
reference runner is `tools/cm010_analysis_reference.py --large`, using pinned
SciPy 1.17.0 against installed ContactMic code. The source/data hashes and actual
observed errors are in its JSON receipt; it is not a hardware qualification.

## Acquisition feasibility and unchanged gates

The source-backed review remains a no-go for the unchanged MEDIUM policy on the
stock admitted bus. Its optimistic sparse-lock wire sequence requires 117
clocks, or 292.5 microseconds at 400 kHz. The reported MEDIUM interval is
280.113 microseconds. Even zero scheduling, driver and interrupt overhead
therefore implies at least **approximately 4.23%** unserved updates, versus the unchanged
**0.01%** limit. The executable timing model makes overhead assumptions explicit
and uses the external free-running source denominator. Source-rate throttling
or successful-read throughput cannot make this bound pass.

Lock/FIFO conversion-loss semantics, DRDY read-window requirements and the
USB-only INT2 amendment are unchanged. No unproven firmware sequence or new
profile is enabled. Scheduling improvements and independent bounded host
workers improve software behavior but cannot erase a wire-time floor. A vendor
answer must demonstrate coherent selected-axis delivery under the same 6DOF
source policy, quantify every discarded conversion, and fit the documented bus
and timing envelope before a MEDIUM corrective implementation is justified.

See [acquisition/DSP derivation and tests](CM-010-ACQUISITION-DSP.md), the
[unchanged CM-009 review](CM-009-ACQUISITION-REVIEW.md) and its primary vendor
references. Historical SAFE 32/9,136 missed intervals (0.350263%), failed
MEDIUM/HIGH preflights and missing 600-second MEDIUM acceptance remain reported
physical evidence. The private original recordings and physical ELF were not
available to this mission. New CI ELF/bin artifacts are separately identified
software builds; they are not those historical physical binaries.

## Operator physical qualification procedure

No step below was physically executed by this mission. An authorized operator
must have the board and measurement/recording setup. Existing #15/#17 contracts
and exact-head/source-ledger gates remain authoritative.

1. **Identify the attempt.** Record board revision, wiring/contact fixture,
   operator, host OS/backend, board serial and boot ID. Verify candidate commit,
   tree, clean source/configuration, IDF/TinyUSB identities, application ELF and
   every flashed binary hash against the artifact manifest. Retain original
   firmware/configuration and recovery instructions before an authorized flash.
2. **Reconcile the hardware setup.** Keep USB and BLE firmware/configuration
   trees separate. Confirm USB radio-disabled configuration and same-board CDC
   identity. Use fresh device enumeration, rather than a remembered COM port or
   sound-device index. Do not change eFuses or assume ROM and application ports
   are interchangeable.
3. **Short acquisition observations.** Use the CM-009 preflight/audit procedure
   at measured SAFE/MEDIUM/HIGH rates as applicable. Preserve every attempt,
   failed captures and original manifests. Measure DRDY/read windows externally
   where required and reconcile source/host/output matched windows. Report
   missed intervals, read faults and queue drops separately; use the original
   physical source denominator and unchanged thresholds.
4. **Sustained MEDIUM gate.** Proceed to the required fixed-MEDIUM, LEDs-off,
   continuous 600-second capture only after a defensible correction and credible
   preflight. The current no-go does not authorize repeating a known failing
   route as acceptance. Use the unchanged native capture and acquisition audit
   tools; elapsed command time or a 600-second synthetic/WAV file is insufficient.
5. **Lifecycle and native recording.** Execute the existing open/close, cable,
   reconnect, suspend/resume, CDC-control and recovery matrix. Preserve identity
   across observations and require a new generation after interruption. Verify
   actual native Windows UAC input recording and same-cable CDC without BLE or a
   virtual substitute. Confirm no radio is enabled in the USB-only configuration.
6. **Contact and axis/range evidence.** Retain quiet baseline, controlled taps,
   scrapes, periodic stimulus and resonant-object recordings with fixture/contact
   details. Check axis/range, rail/clipping behavior, repeatability and raw counts
   where available. Compare original and processed signals with their settings;
   do not interpret low-frequency fixtures as an absolute frequency-response or
   sensitivity calibration.
7. **Separate BLE disposition.** Use the CM-007/#15 physical tooling and preserved
   BLE v1/default/fallback contract. USB success cannot certify BLE. Retain each
   native or BLE capture as its own generation, with loss, cancellation and
   unavailable-source outcomes visible.
8. **Review before promotion.** Bind all results to the actual flashed
   ELF/source/configuration and original recordings. Record software and hardware
   dispositions independently. Any outstanding sustained, lifecycle, contact or
   native-recording gate remains HOLD; no merge or default promotion follows
   automatically from these artifacts.

The detailed commands and acceptance matrix are in
[CM-009 USB contract](CM-009-USB-AUDIO-CONTRACT.md),
[CM-009 handoff](CM-009-CLOUD-HANDOFF.md), and the held
[physical-tooling PR #15](https://github.com/techrote/contactMic-Waveshare-ESP32-S3-Matrix/pull/15).
