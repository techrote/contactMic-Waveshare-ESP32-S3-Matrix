"""Source identity, shutdown accounting and snapshot fault regressions."""
import asyncio
from contextlib import closing
import importlib.util
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import wave
import struct
import subprocess
import sys
import shutil
import zipfile

from contactmic.lab_session import (SessionWriter, LabFormatError, load_recording,
    file_sha256, iter_recording_blocks, read_events, recover_recording, verify_recording,
    extract_attachment)
from contactmic.lab_import import import_wav, import_usb_bundle
from contactmic.lab_capture import import_ble_trace
from contactmic.lab_export import export_report
from contactmic.receiver import PacketIngress
from test_receiver import FakeClient, packet

META = {"source_kind": "synthetic", "signal_kind": "acceleration_counts",
        "units": "counts", "timebase": "synthetic", "measured_rate_hz": 1000}


class IntegrityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / "source.cmlab"

    def recording(self, *, complete=True):
        writer = SessionWriter(self.path, META)
        writer.append([0, .001], [[1], [2]])
        writer.append([.002], [[3]], [2])
        for i in range(5):
            writer.add_event("marker", {"number": i})
        writer.finalize() if complete else writer.abort("injected disconnect")

    def wav(self):
        path = self.root / "audio.wav"
        with wave.open(str(path), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(48000)
            wav.writeframes(struct.pack("<512h", *([0, 32767, -32768, 2] * 128)))
        return path

    def trace(self, before_session=False):
        client = FakeClient("fixture", disconnected_callback=lambda _: None, timeout=1)
        rows = [{"event": "session", "status": client.status().hex()},
                {"event": "audio", "audio": packet(count=2).hex()}]
        if before_session:
            rows.reverse()
        path = self.root / "trace.jsonl"
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        return path, rows

    def test_loader_binds_exact_file_and_selection(self):
        self.recording()
        loaded = load_recording(self.path, start_s=.001, end_s=.003)
        self.assertEqual(loaded.metadata["original_file_sha256"], file_sha256(self.path))
        self.assertEqual(loaded.metadata["selection"], {"start_s": .001, "end_s": .003})
        self.assertEqual(loaded.source_indices, [1, 2])

    def test_stream_holds_one_snapshot_across_blocks(self):
        self.recording(complete=False)
        rows = iter_recording_blocks(self.path, allow_incomplete=True)
        self.assertEqual(next(rows).source_indices, [0, 1])
        try:
            with closing(sqlite3.connect(self.path, timeout=.01)) as db:
                db.execute("UPDATE session SET reason='concurrent writer'")
                with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                    db.commit()
                db.rollback()
            self.assertEqual(next(rows).source_indices, [2])
        finally:
            rows.close()

    def test_wal_cannot_bypass_single_file_source_identity(self):
        self.recording()
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        with self.assertRaisesRegex(LabFormatError, "WAL"):
            load_recording(self.path)

    def test_event_pagination_retains_each_id_once(self):
        self.recording()
        first = read_events(self.path, limit=2)
        second = read_events(self.path, after_id=first[-1]["id"], limit=3)
        self.assertEqual([e["payload"]["number"] for e in first + second], list(range(5)))
        self.assertEqual(read_events(self.path, after_id=second[-1]["id"]), [])
        with self.assertRaises(LabFormatError):
            read_events(self.path, limit=10001)

    def test_recovery_rejects_source_mutation_during_copy(self):
        self.recording(complete=False)
        import shutil
        copy = shutil.copyfileobj
        def mutated(source, target, length):
            copy(source, target, length)
            with self.path.open("ab") as original:
                original.write(b"changed while copying")
        with patch("contactmic.lab_session.shutil.copyfileobj", side_effect=mutated):
            with self.assertRaisesRegex(LabFormatError, "changed"):
                recover_recording(self.path, self.root / "recovered.cmlab")

    def test_event_page_enforces_byte_budget_and_resumes(self):
        with SessionWriter(self.path, META) as writer:
            for index in range(3):
                writer.add_event("large", {"number": index, "text": "x" * 800})
        first = read_events(self.path, max_bytes=1024)
        self.assertEqual(len(first), 1)
        second = read_events(self.path, after_id=first[-1]["id"], max_bytes=1024)
        self.assertEqual(second[0]["payload"]["number"], 1)

    def test_generic_wav_cannot_claim_native_usb_origin(self):
        import_wav(self.wav(), self.path, {"source_kind": "usb_pcm"})
        meta = load_recording(self.path).metadata
        self.assertEqual((meta["source_kind"], meta["timebase"], meta["units"]),
                         ("derived_pcm", "audio_output", "pcm16"))

    def test_explicit_synthetic_wav_and_sidecar_identity(self):
        sidecar = self.root / "audio.json"
        sidecar.write_text('{"source_kind":"synthetic","label":"explicit test fixture"}')
        import_wav(self.wav(), self.path, sidecar)
        meta = load_recording(self.path).metadata
        self.assertEqual((meta["source_kind"], meta["timebase"]), ("synthetic", "synthetic"))
        restored = self.root / "metadata-copy.json"
        extract_attachment(self.path, sidecar.name, restored)
        self.assertEqual(restored.read_bytes(), sidecar.read_bytes())

    @unittest.skipUnless(importlib.util.find_spec("numpy"), "optional lab dependency")
    def test_imported_pcm_rails_remain_observable(self):
        from contactmic.lab_analysis import analyze_recording
        import_wav(self.wav(), self.path)
        result = analyze_recording(load_recording(self.path))
        self.assertEqual(result["axes"]["audio"]["statistics"]["rail_samples"], 256)

    def test_ble_audio_before_session_fails_with_original_retained(self):
        source, _ = self.trace(before_session=True)
        with self.assertRaisesRegex(LabFormatError, "before"):
            import_ble_trace(source, self.path, synthetic=True)
        info = verify_recording(self.path, allow_incomplete=True)
        self.assertEqual((info["status"], info["sample_count"]), ("interrupted", 0))
        self.assertEqual(info["attachments"][0]["sha256"], file_sha256(source))

    def test_ble_replay_rejects_changed_parse_source(self):
        source, rows = self.trace()
        original_hash = file_sha256(source)
        original_attach = SessionWriter.add_attachment
        def attach_then_change(writer, path, label):
            result = original_attach(writer, path, label)
            rows[1]["audio"] = packet(count=3).hex()
            source.write_text("".join(json.dumps(row) + "\n" for row in rows))
            return result
        with patch.object(SessionWriter, "add_attachment", attach_then_change):
            with self.assertRaisesRegex(LabFormatError, "changed"):
                import_ble_trace(source, self.path, synthetic=True)
        info = verify_recording(self.path, allow_incomplete=True)
        self.assertEqual(info["status"], "interrupted")
        self.assertEqual(info["attachments"][0]["sha256"], original_hash)

    def test_export_refuses_analysis_from_different_recording(self):
        self.recording()
        with self.assertRaisesRegex(LabFormatError, "different recording"):
            export_report(self.path, self.root / "bad.zip",
                          analysis={"provenance": {"recording_sha256": "0" * 64}})
        exported = export_report(self.path, self.root / "external.zip", analysis={"external": True})
        with zipfile.ZipFile(exported) as archive:
            self.assertEqual(json.loads(archive.read("receipt.json"))["analysis_binding"], "unbound_external")

    def test_failed_usb_with_wav_remains_evidence_only_and_exports(self):
        from contactmic.usb_qualification import manifest
        folder = self.root / "failed-usb"
        folder.mkdir()
        (folder / "metadata.json").write_text(json.dumps({
            "schema": "cm009.capture.v1", "error": "generation changed", "config": {}}))
        (folder / "telemetry.jsonl").write_text(json.dumps({
            "phase": "baseline", "device": {"source_rate_millihz": 3587200}}) + "\n")
        (folder / "control.jsonl").write_text("")
        (folder / "summary.json").write_text('{"result":"incomplete"}')
        shutil.copyfile(self.wav(), folder / "capture.wav")
        (folder / "SHA256SUMS.json").write_text(json.dumps(manifest(folder)))
        import_usb_bundle(folder, self.path)
        record = load_recording(self.path)
        self.assertEqual(len(record.times_s), 0)
        self.assertTrue(record.metadata["evidence_only"])
        self.assertIsNone(record.metadata["measured_rate_hz"])
        self.assertIn("capture.wav", [a["name"] for a in verify_recording(self.path)["attachments"]])
        output = self.root / "failed-usb-report.zip"
        result = subprocess.run([sys.executable, "-I", "-m", "contactmic.lab_cli", "export",
                                 str(self.path), str(output)], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        with zipfile.ZipFile(output) as archive:
            self.assertEqual(json.loads(archive.read("receipt.json"))["analysis_binding"], "no_analysis")
            self.assertEqual(archive.read("raw/source.cmlab"), self.path.read_bytes())

    def test_export_verification_receipt_cannot_race_source_hash(self):
        self.recording()
        def changed(path, **kwargs):
            result = verify_recording(path, **kwargs)
            with Path(path).open("ab") as output:
                output.write(b"changed after verification")
            return result
        with patch("contactmic.lab_export.verify_recording", side_effect=changed):
            with self.assertRaisesRegex(LabFormatError, "changed while verifying"):
                export_report(self.path, self.root / "raced.zip")
        self.assertFalse((self.root / "raced.zip").exists())

    def test_shutdown_queue_discards_are_distinct_and_idempotent(self):
        loop = asyncio.new_event_loop()
        try:
            ingress = PacketIngress(loop, 2)
            for _ in range(3):
                ingress.submit(packet())
            ingress.close()
            ingress.close()
            self.assertEqual((ingress.dropped, ingress.shutdown_discarded), (1, 2))
        finally:
            loop.close()


if __name__ == "__main__":
    unittest.main()
