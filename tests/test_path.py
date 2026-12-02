"""The signal path's circuit model (emi/path.py) against closed forms: a Thevenin source, line stretches, series
parts and the receivers' load."""
import math

import numpy as np
import pytest

from groundtruth.emi.path import PathLine, PathLoad, PathPart, PathSource, path_currents
from groundtruth.emi.spectrum import line_current, trapezoid_harmonics

F = np.geomspace(1e6, 3e9, 60)
V = np.ones_like(F)


def test_one_line_without_parts_is_the_old_line_current():
    got = path_currents(F, V, [PathLine(52.0, 3.2, 0.04)], PathSource(25.0), PathLoad(5e-12))
    want = line_current(F, V, 25.0, 52.0, 3.2, 0.04, 5e-12)
    assert np.allclose(np.abs(got.i_mean), want, rtol=1e-12, atol=0)


def test_short_path_with_a_series_inductor_is_a_series_lc():
    """A negligible line: |I| = V / |Rs + jωL + 1/jωC|, with its series resonance."""
    L, C, Rs = 100e-9, 10e-12, 10.0
    part = PathPart("L1", lambda f: 1j * 2 * math.pi * f * L)
    got = path_currents(F, V, [PathLine(50.0, 1.0, 1e-7), part, PathLine(50.0, 1.0, 1e-7)], PathSource(Rs),
                        PathLoad(C))
    w = 2 * np.pi * F
    want = 1 / np.abs(Rs + 1j * w * L + 1 / (1j * w * C))
    assert np.allclose(np.abs(got.i_in), want, rtol=1e-3)
    assert np.allclose(np.abs(got.i_mean), want, rtol=1e-3)
    assert got.part_z["L1"] == pytest.approx(w * L)


def test_an_ac_coupling_capacitor_is_a_high_pass():
    """Series C into a resistive load: |I| = V / |Rs + R + 1/jωC|."""
    C, R, Rs = 100e-9, 50.0, 25.0
    part = PathPart("C1", lambda f: 1 / (1j * 2 * math.pi * f * C))
    got = path_currents(F, V, [PathLine(50.0, 1.0, 1e-7), part], PathSource(Rs), PathLoad(1e-15, R))
    want = 1 / np.abs(Rs + R + 1 / (1j * 2 * np.pi * F * C))
    assert np.allclose(np.abs(got.i_in), want, rtol=1e-3)


def test_a_matched_line_carries_v_over_2z0_at_every_frequency():
    got = path_currents(F, V, [PathLine(50.0, 4.0, 0.3)], PathSource(50.0), PathLoad(1e-18, 50.0))
    assert np.allclose(np.abs(got.i_in), 1 / 100.0, rtol=1e-3)        # (the load keeps 1 fF)
    assert np.allclose(np.abs(got.v_end), 0.5, rtol=1e-3)


def test_source_inductance_rolls_the_current_off_at_20_db_per_decade():
    Rs, Ls = 10.0, 10e-9                      # corner R/(2πL) = 159 MHz; a short line into a short-ish load
    got = path_currents(F, V, [PathLine(50.0, 1.0, 1e-7)], PathSource(Rs, Ls), PathLoad(1e-6))
    w = 2 * np.pi * F
    assert np.allclose(np.abs(got.i_in), 1 / np.abs(Rs + 1j * w * Ls + 1 / (1j * w * 1e-6)), rtol=1e-3)
    hi = F > 2e9
    slope = np.polyfit(np.log10(F[hi]), 20 * np.log10(np.abs(got.i_in[hi])), 1)[0]
    assert slope == pytest.approx(-20, abs=1.0)


def test_a_source_capacitance_shunts_part_of_the_current():
    """Output capacitance Cs to the return: the path gets V·Zp/(Zs + Zp) with Zp = Z_path ∥ 1/jωCs."""
    Rs, Cs, R = 50.0, 20e-12, 50.0
    got = path_currents(F, V, [PathLine(50.0, 1.0, 1e-5)], PathSource(Rs, 0.0, Cs), PathLoad(1e-18, R))
    w = 2 * np.pi * F
    zp = 1 / (1 / R + 1j * w * Cs)
    want = np.abs(zp / (Rs + zp) / R)
    assert np.allclose(np.abs(got.i_in), want, rtol=1e-3)


def test_a_fall_time_of_its_own_gives_the_trapezoids_spectrum():
    """Separate rise and fall times: the numerical Fourier series of the waveform; equal edges: the old formula."""
    f0, tr, tf, A, D = 10e6, 2e-9, 6e-9, 3.3, 0.4
    f, a = trapezoid_harmonics(f0, tr, A, D, 1e9, fall_time=tf)
    T = 1 / f0
    t = np.linspace(0, T, 200_000, endpoint=False)
    t1 = D * T + tr / 2 - tf / 2                 # the fall starts here (duty at half amplitude)
    x = np.clip(t / tr, 0, 1) * A
    x = np.where(t > t1, A * np.clip(1 - (t - t1) / tf, 0, 1), x)
    c = np.fft.rfft(x) / len(t) * 2
    n = np.round(f / f0).astype(int)
    assert np.allclose(a[:20], np.abs(c[n[:20]]), rtol=2e-3, atol=1e-6)
    f2, a2 = trapezoid_harmonics(f0, tr, A, D, 1e9, fall_time=tr)
    f3, a3 = trapezoid_harmonics(f0, tr, A, D, 1e9)
    assert np.array_equal(a2, a3)


def _path_setup(tmp_path, through=("C1",), **net):
    from boardgen import series_path_board
    from conftest import make
    from groundtruth.components.models import ComponentModel
    from groundtruth.config.settings import NetSpec
    spec = NetSpec("SIG_A", "U1.1", ["U2.1"], 20e6, 1e-9, through=list(through), **net)
    board, sc, _ = make(tmp_path, series_path_board(), "path", nets=(spec,), solve_points=3, max_solves=4)
    cfg = sc.config
    cfg.components["L1"].model = ComponentModel("inductor", {"L": 1e-6, "R": 0.1})
    return board, cfg


def test_a_path_through_r_l_and_an_ac_coupling_c_is_found_and_each_part_counts(tmp_path):
    """U1 → 33 Ω → 1 µH → 100 nF (named in `through`) → U2, four nets: the route runs through all three, the
    path has four stretches and three parts, and the inductor's |Z| = ωL at the worst harmonic; the current along
    the path above its resonance with the load is far below that of the same path with the inductor shorted."""
    from groundtruth.analysis.simulate import simulate
    from groundtruth.components.models import ComponentModel
    board, cfg = _path_setup(tmp_path)
    res = simulate(board, cfg)
    rr = res.routes[0]
    assert not rr.error, rr.error
    kinds = [e["kind"] for e in rr.path["elements"]]
    assert kinds == ["line", "part", "line", "part", "line", "part", "line"]
    parts = {e["ref"]: e for e in rr.path["elements"] if e["kind"] == "part"}
    assert set(parts) == {"R1", "L1", "C1"}
    f = rr.path["f"]
    assert parts["L1"]["z_ohm"] == pytest.approx(math.hypot(0.1, 2 * math.pi * f * 1e-6), rel=1e-6)
    cfg.components["L1"].model = ComponentModel("short", {})
    shorted = simulate(board, cfg).routes[0]
    i_l = {e["f"]: e["current_a"] for e in rr.emissions}
    i_s = {e["f"]: e["current_a"] for e in shorted.emissions}
    hi = [f for f in i_l if f > 200e6]          # above the inductor's resonance with the load (~60 MHz)
    assert hi and sum(i_l[f] for f in hi) < 0.2 * sum(i_s[f] for f in hi)


def test_a_capacitor_not_named_in_through_blocks_the_path_and_the_message_names_it(tmp_path):
    from groundtruth.rules.checks import run_checks
    board, cfg = _path_setup(tmp_path, through=())
    issues = [i for i in run_checks(board, cfg).issues if i.check == "route_missing"]
    assert issues and "C1 (cap)" in issues[0].message and "through" in issues[0].message


