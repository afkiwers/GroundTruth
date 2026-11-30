"""A power stage's scope captures against the model (analysis/measured.py): reading the scope's CSV, the events,
edges and rings taken from it against what they were made with, and the predicted event at the pins against closed
forms (a parallel RLC fed a current step rings as e^(−αt)·sin(ω_d·t)/(C·ω_d))."""
from __future__ import annotations

import math
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from groundtruth.analysis import measured as M


def keysight(path: Path, t, v, fft=None) -> Path:
    """A capture as the Keysight scope writes it: the time section, an empty last value, an optional FFT section."""
    rows = ["x-axis,2", "second,Volt"] + [f"{a:+.6E},{b:+.12E}" for a, b in zip(t, v)] + [f"{t[-1] + 1e-9:+.6E},"]
    if fft is not None:
        rows += ["x-axis,F1", "Hertz,dBV"] + [f"{a:+.4E},{b:+.5E}" for a, b in zip(*fft)]
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return path


def ringing_events(dt=0.5e-9, span=6e-6, period=2e-6, f=50e6, q=10.0, a=0.1, noise=2e-3, seed=1):
    """A 12 V rail with a damped ring of frequency f and quality q starting every `period`, plus Gaussian noise."""
    t = np.arange(-1e-6, span, dt)
    v = np.full(len(t), 12.0)
    tau = q / (math.pi * f)
    for t0 in np.arange(0.0, span, period):
        m = t >= t0
        v[m] += a * np.exp(-(t[m] - t0) / tau) * np.sin(2 * math.pi * f * (t[m] - t0))
    return t, v + np.random.default_rng(seed).normal(0, noise, len(t))


def test_read_keysight_and_plain(tmp_path):
    """Both sections of a Keysight file (the empty last value skipped) and a plain two-column file with a header."""
    t = np.arange(0, 100) * 1e-9
    p = keysight(tmp_path / "k.csv", t, 12 + 0 * t, fft=(np.arange(10) * 1e6, -80 + 0 * np.arange(10)))
    cap = M.read_capture(p)
    assert len(cap.t) == 100 and cap.fft_f is not None and len(cap.fft_f) == 10
    q = tmp_path / "plain.csv"
    q.write_text("time,volts\n" + "\n".join(f"{a},{b}" for a, b in zip(t, 5 + 0 * t)), encoding="utf-8")
    cap = M.read_capture(q)
    assert len(cap.t) == 100 and cap.fft_f is None and cap.v[0] == 5
    with pytest.raises(ValueError):
        bad = tmp_path / "bad.csv"
        bad.write_text("a,b\n1,x\n", encoding="utf-8")
        M.read_capture(bad)


def test_events_rate_and_ring(tmp_path):
    """Three rings 2 µs apart: the rate within 1 %, the ring's frequency within 2 % and Q within 15 % of what made
    them; the noise between them within 10 %."""
    t, v = ringing_events()
    a = M.analyse_capture(M.read_capture(keysight(tmp_path / "r.csv", t, v)))
    assert len(a["events"]) == 3
    assert a["rate"] == pytest.approx(500e3, rel=0.01)
    ring = a["events"][0]["ring"]
    assert ring is not None
    assert ring["f"] == pytest.approx(50e6, rel=0.02)
    assert ring["q"] == pytest.approx(10.0, rel=0.15)
    assert a["noise"] == pytest.approx(2e-3, rel=0.1)


def test_noise_is_no_ring(tmp_path):
    """A ring below RING_SNR noise standard deviations is not reported."""
    t, v = ringing_events(a=4e-3, noise=2e-3)
    v[(t > 0) & (t < 2e-9)] += 0.05                       # an event to look behind
    a = M.analyse_capture(M.read_capture(keysight(tmp_path / "n.csv", t, v)))
    assert all(e["ring"] is None for e in a["events"])


