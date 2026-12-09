"""Stream explicitly derived listening audio with a sealed loss/processing receipt.

The WAV contains output frames, not recovered sensor observations. Its companion
mask is run-length encoded and the JSON receipt is published last. An unsealed
partial attempt is retained after a write failure or cooperative cancellation.
"""
from __future__ import annotations

from dataclasses import asdict
import hashlib
import json
import math
import os
from pathlib import Path
import uuid
import wave

from .lab_tasks import LabCancelled

SCHEMA = "contactmic.lab.listening.v1"
MASK_SCHEMA = "contactmic.lab.listening.mask.v1"
BLOCK_FRAMES = 32768
MAX_RECEIPT_BYTES = 2 * 1024 * 1024


class ListeningCancelled(LabCancelled):
    """A listening export stopped before its completion receipt was published."""


def _cancel(event):
    if event is not None and event.is_set():
        raise ListeningCancelled("Listening export cancelled; raw source remains unchanged")


def _hash(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _write_json(path, value):
    with Path(path).open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(_json(value) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def _publish(stage, destination):
    # Both paths are in one directory. Hard linking is atomic and refuses an
    # existing name on NTFS/ext4; never fall back to a replacing rename.
    os.link(stage, destination)
    stage.unlink()


class _MaskWriter:
    def __init__(self, handle):
        self.handle = handle
        self.pending = None
        self.frames = 0
        self.runs = 0

    def _flush(self):
        if self.pending is not None:
            start, count, flags = self.pending
            self.handle.write(_json({"start_frame": start, "count": count,
                "valid": bool(flags & 1), "interpolated": bool(flags & 2)}) + "\n")
            self.runs += 1
            self.pending = None

    def append(self, valid, interpolated):
        import numpy as np
        valid, interpolated = np.asarray(valid, bool), np.asarray(interpolated, bool)
        if valid.ndim != 1 or valid.shape != interpolated.shape or np.any(interpolated & ~valid):
            raise ValueError("Invalid derived support/interpolation mask")
        flags = valid.astype(np.uint8) | (interpolated.astype(np.uint8) << 1)
        if not len(flags):
            return
        bounds = np.r_[0, np.flatnonzero(flags[1:] != flags[:-1]) + 1, len(flags)]
        for left, right in zip(bounds[:-1], bounds[1:]):
            start, count, flag = self.frames + int(left), int(right - left), int(flags[left])
            if self.pending is not None and self.pending[2] == flag:
                self.pending[1] += count
            else:
                self._flush()
                self.pending = [start, count, flag]
        self.frames += len(flags)

    def finish(self):
        self._flush()


def _selection(recording, selection):
    """Select one explicit reset epoch without renumbering original indices."""
    import numpy as np
    segment = selection.get("segment_id")
    if segment is None:
        return recording
    if type(segment) is not int or segment < 0:
        raise ValueError("segment_id must be a nonnegative integer")
    ids = np.asarray(recording.segment_ids if recording.segment_ids is not None
                     else np.zeros(len(recording.times_s)), dtype=np.int64)
    keep = ids == segment
    if not np.any(keep):
        raise ValueError("Selected clock segment contains no samples")
    from .lab_session import Recording
    subset = lambda values: None if values is None else np.asarray(values)[keep]
    return Recording(subset(recording.times_s), subset(recording.values), axes=recording.axes,
        source_indices=subset(recording.source_indices), valid_mask=subset(recording.valid_mask),
        segment_ids=ids[keep], metadata=recording.metadata)


def export_listening(recording_path, destination, *, config=None, selection=None, cancel_event=None):
    """Write mono PCM16 WAV, exact mask and receipt; never overwrite any artifact.

    config uses DSPConfig fields plus full_scale in original input units.
    selection accepts start_s, end_s, segment_id and allow_incomplete. Reset epochs
    cannot be concatenated. Unsupported filter support and missing source samples
    become counted listening silence unless short-gap interpolation is explicit.
    """
    from .lab_dsp import ALGORITHM_VERSION, DSPConfig, prepare_signal, to_pcm16
    from .lab_session import inspect_recording, load_recording

    _cancel(cancel_event)
    config, selection = dict(config or {}), dict(selection or {})
    if set(selection) - {"start_s", "end_s", "segment_id", "allow_incomplete"}:
        raise ValueError("Unsupported listening selection settings")
    if type(selection.get("allow_incomplete", False)) is not bool:
        raise ValueError("allow_incomplete must be an explicit boolean")
    full_scale = config.pop("full_scale", None)
    settings = DSPConfig(**config)
    settings.validate()
    if not float(settings.output_rate_hz).is_integer():
        raise ValueError("WAV output rate must be an integer number of frames per second")
    source, destination = Path(recording_path).resolve(), Path(destination).resolve()
    if destination.suffix.lower() != ".wav":
        raise ValueError("Listening destination must end with .wav")
    receipt_path = destination.with_suffix(destination.suffix + ".json")
    mask_path = destination.with_suffix(destination.suffix + ".mask.jsonl")
    if any(path.exists() or path.is_symlink() for path in (destination, receipt_path, mask_path)):
        raise FileExistsError("Listening output or sidecar already exists; choose a new destination")
    source_sha256 = _hash(source)
    inspected = inspect_recording(source)
    recording = load_recording(source, start_s=selection.get("start_s"), end_s=selection.get("end_s"),
        max_samples=settings.max_input_samples, allow_incomplete=selection.get("allow_incomplete", False))
    recording = _selection(recording, selection)
    _cancel(cancel_event)
    if full_scale is None:
        if recording.metadata.get("units") not in ("counts", "pcm16"):
            raise ValueError("Specify full_scale in recorded input units for calibrated/relative data")
        full_scale = 32768.0
    if isinstance(full_scale, bool) or not isinstance(full_scale, (int, float)) or not math.isfinite(full_scale) or full_scale <= 0:
        raise ValueError("full_scale must be a positive finite number in input units")
    full_scale = float(full_scale)
    plan = prepare_signal(recording.times_s, recording.values, source_indices=recording.source_indices,
        valid_mask=recording.valid_mask, segment_ids=recording.segment_ids,
        axes=recording.axes, metadata=recording.metadata, config=settings)
    if len(plan.epochs) != 1:
        raise ValueError("Listening WAV requires one clock segment; explicitly select segment_id")
    epoch = plan.epochs[0]
    if epoch.output_samples < 1 or not epoch.runs:
        raise ValueError("Selected interval has no complete valid filter support")
    # RIFF/WAV uses 32-bit chunk lengths; do not produce a corrupt oversized WAV.
    if epoch.output_samples * 2 + 44 > 0xffffffff:
        raise ValueError("Listening output exceeds the PCM WAV size limit; select a shorter interval")
    _cancel(cancel_event)
    destination.parent.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    prefix = destination.parent / ("." + destination.name + ".partial-" + token)
    wave_stage = Path(str(prefix) + ".wav")
    mask_stage = Path(str(prefix) + ".mask.jsonl")
    receipt_stage = Path(str(prefix) + ".json")
    failure_path = Path(str(prefix) + ".incomplete.json")
    totals = {"pcm_samples": 0, "invalid_output_silence_samples": 0,
              "clipped_output_samples": 0, "interpolated_output_samples": 0,
              "physical_samples_recovered": 0}
    published = []
    try:
        with wave_stage.open("xb") as audio_handle, mask_stage.open("x", encoding="utf-8", newline="\n") as mask_handle:
            mask = _MaskWriter(mask_handle)
            with wave.open(audio_handle, "wb") as output:
                output.setnchannels(1)
                output.setsampwidth(2)
                output.setframerate(int(settings.output_rate_hz))
                for block in plan.iter_blocks(BLOCK_FRAMES):
                    _cancel(cancel_event)
                    pcm, result = to_pcm16(block.values, block.valid_mask, full_scale=full_scale)
                    output.writeframesraw(pcm.tobytes(order="C"))
                    mask.append(block.valid_mask, block.interpolated_mask)
                    for name in ("pcm_samples", "invalid_output_silence_samples", "clipped_output_samples"):
                        totals[name] += result[name]
                    totals["interpolated_output_samples"] += int(block.interpolated_mask.sum())
                mask.finish()
            audio_handle.flush()
            os.fsync(audio_handle.fileno())
            mask_handle.flush()
            os.fsync(mask_handle.fileno())
        if totals["pcm_samples"] != epoch.output_samples or mask.frames != epoch.output_samples:
            raise ValueError("Listening frame count disagrees with the prepared source interval")
        _cancel(cancel_event)
        if _hash(source) != source_sha256:
            raise ValueError("Raw source changed during listening export; no completion receipt published")
        receipt = {
            "schema": SCHEMA, "status": "complete", "all_audio_is_derived": True,
            "physical_acceptance": "HOLD", "physical_bandwidth_hz": None, "physical_latency_s": None,
            "signal_kind": "derived_audio", "units": "pcm16", "timebase": "derived_output",
            "index_domain": "output_frame", "source_missing_intervals": None,
            "source_kind": recording.metadata["source_kind"], "source_path": str(source),
            "source_sha256": source_sha256, "source_status": inspected["status"],
            "source_metadata": recording.metadata, "input_units": recording.metadata["units"],
            "source_sample_rows": len(recording.times_s), "selection": selection,
            "segment_id": int(epoch.segment_id), "output_origin_s": float(epoch.start_s),
            "output_rate_hz": int(settings.output_rate_hz), "output_duration_s": totals["pcm_samples"] / settings.output_rate_hz,
            "full_scale_in_input_units": full_scale, "algorithm_version": ALGORITHM_VERSION,
            "config": asdict(settings), "counts": totals,
            "diagnostics": plan.diagnostics,
            "mask_schema": MASK_SCHEMA, "mask_runs": mask.runs,
            "mask_meaning": "Output support only. Invalid frames encode explicit listening silence; interpolated frames depend on requested short-gap interpolation. Neither is a recovered physical sample.",
            "wav": {"name": destination.name, "sha256": _hash(wave_stage), "bytes": wave_stage.stat().st_size},
            "mask": {"name": mask_path.name, "sha256": _hash(mask_stage), "bytes": mask_stage.stat().st_size},
            "completion_rule": "This receipt is published last. A WAV without its matching complete receipt is an unsealed attempt.",
        }
        _write_json(receipt_stage, receipt)
        for stage, final in ((wave_stage, destination), (mask_stage, mask_path), (receipt_stage, receipt_path)):
            _cancel(cancel_event)
            _publish(stage, final)
            published.append(str(final))
        return {"wav": str(destination), "receipt": str(receipt_path), "mask": str(mask_path),
                "source_sha256": source_sha256, "output_sha256": receipt["wav"]["sha256"],
                "counts": totals, "output_rate_hz": receipt["output_rate_hz"],
                "input_units": receipt["input_units"], "source_kind": receipt["source_kind"],
                "signal_kind": "derived_audio", "physical_acceptance": "HOLD"}
    except BaseException as exc:
        failure = {"schema": SCHEMA, "status": "cancelled" if isinstance(exc, (ListeningCancelled, KeyboardInterrupt)) else "failed",
            "error": f"{type(exc).__name__}: {exc}", "source_path": str(source), "source_sha256": source_sha256,
            "raw_source_unchanged_by_export": True, "counts": totals, "selection": selection,
            "stage_files": [str(path) for path in (wave_stage, mask_stage, receipt_stage) if path.exists()],
            "published_without_completion": published, "physical_acceptance": "HOLD"}
        try:
            _write_json(failure_path, failure)
        except OSError:
            pass  # Full/failing disk may prevent a receipt; partial names still identify an unsealed attempt.
        raise


def verify_listening(path):
    """Verify exact PCM/mask bytes and count invariants, not sensor acceptance."""
    destination = Path(path).resolve()
    receipt_path = destination.with_suffix(destination.suffix + ".json")
    if receipt_path.stat().st_size > MAX_RECEIPT_BYTES:
        raise ValueError("Listening receipt exceeds bounded metadata size")
    with receipt_path.open(encoding="utf-8") as handle:
        receipt = json.load(handle, parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))
    if receipt.get("schema") != SCHEMA or receipt.get("status") != "complete":
        raise ValueError("Listening output has no complete supported receipt")
    if receipt.get("all_audio_is_derived") is not True or receipt.get("signal_kind") != "derived_audio":
        raise ValueError("Listening receipt must identify derived audio")
    expected_names = {"wav": destination.name, "mask": destination.name + ".mask.jsonl"}
    paths = {}
    for key, expected in expected_names.items():
        entry = receipt.get(key, {})
        if entry.get("name") != expected:
            raise ValueError("Listening receipt sidecar identity mismatch")
        paths[key] = destination.parent / expected
        if paths[key].stat().st_size != entry.get("bytes") or _hash(paths[key]) != entry.get("sha256"):
            raise ValueError(f"Listening {key} byte identity mismatch")
    counts = receipt.get("counts", {})
    for name in ("pcm_samples", "invalid_output_silence_samples", "clipped_output_samples",
                 "interpolated_output_samples", "physical_samples_recovered"):
        if type(counts.get(name)) is not int or counts[name] < 0:
            raise ValueError("Invalid listening count")
    if counts["physical_samples_recovered"] != 0:
        raise ValueError("Listening cannot recover physical samples")
    with wave.open(str(paths["wav"]), "rb") as audio:
        if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate(), audio.getnframes(), audio.getcomptype()) != (
                1, 2, receipt.get("output_rate_hz"), counts["pcm_samples"], "NONE"):
            raise ValueError("Listening WAV header disagrees with receipt")
        if paths["wav"].stat().st_size != 44 + 2 * counts["pcm_samples"]:
            raise ValueError("Listening WAV length disagrees with PCM frame count")
    total = invalid = interpolated = runs = 0
    with paths["mask"].open(encoding="utf-8") as handle:
        while True:
            line = handle.readline(2049)
            if not line:
                break
            if len(line) > 2048:
                raise ValueError("Listening mask row exceeds bounded length")
            row = json.loads(line)
            start, count = row.get("start_frame"), row.get("count")
            if type(start) is not int or start != total or type(count) is not int or count < 1:
                raise ValueError("Listening mask is not contiguous")
            if type(row.get("valid")) is not bool or type(row.get("interpolated")) is not bool:
                raise ValueError("Listening mask flags must be booleans")
            if row["interpolated"] and not row["valid"]:
                raise ValueError("Invalid output cannot also be supported interpolation")
            total += count
            invalid += count if not row["valid"] else 0
            interpolated += count if row["interpolated"] else 0
            runs += 1
            if total > counts["pcm_samples"]:
                raise ValueError("Listening mask exceeds output frame count")
    if (total, invalid, interpolated, runs) != (counts["pcm_samples"],
            counts["invalid_output_silence_samples"], counts["interpolated_output_samples"], receipt.get("mask_runs")):
        raise ValueError("Listening mask counts disagree with receipt")
    if counts["clipped_output_samples"] > total - invalid:
        raise ValueError("Listening clipped count exceeds valid frames")
    return {"schema": SCHEMA, "verified": True, "source_sha256": receipt["source_sha256"],
            "counts": counts, "output_rate_hz": receipt["output_rate_hz"],
            "physical_acceptance": "HOLD", "physical_samples_recovered": 0}