def test_the_source_and_path_fields_survive_the_settings_file(tmp_path):
    """fall_time, driver_nh, driver_pf, load_ohms and through are written (only when set) and read back."""
    from groundtruth.config.settings import SettingsFile, validate
    board, cfg = _path_setup(tmp_path, fall_time=3e-9, driver_nh=1.5, driver_pf=4.0, load_ohms=50.0)
    n = cfg.nets[0]
    assert n.fall_time == pytest.approx(3e-9)                   # written as "3ns"
    assert (n.driver_nh, n.driver_pf, n.load_ohms, n.through) == (1.5, 4.0, 50.0, ["C1"])
    path = next(tmp_path.glob("groundtruth/*.groundtruth.yaml"))
    text = path.read_text(encoding="utf-8")
    assert "fall_time: 3ns" in text and "through:" in text and "load_ohms: 50" in text
    assert validate(SettingsFile.load(path).config, board) == []
    n.through, n.load_ohms = ["X9"], -1.0
    errors = validate(cfg, board)
    assert any("X9" in e for e in errors) and any("load_ohms" in e for e in errors)


def test_the_report_shows_the_signal_path(tmp_path):
    from groundtruth.analysis.simulate import simulate
    from groundtruth.report.html import render_html
    board, cfg = _path_setup(tmp_path)
    res = simulate(board, cfg)
    page = render_html(board, res.issues, res.routes, "simulate")
    assert "Signal path at" in page and "L1" in page and "inductor" in page


def test_a_shunt_at_the_end_is_the_same_as_a_load_resistance():
    from groundtruth.emi.path import PathShunt
    a = path_currents(F, V, [PathLine(50.0, 3.0, 0.02), PathShunt("R9", lambda f: 50.0)], PathSource(25.0),
                      PathLoad(5e-12))
    b = path_currents(F, V, [PathLine(50.0, 3.0, 0.02)], PathSource(25.0), PathLoad(5e-12, 50.0))
    assert np.allclose(a.i_in, b.i_in, rtol=1e-12) and np.allclose(a.v_end, b.v_end, rtol=1e-12)


def test_an_rc_low_pass_splits_the_current_into_its_loops():
    """Rs, then a shunt C to ground mid-path, then a 1 kΩ load (lines negligible): the closed forms, and the loop
    currents (the shunt's, the receivers') add up to the current into the path."""
    from groundtruth.emi.path import PathShunt
    Rs, C, R = 100.0, 1e-9, 1e3
    zc = lambda f: 1 / (1j * 2 * math.pi * f * C)       # noqa: E731
    got = path_currents(F, V, [PathLine(50.0, 1.0, 1e-7), PathShunt("C9", zc), PathLine(50.0, 1.0, 1e-7)],
                        PathSource(Rs), PathLoad(1e-15, R))
    w = 2 * np.pi * F
    zp = 1 / (1j * w * C + 1 / R)
    i_in = 1 / (Rs + zp)
    assert np.allclose(got.i_in, i_in, rtol=1e-3)
    assert np.allclose(got.shunt_i["C9"], i_in * zp * 1j * w * C, rtol=1e-3)
    loops = got.loop_currents()
    assert len(loops) == 2
    assert np.allclose(loops[0] + loops[1], got.group_mean[0], rtol=1e-12)
    assert np.allclose(loops[0], got.shunt_i["C9"], rtol=1e-3)      # (the line between is negligible)
    assert np.abs(loops[1][-1]) < 0.01 * np.abs(loops[0][-1])         # at 3 GHz the C takes it all


def _shunt_setup(tmp_path, shunt, name, **net):
    from boardgen import series_path_board
    from conftest import make
    from groundtruth.components.models import ComponentModel
    from groundtruth.config.settings import NetSpec
    spec = NetSpec("SIG_A", "U1.1", ["U2.1"], 20e6, 1e-9, through=["C1"], **net)
    board, sc, _ = make(tmp_path, series_path_board(shunt), name, nets=(spec,), solve_points=3, max_solves=4)
    cfg = sc.config
    cfg.components["L1"].model = ComponentModel("ferrite", {"L": 10e-9, "R": 0.05})
    return board, cfg


def test_a_termination_at_the_receiver_as_a_part_matches_load_ohms(tmp_path):
    """A 50 Ω part from SIG_D to GND just beyond the receiver is a shunt loop of its own; its loop nearly
    coincides with the receivers', so the superposition must give what load_ohms = 50 gives with one loop (within
    1 dB wherever the emission is not in a notch: the stub and the 2 mm between the GND vias differ). With the part
    2 mm before the receiver the loop is shorter: 0.9-1.3 dB less, as the geometry says."""
    from groundtruth.analysis.simulate import simulate
    board, cfg = _shunt_setup(tmp_path, ("R9", "50", "R", 46.5, "SIG_D"), "shunt")
    res = simulate(board, cfg).routes[0]
    assert not res.error, res.error
    assert any("R9" in n and "loop of its own" in n for n in res.notes), res.notes
    shunt_rows = [x for x in res.path["elements"] if x["kind"] == "shunt"]
    assert [x["ref"] for x in shunt_rows] == ["R9"] and shunt_rows[0]["z_ohm"] == pytest.approx(50.0)
    (tmp_path / "b").mkdir()
    board2, cfg2 = _shunt_setup(tmp_path / "b", None, "load", load_ohms=50.0)
    ref = simulate(board2, cfg2).routes[0]
    a = {r["f"]: r["e_dbuv"] for r in res.emissions}
    b = {r["f"]: r["e_dbuv"] for r in ref.emissions}
    # within 15 dB of the peak: since the currents come from the path's whole circuit (analysis/analog_net, every
    # track a line), R9's 2 mm stub and the 1.5 mm of track past the receiver move the notch near 2.45 GHz by a few
    # MHz, and on its flank (2.34 GHz, ~18 dB below the peak) the two differ by 1.3 dB; elsewhere within 0.5 dB
    diff = [abs(a[f] - b[f]) for f in a if f in b and b[f] > max(b.values()) - 15]
    assert diff and max(diff) < 1.0, max(diff)


def test_a_filter_capacitor_mid_path_is_a_loop_and_a_large_pull_down_is_not(tmp_path):
    """1 nF from SIG_B to GND right after the 33 Ω (an RC low-pass, corner 4.8 MHz): above it the current returns
    through the capacitor, so its loop (driver to x = 20 mm) carries most of it and the emission above 100 MHz
    changes against the same path without it. A 1 MΩ pull-down there carries < 1 % of the current: in the
    circuit, but no loop of its own (no solves; 100 kΩ carries ~1 % at the fundamental on this lightly loaded path)."""
    from groundtruth.analysis.simulate import simulate
    (tmp_path / "c").mkdir()
    (tmp_path / "r").mkdir()
    (tmp_path / "n").mkdir()
    board, cfg = _shunt_setup(tmp_path / "c", ("C9", "1n", "C", 20.0, "SIG_B"), "rc")
    rc = simulate(board, cfg).routes[0]
    assert any("C9" in n and "loop of its own" in n for n in rc.notes)
    row = next(x for x in rc.path["elements"] if x["kind"] == "shunt")
    assert row["ref"] == "C9" and row["i_ma"] > 0.5 * rc.path["i_in_ma"]
    board, cfg = _shunt_setup(tmp_path / "r", ("R9", "1M", "R", 20.0, "SIG_B"), "pd")
    pd = simulate(board, cfg)
    assert not any("loop of its own" in n for n in pd.routes[0].notes)
    assert [x["ref"] for x in pd.routes[0].path["elements"] if x["kind"] == "shunt"] == ["R9"]
    assert not pd.setups[0].fine.loops
    board, cfg = _shunt_setup(tmp_path / "n", None, "none")
    none = simulate(board, cfg).routes[0]
    a = {r["f"]: r["e_dbuv"] for r in rc.emissions}
    b = {r["f"]: r["e_dbuv"] for r in none.emissions}
    assert max(abs(a[f] - b[f]) for f in a if f > 100e6) > 3.0