def test_swing_and_bandwidth():
    """A tanh step's 10-90 % time is 2·atanh(0.8)·τ; with a scope of rise 0.6× that the corrected swing is
    √(1 − 0.36) of it; within 10 % of the scope's own it is an upper bound; faster than any swing through it, or a
    single high sample, it is a glitch, not an edge (an impulse through the scope rises in IMPULSE_RULE/BW)."""
    tau = 1e-9
    t = np.arange(-20e-9, 40e-9, 0.05e-9)
    x = 0.025 * (1 + np.tanh(t / tau))
    exact = 2 * math.atanh(0.8) * tau
    e = M.swing_of(t, x, -5e-9, 1e-3)
    assert e["t_meas"] == pytest.approx(exact, rel=0.02) and e["peak"] == pytest.approx(0.05, rel=0.01)
    bw = M.SCOPE_RULE / (0.6 * exact)
    e = M.swing_of(t, x, -5e-9, 1e-3, bw)
    assert e["t"] == pytest.approx(exact * 0.8, rel=0.02) and not e["at_limit"] and not e["glitch"]
    e = M.swing_of(t, x, -5e-9, 1e-3, M.SCOPE_RULE / exact)
    assert e["at_limit"] and e["t"] == e["t_meas"] and not e["glitch"]
    assert not M.swing_of(t, x, -5e-9, 1e-3, M.SCOPE_RULE / (1.5 * exact))["glitch"]   # a spike can be this fast
    assert M.swing_of(t, x, -5e-9, 1e-3, M.IMPULSE_RULE / (1.2 * exact))["glitch"]     # nothing through it is
    coarse = np.arange(-20e-9, 40e-9, 2e-9)
    assert M.swing_of(coarse, 0.025 * (1 + np.tanh(coarse / tau)), -5e-9, 1e-3)["sampled"]
    spike = np.zeros(len(t))
    spike[400] = 0.05
    assert M.swing_of(t, spike, -5e-9, 1e-3)["glitch"]


def test_reading_odd_files(tmp_path):
    """Semicolons with decimal commas, units from the header (ms, mV), repeated time stamps averaged (no division
    by a zero step), a second channel noted."""
    p = tmp_path / "semi.csv"
    rows = ["Time (ms);CH1 (mV);CH2 (mV)"] + [f"{k * 1e-6:.7f}".replace(".", ",") + f";{12000 + k % 3};1"
                                               for k in range(200)]
    p.write_text("\n".join(rows), encoding="utf-8")
    cap = M.read_capture(p)
    assert cap.t[1] - cap.t[0] == pytest.approx(1e-9, rel=1e-6) and cap.v[0] == pytest.approx(12.0)
    assert any("channels" in n for n in cap.notes)
    q = tmp_path / "dup.csv"
    t = np.repeat(np.arange(100) * 1e-9, 2)
    q.write_text("\n".join(f"{a},{b}" for a, b in zip(t, np.tile([1.0, 3.0], 100))), encoding="utf-8")
    cap = M.read_capture(q)
    assert len(cap.t) == 100 and np.allclose(cap.v, 2.0) and any("repeated" in n for n in cap.notes)
    a = M.analyse_capture(cap, 200e6)
    assert math.isfinite(a["dt"]) and a["dt"] == pytest.approx(1e-9)


def test_ring_window_follows_its_decay(tmp_path):
    """A short ring (80 MHz, Q 8: τ 32 ns) of 14 mV in 2 mV noise is found although the event's window runs on
    for 300 ns of noise: the fit stops where the ring sinks into the noise."""
    t, v = ringing_events(f=80e6, q=8.0, a=0.014, noise=2e-3, period=2e-6)
    a = M.analyse_capture(M.read_capture(keysight(tmp_path / "s.csv", t, v)))
    ring = a["events"][0]["ring"]
    assert ring is not None and ring["f"] == pytest.approx(80e6, rel=0.05)
    assert ring["t_to"] - ring["t_from"] < 200e-9


def test_baseline_spikes_do_not_set_the_rate(tmp_path):
    """The board's events (60 mV every 25 µs) among the source's own spikes (45 mV every 7 µs): with the source alone
    as a baseline only the board's set the rate."""
    dt = 0.5e-9
    t = np.arange(0, 100e-6, dt)
    rng = np.random.default_rng(2)

    def spikes(period, a, start):
        """A damped 60 MHz burst of height a every `period`."""
        x = np.zeros(len(t))
        for t0 in np.arange(start, t[-1], period):
            m = (t >= t0) & (t < t0 + 200e-9)
            x[m] += a * np.exp(-(t[m] - t0) / 20e-9) * np.sin(2 * math.pi * 60e6 * (t[m] - t0))
        return x
    source = spikes(7e-6, 0.045, 3e-6)
    board = 12 + source + spikes(25e-6, 0.06, 1e-6) + rng.normal(0, 1e-3, len(t))
    base = 12 + source + rng.normal(0, 1e-3, len(t))
    cap = M.read_capture(keysight(tmp_path / "b.csv", t, board))
    without = M.analyse_capture(cap)
    assert without["rate"] > 80e3
    with_base = M.analyse_capture(cap, baselines=(M.read_capture(keysight(tmp_path / "s.csv", t, base)),))
    assert with_base["rate"] == pytest.approx(40e3, rel=0.02)


