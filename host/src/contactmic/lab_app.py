"""Offline-first local ContactMic laboratory; imports and launch open no devices."""
from __future__ import annotations

import argparse
from collections import OrderedDict
from copy import deepcopy
from dataclasses import fields
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import math
import mimetypes
import os
from pathlib import Path
import secrets
import shutil
import sys
import threading
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
import uuid
import webbrowser

from . import __version__
from .lab_tasks import JobContext, JobController, LabBusyError

MAX_BODY_BYTES = 64 * 1024
MAX_ANALYSIS_SAMPLES = 2_000_000
MAX_MARKERS = 2000
ASSETS = Path(__file__).with_name("lab_assets")


def _finite(value, name, low=None, high=None):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a finite number")
    value = float(value)
    if not math.isfinite(value) or (low is not None and value < low) or (high is not None and value > high):
        raise ValueError(f"{name} is outside its supported range")
    return value


def _sha256(path, context=None):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while block := stream.read(1024 * 1024):
            if context is not None:
                context.check_cancelled()
            digest.update(block)
    return digest.hexdigest()


def _json_bytes(value):
    return (json.dumps(value, allow_nan=False, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def _atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".partial-" + uuid.uuid4().hex)
    try:
        with temporary.open("xb") as stream:
            stream.write(_json_bytes(value))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class LabService:
    """Bounded views and one worker; no GUI callbacks run on a capture owner."""
    def __init__(self, workspace: Path):
        self.workspace = Path(workspace).expanduser().resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.jobs = JobController()
        self._lock = threading.Lock()
        self._views = OrderedDict()
        self._artifacts = OrderedDict()
        self._comparison = None
        self._devices = None
        self._revision = 0

    def snapshot(self, since=None):
        with self._lock:
            if since is not None and since == self._revision:
                return {"revision": self._revision, "jobs": self.jobs.snapshot()}
            state = deepcopy({"schema": "contactmic.lab.app.v1", "version": __version__,
                "revision": self._revision, "workspace": str(self.workspace),
                "sessions": list(self._views.values()), "comparison": self._comparison, "devices": self._devices,
                "artifacts": [{"id": key, "name": path.name} for key, path in self._artifacts.items()]})
        state["jobs"] = self.jobs.snapshot()
        state["analysis_available"] = importlib.util.find_spec("numpy") is not None
        state["disposition"] = {"software": "Experimental / Draft / HOLD", "hardware": "USB acquisition timing blocked; BLE hardware held",
                                "physical_acceptance": False, "launch_accesses_hardware": False}
        return state

    def _selection(self, request):
        selection = request.get("selection") or {}
        if not isinstance(selection, dict):
            raise ValueError("selection must be an object")
        start, end = selection.get("start_s"), selection.get("end_s")
        start = None if start in (None, "") else _finite(start, "selection start")
        end = None if end in (None, "") else _finite(end, "selection end")
        if start is not None and end is not None and end <= start:
            raise ValueError("selection end must be later than its start")
        return start, end

    def _view(self, ident):
        with self._lock:
            if ident not in self._views:
                raise ValueError("Recording no longer open; reopen its .cmlab file")
            return deepcopy(self._views[ident])

    def _recording(self, path, request):
        from .lab_session import load_recording
        start, end = self._selection(request)
        return load_recording(path, start_s=start, end_s=end, max_samples=MAX_ANALYSIS_SAMPLES,
                              allow_incomplete=bool(request.get("allow_incomplete", False)))

    def _analyze(self, recording, request):
        from .lab_analysis import AnalysisConfig, analyze_recording
        settings = request.get("analysis_config") or {}
        if not isinstance(settings, dict) or set(settings) - {x.name for x in fields(AnalysisConfig)}:
            raise ValueError("Unsupported analysis settings")
        if len(recording.times_s) == 0:
            metadata = recording.metadata
            file_hash = metadata.get("original_file_sha256")
            provenance = {"recording_sha256": file_hash, "original_file": metadata.get("original_file"),
                "selection": deepcopy(metadata.get("selection")), "recording_status": metadata.get("recording_status"),
                "binding": "caller_declared_file_sha256" if file_hash else "unbound_in_memory_recording",
                "source_identity": {key: deepcopy(metadata[key]) for key in (
                    "source_kind", "signal_kind", "physical_profile", "timebase", "firmware_identity",
                    "device_session_id", "prepared_status", "configuration", "fixture", "provenance") if key in metadata}}
            return {"schema": "contactmic.lab.analysis.v1", "config": settings, "axes": {}, "provenance": provenance,
                "source": {"kind": metadata["source_kind"], "signal_kind": metadata["signal_kind"],
                    "units": metadata["units"], "timebase": metadata["timebase"],
                    "basis": "evidence-only recording; no waveform observations",
                    "physical_profile": metadata.get("physical_profile"),
                    "source_rate_hz": metadata.get("measured_rate_hz"),
                    "nominal_source_rate_hz": metadata.get("nominal_rate_hz"),
                    "audio_rate_hz": metadata.get("output_rate_hz")},
                "timing": {"sample_rows": 0, "analysis_rate_hz": None}, "cross_axis": {},
                "limitations": ["No waveform samples are available. Original failed evidence is retained."]}
        return analyze_recording(recording, AnalysisConfig(**settings))

    def _annotation_path(self, source_hash):
        return self.workspace / "annotations" / (source_hash + ".json")

    def _open(self, path, request, context):
        from .lab_session import inspect_recording
        path = Path(path).expanduser().resolve()
        context.progress("Validating raw session and byte identity")
        source_hash = _sha256(path, context)
        inspection = inspect_recording(path)
        recording = self._recording(path, request)
        loaded_hash = recording.metadata.get("original_file_sha256")
        if loaded_hash is not None and loaded_hash != source_hash:
            raise ValueError("Raw session changed while opening; retry from its current identity")
        context.check_cancelled()
        context.progress("Analyzing valid contiguous source segments")
        analysis = self._analyze(recording, request)
        context.check_cancelled()
        ident = hashlib.sha256((str(path) + "\0" + source_hash).encode()).hexdigest()[:24]
        annotations = {"markers": []}
        notes = self._annotation_path(source_hash)
        if notes.exists():
            if notes.stat().st_size > MAX_BODY_BYTES * 8:
                raise ValueError("Annotation file exceeds the bounded size")
            annotations = json.loads(notes.read_text(encoding="utf-8"))
            if not isinstance(annotations, dict) or annotations.get("source_sha256") != source_hash:
                raise ValueError("Annotation source identity mismatch")
        view = {"id": ident, "path": str(path), "name": path.name, "source_sha256": source_hash,
            "metadata": recording.metadata, "inspection": inspection, "analysis": analysis,
            "selection": dict(request.get("selection") or {}), "analysis_config": dict(request.get("analysis_config") or {}),
            "markers": annotations.get("markers", []), "allow_incomplete": bool(request.get("allow_incomplete", False)),
            "derived": None, "event_comparison": None, "harmonics": None}
        with self._lock:
            self._views[ident] = view
            self._views.move_to_end(ident)
            while len(self._views) > 2:
                self._views.popitem(last=False)
            self._comparison = None
            self._revision += 1
        return {"session_id": ident, "path": str(path), "source_sha256": source_hash}

    def _demo(self, request, context):
        from .lab_fixtures import make_fixture
        from .lab_session import save_recording
        fixture = str(request.get("fixture", "tones"))
        duration = _finite(request.get("duration_s", 8), "demo duration", 0.1, 120)
        rate = _finite(request.get("rate_hz", 1024), "synthetic sample rate", 100, 8000)
        seed = int(request.get("seed", 7))
        if not 0 <= seed <= 0xffffffff:
            raise ValueError("seed must be an unsigned 32-bit integer")
        context.progress("Generating explicitly synthetic ground truth")
        recording = make_fixture(fixture, duration_s=duration, rate_hz=rate, seed=seed)
        context.check_cancelled()
        directory = self.workspace / "recordings"
        directory.mkdir(exist_ok=True)
        path = directory / f"synthetic-{fixture}-{uuid.uuid4().hex[:12]}.cmlab"
        save_recording(path, recording)
        return self._open(path, request, context)

    def _markers(self, request, context):
        view = self._view(str(request.get("session_id", "")))
        markers = request.get("markers")
        if not isinstance(markers, list) or len(markers) > MAX_MARKERS:
            raise ValueError(f"markers must be a list with at most {MAX_MARKERS} entries")
        validated = []
        for row in markers:
            if not isinstance(row, dict):
                raise ValueError("Each marker needs time_s and label")
            stamp = _finite(row.get("time_s"), "marker time")
            label = str(row.get("label", "")).strip()
            segment = row.get("segment_id")
            if not label or len(label) > 200:
                raise ValueError("Marker labels need 1..200 characters")
            if segment is not None and (type(segment) is not int or segment < 0):
                raise ValueError("marker segment_id must be a nonnegative integer")
            validated.append({"time_s": stamp, "label": label, "segment_id": segment})
        context.check_cancelled()
        _atomic_json(self._annotation_path(view["source_sha256"]), {
            "schema": "contactmic.lab.annotations.v1", "source_sha256": view["source_sha256"], "markers": validated})
        with self._lock:
            self._views[view["id"]]["markers"] = validated
            self._revision += 1
        return {"session_id": view["id"], "markers": len(validated), "raw_modified": False}

    def _artifact(self, path):
        ident = secrets.token_urlsafe(18)
        with self._lock:
            self._artifacts[ident] = Path(path).resolve()
            while len(self._artifacts) > 32:
                self._artifacts.popitem(last=False)
            self._revision += 1
        return ident

    def artifact_path(self, ident):
        with self._lock:
            path = self._artifacts.get(ident)
        if path is None or not path.is_file():
            raise FileNotFoundError("Artifact unavailable; export the session again")
        return path

    def _export(self, request, context):
        from .lab_export import export_report
        view = self._view(str(request.get("session_id", "")))
        source = Path(view["path"])
        if _sha256(source, context) != view["source_sha256"]:
            raise ValueError("Raw session changed after analysis; reopen before export")
        directory = self.workspace / "exports"
        directory.mkdir(exist_ok=True)
        final = directory / (source.stem + "-report-" + uuid.uuid4().hex[:12] + ".zip")
        context.progress("Writing reproducible report and unchanged raw session")
        export_report(source, final, analysis=view["analysis"], settings={"selection": view["selection"],
            "analysis_config": view["analysis_config"]}, markers=view["markers"], allow_incomplete=view["allow_incomplete"])
        ident = self._artifact(final)
        return {"artifact_id": ident, "name": final.name, "path": str(final), "sha256": _sha256(final)}

    def _derive(self, request, context):
        from .lab_listening import export_listening
        view = self._view(str(request.get("session_id", "")))
        if _sha256(Path(view["path"]), context) != view["source_sha256"]:
            raise ValueError("Raw session changed after analysis; reopen before listening export")
        context.progress("Deriving listening audio; preserving raw data and gap metadata")
        directory = self.workspace / "exports"
        directory.mkdir(exist_ok=True)
        path = directory / (Path(view["path"]).stem + "-listening-" + uuid.uuid4().hex[:12] + ".wav")
        selection = dict(request.get("selection") or view.get("selection") or {})
        selection["allow_incomplete"] = view["allow_incomplete"]
        result = export_listening(Path(view["path"]), path, config=request.get("dsp_config") or {},
            selection=selection, cancel_event=context.cancel_event)
        if result["source_sha256"] != view["source_sha256"]:
            raise ValueError("Raw session changed before listening export; retained files have their own source receipt")
        ident = self._artifact(path)
        for sidecar in (path.with_suffix(".wav.json"), path.with_suffix(".wav.mask.jsonl")):
            if sidecar.exists():
                self._artifact(sidecar)
        derived = {"artifact_id": ident, "name": path.name, "path": str(path), "diagnostics": result}
        with self._lock:
            self._views[view["id"]]["derived"] = derived
            self._revision += 1
        return derived

    def _compare(self, request, context):
        from .lab_analysis import compare_analyses
        left, right = self._view(str(request.get("left", ""))), self._view(str(request.get("right", "")))
        context.progress("Comparing units, source identities and spectral structure")
        result = compare_analyses(left["analysis"], right["analysis"])
        context.check_cancelled()
        with self._lock:
            self._comparison = {"left": left["id"], "right": right["id"], "result": result}
            self._revision += 1
        return self._comparison

    def _events(self, request, context):
        from .lab_analysis import compare_events
        view = self._view(str(request.get("session_id", "")))
        if _sha256(Path(view["path"]), context) != view["source_sha256"]:
            raise ValueError("Raw session changed after analysis; reopen before comparing events")
        recording = self._recording(Path(view["path"]), view)
        loaded_hash = recording.metadata.get("original_file_sha256")
        if loaded_hash is not None and loaded_hash != view["source_sha256"]:
            raise ValueError("Raw session changed while loading events; reopen before comparing")
        axis = str(request.get("axis", recording.axes[0]))
        if axis not in recording.axes:
            raise ValueError("Axis is not present in this recording")
        values = [row[recording.axes.index(axis)] for row in recording.values]
        result = compare_events(recording.times_s, values, [m["time_s"] for m in view["markers"]],
            source_indices=recording.source_indices, valid_mask=recording.valid_mask, segment_ids=recording.segment_ids,
            before_s=_finite(request.get("before_s", 0.05), "event pre-window", 0, 10),
            after_s=_finite(request.get("after_s", 0.2), "event post-window", 0.001, 10))
        context.check_cancelled()
        with self._lock:
            self._views[view["id"]]["event_comparison"] = result
            self._revision += 1
        return result

    def _harmonics(self, request, context):
        from .lab_analysis import harmonic_inspection
        view = self._view(str(request.get("session_id", "")))
        axis = str(request.get("axis", "z"))
        if axis not in view["analysis"]["axes"]:
            raise ValueError("Axis is not present in this recording")
        result = harmonic_inspection(view["analysis"]["axes"][axis]["spectrum"],
                                     _finite(request.get("fundamental_hz"), "fundamental Hz", 0.001))
        context.check_cancelled()
        with self._lock:
            self._views[view["id"]]["harmonics"] = result
            self._revision += 1
        return result

    def _import_usb(self, request, context):
        from .lab_import import import_usb_bundle
        directory = Path(str(request.get("path", ""))).expanduser().resolve()
        if not directory.is_dir():
            raise ValueError("Choose the original CM-009 capture bundle directory")
        target_dir = self.workspace / "recordings"
        target_dir.mkdir(exist_ok=True)
        target = target_dir / ("usb-import-" + uuid.uuid4().hex + ".cmlab")
        context.check_cancelled()
        context.progress("Preserving original USB evidence; PCM remains derived audio")
        import_usb_bundle(directory, target)
        return self._open(target, request, context)

    def _scan(self, request, context):
        context.check_cancelled()
        transport = request.get("transport")
        if transport == "usb":
            from .usb_qualification import hardware_modules
            _, ports, audio = hardware_modules()
            result = {"transport": "usb", "audio": list(audio.query_devices()), "hostapis": list(audio.query_hostapis()),
                "serial": [{"port": p.device, "serial": p.serial_number, "vid": p.vid, "pid": p.pid} for p in ports.comports()]}
        elif transport == "ble":
            import asyncio
            from .receiver import discover
            result = {"transport": "ble", "devices": [{"address": d.address, "name": d.name}
                      for d in asyncio.run(discover(timeout=5))]}
        else:
            raise ValueError("Select USB or BLE before enumerating interfaces")
        context.check_cancelled()
        with self._lock:
            self._devices = result
            self._revision += 1
        return result

    def _capture_usb(self, request, context):
        from .usb_qualification import capture
        if request.get("operator_capture") is not True:
            raise ValueError("Physical capture must be explicitly selected by the operator")
        port, index = str(request.get("port", "")).strip(), request.get("audio_device")
        if not port or type(index) is not int or index < 0:
            raise ValueError("Select the exact CDC port and native audio input index")
        axis, policy, range_g = request.get("axis", "z"), request.get("policy", "safe"), request.get("range_g", 2)
        if axis not in ("x", "y", "z") or policy not in ("safe", "medium", "high", "auto") or range_g not in (2, 4):
            raise ValueError("Unsupported source axis, range or policy")
        note = str(request.get("note", "")).strip()
        if not note:
            raise ValueError("Record the diagnostic purpose and physical fixture before capture")
        directory = self.workspace / "captures" / ("usb-" + uuid.uuid4().hex)
        args = SimpleNamespace(duration=_finite(request.get("duration_s", 10), "capture duration", 0.1, 120),
            purpose="preflight", policy=policy, led_state=request.get("led_state", "unknown"),
            gain=_finite(request.get("gain", 1), "gain", 0, 64), high_pass=_finite(request.get("high_pass", 20), "high-pass", 0, 100),
            serial=str(request.get("serial", "")), port=port, audio_device=index, output=directory,
            axis=axis, range_g=range_g, note=note, wav=True)
        if args.led_state not in ("off", "on", "unknown"):
            raise ValueError("Record an observed LED state or unknown")
        context.progress("Opening explicitly selected native USB and same-board CDC")
        code = capture(args, cancel_event=context.cancel_event,
            observation=lambda row: context.progress("Recording native USB PCM; source counters remain separate",
                observation=row, output=str(directory)))
        return {"capture_directory": str(directory), "return_code": code, "source_kind": "usb_pcm",
            "signal_kind": "derived_audio", "output_rate_hz": 48000, "hardware_acceptance": False,
            "partial_preserved": True, "physical_source_gaps": "Not recoverable from PCM; use correlated CDC telemetry"}

    def _capture_ble(self, request, context):
        import asyncio
        from .lab_capture import capture_ble
        if request.get("operator_capture") is not True:
            raise ValueError("Physical capture must be explicitly selected by the operator")
        directory = self.workspace / "recordings"
        directory.mkdir(exist_ok=True)
        path = directory / ("ble-" + uuid.uuid4().hex + ".cmlab")
        return asyncio.run(capture_ble(path, device=request.get("device"), axis=request.get("axis", "z"),
            range_g=request.get("range_g", 2), policy=request.get("policy", "safe"),
            duration=_finite(request.get("duration_s", 10), "capture duration", 0.1, 7200),
            cancel_event=context.cancel_event,
            report=lambda row: context.progress("Recording raw BLE source packets", observation=row)))

    def dispatch(self, action, request):
        if not isinstance(request, dict):
            raise ValueError("Request must be a JSON object")
        operations = {"demo": self._demo, "markers": self._markers, "export": self._export, "scan": self._scan,
            "compare": self._compare, "derive": self._derive, "capture-usb": self._capture_usb,
            "capture-ble": self._capture_ble, "events": self._events, "harmonics": self._harmonics,
            "import-usb": self._import_usb}
        if action in ("open", "analyze"):
            def operation(context):
                if action == "open":
                    raw_path = str(request.get("path", "")).strip()
                    if not raw_path:
                        raise ValueError("Choose a .cmlab recording path")
                    path = Path(raw_path)
                else:
                    view = self._view(str(request.get("session_id", "")))
                    path = Path(view["path"])
                    request.setdefault("allow_incomplete", view["allow_incomplete"])
                return self._open(path, request, context)
        elif action in operations:
            operation = lambda context: operations[action](request, context)
        else:
            raise ValueError("Unknown laboratory operation")
        return self.jobs.submit(action, operation)

    def close(self):
        self.jobs.close()


class LabHTTPServer(ThreadingHTTPServer):
    """Loopback-only endpoint; at most eight HTTP handlers, separate from capture."""
    daemon_threads = True
    block_on_close = False
    def __init__(self, app, *, port=0):
        self.app, self.token = app, secrets.token_urlsafe(32)
        self._slots = threading.BoundedSemaphore(8)
        super().__init__(("127.0.0.1", port), LabHandler)
        self.origin = f"http://127.0.0.1:{self.server_address[1]}"

    @property
    def launch_url(self):
        return self.origin + "/#token=" + self.token

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            try:
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


class LabHandler(BaseHTTPRequestHandler):
    server: LabHTTPServer
    server_version = "ContactMicLab/1"
    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, _format, *_args):
        pass  # Never log tokenized download URLs or private recording paths.

    def _headers(self, status, content_type, length):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; "
            "connect-src 'self'; img-src 'self' data:; media-src 'self' blob:; object-src 'none'; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")

    def _reply(self, status, value):
        payload = _json_bytes(value)
        self._headers(status, "application/json; charset=utf-8", len(payload))
        self.end_headers()
        self.wfile.write(payload)

    def _authorize(self, secret=True):
        if self.headers.get("Host") != self.server.origin.removeprefix("http://"):
            self._reply(403, {"error": "Unexpected request host"})
            return False
        origin = self.headers.get("Origin")
        if origin is not None and origin != self.server.origin:
            self._reply(403, {"error": "Cross-origin access is disabled"})
            return False
        if secret:
            query = parse_qs(urlsplit(self.path).query)
            token = self.headers.get("X-ContactMic-Token", query.get("token", [""])[0])
            if not hmac.compare_digest(str(token), self.server.token):
                self._reply(403, {"error": "Open the laboratory using its local launch URL"})
                return False
        return True

    def do_GET(self):
        path = urlsplit(self.path).path
        public = path in ("/", "/lab.js", "/lab.css")
        if not self._authorize(not public):
            return
        try:
            if path == "/api/state":
                query = parse_qs(urlsplit(self.path).query)
                since = int(query["since"][0]) if "since" in query else None
                self._reply(200, self.server.app.snapshot(since))
            elif public:
                name = "index.html" if path == "/" else path.lstrip("/")
                payload = (ASSETS / name).read_bytes()
                content_type = {"index.html": "text/html", "lab.js": "application/javascript", "lab.css": "text/css"}[name]
                self._headers(200, content_type + "; charset=utf-8", len(payload))
                self.end_headers()
                self.wfile.write(payload)
            elif path.startswith("/artifact/"):
                artifact = self.server.app.artifact_path(path.removeprefix("/artifact/"))
                self._headers(200, mimetypes.guess_type(artifact.name)[0] or "application/octet-stream", artifact.stat().st_size)
                disposition = "inline" if artifact.suffix == ".wav" else "attachment"
                name = artifact.name.replace('"', "_").encode("ascii", errors="replace").decode()
                self.send_header("Content-Disposition", f'{disposition}; filename="{name}"')
                self.end_headers()
                with artifact.open("rb") as stream:
                    shutil.copyfileobj(stream, self.wfile, length=128 * 1024)
            else:
                self._reply(404, {"error": "Unknown path"})
        except (FileNotFoundError, ValueError) as exc:
            self._reply(404, {"error": str(exc)})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return
        except Exception as exc:
            self._reply(500, {"error": f"{type(exc).__name__}: {exc}"})

    def do_POST(self):
        if not self._authorize():
            return
        if self.headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/json":
            self._reply(415, {"error": "Use JSON requests"})
            return
        try:
            if self.headers.get("Transfer-Encoding"):
                raise ValueError("Transfer encoding is unsupported")
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_BODY_BYTES:
                raise ValueError("Request size is outside the bounded range")
            data = json.loads(self.rfile.read(length), parse_constant=lambda _: (_ for _ in ()).throw(ValueError("Nonfinite JSON")))
            if not isinstance(data, dict):
                raise ValueError("Request must be a JSON object")
            path = urlsplit(self.path).path
            if path == "/api/cancel":
                self._reply(200, {"cancel_requested": self.server.app.jobs.cancel()})
            elif path.startswith("/api/"):
                self._reply(202, {"job_id": self.server.app.dispatch(path.removeprefix("/api/"), data)})
            else:
                self._reply(404, {"error": "Unknown path"})
        except LabBusyError as exc:
            self._reply(409, {"error": str(exc)})
        except (ValueError, TypeError, KeyError, UnicodeError) as exc:
            self._reply(400, {"error": str(exc)})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return