def test_the_report_shows_a_shunt_on_the_path(tmp_path):
    from groundtruth.analysis.simulate import simulate
    from groundtruth.report.html import render_html
    board, cfg = _shunt_setup(tmp_path, ("C9", "1n", "C", 20.0, "SIG_B"), "rep")
    res = simulate(board, cfg)
    page = render_html(board, res.issues, res.routes, "simulate")
    assert "C9" in page and "cap to GND" in page


def _amp(gain=1.0, bandwidth=None, slew=None, z_out=1e-6, c_in=1e-15):
    from groundtruth.emi.path import PathAmp
    g = (lambda f: gain / (1 + 1j * f / bandwidth)) if bandwidth else (lambda f: complex(gain))
    return PathAmp("U5", g, lambda f: 1 / (1j * 2 * math.pi * f * c_in), z_out, slew)


def test_an_op_amp_stage_passes_gain_times_its_input_voltage_on():
    """Gain 1, an ideal output into a high-impedance receiver: the output side's receiver voltage is the input
    side's (the amp input's) voltage; gain -10 inverts and multiplies it."""
    from groundtruth.emi.path import amplified_path
    line = [PathLine(50.0, 1.0, 1e-7)]
    for gain in (1.0, -10.0):
        a, b = amplified_path(F, V, [line, line], [_amp(gain)], PathSource(25.0), PathLoad(1e-15))
        assert np.allclose(b.v_end, gain * a.v_end, rtol=1e-6)
        assert np.allclose(np.abs(a.v_end), 1.0, rtol=1e-3)       # 25 Ω into 1 fF: the open-circuit voltage


def test_an_op_amp_pole_rolls_off_at_its_bandwidth_and_slew_caps_the_output():
    from groundtruth.emi.path import amplified_path
    line = [PathLine(50.0, 1.0, 1e-7)]
    f = np.array([1e5, 1e6, 1e7, 1e8])
    a, b = amplified_path(f, np.ones(4), [line, line], [_amp(10.0, bandwidth=1e6)], PathSource(25.0),
                          PathLoad(1e-15))
    gain = np.abs(b.v_end / a.v_end)
    assert gain[1] == pytest.approx(10 / math.sqrt(2), rel=1e-3)              # -3 dB at the bandwidth
    assert 20 * np.log10(gain[2] / gain[3]) == pytest.approx(20.0, abs=0.1)  # -20 dB per decade above
    a, b = amplified_path(f, np.ones(4), [line, line], [_amp(10.0, slew=1e8)], PathSource(25.0), PathLoad(1e-15))
    cap = 1e8 / (2 * np.pi * f)                                               # 100 V/µs: 159 V at 100 kHz ...
    assert np.abs(b.v_end[0]) == pytest.approx(10.0, rel=1e-3)               # ... no limit there
    assert np.abs(b.v_end[3]) == pytest.approx(cap[3], rel=1e-3)             # 0.16 V at 100 MHz: capped


def _opamp_setup(tmp_path, **fields):
    from boardgen import opamp_path_board
    from conftest import make
    from groundtruth.config.settings import NetSpec
    spec = NetSpec("SIG_A", "U1.1", ["U2.1"], 20e6, 1e-9)
    board, sc, _ = make(tmp_path, opamp_path_board(**fields), "amp", nets=(spec,), solve_points=3, max_solves=4)
    return board, sc.config


def test_a_path_through_an_op_amp_is_two_loops_and_its_gain_counts(tmp_path):
    """U1 → 33 Ω → op-amp U5 (a Gain field makes it an amplifier) → U2: the route runs through U5 from +IN to OUT;
    the path is two stages, each a current loop: the input side returns at U5's GND pin, the output side from
    the receiver to U5's GND pin (the main loop). Gain 10 against gain 1 with a tiny input capacitance (the input
    loop carries almost nothing): the output side's current is 10 times, +20 dB below 1 GHz. (With the
    default 2 pF the input loop is comparable to the output's at gain 1, and the two loops add as vectors: +17 dB
    at 20 MHz there, more where they cancel at gain 1.)"""
    from groundtruth.analysis.simulate import simulate
    (tmp_path / "g1").mkdir()
    (tmp_path / "g10").mkdir()
    board, cfg = _opamp_setup(tmp_path / "g10", Gain="10", Cin="0.01pF")
    assert cfg.model_for("U5").kind == "amplifier" and cfg.model_for("U5").params["gain"] == 10
    res = simulate(board, cfg)
    rr = res.routes[0]
    assert not rr.error, rr.error
    kinds = [e["kind"] for e in rr.path["elements"]]
    assert kinds == ["line", "part", "line", "amp", "line"], kinds
    assert next(e for e in rr.path["elements"] if e["kind"] == "amp")["gain"] == pytest.approx(10.0)
    assert any("op-amp(s) U5" in n and "2 stages" in n for n in rr.notes), rr.notes
    s = res.setups[0]
    assert len(s.fine.loops) == 1 and s.drv_ret.pin == "U5.2"          # the output side returns at U5's GND
    board1, cfg1 = _opamp_setup(tmp_path / "g1", Gain="1", Cin="0.01pF")
    one = simulate(board1, cfg1).routes[0]
    a = {r["f"]: r["e_dbuv"] for r in rr.emissions}
    b = {r["f"]: r["e_dbuv"] for r in one.emissions}
    d = {f: a[f] - b[f] for f in a if f in b}
    low = [x for f, x in d.items() if f < 1e9]       # the input stage's own line charge: 0.5-1.1 dB short of 20
    assert low and max(abs(x - 20.0) for x in low) < 1.5, low
    assert min(d.values()) > 19.0                    # (above ~2 GHz the loops cancel at gain 1: more than 20)


def test_an_op_amps_gbw_from_its_fields_rolls_its_gain_off(tmp_path):
    """GBW 10 MHz at gain 10: a 1 MHz bandwidth, so at the 20 MHz fundamental the gain is ~0.5 (|A| ≈ 10/20)."""
    from groundtruth.analysis.simulate import simulate
    board, cfg = _opamp_setup(tmp_path, Gain="10", GBW="10MHz")
    rr = simulate(board, cfg).routes[0]
    amp = next(e for e in rr.path["elements"] if e["kind"] == "amp")
    f = rr.path["f"]
    assert amp["gain"] == pytest.approx(10 / math.hypot(1, f / 1e6), rel=1e-6)


def test_gt_labels_name_a_dual_op_amps_input_and_output(tmp_path):
    """Pins named so the name rule can't tell (a dual op-amp's IN1+ / OUT1): GT = amp_in:3, amp_out:1 on the symbol
    makes the part an amplifier with those pins; the path runs through it."""
    import re as _re
    from boardgen import opamp_path_board
    from conftest import make
    from groundtruth.analysis.simulate import simulate
    from groundtruth.analysis.tags import parse
    from groundtruth.config.settings import NetSpec
    tags, _, problems = parse("amp_in:3, AMP_OUT:OUTA", "U5")
    assert [(t.kind, t.ident, t.role) for t in tags] == [("amp", "3", "in"), ("amp", "OUTA", "out")] and not problems
    g = opamp_path_board()
    g.items = [_re.sub(r'pinfunction "\+IN_3"', 'pinfunction "IN1+_3"', it).replace('pinfunction "OUT_1"',
                                                                                  'pinfunction "OUT1_1"') for it in g.items]
    g.label("U5", "amp_in:3, amp_out:1")
    spec = NetSpec("SIG_A", "U1.1", ["U2.1"], 20e6, 1e-9)
    board, sc, _ = make(tmp_path, g, "dual", nets=(spec,), solve_points=2, max_solves=3)
    cfg = sc.config
    assert cfg.model_for("U5").kind == "amplifier"
    rr = simulate(board, cfg).routes[0]
    assert not rr.error, rr.error
    assert [e["kind"] for e in rr.path["elements"]].count("amp") == 1


