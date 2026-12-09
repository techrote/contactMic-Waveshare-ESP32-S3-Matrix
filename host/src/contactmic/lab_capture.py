"""Raw BLE capture/replay using the existing CM-006 session owner and v1 codec.

No module import discovers devices. capture_ble is an explicit physical action.
The raw archive never goes through the legacy 48 kHz listening resampler.
"""
from __future__ import annotations
import asyncio
import hashlib
from dataclasses import asdict
import json
import math
from pathlib import Path
import time

from .dsp import valid_rate
from .lab_session import file_sha256, LabFormatError, SessionWriter, inspect_recording
from .protocol import decode_audio, decode_status, ProtocolError
from .receiver import Receiver, ReceiverConfig, ReceiverError, discover, select_device
from .stream import Diagnostics, StreamTracker


class RawPipeline:
    """Decoder/tracker adapter: no processing, concealment or resampling."""
    def __init__(self):
        self.diagnostics = Diagnostics()
        self.tracker = StreamTracker(self.diagnostics)
        self.clipped_samples = 0

    def reset(self):
        self.tracker.reset()

    def process(self, frame):
        valid_rate(frame.rate_millihz)
        if self.tracker.accept(frame) is not None:
            self.clipped_samples += sum(v in (-32768, 32767) for v in frame.samples)
        return []


class RawObserver:
    """Runs on Receiver's serialized worker, never a BLE notification callback."""
    def __init__(self, writer):
        self.writer = writer
        self.started = time.monotonic()
        self.prepared = None
        self.next_modular = None
        self.next_absolute = 0

    def __call__(self, raw, frame, accepted, status):
        if self.prepared is None and status is not None:
            self.prepared = status
            self.writer.update_metadata({
                "measured_rate_hz": status.rate_millihz / 1000,
                "physical_profile": ("safe", "medium", "high")[status.selected_mode],
                "prepared_status": asdict(status),
                "device_session_id": status.session_id,
                "range_g": 4 if status.descriptor & 4 else 2,
                "firmware_identity": "not carried by BLE v1 status; operator provenance required",
            })
        if self.prepared is not None and status is not None and status.session_id != self.prepared.session_id:
            raise LabFormatError("a new generation requires a new recording")
        self.writer.add_event("ble_packet", {
            "worker_observed_s": time.monotonic() - self.started, "wire_hex": raw.hex(),
            "accepted": bool(accepted), "decoded": frame is not None,
            "time_basis": "host worker observation, not sensor acquisition timestamp",
        })
        if not accepted:
            return
        if frame is None or status is None:
            raise LabFormatError("accepted raw packet lacks a prepared session")
        if ("x", "y", "z")[frame.descriptor & 3] != self.writer.axes[0]:
            raise LabFormatError("packet axis differs from recording")
        if self.next_modular is None:
            start = frame.first_index
        else:
            delta = (frame.first_index - self.next_modular) & 0xffffffff
            if delta >= 0x80000000:
                raise LabFormatError("ambiguous or backward source index")
            start = self.next_absolute + delta
        indices = list(range(start, start + len(frame.samples)))
        rate = frame.rate_millihz / 1000
        self.writer.append([i / rate for i in indices], [[v] for v in frame.samples], indices)
        self.next_modular = (frame.first_index + len(frame.samples)) & 0xffffffff
        self.next_absolute = start + len(frame.samples)


def capture_metadata(*, source_kind="ble_raw", axis="z", range_g=2, policy="safe"):
    return {
        "source_kind": source_kind, "signal_kind": "acceleration_counts", "units": "counts",
        "timebase": "synthetic" if source_kind == "synthetic" else "index_reconstructed",
        "index_basis": "source_interval", "source_gap_observability": "indexed_between_received_packets",
        "physical_profile": policy, "requested_policy": policy, "axis": axis, "range_g": range_g,
        "nominal_rate_hz": {"safe": 896.8, "medium": 3587.2, "high": 7174.4}.get(policy),
        "measured_rate_hz": None, "output_rate_hz": None, "physical_acceptance": "HOLD",
        "timing_limitations": [
            "BLE v1 carries a measured session rate and source indices, not per-sample timestamps.",
            "Index/rate times cannot measure intra-session drift or interrupt jitter.",
            "Index gaps combine acquisition, transport and host loss; their causes cannot be summed.",
            "Only dequeued notifications retain original bytes; ingress rejects/overflow remain counted.",
            "Leading gaps are indexed; loss after the last received packet needs firmware counters.",
        ],
    }


