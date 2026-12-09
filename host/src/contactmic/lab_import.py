"""Explicit, provenance-preserving imports. No device access or synthetic fallback."""
from __future__ import annotations
import csv
import hashlib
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


def _metadata_input(value):
    if value is None or isinstance(value, dict):
        return _metadata(value), None, None
    path = Path(value)
    if path.stat().st_size > 1048576:
        raise LabFormatError("metadata exceeds 1 MiB")
    raw = path.read_bytes()
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise LabFormatError("metadata must be a JSON object")
    return parsed, path, hashlib.sha256(raw).hexdigest()


def _attach_metadata(writer, path, expected_hash):
    if path is not None and writer.add_attachment(path, "original-metadata")["sha256"] != expected_hash:
        raise LabFormatError("metadata changed during import")


def import_csv(source, destination, metadata=None, axes=None):
    """CSV schema: time_s,source_index,segment_id,valid,x/y/z (any axis subset).

    A sidecar/metadata object must explicitly identify units and timebase. Missing
    source intervals are index jumps, never padded rows. Original bytes retained.
    """
    source = Path(source)
    supplied, metadata_path, metadata_hash = _metadata_input(metadata)
    if not supplied:
        sidecar = Path(str(source) + ".json")
        if not sidecar.is_file():
            raise LabFormatError("raw CSV import requires explicit metadata or a .csv.json sidecar")
        supplied, metadata_path, metadata_hash = _metadata_input(sidecar)
    meta = {**supplied, "physical_acceptance": "HOLD"}
    meta.setdefault("source_kind", "imported_raw")
    meta.setdefault("provenance", {"origin": "operator-supplied CSV", "identity_verified": False})
    before = file_sha256(source)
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
        with SessionWriter(destination, meta, selected) as writer:
            if writer.add_attachment(source, "original-csv")["sha256"] != before:
                raise LabFormatError("CSV changed before parsing")
            _attach_metadata(writer, metadata_path, metadata_hash)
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


def _wave_metadata(wav, extra, *, usb_bundle=False):
    if wav.getsampwidth() != 2 or wav.getcomptype() != "NONE" or not 1 <= wav.getnchannels() <= 3:
        raise LabFormatError("WAV import requires uncompressed PCM16, one to three channels")
    rate = wav.getframerate()
    if not 1 <= rate <= 192000:
        raise LabFormatError("WAV rate outside supported import envelope")
    synthetic = extra.get("source_kind") == "synthetic" and not usb_bundle
    kind = "usb_pcm" if usb_bundle else "synthetic" if synthetic else "derived_pcm"
    basis = "usb_output" if usb_bundle else "synthetic" if synthetic else "audio_output"
    return {**extra, "source_kind": kind, "signal_kind": "derived_audio", "units": "pcm16",
            "timebase": basis, "output_rate_hz": rate, "physical_acceptance": "HOLD",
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
        supplied, metadata_path, metadata_hash = _metadata_input(metadata)
        meta = _wave_metadata(wav, supplied)
        axes = ("audio",) if wav.getnchannels() == 1 else tuple(f"audio{i+1}" for i in range(wav.getnchannels()))
        with SessionWriter(destination, meta, axes) as writer:
            if writer.add_attachment(source, "original-derived-pcm")["sha256"] != before:
                raise LabFormatError("WAV changed before parsing")
            _attach_metadata(writer, metadata_path, metadata_hash)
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
        "source_kind": "usb_pcm", "signal_kind": "derived_audio", "units": "pcm16", "timebase": "usb_output",
        "source_gap_observability": "unavailable", "index_basis": "output_frame", "output_rate_hz": 48000,
        "usb_capture_evaluation": evaluated, "usb_acquisition_audit": audited,
        "usb_original_metadata": metadata, "usb_original_manifest": saved,
        "provenance": {"origin": "operator-supplied CM-009 bundle", "independently_verified_physical_capture": False},
        "firmware_identity": {"source_commit": base.get("firmware"), "elf_sha256": base.get("elf_sha256")},
        "physical_acceptance": "HOLD",
    }
    # Only the existing source-window evaluator may establish the displayed
    # measured source rate. Rejected/unvalidated rows remain in the originals.
    checked_rate = base.get("source_rate_millihz")
    if type(checked_rate) is int and checked_rate > 0:
        extra["measured_rate_hz"] = checked_rate / 1000
    coherent_generation = base.get("generation") is not None and base.get("boot_id") is not None
    wavpath = directory / "capture.wav"
    if wavpath.is_file() and coherent_generation:
        with wave.open(str(wavpath), "rb") as wav:
            meta = _wave_metadata(wav, extra, usb_bundle=True)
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
        extra["evidence_only_reason"] = "no WAV or no validated, coherent source generation; original files retained"
        with SessionWriter(destination, extra, ("audio",)) as writer:
            for path in sorted(directory.iterdir()):
                writer.add_attachment(path, "original-usb-bundle")
            if manifest(directory) != saved:
                raise LabFormatError("USB evidence changed during import")
    return writer.path
