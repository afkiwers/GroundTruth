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
