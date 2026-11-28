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
