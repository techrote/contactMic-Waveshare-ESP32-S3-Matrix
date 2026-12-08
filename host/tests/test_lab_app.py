"""Real local HTTP/application lifecycle and bounded worker tests; no devices."""
import hashlib
import http.client
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit, parse_qs
from contactmic.lab_app import LabHTTPServer, LabService, MAX_BODY_BYTES
from contactmic.lab_tasks import JobController, LabBusyError


class WorkerTests(unittest.TestCase):
    def test_cancellation_joins_owner_before_reuse_and_stale_progress_is_ignored(self):
        jobs = JobController()
        started, release = threading.Event(), threading.Event()
        contexts = []
        def operation(context):
            contexts.append(context)
            started.set()
            release.wait(30)
            context.check_cancelled()
        try:
            first = jobs.submit("capture", operation)
            self.assertTrue(started.wait(5))
            self.assertTrue(jobs.cancel())
            with self.assertRaises(LabBusyError):
                jobs.submit("next", lambda _: {})
            self.assertFalse(jobs.wait(0.01))
            release.set()
            self.assertTrue(jobs.wait(5))
            self.assertEqual(jobs.snapshot()["current"]["status"], "cancelled")
            second = jobs.submit("next", lambda ctx: {"generation": ctx.generation})
            jobs.wait(5)
            contexts[0].progress("stale data must not leak")
            self.assertGreater(second, first)
            self.assertNotEqual(jobs.snapshot()["current"]["progress"]["message"], "stale data must not leak")
        finally:
            release.set()
            jobs.close()

    def test_failure_has_no_fallback_and_receipt_history_is_bounded(self):
        jobs = JobController()
        try:
            def unavailable(_):
                raise OSError("explicit unavailable physical source")
            jobs.submit("hardware", unavailable)
            jobs.wait(5)
            failed = jobs.snapshot()["current"]
            self.assertEqual(failed["status"], "failed")
            self.assertIsNone(failed["result"])
            self.assertIn("unavailable", failed["error"])
            for n in range(12):
                jobs.submit("fixture", lambda _, n=n: {"n": n})
                jobs.wait(5)
            self.assertEqual(len(jobs.snapshot()["history"]), 8)
        finally:
            jobs.close()
        with self.assertRaises(LabBusyError):
            jobs.submit("after close", lambda _: None)


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.app = LabService(Path(self.temporary.name))
        self.server = LabHTTPServer(self.app)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)
        self.app.close()
        self.temporary.cleanup()

    def request(self, method, path, body=None, headers=None, auth=True):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=5)
        supplied = {"X-ContactMic-Token": self.server.token} if auth else {}
        if body is not None:
            supplied["Content-Type"] = "application/json"
            body = json.dumps(body)
        supplied.update(headers or {})
        connection.request(method, path, body=body, headers=supplied)
        response = connection.getresponse()
        result = response.status, dict(response.getheaders()), response.read()
        connection.close()
        return result

    def test_launch_and_help_have_no_hardware_side_effects(self):
        with patch("contactmic.usb_qualification.hardware_modules", side_effect=AssertionError("device access")), \
             patch("contactmic.receiver.bleak_api", side_effect=AssertionError("device access")):
            status, headers, page = self.request("GET", "/", auth=False)
            self.assertEqual(status, 200)
            self.assertIn(b"Synthetic test bench", page)
            self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
            status, _, data = self.request("GET", "/api/state")
            self.assertEqual(status, 200)
            value = json.loads(data)
            self.assertEqual(value["sessions"], [])
            self.assertFalse(value["disposition"]["launch_accesses_hardware"])
            self.assertFalse(value["disposition"]["physical_acceptance"])

    def test_local_origin_token_and_request_bounds(self):
        self.assertEqual(self.request("GET", "/api/state", auth=False)[0], 403)
        self.assertEqual(self.request("GET", "/api/state", headers={"Host": "foreign.invalid"})[0], 403)
        self.assertEqual(self.request("POST", "/api/cancel", {}, {"Origin": "https://foreign.invalid"})[0], 403)
        self.assertEqual(self.request("POST", "/api/cancel", {}, {"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.request("POST", "/api/cancel", {}, {"Content-Length": str(MAX_BODY_BYTES + 1)})[0], 400)
        self.assertEqual(self.request("POST", "/api/not-an-operation", {})[0], 400)
        self.assertEqual(self.request("GET", "/artifact/../../private")[0], 404)
        status, _, data = self.request("GET", "/api/state?since=0")
        self.assertEqual(status, 200)
        self.assertNotIn("sessions", json.loads(data))

    def test_ui_responds_while_worker_is_blocked(self):
        entered, release = threading.Event(), threading.Event()
        try:
            self.app.jobs.submit("slow disk", lambda ctx: (entered.set(), release.wait(30), {})[-1])
            self.assertTrue(entered.wait(5))
            self.assertEqual(self.request("GET", "/api/state")[0], 200)
            self.assertEqual(self.request("POST", "/api/demo", {})[0], 409)
            status, _, payload = self.request("POST", "/api/cancel", {})
            self.assertEqual(status, 200)
            self.assertTrue(json.loads(payload)["cancel_requested"])
            self.assertFalse(self.app.jobs.wait(0.01))
        finally:
            release.set()
            self.app.jobs.wait(5)

    def test_real_demo_open_selection_markers_and_reopen(self):
        self.app.dispatch("demo", {"fixture": "tones", "duration_s": 1, "rate_hz": 1024})
        self.assertTrue(self.app.jobs.wait(20))
        job = self.app.jobs.snapshot()["current"]
        self.assertEqual(job["status"], "complete", job)
        view = self.app.snapshot()["sessions"][0]
        path = Path(view["path"])
        original = path.read_bytes()
        self.assertEqual(view["metadata"]["source_kind"], "synthetic")
        self.assertGreater(view["analysis"]["axes"]["z"]["spectrum"]["windows"], 0)
        self.app.dispatch("markers", {"session_id": view["id"], "markers": [{"time_s": 0.25, "label": "reference", "segment_id": None}]})
        self.app.jobs.wait(5)
        self.assertEqual(path.read_bytes(), original)
        reopened = LabService(self.app.workspace)
        try:
            reopened.dispatch("open", {"path": str(path), "selection": {"start_s": 0.1, "end_s": 0.8}})
            reopened.jobs.wait(20)
            self.assertEqual(reopened.jobs.snapshot()["current"]["status"], "complete")
            report = reopened.snapshot()["sessions"][0]
            self.assertEqual(report["markers"][0]["label"], "reference")
            self.assertLess(report["analysis"]["timing"]["sample_rows"], 1024)
            self.assertEqual(report["source_sha256"], hashlib.sha256(original).hexdigest())
        finally:
            reopened.close()

    def test_malformed_recording_does_not_create_a_fixture(self):
        bad = self.app.workspace / "broken.cmlab"
        bad.write_bytes(b"not a native recording")
        self.app.dispatch("open", {"path": str(bad)})
        self.app.jobs.wait(5)
        self.assertEqual(self.app.jobs.snapshot()["current"]["status"], "failed")
        self.assertEqual(self.app.snapshot()["sessions"], [])
        self.assertEqual(bad.read_bytes(), b"not a native recording")


    def test_replaced_source_cannot_receive_results_bound_to_old_view(self):
        from contactmic.lab_fixtures import make_fixture
        from contactmic.lab_session import save_recording
        self.app.dispatch("demo", {"fixture": "tones", "duration_s": 1, "rate_hz": 1024})
        self.assertTrue(self.app.jobs.wait(20))
        view = self.app.snapshot()["sessions"][0]
        replacement = self.app.workspace / "replacement.cmlab"
        save_recording(replacement, make_fixture("impulses", duration_s=1))
        replacement.replace(view["path"])
        self.assertNotEqual(hashlib.sha256(Path(view["path"]).read_bytes()).hexdigest(), view["source_sha256"])
        for action in ("events", "derive", "export"):
            self.app.dispatch(action, {"session_id": view["id"]})
            self.assertTrue(self.app.jobs.wait(10))
            job = self.app.jobs.snapshot()["current"]
            self.assertEqual(job["status"], "failed", job)
            self.assertIn("Raw session changed", job["error"])
        self.assertIsNone(self.app.snapshot()["sessions"][0]["event_comparison"])

    def test_open_rejects_different_validated_snapshot_identity(self):
        from contactmic.lab_fixtures import make_fixture
        from contactmic.lab_session import save_recording
        recording = make_fixture("tones", duration_s=1)
        path = self.app.workspace / "identity.cmlab"
        save_recording(path, recording)
        recording.metadata["original_file_sha256"] = "0" * 64
        with patch.object(self.app, "_recording", return_value=recording):
            self.app.dispatch("open", {"path": str(path)})
            self.assertTrue(self.app.jobs.wait(10))
        self.assertEqual(self.app.jobs.snapshot()["current"]["status"], "failed")
        self.assertIn("changed while opening", self.app.jobs.snapshot()["current"]["error"])
        self.assertEqual(self.app.snapshot()["sessions"], [])


class ActualLaunchTests(unittest.TestCase):
    def test_launch_serve_and_reopen_in_new_process(self):
        from contactmic.lab_fixtures import make_fixture
        from contactmic.lab_session import save_recording
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "demo.cmlab"
            save_recording(path, make_fixture("tones", duration_s=0.75, rate_hz=1024))
            for _ in range(2):
                process = subprocess.Popen([sys.executable, "-m", "contactmic.lab_app", "--no-browser", "--workspace", directory, "--open", str(path)],
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                try:
                    line = process.stdout.readline()
                    self.assertTrue(line, process.stderr.read() if process.poll() is not None else "missing launch receipt")
                    launch = json.loads(line)
                    self.assertFalse(launch["hardware_opened"])
                    url = urlsplit(launch["url"])
                    token = parse_qs(url.fragment)["token"][0]
                    deadline = time.monotonic() + 20
                    while time.monotonic() < deadline:
                        connection = http.client.HTTPConnection(url.hostname, url.port, timeout=5)
                        connection.request("GET", "/api/state", headers={"X-ContactMic-Token": token})
                        response = connection.getresponse()
                        result = json.loads(response.read())
                        connection.close()
                        if result["jobs"]["current"]["status"] not in ("running", "cancelling"):
                            break
                        time.sleep(0.02)
                    self.assertEqual(result["jobs"]["current"]["status"], "complete", result["jobs"])
                    self.assertEqual(len(result["sessions"]), 1)
                finally:
                    process.terminate()
                    process.wait(timeout=5)
                    process.stdout.close()
                    process.stderr.close()


if __name__ == "__main__":
    unittest.main()
