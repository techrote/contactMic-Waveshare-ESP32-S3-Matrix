"""Frozen Windows entry; import check never starts capture or device discovery."""
import multiprocessing
import sys


def main():
    multiprocessing.freeze_support()
    if sys.argv[1:] == ["--package-import-check"]:
        import json
        import numpy
        import bleak
        import bleak.backends.winrt.client
        import bleak.backends.winrt.scanner
        import serial
        import sounddevice
        print(json.dumps({"numpy": numpy.__version__, "ble_import": True,
                          "serial_import": True, "portaudio_loaded": True,
                          "capture_started": False, "physical_acceptance": "HOLD"}))
        return 0
    from contactmic.lab_cli import main as laboratory
    return laboratory()


if __name__ == "__main__":
    raise SystemExit(main())
