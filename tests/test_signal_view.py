"""A signal path's fuller Results view (the user: "running the signals sim the output is a bit thin"): the receiver's
answer to the driver's real edge [A132], the overshoot issue's advice [A133]."""
import math

import numpy as np
import pytest

from groundtruth.analysis.transfer import edge_response, step_metrics


def _rc_step(tau: float, n: int = 4000, span: float = 12.0) -> dict:
    """An RC low-pass's step response per volt, sampled to span·tau."""
    t = np.linspace(0.0, span * tau, n)
    y = 1.0 - np.exp(-t / tau)
    return {"t": t, "y": y, "metrics": step_metrics(t, y, 1.0)}


def test_the_ramp_response_of_an_rc_matches_its_closed_form():
    """[A132] An RC driven by a linear ramp of t_r: v(t) = (t − τ(1 − e^(−t/τ)))/t_r while it rises, and
    1 − (τ/t_r)(e^(−(t−t_r)/τ) − e^(−t/τ)) after; times the swing, on the low level."""
    tau, tr, swing, low = 2e-9, 1e-9, 3.3, 0.5
    e = edge_response(_rc_step(tau), tr, swing, low)
    t, v = e["t"], e["v"]
    rising = t <= tr
    want = np.where(rising, (t - tau * (1 - np.exp(-t / tau))) / tr,
                    1 - tau / tr * (np.exp(-(t - tr) / tau) - np.exp(-t / tau)))
    assert np.max(np.abs(v - (low + swing * want))) < 2e-3 * swing
    m = e["metrics"]
    assert m["v_final"] == pytest.approx(low + swing, rel=1e-4) and m["overshoot_pct"] == pytest.approx(0, abs=1e-6)
    assert m["t_r_in"] == pytest.approx(0.8 * tr)
    # an edge much slower than the RC: the receiver follows the driver (its 10-90 % rise is the driver's)
    slow = edge_response(_rc_step(tau), 100 * tau, 1.0)
    assert slow["metrics"]["rise"] == pytest.approx(0.8 * 100 * tau, rel=0.03)


def test_a_second_order_overshoot_falls_with_a_slower_edge():
    """An underdamped step (ζ = 0.1: 73 % overshoot to an ideal step) ramped over a fraction of its ringing period
    keeps most of it; ramped over a whole period it loses nearly all of it (the ramp averages the ringing out:
    73 % to about 6 %, the decay keeping it from cancelling exactly)."""
    zeta, fn = 0.1, 100e6
    wn, wd = 2 * math.pi * fn, 2 * math.pi * fn * math.sqrt(1 - zeta ** 2)
    t = np.linspace(0, 400e-9, 40000)
    y = 1 - np.exp(-zeta * wn * t) * (np.cos(wd * t) + zeta / math.sqrt(1 - zeta ** 2) * np.sin(wd * t))
    st = {"t": t, "y": y, "metrics": step_metrics(t, y, 1.0)}
    assert st["metrics"]["overshoot_pct"] == pytest.approx(100 * math.exp(-math.pi * zeta / math.sqrt(1 - zeta ** 2)),
                                                           rel=1e-3)
    fast = edge_response(st, 0.5e-9, 1.0)["metrics"]["overshoot_pct"]
    period = 2 * math.pi / wd
    slow = edge_response(st, period, 1.0)["metrics"]["overshoot_pct"]
    assert fast > 0.95 * st["metrics"]["overshoot_pct"] and slow < 10.0


def test_the_lumped_advice_damps_a_series_rlc_to_about_ten_percent():
    """[A133] A series RLC (L 1 µH, C 5.8 pF, R 58 Ω: ζ ≈ 0.07, 80 % overshoot): the resistance the advice names
    (R·0.6/ζ, ζ from the overshoot) gives the RLC ζ = 0.6, i.e. ~9.5 % overshoot."""
    L, C, R = 1e-6, 5.8e-12, 58.0
    zeta = R / 2 * math.sqrt(C / L)
    p = math.exp(-math.pi * zeta / math.sqrt(1 - zeta ** 2))
    zeta_read = -math.log(p) / math.sqrt(math.pi ** 2 + math.log(p) ** 2)
    assert zeta_read == pytest.approx(zeta, rel=1e-9)
    r_new = R * 0.6 / zeta_read
    assert r_new / 2 * math.sqrt(C / L) == pytest.approx(0.6, rel=1e-9)
    assert r_new == pytest.approx(2 * 0.6 * math.sqrt(L / C), rel=1e-9)


