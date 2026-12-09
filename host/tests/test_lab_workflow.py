"""CM-010 persistence/import/capture/export tests, independent fault injections."""
import asyncio
from contextlib import closing
import csv
import importlib.util
import json
from pathlib import Path
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import wave
import zipfile

from contactmic.lab_session import (LabFormatError,Recording,SessionWriter,load_recording,
    save_recording,inspect_recording,verify_recording,file_sha256,extract_attachment,
    iter_recording_blocks,read_events,recover_recording)
from contactmic.lab_import import import_csv,import_wav,import_usb_bundle
from contactmic.lab_export import export_report,verify_export
from contactmic.lab_capture import capture_ble,import_ble_trace,RawObserver
from test_receiver import Factory,packet

META={"source_kind":"synthetic","signal_kind":"acceleration_counts","units":"counts",
      "timebase":"synthetic","measured_rate_hz":1000,"physical_profile":"synthetic fixture only"}


class RecordingTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.path=self.root/"capture.cmlab"

    def sample(self):
        return Recording([0,.001,.005,0,.001],[[1],[-2],[3],[7],[8]],("z",),
                         [0,1,5,0,1],[True,True,False,True,True],[0,0,0,1,1],META)

    def wav(self,name="original.wav",values=(0,32767,-32768,25)):
        path=self.root/name
        with wave.open(str(path),"wb") as f:
            f.setnchannels(1); f.setsampwidth(2); f.setframerate(48000)
            f.writeframes(struct.pack("<"+"h"*len(values),*values))
        return path

    def test_roundtrip_preserves_gaps_invalid_rows_and_resets_without_mutation(self):
        save_recording(self.path,self.sample())
        digest=file_sha256(self.path)
        got=load_recording(self.path)
        self.assertEqual(got.source_indices,[0,1,5,0,1])
        self.assertEqual(got.valid_mask,[True,True,False,True,True])
        self.assertEqual(got.segment_ids,[0,0,0,1,1])
        self.assertEqual([v[0] for v in got.values],[1,-2,3,7,8])
        self.assertEqual(verify_recording(self.path)["sample_count"],5)
        self.assertEqual(file_sha256(self.path),digest)

    def test_no_overwrite_and_metadata_frozen_after_samples(self):
        with SessionWriter(self.path,META) as writer:
            writer.append([0],[[1]])
            with self.assertRaises(LabFormatError):
                writer.update_metadata({"units":"m/s^2"})
            with self.assertRaises(LabFormatError):
                writer.append([.001,.0005],[[2],[3]],[1,2])
            writer.append([.001],[[4]],[1])
        digest=file_sha256(self.path)
        with self.assertRaises(FileExistsError):
            save_recording(self.path,self.sample())
        self.assertEqual(digest,file_sha256(self.path))
        self.assertEqual([v[0] for v in load_recording(self.path).values],[1,4])

    def test_process_death_keeps_atomic_prefix_and_explicit_incomplete_state(self):
        code="""import os,sys
from contactmic.lab_session import SessionWriter
w=SessionWriter(sys.argv[1],{'source_kind':'synthetic','signal_kind':'acceleration_counts','units':'counts','timebase':'synthetic'})
w.append([0,.001],[[5],[6]],[0,1])
w.db.execute('BEGIN IMMEDIATE')
w.db.execute('UPDATE session SET sample_count=9000 WHERE id=1')
os._exit(9)
"""
        p=subprocess.run([sys.executable,"-I","-c",code,str(self.path)],capture_output=True,timeout=20)
        self.assertEqual(p.returncode,9,p.stderr)
        with self.assertRaises(LabFormatError):
            load_recording(self.path)
        result=load_recording(self.path,allow_incomplete=True)
        self.assertEqual(len(result.values),2)
        self.assertEqual(result.metadata["recording_status"],"open")
        digest=file_sha256(self.path)
        recovered=recover_recording(self.path,self.root/"recovered.cmlab")
        self.assertEqual(file_sha256(self.path),digest)
        self.assertEqual(inspect_recording(recovered)["status"],"interrupted")

    def test_failed_import_preserves_original_and_committed_prefix(self):
        path=self.root/"bad.csv"
        path.write_text("time_s,source_index,segment_id,valid,z\n0,0,0,1,7\n1,1,0,maybe,9\n")
        with self.assertRaises(LabFormatError):
            import_csv(path,self.path,metadata=META)
        result=verify_recording(self.path,allow_incomplete=True)
        self.assertEqual(result["status"],"interrupted")
        restored=self.root/"restored.csv"
        extract_attachment(self.path,path.name,restored)
        self.assertEqual(path.read_bytes(),restored.read_bytes())

    def test_original_bytes_attachment_hash_and_no_replace(self):
        source=self.root/"original.trace"
        source.write_bytes(bytes(range(256))*5000)
        with SessionWriter(self.path,META) as writer:
            receipt=writer.add_attachment(source)
            writer.append([0],[[42]])
        self.assertEqual(receipt["sha256"],file_sha256(source))
        output=self.root/"restored.trace"
        extract_attachment(self.path,source.name,output)
        self.assertEqual(file_sha256(output),file_sha256(source))
        with self.assertRaises(FileExistsError):
            extract_attachment(self.path,source.name,output)

    def test_sql_corruption_and_reinterpretation_rejected(self):
        save_recording(self.path,self.sample())
        with closing(sqlite3.connect(self.path)) as db, db:
            old=db.execute("SELECT data FROM blocks WHERE id=1").fetchone()[0]
            db.execute("UPDATE blocks SET data=? WHERE id=1",(bytes([old[0]^1])+old[1:],))
        with self.assertRaisesRegex(LabFormatError,"hash"):
            verify_recording(self.path)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE blocks SET data=? WHERE id=1",(old,))
            meta=json.loads(db.execute("SELECT metadata FROM session").fetchone()[0])
            meta["units"]="m/s^2"
            db.execute("UPDATE session SET metadata=?",(json.dumps(meta),))
        with self.assertRaisesRegex(LabFormatError,"seal"):
            verify_recording(self.path)

    def test_invalid_source_claim_and_malformed_rows(self):
        with self.assertRaisesRegex(LabFormatError,"USB"):
            SessionWriter(self.path,{**META,"source_kind":"usb_pcm"})
        with SessionWriter(self.path,META) as writer:
            for times,values,indices in [([0],[[float("nan")]],[0]),([0,0],[[1],[2]],[0,1]),
                                        ([0,1],[[1],[2]],[1,0])]:
                with self.assertRaises(LabFormatError):
                    writer.append(times,values,indices)
        bad=self.root/"bad.cmlab";bad.write_bytes(b"not a recording")
        with self.assertRaises(LabFormatError):
            load_recording(bad)

    def test_large_stream_and_selection_limit(self):
        with SessionWriter(self.path,META) as writer:
            for block in range(30):
                start=block*1000
                writer.append([i/1000 for i in range(start,start+1000)],
                              [[i%500] for i in range(start,start+1000)],list(range(start,start+1000)))
        self.assertEqual(inspect_recording(self.path)["sample_count"],30000)
        self.assertTrue(all(len(b.times_s)<=4096 for b in iter_recording_blocks(self.path)))
        with self.assertRaisesRegex(LabFormatError,"limit"):
            load_recording(self.path,max_samples=99)
        selected=load_recording(self.path,start_s=20,end_s=20.05,max_samples=60)
        self.assertEqual(len(selected.times_s),50)
        self.assertEqual(selected.source_indices[0],20000)

    def test_wav_import_is_derived_pcm_and_original_is_exact(self):
        wav=self.wav()
        import_wav(wav,self.path,metadata={"physical_profile":"safe","measured_rate_hz":896.8})
        data=load_recording(self.path)
        self.assertEqual(data.metadata["signal_kind"],"derived_audio")
        self.assertEqual(data.metadata["output_rate_hz"],48000)
        self.assertEqual(data.metadata["measured_rate_hz"],896.8)
        self.assertEqual(data.metadata["source_gap_observability"],"unavailable")
        self.assertEqual([v[0] for v in data.values],[0,32767,-32768,25])
        self.assertEqual(verify_recording(self.path)["attachments"][0]["sha256"],file_sha256(wav))

    def test_csv_requires_units_and_retains_timing_and_masks(self):
        csvpath=self.root/"samples.csv"
        csvpath.write_text("time_s,source_index,segment_id,valid,x,z\n0,0,0,1,1,2\n0.005,5,0,0,3,4\n")
        with self.assertRaises(LabFormatError):
            import_csv(csvpath,self.path)
        import_csv(csvpath,self.path,metadata=META)
        record=load_recording(self.path)
        self.assertEqual(record.axes,("x","z"))
        self.assertEqual(record.source_indices,[0,5])
        self.assertEqual(record.valid_mask,[True,False])

    def test_report_reproducible_identity_and_overwrite_refusal(self):
        save_recording(self.path,self.sample())
        first=self.root/"first.zip";second=self.root/"second.zip"
        export_report(self.path,first,analysis={"test":"synthetic"},settings={"window":"hann"},markers=[{"time_s":.001}])
        export_report(self.path,second,analysis={"test":"synthetic"},settings={"window":"hann"},markers=[{"time_s":.001}])
        self.assertEqual(file_sha256(first),file_sha256(second))
        self.assertEqual(verify_export(first)["integrity"],"verified")
        with zipfile.ZipFile(first) as z:
            self.assertEqual(z.read("raw/source.cmlab"),self.path.read_bytes())
            rows=list(csv.DictReader(z.read("raw/samples.csv").decode().splitlines()))
            self.assertEqual(rows[2]["source_index"],"5")
            self.assertEqual(rows[2]["valid"],"0")
        with self.assertRaises(FileExistsError):
            export_report(self.path,first)

    def test_export_integrity_and_incomplete_refusal(self):
        writer=SessionWriter(self.path,META);writer.append([0],[[1]]);writer.abort("disconnect")
        with self.assertRaises(LabFormatError):
            export_report(self.path,self.root/"held.zip")
        exported=export_report(self.path,self.root/"allowed.zip",allow_incomplete=True)
        self.assertEqual(verify_export(exported)["physical_acceptance"],"HOLD")
        with zipfile.ZipFile(exported,"a") as archive:
            archive.writestr("extra.txt",b"unmanifested")
        with self.assertRaisesRegex(LabFormatError,"inventory"):
            verify_export(exported)

    def test_usb_failed_bundle_import_retains_verdict_and_every_file(self):
        from contactmic.usb_qualification import manifest
        folder=self.root/"usb";folder.mkdir()
        (folder/"metadata.json").write_text(json.dumps({"schema":"cm009.capture.v1","error":"source failed","config":{}}))
        (folder/"telemetry.jsonl").write_text("")
        (folder/"control.jsonl").write_text('{"failure":"preserved"}\n')
        (folder/"summary.json").write_text('{"result":"incomplete"}')
        (folder/"SHA256SUMS.json").write_text(json.dumps(manifest(folder)))
        before=manifest(folder)
        import_usb_bundle(folder,self.path)
        info=verify_recording(self.path)
        self.assertEqual(info["sample_count"],0)
        self.assertTrue(info["metadata"]["evidence_only"])
        self.assertEqual(info["metadata"]["usb_acquisition_audit"]["result"],"incomplete")
        self.assertEqual(len(info["attachments"]),5)
        self.assertEqual(manifest(folder),before)
        (folder/"metadata.json").write_text("{}")
        with self.assertRaises((LabFormatError,RuntimeError,ValueError)):
            import_usb_bundle(folder,self.root/"bad-import.cmlab")


