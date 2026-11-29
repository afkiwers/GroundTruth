"""Audit round 12's items left open, closed on 2026-11-29 (docs/VALIDATION_AUDIT.md "Round 12"): a user limit with
CISPR bandwidths below 30 MHz, the node's charge current with an RC snubber on the ripple's ramp, and what the
radiated estimate is below 30 MHz (RE102's rod range)."""
import numpy as np
import pytest

from groundtruth.emi.radiation import (RBW_BANDS, RE102_LIMITS, RadiatedLimit, below_30mhz_note, rbw_bands,
                                       receiver_bandwidth, receiver_sum)


def test_cispr_bandwidths_below_30_mhz_are_cispr_16s():
    """CISPR 16-1-1's resolution bandwidths [CISPR 16-1-1]: band A (9-150 kHz) 200 Hz, band B (150 kHz-30 MHz)
    9 kHz, 30 MHz-1 GHz 120 kHz, above 1 GHz 1 MHz; a user limit with CISPR bandwidths takes this table."""
    bw = receiver_bandwidth([50e3, 1e6, 100e6, 2e9], RBW_BANDS)
    assert list(bw) == [200.0, 9e3, 120e3, 1e6]
    user = RadiatedLimit("a customer's curve", ((150e3, 60.0), (30e6, 40.0)), 3.0, "cispr")
    assert rbw_bands(user) is RBW_BANDS


def test_a_slow_pwms_harmonics_below_30_mhz_are_not_summed_in_a_120_khz_window():
    """A 20 kHz PWM's harmonics of equal size near 1 MHz: in CISPR's 9 kHz window each reading is its own harmonic
    (with 120 kHz, as before, seven summed: 20·log10(7) = 16.9 dB high)."""
    f = np.arange(40, 61) * 20e3                     # 0.8-1.2 MHz, every 20 kHz
    p = np.ones(len(f))
    k = len(f) // 2
    assert receiver_sum(f, p, RBW_BANDS)[k] == pytest.approx(1.0)
    old = receiver_sum(f, p, [(1e9, 120e3), (np.inf, 1e6)])[k]
    assert 20 * np.log10(old) == pytest.approx(20 * np.log10(7), abs=1e-9)


def test_the_nodes_charge_current_with_an_rc_snubber_goes_on_the_flat_pulse_only():
    """As test_P_2 (a sampled waveform, Fourier-transformed: the load pulse with the ripple's ramp on its top plus the
    current the switch node's flat trapezoid drives into C_oss and an RC snubber across it), with the snubber: every
    harmonic from 1 to 200 MHz equals pulse_harmonics × edge_charge_factor(snub, shape) within 0.3 dB of the
    strongest (48 V, 500 kHz, 5 ns edges, 600 pF, snubber 1 nF + 2 Ω, ΔI 4 A at 1 A)."""
    from groundtruth.analysis.power import edge_charge_factor, pulse_harmonics
    v, f_sw, tr, c, di, i_load, duty = 48.0, 500e3, 5e-9, 600e-12, 4.0, 1.0, 0.5
    c_s, r_s = 1e-9, 2.0
    m = 1 << 18
    t = (np.arange(m) + 0.5) / m / f_sw
    box = max(int(round(tr * f_sw * m)), 1)
    on = (t < duty / f_sw).astype(float)
    ramp = on * (i_load + di * ((t * f_sw) / duty - 0.5))
    kernel_f = np.fft.fft(np.concatenate([np.ones(box) / box, np.zeros(m - box)]))

    def edged(x):
        """x with each jump made a linear edge of tr (a box average, periodic)."""
        return np.real(np.fft.ifft(np.fft.fft(x) * kernel_f))
    i_pulse, v_node = edged(ramp), edged(on * v)
    # the node's current: C_oss·dv/dt and the snubber's, Y(f)·V(f) with Y = jωC + 1/(R + 1/(jωC_s))
    w = 2 * np.pi * np.fft.fftfreq(m, d=1.0 / (m * f_sw))
    w[0] = 1e-30
    y = 1j * w * c + 1.0 / (r_s + 1.0 / (1j * w * c_s))
    i_node = np.real(np.fft.ifft(np.fft.fft(v_node) * y))
    n = np.arange(2, 401)
    spec = 2 * np.abs(np.fft.rfft(i_pulse + i_node)[n]) / m
    got = (pulse_harmonics(n * f_sw, f_sw, i_load, duty, tr, ripple=di)
           * edge_charge_factor(n * f_sw, i_load, v, c, (c_s, r_s), (n, duty, di / i_load)))
    big = spec > 0.05 * spec.max()
    assert np.max(np.abs(20 * np.log10(got[big] / spec[big]))) < 0.3


def test_a_limit_below_30_mhz_says_what_the_estimate_is_there():
    """[A131] An RE102 curve from 10 kHz (helicopters) or 2 MHz gets the note (the loops' field only; the rod reads
    the vertical E field, mostly from electric sources the model leaves out); CISPR 32 (from 30 MHz) none."""
    note = below_30mhz_note(RE102_LIMITS["re102_helicopter"])
    assert "0.01 MHz" in note and "rod antenna" in note and "loops' share only" in note
    assert below_30mhz_note(RE102_LIMITS["re102_ground_army"]).startswith("RE102 ground")
    assert below_30mhz_note("B") == ""