def test_the_report_shows_an_op_amp_stage(tmp_path):
    from groundtruth.analysis.simulate import simulate
    from groundtruth.report.html import render_html
    board, cfg = _opamp_setup(tmp_path, Gain="10")
    res = simulate(board, cfg)
    page = render_html(board, res.issues, res.routes, "simulate")
    assert "op-amp stage, gain 10" in page


def test_a_series_part_after_the_op_amp_keeps_its_own_impedance(tmp_path):
    """U1 → R1 → op-amp U5 → R2 4.7 kΩ → U2 (refboard's ADC path: buffer, then R41): each op-amp stage
    gets its own series parts. Before, the stage after U5 paired its part step with the route's first part left
    over, U5 itself: R2 was modelled as the op-amp (1 Ω) instead of 4.7 kΩ."""
    from boardgen import opamp_path_board
    from conftest import make
    from groundtruth.analysis.simulate import simulate
    from groundtruth.config.settings import NetSpec
    spec = NetSpec("SIG_A", "U1.1", ["U2.1"], 20e6, 1e-9, through=["R2"])
    board, sc, _ = make(tmp_path, opamp_path_board(r_after="4k7", Gain="1"), "amp", nets=(spec,), solve_points=3,
                        max_solves=4)
    rr = simulate(board, sc.config).routes[0]
    assert not rr.error, rr.error
    parts = [(e["kind"], e.get("ref")) for e in rr.path["elements"] if e["kind"] != "line"]
    assert parts == [("part", "R1"), ("amp", "U5"), ("part", "R2")], parts
    r2 = next(e for e in rr.path["elements"] if e.get("ref") == "R2")
    assert r2["model"] == "resistor" and r2["z_ohm"] == pytest.approx(4700, rel=0.01)


def test_labelled_ends_join_into_one_path_through_an_op_amp(tmp_path):
    """GT labels as on refboard's current sense: the driver's pin (sig_drv), the op-amp's input and output
    (amp_in / amp_out) and the receiver's pin (sig_rx) give one net from U1 to U2 through U5, with the 4.7 kΩ R2
    (which doesn't pass a signal by default) in `through`; the nets in between carry no label of their own."""
    from boardgen import opamp_path_board
    from groundtruth.adapters.file_source import loads_board
    from groundtruth.analysis.detect import detect_nets
    from groundtruth.config.settings import Config
    g = opamp_path_board(r_after="4k7")
    g.label("U1", "sig_drv:1")
    g.label("U5", "amp_in:3, amp_out:1")
    g.label("U2", "sig_rx:1")
    board = loads_board(g.text(), "amp.kicad_pcb")
    found = [d for d in detect_nets(board, Config(), 0) if d.spec.driver == "U1.1"]
    assert len(found) == 1, [(d.spec.name, d.spec.driver, d.spec.receivers) for d in detect_nets(board, Config(), 0)]
    spec = found[0].spec
    assert spec.receivers == ["U2.1"] and spec.through == ["R2"], (spec.receivers, spec.through, found[0].reasons)
    assert not any(d.spec.driver == "U2.1" for d in detect_nets(board, Config(), 0))
    from groundtruth.analysis.tags import board_tags
    assert "op-amp labels on U5" in board_tags(board).summary()


def _labelled_opamp_board():
    """The op-amp test board with refboard's labels: U1 drives (sig_drv:1), U5 is the op-amp stage
    (amp_in:3, amp_out:1), U2 receives (sig_rx:1), R2 4.7 kΩ after the op-amp."""
    from boardgen import opamp_path_board
    from groundtruth.adapters.file_source import loads_board
    g = opamp_path_board(r_after="4k7")
    g.label("U1", "sig_drv:1")
    g.label("U5", "amp_in:3, amp_out:1")
    g.label("U2", "sig_rx:1")
    return loads_board(g.text(), "amp.kicad_pcb")


def test_stale_detected_entries_are_replaced_and_their_pieces_removed(tmp_path):
    """Settings made before the labels list the path's pieces (as refboard's did: /MCU/ADC_SENSE_1 from
    C41.1, Net-(U41-+) and Net-(U41--) on their own), unreviewed, and the op-amp as 'open'. Loading the board
    makes the labelled op-amp an amplifier; Detect replaces the unreviewed entry of the same name (keeping its
    tick) and removes the pieces inside the new path; a reviewed entry is never touched."""
    from groundtruth.analysis.detect import detect_nets, refreshes
    from groundtruth.components.models import ComponentModel
    from groundtruth.config.settings import NetSpec, SettingsFile
    board = _labelled_opamp_board()
    sc = SettingsFile.new(tmp_path / "amp.groundtruth.yaml", board)
    name = next(d for d in detect_nets(board, sc.config, 0) if d.spec.driver == "U1.1").spec.name
    sc.set_component("U5", ComponentModel("open"))                         # read before it had its labels
    piece, kept = [n for n in ("SIG_B", "SIG_C", "SIG_D") if n != name][:2]
    sc.set_nets([NetSpec(name, "R2.2", ["U2.1"], 10e6, 2e-9, source="auto", reviewed=False, enabled=False),
                 NetSpec(piece, "R1.2", ["U5.3"], 10e6, 2e-9, source="auto", reviewed=False),
                 NetSpec(kept, "U5.1", ["R2.1"], 10e6, 2e-9, source="auto", reviewed=True)])
    sc.merge_board(board)
    assert sc.config.model_for("U5").kind == "amplifier"
    found = detect_nets(board, sc.config, 0)
    updates, fragments = refreshes(found, sc.config.nets)
    assert [(d.spec.name, old.driver, d.spec.driver) for d, old in updates] == [(name, "R2.2", "U1.1")]
    assert fragments == [piece]                                           # the reviewed entry is not touched
    replaced, dropped = sc.refresh_detected([d.spec for d, _ in updates], fragments)
    assert (replaced, dropped) == ([name], [piece])
    nets = {n.name: n for n in sc.config.nets}
    assert set(nets) == {name, kept} and nets[kept].reviewed
    assert nets[name].driver == "U1.1" and nets[name].through == ["R2"] and nets[name].enabled is False


def test_selecting_a_listed_net_lights_its_whole_path():
    """The Nets tab's highlight in KiCad: a listed net lights every net of its path (through R1, the op-amp and its
    Pass through R2) up to its driver, not only its own copper."""
    from groundtruth.analysis.highlight import nets_highlight
    from groundtruth.components.models import ComponentModel
    from groundtruth.config.settings import ComponentEntry, Config, NetSpec
    board = _labelled_opamp_board()
    cfg = Config()
    cfg.components = {"R1": ComponentEntry("R1", "33", "R", ComponentModel("resistor", {"R": 33.0})),
                      "U5": ComponentEntry("U5", "OPA376", "SOT-23-5", ComponentModel("amplifier"))}
    cfg.nets = [NetSpec("SIG_D", "U1.1", ["U2.1"], 10e6, 2e-9, through=["R2"])]
    h = nets_highlight(["SIG_D"], board, cfg)
    lit = {p.net for p in board.pads() if p.uuid in set(h.focus)}
    assert {"SIG_A", "SIG_B", "SIG_C", "SIG_D"} <= lit, lit
    assert "GND" not in lit and "its path through 4 nets" in h.text


