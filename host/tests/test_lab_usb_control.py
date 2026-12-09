"""Cooperative cancellation retains CM-009 raw evidence; fake USB only."""
from pathlib import Path
from types import SimpleNamespace
import json
import tempfile
import threading
import unittest
from unittest.mock import patch
from contactmic import usb_qualification as u


class LocalUSBCancellationTests(unittest.TestCase):
    def test_precancel_never_loads_devices(self):
        cancel = threading.Event()
        cancel.set()
        with patch.object(u, "hardware_modules", side_effect=AssertionError("device access")):
            with self.assertRaisesRegex(u.QualificationError, "before device"):
                u.capture(SimpleNamespace(), cancel_event=cancel)

    def test_cancel_observation_preserves_original_row_and_closes_owners(self):
        serial_id = "AABBCCDDEEFF"
        cancel = threading.Event()
        closed, rows = [], []
        stopped = dict(schema="cm009.v1", request_id=1, result=0, serial=serial_id,
            boot_id=7, reset_reason=0, firmware="a"*40, elf_sha256="b"*64, generation=1,
            state=0, mode=0, policy=0, reason=0, source_rate_millihz=896800,
            uac_rate=48000, axis=2, range_g=2, gain_milli=1000, cutoff_millihz=20000,
            uptime_us=1000000, output_position=48000, queue=0, queue_high=0, queue_low=0,
            source_available=True, source_snapshot_fresh=True,
            qmi={"address":106,"who":5,"revision":124},
            source={k: 0 for k in u.SOURCE_KEYS}, usb={k: 0 for k in u.USB_KEYS})
        running = {**stopped, "state": 3}
        class Serial:
            def __init__(self, **kwargs): pass
            def open(self): pass
            def close(self): closed.append("serial")
        class Stream:
            def __init__(self, **kwargs): self.callback=kwargs["callback"]
            def start(self): self.callback(b"\0"*960,480,None,SimpleNamespace(input_overflow=False))
            def stop(self): closed.append("stop")
            def close(self): closed.append("audio")
        def observe(row):
            rows.append(row)
            row["device"]["serial"] = "MUTATION-MUST-NOT-REACH-RAW"
            row["capture"]["frames"] = 0
            cancel.set()
        port = SimpleNamespace(device="COM7", serial_number=serial_id, vid=0xcafe, pid=0x4014)
        modules = (SimpleNamespace(Serial=Serial), SimpleNamespace(comports=lambda:[port]),
                   SimpleNamespace(query_devices=lambda:[{"name": "CM USB " + serial_id, "max_input_channels": 1, "hostapi": 0}],
                                   query_hostapis=lambda:[{"name":"Windows WASAPI"}], RawInputStream=Stream))
        with tempfile.TemporaryDirectory() as directory:
            args=SimpleNamespace(duration=10,purpose="preflight",policy="safe",led_state="unknown",gain=1,high_pass=20,
                serial=serial_id,port="COM7",audio_device=0,output=Path(directory)/"attempt",axis="z",range_g=2,note="fake test",wav=True)
            with patch.object(u.ControlLink,"request",side_effect=[stopped,stopped,running,stopped]), patch("builtins.print"):
                self.assertEqual(u.capture(args, modules=modules, cancel_event=cancel, observation=observe),2)
            retained=[json.loads(line) for line in (args.output/"telemetry.jsonl").read_text().splitlines()]
            self.assertEqual(len(retained),1)
            self.assertEqual(retained[0]["device"]["serial"],serial_id)
            self.assertEqual(retained[0]["capture"]["frames"],480)
            self.assertEqual(set(closed),{"stop","audio","serial"})
            self.assertIn("cancelled",json.loads((args.output/"metadata.json").read_text())["error"])
            self.assertEqual(u.summarize(args.output)["result"],"incomplete")
            self.assertGreater((args.output/"capture.wav").stat().st_size,44)
            self.assertFalse(any(t.name=="cm009-wav" and t.is_alive() for t in threading.enumerate()))


if __name__ == "__main__":
    unittest.main()
