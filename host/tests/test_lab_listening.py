"""Independent invariants for derived listening artifacts; no hardware access."""
from pathlib import Path
import hashlib
import json
import tempfile
import threading
import unittest
from unittest.mock import patch
import wave

try:
    import numpy as np
except ImportError:
    np = None

from contactmic.lab_session import Recording, save_recording
from contactmic.lab_listening import export_listening, verify_listening, ListeningCancelled


@unittest.skipIf(np is None, "optional lab NumPy dependency not installed")
class ListeningTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.directory = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def source(self, name="source", *, gaps=False, reset=False, units="counts", duration=1):
        count = int(1024 * duration)
        indices = np.arange(count)
        if gaps:
            indices = indices[(indices < 200) | (indices >= 208)]
        times = indices / 1024
        values = (12000 * np.sin(2 * np.pi * 64 * times))[:, None]
        segments = np.zeros(len(times), dtype=int)
        if reset:
            times = np.r_[times, times]
            values = np.r_[values, values]
            segments = np.r_[segments, np.ones(len(segments), dtype=int)]
            indices = np.r_[indices, indices]
        metadata = dict(source_kind="synthetic", signal_kind="acceleration_counts" if units == "counts" else "acceleration_calibrated",
            units=units, timebase="synthetic", nominal_rate_hz=1024, measured_rate_hz=None,
            physical_profile="SYNTHETIC / no physical acquisition", fixture="independent 64 Hz sine",
            output_rate_hz=None)
        recording = Recording(times, values, axes=("z",), source_indices=indices,
            segment_ids=segments, metadata=metadata)
        source = self.directory / (name + ".cmlab")
        save_recording(source, recording)
        return source

    def receipt(self, destination):
        return json.loads(destination.with_suffix(".wav.json").read_text())

    def test_tone_pcm_and_sealed_support_preserve_original_bytes(self):
        source = self.source()
        original_hash = hashlib.sha256(source.read_bytes()).hexdigest()
        output = self.directory / "tone.wav"
        result = export_listening(source, output, config={"output_rate_hz": 2048, "highpass_hz": 0, "lowpass_hz": 0})
        receipt = self.receipt(output)
        self.assertTrue(verify_listening(output)["verified"])
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), original_hash)
        self.assertEqual(result["source_sha256"], original_hash)
        self.assertEqual(receipt["signal_kind"], "derived_audio")
        self.assertEqual(receipt["timebase"], "derived_output")
        self.assertEqual(receipt["source_kind"], "synthetic")
        self.assertIsNone(receipt["physical_bandwidth_hz"])
        self.assertIsNone(receipt["source_missing_intervals"])
        self.assertEqual(receipt["counts"]["physical_samples_recovered"], 0)
        with wave.open(str(output)) as audio:
            self.assertEqual(audio.getnframes(), 2047)  # Endpoint at 1023/1024 s, 2048 Hz output.
            pcm = np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2")
        expected = np.round(12000 * np.sin(2 * np.pi * 64 * np.arange(1024) / 1024)).astype(int)
        self.assertLessEqual(np.max(np.abs(pcm[::2].astype(int) - expected)), 1)
        self.assertEqual(receipt["counts"]["invalid_output_silence_samples"], 0)

    def test_missing_physical_samples_never_become_recovered_measurement(self):
        source = self.source(gaps=True)
        plain, filled = self.directory / "gaps.wav", self.directory / "filled.wav"
        settings = {"output_rate_hz": 2048, "highpass_hz": 0, "lowpass_hz": 0}
        export_listening(source, plain, config=settings)
        export_listening(source, filled, config={**settings, "interpolate_gap_samples": 8})
        a, b = self.receipt(plain), self.receipt(filled)
        self.assertEqual(a["diagnostics"]["raw_index_gap_intervals"], 8)
        self.assertEqual(b["diagnostics"]["raw_index_gap_intervals"], 8)
        # Valid source endpoints are at output frames 398 and 416. The 17
        # intervening output frames have no measured support without filling.
        self.assertEqual(a["counts"]["invalid_output_silence_samples"], 17)
        self.assertEqual(a["counts"]["interpolated_output_samples"], 0)
        self.assertEqual(b["counts"]["invalid_output_silence_samples"], 0)
        self.assertGreater(b["counts"]["interpolated_output_samples"], 0)
        self.assertEqual(b["counts"]["physical_samples_recovered"], 0)
        self.assertEqual(a["source_sha256"], b["source_sha256"])
        self.assertTrue(verify_listening(plain)["verified"])
        self.assertTrue(verify_listening(filled)["verified"])
        with wave.open(str(plain)) as audio:
            pcm = np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2")
        self.assertTrue(np.all(pcm[399:416] == 0))

    def test_reset_epochs_require_explicit_selection(self):
        source = self.source(reset=True)
        output = self.directory / "reset.wav"
        with self.assertRaisesRegex(ValueError, "clock segment"):
            export_listening(source, output)
        self.assertFalse(output.exists())
        self.assertFalse(list(self.directory.glob("*.incomplete.json")))
        export_listening(source, output, selection={"segment_id": 1})
        receipt = self.receipt(output)
        self.assertEqual(receipt["segment_id"], 1)
        self.assertEqual(receipt["source_sample_rows"], 1024)
        self.assertEqual(len(receipt["diagnostics"]["epochs"]), 1)
        self.assertTrue(verify_listening(output)["verified"])

    def test_calibrated_units_require_explicit_scale_and_fractional_wav_rate_is_refused(self):
        source = self.source(units="m/s^2")
        output = self.directory / "calibrated.wav"
        with self.assertRaisesRegex(ValueError, "full_scale"):
            export_listening(source, output)
        with self.assertRaisesRegex(ValueError, "integer"):
            export_listening(source, output, config={"output_rate_hz": 48000.5, "full_scale": 20000})
        export_listening(source, output, config={"full_scale": 20000})
        self.assertEqual(self.receipt(output)["full_scale_in_input_units"], 20000)

    def test_existing_outputs_are_never_overwritten(self):
        source = self.source()
        output = self.directory / "existing.wav"
        output.write_bytes(b"unrelated original bytes")
        with self.assertRaises(FileExistsError):
            export_listening(source, output)
        self.assertEqual(output.read_bytes(), b"unrelated original bytes")

    def test_pre_cancel_does_not_create_output_or_open_input(self):
        event = threading.Event()
        event.set()
        with self.assertRaises(ListeningCancelled):
            export_listening(self.directory / "absent.cmlab", self.directory / "absent.wav", cancel_event=event)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_midstream_cancel_retains_unsealed_attempt_without_completion(self):
        from contactmic.lab_dsp import SignalPlan
        source = self.source(duration=2)
        event = threading.Event()
        original = SignalPlan.iter_blocks
        def blocks(plan, block_size):
            for block in original(plan, block_size):
                yield block
                event.set()
        output = self.directory / "cancel.wav"
        with patch.object(SignalPlan, "iter_blocks", blocks):
            with self.assertRaises(ListeningCancelled):
                export_listening(source, output, cancel_event=event)
        self.assertFalse(output.exists())
        self.assertFalse(output.with_suffix(".wav.json").exists())
        failures = list(self.directory.glob(".*.incomplete.json"))
        self.assertEqual(len(failures), 1)
        failure = json.loads(failures[0].read_text())
        self.assertEqual(failure["status"], "cancelled")
        self.assertEqual(failure["counts"]["pcm_samples"], 32768)
        self.assertTrue(all(Path(path).exists() for path in failure["stage_files"]))

    def test_publish_failure_does_not_publish_complete_seal(self):
        source = self.source()
        output = self.directory / "failed.wav"
        with patch("contactmic.lab_listening.os.link", side_effect=OSError("injected interrupted save")):
            with self.assertRaisesRegex(OSError, "interrupted save"):
                export_listening(source, output)
        self.assertFalse(output.exists())
        self.assertFalse(output.with_suffix(".wav.json").exists())
        failure = json.loads(next(self.directory.glob(".*.incomplete.json")).read_text())
        self.assertEqual(failure["status"], "failed")
        self.assertIn("interrupted save", failure["error"])
        self.assertEqual(failure["source_sha256"], hashlib.sha256(source.read_bytes()).hexdigest())

    def test_streaming_exceeds_materialization_cap_in_bounded_blocks(self):
        from contactmic.lab_dsp import SignalPlan
        source = self.source(duration=3)
        output = self.directory / "stream.wav"
        original = SignalPlan.iter_blocks
        observed = []
        def blocks(plan, block_size):
            for block in original(plan, block_size):
                observed.append(len(block.values))
                yield block
        with patch.object(SignalPlan, "iter_blocks", blocks):
            export_listening(source, output, config={"max_output_samples": 1000})
        self.assertGreater(sum(observed), 100000)
        self.assertLessEqual(max(observed), 32768)
        self.assertGreater(len(observed), 3)
        self.assertTrue(verify_listening(output)["verified"])

    def test_600_second_synthetic_recording_streams_without_materializing_output(self):
        from contactmic.lab_dsp import SignalPlan
        count, rate = 600 * 128, 128
        indices = np.arange(count)
        times = indices / rate
        recording = Recording(times, (12000 * np.sin(2 * np.pi * 8 * times))[:, None],
            source_indices=indices, metadata={"source_kind": "synthetic",
                "signal_kind": "acceleration_counts", "units": "counts", "timebase": "synthetic",
                "nominal_rate_hz": rate, "physical_profile": "SYNTHETIC / long-file software test"})
        source, output = self.directory / "long.cmlab", self.directory / "long.wav"
        save_recording(source, recording)
        original = SignalPlan.iter_blocks
        sizes = []
        def blocks(plan, block_size):
            for block in original(plan, block_size):
                sizes.append(len(block.values))
                yield block
        with patch.object(SignalPlan, "iter_blocks", blocks):
            export_listening(source, output, config={"max_output_samples": 1024})
        expected_frames = (count - 1) * (48000 // rate) + 1
        self.assertEqual(sum(sizes), expected_frames)
        self.assertLessEqual(max(sizes), 32768)
        self.assertEqual(output.stat().st_size, 44 + 2 * expected_frames)
        result = verify_listening(output)
        self.assertEqual(result["counts"]["pcm_samples"], expected_frames)
        self.assertEqual(result["physical_samples_recovered"], 0)

    def test_corrupt_output_and_malformed_masks_are_rejected(self):
        source = self.source()
        output = self.directory / "corrupt.wav"
        export_listening(source, output)
        with output.open("r+b") as handle:
            handle.seek(50)
            handle.write(b"\x01\xff")
        with self.assertRaisesRegex(ValueError, "byte identity"):
            verify_listening(output)
        other = self.directory / "mask.wav"
        export_listening(source, other)
        mask = other.with_suffix(".wav.mask.jsonl")
        mask.write_text('{"start_frame":1,"count":10,"valid":true,"interpolated":false}\n')
        receipt = self.receipt(other)
        receipt["mask"]["sha256"] = hashlib.sha256(mask.read_bytes()).hexdigest()
        receipt["mask"]["bytes"] = mask.stat().st_size
        other.with_suffix(".wav.json").write_text(json.dumps(receipt))
        with self.assertRaisesRegex(ValueError, "contiguous"):
            verify_listening(other)


if __name__ == "__main__":
    unittest.main()