async def capture_ble(path, *, device=None, axis="z", range_g=2, policy="safe",
                      duration=30, report=None, cancel_event=None, client_factory=None):
    config = ReceiverConfig(axis=axis, range_g=range_g, policy=policy, duration=duration)
    config.validate()
    pipeline = RawPipeline()
    receiver = Receiver(pipeline, config)
    writer = SessionWriter(path, capture_metadata(source_kind="synthetic" if client_factory else "ble_raw", axis=axis, range_g=range_g, policy=policy), (axis,))
    observer = RawObserver(writer)
    task = None

    def observed(data):
        writer.add_event("diagnostics", data)
        if report is not None:
            report(data)

    try:
        if cancel_event is not None and cancel_event.is_set():
            writer.abort("operator cancellation before device access")
            return inspect_recording(path)
        selected = device if client_factory is not None else select_device(await discover(), device)
        writer.update_metadata({"device": {"address": str(getattr(selected, "address", selected)),
                                          "name": getattr(selected, "name", None)},
                                "device_backend": "injected-test-peer" if client_factory else "BLE"})
        task = asyncio.create_task(receiver.run(selected, client_factory=client_factory,
                                               report=observed, packet_observer=observer))
        while not task.done():
            if cancel_event is not None and cancel_event.is_set():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                writer.add_event("final_diagnostics", receiver.diagnostics())
                writer.abort("operator cancellation; no recording concatenation")
                return inspect_recording(path)
            await asyncio.sleep(.05)
        await task
        writer.add_event("final_diagnostics", receiver.diagnostics())
        if receiver.cleanup_errors:
            raise ReceiverError("capture cleanup failed: " + "; ".join(receiver.cleanup_errors))
        writer.finalize()
        return inspect_recording(path)
    except BaseException as exc:
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except BaseException:
                pass
        if not writer.closed:
            try:
                writer.add_event("final_diagnostics", receiver.diagnostics())
            finally:
                writer.abort(f"{type(exc).__name__}: {exc}")
        raise


def import_ble_trace(source, destination, *, scenario=None, synthetic=False):
    """Replay JSONL CM-006 traces or explicit session/audio records.

    Synthetic source status is mandatory for simulator traces. One session only;
    a generation/configuration change aborts and retains the failed import.
    Original JSONL bytes are attached before parsing. Rejected wire packets stay
    in events; they never become accepted samples.
    """
    source = Path(source)
    if source.stat().st_size > 128 * 1024 * 1024:
        raise LabFormatError("BLE trace exceeds the 128 MiB import envelope")
    before_hash = file_sha256(source)
    selected_status = None
    # Determine axes before creating the archive. Subsequent sessions fail closed.
    with source.open("rb") as stream:
        for line in iter(lambda: stream.readline(16385), b""):
            if len(line) > 16384:
                raise LabFormatError("trace line exceeds 16 KiB")
            row = json.loads(line)
            if not isinstance(row, dict):
                raise LabFormatError("trace rows must be objects")
            if scenario is not None and row.get("scenario") != scenario:
                continue
            if row.get("scenario") is not None and not synthetic:
                raise LabFormatError("simulator traces require explicit synthetic=True")
            if row.get("event") == "session":
                selected_status = decode_status(bytes.fromhex(row["status"]))
                break
    if selected_status is None:
        raise LabFormatError("trace has no selected session event")
    axis = ("x", "y", "z")[selected_status.descriptor & 3]
    metadata = capture_metadata(source_kind="synthetic" if synthetic else "imported_raw", axis=axis,
        range_g=4 if selected_status.descriptor & 4 else 2, policy=("safe", "medium", "high", "auto")[selected_status.policy])
    metadata["provenance"] = {"origin": "explicit simulator replay" if synthetic else "operator-supplied archived trace",
                              "scenario": scenario, "physical_recording_verified": False}
    pipeline = RawPipeline()
    with SessionWriter(destination, metadata, (axis,)) as writer:
        if writer.add_attachment(source, "original-ble-trace")["sha256"] != before_hash:
            raise LabFormatError("trace changed before replay")
        observer = RawObserver(writer)
        seen_session = False
        parsed_digest = hashlib.sha256()
        with source.open("rb") as stream:
            for number, line in enumerate(iter(lambda: stream.readline(16385), b""), 1):
                parsed_digest.update(line)
                if len(line) > 16384:
                    raise LabFormatError(f"trace line {number} exceeds 16 KiB")
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise LabFormatError("trace rows must be objects")
                if scenario is not None and row.get("scenario") != scenario:
                    continue
                event = row.get("event")
                if event == "session":
                    status = decode_status(bytes.fromhex(row["status"]))
                    if seen_session:
                        raise LabFormatError("multiple sessions cannot be concatenated; select one scenario")
                    if status != selected_status:
                        raise LabFormatError("source changed during trace import")
                    seen_session = True
                elif event == "audio":
                    if not seen_session:
                        raise LabFormatError("audio arrived before the selected session handshake")
                    raw = bytes.fromhex(row["audio"])
                    try:
                        frame = decode_audio(raw)
                    except ProtocolError:
                        observer(raw, None, False, selected_status)
                        raise LabFormatError(f"malformed audio at trace line {number}")
                    if (frame.rate_millihz, frame.descriptor) != (selected_status.rate_millihz, selected_status.descriptor):
                        observer(raw, frame, False, selected_status)
                        raise LabFormatError("trace source metadata changed")
                    before = pipeline.diagnostics.accepted_packets
                    pipeline.process(frame)
                    observer(raw, frame, pipeline.diagnostics.accepted_packets != before, selected_status)
                else:
                    writer.add_event("trace_observation", {"line": number, "record": row})
        if not seen_session or parsed_digest.hexdigest() != before_hash or file_sha256(source) != before_hash:
            raise LabFormatError("trace changed during replay")
        writer.add_event("replay_diagnostics", asdict(pipeline.diagnostics))
    return writer.path
