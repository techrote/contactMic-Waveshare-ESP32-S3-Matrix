"""Reproducible report ZIPs containing exact source bytes and explicit indices."""
from __future__ import annotations
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import uuid
import zipfile

from . import __version__
from .lab_session import file_sha256, verify_recording, iter_recording_blocks, LabFormatError


def _json(data):
    return (json.dumps(data, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")


def _entry(name):
    item = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
    item.compress_type = zipfile.ZIP_DEFLATED
    item.external_attr = 0o100644 << 16
    return item


def export_report(recording_path, destination, *, analysis=None, settings=None,
                  markers=None, allow_incomplete=False):
    """Atomic no-overwrite publish; source remains untouched on any failure."""
    source, target = Path(recording_path).resolve(), Path(destination).resolve()
    if source == target:
        raise LabFormatError("export must not replace its raw recording")
    source_hash = file_sha256(source)
    verified = verify_recording(source, allow_incomplete=allow_incomplete)
    if file_sha256(source) != source_hash:
        raise LabFormatError("source changed while verifying export identity")
    if analysis is not None and not isinstance(analysis, dict):
        raise LabFormatError("analysis must be an object")
    provenance = (analysis or {}).get("provenance", {})
    if not isinstance(provenance, dict):
        raise LabFormatError("analysis provenance must be an object")
    analysis_hash = provenance.get("recording_sha256")
    if analysis_hash is not None and analysis_hash != source_hash:
        raise LabFormatError("analysis belongs to a different recording hash")
    analysis_binding = "matched_source_sha256" if analysis_hash else "unbound_external" if analysis else "no_analysis"
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise FileExistsError(target)
    stage = target.with_name(target.name + "." + uuid.uuid4().hex + ".partial")
    inventory = {}

    def add_bytes(archive, name, data):
        archive.writestr(_entry(name), data)
        inventory[name] = {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}

    try:
        with zipfile.ZipFile(stage, "x", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
            digest, count = hashlib.sha256(), 0
            with source.open("rb") as raw, archive.open(_entry("raw/source.cmlab"), "w", force_zip64=True) as output:
                for block in iter(lambda: raw.read(1024 * 1024), b""):
                    digest.update(block)
                    count += len(block)
                    output.write(block)
            if digest.hexdigest() != source_hash:
                raise LabFormatError("source changed during report export")
            inventory["raw/source.cmlab"] = {"sha256": digest.hexdigest(), "bytes": count}
            receipt = {"schema": "contactmic.lab.export.v1", "host_version": __version__,
                       "source_sha256": source_hash, "recording": verified,
                       "physical_acceptance": "HOLD", "source_type": verified["metadata"]["source_kind"],
                       "analysis_is_derived": True, "analysis_binding": analysis_binding,
                       "analysis_selection": provenance.get("selection"),
                       "limits": "source/output rates, calibration basis, missing intervals and incomplete verdicts are retained"}
            add_bytes(archive, "receipt.json", _json(receipt))
            add_bytes(archive, "analysis.json", _json(analysis or {}))
            add_bytes(archive, "settings.json", _json(settings or {}))
            add_bytes(archive, "markers.json", _json(markers or []))
            digest, size = hashlib.sha256(), 0
            with archive.open(_entry("raw/samples.csv"), "w", force_zip64=True) as output:
                def csv_rows(rows):
                    nonlocal size
                    text = io.StringIO(newline="")
                    csv.writer(text, lineterminator="\n").writerows(rows)
                    raw = text.getvalue().encode()
                    digest.update(raw)
                    size += len(raw)
                    output.write(raw)
                csv_rows([["time_s", "source_index", "segment_id", "valid", *verified["axes"]]])
                for block in iter_recording_blocks(source, allow_incomplete=allow_incomplete):
                    csv_rows([[format(t, ".17g"), block.source_indices[i], block.segment_ids[i],
                               int(block.valid_mask[i]), *[format(v, ".17g") for v in block.values[i]]]
                              for i, t in enumerate(block.times_s)])
            inventory["raw/samples.csv"] = {"sha256": digest.hexdigest(), "bytes": size}
            archive.writestr(_entry("SHA256SUMS.json"), _json(inventory))
        if file_sha256(source) != source_hash:
            raise LabFormatError("source changed before export could be sealed")
        with stage.open("rb+") as handle:
            os.fsync(handle.fileno())
        # link() publishes the completed file atomically and refuses an existing
        # destination on Windows/NTFS and POSIX. Unsupported filesystems fail
        # explicitly instead of falling back to an overwrite race.
        os.link(stage, target)
        stage.unlink()
    except BaseException:
        if stage.exists():
            stage.unlink()
        raise
    return target


def verify_export(path):
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)) or "SHA256SUMS.json" not in names:
            raise LabFormatError("duplicate entries or missing export manifest")
        manifest_info = archive.getinfo("SHA256SUMS.json")
        if manifest_info.file_size > 1048576:
            raise LabFormatError("export manifest exceeds size bound")
        manifest = json.loads(archive.read("SHA256SUMS.json"))
        if not isinstance(manifest, dict) or set(names) != set(manifest) | {"SHA256SUMS.json"}:
            raise LabFormatError("export inventory mismatch")
        for name, expected in manifest.items():
            if name.startswith("/") or ".." in Path(name).parts or "\\" in name:
                raise LabFormatError("unsafe export member")
            digest, size = hashlib.sha256(), 0
            with archive.open(name) as entry:
                for block in iter(lambda: entry.read(1024 * 1024), b""):
                    digest.update(block)
                    size += len(block)
                    if size > 4 * 1024**3:
                        raise LabFormatError("export member exceeds 4 GiB verification envelope")
            if digest.hexdigest() != expected.get("sha256") or size != expected.get("bytes"):
                raise LabFormatError(f"export hash mismatch: {name}")
    return {"schema": "contactmic.lab.export-verification.v1", "integrity": "verified",
            "files": len(manifest), "physical_acceptance": "HOLD"}
