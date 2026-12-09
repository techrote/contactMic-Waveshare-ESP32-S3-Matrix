"""CM-010 indexed, transactional raw recordings; no hardware/NumPy dependency.

One SQLite file represents one generation. Bounded binary sample blocks and
original attachments retain exact bytes and SHA-256 identities. Incomplete
sessions require explicit opt-in. Hashes detect corruption, not authenticity.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import math
import numbers
import os
from pathlib import Path
import shutil
import sqlite3
import struct
import threading
from typing import Sequence
import uuid

SCHEMA = "contactmic.lab.session.v1"
APPLICATION_ID = 0x434D4C42
MAX_BLOCK_SAMPLES = 4096
MAX_LOAD_SAMPLES = 2_000_000
MAX_JSON_BYTES = 1_048_576


class LabFormatError(ValueError):
    """Malformed, incompatible, incomplete or corrupt recording."""


def _json(value):
    try:
        text = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise LabFormatError(f"metadata must be finite JSON: {exc}") from exc
    if len(text.encode()) > MAX_JSON_BYTES:
        raise LabFormatError("metadata/event exceeds 1 MiB")
    return text


def _decode(text):
    if not isinstance(text, str) or len(text.encode()) > MAX_JSON_BYTES:
        raise LabFormatError("invalid or excessive JSON metadata")
    try:
        return json.loads(text, parse_constant=lambda x: (_ for _ in ()).throw(ValueError(x)))
    except (ValueError, TypeError) as exc:
        raise LabFormatError("invalid JSON metadata") from exc


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _axes(axes):
    result = tuple(axes)
    if not 1 <= len(result) <= 3 or any(not isinstance(x, str) or not x or len(x) > 32 for x in result):
        raise LabFormatError("one to three nonempty axis names of at most 32 characters are required")
    if len(set(result)) != len(result):
        raise LabFormatError("axis names must be unique")
    return result


def _metadata(metadata):
    if not isinstance(metadata, dict):
        raise LabFormatError("metadata must be an object")
    result = _decode(_json(metadata))
    if result.get("source_kind") not in {"synthetic", "ble_raw", "usb_pcm", "derived_pcm", "imported_raw"}:
        raise LabFormatError("explicit source_kind is required")
    if result.get("signal_kind") not in {"acceleration_counts", "acceleration_calibrated", "derived_audio"}:
        raise LabFormatError("explicit signal_kind is required")
    if not isinstance(result.get("units"), str) or not result["units"]:
        raise LabFormatError("explicit sample units are required")
    if result["source_kind"] in {"usb_pcm", "derived_pcm"} and result["signal_kind"] != "derived_audio":
        raise LabFormatError("USB/imported PCM is derived audio, never raw acceleration")
    if result.get("timebase") not in {"synthetic", "index_reconstructed", "sensor_timestamp", "usb_output", "audio_output"}:
        raise LabFormatError("an explicit timebase basis is required")
    for key in ("nominal_rate_hz", "measured_rate_hz", "output_rate_hz"):
        value = result.get(key)
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))
                                  or not math.isfinite(value) or value <= 0):
            raise LabFormatError(f"{key} must be positive finite or null")
    return result


@dataclass(slots=True)
class Recording:
    times_s: Sequence[float]
    values: Sequence[Sequence[float]]
    axes: tuple[str, ...] = ("z",)
    source_indices: Sequence[int] | None = None
    valid_mask: Sequence[bool] | None = None
    segment_ids: Sequence[int] | None = None
    metadata: dict = field(default_factory=dict)


def _rows(times, values, axes, indices=None, valid=None, segments=None, *, first_index=0, previous=None):
    count = len(times)
    if len(values) != count:
        raise LabFormatError("timestamps and sample rows differ in length")
    for name, seq in (("source_indices", indices), ("valid_mask", valid), ("segment_ids", segments)):
        if seq is not None and len(seq) != count:
            raise LabFormatError(f"{name} length differs from samples")
    for i in range(count):
        t = float(times[i])
        idx = first_index + i if indices is None else indices[i]
        seg = 0 if segments is None else segments[i]
        ok = True if valid is None else valid[i]
        if isinstance(idx, bool) or not isinstance(idx, numbers.Integral) or not 0 <= idx < 2**64:
            raise LabFormatError("source index must be an unsigned 64-bit integer")
        if isinstance(seg, bool) or not isinstance(seg, numbers.Integral) or not 0 <= seg < 2**32:
            raise LabFormatError("segment id must be an unsigned 32-bit integer")
        if ok not in (False, True, 0, 1):
            raise LabFormatError("validity must be boolean")
        if not math.isfinite(t) or t < 0:
            raise LabFormatError("timestamps must be finite and nonnegative")
        try:
            row = tuple(float(x) for x in values[i])
        except (TypeError, ValueError) as exc:
            raise LabFormatError("each sample must contain one value per axis") from exc
        if len(row) != len(axes) or any(not math.isfinite(x) for x in row):
            raise LabFormatError("samples must have finite values for every axis; use a validity mask")
        if previous is not None:
            pt, pi, ps = previous
            if seg < ps or (seg == ps and (t <= pt or idx <= pi)):
                raise LabFormatError("time/index must increase within each segment; mark resets explicitly")
        previous = t, int(idx), int(seg)
        yield t, int(idx), int(seg), int(bool(ok)), *row


def _layout(axes):
    return struct.Struct("<dQIB" + "d" * len(axes))


def _open(path):
    path = Path(path).resolve()
    if not path.is_file():
        raise FileNotFoundError(path)
    db = None
    try:
        db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 16 * 1024 * 1024)
        if db.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
            raise LabFormatError("recording requires DELETE journaling; a WAL file is not a single-file identity")
        # Verification and every subsequent read share one SQLite snapshot.
        # In DELETE journal mode this also prevents a concurrent writer from
        # committing while the exact source-file hash is being established.
        db.execute("BEGIN")
        if db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
            raise LabFormatError("not a ContactMic laboratory recording")
        if db.execute("PRAGMA user_version").fetchone()[0] != 1:
            raise LabFormatError("unsupported ContactMic laboratory format version")
        return db
    except (sqlite3.Error, LabFormatError) as exc:
        if db is not None:
            db.close()
        raise LabFormatError(str(exc)) from exc


def _header(db):
    row = db.execute("SELECT schema,axes,metadata,status,reason,sample_count FROM session WHERE id=1").fetchone()
    if row is None or row[0] != SCHEMA or row[3] not in {"open", "complete", "interrupted"}:
        raise LabFormatError("invalid session header")
    if not isinstance(row[5], int) or row[5] < 0:
        raise LabFormatError("invalid sample count")
    return _axes(_decode(row[1])), _metadata(_decode(row[2])), row[3], row[4], row[5]


def _seal(db):
    digest = hashlib.sha256()
    for query in (
        "SELECT schema,axes,metadata,status,reason,sample_count FROM session WHERE id=1",
        "SELECT id,n,sha256 FROM blocks ORDER BY id",
        "SELECT id,kind,sha256 FROM events ORDER BY id",
        "SELECT id,label,name,size,sha256 FROM attachments ORDER BY id",
    ):
        for row in db.execute(query):
            digest.update((_json(row) + "\n").encode())
    return digest.hexdigest()


class SessionWriter:
    """One generation; atomic block/count commits; no overwrite or append-reopen."""
    def __init__(self, path, metadata, axes=("z",)):
        self.path = Path(path).resolve()
        self.axes = _axes(axes)
        self.metadata = _metadata(metadata)
        self.metadata.setdefault("session_id", str(uuid.uuid4()))
        self.metadata.setdefault("created_utc", datetime.now(timezone.utc).isoformat())
        self.metadata["physical_acceptance"] = "HOLD"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        self.lock = threading.RLock()
        self.closed, self.count, self.previous = False, 0, None
        self.db = sqlite3.connect(self.path, timeout=5, check_same_thread=False)
        try:
            self.db.executescript(f"""
                PRAGMA application_id={APPLICATION_ID}; PRAGMA user_version=1;
                PRAGMA journal_mode=DELETE; PRAGMA synchronous=FULL;
                CREATE TABLE session(id INTEGER PRIMARY KEY CHECK(id=1),schema TEXT NOT NULL,
                    axes TEXT NOT NULL,metadata TEXT NOT NULL,status TEXT NOT NULL,reason TEXT,sample_count INTEGER NOT NULL);
                CREATE TABLE blocks(id INTEGER PRIMARY KEY,n INTEGER NOT NULL,data BLOB NOT NULL,sha256 TEXT NOT NULL);
                CREATE TABLE events(id INTEGER PRIMARY KEY,kind TEXT NOT NULL,payload TEXT NOT NULL,sha256 TEXT NOT NULL);
                CREATE TABLE attachments(id INTEGER PRIMARY KEY,label TEXT NOT NULL,name TEXT NOT NULL,size INTEGER NOT NULL,sha256 TEXT NOT NULL);
                CREATE TABLE attachment_chunks(attachment_id INTEGER NOT NULL,seq INTEGER NOT NULL,data BLOB NOT NULL,
                    PRIMARY KEY(attachment_id,seq));
                CREATE TABLE seal(sha256 TEXT NOT NULL);
            """)
            with self.db:
                self.db.execute("INSERT INTO session VALUES(1,?,?,?,?,?,0)",
                                (SCHEMA, _json(self.axes), _json(self.metadata), "open", None))
        except BaseException:
            self.db.close()
            self.closed = True
            raise

    def _active(self):
        if self.closed:
            raise LabFormatError("session is closed and cannot be modified")

    def update_metadata(self, additions):
        with self.lock:
            self._active()
            if self.count:
                raise LabFormatError("sample interpretation cannot change after acquisition starts")
            merged = _metadata({**self.metadata, **additions})
            merged["physical_acceptance"] = "HOLD"
            with self.db:
                self.db.execute("UPDATE session SET metadata=? WHERE id=1", (_json(merged),))
            self.metadata = merged

    def append(self, times_s, values, source_indices=None, valid_mask=None, segment_ids=None):
        with self.lock:
            self._active()
            if not 0 < len(times_s) <= MAX_BLOCK_SAMPLES:
                raise LabFormatError(f"append requires 1..{MAX_BLOCK_SAMPLES} samples")
            rows = list(_rows(times_s, values, self.axes, source_indices, valid_mask, segment_ids,
                              first_index=self.count, previous=self.previous))
            layout = _layout(self.axes)
            data = b"".join(layout.pack(*row) for row in rows)
            with self.db:
                self.db.execute("INSERT INTO blocks(n,data,sha256) VALUES(?,?,?)", (len(rows), data, _hash(data)))
                self.db.execute("UPDATE session SET sample_count=sample_count+? WHERE id=1", (len(rows),))
            self.count += len(rows)
            self.previous = rows[-1][:3]

    def add_event(self, kind, payload):
        if not isinstance(kind, str) or not kind or len(kind) > 64:
            raise LabFormatError("event kind must be 1..64 characters")
        text = _json(payload)
        with self.lock:
            self._active()
            with self.db:
                self.db.execute("INSERT INTO events(kind,payload,sha256) VALUES(?,?,?)",
                                (kind, text, _hash(text.encode())))

    def add_attachment(self, path, label="original"):
        path = Path(path)
        if path.resolve() == self.path:
            raise LabFormatError("cannot attach a session to itself")
        if not isinstance(label, str) or not label or len(label) > 128:
            raise LabFormatError("invalid attachment label")
        if not path.is_file() or path.stat().st_size > 2**31:
            raise LabFormatError("attachment must be a file of at most 2 GiB")
        with self.lock:
            self._active()
            digest, total = hashlib.sha256(), 0
            with self.db, path.open("rb") as stream:
                ident = self.db.execute("INSERT INTO attachments(label,name,size,sha256) VALUES(?,?,0,'')",
                                        (label, path.name)).lastrowid
                for seq, block in enumerate(iter(lambda: stream.read(1024 * 1024), b"")):
                    total += len(block)
                    if total > 2**31:
                        raise LabFormatError("attachment grew beyond 2 GiB")
                    digest.update(block)
                    self.db.execute("INSERT INTO attachment_chunks VALUES(?,?,?)", (ident, seq, block))
                self.db.execute("UPDATE attachments SET size=?,sha256=? WHERE id=?", (total, digest.hexdigest(), ident))
            return {"name": path.name, "size": total, "sha256": digest.hexdigest()}

    def finalize(self):
        with self.lock:
            self._active()
            with self.db:
                self.db.execute("UPDATE session SET status='complete' WHERE id=1")
                self.db.execute("INSERT INTO seal VALUES(?)", (_seal(self.db),))
            self.db.close()
            self.closed = True
        return self.path

    def abort(self, reason="interrupted"):
        with self.lock:
            if self.closed:
                return
            try:
                with self.db:
                    self.db.execute("UPDATE session SET status='interrupted',reason=? WHERE id=1", (str(reason)[:4096],))
            finally:
                self.db.close()
                self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, kind, exc, tb):
        if not self.closed:
            if kind is None:
                self.finalize()
            else:
                self.abort(f"{kind.__name__}: {exc}")


def inspect_recording(path):
    db = _open(path)
    try:
        axes, metadata, status, reason, count = _header(db)
        return {"schema": SCHEMA, "path": str(Path(path).resolve()), "axes": list(axes), "metadata": metadata,
                "status": status, "reason": reason, "sample_count": count, "integrity": "not_checked",
                "attachments": [dict(zip(("name", "size", "sha256"), row)) for row in
                                db.execute("SELECT name,size,sha256 FROM attachments ORDER BY id")]}
    except sqlite3.Error as exc:
        raise LabFormatError(str(exc)) from exc
    finally:
        db.close()


def _iter_blocks(db, axes):
    layout, previous, expected_id = _layout(axes), None, 1
    for ident, count, data, digest in db.execute("SELECT id,n,data,sha256 FROM blocks ORDER BY id"):
        if ident != expected_id or not isinstance(count, int) or not 1 <= count <= MAX_BLOCK_SAMPLES:
            raise LabFormatError("invalid sample block order/count")
        expected_id += 1
        if not isinstance(data, bytes) or len(data) != count * layout.size or _hash(data) != digest:
            raise LabFormatError("sample block length/hash mismatch")
        rows = list(layout.iter_unpack(data))
        t, indices, segments, valid = ([row[c] for row in rows] for c in range(4))
        values = [row[4:] for row in rows]
        checked = list(_rows(t, values, axes, indices, valid, segments, previous=previous))
        previous = checked[-1][:3]
        yield Recording(t, values, axes, indices, [bool(v) for v in valid], segments, {})


def _verify(db, *, allow_incomplete=False):
    axes, metadata, status, reason, count = _header(db)
    if status != "complete" and not allow_incomplete:
        raise LabFormatError("incomplete recording; explicitly allow incomplete evidence to inspect its committed prefix")
    if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        raise LabFormatError("SQLite integrity check failed")
    observed = sum(len(block.times_s) for block in _iter_blocks(db, axes))
    if observed != count:
        raise LabFormatError("committed sample count does not match blocks")
    for kind, payload, digest in db.execute("SELECT kind,payload,sha256 FROM events ORDER BY id"):
        _decode(payload)
        if _hash(payload.encode()) != digest or not kind:
            raise LabFormatError("event hash mismatch")
    attachments = []
    for ident, name, size, expected in db.execute("SELECT id,name,size,sha256 FROM attachments ORDER BY id"):
        digest, total, seq = hashlib.sha256(), 0, 0
        for n, block in db.execute("SELECT seq,data FROM attachment_chunks WHERE attachment_id=? ORDER BY seq", (ident,)):
            if n != seq or not isinstance(block, bytes) or len(block) > 1024 * 1024:
                raise LabFormatError("malformed attachment chunks")
            seq += 1
            total += len(block)
            digest.update(block)
        if total != size or digest.hexdigest() != expected:
            raise LabFormatError("original attachment identity mismatch")
        attachments.append({"name": name, "size": size, "sha256": expected})
    if status == "complete" and db.execute("SELECT sha256 FROM seal").fetchall() != [(_seal(db),)]:
        raise LabFormatError("recording seal does not match metadata/content inventory")
    return {"schema": SCHEMA, "status": status, "reason": reason, "sample_count": observed,
            "axes": list(axes), "metadata": metadata, "integrity": "verified",
            "physical_acceptance": "HOLD", "attachments": attachments}


def verify_recording(path, *, allow_incomplete=False):
    db = _open(path)
    try:
        return _verify(db, allow_incomplete=allow_incomplete)
    except sqlite3.Error as exc:
        raise LabFormatError(str(exc)) from exc
    finally:
        db.close()


def iter_recording_blocks(path, *, allow_incomplete=False):
    db = _open(path)
    try:
        info = _verify(db, allow_incomplete=allow_incomplete)
        for block in _iter_blocks(db, tuple(info["axes"])):
            block.metadata = {**info["metadata"], "recording_status": info["status"],
                              "recording_reason": info["reason"]}
            yield block
    finally:
        db.close()


def load_recording(path, *, start_s=None, end_s=None, max_samples=MAX_LOAD_SAMPLES, allow_incomplete=False):
    if not isinstance(max_samples, int) or not 1 <= max_samples <= MAX_LOAD_SAMPLES:
        raise LabFormatError(f"max_samples must be 1..{MAX_LOAD_SAMPLES}; use streaming for larger sessions")
    for value in (start_s, end_s):
        if value is not None and (not math.isfinite(value) or value < 0):
            raise LabFormatError("selection times must be finite and nonnegative")
    if start_s is not None and end_s is not None and end_s <= start_s:
        raise LabFormatError("selection end must exceed start")
    db = _open(path)
    try:
        info = _verify(db, allow_incomplete=allow_incomplete)
        source_hash = file_sha256(path)
        axes = tuple(info["axes"])
        metadata = {**info["metadata"], "recording_status": info["status"], "recording_reason": info["reason"],
                    "original_file": str(Path(path).resolve()), "original_file_sha256": source_hash,
                    "selection": {"start_s": start_s, "end_s": end_s}}
        result = Recording([], [], axes, [], [], [], metadata)
        for block in _iter_blocks(db, axes):
            for i, t in enumerate(block.times_s):
                if (start_s is not None and t < start_s) or (end_s is not None and t >= end_s):
                    continue
                if len(result.times_s) >= max_samples:
                    raise LabFormatError("selection exceeds sample limit; select a shorter interval or stream blocks")
                result.times_s.append(t)
                result.values.append(block.values[i])
                result.source_indices.append(block.source_indices[i])
                result.valid_mask.append(block.valid_mask[i])
                result.segment_ids.append(block.segment_ids[i])
        if file_sha256(path) != source_hash:
            raise LabFormatError("recording bytes changed during snapshot read")
        return result
    finally:
        db.close()


def save_recording(path, recording):
    with SessionWriter(path, recording.metadata, recording.axes) as writer:
        for first in range(0, len(recording.times_s), MAX_BLOCK_SAMPLES):
            end = first + MAX_BLOCK_SAMPLES
            cut = lambda seq: None if seq is None else seq[first:end]
            writer.append(recording.times_s[first:end], recording.values[first:end],
                          cut(recording.source_indices), cut(recording.valid_mask), cut(recording.segment_ids))
    return writer.path


def iter_events(path, *, after_id=0, allow_incomplete=True):
    """Stream verified event rows from one snapshot; IDs support pagination."""
    if type(after_id) is not int or after_id < 0:
        raise LabFormatError("after_id must be a nonnegative integer")
    db = _open(path)
    try:
        _verify(db, allow_incomplete=allow_incomplete)
        for ident, kind, payload in db.execute(
                "SELECT id,kind,payload FROM events WHERE id>? ORDER BY id", (after_id,)):
            yield {"id": ident, "kind": kind, "payload": _decode(payload)}
    finally:
        db.close()


def read_events(path, *, after_id=0, limit=10000, max_bytes=16 * 1024 * 1024):
    """Read a bounded page; resume with the final returned id as after_id."""
    if type(limit) is not int or not 1 <= limit <= 10000:
        raise LabFormatError("event page limit must be 1..10000")
    if type(max_bytes) is not int or not 1024 <= max_bytes <= 16 * 1024 * 1024:
        raise LabFormatError("event page byte budget must be 1 KiB..16 MiB")
    rows = iter_events(path, after_id=after_id)
    try:
        result, size = [], 0
        for row in rows:
            cost = len(json.dumps(row, separators=(",", ":"), allow_nan=False).encode())
            if size + cost > max_bytes:
                if not result:
                    raise LabFormatError("single event exceeds requested page byte budget")
                break
            result.append(row)
            size += cost
            if len(result) == limit:
                break
        return result
    finally:
        rows.close()


def extract_attachment(path, name, destination):
    db = _open(path)
    try:
        _verify(db, allow_incomplete=True)
        entries = db.execute("SELECT id FROM attachments WHERE name=?", (name,)).fetchall()
        if len(entries) != 1:
            raise LabFormatError("attachment name is missing or ambiguous")
        with Path(destination).open("xb") as output:
            for (data,) in db.execute("SELECT data FROM attachment_chunks WHERE attachment_id=? ORDER BY seq", entries[0]):
                output.write(data)
    finally:
        db.close()


def recover_recording(path, destination):
    """Recover a copied SQLite rollback journal; never modify the source attempt.

    Call only after the capture owner has stopped. The original file/journal
    hashes are retained. Recovery remains interrupted, never a completed capture.
    """
    path, destination = Path(path).resolve(), Path(destination).resolve()
    if path == destination:
        raise LabFormatError("recovery requires a different destination")
    destination.parent.mkdir(parents=True, exist_ok=True)
    journal = Path(str(path) + "-journal")
    journal_existed = journal.is_file()
    identities = {"source_file_sha256": file_sha256(path),
                  "source_journal_sha256": file_sha256(journal) if journal_existed else None}

    def unchanged():
        return (file_sha256(path) == identities["source_file_sha256"]
                and journal.is_file() == journal_existed
                and (not journal_existed or file_sha256(journal) == identities["source_journal_sha256"]))

    with path.open("rb") as source, destination.open("xb") as target:
        shutil.copyfileobj(source, target, 1024 * 1024)
        target.flush()
        os.fsync(target.fileno())
    if file_sha256(destination) != identities["source_file_sha256"]:
        raise LabFormatError("source changed during recovery copy; stop the capture owner first")
    if journal_existed:
        copied_journal = Path(str(destination) + "-journal")
        with journal.open("rb") as source, copied_journal.open("xb") as target:
            shutil.copyfileobj(source, target, 1024 * 1024)
            target.flush()
            os.fsync(target.fileno())
        if file_sha256(copied_journal) != identities["source_journal_sha256"]:
            raise LabFormatError("journal changed during recovery copy; stop the capture owner first")
    if not unchanged():
        raise LabFormatError("source/journal changed during recovery; stop the capture owner first")
    db = sqlite3.connect(destination)
    try:
        if db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
            raise LabFormatError("not a ContactMic recording")
        axes, meta, status, reason, count = _header(db)
        if status == "complete":
            raise LabFormatError("complete recordings do not need recovery")
        with db:
            db.execute("UPDATE session SET status='interrupted',reason=? WHERE id=1",
                       ("explicit recovery of committed prefix; original attempt retained",))
            text = _json(identities)
            db.execute("INSERT INTO events(kind,payload,sha256) VALUES('recovery',?,?)", (text, _hash(text.encode())))
    finally:
        db.close()
    verify_recording(destination, allow_incomplete=True)
    if not unchanged():
        raise LabFormatError("source/journal changed during recovery; stop the capture owner first")
    return destination
