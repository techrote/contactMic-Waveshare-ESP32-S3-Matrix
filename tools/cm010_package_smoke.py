"""Run an actual installed/frozen laboratory through offline CLI and HTTP reopen.

No source-path injection, device discovery, flashing or physical capture.
Every attempted step has a receipt; failed output is retained.
"""
import argparse
import hashlib
import json
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit, parse_qs
from urllib.request import Request, urlopen


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--executable", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    root = args.output.resolve()
    root.mkdir(parents=True, exist_ok=False)
    command = [str(args.executable.resolve())] if args.executable else [sys.executable, "-I", "-m", "contactmic.lab_cli"]
    receipt = {"schema": "contactmic.lab.package-smoke.v1", "command": command,
               "source": "explicit synthetic fixtures", "hardware_opened": False,
               "physical_acceptance": "HOLD", "attempts": [], "status": "running"}

    def step(name, arguments):
        row = {"step": name, "status": "running"}
        receipt["attempts"].append(row)
        result = subprocess.run(command + arguments, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=90, cwd=root)
        (root / (name + ".stdout.txt")).write_text(result.stdout, encoding="utf-8")
        (root / (name + ".stderr.txt")).write_text(result.stderr, encoding="utf-8")
        row.update(returncode=result.returncode, status="pass" if result.returncode == 0 else "fail")
        if result.returncode:
            raise RuntimeError(name + " failed: " + result.stderr[-1000:])
        return result.stdout

    def reopen(recording, attempt):
        row = {"step": attempt, "status": "running"}
        receipt["attempts"].append(row)
        with (root / (attempt + ".stderr.txt")).open("w", encoding="utf-8") as stderr:
            process = subprocess.Popen(command + ["--no-browser", "--workspace", str(root / "workspace"),
                                                  "--open", str(recording)],
                                       stdout=subprocess.PIPE, stderr=stderr, text=True,
                                       encoding="utf-8", cwd=root)
            try:
                lines = queue.Queue()
                reader = threading.Thread(target=lambda: lines.put(process.stdout.readline()), daemon=True)
                reader.start()
                launch = json.loads(lines.get(timeout=30))
                if launch.get("hardware_opened") is not False:
                    raise AssertionError("launch did not establish offline status")
                url = urlsplit(launch["url"])
                origin = url.scheme + "://" + url.netloc
                token = parse_qs(url.fragment)["token"][0]
                with urlopen(origin + "/", timeout=10) as response:
                    html = response.read()
                if b"ContactMic" not in html:
                    raise AssertionError("packaged HTML missing")
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    request = Request(origin + "/api/state", headers={"X-ContactMic-Token": token})
                    with urlopen(request, timeout=10) as response:
                        state = json.load(response)
                    if state.get("sessions"):
                        view = state["sessions"][0]
                        if view["source_sha256"] != hashlib.sha256(recording.read_bytes()).hexdigest():
                            raise AssertionError("reopened view not bound to original recording")
                        count = view["inspection"]["sample_count"]
                        if count <= 0:
                            raise AssertionError("reopened synthetic recording has no samples")
                        row.update(status="pass", sample_count=count, assets_served=True)
                        return
                    time.sleep(.05)
                raise TimeoutError("packaged server did not finish reopening")
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=10)
                process.stdout.close()

    try:
        if args.executable:
            step("backend-imports", ["--package-import-check"])
        step("help", ["--help"])
        tones, gaps = root / "synthetic-tones.cmlab", root / "synthetic-gaps.cmlab"
        step("demo-tones", ["demo", str(tones), "--fixture", "tones", "--duration", "2"])
        step("demo-gaps", ["demo", str(gaps), "--fixture", "gaps", "--duration", "4"])
        step("verify", ["verify", str(tones)])
        step("analysis", ["analyze", str(tones), "--output", str(root / "analysis.json")])
        step("comparison", ["compare", str(tones), str(gaps)])
        step("listening", ["listen", str(tones), str(root / "derived-listening.wav")])
        step("export", ["export", str(tones), str(root / "report.zip"), "--start", "0.25", "--end", "1.75"])
        step("export-integrity", ["verify-export", str(root / "report.zip")])
        reopen(tones, "launch-reopen-1")
        reopen(tones, "launch-reopen-2")
        receipt["status"] = "pass"
    except Exception as exc:
        receipt.update(status="fail", error=type(exc).__name__ + ": " + str(exc))
        for row in receipt["attempts"]:
            if row["status"] == "running":
                row["status"] = "fail"
        print(receipt["error"], file=sys.stderr)
    finally:
        (root / "receipt.json").write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 0 if receipt["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