def test_a_long_line_rings_by_reflection_and_the_advice_says_so(tmp_path):
    """A 190 mm microstrip (Z0 ≈ 135 Ω, t_d ≈ 1.09 ns) from a 25 Ω driver with a 0.2 ns edge into 5 pF: the path's
    ladder of π sections gives the overshoot an independent lossless ladder simulation gives (89-90 %, 24 and 200
    sections), and the advice is the line's: Z0 − 25 Ω ≈ 110 Ω more at the driver [A133]."""
    from boardgen import microstrip_board
    from conftest import make
    from groundtruth.analysis.simulate import simulate
    from groundtruth.config.settings import NetSpec
    board, sc, _ = make(tmp_path, microstrip_board(size=(200.0, 20.0)), "ll",
                        nets=(NetSpec("SIG", "U1.1", ["U2.1"], 20e6, 0.2e-9),))
    res = simulate(board, sc.config)
    m = res.routes[0].edges[0]["metrics"]
    assert m["overshoot_pct"] == pytest.approx(89.5, abs=3.0)
    msg = next(i.message for i in res.issues if i.check == "signal_overshoot")
    assert "by reflection" in msg and "About 110 Ω more in series at the driver" in msg


def test_a_long_lines_properties_are_the_textbook_ones(tmp_path):
    """[A134] The 190 mm microstrip: one-way delay = length·√εeff/c, long for a 0.2 ns edge (t_d > t_r/6), Γ at a
    25 Ω driver = (25 − Z0)/(25 + Z0), +1 at a 5 pF receiver; the same net with a 10 ns edge is short."""
    from boardgen import microstrip_board
    from conftest import make
    from groundtruth.analysis.simulate import LIGHT_C, simulate
    from groundtruth.config.settings import NetSpec
    for t_r, long in ((0.2e-9, True), (10e-9, False)):
        (tmp_path / str(long)).mkdir()
        board, sc, _ = make(tmp_path / str(long), microstrip_board(size=(200.0, 20.0)), "ll",
                            nets=(NetSpec("SIG", "U1.1", ["U2.1"], 20e6, t_r),))
        ln = simulate(board, sc.config).routes[0].line
        assert ln["length_mm"] == pytest.approx(190.0, abs=1.0)
        assert ln["t_d"] == pytest.approx(ln["length_mm"] * 1e-3 * math.sqrt(ln["eeff"]) / LIGHT_C, rel=1e-6)
        assert ln["long"] is long
        z0 = ln["z0_min"]
        assert ln["gamma_source"] == pytest.approx((25 - z0) / (25 + z0)) and ln["gamma_load"] == pytest.approx(1.0)


def test_the_line_is_the_receivers_segment_with_its_series_r_and_termination():
    """[A134] The termination example's path: driver → R1 (33 Ω, 9.5 mm in) → L1 → C1 → R9 50 Ω to GND at the
    receiver. Two lines, split at L1 only (1 µH: ~2 kΩ at the 1 ns edge's knee, 350 MHz; C1's 100 nF is a short there,
    a coupling capacitor does not split a line); R1 is electrically at the driver for its 1 ns edge (54 ps of delay
    < t_r/10); the receiver's line starts behind L1 (no driver Γ) and R9 terminates it: Γ = (50 − Z0)/(50 + Z0)."""
    from pathlib import Path
    from groundtruth.adapters.file_source import load_board
    from groundtruth.analysis.simulate import line_segments, simulate
    from groundtruth.config.settings import SettingsFile
    root = Path(__file__).resolve().parents[1] / "examples" / "termination"
    res = simulate(load_board(str(root / "termination.kicad_pcb")),
                   SettingsFile.load(root / "groundtruth" / "termination.groundtruth.yaml").config)
    r = res.routes[0]
    cfg = SettingsFile.load(root / "groundtruth" / "termination.groundtruth.yaml").config
    segs = line_segments(r, 1e-9, cfg)
    assert [(x["from"], x["to"]) for x in segs] == [("driver", "L1"), ("L1", "receiver")]
    assert [e["ref"] for e in segs[0]["series_r"]] == ["R1"] and [e["ref"] for e in segs[-1]["end_r"]] == ["R9"]
    ln = r.line
    assert ln["from"] == "L1" and ln["gamma_source"] is None and ln["load_ohms"] == pytest.approx(50.0)
    z = ln["z0_max"]
    # the default 5 pF charges within the edge (τ = 5 pF·(50 Ω ∥ Z0) < t_r): the 50 Ω alone
    assert ln["load_f"] == 0.0 and ln["gamma_load"] == pytest.approx((50 - z) / (50 + z))