class CaptureTests(RecordingTests):
    # Separate class for capture-specific methods; suppress inherited test
    # duplication through load_tests below, so counts remain meaningful.
    def capture_fixture_packets(self, factory, packet_count):
        """End after committed fixture bytes, independent of fsync/runner speed.

        The operator cancellation is explicit and remains an interrupted capture;
        it is not a successful physical/timed acquisition claim.
        """
        committed = threading.Event()
        observed = 0

        class Observed(RawObserver):
            def __call__(self, *args):
                nonlocal observed
                super().__call__(*args)
                observed += 1
                if observed == packet_count:
                    committed.set()

        async def exercise():
            cancellation = threading.Event()
            task = asyncio.create_task(capture_ble(self.path,device="injected",duration=None,
                client_factory=factory,cancel_event=cancellation))
            async def wait_for_commits():
                while not committed.is_set():
                    if task.done():
                        await task
                        raise AssertionError("fixture capture ended before its packets committed")
                    await asyncio.sleep(.01)
            try:
                await asyncio.wait_for(wait_for_commits(),timeout=10)
            finally:
                cancellation.set()
                result = await asyncio.wait_for(task,timeout=10)
            return result

        with patch("contactmic.lab_capture.RawObserver", Observed):
            return asyncio.run(exercise())

    def test_raw_ble_bypasses_resampling_and_preserves_rejected_bytes(self):
        invalid=bytearray(packet());invalid[0]=9
        factory=Factory(frames=[packet(count=3),bytes(invalid),packet(sequence=1,index=7,count=2),
                                packet(sequence=1,index=7,count=2)])
        result=self.capture_fixture_packets(factory,4)
        self.assertEqual(result["status"],"interrupted")
        raw=load_recording(self.path,allow_incomplete=True)
        self.assertEqual(raw.source_indices,[0,1,2,7,8])
        self.assertEqual(raw.metadata["output_rate_hz"],None)
        self.assertEqual(raw.metadata["source_kind"],"synthetic")
        events=[e["payload"] for e in read_events(self.path) if e["kind"]=="ble_packet"]
        self.assertEqual(len(events),4)
        self.assertEqual(sum(e["accepted"] for e in events),2)
        self.assertEqual(events[1]["wire_hex"],bytes(invalid).hex())

    def test_unavailable_source_has_no_synthetic_fallback(self):
        with self.assertRaisesRegex(RuntimeError,"CM-006"):
            asyncio.run(capture_ble(self.path,device="injected",duration=.1,client_factory=Factory(source_present=False)))
        result=verify_recording(self.path,allow_incomplete=True)
        self.assertEqual(result["sample_count"],0)
        self.assertEqual(result["status"],"interrupted")

    def test_disconnect_ends_generation_and_preserves_attempt(self):
        factory=Factory(disconnect_after_commit=True)
        with self.assertRaises(RuntimeError):
            asyncio.run(capture_ble(self.path,device="injected",duration=.2,client_factory=factory))
        self.assertEqual(inspect_recording(self.path)["status"],"interrupted")
        self.assertEqual(len(factory.clients),1)

    def test_cancel_before_discovery_has_no_device_access(self):
        event=threading.Event();event.set();factory=Factory()
        result=asyncio.run(capture_ble(self.path,device="injected",cancel_event=event,client_factory=factory))
        self.assertEqual(result["status"],"interrupted")
        self.assertFalse(factory.clients)

    def test_source_wrap_is_unwrapped_without_padding(self):
        frames=[packet(sequence=65534,index=0xfffffffd,count=3),
                packet(sequence=65535,index=0,count=2),packet(sequence=0,index=2,count=2)]
        self.capture_fixture_packets(Factory(frames=frames),3)
        got=load_recording(self.path,allow_incomplete=True)
        self.assertEqual(got.source_indices,list(range(0xfffffffd,0xfffffffd+7)))
        self.assertEqual(len(got.values),7)


