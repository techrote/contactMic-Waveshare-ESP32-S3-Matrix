"""Build a scoped experimental Windows evaluator; never operate hardware."""
import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def run(command, log=None, timeout=600):
    if log is None:
        return subprocess.check_output(command, cwd=ROOT, text=True, encoding="utf-8",
                                       errors="replace", timeout=timeout).strip()
    with Path(log).open("w", encoding="utf-8") as output:
        subprocess.run(command, cwd=ROOT, stdout=output, stderr=subprocess.STDOUT,
                       check=True, timeout=timeout)


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for data in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(data)
    return digest.hexdigest()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--browser-smoke", action="store_true")
    args = parser.parse_args(argv)
    if os.name != "nt":
        parser.error("Windows evaluator must be built and executed on Windows")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    receipt = {"schema": "contactmic.lab.windows-build.v1", "status": "running",
               "physical_acceptance": "HOLD", "signing": "unsigned experimental evaluator",
               "platform": platform.platform(), "python": sys.version,
               "source_commit": run(["git", "rev-parse", "HEAD"]),
               "source_tree": run(["git", "rev-parse", "HEAD^{tree}"]),
               "tracked_changes": run(["git", "status", "--porcelain", "--untracked-files=no"]),
               "github_run_id": os.environ.get("GITHUB_RUN_ID"),
               "github_run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
               "github_job": os.environ.get("GITHUB_JOB"), "hardware_opened": False}
    try:
        if receipt["tracked_changes"]:
            raise RuntimeError("exact-source packaging requires a clean tracked tree")
        for name, expected in (("PyInstaller", "6.16.0"), ("numpy", "2.3.5")):
            if importlib.metadata.version(name) != expected:
                raise RuntimeError(name + " pin mismatch")
        (output / "resolved-requirements.txt").write_text(
            run([sys.executable, "-m", "pip", "freeze", "--all"]) + "\n", encoding="utf-8")
        command = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
                   "--onedir", "--name", "ContactMicLab", "--distpath", str(output),
                   "--workpath", str(ROOT / "build" / "pyinstaller"),
                   "--specpath", str(ROOT / "build"), "--copy-metadata", "contactmic-host"]
        for package in ("contactmic", "numpy", "bleak", "serial", "winrt", "_sounddevice_data"):
            command += ["--collect-all", package]
        command += ["--hidden-import", "sounddevice", "--hidden-import", "_cffi_backend",
                    str(ROOT / "tools" / "cm010_lab_entry.py")]
        run(command, output / "pyinstaller.log")
        executable = output / "ContactMicLab" / "ContactMicLab.exe"
        if not executable.is_file():
            raise RuntimeError("frozen evaluator is missing")
        docs = output / "docs"
        docs.mkdir()
        for source in sorted((ROOT / "docs").glob("CM-010-*.md")):
            shutil.copy2(source, docs / source.name)
        for name in ("CM-009-ACQUISITION-REVIEW.md", "CM-009-USB-AUDIO-CONTRACT.md"):
            shutil.copy2(ROOT / "docs" / name, docs / name)
        shutil.copy2(ROOT / "tools" / "requirements-cm010-windows.txt", output)
        (output / "START-LAB.cmd").write_text(
            '@echo off\nsetlocal\ncd /d "%~dp0"\n'
            '"%~dp0ContactMicLab\\ContactMicLab.exe" --workspace "%~dp0sessions" %*\n'
            'if errorlevel 1 pause\n', encoding="utf-8")
        (output / "README.txt").write_text(
            "ContactMic experimental vibration laboratory — DRAFT / HOLD\n\n"
            "Extract the entire artifact. Run START-LAB.cmd. No Python installation is needed.\n"
            "The local browser application starts offline and does not connect automatically.\n"
            "Use Create synthetic demo explicitly, or open qualification/cli/synthetic-tones.cmlab.\n"
            "The ContactMicLab folder contains required runtime files; keep it intact.\n"
            "Close the console with Ctrl+C to stop the server.\n\n"
            "48 kHz listening/UAC audio is derived output, never a physical acquisition claim.\n"
            "No hardware acceptance, signature certification or absolute calibration is supplied.\n"
            "The Windows executable is unsigned. Firmware artifacts require separate operator review.\n"
            "See docs/CM-010-LABORATORY.md, build-receipt.json and SHA256SUMS.json.\n",
            encoding="utf-8")
        qualification = output / "qualification"
        qualification.mkdir()
        run([sys.executable, "-I", str(ROOT / "tools" / "cm010_package_smoke.py"),
             "--executable", str(executable), "--output", str(qualification / "cli")],
            output / "package-smoke.log", timeout=300)
        if args.browser_smoke:
            run([sys.executable, "-I", str(ROOT / "tools" / "cm010_browser_smoke.py"),
                 "--application", str(executable), "--output", str(qualification / "browser")],
                output / "browser-smoke.log", timeout=300)
        receipt["status"] = "pass"
    except Exception as exc:
        receipt.update(status="fail", error=type(exc).__name__ + ": " + str(exc))
        print(receipt["error"], file=sys.stderr)
    finally:
        (output / "build-receipt.json").write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        inventory = {path.relative_to(output).as_posix(): {"sha256": sha256(path), "bytes": path.stat().st_size}
                     for path in sorted(output.rglob("*")) if path.is_file() and path.name != "SHA256SUMS.json"}
        (output / "SHA256SUMS.json").write_text(json.dumps(inventory, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 0 if receipt["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