def test_the_moment_split_adds_up_and_finds_the_layer_change(tmp_path):
    """[A135] On a single-plane microstrip the pieces add up to the solver's moment (to rounding) and the loop is
    spread evenly (each of the 40 stretches near 2.5 %); at a layer change the stretch there carries more the farther
    its stitching via is (0.8 mm against 8 mm), and is named."""
    from boardgen import layer_change_board, microstrip_board
    from conftest import make
    from groundtruth.analysis.simulate import simulate
    board, sc, _ = make(tmp_path, microstrip_board(), "ms")
    sp = simulate(board, sc.config).routes[0].emission_split
    assert sp["check"] < 1e-9 and sum(sp["share"]) == pytest.approx(1.0)
    assert max(sp["share"]) < 2 / len(sp["share"]) and not sp["top"]
    at = {}
    for dist in (0.8, 8.0):
        (tmp_path / str(dist)).mkdir()
        board, sc, _ = make(tmp_path / str(dist), layer_change_board(dist), "lc")
        sp = simulate(board, sc.config).routes[0].emission_split
        e = np.asarray(sp["edges_mm"])
        at[dist] = sum(v for v, a, b in zip(sp["share"], e[:-1], e[1:]) if a < 16.0 and b > 14.0)
        assert sp["check"] < 0.05                     # screened planes' faces at their layer's height
    assert at[8.0] > at[0.8] + 0.05
    assert any("layer change F.Cu→B.Cu" in t["what"] for t in sp["top"])
    # a one-sided slot (the return can only go round its lower end) is found where the return leaves the route
    (tmp_path / "slot").mkdir()
    board, sc, _ = make(tmp_path / "slot", microstrip_board(slot=(19.5, 6, 20.5, 21)), "slot")
    top = simulate(board, sc.config).routes[0].emission_split["top"]
    assert top and "return leaves the route" in top[0]["what"] and top[0]["s0"] < 15.0 < top[0]["s1"]


def test_a_slower_edge_gains_six_db_above_its_corner():
    """[A135] Doubling the rise time: −20·log 2 = 6 dB at a harmonic above both corners (1/(π t_r) and 1/(2π t_r)),
    nothing below them."""
    from groundtruth.analysis.emission_split import edge_gain_db
    hi = edge_gain_db([{"f": 1e9, "margin_db": 3.0}], 1e-9)
    assert hi["gain_db"] == pytest.approx(20 * math.log10(2), abs=1e-9) and hi["worst_db"] == pytest.approx(3 + 6.0206)
    lo = edge_gain_db([{"f": 10e6, "margin_db": 3.0}], 1e-9)
    assert lo["gain_db"] == pytest.approx(0.0, abs=1e-9)


def test_the_return_under_the_route_finds_a_slot(tmp_path):
    """[A136] The return within ±2h of the route against the ideal spread's share there, (2/π)·atan 2: about 100 %
    over a whole plane; a slot cutting the plane under the route from one side, its end d from the trace: 0 % with the
    detour 5 mm away, flagged with it 3 mm (= 2h) away, not with it 2 mm away (1.3 h: within the return's own spread)."""
    from boardgen import microstrip_board
    from conftest import make
    from groundtruth.analysis.simulate import simulate

    def ru_of(name, g):
        """The return under the route of a generated board."""
        (tmp_path / name).mkdir()
        board, sc, _ = make(tmp_path / name, g, name)
        return simulate(board, sc.config).routes[0].return_under
    ru = ru_of("solid", microstrip_board())
    assert not ru["low"] and ru["share"] == pytest.approx(1.0, abs=0.08)
    assert ru["ideal"] == pytest.approx(2 / math.pi * math.atan(ru["half_mm"] / 1.51), rel=0.05)
    ru = ru_of("far", microstrip_board(slot=(19.5, 5.0, 20.5, 21)))
    assert ru["low"] and ru["share"] < 0.1 and 14.0 < ru["s_mm"] < 16.0
    assert ru_of("two_h", microstrip_board(slot=(19.5, 7.0, 20.5, 21)))["low"]
    assert not ru_of("near", microstrip_board(slot=(19.5, 8.0, 20.5, 21)))["low"]

def test_a_slot_under_the_lines_middle_does_not_set_its_z0(tmp_path):
    """[A137] A one-sided slot in the plane under the middle of the trace: the cut there reads the slot's Z0 (over
    200 ohm), the line is ~135 ohm along the rest; the median of three cuts reads the line, within 5 % of the plain
    board's."""
    from boardgen import microstrip_board
    from conftest import make
    from groundtruth.analysis.simulate import simulate
    z = {}
    for name, kw in (("plain", {}), ("slot", {"slot": (19.5, 5.0, 20.5, 21)})):
        (tmp_path / name).mkdir()
        board, sc, _ = make(tmp_path / name, microstrip_board(**kw), name)
        z[name] = simulate(board, sc.config).routes[0].z0
    assert z["slot"] == pytest.approx(z["plain"], rel=0.05)
