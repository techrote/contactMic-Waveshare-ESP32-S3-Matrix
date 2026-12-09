#!/usr/bin/env python3
"""Actual browser/application qualification with explicit synthetic fixtures only.

Requires the optional, pinned browser tooling documented in CM-010-DESKTOP.md.
Every attempt retains receipt.json, screenshots and original .cmlab files.
This is software evidence and cannot satisfy a physical acquisition/audio gate.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import traceback
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def source_identity(application):
    import contactmic
    installed = Path(contactmic.__file__).resolve().parent
    if installed.is_relative_to((ROOT / "host" / "src").resolve()):
        raise RuntimeError("Browser qualification requires a normal installed package, not source-path or editable imports")
    identity = {"playwright_version": importlib.metadata.version("playwright"),
                "python": sys.version, "application_executable": str(application.resolve()) if application else None,
                "application_sha256": sha256(application) if application else None,
                "installed_package": {"path": str(installed), "version": importlib.metadata.version("contactmic-host")}}
    for key, command in (("source_commit", ["git", "rev-parse", "HEAD"]),
                         ("source_tree", ["git", "rev-parse", "HEAD^{tree}"]),
                         ("tracked_changes", ["git", "status", "--porcelain", "--untracked-files=no"])):
        try:
            identity[key] = subprocess.check_output(command, cwd=ROOT, text=True, timeout=10).strip()
        except (OSError, subprocess.SubprocessError):
            identity[key] = None
    paths = list((ROOT / "host" / "src" / "contactmic").glob("lab*.py"))
    paths += list((ROOT / "host" / "src" / "contactmic" / "lab_assets").glob("*"))
    paths += [Path(__file__).resolve()]
    identity["source_files_sha256"] = {path.relative_to(ROOT).as_posix(): sha256(path)
                                       for path in sorted(paths) if path.is_file()}
    installed_paths = list(installed.glob("lab*.py")) + list((installed / "lab_assets").glob("*"))
    identity["installed_files_sha256"] = {path.relative_to(installed).as_posix(): sha256(path)
                                          for path in sorted(installed_paths) if path.is_file()}
    return identity


def start_app(workspace, *, executable=None, recording=None):
    command = [str(executable.resolve())] if executable else [sys.executable, "-I", "-m", "contactmic.lab_app"]
    command += ["--no-browser", "--workspace", str(workspace)]
    if recording:
        command += ["--open", str(recording)]
    environment = os.environ.copy()
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, bufsize=1, env=environment, cwd=ROOT)
    lines = queue.Queue()
    threading.Thread(target=lambda: lines.put(process.stdout.readline()), daemon=True).start()
    try:
        line = lines.get(timeout=30)
        result = json.loads(line)
        if result.get("hardware_opened") is not False:
            raise AssertionError("Launch did not explicitly report offline operation")
        return process, result
    except BaseException:
        stop_app(process)
        raise


def stop_app(process):
    if process is None:
        return
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
    for stream in (process.stdout, process.stderr):
        if stream:
            stream.close()


def state(page):
    return page.evaluate("""async () => {
        const token = new URLSearchParams(location.hash.slice(1)).get('token');
        const response = await fetch('/api/state', {headers:{'X-ContactMic-Token':token}});
        if (!response.ok) throw Error('state request failed');
        return response.json();
    }""")


def perform(page, button, action, receipt):
    from playwright.sync_api import expect
    with page.expect_response(lambda response: urlsplit(response.url).path == "/api/" + action
                              and response.request.method == "POST", timeout=15000) as accepted:
        page.locator("#" + button).click()
    response = accepted.value
    payload = response.json()
    if response.status != 202:
        raise AssertionError(f"{action} was rejected: {payload}")
    job_id = payload["job_id"]
    deadline = time.monotonic() + 60
    while True:
        job = state(page)["jobs"]["current"]
        if job and job["id"] == job_id and job["status"] not in ("running", "cancelling"):
            break
        if time.monotonic() >= deadline:
            raise TimeoutError(f"{action} did not finish in 60 seconds")
        page.wait_for_timeout(100)
    receipt["actions"].append({"action": action, "job_id": job_id, "status": job["status"],
        "error": job["error"], "result": job["result"]})
    if job["status"] != "complete":
        raise AssertionError(f"{action} did not complete: {job}")
    expect(page.locator("#job-label")).to_have_text(action.replace("-", " ") + " · complete", timeout=15000)
    expect(page.locator("#error")).to_be_hidden()
    return job["result"]


def browser_checks(args):
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    workspace, download_directory = output / "workspace", output / "downloads"
    download_directory.mkdir()
    receipt = {"schema": "contactmic.cm010.browser-smoke.v1", "status": "running",
        "source_type": "explicit synthetic fixtures", "physical_acceptance": "HOLD",
        "physical_operation_requested": False, "actions": [], "screenshots": [], "page_errors": [],
        "unexpected_requests": [], "checks": {}, "elapsed_s": None}
    process = page = None
    started = time.monotonic()
    try:
        from playwright.sync_api import sync_playwright, expect
        from contactmic.lab_export import verify_export
        from contactmic.lab_listening import verify_listening
        from contactmic.lab_session import inspect_recording
        receipt["source_identity"] = source_identity(args.application)
        process, launch = start_app(workspace, executable=args.application)
        receipt["checks"]["launch_opens_no_hardware"] = launch["hardware_opened"] is False
        with sync_playwright() as playwright:
            launch_options = {"headless": True}
            if args.browser_executable:
                launch_options["executable_path"] = str(args.browser_executable)
            browser = getattr(playwright, args.browser).launch(**launch_options)
            receipt["browser_engine"] = args.browser
            receipt["browser_version"] = browser.version
            context = browser.new_context(viewport={"width": 1500, "height": 1050},
                                          device_scale_factor=1, accept_downloads=True)
            page = context.new_page()
            page.set_default_timeout(15000)
            page.on("pageerror", lambda error: receipt["page_errors"].append(str(error)))
            def request_observed(request):
                url = urlsplit(request.url)
                if url.hostname not in ("127.0.0.1", None):
                    receipt["unexpected_requests"].append({"method": request.method, "host": url.hostname, "path": url.path})
                if request.method == "POST" and url.path in ("/api/scan", "/api/capture-ble", "/api/capture-usb"):
                    raise AssertionError("Offline smoke attempted a physical action")
            page.on("request", request_observed)
            page.goto(launch["url"], wait_until="domcontentloaded")
            expect(page.locator("#connection")).to_have_text("Local connection")
            expect(page.locator(".session-card")).to_have_count(0)
            receipt["checks"]["no_automatic_fixture"] = state(page)["sessions"] == []
            page.screenshot(path=str(output / "01-empty.png"), full_page=True)
            receipt["screenshots"].append("01-empty.png")

            page.get_by_text("Synthetic test bench", exact=True).click()
            page.locator("#fixture").select_option("tones")
            page.locator("#demo-duration").fill("2")
            first = perform(page, "demo", "demo", receipt)
            expect(page.locator(".session-card")).to_have_count(1)
            expect(page.locator(".badge.synthetic")).to_have_text("SYNTHETIC FIXTURE · SOFTWARE ONLY")
            expect(page.locator("canvas")).to_have_count(3)
            first_path = Path(first["path"])
            first_hash = sha256(first_path)
            original = inspect_recording(first_path)
            assert original["metadata"]["source_kind"] == "synthetic"
            receipt["checks"]["fixture_persisted"] = {"path": str(first_path), "sha256": first_hash,
                "rows": original["sample_count"], "source_kind": "synthetic"}

            # Exercise actual pointer selection in the rendered waveform.
            canvas = page.locator("canvas.waveform").first
            box = canvas.bounding_box()
            page.mouse.move(box["x"] + box["width"] * .3, box["y"] + box["height"] * .5)
            page.mouse.down()
            page.mouse.move(box["x"] + box["width"] * .75, box["y"] + box["height"] * .5, steps=10)
            page.mouse.up()
            drag_start, drag_end = float(page.locator("#start").input_value()), float(page.locator("#end").input_value())
            assert 0 <= drag_start < drag_end <= 2
            receipt["checks"]["pointer_selection"] = {"start_s": drag_start, "end_s": drag_end}
            # Known numeric selection provides a reproducible analysis comparison.
            page.locator("#start").fill("0.25")
            page.locator("#end").fill("1.75")
            perform(page, "analyze", "analyze", receipt)
            selected = state(page)["sessions"][0]
            assert selected["selection"] == {"start_s": .25, "end_s": 1.75}
            assert selected["analysis"]["timing"]["sample_rows"] < original["sample_count"]
            receipt["checks"]["selected_rows"] = selected["analysis"]["timing"]["sample_rows"]

            for stamp, label in (("0.5", "reference A"), ("1.0", "reference B")):
                page.locator("#marker-time").fill(stamp)
                page.locator("#marker-label").fill(label)
                perform(page, "marker-add", "markers", receipt)
            expect(page.locator(".marker-row")).to_have_count(2)
            perform(page, "event-compare", "events", receipt)
            page.locator("#fundamental").fill("64")
            perform(page, "harmonics", "harmonics", receipt)
            assert page.locator("#harmonic-result table tbody tr").count() > 0

            report = perform(page, "export", "export", receipt)
            report_link = page.locator("#downloads a").filter(has_text=report["name"])
            with page.expect_download() as saved:
                report_link.click()
            downloaded_report = download_directory / report["name"]
            saved.value.save_as(str(downloaded_report))
            receipt["checks"]["report_verification"] = verify_export(downloaded_report)

            page.locator("#listening-controls > summary").click()
            derived = perform(page, "derive", "derive", receipt)
            expect(page.locator("audio")).to_have_count(1)
            listening = Path(derived["path"])
            receipt["checks"]["listening_verification"] = verify_listening(listening)
            assert derived["diagnostics"]["counts"]["physical_samples_recovered"] == 0
            # Explicit metadata loading verifies actual browser PCM decoding;
            # playback remains stopped and no physical capture is requested.
            page.locator("audio").evaluate("audio => audio.load()")
            page.wait_for_function("() => document.querySelector('audio').readyState >= 1", timeout=15000)
            duration = page.locator("audio").evaluate("audio => audio.duration")
            expected_duration = derived["diagnostics"]["counts"]["pcm_samples"] / derived["diagnostics"]["output_rate_hz"]
            assert abs(duration - expected_duration) < 1 / derived["diagnostics"]["output_rate_hz"]
            receipt["checks"]["browser_pcm_decoded_duration_s"] = duration
            expect(page.locator("#downloads a")).to_have_count(4)
            assert sha256(first_path) == first_hash
            receipt["checks"]["raw_bytes_unchanged_after_processing"] = True

            page.locator("#fixture").select_option("gaps")
            perform(page, "demo", "demo", receipt)
            expect(page.locator(".session-card")).to_have_count(2)
            perform(page, "compare", "compare", receipt)
            expect(page.locator("#comparison-panel")).to_be_visible()
            current = state(page)
            gapped = next(view for view in current["sessions"] if view["id"] != first["session_id"])
            assert gapped["analysis"]["timing"]["source_missing_intervals"] > 0
            receipt["checks"]["gaps_reported"] = gapped["analysis"]["timing"]["source_missing_intervals"]
            page.screenshot(path=str(output / "02-comparison.png"), full_page=True)
            receipt["screenshots"].append("02-comparison.png")

            # A real application process restart must reopen exact raw bytes and
            # hash-bound marker sidecars without generating a new fixture.
            stop_app(process)
            process, reopened = start_app(workspace, executable=args.application, recording=first_path)
            page.goto(reopened["url"], wait_until="domcontentloaded")
            expect(page.locator("#job-label")).to_have_text("open · complete", timeout=60000)
            expect(page.locator(".session-card")).to_have_count(1)
            expect(page.locator(".marker-row")).to_have_count(2)
            restored = state(page)["sessions"][0]
            assert restored["source_sha256"] == first_hash
            assert sha256(first_path) == first_hash
            receipt["checks"]["restart_reopens_same_bytes_and_markers"] = True
            page.screenshot(path=str(output / "03-reopened.png"), full_page=True)
            receipt["screenshots"].append("03-reopened.png")
            assert not receipt["page_errors"], receipt["page_errors"]
            assert not receipt["unexpected_requests"], receipt["unexpected_requests"]
            receipt["checks"]["browser_errors"] = 0
            context.close()
            browser.close()
        receipt["status"] = "passed"
        return 0
    except BaseException as exc:
        receipt["status"] = "failed"
        receipt["error"] = f"{type(exc).__name__}: {exc}"
        receipt["traceback"] = traceback.format_exc()
        if page:
            try:
                page.screenshot(path=str(output / "failure.png"), full_page=True)
                receipt["screenshots"].append("failure.png")
            except Exception:
                pass
        return 1
    finally:
        stop_app(process)
        receipt["elapsed_s"] = time.monotonic() - started
        for name in receipt["screenshots"]:
            receipt.setdefault("screenshot_sha256", {})[name] = sha256(output / name)
        (output / "receipt.json").write_text(json.dumps(receipt, indent=2, sort_keys=True, allow_nan=False) + "\n")
        print(json.dumps({"status": receipt["status"], "receipt": str(output / "receipt.json"),
            "physical_acceptance": "HOLD", "elapsed_s": receipt["elapsed_s"]}))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="new attempt directory; never overwritten")
    parser.add_argument("--browser", choices=("chromium", "firefox", "webkit"), default="chromium")
    parser.add_argument("--browser-executable", "--chromium", dest="browser_executable", type=Path,
                        help="optional browser executable; --chromium is a compatibility alias")
    parser.add_argument("--application", type=Path, help="optional portable ContactMicLab executable")
    return browser_checks(parser.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
