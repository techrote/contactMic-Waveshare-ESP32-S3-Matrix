"""Explicit, provenance-preserving imports. No device access or synthetic fallback."""
from __future__ import annotations
import csv
import json
from pathlib import Path
import struct
import wave

from .lab_session import LabFormatError, SessionWriter, MAX_BLOCK_SAMPLES, file_sha256


def _read_json(path, maximum=1048576):
    path = Path(path)
    if path.stat().st_size > maximum:
        raise LabFormatError(f"JSON metadata exceeds size bound: {path.name}")
    result = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(result, dict):
        raise LabFormatError("metadata must be a JSON object")
    return result


def _metadata(value):
    return {} if value is None else dict(value) if isinstance(value, dict) else _read_json(value)


def import_csv(source, destination, metadata=None, axes=None):
    """CSV schema: time_s,source_index,segment_id,valid,x/y/z (any axis subset).

    A sidecar/metadata object must explicitly identify units and timebase. Missing
    source intervals are index jumps, never padded rows. Original bytes retained.
    """
    source = Path(source)
    supplied = _metadata(metadata)
    if not supplied:
        sidecar = Path(str(source) + ".json")
        if not sidecar.is_file():
            raise LabFormatError("raw CSV import requires explicit metadata or a .csv.json sidecar")
        supplied = _read_json(sidecar)
    meta = {**supplied, "physical_acceptance": "HOLD"}
    meta.setdefault("source_kind", "imported_raw")
    meta.setdefault("provenance", {"origin": "operator-supplied CSV", "identity_verified": False})
    with source.open(newline="", encoding="utf-8-sig") as stream:
        reader = csv.DictReader(stream)
        if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames):
            raise LabFormatError("CSV needs unique column names")
        required = {"time_s", "source_index", "segment_id", "valid"}
        if not required.issubset(reader.fieldnames):
            raise LabFormatError("CSV requires time_s,source_index,segment_id,valid and axis columns")
        selected = tuple(axes) if axes is not None else tuple(k for k in reader.fieldnames if k not in required)
        if not set(selected).issubset(reader.fieldnames):
            raise LabFormatError("requested axes are missing from CSV")
        before = file_sha256(source)
        with SessionWriter(destination, meta, selected) as writer:
            writer.add_attachment(source, "original-csv")
            if metadata is not None and not isinstance(metadata, dict):
                writer.add_attachment(metadata, "original-metadata")
            elif metadata is None and Path(str(source) + ".json").is_file():
                writer.add_attachment(Path(str(source) + ".json"), "original-metadata")
            t, values, indices, valid, segments = [], [], [], [], []
            for number, row in enumerate(reader, 2):
                if None in row or any(value is None for value in row.values()):
                    raise LabFormatError(f"CSV row {number} has an incorrect column count")
                if row["valid"] not in ("0", "1", "true", "false", "True", "False"):
                    raise LabFormatError(f"CSV row {number} validity must be 0/1/true/false")
                try:
                    t.append(float(row["time_s"]))
                    indices.append(int(row["source_index"]))
                    segments.append(int(row["segment_id"]))
                    valid.append(row["valid"] in ("1", "true", "True"))
                    values.append([float(row[a]) for a in selected])
                except (ValueError, TypeError) as exc:
                    raise LabFormatError(f"invalid numeric CSV row {number}") from exc
                if len(t) == MAX_BLOCK_SAMPLES:
                    writer.append(t, values, indices, valid, segments)
                    t, values, indices, valid, segments = [], [], [], [], []
            if t:
                writer.append(t, values, indices, valid, segments)
            if file_sha256(source) != before:
                raise LabFormatError("CSV changed while being imported")
    return writer.path


def _wave_metadata(wav, extra):
    if wav.getsampwidth() != 2 or wav.getcomptype() != "NONE" or not 1 <= wav.getnchannels() <= 3:
        raise LabFormatError("WAV import requires uncompressed PCM16, one to three channels")
    rate = wav.getframerate()
    if not 1 <= rate <= 192000:
        raise LabFormatError("WAV rate outside supported import envelope")
    return {**extra, "source_kind": "usb_pcm", "signal_kind": "derived_audio", "units": "PCM16 counts",
            "timebase": "usb_output", "output_rate_hz": rate, "physical_acceptance": "HOLD",
            "index_basis": "output_frame", "source_gap_observability": "unavailable",
            "physical_profile": extra.get("physical_profile", "unknown; PCM has no source-profile header"),
            "measured_rate_hz": extra.get("measured_rate_hz"), "nominal_rate_hz": extra.get("nominal_rate_hz"),
            "output_timing_basis": "WAV frame order; physical/source and host-gap positions are not recoverable from PCM alone",
            "validity_basis": "stored PCM frame present, not proof of valid physical sensor acquisition",
            "calibration": None}


