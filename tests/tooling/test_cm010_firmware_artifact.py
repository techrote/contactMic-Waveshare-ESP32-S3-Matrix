"""Independent fixture checks for firmware evidence collection; no ESP-IDF or hardware."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[2] / "tools/cm010_firmware_artifact.py"
SPEC = importlib.util.spec_from_file_location("cm010_firmware_artifact", SCRIPT)
collector = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(collector)


class FirmwareArtifactTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.project = self.root / "firmware-usb"
        self.build = self.project / "build"
        self.files = {
            "contactmic_usb.elf": b"independent ELF fixture\0",
            "contactmic_usb.bin": bytes(range(16)),
            "contactmic_usb.map": b"fixture map\n",
            "bootloader/bootloader.elf": b"bootloader ELF fixture",
            "bootloader/bootloader.map": b"bootloader map fixture",
            "bootloader/bootloader.bin": b"BOOT",
            "partition_table/partition-table.bin": b"PART",
            "flash_args": b"0x0 bootloader/bootloader.bin\n",
        }
        for name, value in self.files.items():
            path = self.build / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(value)
        (self.project / "sdkconfig").write_text("# CONFIG_BT_ENABLED is not set\n", encoding="utf-8")
        (self.project / "sdkconfig.defaults").write_text("CONFIG_IDF_TARGET=\"esp32s3\"\n", encoding="utf-8")
        lock = self.project / "components/contactmic_usb/dependencies.lock.cmake"
        lock.parent.mkdir(parents=True)
        lock.write_text('set(CMU_TINYUSB_COMMIT "' + "1" * 40 + '")\n', encoding="utf-8")
        self.description = {
            "project_name": "contactmic_usb", "target": "esp32s3",
            "project_path": str(self.project), "build_dir": str(self.build),
            "config_file": str(self.project / "sdkconfig"),
            "app_elf": "contactmic_usb.elf",
            "app_bin": str(self.build / "contactmic_usb.bin"),
            "bootloader_elf": "bootloader/bootloader.elf",
            "idf_path": str(self.root / "idf"),
            "c_compiler": str(self.root / "toolchain/gcc"),
            "git_revision": "v5.5.5",
        }
        self.flash = {"flash_files": {
            "0x0": "bootloader/bootloader.bin",
            "0x8000": "partition_table/partition-table.bin",
            "0x10000": "contactmic_usb.bin",
        }}
        self.log = self.root / "build-output.log"
        self.log.write_bytes(b"synthetic build log; no firmware was compiled\n")
        self.write_metadata()
        self.git = {"head": "2" * 40, "tree": "3" * 40,
                    "tracked_clean": True, "tracked_status": ""}

    def write_metadata(self):
        (self.build / "project_description.json").write_text(json.dumps(self.description), encoding="utf-8")
        (self.build / "flasher_args.json").write_text(json.dumps(self.flash), encoding="utf-8")

    def plan(self):
        return collector.plan_artifacts(self.root, "firmware-usb", self.log)

    def collect(self, destination):
        with mock.patch.object(collector, "_git_identity", return_value=self.git), \
             mock.patch.object(collector, "_toolchain_identity", return_value={"fixture_only": True}), \
             mock.patch.object(collector, "_tinyusb_identity", return_value={"fixture_only": True}):
            return collector.collect_artifacts("firmware-usb", destination, self.log, repository_root=self.root)

    def test_copies_exact_known_bytes_and_preserves_offset_mapping(self):
        output = self.root / "artifacts/usb"
        report = self.collect(output)
        actual = json.loads((output / "manifest.json").read_text())
        self.assertEqual(actual, report)
        for name, raw in self.files.items():
            relative = "firmware-usb/build/" + name
            self.assertEqual((output / relative).read_bytes(), raw)
            self.assertEqual(report["files"][relative]["sha256"], hashlib.sha256(raw).hexdigest())
            self.assertEqual(report["files"][relative]["bytes"], len(raw))
        self.assertEqual([row["offset"] for row in report["flash_images"]], [0, 0x8000, 0x10000])
        self.assertEqual(report["flash_images"][-1]["artifact_path"], "firmware-usb/build/contactmic_usb.bin")
        self.assertFalse(report["physical_operation_performed"])
        self.assertTrue(report["physical_disposition"].startswith("HOLD"))
        with self.assertRaisesRegex(collector.ArtifactError, "already exists"):
            self.collect(output)

    def test_missing_image_map_and_flash_members_are_refused(self):
        for name in ("contactmic_usb.bin", "contactmic_usb.map", "bootloader/bootloader.elf", "flash_args"):
            with self.subTest(name=name):
                path = self.build / name
                raw = path.read_bytes()
                path.unlink()
                with self.assertRaises(collector.ArtifactError):
                    self.plan()
                path.write_bytes(raw)
        self.flash["flash_files"].pop("0x8000")
        self.write_metadata()
        with self.assertRaisesRegex(collector.ArtifactError, "omits"):
            self.plan()

    def test_absolute_and_parent_escape_are_refused(self):
        secret = self.root / "outside.bin"
        secret.write_bytes(b"outside build; must never be copied")
        for value in (str(secret), "../sdkconfig"):
            with self.subTest(value=value):
                self.flash["flash_files"]["0x10000"] = value
                self.write_metadata()
                with self.assertRaises(collector.ArtifactError):
                    self.plan()

    def test_symlink_escape_is_refused(self):
        outside = self.root / "outside.map"
        outside.write_bytes(b"outside build")
        target = self.build / "contactmic_usb.map"
        target.unlink()
        try:
            target.symlink_to(outside)
        except OSError as exc:
            self.skipTest(f"symlink unavailable on this runner: {exc}")
        with self.assertRaises(collector.ArtifactError):
            self.plan()

    def test_overlapping_offsets_duplicate_json_and_wrong_target_fail(self):
        self.flash["flash_files"]["0x1"] = self.flash["flash_files"].pop("0x10000")
        self.write_metadata()
        with self.assertRaisesRegex(collector.ArtifactError, "overlap"):
            self.plan()
        (self.build / "flasher_args.json").write_text('{"flash_files":{},"flash_files":{}}', encoding="utf-8")
        with self.assertRaisesRegex(collector.ArtifactError, "duplicate"):
            self.plan()
        self.description["target"] = "esp32"
        self.write_metadata()
        with self.assertRaisesRegex(collector.ArtifactError, "target"):
            self.plan()

    def test_usb_radio_or_dirty_checkout_cannot_get_a_complete_bundle(self):
        (self.project / "sdkconfig").write_text("CONFIG_BT_ENABLED=y\n", encoding="utf-8")
        with self.assertRaisesRegex(collector.ArtifactError, "radio"):
            self.plan()
        (self.project / "sdkconfig").write_text("# radio disabled\n", encoding="utf-8")
        self.git["tracked_clean"] = False
        self.git["tracked_status"] = " M firmware-usb/main/app_main.c"
        output = self.root / "artifacts/dirty"
        with self.assertRaisesRegex(collector.ArtifactError, "dirty"):
            self.collect(output)
        self.assertFalse(output.exists())

    def test_interrupted_copy_does_not_publish_complete_directory(self):
        output = self.root / "artifacts/interrupted"
        with mock.patch.object(collector, "_copy_verified", side_effect=OSError("injected copy failure")):
            with self.assertRaisesRegex(OSError, "injected"):
                self.collect(output)
        self.assertFalse(output.exists())
        self.assertEqual(list(output.parent.iterdir()), [])

    def test_mutated_input_after_plan_is_rejected(self):
        plan = self.plan()
        entry = plan["files"]["firmware-usb/build/contactmic_usb.bin"]
        entry["source"].write_bytes(b"changed")
        with self.assertRaisesRegex(collector.ArtifactError, "changed since validation"):
            collector._copy_verified(entry, self.root / "copy.bin")

    def test_identity_failure_names_repository_and_bounds_diagnostics(self):
        args = ["git", "-C", str(self.root), "status", "--porcelain=v1"]
        failure = subprocess.CalledProcessError(128, args, output="output" * 1000,
            stderr="fatal: detected dubious ownership\n" + "detail" * 2000)
        with mock.patch.object(collector.subprocess, "run", side_effect=failure):
            with self.assertRaises(collector.ArtifactError) as caught:
                collector._command(args)
        message = str(caught.exception)
        self.assertIn(str(self.root), message)
        self.assertIn("exit 128", message)
        self.assertIn("dubious ownership", message)
        self.assertIn("truncated", message)
        self.assertLess(len(message), 5000)

    def test_identity_timeout_and_unavailable_command_are_distinct(self):
        for failure, phrase in ((subprocess.TimeoutExpired(["git"], 30, stderr=b"timed out"), "timed out"),
                                (FileNotFoundError("missing fixture executable"), "unavailable")):
            with self.subTest(phrase=phrase), mock.patch.object(collector.subprocess, "run", side_effect=failure):
                with self.assertRaisesRegex(collector.ArtifactError, phrase):
                    collector._command(["git", "--version"])

    @unittest.skipUnless(shutil.which("git"), "Git needed for real ownership-boundary regression")
    def test_scoped_git_trust_resolves_owner_mismatch_but_preserves_dirty_check(self):
        # Same negative-control mechanism used by Git's t0033-safe-directory.sh.
        prefix = ["git", "-c", "safe.directory=", "-c", f"safe.directory={self.root}",
                  "-C", str(self.root)]
        subprocess.run(prefix + ["init", "-q"], check=True, capture_output=True)
        tracked = self.root / "tracked.txt"
        tracked.write_bytes(b"committed fixture\n")
        subprocess.run(prefix + ["add", "tracked.txt"], check=True, capture_output=True)
        subprocess.run(prefix + ["-c", "user.name=CM010 fixture", "-c",
                                "user.email=cm010-fixture@example.invalid", "commit", "-qm", "fixture"],
                       check=True, capture_output=True)
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith("GIT_CONFIG_") and key not in
                       {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_TEST_ASSUME_DIFFERENT_OWNER"}}
        environment.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                           GIT_TEST_ASSUME_DIFFERENT_OWNER="1")
        with mock.patch.dict(os.environ, environment, clear=True):
            rejected = subprocess.run(["git", "-C", str(self.root), "status", "--porcelain=v1"],
                                      capture_output=True, text=True)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn("dubious ownership", rejected.stderr)
            identity = collector._git_identity(self.root)
            self.assertTrue(identity["tracked_clean"])
            self.assertEqual(len(identity["head"]), 40)
            still_untrusted = subprocess.run(["git", "-C", str(self.root), "status", "--porcelain=v1"],
                                             capture_output=True, text=True)
            self.assertNotEqual(still_untrusted.returncode, 0)  # No persistent/global trust was written.
            tracked.write_bytes(b"changed after commit\n")
            changed = collector._git_identity(self.root)
            self.assertFalse(changed["tracked_clean"])
            self.assertIn("tracked.txt", changed["tracked_status"])
            self.assertEqual(changed["head"], identity["head"])


if __name__ == "__main__":
    unittest.main()