def test_pulse_fit():
    """A capture made from the model's event for a pulse (0.3 A for 5 ns, 1 ns edges): the fit takes a pulse, not
    a step, its width within 40 % and its charge within 25 %."""
    pt = parallel_rlc(r=2.0, l=1e-9, c=100e-12)
    p = M.predict_event(pt, 1e-9, 0.3, scope_bw=200e6, width=5e-9)
    t = np.arange(-30e-9, 300e-9, 0.25e-9)
    x = np.interp(t, p["t"], p["v"], left=0.0) + np.random.default_rng(7).normal(0, 2e-4, len(t))
    fit = M.fit_event(pt, t, x, 0.3, None, 200e6)
    assert fit["width"] is not None and fit["width"] == pytest.approx(5e-9, rel=0.4)
    assert fit["charge"] == pytest.approx(1.5e-9, rel=0.25)


def test_a_failing_capture_is_an_error_view(monkeypatch):
    """Whatever goes wrong comparing a capture is the view's error: the run keeps its results."""
    from groundtruth.config.settings import ConverterSpec, MeasuredCapture

    def boom(*a, **k):
        """A comparison that fails."""
        raise ZeroDivisionError("float division by zero")
    monkeypatch.setattr(M, "_compare", boom)
    spec = ConverterSpec(name="buck", rail="VIN", ground="GND", switch=["U1"], f_sw=550e3, i_out=0.3, v_in=12,
                         v_out=5, measured=[MeasuredCapture("x.csv")])
    res = SimpleNamespace(net="buck", error="", converters=[])
    res.converters = [res]
    views = M.measured_views(res, SimpleNamespace(base_dir=".", converters=[spec]))
    assert len(views) == 1 and "ZeroDivisionError" in views[0].error


def test_line_origins():
    """A multiple of 1/16 of the ADC rate, the FM band and the baseline's lines are not the board's."""
    assert "ADC" in M.line_origin(375e6, 2e9, [], 0.5e6)
    assert M.line_origin(370e6, 2e9, [], 0.5e6) == ""
    assert "FM" in M.line_origin(100e6, None, [], 0.5e6)
    assert "baseline" in M.line_origin(250e3, None, [{"f": 251e3}], 1e3)


def parallel_rlc(r=50.0, l=10e-9, c=1e-9, fs=None):
    """The pins' response of a parallel RLC, Z(s) = 1/(1/R + 1/(sL) + sC), sampled as power.pin_transfer."""
    fs = np.geomspace(1e5, 2e9, 60) if fs is None else fs
    s = 2j * np.pi * fs
    z = 1.0 / (1.0 / r + 1.0 / (s * l) + s * c)
    return [[float(f), float(h.real), float(h.imag)] for f, h in zip(fs, z)]


def test_predicted_event_against_closed_form():
    """A current step of 0.3 A into a parallel RLC: v(t) = (I/(C·ω_d))·e^(−αt)·sin(ω_d·t), α = 1/(2RC); the
    prediction's first peak within 3 % and its ring's frequency and Q within 3 % / 10 %."""
    r, l, c, i = 50.0, 10e-9, 1e-9, 0.3
    alpha = 1 / (2 * r * c)
    w0 = 1 / math.sqrt(l * c)
    wd = math.sqrt(w0 ** 2 - alpha ** 2)
    p = M.predict_event(parallel_rlc(r, l, c), 0.05e-9, i)
    assert p is not None and p["fit_rms"] < 0.01
    t_pk = math.atan(wd / alpha) / wd
    v_pk = i / (c * wd) * math.exp(-alpha * t_pk) * math.sin(wd * t_pk)
    assert float(np.max(p["v"])) == pytest.approx(v_pk, rel=0.03)
    ev = M.read_event(p)
    assert ev["ring"]["f"] == pytest.approx(wd / (2 * math.pi), rel=0.03)
    assert ev["ring"]["q"] == pytest.approx(w0 / (2 * alpha), rel=0.1)