def parser():
    result = argparse.ArgumentParser(prog="contactmic-lab", description="Local vibration laboratory. Launch is offline; no hardware is opened automatically.")
    result.add_argument("--workspace", type=Path, default=Path.cwd() / "contactmic-sessions")
    result.add_argument("--port", type=int, default=0, help="Loopback port; 0 chooses a free port")
    result.add_argument("--no-browser", action="store_true", help="Print the URL without opening a browser")
    result.add_argument("--open", dest="open_path", type=Path, help="Open a saved .cmlab recording")
    return result


def main(argv=None):
    args = parser().parse_args(argv)
    if not 0 <= args.port <= 65535:
        print("contactmic-lab: port must be 0..65535", file=sys.stderr)
        return 2
    app = server = None
    try:
        app = LabService(args.workspace)
        server = LabHTTPServer(app, port=args.port)
        if args.open_path:
            app.dispatch("open", {"path": str(args.open_path)})
        print(json.dumps({"url": server.launch_url, "workspace": str(app.workspace), "hardware_opened": False, "pid": os.getpid()}), flush=True)
        if not args.no_browser:
            webbrowser.open(server.launch_url)
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError) as exc:
        print(f"contactmic-lab: {exc}", file=sys.stderr)
        return 2
    finally:
        if server is not None:
            server.server_close()
        if app is not None:
            app.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
