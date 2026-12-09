"""Offline-first laboratory CLI; no arguments open the local desktop lab."""
from __future__ import annotations
import argparse
import asyncio
import json
import math
from pathlib import Path
import sys
import wave

from . import __version__
from .lab_session import (LabFormatError, load_recording, save_recording, inspect_recording,
                          verify_recording, recover_recording)


def _number(value):
    result = float(value)
    if not math.isfinite(result):
        raise argparse.ArgumentTypeError("expected a finite number")
    return result


def _json_file(path):
    if path is None:
        return None
    path = Path(path)
    if path.stat().st_size > 1048576:
        raise ValueError("configuration JSON exceeds 1 MiB")
    return json.loads(path.read_text(encoding="utf-8"))


def _write(value, path=None):
    data = json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n"
    if path:
        with Path(path).open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(data)
    else:
        print(data, end="")


def _selection(parser):
    parser.add_argument("--start", type=_number)
    parser.add_argument("--end", type=_number)
    parser.add_argument("--allow-incomplete", action="store_true")


def _analysis_options(parser):
    _selection(parser)
    parser.add_argument("--nperseg", type=int, default=512)
    parser.add_argument("--overlap", type=_number, default=.5)
    parser.add_argument("--window", choices=("hann", "rectangular"), default="hann")
    parser.add_argument("--units", choices=("native", "nominal_g", "calibrated"), default="native")


def parser():
    root = argparse.ArgumentParser(prog="contactmic-lab",
        description="Experimental contact/vibration laboratory. Offline fixtures are explicit; physical gates remain HOLD.")
    root.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = root.add_subparsers(dest="command", required=True)
    commands.add_parser("serve", help="open the local browser desktop laboratory")
    demo = commands.add_parser("demo", help="write an explicitly SYNTHETIC recording, never a hardware fallback")
    demo.add_argument("output", type=Path)
    demo.add_argument("--fixture", default="tones", choices=("tones","impulses","chirp","machinery","taps","scrape",
                                                          "gaps","drift","clipping","reset","irregular","alias"))
    demo.add_argument("--duration", type=_number, default=8)
    demo.add_argument("--rate", type=_number, default=1024)
    demo.add_argument("--seed", type=int, default=17)
    for name in ("inspect", "verify"):
        command = commands.add_parser(name)
        command.add_argument("recording", type=Path)
        command.add_argument("--allow-incomplete", action="store_true")
    recovery = commands.add_parser("recover", help="recover a stopped interrupted attempt to a new file")
    recovery.add_argument("recording", type=Path)
    recovery.add_argument("output", type=Path)
    analyze = commands.add_parser("analyze", help="quantitative gap-aware analysis with explicit units")
    analyze.add_argument("recording", type=Path)
    analyze.add_argument("--output", type=Path)
    _analysis_options(analyze)
    comparison = commands.add_parser("compare")
    comparison.add_argument("left", type=Path)
    comparison.add_argument("right", type=Path)
    comparison.add_argument("--output", type=Path)
    _analysis_options(comparison)
    events = commands.add_parser("events", help="compare repeated marked transients within one clock generation")
    events.add_argument("recording", type=Path)
    events.add_argument("--axis", default="z")
    events.add_argument("--times", type=_number, nargs="+", required=True)
    events.add_argument("--before", type=_number, default=.02)
    events.add_argument("--after", type=_number, default=.1)
    events.add_argument("--output", type=Path)
    _selection(events)
    harmonics = commands.add_parser("harmonics", help="inspect bins around a selected fundamental; no resonance certification")
    harmonics.add_argument("recording", type=Path)
    harmonics.add_argument("--axis", default="z")
    harmonics.add_argument("--fundamental", type=_number, required=True)
    harmonics.add_argument("--output", type=Path)
    _analysis_options(harmonics)
    for name in ("import-csv","import-wav","import-usb","import-ble"):
        command = commands.add_parser(name, help="import original bytes into a new immutable laboratory session")
        command.add_argument("source", type=Path)
        command.add_argument("output", type=Path)
        if name in ("import-csv","import-wav"):
            command.add_argument("--metadata", type=Path)
        if name == "import-csv":
            command.add_argument("--axes", help="comma-separated axis column names")
        if name == "import-ble":
            command.add_argument("--scenario")
            command.add_argument("--synthetic", action="store_true", help="required for CM-006 simulator traces")
    capture = commands.add_parser("record-ble", help="explicit physical BLE raw capture; no listening resampling")
    capture.add_argument("output", type=Path)
    capture.add_argument("--device")
    capture.add_argument("--axis", choices=("x","y","z"), default="z")
    capture.add_argument("--range", dest="range_g", type=int, choices=(2,4), default=2)
    capture.add_argument("--policy", choices=("safe","medium","high","auto"), default="safe")
    capture.add_argument("--duration", type=_number, default=30)
    export = commands.add_parser("export", help="export exact raw source, CSV, analysis, settings and hashes")
    export.add_argument("recording", type=Path)
    export.add_argument("output", type=Path)
    export.add_argument("--markers", type=Path)
    _analysis_options(export)
    verify = commands.add_parser("verify-export")
    verify.add_argument("archive", type=Path)
    listen = commands.add_parser("listen", help="export labelled derived listening WAV plus gap/processing receipt")
    listen.add_argument("recording", type=Path)
    listen.add_argument("output", type=Path)
    listen.add_argument("--config", type=Path)
    listen.add_argument("--segment-id", type=int)
    _selection(listen)
    budget = commands.add_parser("timing", help="show existing optimistic source/I2C wire floors")
    budget.add_argument("--source-rate-millihz", type=int, default=3569987)
    budget.add_argument("--i2c-hz", type=int, default=400000)
    return root