def test_slower_edge_and_scope_lower_the_event():
    """A slower current edge and a narrower scope both lower the spike at the pins (a fast, damped network whose
    response is L·di/dt-like: the rise time sets the spike's height and width)."""
    pt = parallel_rlc(r=2.0, l=1e-9, c=100e-12)
    fast, slow = (M.read_event(M.predict_event(pt, tr, 0.3)) for tr in (0.2e-9, 5e-9))
    assert slow["pp"] < 0.25 * fast["pp"]
    scoped = M.read_event(M.predict_event(pt, 0.2e-9, 0.3, scope_bw=100e6), 100e6)
    assert scoped["pp"] < fast["pp"]


def test_fit_event_recovers_rise_and_current():
    """A capture made from the model's own event at a 3 ns rise, scaled to 0.7 of the current, delayed 5 ns, inverted
    (the other edge) and with noise: the fit finds 3 ns within 15 % and 0.21 A within 10 %, nearly all of it
    explained."""
    pt = parallel_rlc(r=2.0, l=1e-9, c=100e-12)
    p = M.predict_event(pt, 3e-9, 0.3, scope_bw=200e6)
    t = np.arange(-30e-9, 300e-9, 0.25e-9)
    x = -0.7 * np.interp(t - 5e-9, p["t"], p["v"] - p["v"][-1], left=0.0)
    x += np.random.default_rng(5).normal(0, 1e-3, len(t))
    fit = M.fit_event(pt, t, x, 0.3, None, 200e6)
    assert fit["rise"] == pytest.approx(3e-9, rel=0.15)
    assert fit["i_edge"] == pytest.approx(0.21, rel=0.1)
    assert fit["scale"] < 0 and fit["explained"] > 0.95 and not fit["at_end"]


def test_compare_end_to_end(tmp_path):
    """Captures made from the model's own prediction, against a stage set to 10 ns switching at their rate: at 5 ns
    (slow enough for the 200 MHz scope to tell) the rise time suggested is ~5 ns and the edge current the one it was
    made with; at 2 ns (near the scope's limit) rise times from below to above it explain it about as well, and the
    view says what it fixes instead: di/dt, 0.2 A / 2 ns within the range. A 5 ns capture against a 550 kHz stage is
    flagged as bursting, and no rise time is suggested from it."""
    from groundtruth.config.settings import ConverterSpec, MeasuredCapture, PROJECT_DIR
    pt = parallel_rlc(r=2.0, l=1e-9, c=100e-12)
    folder = tmp_path / PROJECT_DIR
    folder.mkdir()

    def capture(rise):
        """A capture of three events 25 µs apart at this rise time and 0.2 A, with 1 mV of noise."""
        pred = M.predict_event(pt, rise, 0.2, scope_bw=200e6)
        tt = np.arange(-50e-6, 50e-6, M.PREDICT_DT * 5)
        vv = np.full(len(tt), 12.0) + np.random.default_rng(3).normal(0, 1e-3, len(tt))
        for t0 in (-25e-6, 0.0, 25e-6):
            k = (tt >= t0) & (tt < t0 + pred["t"][-1])
            vv[k] += np.interp(tt[k] - t0, pred["t"], pred["v"] - pred["v"][-1])
        name = f"edge_{rise * 1e9:g}ns.csv"
        keysight(folder / name, tt, vv)
        return name
    res = SimpleNamespace(net="buck", pin_transfer=pt, pulse_a=0.3, loop_nh=3.0, ringing=None, error="",
                          converters=[])
    res.converters = [res]

    def view(f_sw, name):
        """The capture against a stage switching at f_sw."""
        spec = ConverterSpec(name="buck", rail="VIN", ground="GND", switch=["U1"], f_sw=f_sw, i_out=0.3, v_in=12,
                             v_out=5, rise_time=10e-9, input_connector=["J1.2", "J1.1"],
                             measured=[MeasuredCapture(name, load_a=0.2, scope_bw=200e6)])
        views = M.measured_views(res, SimpleNamespace(base_dir=str(tmp_path), converters=[spec]))
        assert len(views) == 1 and not views[0].error, views[0].error
        return views[0]
    slow, fast = capture(5e-9), capture(2e-9)
    v = view(40e3, slow)
    assert not next(r for r in v.rows if r["what"] == "switching events")["flag"]
    fit = v.predicted["fit"]
    assert fit["width"] is None and fit["explained"] > 0.9
    assert fit["i_edge"] == pytest.approx(0.2, rel=0.15)
    tr = [s for s in v.suggestions if s.startswith("rise_time")]
    assert tr, v.suggestions
    got = float(tr[0].split("→ ")[1].split("s")[0].replace("n", "e-9").replace("p", "e-12"))
    assert got == pytest.approx(5e-9, rel=0.2)
    assert M.view_text(v)[0].startswith(f"buck: {slow}")
    v = view(40e3, fast)
    fit = v.predicted["fit"]
    assert fit["explained"] > 0.9 and not [s for s in v.suggestions if s.startswith("rise_time")]
    lo, hi = fit["near"]["rise"]
    assert lo < 2e-9 < hi and fit["near"]["di_dt"][0] < 0.2 / 2e-9 < fit["near"]["di_dt"][1]
    assert any("di/dt" in s for s in v.suggestions), v.suggestions
    v = view(550e3, slow)
    assert next(r for r in v.rows if r["what"] == "switching events")["flag"]
    assert not [s for s in v.suggestions if s.startswith("rise_time")]
    assert any("bursts" in s for s in v.suggestions)


