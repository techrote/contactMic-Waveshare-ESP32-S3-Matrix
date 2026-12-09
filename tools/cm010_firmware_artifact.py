#!/usr/bin/env python3
"""Collect exact CM-010 build bytes and identities; never run a flash command."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
from importlib import metadata as package_metadata
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile

PROJECTS = {"firmware": "contactmic", "firmware-usb": "contactmic_usb"}
MAX_JSON_BYTES = 8 * 1024 * 1024


class ArtifactError(ValueError):
    """An incomplete, inconsistent or unsafe artifact input."""


def _regular_file(path):
    path = Path(path)
    try:
        mode = path.stat().st_mode
    except OSError as exc:
        raise ArtifactError(f"required file unavailable: {path}") from exc
    if not stat.S_ISREG(mode):
        raise ArtifactError(f"required input is not a regular file: {path}")
    if path.stat().st_size == 0:
        raise ArtifactError(f"required input is empty: {path}")
    return path


def _contained_file(root, value, label):
    if not isinstance(value, str) or not value or "\0" in value:
        raise ArtifactError(f"{label} must name a file")
    raw = Path(value)
    if ".." in raw.parts:
        raise ArtifactError(f"{label} contains parent traversal")
    candidate = raw if raw.is_absolute() else root / raw
    candidate = Path(os.path.abspath(candidate))
    try:
        candidate.relative_to(root)
        candidate.resolve(strict=True).relative_to(root.resolve(strict=True))
    except (OSError, ValueError) as exc:
        raise ArtifactError(f"{label} escapes build directory or is unavailable: {value}") from exc
    return _regular_file(candidate)


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ArtifactError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _json_snapshot(path):
    path = _regular_file(path)
    if path.stat().st_size > MAX_JSON_BYTES:
        raise ArtifactError(f"JSON input too large: {path}")
    raw = path.read_bytes()
    try:
        value = json.loads(raw, object_pairs_hook=_pairs,
                           parse_constant=lambda value: (_ for _ in ()).throw(ArtifactError(f"non-finite JSON constant: {value}")))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ArtifactError(f"malformed JSON: {path}") from exc
    if not isinstance(value, dict):
        raise ArtifactError(f"JSON object required: {path}")
    return value, hashlib.sha256(raw).hexdigest()


def _file_identity(path):
    with _regular_file(path).open("rb") as source:
        before = os.fstat(source.fileno())
        digest = hashlib.file_digest(source, "sha256").hexdigest()
        after = os.fstat(source.fileno())
    fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
    current = path.stat()
    if any(getattr(before, field) != getattr(after, field)
           or getattr(after, field) != getattr(current, field) for field in fields):
        raise ArtifactError(f"input changed during hashing: {path}")
    return {"sha256": digest, "bytes": before.st_size}


def plan_artifacts(repository_root, project, build_log):
    """Validate all paths and bytes before publishing any output directory."""
    root = Path(repository_root).resolve(strict=True)
    if project not in PROJECTS:
        raise ArtifactError("project must be firmware or firmware-usb")
    project_dir = root / project
    if not project_dir.resolve(strict=True).is_relative_to(root):
        raise ArtifactError("project directory escapes repository")
    build = (project_dir / "build").resolve(strict=True)
    if not build.is_relative_to(project_dir.resolve(strict=True)):
        raise ArtifactError("build directory escapes project")
    description_path = _contained_file(build, "project_description.json", "project description")
    description, description_hash = _json_snapshot(description_path)
    if description.get("project_name") != PROJECTS[project] or description.get("target") != "esp32s3":
        raise ArtifactError("unexpected project name or target")
    for key, expected in (("project_path", project_dir), ("build_dir", build)):
        value = description.get(key)
        if not isinstance(value, str) or Path(value).resolve() != expected.resolve():
            raise ArtifactError(f"project description {key} does not match this build")
    for key in ("config_file", "idf_path", "c_compiler", "git_revision"):
        if not isinstance(description.get(key), str) or not description[key]:
            raise ArtifactError(f"project description {key} must be a nonempty string")
    if Path(description["config_file"]).resolve() != (project_dir / "sdkconfig").resolve():
        raise ArtifactError("project description config_file does not match sdkconfig")
    elf = _contained_file(build, description.get("app_elf"), "application ELF")
    app = _contained_file(build, description.get("app_bin"), "application binary")
    boot_elf = _contained_file(build, description.get("bootloader_elf"), "bootloader ELF")
    flash_path = _contained_file(build, "flasher_args.json", "flasher arguments")
    flash, flash_hash = _json_snapshot(flash_path)
    flash_files = flash.get("flash_files")
    if not isinstance(flash_files, dict) or not 1 <= len(flash_files) <= 256:
        raise ArtifactError("flasher_args.json needs a bounded flash_files mapping")
    images, seen_offsets = [], set()
    for offset, value in flash_files.items():
        try:
            address = int(offset, 0)
        except (TypeError, ValueError) as exc:
            raise ArtifactError(f"invalid flash offset: {offset}") from exc
        if not 0 <= address < 2**32 or address in seen_offsets:
            raise ArtifactError("flash offsets must be unique unsigned 32-bit addresses")
        seen_offsets.add(address)
        image = _contained_file(build, value, "flash image")
        if address + image.stat().st_size > 2**32:
            raise ArtifactError("flash image extends beyond unsigned 32-bit address space")
        images.append({"offset": address, "offset_hex": hex(address),
                       "source": image, "path_from_build": image.relative_to(build).as_posix()})
    images.sort(key=lambda row: row["offset"])
    for left, right in zip(images, images[1:]):
        if left["offset"] + left["source"].stat().st_size > right["offset"]:
            raise ArtifactError("flash image address ranges overlap")
    required_images = (app, _contained_file(build, "bootloader/bootloader.bin", "bootloader binary"),
                       _contained_file(build, "partition_table/partition-table.bin", "partition table"))
    actual = {row["source"].resolve() for row in images}
    if any(path.resolve() not in actual for path in required_images):
        raise ArtifactError("flash_files omits application, bootloader or partition table")
    files = {}

    def add(source, relative=None, expected_hash=None):
        source = _regular_file(source)
        relative = Path(relative) if relative is not None else source.relative_to(root)
        name = relative.as_posix()
        if relative.is_absolute() or ".." in relative.parts:
            raise ArtifactError("artifact output path must be relative and contained")
        identity = _file_identity(source)
        if expected_hash is not None and identity["sha256"] != expected_hash:
            raise ArtifactError(f"metadata changed after parsing: {source}")
        entry = {"source": source, "path": name, **identity}
        if name in files and files[name] != entry:
            raise ArtifactError(f"artifact path collision: {name}")
        files[name] = entry

    add(description_path, expected_hash=description_hash)
    add(flash_path, expected_hash=flash_hash)
    for path in (elf, _contained_file(build, str(elf.with_suffix(".map")), "application map"),
                 boot_elf, _contained_file(build, str(boot_elf.with_suffix(".map")), "bootloader map"),
                 _contained_file(build, "flash_args", "flash arguments"),
                 _contained_file(project_dir, "sdkconfig", "sdkconfig"),
                 _contained_file(project_dir, "sdkconfig.defaults", "sdkconfig defaults")):
        add(path)
    for row in images:
        add(row["source"])
    add(Path(build_log).resolve(strict=True), "build.log")
    if project == "firmware-usb":
        add(_contained_file(project_dir, "components/contactmic_usb/dependencies.lock.cmake", "USB dependency lock"))
        config = (project_dir / "sdkconfig").read_text(encoding="utf-8")
        if re.search(r"^CONFIG_(BT_ENABLED|ESP_WIFI_ENABLED)=y$", config, re.MULTILINE):
            raise ArtifactError("USB-only artifact unexpectedly enables a radio")
    return {"root": root, "project": project, "build": build, "description": description,
            "files": files, "flash_images": images}


def _command(args):
    # These callers supply only fixed identity commands and authorized paths.
    # Keep the actual repository and bounded diagnostics visible on CI failure.
    label = json.dumps([str(arg) for arg in args], ensure_ascii=True)
    if len(label) > 2048:
        label = label[:2048] + "... [truncated]"

    def excerpt(value, limit):
        if isinstance(value, bytes):
            value = value.decode("utf-8", errors="replace")
        value = str(value or "").strip()
        return value if len(value) <= limit else value[:limit] + "... [truncated]"

    try:
        result = subprocess.run(args, check=True, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=30)
    except subprocess.CalledProcessError as exc:
        raise ArtifactError(f"identity command failed (exit {exc.returncode}): {label}; "
                            f"stderr={excerpt(exc.stderr, 2048)!r}; "
                            f"stdout={excerpt(exc.stdout, 1024)!r}") from exc
    except subprocess.TimeoutExpired as exc:
        raise ArtifactError(f"identity command timed out after {exc.timeout}s: {label}; "
                            f"stderr={excerpt(exc.stderr, 2048)!r}; "
                            f"stdout={excerpt(exc.stdout, 1024)!r}") from exc
    except OSError as exc:
        raise ArtifactError(f"identity command unavailable: {label}; {excerpt(exc, 512)}") from exc
    if len(result.stdout) > 65536:
        raise ArtifactError(f"identity command returned excessive output: {label}")
    return result.stdout.strip()


def _git_identity(root):
    # The caller admits exactly the checkout, matched IDF_PATH, or pinned
    # TinyUSB build checkout. Trust that canonical repository only, for this
    # invocation; do not modify global Git configuration or waive cleanliness.
    root = Path(root).resolve(strict=True)
    prefix = ["git", "-c", "safe.directory=", "-c", f"safe.directory={root}",
              "-C", str(root)]
    status = _command(prefix + ["status", "--porcelain=v1", "--untracked-files=no"])
    return {"head": _command(prefix + ["rev-parse", "HEAD"]),
            "tree": _command(prefix + ["rev-parse", "HEAD^{tree}"]),
            "tracked_clean": not status, "tracked_status": status}


def _toolchain_identity(plan):
    description = plan["description"]
    idf_env = os.environ.get("IDF_PATH")
    if not idf_env:
        raise ArtifactError("activate the ESP-IDF build environment (IDF_PATH is absent)")
    idf = Path(idf_env).resolve(strict=True)
    if Path(description.get("idf_path", "")).resolve() != idf:
        raise ArtifactError("project description IDF path differs from activated environment")
    compiler = shutil.which("xtensa-esp32s3-elf-gcc")
    if compiler is None:
        raise ArtifactError("activated ESP32-S3 compiler is unavailable")
    if Path(description.get("c_compiler", "")).resolve() != Path(compiler).resolve():
        raise ArtifactError("configured compiler differs from activated ESP32-S3 compiler")
    version = _command([sys.executable, str(idf / "tools/idf.py"), "--version"])
    if version != "ESP-IDF v5.5.5":
        raise ArtifactError(f"required ESP-IDF v5.5.5 identity differs: {version}")
    try:
        esptool_version = package_metadata.version("esptool")
    except package_metadata.PackageNotFoundError as exc:
        raise ArtifactError("esptool distribution identity is unavailable") from exc
    idf_git = _git_identity(idf)
    if not idf_git["tracked_clean"]:
        raise ArtifactError("ESP-IDF tracked source is dirty")
    return {"idf": {"version": version, "git": idf_git,
                    "project_description_idf_revision": description.get("git_revision")},
            "compiler": {"path": compiler, "version": _command([compiler, "--version"])},
            "python": {"executable": sys.executable, "version": platform.python_version()},
            "esptool_distribution_version": esptool_version,
            "container_image": os.environ.get("CM010_IDF_CONTAINER_IMAGE"),
            "container_digest": os.environ.get("CM010_IDF_CONTAINER_DIGEST")}


def _tinyusb_identity(plan):
    if plan["project"] != "firmware-usb":
        return None
    lock = plan["root"] / "firmware-usb/components/contactmic_usb/dependencies.lock.cmake"
    match = re.search(r'set\(CMU_TINYUSB_COMMIT\s+"([0-9a-f]{40})"\)', lock.read_text(encoding="utf-8"))
    if not match:
        raise ArtifactError("TinyUSB lock commit is unavailable")
    checkout = plan["build"] / "_deps/cm009_tinyusb-src"
    observed = _git_identity(checkout)
    if observed["head"] != match[1] or not observed["tracked_clean"]:
        raise ArtifactError("resolved TinyUSB checkout differs from clean pinned source")
    return {"expected_commit": match[1], "resolved": observed}


def _copy_verified(entry, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    size = 0
    with entry["source"].open("rb") as source, destination.open("xb") as target:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            target.write(block)
            digest.update(block)
            size += len(block)
        target.flush()
        os.fsync(target.fileno())
    if size != entry["bytes"] or digest.hexdigest() != entry["sha256"]:
        raise ArtifactError(f"input changed since validation: {entry['source']}")
    if _file_identity(destination) != {"sha256": entry["sha256"], "bytes": entry["bytes"]}:
        raise ArtifactError(f"copied artifact verification failed: {destination}")


def collect_artifacts(project, output, build_log, *, repository_root=None):
    root = Path(repository_root or Path(__file__).resolve().parents[1]).resolve(strict=True)
    output = Path(output).absolute()
    if output.exists() or output.is_symlink():
        raise ArtifactError("artifact output already exists; use a fresh destination")
    plan = plan_artifacts(root, project, build_log)
    if output.resolve().is_relative_to(plan["build"]):
        raise ArtifactError("artifact output cannot be inside its input build directory")
    git = _git_identity(root)
    if not git["tracked_clean"]:
        raise ArtifactError("tracked repository source is dirty; collect an exact committed build")
    toolchain = _toolchain_identity(plan)
    tinyusb = _tinyusb_identity(plan)
    workflow = {name: os.environ.get(name) for name in (
        "GITHUB_REPOSITORY", "GITHUB_WORKFLOW", "GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT",
        "GITHUB_JOB", "GITHUB_EVENT_NAME", "GITHUB_REF", "GITHUB_SHA", "GITHUB_HEAD_REF")}
    manifest = {
        "schema": "contactmic.cm010.firmware-artifact.v1",
        "collected_utc": datetime.now(timezone.utc).isoformat(),
        "project": project, "target": "esp32s3", "source": git,
        "source_identity_scope": "Checked-out HEAD and collected build bytes; CI clean configure/build ties them. Physical runtime identity remains a separate gate.",
        "github_sha_is_not_assumed_checkout_sha": True,
        "toolchain": toolchain, "tinyusb": tinyusb, "workflow": workflow,
        "physical_disposition": "HOLD; experimental software build artifact only",
        "medium_timing_disposition": "Unchanged acquisition gate remains blocked",
        "ble_hardware_disposition": "HOLD",
        "physical_operation_performed": False,
        "flash_arguments_preserved_verbatim_not_executed": True,
        "flash_images": [{"offset": row["offset"], "offset_hex": row["offset_hex"],
                          "path_from_build": row["path_from_build"],
                          "artifact_path": row["source"].relative_to(root).as_posix()}
                         for row in plan["flash_images"]],
        "files": {name: {"sha256": entry["sha256"], "bytes": entry["bytes"]}
                  for name, entry in sorted(plan["files"].items())},
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix="cm010-artifact-", dir=output.parent))
    try:
        for name, entry in sorted(plan["files"].items()):
            _copy_verified(entry, stage / name)
        if _git_identity(root) != git or _tinyusb_identity(plan) != tinyusb:
            raise ArtifactError("source identity changed while collecting artifacts")
        with (stage / "manifest.json").open("x", encoding="utf-8") as target:
            json.dump(manifest, target, indent=2, sort_keys=True, allow_nan=False)
            target.write("\n")
            target.flush()
            os.fsync(target.fileno())
        if output.exists() or output.is_symlink():
            raise ArtifactError("artifact destination appeared during collection")
        os.replace(stage, output)
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, choices=sorted(PROJECTS))
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--build-log", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        manifest = collect_artifacts(args.project, args.output, args.build_log)
    except (ArtifactError, OSError) as exc:
        parser.exit(1, f"artifact collection failed: {exc}\n")
    print(json.dumps({"artifact_directory": str(args.output.resolve()),
                      "source_head": manifest["source"]["head"],
                      "files": len(manifest["files"]),
                      "physical_disposition": manifest["physical_disposition"]}, sort_keys=True))


if __name__ == "__main__":
    main()