def test_a_path_chain_lists_its_parts_in_route_order_and_what_is_across_it(tmp_path):
    """The Signal paths tab's Chain column (analysis.route.path_chain): driver, the series parts with their value
    and the op-amp with its gain in the order the route passes them, the receivers; without R2 in Pass through
    (4.7 kΩ passes no signal by default) there is no route, and the chain says why."""
    from conftest import make
    from boardgen import opamp_path_board
    from groundtruth.analysis.route import path_chain
    from groundtruth.config.settings import NetSpec
    spec = NetSpec("SIG_A", "U1.1", ["U2.1"], 20e6, 1e-9, through=["R2"])
    board, sc, _ = make(tmp_path, opamp_path_board(r_after="4k7", Gain="2"), "amp", nets=(spec,))
    c = path_chain(board, sc.config, spec)
    assert not c.error, c.error
    assert c.text() == "U1.1 → R1 33 → U5 ×2 → R2 4k7 → U2.1", c.text()
    blocked = path_chain(board, sc.config, NetSpec("SIG_A", "U1.1", ["U2.1"], 20e6, 1e-9))
    assert blocked.error.startswith("no copper path") and blocked.parts == []


def test_a_capacitor_across_a_series_part_is_a_branch_in_parallel_with_it(tmp_path):
    """A part whose two pins are on the nets a series part spans (a feedback capacitor across its resistor) is
    listed in the chain's branches as parallel to it, not dropped as "both pins on the path"."""
    from conftest import make
    from boardgen import opamp_path_board
    from groundtruth.analysis.route import path_chain
    from groundtruth.config.settings import NetSpec
    spec = NetSpec("SIG_A", "U1.1", ["U2.1"], 20e6, 1e-9, through=["R2"])
    g = opamp_path_board(r_after="4k7", Gain="2")
    g.two_pin("C9", "100n", (38.5, 14.0), "SIG_C", "SIG_D", kind="C")
    board, sc, _ = make(tmp_path, g, "amp", nets=(spec,))
    c = path_chain(board, sc.config, spec)
    assert not c.error, c.error
    at = [net for net, parts in c.branches if "C9 100n ∥ R2" in parts]
    assert at and at[0] in ("SIG_C", "SIG_D"), c.branches


def test_a_not_fitted_branch_is_marked_at_the_part_not_at_what_it_is_parallel_to(tmp_path):
    """A DNP part across a series part: "(DNP)" stands right after it ("✗ C9 100n (DNP) ∥ R2"), not at the end of the
    line, where it read as if the series part (an op-amp there) were not fitted; a series part listed twice on the
    route (an op-amp with two channels on it) is named once."""
    from conftest import make
    from boardgen import opamp_path_board
    from groundtruth.analysis import route as route_mod
    from groundtruth.config.settings import NetSpec
    spec = NetSpec("SIG_A", "U1.1", ["U2.1"], 20e6, 1e-9, through=["R2"])
    g = opamp_path_board(r_after="4k7", Gain="2")
    g.two_pin("C9", "100n", (38.5, 14.0), "SIG_C", "SIG_D", kind="C")
    board, sc, _ = make(tmp_path, g, "amp", nets=(spec,))
    board.footprint("C9").dnp = True
    c = route_mod.path_chain(board, sc.config, spec)
    lines = [p for _, parts in c.branches for p in parts]
    assert "✗ C9 100n (DNP) ∥ R2" in lines, lines
    # the same part twice in the route's series parts (two channels of one op-amp): named once
    r = route_mod.find_route(board, sc.config, spec.name, spec.driver, spec.receivers[0], spec.through)
    r.parts = [*r.parts, "R2"]
    lines = [p for _, parts in route_mod.path_branches(board, sc.config, r) for p in parts]
    assert "✗ C9 100n (DNP) ∥ R2" in lines, lines


def test_a_path_is_drawn_as_its_circuit_with_the_settings_parts_marked(tmp_path):
    """The Signal paths tab's schematic (report/schematics.draw_path): the chain as a circuit, its nets in route order
    one more than its series parts (each series part between the nets of its two pads), the op-amp drawn as its
    gain block, a DNP part across a series part drawn above the path, dashed in the muted colour, and the parts the
    path's settings add (source R, the receiver's load C and R) in the accent colour with their values."""
    from conftest import make
    from boardgen import opamp_path_board
    from groundtruth.analysis.route import path_chain
    from groundtruth.config.settings import NetSpec
    from groundtruth.report.schematics import Ink, draw_path, png
    spec = NetSpec("SIG_A", "U1.1", ["U2.1"], 20e6, 1e-9, through=["R2"], load_pf=1e6, load_ohms=12.4e3)
    g = opamp_path_board(r_after="4k7", Gain="2")
    g.two_pin("C9", "100n", (38.5, 14.0), "SIG_C", "SIG_D", kind="C")
    board, sc, _ = make(tmp_path, g, "amp", nets=(spec,))
    board.footprint("C9").dnp = True
    c = path_chain(board, sc.config, spec)
    assert [(p.name, p.kind) for p in c.series] == [("R1", "resistor"), ("U5", "opamp"), ("R2", "resistor")]
    assert len(c.nets) == len(c.series) + 1 and c.nets[0] == "SIG_A" and c.nets[-1] == board.footprint("U2").pad("1").net
    assert c.series[1].value == "×2"
    c9 = next(p for _, items in c.branch_parts for p, _ in items if p.ref == "C9")
    assert c9.on_path and c9.dnp and {c9.net, c9.to_net} == {"SIG_C", "SIG_D"}
    assert [(p.name, p.value) for p in c.load] == [("C load", "1µF (path setting)"), ("R load", "12.4kΩ (path setting)")]
    assert c.source[0].value == "25Ω (default)"
    ink = Ink()
    fig = draw_path(c, ink)
    texts = {t.get_text(): t for t in fig.axes[0].texts}
    for want in ("U1.1", "U2.1", "R1\n33", "U5\n×2", "C load\n1µF (path setting)", "R load\n12.4kΩ (path setting)",
                 "✗ C9\n100n (DNP)"):
        assert want in texts, (want, sorted(texts))
    assert texts["C load\n1µF (path setting)"].get_color() == ink.accent
    assert texts["✗ C9\n100n (DNP)"].get_color() == ink.muted
    assert texts["✗ C9\n100n (DNP)"].get_position()[1] > 0          # a bridge: above the path
    dashed = [ln for ln in fig.axes[0].lines if ln.get_linestyle() == "--"]
    assert dashed and all(ln.get_color() == ink.muted for ln in dashed)
    assert png(fig).startswith(b"\x89PNG")
    blocked = path_chain(board, sc.config, NetSpec("SIG_A", "U1.1", ["U2.1"], 20e6, 1e-9))
    assert draw_path(blocked, ink) is None
    # a 1 µF Load C is a board capacitor's value, not a pin's input: the path says so (A119)
    assert any(n.startswith("Loads: C 1µF at each receiver") for n in c.notes), c.notes


def test_an_implausible_load_c_is_noted_with_what_was_probably_meant():
    """A119: Load C (pF) typed in farads (8e-12) or as a board part's value (1 µF) gets a note saying so; a pin's few
    pF, or none set, gets none."""
    from groundtruth.analysis.route import load_pf_note
    assert load_pf_note(None) == "" and load_pf_note(8.0) == "" and load_pf_note(47.0) == ""
    assert "typed in farads? the field is in pF: 8 for 8pF" in load_pf_note(8e-12)
    assert "added at every receiver pin" in load_pf_note(1e6)