def test_settings_round_trip():
    """`measured:` as a file name and as a mapping, read and written back."""
    from groundtruth.config.settings import ConfigError, _measured, measured_data
    items = _measured(["a.csv", {"file": "b.csv", "pins": "J1.2, J1.1", "baseline": "s.csv", "load_a": "300mA",
                                 "scope_bw": "200MHz", "adc_rate": "2G"}], "converters[0]")
    assert items[0].file == "a.csv" and items[1].load_a == pytest.approx(0.3)
    assert items[1].scope_bw == pytest.approx(200e6) and items[1].adc_rate == pytest.approx(2e9)
    data = measured_data(items)
    assert data[0] == "a.csv"
    again = _measured([dict(d) if not isinstance(d, str) else d for d in data], "x")
    assert again[1] == items[1]
    with pytest.raises(ConfigError):
        _measured([{"file": "c.csv", "bogus": 1}], "x")
    with pytest.raises(ConfigError):
        _measured([{"file": "c.csv", "pins": "J1.1"}], "x")


def test_clipping_bursts_and_level_steps():
    """Clipping is a run of samples pinned at the record's limit (an 8-bit record's repeated codes are not), and a
    clipped edge is no glitch; pulses in bursts with long gaps are flagged though their median spacing is f_sw; a
    level step is noted and not called a glitch; slopes read in A/ns."""
    t = np.arange(0, 200e-9, 0.3125e-9)
    rng = np.random.default_rng(4)
    ring = 0.06 * np.exp(-t / 40e-9) * np.sin(2 * math.pi * 80e6 * t) * (t > 20e-9)
    clipped = M.Capture("clip.csv", t, 12 + np.clip(ring + rng.normal(0, 1e-3, len(t)), -0.03, 0.03))
    a = M.analyse_capture(clipped, 200e6)
    assert a["clipped"] and a["events"][0]["clipped"] and not a["events"][0]["swing"]["glitch"]
    quantised = M.Capture("q.csv", t, 12 + np.round(rng.normal(0, 2e-3, len(t)) / 0.8e-3) * 0.8e-3)
    assert not M.analyse_capture(quantised)["clipped"]
    assert not M.analyse_capture(M.Capture("c.csv", t, np.full(len(t), 12.0)))["clipped"]
    tb = np.arange(0, 200e-6, 1e-9)
    vb = 12 + rng.normal(0, 1e-3, len(tb))
    for start in (10e-6, 110e-6):
        for k in range(5):
            t0 = start + k / 550e3
            m = (tb >= t0) & (tb < t0 + 100e-9)
            vb[m] += 0.03 * np.exp(-(tb[m] - t0) / 10e-9) * np.sin(2 * math.pi * 100e6 * (tb[m] - t0))
    b = M.analyse_capture(M.Capture("b.csv", tb, vb), 200e6)
    assert b["rate"] == pytest.approx(550e3, rel=0.01) and b["burst_gap"] > 80e-6
    assert any("bursts" in n for n in b["notes"])
    sag = M.Capture("s.csv", t, 12 - 0.5 * (t > 100e-9) + rng.normal(0, 1e-3, len(t)))
    s = M.analyse_capture(sag, 200e6)
    assert s["level_step"] and not any("glitch" in n for n in s["notes"])
    assert M._range(1.2e8, 1.8e8, "A/ns") == "0.12 to 0.18 A/ns"