def test_a_load_steps_json_keeps_its_kind_and_band():
    """The JSON report's step (transfer._plain_step) keeps what tells a PDN load step from a signal step: its kind,
    the rail's nominal voltage, the allowed deviation and the label; a signal step without them gains none."""
    from groundtruth.analysis.transfer import _plain_step
    t = np.linspace(0.0, 1e-6, 50)
    st = {"metrics": {"dip": -0.01}, "t": t, "y": -0.01 * (1 - np.exp(-t / 1e-7)), "kind": "load",
          "v_nom": 3.3, "max_dev": 0.05, "label": "U1"}
    out = _plain_step(st)
    assert (out["kind"], out["v_nom"], out["max_dev"], out["label"]) == ("load", 3.3, 0.05, "U1")
    plain = _plain_step({"metrics": {}, "t": t, "y": np.ones_like(t)})
    assert not {"kind", "v_nom", "max_dev", "label"} & set(plain)


def test_the_low_band_note_goes_with_harmonics_judged_below_30_mhz():
    """[A131] low_band_note: the note for a route or stage whose rows below 30 MHz are judged against the limit;
    none when its harmonics all lie above 30 MHz, or the rows below have no limit (CISPR 32)."""
    from groundtruth.emi.radiation import low_band_note
    lim = RE102_LIMITS["re102_ground_army"]
    low = [{"f": 20e6, "limit_dbuv": 24.0}, {"f": 60e6, "limit_dbuv": 24.0}]
    high = [{"f": 40e6, "limit_dbuv": 24.0}]
    assert low_band_note(low, lim).startswith("RE102 ground")
    assert low_band_note(high, lim) == ""
    assert low_band_note([{"f": 20e6, "limit_dbuv": None}], "B") == ""


def test_the_spectrum_draws_the_limit_from_the_standard_not_through_the_harmonics():
    """A route's limit line comes from emi.radiation.limits on a fine grid: CISPR 32 class B steps from 30 to 37
    dBµV/m at 230 MHz (between harmonics at 220 and 260 MHz, not a ramp), RE102-4 keeps its 20 dB/decade slope
    above 100 MHz; the legend says "limit" and the plot names the limit."""
    from types import SimpleNamespace
    from matplotlib.figure import Figure
    from groundtruth.report.plots import draw_spectrum
    rows = [{"f": f, "e_dbuv": 10.0, "limit_dbuv": 0.0} for f in (60e6, 220e6, 260e6, 900e6)]

    def line(spec, name):
        """The limit line drawn for `spec`: (f MHz, dB) and the texts on the axes."""
        rr = SimpleNamespace(kind="route", emissions=rows, net="N", limit_spec=spec, limit_name=name, band={})
        fig = Figure(figsize=(7.6, 2.15))
        draw_spectrum(fig, rr)
        ax = fig.axes[0]
        lim = next(l for l in ax.get_lines() if l.get_label() == "limit")
        return np.asarray(lim.get_xdata()), np.asarray(lim.get_ydata()), [t.get_text() for t in ax.texts]
    f, v, texts = line("B", "CISPR 32 class B")
    assert np.interp(229.0, f, v) == pytest.approx(30.0) and np.interp(231.0, f, v) == pytest.approx(37.0)
    assert "CISPR 32 class B" in texts
    f, v, _ = line(RE102_LIMITS["re102_ground_army"], "RE102")
    assert np.interp(80.0, f, v) == pytest.approx(24.0, abs=0.01)
    assert np.interp(1000.0, f, v) == pytest.approx(44.0, abs=0.3)      # 24 + 20 dB over the decade to 1 GHz


def test_the_limit_line_moves_with_a_distance_the_user_sets():
    """At analysis.distance_m = 3 m the rows' CISPR 32 class B limit is 30 + 20 log10(10/3) = 40.46 dBµV/m below
    1 GHz and stays 50 above (3 m is the standard's there): the line drawn moves the same way."""
    from types import SimpleNamespace
    from matplotlib.figure import Figure
    from groundtruth.report.plots import draw_spectrum
    rows = [{"f": f, "e_dbuv": 10.0, "limit_dbuv": v, "distance_m": 3.0}
            for f, v in ((60e6, 40.46), (500e6, 47.46), (1.5e9, 50.0))]
    rr = SimpleNamespace(kind="route", emissions=rows, net="N", limit_spec="B", limit_name="CISPR 32 class B", band={})
    fig = Figure(figsize=(7.6, 2.15))
    draw_spectrum(fig, rr)
    lim = next(l for l in fig.axes[0].get_lines() if l.get_label() == "limit")
    f, v = np.asarray(lim.get_xdata()), np.asarray(lim.get_ydata())
    assert np.interp(60.0, f, v) == pytest.approx(40.46, abs=0.01)
    assert np.interp(1500.0, f, v) == pytest.approx(50.0, abs=0.01)


def test_a_simulates_own_notes_reach_the_json_and_the_report(tmp_path):
    """SimulationResult.notes (DC bias, memory, all cores ...) reached no view or report: the JSON keeps them as
    run_notes, the HTML report shows each as a "Run note"."""
    import json
    from boardgen import microstrip_board
    from conftest import make
    from groundtruth.report.formats import to_json
    from groundtruth.report.html import render_html
    board, sc, path = make(tmp_path, microstrip_board(), "n")
    note = "Use all cores: 8 solver threads & more"
    assert json.loads(to_json(str(path), [], run_notes=[note]))["run_notes"] == [note]
    page = render_html(board, [], [], "simulation", str(sc.path), config=sc.config, run_notes=[note])
    assert "Run note: Use all cores: 8 solver threads &amp; more" in page