def test_a_via_on_the_middle_of_a_track_joins_it(tmp_path):
    """KiCad joins a via to a track when the via's centre lies inside the track's copper, also away from the track's
    ends: a board's via 34 µm beside a B.Cu track's centre line, in its middle, cut the path to an ADC pin off as
    "unrouted". Here the F.Cu track from U1 ends on a via that sits 30 µm beside the middle of the B.Cu track to U2:
    the route runs through it."""
    from conftest import make
    from boardgen import BoardGen
    from groundtruth.analysis.route import find_route
    from groundtruth.config.settings import NetSpec
    g = BoardGen(layers=2, size=(40.0, 20.0))
    g.ic("U1", (5.0, 10.0), "SIG")
    g.ic("U2", (35.0, 10.0), "SIG", layer="B.Cu")
    g.track((5.0, 10.0), (20.0, 10.0), "SIG")
    g.via((20.0, 10.0), "SIG")
    g.track((18.0, 10.03), (35.0, 10.03), "SIG", layer="B.Cu")      # the via is on its middle, not at an end
    spec = NetSpec("SIG", "U1.1", ["U2.1"], 20e6, 1e-9)
    board, sc, _ = make(tmp_path, g, "viamid", nets=(spec,))
    r = find_route(board, sc.config, "SIG", "U1.1", "U2.1")
    assert len(r.vias) == 1 and r.vias[0].from_layer != r.vias[0].to_layer
    # along the copper: 15 mm on F.Cu, then 15 mm on B.Cu from the via to U2 (not back to the track's far end)
    assert sum(s.length for s in r.segments) == pytest.approx(30.0, abs=0.1)


def test_each_receiver_s_route_is_drawn_from_where_it_leaves_the_path():
    """The path schematic with two receivers: the second one's route leaves the first's at the net they last share
    and runs on below it to its own pin; an op-amp channel shows its other input: a follower's loop, a difference
    stage's feedback part (under the triangle, to the output) and its reference part (to another net's name)."""
    from groundtruth.analysis.route import ChainLeg, ChainPart, PathChain
    from groundtruth.report.schematics import Ink, _diverge, draw_path
    follower = ChainPart("U1", "U1B", "op-amp", "opamp", other_in="OUT_B", follower=True)
    diff = ChainPart("U1", "U1C", "op-amp", "opamp", other_in="INN_C",
                     feedback=[ChainPart("R16", "R16", "7k15", "resistor", "INN_C", "OUT_C")],
                     in_parts=[ChainPart("R17", "R17", "1k", "resistor", "INN_C", "REF")])
    r19 = ChainPart("R19", "R19", "1k", "resistor")
    chain = PathChain("U9.3", ["R5 4.7k", "U1 (op-amp)"], ["U7.11", "U7.12"],
                      nets=["IN", "INP_B", "OUT_B"], series=[ChainPart("R5", "R5", "4.7k", "resistor"), follower],
                      ground_nets={"GND"})
    leg = ChainLeg("U7.12", ["IN", "INP_B", "OUT_B", "INP_C", "OUT_C"],
                   [ChainPart("R5", "R5", "4.7k", "resistor"), follower, r19, diff],
                   [("INP_C", [(ChainPart("R20", "R20", "7k15", "resistor", "INP_C", "GND"), "R20 7k15 → GND")]),
                    ("OUT_C", [(ChainPart("R16", "R16", "7k15", "resistor", "OUT_C", "INN_C"), "R16 → INN_C")])])
    chain.legs = [leg]
    assert _diverge(chain.nets, chain.series, leg) == 2              # they part at OUT_B
    fig = draw_path(chain, Ink())
    texts = {t.get_text(): t.get_position() for t in fig.axes[0].texts}
    assert texts["U7.11"][1] == pytest.approx(0.0) and texts["U7.12"][1] < -2.0
    for name in ("R19\n1k", "R20\n7k15", "U1C\nop-amp", "R16\n7k15", "R17\n1k", "REF"):
        assert name in texts, (name, sorted(texts))
    assert list(texts).count("R16\n7k15") == 1                       # the feedback part, not also a branch
    assert texts["R16\n7k15"][1] < texts["U7.12"][1]                 # under its triangle
    assert texts["R19\n1k"][1] > texts["U7.12"][1] and texts["R19\n1k"][0] > texts["U1B\nop-amp"][0]


def _pozar_alpha(f, w, z0, eeff, er, tan_d, sigma=5.8e7):
    """A microstrip's attenuation (Np/m) by Pozar's closed forms: conductor α_c = R_s/(Z0·W) with R_s = √(ωμ0/2σ)
    (δ ≪ t), dielectric α_d = k0·εr(εeff - 1)·tan δ / (2√εeff(εr - 1)) [Pozar 2012]."""
    rs = math.sqrt(2 * math.pi * f * 4e-7 * math.pi / (2 * sigma))
    k0 = 2 * math.pi * f / 299792458.0
    return rs / (z0 * w) + k0 * er * (eeff - 1) * tan_d / (2 * math.sqrt(eeff) * (er - 1))


@pytest.mark.parametrize("f", [300e6, 1e9, 3e9])
def test_a_matched_lossy_line_attenuates_as_pozars_microstrip(f):
    """A 0.2 mm wide, 35 µm thick microstrip (Z0 50 Ω, εeff 3.4 on εr 4.5, tan δ 0.02), 100 mm long, into its own Z0:
    the end voltage is the input's times e^(-αl), α from Pozar's microstrip formulas (δ ≪ t at these frequencies:
    t_eff = δ within 0.01 %), within 0.5 %; the lossless line (no width) keeps |V| (A36)."""
    z0, eeff, er, tan_d, w, length = 50.0, 3.4, 4.5, 0.02, 0.2e-3, 0.1
    line = PathLine(z0, eeff, length, width_m=w, thickness_m=35e-6, er=er, tan_d=tan_d)
    r = path_currents([f], [1.0], [line], PathSource(z0), PathLoad(0.0, z=lambda _f: complex(z0)))
    v_in = 1.0 / 2                                        # the matched source divides the open-circuit 1 V by 2
    got = abs(r.v_end[0]) / v_in
    assert got == pytest.approx(math.exp(-_pozar_alpha(f, w, z0, eeff, er, tan_d) * length), rel=0.005)
    lossless = path_currents([f], [1.0], [PathLine(z0, eeff, length)], PathSource(z0),
                             PathLoad(0.0, z=lambda _f: complex(z0)))
    assert abs(lossless.v_end[0]) == pytest.approx(v_in, rel=1e-9)


def test_an_open_quarter_wave_stub_is_z0_tanh_alpha_l_not_a_short():
    """A stripline (εeff = εr 4.2, tan δ 0.02) a quarter wave long at 1 GHz with its end open: its input is
    Z0·tanh(αl) [Pozar 2012] (lossless: 0, so a shunt beside it would see an unbounded resonance); the current
    into it from a 1 Ω source is 1 V / (1 Ω + Z_in), within 0.5 %."""
    f, z0, er = 1e9, 40.0, 4.2
    length = 299792458.0 / (f * math.sqrt(er)) / 4
    line = PathLine(z0, er, length, width_m=0.15e-3, thickness_m=35e-6, er=er, tan_d=0.02)
    alpha = float(line.alpha([f])[0])
    z_in = z0 * math.tanh(alpha * length)
    assert z_in > 0.5                                     # a real loss: half an ohm and more, not 0
    r = path_currents([f], [1.0], [line], PathSource(1.0), PathLoad(1e-18))
    assert abs(r.i_in[0]) == pytest.approx(1.0 / (1.0 + z_in), rel=0.005)


@pytest.mark.parametrize("w_over_h", [0.05, 0.5, 2.0, 20.0, 200.0])
def test_the_return_plane_s_resistance_is_johnsons_spread_in_closed_form(w_over_h):
    """A36: a return plane's current spreads under the strip as 1/(1 + (x/h)²) [Johnson 1993]; plane_resistance's
    closed form of ∫J² equals the numerical integral of that spread within 0.1 %, from a thin strip (→ 1/(2πh)) to a
    wide one (towards 1/w, Pozar's wide-strip plane, slowly)."""
    from groundtruth.emi.path import plane_resistance
    h = 0.2e-3
    w = w_over_h * h
    x = np.linspace(-400 * h - w, 400 * h + w, 800_001)
    j = (np.arctan((x + w / 2) / h) - np.arctan((x - w / 2) / h)) / (math.pi * w)
    assert plane_resistance(w, h) == pytest.approx(float(np.trapezoid(j * j, x)), rel=1e-3)
    if w_over_h <= 0.05:
        assert plane_resistance(w, h) == pytest.approx(1 / (2 * math.pi * h), rel=0.01)
    if w_over_h >= 200:                       # the approach is slow, a (h/a)·ln(a/h) term: 96 % at w = 200 h
        assert plane_resistance(w, h) == pytest.approx(1 / w, rel=0.05)


