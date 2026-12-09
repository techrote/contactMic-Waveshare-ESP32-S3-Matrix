# CM-010 desktop vibration laboratory

**Disposition: Experimental / Draft / HOLD.** Launch, analysis, synthetic fixtures,
derived listening export and browser tests are software evidence. They do not
qualify a QMI8658C physical acquisition profile or certify usable contact bandwidth.

## Install and launch on Windows

The portable CI package contains **ContactMicLab.exe**, its supporting files and a
source/build receipt. Extract the whole package and run START-LAB.cmd, or run
ContactMicLab/ContactMicLab.exe directly. The source checkout also supplies
launch-contactmic-lab.cmd for its local Python environment (or an executable placed
alongside that launcher). Keep the application console open; Ctrl+C
ends the local server. A browser opens a loopback URL containing a per-launch token.
The application never enumerates, connects to or starts a physical device on launch.

For a source checkout with the Windows Python launcher installed:

    .\setup-contactmic-lab.ps1
    .\launch-contactmic-lab.cmd

The setup defaults to Python 3.11; -PythonVersion 3.12, 3.13 or 3.14 selects another
supported interpreter. Setup creates a local .contactmic-lab environment, installs
the repository's host[lab] extra and records exact installed versions in
.contactmic-lab/installed-packages.txt. NumPy is pinned in host/pyproject.toml.
Add -WithBLE or -WithUSB only when those physical transports are needed.
Installation does not start the application or open a device. If the workstation
blocks unsigned PowerShell scripts, apply the workstation's normal script-review
process; the launcher does not change execution policy.

The CMD launcher stores sessions under %LOCALAPPDATA%\ContactMicLab by default.
Pass --workspace C:\ContactMic\Experiments to select a directory. Server options
include --no-browser, --port 0 and --open C:\ContactMic\sample.cmlab.
For command-line subcommands invoke ContactMicLab.exe directly.

Cross-platform source installation and launch:

    python -m pip install "./host[lab]"
    contactmic-lab --workspace ./contactmic-sessions
    contactmic-lab --no-browser --workspace ./contactmic-sessions

All HTML, CSS, JavaScript and processing run locally. The app needs no network
service or cloud API after dependencies are installed. A modern local browser is
required. The console prints a JSON startup receipt with hardware_opened:false;
use its complete URL if automatic browser opening is unavailable.

## Complete offline workflow

Open **Synthetic test bench**, choose Known tones and explicitly create a recording.
The result has a persistent .cmlab raw session and a conspicuous SYNTHETIC FIXTURE
badge. An unavailable real source never causes synthetic substitution.

The card separates declared/physical source rate, the analysis time grid and any
audio output rate. It displays native sample statistics, observed waveform
envelopes, PSD, spectrogram, source gaps, invalid rows and reset segments. Choose
an axis and recorded, nominal-g or calibration-based units. Unsupported calibration
abstains with an error; nominal range conversion is not a calibration certificate.

Drag on the active waveform to set a time selection, or type start/end seconds.
Press **Analyze selection** to recompute admitted windows. **Full span** restores
the original interval. Markers have an explicit time and label; they are saved in a
separate source-hash-bound annotation file, leaving raw bytes unchanged. Harmonic
inspection and repeated-event comparison expose numerical structure, with the
scientific limitations specified in [CM-010 analysis](CM-010-ANALYSIS.md).

Create or open a second recording. Both cards remain visible, with the active
card controlling axis and selection. **Compare both recordings** checks unit,
calibration and source compatibility before presenting amplitude changes. Opening
a third replaces the oldest in-memory view; it does not delete any recording.

**Export raw + report ZIP** saves original .cmlab bytes, source identity, raw CSV,
analysis, selection, processing settings and markers through the reproducible
export API. Saved exports appear as explicit download links. The original local
file remains available even if the browser closes.

Reopen the original .cmlab path after restarting the application. The sample bytes
and source-bound markers survive the restart. Analysis is recalculated using the
current explicitly recorded configuration; browser UI state is not a new sensor
observation.

## Listening audio and output support masks

Expand **Derived listening audio**. The default selects the recorded Z axis where
available, removes low-frequency bias, applies the admitted DSP low-pass and
resamples onto a 48 kHz listening grid. Available controls include axis mean or
nonlinear vector magnitude, high/low-pass settings, FIR length, gain, output rate,
bounded short-gap interpolation and full-scale conversion. Processing uses only
actually present axes; a selected-axis BLE recording cannot invent simultaneous XYZ.

The DSP module reports its digital response, clock-consistency estimates and
algorithmic lookahead separately from physical latency. The physical bandwidth
and physical latency fields remain unknown. Downsampling is subject to the DSP
module's numerical rejection guard; a small cutoff alone is insufficient. Change
FIR length/cutoff if the requested filter is refused. These digital calculations
do not measure the sensor's mechanical/contact frequency response.

Listening processing consumes recorded native units. Changing analysis display units
does not recalibrate or rescale the listening input; the full-scale control names
the recorded input units explicitly.

