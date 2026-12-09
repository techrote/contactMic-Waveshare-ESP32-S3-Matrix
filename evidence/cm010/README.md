# CM-010 software evidence and attempt ledger

**Experimental / Draft / HOLD. No physical operation was performed.**
Original physical recordings, ignored operator bundles and the historical
physical ELF were unavailable. This directory contains synthetic/software
evidence, source identities and honest failure observations. Numerical
roundoff, successful compilation and resampled audio are not physical acceptance.

## Source and CI checkpoints

| Candidate | Observed result | Boundary |
| --- | --- | --- |
| Donor `48fce078529644882e2a0da77f062cc542ac6aa0`, [run 38915634213](https://github.com/techrote/contactMic-Waveshare-ESP32-S3-Matrix/actions/runs/38915634213) | Eight jobs passed | Historical software CI; USB acquisition timing and BLE hardware remain held |
| Mission checkpoint `7aecb5ebbda18f9d76e16de40e5bc84d4007b626`, [run 48184076938](https://github.com/techrote/contactMic-Waveshare-ESP32-S3-Matrix/actions/runs/48184076938) | Eight jobs passed | Optional NumPy was absent: 47 scientific tests skipped; not scientific Windows qualification |
| Integrated checkpoint `d650b35d66111062be2fd95f9ad63ea2d85af610`, [run 48186079443](https://github.com/techrote/contactMic-Waveshare-ESP32-S3-Matrix/actions/runs/48186079443) | Firmware BLE/USB, native/tooling and workflow jobs passed; four host cells failed | NumPy tests ran. New test harness used the wrong `source.kind` key; Windows also exposed an unclosed test SQLite connection. Both were corrected explicitly |
| Candidate `7771be8d41b056893e7df15baa49c1df13f5c7c6`, [run 48192051319](https://github.com/techrote/contactMic-Waveshare-ESP32-S3-Matrix/actions/runs/48192051319) | Windows 3.11 exposed two fixture tests assuming disk commits within 200 ms; native/tooling/integration and workflow validation passed at review | Fixture tests now wait for actual committed packet events before explicit cancellation. Recording behavior and physical thresholds are unchanged. The superseding head has its own full CI run; outstanding jobs here are not counted as passed |
| Later exact-head candidates | See [Draft PR #19](https://github.com/techrote/contactMic-Waveshare-ESP32-S3-Matrix/pull/19) and its Actions runs/artifacts | CI checks out the PR head directly; artifact manifests record actual checked-out HEAD/tree and bytes. A PR merge SHA is not substituted |

Candidate `9dfe3a635eedc3b1bc9d68347338dd43ec5b728c`,
[run 48193287841](https://github.com/techrote/contactMic-Waveshare-ESP32-S3-Matrix/actions/runs/48193287841),
passed all four Ubuntu/Windows host cells, workflow validation and native/tooling/
CM-006 integration. The independent numerical/workflow checks and actual frozen
Windows executable/Chromium browser workflow passed; their artifacts were uploaded.
Both firmware builds compiled successfully, but both artifact collectors failed.
The configure logs explicitly reported Git's dubious-ownership rejection for the
checked-out workspace. Checkout's temporary HOME trust did not persist into the
container build step. The correction trusts only `$GITHUB_WORKSPACE` before
configure; the collector separately scopes each identity command to its selected
canonical repository and now includes bounded failure diagnostics. Eleven
collector tests passed, including a real ownership-mismatch negative control,
dirty-source detection and verification that command-scoped trust is not persisted.
This failed run is retained; it is not counted as passing firmware qualification.

Independent download inspection of that run's Windows artifact matched its
33,814,248-byte ZIP and SHA-256
`ce59969b1bee98f6b28c5eef38f089f6c536f49e4c3f628e23ecd9276a66c7af`.
All present files matched their inventory, but upload-artifact's default hidden
file exclusion omitted four inventoried vendor files (two PortAudio workflow
files and two NumPy f2py test maps). The executable's twelve CLI/reopen checks
and ten browser actions passed, but this archive is not claimed to have complete
inventory closure. The scoped Windows staging-directory upload now explicitly
includes hidden files; final artifact bytes require independent download/hash
verification. Source checkout directories and credentials are not upload inputs.

Firmware and Windows uploads are scoped to this mission branch and expire after
seven days. Build/verification recipes and these small receipts remain durable
in source control. The Windows artifact includes package/GUI attempts and exact
file hashes. Both firmware artifacts retain ELF/bin/map/configuration, generated
flash layout, build log and tool/source identities. No collector runs a flash
command. Inspect `build-receipt.json` or `manifest.json` and the actual CI result;
an artifact's existence alone does not imply success.

## Local integration observations

The parent verified a noneditable installed package with Python 3.12.16 and
NumPy 2.3.5. The first candidate passed **222 host tests**; after the final
snapshot/page/WAL and UI provenance regressions, **226 host tests passed** in
21.303 seconds. Source hashes are in `parent-installed-source-001.json` and
`parent-installed-source-003.json`; the corresponding complete logs are retained.
The targeted integrity pass (`parent-integrity-tests-002.log`) ran 15 tests,
including source mutation, single-snapshot reads, journal-mode refusal,
recovery identity, bounded pages and source-bound export.

`parent-native-tests-001.log`, `parent-tooling-tests-001.log` and
`parent-integration-tests-001.log` record **15 native**, **16 tooling** and
**7 CM-006 integration** tests passing. These use production C logic with an
explicit simulator backend, never physical sensors. The additional eight
firmware-artifact tests use independently constructed fake build trees and
negative controls; only clean firmware CI can qualify actual collected outputs.

`parent-package-smoke-001.json` records eleven successful installed CLI/HTTP
steps: explicit tones/gaps recording, verification, analysis, comparison,
listening, reproducible report, export verification and two actual subprocess
launch/reopen cycles. This is a Python-installed application check; the frozen
Windows executable has a separate CI check and identity.

Repeated shared-disk exhaustion and executor restarts interrupted other local
attempts. A parent reinstall failed with ENOSPC before the targeted tests began;
that attempt is not counted as a test run. Temporary runtime/log directories
were sometimes lost across restarts. Source was recovered through scoped local
and GitHub checkpoints. Durable result receipts identify the observations they
actually preserve; missing raw logs are not claimed accessible.

## Specialist science and desktop observations

- `analysis-reference-001.json` preserves the early compact observation;
  `analysis-reference-002.json` is the complete 21-case independent SciPy 1.17.0
  reference, with exact tested source hashes. Worst absolute PSD disagreement was
  `1.7763568394002505e-15` in input-units squared per hertz. The 600,000-row,
  600-second synthetic case kept waveform/envelope outputs to 1,000 points and
  the spectrogram to 100 columns. The approximately `1.67e-11 Hz` deviation at a
  known 50 Hz FFT bin describes numerical roundoff, not calibrated accuracy.
- `analysis-tests-003.log` and `analysis-tests-004.log` retain the 41- and
  43-test installed-package passes for provenance and comparison descriptors.
  Their installed hashes distinguish them from the earlier numerical receipt.
- `workflow-reference-001.json` records five executed end-to-end synthetic
  experiments, with raw-session, derived-audio and export identities. Cases
  cover tone/axis/filter processing, impulses, gaps, drift and downsampling.
  `workflow-execution-attempts-001.json` separately retains the earlier
  ENOSPC setup failure, during which zero experiment cases ran.
- For the explicit 2,000 Hz to 250 Hz fixture, 129 FIR taps were refused at
  about 28.256 dB conservative rejection; 257 taps were accepted at about
  58.361 dB. An unfiltered mathematical alias at 100 Hz measured approximately
  4,000.142 counts, versus 0.06285 counts after admitted filtering. These are
  synthetic DSP comparisons, not the sensor's analog anti-alias performance.
- The waveform/impulse timing and 5,000 ppm synthetic drift were checked against
  fixture truth. A 17-index gap plus five invalid rows produced 22 unsupported
  output frames with no interpolation in the gap comparison. The separate
  derived 48 kHz listening case retained 6,000 boundary-silence frames and zero
  recovered physical samples. Repeated report exports were byte-identical and
  contained unchanged raw source bytes.
- `desktop-local-observations.json` and individually named browser receipts
  retain every recorded desktop attempt. Source-tree Chromium attempts 005 and
  006 passed the full ten-action GUI workflow, including actual restart/reopen,
  marker persistence, export, listening and comparison. Attempt 006 decoded the
  generated WAV in the browser without playing it. The PNG is an actual UI
  screenshot. These source-tree results are distinct from installed/frozen
  application qualification.
- Missing Chromium, a blocked download, harness corrections, disk exhaustion
  and a later driver termination are preserved as failed local browser
  observations, not silently replaced by the successful attempts. The final
  browser script has no source-path/PYTHONPATH injection and records installed
  package, source, executable and browser identities. Windows CI executes the
  frozen evaluator through that script.

The acquisition/DSP receipt and complete test output are retained in
[`docs/evidence/CM-010-ACQUISITION-DSP-2026-12-08.json`](../../docs/evidence/CM-010-ACQUISITION-DSP-2026-12-08.json).
It records 22 DSP and eight timing-model tests, including long synthetic output,
coherency/denominator negative controls, filters, gaps, resets and fault injection.

## Physical disposition

The source policy, bus ceiling, output-gate amendment, BLE defaults and thresholds
are unchanged. MEDIUM remains acquisition-timing-blocked. The reported SAFE
32/9,136 misses, failed MEDIUM/HIGH preflights and absent passing 600-second
MEDIUM capture remain historical physical failures/holds. No software receipt in
this directory replaces #15/#17's sustained, lifecycle, contact, native-recording
or BLE gates. Use the operator procedure in
[`docs/CM-010-LABORATORY.md`](../../docs/CM-010-LABORATORY.md).