def test_a_path_notes_an_opamp_on_it_without_a_model(tmp_path):
    """An op-amp by its pin names whose model is 'open' on a path's nets: the chain says it is left out."""
    from conftest import make
    from boardgen import opamp_path_board
    from groundtruth.analysis.route import path_chain
    from groundtruth.config.settings import NetSpec
    from groundtruth.components.models import ComponentModel
    spec = NetSpec("SIG_A", "U1.1", ["U2.1"], 20e6, 1e-9, through=["R2"])
    g = opamp_path_board(r_after="4k7", Gain="2")
    g.footprint("U7", "OPA376", "Package_TO_SOT_SMD:SOT-23-5", (25.0, 16.0), [
        {"number": 3, "at": (-1.5, 0.0), "net": "SIG_C", "pintype": "input", "pinfunction": "+"},
        {"number": 4, "at": (-0.5, 0.0), "net": "SIG_X", "pintype": "input", "pinfunction": "-"},
        {"number": 1, "at": (1.5, 0.0), "net": "SIG_X", "pintype": "output", "pinfunction": ""},
        {"number": 5, "at": (0.5, 0.0), "net": "GND", "pintype": "power_in", "pinfunction": "V+"}])
    board, sc, _ = make(tmp_path, g, "amp", nets=(spec,))
    sc.config.components["U7"].model = ComponentModel("open")
    c = path_chain(board, sc.config, spec)
    assert any(n.startswith("U7 looks like an op-amp") for n in c.notes), c.notes


def test_detection_runs_a_path_through_an_inverting_opamp_stage(tmp_path):
    """A multiple-feedback low-pass (R1 into node A, C2 to GND, R3 to the − input, R4 from A and C5 from the − input
    to the output; the + input on GND), op-amp recognised by its pin names: detection gives one path from the input
    side's end (U1.1) to the output side's (U2.1) from either net, through the − input (models.amplifier_pins: the
    + input is on ground). (Unrouted: the chain itself is checked on routed boards.)"""
    from conftest import make
    from boardgen import opamp_circuit_board
    from groundtruth.analysis.detect import suggest_net
    parts = [("R1", "590", "R", "SIG_IN", "A"), ("C2", "39n", "C", "A", "GND"), ("R3", "499", "R", "A", "N"),
             ("R4", "2k94", "R", "A", "OUT"), ("C5", "1n", "C", "N", "OUT")]
    amp = ("U3", {1: ("OUT", "OUT"), 2: ("V-", "GND"), 3: ("+", "GND"), 4: ("-", "N"), 5: ("V+", "+3V3")})
    board, sc, _ = make(tmp_path, opamp_circuit_board(parts, [amp]), "mfb", nets=())
    assert sc.config.model_for("U3").kind == "amplifier"
    for net in ("SIG_IN", "OUT"):
        d, why = suggest_net(board, sc.config, net)
        assert d is not None, why
        assert (d.spec.driver, d.spec.receivers) == ("U1.1", ["U2.1"]), (net, d.spec)
    from groundtruth.components.models import amplifier_pins
    assert [p.number for p in amplifier_pins(board.footprint("U3"), sc.config.model_for("U3"))] == ["4", "1"]


@pytest.mark.parametrize("quad", [
    "amp_in:2, amp_inv:1, amp_out:14, amp_in:4, amp_inv:5, amp_out:6, amp_in:9, amp_inv:8, amp_out:7",
    "amp_in:[2,4,9], amp_inv:[1,5,8], amp_out:[14,6,7]"], ids=["groups", "compact"])
def test_a_path_through_one_channel_of_a_quad_op_amp_stays_on_that_channel(tmp_path, quad):
    """A quad op-amp U5 with three followers, labelled one group per channel (the user's GT field, 2026-11-03), or
    in the compact form, lists by position:
    U5 is an amplifier with channels U5A, U5B, U5C; a path from U2 (IN_B) to U7 (OUT_B) runs through U5B alone, into
    OUT_B and never into channel A's or C's nets; Detect, from labels at its ends, finds the same path; the circuit
    solves the follower to a gain of 1. Before, only the last group (U5C) was read: a path through U5A or U5B
    stopped at U5."""
    from boardgen import quad_follower_board
    from conftest import make
    from groundtruth.adapters.file_source import loads_board
    from groundtruth.analysis.analog_net import opamp_channels
    from groundtruth.analysis.detect import detect_nets
    from groundtruth.analysis.simulate import simulate
    from groundtruth.components.models import amplifier_channels
    from groundtruth.config.settings import Config, NetSpec
    spec = NetSpec("IN_B", "U2.1", ["U7.1"], 1e6, 50e-9)
    board, sc, _ = make(tmp_path, quad_follower_board(quad), "quad", nets=(spec,), solve_points=2, max_solves=3)
    cfg = sc.config
    fp, m = board.footprint("U5"), cfg.model_for("U5")
    assert m.kind == "amplifier"
    assert [(a.net, b.net) for a, b in amplifier_channels(fp, m)] == [("IN_A", "OUT_A"), ("IN_B", "OUT_B"),
                                                                      ("IN_C", "OUT_C")]
    assert [(c.name, c.inp.number, c.inn.number, c.out.number) for c in opamp_channels(fp, m)] == [
        ("U5A", "2", "1", "14"), ("U5B", "4", "5", "6"), ("U5C", "9", "8", "7")]
    rr = simulate(board, cfg).routes[0]
    assert not rr.error, rr.error
    assert [e["kind"] for e in rr.path["elements"]].count("amp") == 1
    assert rr.signal_nets == ["OUT_B"]          # the field solve's stage: after U5B, on channel B's output
    # Detect from labels at the ends (the driver and the receiver), through U5B only
    g = quad_follower_board(quad)
    g.label("U2", "sig_drv:1")
    g.label("U7", "sig_rx:1")
    labelled = loads_board(g.text(), "quadl.kicad_pcb")
    found = [d.spec for d in detect_nets(labelled, Config(), 0) if d.spec.driver == "U2.1"]
    assert len(found) == 1 and found[0].receivers == ["U7.1"], [(s.name, s.receivers) for s in found]


def test_a_receiver_listed_twice_or_missing_does_not_break_the_chain(tmp_path):
    """A part with many pads of one number (a binding post's ring of pads) gave the receiver pin once per pad: the
    chain drew a leg for each (the user, of a LISN: "some weird loop happening"). Each pin is one leg now, also when
    a settings file lists it many times; a receiver no longer on the board (a stale one listed first) is a leg error,
    not the whole chain's."""
    from conftest import make
    from boardgen import opamp_path_board
    from groundtruth.analysis.route import path_chain
    from groundtruth.config.settings import NetSpec
    spec = NetSpec("SIG_A", "U1.1", ["U2.1"], 20e6, 1e-9, through=["R2"])
    board, sc, _ = make(tmp_path, opamp_path_board(r_after="4k7", Gain="2"), "amp", nets=(spec,))
    c = path_chain(board, sc.config, NetSpec("SIG_A", "U1.1", ["U9.1", "U2.1", "U2.1", "U2.1"], 20e6, 1e-9,
                                             through=["R2"]))
    assert not c.error and c.receivers == ["U9.1", "U2.1"] and not c.legs, (c.error, c.receivers, c.legs)
    assert [rx for rx, _ in c.leg_errors] == ["U9.1"]
    none = path_chain(board, sc.config, NetSpec("SIG_A", "U1.1", ["U9.1", "U8.1"], 20e6, 1e-9, through=["R2"]))
    assert none.receivers == ["U9.1", "U8.1"] and "U9.1" in none.error and "U8.1" in none.error