The WAV is explicitly derived mono PCM16. Its output frame count is unrelated to
the number of acquired physical samples. Counts or PCM16 inputs default to a
32768-input-unit full scale. Calibrated/relative input units require an explicit
positive full-scale value; the exporter does not silently normalize each take.

The exporter writes three companion files:

| Artifact | Meaning |
| --- | --- |
| name.wav | Derived listening PCM. Unsupported output frames contain counted silence. |
| name.wav.mask.jsonl | Contiguous run-length mask over output frames: valid support and interpolation influence. |
| name.wav.json | Completion receipt, original source hash, selection, clock segment, units, filter configuration, digital response, counts and both output hashes. |

A false validity bit denotes unsupported derived output, including missing source
intervals and incomplete FIR support. It must not be interpreted as measured
zero acceleration. If short-gap interpolation is requested, its affected output
frames are marked separately. Interpolation always reports **zero physical samples
recovered**. The original source gap count remains in DSP diagnostics.

WAV cannot represent overlapping/reset clock epochs honestly as one continuous
timebase. Export refuses multiple epochs unless the operator explicitly selects a
clock segment. Within the selected epoch, original indices and timing guide
processing; the mask describes the derived output grid, not a physical gap ledger.

Publication uses exclusive stage files and atomic no-replace hard links in the
same directory. The completion receipt is published last. A WAV without that
matching complete receipt is an unsealed attempt. Cancellation, disk errors and
publication failure retain partial names plus an incomplete receipt where the
filesystem permits it. The exporter never replaces existing artifacts and does
not mutate the source. Filesystems without same-directory hard-link support
fail explicitly; use an ordinary local NTFS/ext4 workspace.

verify_listening(path) checks WAV/mask byte hashes, PCM format, contiguous mask
coverage, silence/interpolation counts and zero recovered physical samples.
It checks file consistency, not hardware acceptance or authenticity.

## Importing actual observations and failed attempts

Open existing .cmlab sessions directly. Parent CLI import-csv, import-wav,
import-ble and import-usb routes preserve original bytes and explicit provenance.
CSV metadata must declare units, source type and timebase. An arbitrary WAV is
derived PCM and supplies no sensor sample ledger. Simulation traces must be labelled
synthetic. Unknown calibration and missing source timing remain unknown.

The desktop **Import a CM-009 evidence bundle** action calls the same strict bundle
importer as the CLI. It retains telemetry, manifest identities and failed-attempt
verdicts. Native UAC capture is derived PCM; source interval/drop evidence comes
from matched CDC records and the established evaluator/auditor. A bundle without a
WAV is an evidence-only recording: metadata remains inspectable, and waveform
analysis abstains. Private or ignored local recordings are not bundled as examples.

An interrupted .cmlab requires **Inspect an interrupted recording**. This opt-in
is carried through analysis and export and does not change its incomplete status.
Use CLI recovery to create a separate recovered artifact; never rewrite a failed
attempt to resemble a completed capture.

## Capture controls and lifecycle audit

Physical controls are collapsed and idle until explicitly used. Listing devices
is a separate action. Selecting a transport never starts another transport or
silently substitutes a source. Capture in this UI is a short diagnostic (at most
120 seconds); the required 600-second MEDIUM physical gate stays in the established
operator qualification procedure.

| Boundary | Preserved or added behavior |
| --- | --- |
| BLE session | Existing Receiver handshake and metadata validation remain authoritative. One run is one generation. Disconnect or incompatible firmware state ends the run and requires a fresh explicit capture. |
| BLE callback ingress | PacketIngress is bounded, copies packet bytes, coalesces wakeups and exposes dropped packets. The raw adapter retains original packets and observable loss. |
| USB identity | Existing choose_interfaces requires the full USB serial and exact CDC/audio pairing, with Windows WASAPI identity checks. No generic default microphone selection. |
| USB firmware | The isolated USB image stays radio-disabled; the USB-only INT2 output-gate amendment remains intact. No firmware default or BLE policy changes originate in the desktop app. |
| USB callback/write ownership | Existing CaptureBuffer and WaveWriter separate callback delivery from file writing and retain overrun/error counts. Telemetry is written before the detached observation callback. |
| Cancellation | The job worker owns cancellation/finalization. USB cancellation is checked before device access, between control/status iterations and during idle waits; existing STOP/close/manifest paths remain active. |
| Reconnection | No automatic reconnection or concatenation. A later explicit run has its own recording and identity. |
| Backpressure | One active job, no queued actions, at most eight job receipts, one latest progress snapshot. Busy actions fail explicitly. |
| Browser closure | Closing a tab is not a capture stop. The console/server remains the owner; reopen its URL or cancel/stop the application. |

The inherited USB writer has a bounded join timeout and reports failure if a
writer has not finished. This is not a guarantee against an operating-system
storage call that remains blocked. The app does not forcibly detach or replace an
active recording owner. Cancellation latency includes the current CDC request
timeout and ongoing bounded disk operation.