class CLIWorkflowTests(unittest.TestCase):
    def test_help_imports_no_hardware_or_numpy(self):
        code="""import importlib.abc,sys
class Deny(importlib.abc.MetaPathFinder):
 def find_spec(self,fullname,path=None,target=None):
  if fullname.split('.')[0] in {'numpy','bleak','serial','sounddevice'}: raise AssertionError(fullname)
sys.meta_path.insert(0,Deny())
from contactmic.lab_cli import main
try: main(['--help'])
except SystemExit as e: assert e.code==0
"""
        run=subprocess.run([sys.executable,"-I","-c",code],capture_output=True,text=True,timeout=20)
        self.assertEqual(run.returncode,0,run.stderr)

    @unittest.skipUnless(importlib.util.find_spec("numpy"),"optional lab dependency is not installed")
    def test_real_cli_demo_reopen_analyze_compare_export(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);raw=root/"tones.cmlab";analysis=root/"analysis.json";archive=root/"report.zip"
            commands=[["demo",str(raw),"--duration","2"],["verify",str(raw)],
                      ["analyze",str(raw),"--output",str(analysis)],
                      ["compare",str(raw),str(raw)],["export",str(raw),str(archive)],
                      ["verify-export",str(archive)]]
            for args in commands:
                run=subprocess.run([sys.executable,"-I","-m","contactmic.lab_cli",*args],
                    capture_output=True,text=True,timeout=60,cwd=temporary)
                self.assertEqual(run.returncode,0,(args,run.stderr))
            data=json.loads(analysis.read_text())
            self.assertEqual(data["source"]["kind"],"synthetic")
            self.assertEqual(verify_export(archive)["integrity"],"verified")


def load_tests(loader, tests, pattern):
    suite=unittest.TestSuite()
    suite.addTests(loader.loadTestsFromTestCase(RecordingTests))
    for name in CaptureTests.__dict__:
        if name.startswith("test_"):
            suite.addTest(CaptureTests(name))
    suite.addTests(loader.loadTestsFromTestCase(CLIWorkflowTests))
    return suite