def test_a_damping_branch_is_drawn_on_to_ground_not_cut_at_its_own_node(tmp_path):
    """A branch part ending on a node of its own with one more part on it (C, then R to ground: a damping branch)
    is listed and drawn as the whole string, not cut off at the node's name."""
    from conftest import make
    from boardgen import opamp_path_board
    from groundtruth.analysis.route import path_chain
    from groundtruth.config.settings import NetSpec
    from groundtruth.report.schematics import Ink, draw_path
    spec = NetSpec("SIG_A", "U1.1", ["U2.1"], 20e6, 1e-9, through=["R2"])
    g = opamp_path_board(r_after="4k7", Gain="2")
    g.two_pin("C10", "8u", (90.0, 40.0), "SIG_A", "DAMP", kind="C")
    g.two_pin("R10", "5", (96.0, 40.0), "DAMP", "GND", kind="R")
    board, sc, _ = make(tmp_path, g, "damp", nets=(spec,))
    c = path_chain(board, sc.config, spec)
    assert not c.error, c.error
    assert any("C10 8u → DAMP → R10 5 → GND" in p for _, ps in c.branches for p in ps), c.branches
    part = next(cp for _, items in c.branch_parts for cp, _ in items if cp.ref == "C10")
    assert [q.ref for q in part.then] == ["R10"] and part.then[0].to_net == "GND"
    assert draw_path(c, Ink()) is not None


def test_a_string_back_onto_the_path_stays_cut_at_its_node(tmp_path):
    """An RC from a path net to a node and back to a path net: each part is a branch of its own, listed once (a
    string drawn from both ends was listed twice, each as a dead end)."""
    from conftest import make
    from boardgen import opamp_path_board
    from groundtruth.analysis.route import path_chain
    from groundtruth.config.settings import NetSpec
    spec = NetSpec("SIG_A", "U1.1", ["U2.1"], 20e6, 1e-9, through=["R2"])
    g = opamp_path_board(r_after="4k7", Gain="2")
    g.two_pin("C10", "1n", (90.0, 40.0), "SIG_A", "X", kind="C")
    g.two_pin("R10", "5", (96.0, 40.0), "X", "SIG_A", kind="R")
    board, sc, _ = make(tmp_path, g, "loop", nets=(spec,))
    c = path_chain(board, sc.config, spec)
    parts = [cp for _, items in c.branch_parts for cp, _ in items if cp.ref in ("C10", "R10")]
    assert sorted(p.ref for p in parts) == ["C10", "R10"] and all(not p.then for p in parts)


def test_each_receiver_can_have_a_load_of_its_own(tmp_path):
    """receiver_loads: a load per receiver pin over the path's Load R / Load C (a LISN's scope port at 50 Ω and its
    EUT port at a device's input capacitance in one path): read and written by the settings, in the path's circuit
    at that receiver only, and drawn there in its schematic."""
    from dataclasses import replace
    from conftest import make
    from boardgen import opamp_path_board
    from groundtruth.analysis.analog_net import analog_network
    from groundtruth.analysis.route import path_chain
    from groundtruth.config.settings import (NetSpec, SettingsFile, format_receiver_loads, net_problems,
                                             parse_receiver_loads)
    loads = parse_receiver_loads("U2.1: 50Ω, 0; U1.1: -, 10uF")
    assert loads == {"U2.1": (50.0, 0.0), "U1.1": (None, 1e7)}
    assert parse_receiver_loads(format_receiver_loads(loads)) == loads
    # a bulk capacitance with its F unit stays farads (1000 µF, not 0.001 pF); a bare µ prefix is a C, not a short
    assert parse_receiver_loads("U1.1: 14Ω, 1000uF")["U1.1"] == (14.0, 1e9)
    assert parse_receiver_loads("U1.1: {load_pf: 2mF}")["U1.1"] == (None, 2e9)
    assert parse_receiver_loads("U1.1: 10u")["U1.1"] == (None, 1e7)
    with pytest.raises(ValueError):
        parse_receiver_loads("U1.1: 50; U1.1: 75")
    # the settings file's form pasted into the field reads the same
    assert parse_receiver_loads("U2.1: {load_ohms: 50, load_pf: 0}, U1.1: {load_pf: 10uF}") == loads
    with pytest.raises(ValueError):
        parse_receiver_loads("U2.1 50")
    spec = NetSpec("SIG_A", "U1.1", ["U2.1"], 20e6, 1e-9, through=["R2"], load_pf=7.0,
                   receiver_loads={"U2.1": (50.0, 0.0)})
    assert spec.load_at("U2.1", 5.0) == (50.0, 0.0) and spec.load_at("U9.9", 5.0) == (None, 7.0)
    assert any("not one of the receivers" in p for p in net_problems(replace(spec, receiver_loads={"X.1": (1.0, None)})))
    board, sc, _ = make(tmp_path, opamp_path_board(r_after="4k7", Gain="2"), "rl", nets=(spec,))
    again = SettingsFile.load(sc.path).config.nets[0]
    assert again.receiver_loads == {"U2.1": (50.0, 0.0)}
    c = path_chain(board, sc.config, spec)
    assert [p.name for p in c.load] == ["R load"] and "receiver" in c.load[0].value
    # in the circuit: the receiver's own 50 Ω pulls its response down from the open one's
    from groundtruth.analysis.simulate import bode_paths
    gain = lambda s_: abs(bode_paths(board, replace(sc.config, nets=[s_]), ["SIG_A"], lambda *a: None)[0]  # noqa: E731
                          .responses[0].h[0])
    assert gain(spec) < 0.9 * gain(replace(spec, receiver_loads={}, load_pf=0.0))


def test_the_receivers_reflection_counts_its_capacitance_at_the_knee_frequency(monkeypatch):
    """line_properties: the receiver's end is R ∥ C at the edge's knee frequency 0.5/t_r [Johnson 1993], against
    the closed form Γ = (Z_L − Z0)/(Z_L + Z0): a pin's pF is an open end, a device's µF a short, 50 Ω on a 50 Ω
    line matched, and R ∥ C the complex value's size with its real part's sign."""
    import cmath
    from types import SimpleNamespace
    from groundtruth.analysis import simulate as S
    from groundtruth.config.settings import Config, NetSpec
    seg = {"lines": [{"z0": 50.0}], "z0s": [50.0], "from": "driver", "to": "receiver", "series_r": [], "mid_r": [],
           "end_r": [], "length_mm": 100.0, "eeff": 3.0, "t_d": 6e-10}
    monkeypatch.setattr(S, "line_segments", lambda res, edge, config: [seg])
    res = SimpleNamespace(receiver="U2.1")

    def gamma(r, c_pf, tr=1e-9):
        spec = NetSpec("N", "U1.1", ["U2.1"], 10e6, tr, receiver_loads={"U2.1": (r, c_pf)})
        return S.line_properties(res, spec, Config())["gamma_load"]

    w = 2 * math.pi * 0.5 / 1e-9
    assert gamma(None, 5.0) == pytest.approx(1.0)                 # 5 pF: τ 0.25 ns < 1 ns, charged: open, +1
    assert gamma(None, 1e7) == pytest.approx(-1.0, abs=1e-6)      # 10 µF: a short
    assert gamma(50.0, 0.0) == pytest.approx(0.0, abs=1e-12)      # matched
    assert gamma(100.0, 2.0) == pytest.approx(50 / 150)          # 2 pF charges within 1 ns: 100 Ω alone
    z = 1 / (1 / 100.0 + 1j * w * 1e-9)                           # 100 Ω ∥ 1 nF: τ 33 ns > 10 ns, counted
    g = (z - 50) / (z + 50)
    assert gamma(100.0, 1000.0) == pytest.approx(math.copysign(abs(g), g.real))
    assert cmath.isfinite(g)
