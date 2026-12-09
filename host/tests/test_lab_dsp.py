"""Closed-form numerical checks for explicitly derived DSP and gap accounting."""
import cmath
import math
import unittest
try:
    import numpy as np
except ImportError:
    np = None
from contactmic.lab_dsp import (DSPConfig, design_lowpass, filter_response,
    anti_alias_rejection, prepare_signal, process_signal, select_axis, to_pcm16, unwrap_counter_ticks)

class CounterTimebaseTests(unittest.TestCase):
    def test_wrap_and_explicit_reset(self):
        self.assertEqual(unwrap_counter_ticks([2**32-3, 2**32-1, 1, 3]), (0, 2, 4, 6))
        self.assertEqual(unwrap_counter_ticks([2**24-1, 0, 1], bits=24), (0, 1, 2))
        self.assertEqual(unwrap_counter_ticks([100, 110, 2, 12], segment_ids=[0, 0, 1, 1]), (0, 10, 0, 10))
        for ticks in ([100, 110, 2], [1, 1], [0, 2**31], [0, -1]):
            with self.assertRaises(ValueError): unwrap_counter_ticks(ticks)
        with self.assertRaises(ValueError): unwrap_counter_ticks([10, 11, 12], segment_ids=[0, 1, 0])

@unittest.skipIf(np is None, "optional NumPy laboratory dependency unavailable")
class LabDSPTests(unittest.TestCase):
    def meta(self, rate=1000):
        return dict(source_kind="synthetic", signal_kind="acceleration_counts", units="counts",
                    measured_rate_hz=rate, timebase="synthetic", physical_profile="fixture-only")
    def signal(self, seconds=3, rate=1000, tone=50, amplitude=1000, offset=0):
        t = np.arange(int(seconds * rate)) / rate
        return t, offset + amplitude * np.sin(2*np.pi*tone*t)
    def amplitude(self, times, values, frequency):
        design = np.column_stack((np.sin(2*np.pi*frequency*times), np.cos(2*np.pi*frequency*times), np.ones(len(times))))
        a, b, _ = np.linalg.lstsq(design, values, rcond=None)[0]
        return float(np.hypot(a, b))

    def test_bias_removal_and_raw_immutability(self):
        t, x = self.signal(amplitude=0, offset=12000); original = x.copy()
        r = process_signal(t, x, metadata=self.meta(), config=DSPConfig(output_rate_hz=1000))
        self.assertLess(np.max(np.abs(r.values[r.valid_mask])), 1e-10)
        np.testing.assert_array_equal(x, original)
        self.assertTrue(np.all(np.isnan(r.values[~r.valid_mask])))
        self.assertFalse(np.any(r.interpolated_mask))
        self.assertIsNone(r.diagnostics["physical_bandwidth_hz"])
        self.assertIsNone(r.diagnostics["physical_latency_s"])

    def test_axes_and_nonlinearity_are_explicit(self):
        xyz = np.array([[3,4,12],[-3,-4,-12]], float)
        mag, info = select_axis(xyz, ("x","y","z"), "magnitude")
        np.testing.assert_array_equal(mag, [13,13]); self.assertIn("nonlinear", info["combination"])
        projected, _ = select_axis(xyz, ("x","y","z"), "projection", (2,0,-1))
        np.testing.assert_array_equal(projected, [-6,6])
        selected, _ = select_axis(xyz, ("x","y","z")); np.testing.assert_array_equal(selected, [12,-12])
        with self.assertRaisesRegex(ValueError, "not recorded"): select_axis(xyz[:, :1], ("z",), "x")

    def test_fir_dtft_and_impulse_against_independent_reference(self):
        h = design_lowpass(1000,150,129)
        np.testing.assert_allclose(h, h[::-1], atol=1e-15); self.assertAlmostEqual(float(np.sum(h)), 1, places=14)
        response = filter_response(h,1000,points=101)
        for k in (0,7,19,30,55,90):
            f = response["frequency_hz"][k]
            oracle = sum(float(v)*cmath.exp(-2j*math.pi*f*i/1000) for i,v in enumerate(h))
            self.assertAlmostEqual(abs(oracle), response["amplitude_ratio"][k], places=13)
        t = np.arange(1000)/1000; x = np.zeros(1000); x[500] = 1
        r = process_signal(t,x,metadata=self.meta(),config=DSPConfig(highpass_hz=0,lowpass_hz=150,output_rate_hz=1000))
        np.testing.assert_allclose(r.values[436:565], h, atol=3e-14)
        self.assertAlmostEqual(r.diagnostics["epochs"][0]["fir_lookahead_s"], .064)

    def test_interpolation_amplitude_against_closed_form(self):
        fs, out, f = 1000, 8000, 80
        t,x = self.signal(tone=f)
        r=process_signal(t,x,metadata=self.meta(),config=DSPConfig(highpass_hz=0,lowpass_hz=0,output_rate_hz=out))
        keep=r.valid_mask & (r.times_s>.2) & (r.times_s<2.8)
        measured=self.amplitude(r.times_s[keep],r.values[keep],f)/1000
        ratio=out//fs; expected=(math.sin(math.pi*f/fs)/(ratio*math.sin(math.pi*f/out)))**2
        self.assertAlmostEqual(measured,expected,delta=5e-5)

    def test_downsampling_alias_rejection_and_bypass_refusal(self):
        fs,out=2000,250; t=np.arange(10000)/fs
        x=1000*np.sin(2*np.pi*40*t)+1000*np.sin(2*np.pi*400*t)
        r=process_signal(t,x,metadata=self.meta(fs),config=DSPConfig(highpass_hz=0,fir_taps=257,output_rate_hz=out))
        keep=r.valid_mask & (r.times_s>.5) & (r.times_s<4.5)
        self.assertGreater(self.amplitude(r.times_s[keep],r.values[keep],40),990)
        self.assertLess(self.amplitude(r.times_s[keep],r.values[keep],100)/1000,1e-4)
        with self.assertRaisesRegex(ValueError,"anti-alias"):
            process_signal(t,x,metadata=self.meta(fs),config=DSPConfig(highpass_hz=0,lowpass_hz=0,output_rate_hz=out))

    def test_inadequate_fir_and_even_lengths_are_refused(self):
        t,x=self.signal(rate=2000)
        for taps in (128, 256):
            with self.assertRaisesRegex(ValueError,"odd"):
                process_signal(t,x,metadata=self.meta(2000),
                               config=DSPConfig(highpass_hz=0,fir_taps=taps,output_rate_hz=250))
        with self.assertRaisesRegex(ValueError,"insufficient anti-alias"):
            process_signal(t,x,metadata=self.meta(2000),
                           config=DSPConfig(highpass_hz=0,fir_taps=129,output_rate_hz=250))
        accepted=process_signal(t,x,metadata=self.meta(2000),
                                config=DSPConfig(highpass_hz=0,fir_taps=257,output_rate_hz=250))
        self.assertGreater(np.count_nonzero(accepted.valid_mask),100)
        h=design_lowpass(2000,100,257)
        report=anti_alias_rejection(h,2000,250)
        f=np.linspace(125,1000,10003)
        oracle_response=np.abs(np.exp(-2j*np.pi*np.outer(f/2000,np.arange(len(h)))) @ h)
        oracle_db=-20*np.log10(np.max(oracle_response))
        self.assertLessEqual(report["conservative_rejection_db"],oracle_db)
        self.assertGreater(report["conservative_rejection_db"],40)

    def test_highpass_transfer_against_closed_form(self):
        t,x=self.signal(seconds=4,tone=35,amplitude=1,offset=10)
        result=process_signal(t,x,metadata=self.meta(),
                              config=DSPConfig(highpass_hz=20,lowpass_hz=0,output_rate_hz=1000))
        keep=result.valid_mask & (result.times_s>.5) & (result.times_s<3.5)
        measured=self.amplitude(result.times_s[keep],result.values[keep],35)
        pole=math.exp(-2*math.pi*20/1000)
        z=cmath.exp(-2j*math.pi*35/1000)
        expected=abs((1+pole)/2*(1-z)/(1-pole*z))
        self.assertAlmostEqual(measured,expected,delta=1e-10)

    def test_sweep_matches_independent_causal_fir_sum(self):
        rate=1000
        t=np.arange(2000)/rate
        # Known quadratic phase: 10 -> 210 Hz in two seconds.
        x=np.sin(2*np.pi*(10*t+50*t*t))
        cfg=DSPConfig(highpass_hz=0,lowpass_hz=160,fir_taps=65,output_rate_hz=1000)
        result=process_signal(t,x,metadata=self.meta(),config=cfg)
        h=design_lowpass(rate,160,65)
        for center in range(100,1900,73):
            independent=sum(float(h[k])*float(x[center+32-k]) for k in range(65))
            self.assertTrue(result.valid_mask[center])
            self.assertAlmostEqual(float(result.values[center]),independent,delta=5e-12)

    def test_ten_minute_synthetic_output_is_streamed_in_bounded_blocks(self):
        # No WAV or physical source is created. 28.8M derived outputs are consumed
        # blockwise; resource assertions concern block sizes, not wall speed.
        rate=895.703
        indices=np.arange(int(600*rate),dtype=np.int64)
        keep=~((indices>=100000)&(indices<100003))
        t=indices[keep]/rate
        x=1000*np.sin(2*np.pi*50*t)
        plan=prepare_signal(t,x,source_indices=indices[keep],metadata=self.meta(rate))
        count=valid=maximum=0
        for block in plan.iter_blocks(32768):
            count+=len(block.values)
            valid+=int(np.count_nonzero(block.valid_mask))
            maximum=max(maximum,len(block.values))
        self.assertEqual(count,plan.diagnostics["output_samples"])
        self.assertGreater(count,28_799_000)
        self.assertLessEqual(maximum,32768)
        self.assertLess(valid,count)
        self.assertEqual(plan.diagnostics["raw_index_gap_intervals"],3)
        self.assertEqual(plan.diagnostics["listening_interpolated_missing_intervals"],0)

    def test_source_alias_is_not_recovered_by_48khz_output(self):
        t=np.arange(2000)/1000
        x=np.sin(2*np.pi*750*t); y=-np.sin(2*np.pi*250*t)
        # sin argument reduction near 3*pi*2000 carries a few e-12 rounding
        # units; this is not a hardware/algorithm acceptance tolerance.
        np.testing.assert_allclose(x,y,atol=4e-12)
        a=process_signal(t,x,metadata=self.meta(),config=DSPConfig(highpass_hz=0))
        b=process_signal(t,y,metadata=self.meta(),config=DSPConfig(highpass_hz=0))
        np.testing.assert_allclose(a.values,b.values,atol=4e-12,equal_nan=True)

    def test_gaps_remain_measurement_loss_with_opt_in_listening_fill(self):
        t,x=self.signal(); ids=np.arange(len(t)); keep=~((ids>=1000)&(ids<1003))
        cfg=dict(highpass_hz=0,lowpass_hz=0,output_rate_hz=1000)
        raw=process_signal(t[keep],x[keep],source_indices=ids[keep],metadata=self.meta(),config=DSPConfig(**cfg))
        gap=(raw.times_s>=1)&(raw.times_s<=1.002)
        self.assertTrue(np.all(~raw.valid_mask[gap])); self.assertEqual(raw.diagnostics["raw_index_gap_intervals"],3)
        filled=process_signal(t[keep],x[keep],source_indices=ids[keep],metadata=self.meta(),config=DSPConfig(**cfg,interpolate_gap_samples=3))
        self.assertTrue(np.all(filled.interpolated_mask[gap]))
        self.assertEqual(filled.diagnostics["raw_index_gap_intervals"],3)
        self.assertEqual(filled.diagnostics["listening_interpolated_missing_intervals"],3)
        _,receipt=to_pcm16(filled.values,filled.valid_mask,full_scale=32768)
        self.assertEqual(receipt["physical_samples_recovered"],0)

    def test_fir_support_does_not_cross_gap(self):
        t,x=self.signal(); ids=np.arange(len(t)); keep=ids!=1500
        r=process_signal(t[keep],x[keep],source_indices=ids[keep],metadata=self.meta(),config=DSPConfig(highpass_hz=0,output_rate_hz=1000))
        around=(r.times_s>=1.437)&(r.times_s<=1.563)
        self.assertTrue(np.all(~r.valid_mask[around])); self.assertFalse(np.any(r.interpolated_mask))

    def test_invalid_rows_are_separate_from_index_gaps(self):
        t,x=self.signal(); valid=np.ones(len(t),bool); valid[700:710]=False; x[700:710]=np.nan
        r=process_signal(t,x,valid_mask=valid,source_indices=np.arange(len(t)),metadata=self.meta(),config=DSPConfig(output_rate_hz=1000))
        self.assertEqual(r.diagnostics["invalid_input_samples"],10); self.assertEqual(r.diagnostics["raw_index_gap_intervals"],0)
        self.assertTrue(np.all(~r.valid_mask[700:710]))

    def test_drift_and_jitter_use_source_timing(self):
        ids=np.arange(5000,dtype=np.int64); fs=1000*(1+350e-6)
        t=17+ids/fs+2e-6*np.sin(ids*2*np.pi/101); x=np.sin(2*np.pi*35*t)
        r=process_signal(t,x,source_indices=ids,metadata=self.meta(),config=DSPConfig(highpass_hz=0,output_rate_hz=1000))
        clock=r.diagnostics["epochs"][0]["clock"]
        self.assertAlmostEqual(clock["drift_ppm"],350,delta=.05)
        self.assertGreater(clock["jitter_p95_s"],1.9e-6); self.assertLess(clock["jitter_max_s"],2.1e-6)
        self.assertFalse(r.diagnostics["timebase_drift_is_physical_measurement"])

    def test_clock_resets_require_explicit_segments(self):
        t,x=self.signal(seconds=1); times=np.r_[t,t]; values=np.r_[x,x]
        with self.assertRaisesRegex(ValueError,"clock regression"): process_signal(times,values,metadata=self.meta())
        r=process_signal(times,values,source_indices=np.r_[np.arange(1000),np.arange(1000)],
                         segment_ids=np.r_[np.zeros(1000,dtype=int),np.ones(1000,dtype=int)],
                         metadata=self.meta(),config=DSPConfig(output_rate_hz=1000))
        self.assertEqual(len(r.diagnostics["epochs"]),2); self.assertEqual(set(r.segment_ids),{0,1})

    def test_usb_pcm_uses_output_clock(self):
        t,x=self.signal(rate=48000,seconds=.1); meta=self.meta(895.703)
        meta.update(signal_kind="derived_audio",timebase="usb_output",output_rate_hz=48000)
        r=process_signal(t,x,metadata=meta)
        self.assertEqual(r.diagnostics["physical_source_rate_hz"],895.703)
        self.assertEqual(r.diagnostics["input_waveform_declared_rate_hz"],48000)
        self.assertAlmostEqual(r.diagnostics["epochs"][0]["clock"]["rate_hz"],48000,places=7)

    def test_imported_and_synthetic_audio_keep_physical_rate_separate(self):
        t,x=self.signal(rate=48000,seconds=.05)
        for source,timebase,signal in (("derived_pcm","audio_output","derived_audio"),
                                       ("synthetic","synthetic","derived_audio"),
                                       ("derived_pcm","audio_output",None)):
            with self.subTest(source=source,timebase=timebase,signal=signal):
                meta=self.meta(895.703)
                meta.update(source_kind=source,timebase=timebase,units="pcm16",output_rate_hz=48000)
                if signal is None:
                    meta.pop("signal_kind")  # Older PCM import with explicit audio clock.
                else:
                    meta["signal_kind"]=signal
                result=process_signal(t,x,metadata=meta)
                self.assertEqual(result.diagnostics["input_waveform_declared_rate_hz"],48000)
                self.assertEqual(result.diagnostics["physical_source_rate_hz"],895.703)
                self.assertEqual(result.diagnostics["output_units"],"pcm16")
                self.assertAlmostEqual(result.diagnostics["epochs"][0]["clock"]["drift_ppm"],0,places=7)
                self.assertFalse(result.diagnostics["timebase_drift_is_physical_measurement"])

    def test_bounded_block_output_equals_materialized_output(self):
        t,x=self.signal(); cfg=DSPConfig(highpass_hz=0,output_rate_hz=8000)
        plan=prepare_signal(t,x,metadata=self.meta(),config=cfg); blocks=list(plan.iter_blocks(337))
        self.assertTrue(all(len(b.values)<=337 for b in blocks))
        whole=process_signal(t,x,metadata=self.meta(),config=cfg)
        np.testing.assert_array_equal(np.concatenate([b.times_s for b in blocks]),whole.times_s)
        np.testing.assert_allclose(np.concatenate([b.values for b in blocks]),whole.values,atol=0,equal_nan=True)
        np.testing.assert_array_equal(np.concatenate([b.valid_mask for b in blocks]),whole.valid_mask)
        with self.assertRaisesRegex(ValueError,"materialization"):
            process_signal(t,x,metadata=self.meta(),config=DSPConfig(max_output_samples=100))

    def test_rails_clipping_and_gap_silence_are_separate(self):
        pcm,d=to_pcm16(np.array([-32768,32767,40000,-40000,np.nan]),np.array([True,True,True,True,False]),full_scale=32768)
        np.testing.assert_array_equal(pcm,[-32768,32767,32767,-32768,0])
        self.assertEqual(d["clipped_output_samples"],2); self.assertEqual(d["invalid_output_silence_samples"],1)
        self.assertEqual(d["physical_samples_recovered"],0)

    def test_two_hour_stream_bound_uses_time_not_maximum_rate(self):
        with self.assertRaisesRegex(ValueError,"two hours"):
            prepare_signal([0, .001, 7200.001], [0, 1, 0],
                           source_indices=[0, 1, 7200001],
                           metadata=self.meta())

    def test_malformed_input_and_expansion_bounds(self):
        t,x=self.signal(seconds=1)
        for cfg in (DSPConfig(fir_taps=20),DSPConfig(highpass_hz=float("nan")),DSPConfig(interpolate_gap_samples=33),DSPConfig(output_rate_hz=0)):
            with self.assertRaises(ValueError): process_signal(t,x,metadata=self.meta(),config=cfg)
        with self.assertRaisesRegex(ValueError,"nonfinite"): process_signal(t,np.full(len(t),np.nan),metadata=self.meta())
        with self.assertRaisesRegex(ValueError,"boolean"): process_signal(t,x,valid_mask=np.ones(len(t)),metadata=self.meta())
        ids=np.arange(1000)*20
        with self.assertRaisesRegex(ValueError,"expansion"):
            process_signal(ids/1000,x,source_indices=ids,metadata=self.meta(),config=DSPConfig(interpolate_gap_samples=20,max_input_samples=1000))

if __name__ == "__main__": unittest.main()