def _append_wav(writer, wav):
    channels, rate, declared = wav.getnchannels(), wav.getframerate(), wav.getnframes()
    cursor = 0
    layout = struct.Struct("<" + "h" * channels)
    while True:
        raw = wav.readframes(MAX_BLOCK_SAMPLES)
        if not raw:
            break
        if len(raw) % layout.size:
            raise LabFormatError("truncated PCM sample frame")
        values = list(layout.iter_unpack(raw))
        indices = list(range(cursor, cursor + len(values)))
        writer.append([i / rate for i in indices], values, indices)
        cursor += len(values)
    if cursor != declared:
        raise LabFormatError("WAV ended before its declared sample count")


def import_wav(source, destination, metadata=None):
    source = Path(source)
    before = file_sha256(source)
    with wave.open(str(source), "rb") as wav:
        meta = _wave_metadata(wav, _metadata(metadata))
        axes = ("audio",) if wav.getnchannels() == 1 else tuple(f"audio{i+1}" for i in range(wav.getnchannels()))
        with SessionWriter(destination, meta, axes) as writer:
            writer.add_attachment(source, "original-derived-pcm")
            _append_wav(writer, wav)
            if file_sha256(source) != before:
                raise LabFormatError("WAV changed while being imported")
    return writer.path


def import_usb_bundle(directory, destination):
    """Import a CM-009 bundle without modifying or upgrading any verdict.

    Both existing evaluator and source audit run on the original manifest. Failed
    captures remain failed; evidence without a WAV is inspectable with zero rows.
    """
    from .usb_qualification import manifest, summarize
    from .usb_acquisition_audit import audit
    directory = Path(directory).resolve()
    destination = Path(destination).resolve()
    if destination.is_relative_to(directory):
        raise LabFormatError("import destination must be outside the sealed USB evidence directory")
    if (directory / "SHA256SUMS.json").is_symlink():
        raise LabFormatError("manifest must be a regular file")
    saved = _read_json(directory / "SHA256SUMS.json")
    if manifest(directory) != saved:
        raise LabFormatError("USB evidence manifest mismatch")
    metadata = _read_json(directory / "metadata.json")
    evaluated = summarize(directory)
    audited = audit(directory)
    config = metadata.get("config", {})
    base = audited.get("capture_evaluation", {})
    policy = config.get("policy")
    physical_profile = ("safe", "medium", "high", "auto")[policy] if type(policy) is int and 0 <= policy < 4 else "unknown"
    extra = {
        "physical_profile": physical_profile, "nominal_rate_hz": None, "measured_rate_hz": None,
        "source_kind": "usb_pcm", "signal_kind": "derived_audio", "units": "PCM16 counts", "timebase": "usb_output",
        "source_gap_observability": "unavailable", "index_basis": "output_frame", "output_rate_hz": 48000,
        "usb_capture_evaluation": evaluated, "usb_acquisition_audit": audited,
        "usb_original_metadata": metadata, "usb_original_manifest": saved,
        "provenance": {"origin": "operator-supplied CM-009 bundle", "independently_verified_physical_capture": False},
        "firmware_identity": {"source_commit": base.get("firmware"), "elf_sha256": base.get("elf_sha256")},
        "physical_acceptance": "HOLD",
    }
    # Source rate may be available as a checked observation. Do not substitute
    # WAV rate or successful-read throughput if it is absent.
    with (directory / "telemetry.jsonl").open("rb") as stream:
        for _ in range(8000):
            line = stream.readline(16385)
            if not line:
                break
            if len(line) > 16384:
                raise LabFormatError("telemetry row too large")
            row = json.loads(line)
            status = row.get("device", {})
            rate = status.get("source_rate_millihz")
            if row.get("phase") == "baseline" and type(rate) is int and rate > 0:
                extra["measured_rate_hz"] = rate / 1000
                break
    wavpath = directory / "capture.wav"
    if wavpath.is_file():
        with wave.open(str(wavpath), "rb") as wav:
            meta = _wave_metadata(wav, extra)
            if wav.getnchannels() != 1 or wav.getframerate() != 48000:
                raise LabFormatError("CM-009 bundle WAV must be 48 kHz mono PCM16")
            with SessionWriter(destination, meta, ("audio",)) as writer:
                for path in sorted(directory.iterdir()):
                    writer.add_attachment(path, "original-usb-bundle")
                _append_wav(writer, wav)
                if manifest(directory) != saved:
                    raise LabFormatError("USB evidence changed during import")
    else:
        extra["evidence_only"] = True
        with SessionWriter(destination, extra, ("audio",)) as writer:
            for path in sorted(directory.iterdir()):
                writer.add_attachment(path, "original-usb-bundle")
            if manifest(directory) != saved:
                raise LabFormatError("USB evidence changed during import")
    return writer.path