The application displays live capture counters/status and analyzes waveform/
spectrogram after opening the resulting recording. It does not claim a continuously
rendered raw waveform during physical capture. A retained USB attempt whose runner
returns failure is labelled **failed attempt retained**. A completed software job
is not a physical timing pass.

Raw BLE capture, the existing processed BLE listening CLI and native USB PCM remain
distinct paths. BLE profile downshifts must remain explicit in firmware/session
metadata. CM-007 BLE hardware remains held; CM-008 is not reopened.

## Resource and privacy boundaries

Analysis loads at most two million selected source rows. Select a smaller interval
for larger files. A view contains bounded plot envelopes and spectral summaries;
the browser does not receive all raw rows. At most two views and 32 artifact links
are retained in server memory. The SQLite source stays on disk. Listening preparation
is source-sized, followed by output blocks of at most 32,768 frames; it does not
materialize the entire upsampled stream.

These are explicit resource bounds, not a demonstrated universal memory or real-time
guarantee. Pathological segmentation and long spectral computations have their own
analysis limits. The HTTP server uses at most eight concurrent request handlers
and a separate job worker, so a slow analysis or capture does not run inside a UI
request handler.

The server binds only 127.0.0.1. Requests validate Host, local Origin and a random
per-launch token; JSON bodies are bounded. The static route serves only the three
bundled assets. Downloads require a registered artifact identifier. Tokens and
private recording paths are omitted from request logs. The app is a local desktop
service, not a remote multi-user server.

## Reproducible software qualification

From the repository root:

    python -m pip install "./host[lab]"
    python -m unittest discover -s host/tests -v

New C tests cover actual subprocess launch/reopen, offline behavior, request bounds,
responsive UI during blocked work, generation-safe cancellation, malformed session
rejection, raw-byte-preserving annotation, USB observer isolation, writer cleanup,
tone/PCM checks, gap masks, reset refusal, explicit calibration scale, interrupted
save, no-overwrite, streamed output and corrupted receipt/mask rejection.

The independent gap fixture omits source indices 200..207 at 1024 Hz. At a 2048 Hz
derived grid with filtering bypassed, valid endpoints occupy frames 398 and 416.
The 17 intervening frames lack measured support. Tests require exactly that silence
count unless the eight missing input intervals are explicitly interpolated for
listening, and still require zero physical recovery.

tools/cm010_browser_smoke.py launches the real application in another process and
drives real browser controls. It creates a labelled fixture, drags/selects an
interval, persists markers, inspects events/harmonics, downloads/verifies a report,
exports/verifies listening audio, compares a gapped recording and restarts/reopens
the application. Each attempt writes a receipt and screenshots, preserving failures.
The default browser is Chromium; --browser and --browser-executable allow an
explicit supported local engine. --application points at portable ContactMicLab.exe
for package qualification.

The browser test requires a normal installed host wheel; editable installs and
source-path injection are refused. It launches isolated Python (-I), or the
explicit frozen executable. Receipts record installed module/asset hashes as well
as source and executable identities. Pin the automation version and install its
matching browser runtime before executing:

    python -m pip install "./host[lab]" "playwright==1.56.0"
    python -m playwright install chromium
    python -I tools/cm010_browser_smoke.py --output ./browser-attempt-001

Browser automation is optional development tooling and is not installed by the
normal desktop launcher. All browser fixtures are explicitly synthetic. This
script must never press physical enumeration/capture controls.

Software tests, screenshots, package builds and CI results must be tied to their
exact source head. They do not supersede [CM-009 acquisition review](CM-009-ACQUISITION-REVIEW.md),
[CM-009 cloud handoff](CM-009-CLOUD-HANDOFF.md), the original USB/BLE contracts or the
physical fixture/lifecycle/native-recording requirements of #15 and #17.

### Retained local observations

The [local observation ledger](../evidence/cm010/desktop-local-observations.json)
records 10 application/lifecycle tests, 2 simulated USB hook tests and 11 listening
tests, including the 600-second synthetic file case. It retains all local
browser attempt outcomes. Attempts 005 and 006 completed the full workflow with
Playwright 1.56.0 and Chromium 141.0.7390.37; attempt 006 also decoded the exported
PCM in the actual browser and checked its duration without starting playback.
Those two runs used source-tree imports. Later installed-only attempts 007/008
confirmed an installed package and isolated launch but failed when shared storage
filled during execution; attempt009 used /dev/shm and completed a persisted fixture
before its browser driver connection closed for an undetermined reason. All receipts
retain the failures. Exact-head CI owns
the final installed/portable browser gate.

The [attempt 006 receipt](../evidence/cm010/desktop-browser-local-006.json),
[source-file snapshot](../evidence/cm010/desktop-browser-local-006-source.json)
and [comparison screenshot](../evidence/cm010/desktop-comparison-local-006.png)
identify this software observation. The snapshot is a base commit plus explicit
file hashes, not a claim that later integration source was already tested.
Exact integration-head Ubuntu/Windows and portable package results belong to
their separate CI receipts. All displayed recordings are synthetic.