def _load(path, args):
    return load_recording(path, start_s=args.start, end_s=args.end, allow_incomplete=args.allow_incomplete)


def _analyze(recording, args):
    from .lab_analysis import AnalysisConfig, analyze_recording
    return analyze_recording(recording, AnalysisConfig(nperseg=args.nperseg, overlap=args.overlap,
                                                     window=args.window, unit_mode=args.units))


def run(args):
    command = args.command
    if command == "demo":
        from .lab_fixtures import make_fixture
        recording = make_fixture(args.fixture, duration_s=args.duration, rate_hz=args.rate, seed=args.seed)
        save_recording(args.output, recording)
        _write(inspect_recording(args.output))
    elif command == "inspect":
        _write(inspect_recording(args.recording))
    elif command == "verify":
        _write(verify_recording(args.recording, allow_incomplete=args.allow_incomplete))
    elif command == "recover":
        _write({"recovered": str(recover_recording(args.recording, args.output)), "status": "interrupted", "physical_acceptance": "HOLD"})
    elif command == "analyze":
        _write(_analyze(_load(args.recording, args), args), args.output)
    elif command == "compare":
        from .lab_analysis import compare_analyses
        _write(compare_analyses(_analyze(_load(args.left,args), args),
                                _analyze(_load(args.right,args), args)), args.output)
    elif command == "events":
        from .lab_analysis import compare_events
        recording = _load(args.recording, args)
        if args.axis not in recording.axes:
            raise ValueError("axis is absent from recording")
        column = recording.axes.index(args.axis)
        result = compare_events(recording.times_s, [row[column] for row in recording.values], args.times,
            source_indices=recording.source_indices, valid_mask=recording.valid_mask,
            segment_ids=recording.segment_ids, before_s=args.before, after_s=args.after)
        _write(result, args.output)
    elif command == "harmonics":
        from .lab_analysis import harmonic_inspection
        analysis = _analyze(_load(args.recording,args),args)
        if args.axis not in analysis["axes"]:
            raise ValueError("axis is absent from recording")
        _write(harmonic_inspection(analysis["axes"][args.axis]["spectrum"], args.fundamental), args.output)
    elif command.startswith("import-"):
        from . import lab_import
        if command == "import-csv":
            lab_import.import_csv(args.source,args.output,metadata=args.metadata,
                                  axes=args.axes.split(",") if args.axes else None)
        elif command == "import-wav":
            lab_import.import_wav(args.source,args.output,metadata=args.metadata)
        elif command == "import-usb":
            lab_import.import_usb_bundle(args.source,args.output)
        else:
            from .lab_capture import import_ble_trace
            import_ble_trace(args.source,args.output,scenario=args.scenario,synthetic=args.synthetic)
        _write(inspect_recording(args.output))
    elif command == "record-ble":
        from .lab_capture import capture_ble
        _write(asyncio.run(capture_ble(args.output,device=args.device,axis=args.axis,range_g=args.range_g,
                                      policy=args.policy,duration=args.duration)))
    elif command == "export":
        from .lab_export import export_report
        recording = _load(args.recording,args)
        analysis = _analyze(recording,args) if len(recording.times_s) else {}
        output = export_report(args.recording,args.output,analysis=analysis,
                               settings={"analysis":analysis.get("configuration",analysis.get("config",{})),
                                         "selection":{"start_s":args.start,"end_s":args.end},
                                         "allow_incomplete":args.allow_incomplete},
                               markers=_json_file(args.markers),allow_incomplete=args.allow_incomplete)
        _write({"export": str(output), "physical_acceptance": "HOLD"})
    elif command == "verify-export":
        from .lab_export import verify_export
        _write(verify_export(args.archive))
    elif command == "listen":
        from .lab_listening import export_listening
        _write(export_listening(args.recording,args.output,config=_json_file(args.config),
              selection={"start_s":args.start,"end_s":args.end,"allow_incomplete":args.allow_incomplete,
                         "segment_id":args.segment_id}))
    elif command == "timing":
        from .usb_acquisition_audit import budget
        _write(budget(args.source_rate_millihz,args.i2c_hz))
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    # Server flags stay with the server parser; help/version remain hardware-free.
    if not argv or argv[0] == "serve" or (argv[0].startswith("-") and argv[0] not in ("--help","-h","--version")):
        from .lab_app import main as serve
        return serve(argv[1:] if argv and argv[0] == "serve" else argv)
    args = parser().parse_args(argv)
    try:
        return run(args)
    except KeyboardInterrupt:
        return 130
    except (ValueError,OSError,RuntimeError,KeyError,TypeError,wave.Error,EOFError) as exc:
        print(f"contactmic-lab: {exc}",file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
