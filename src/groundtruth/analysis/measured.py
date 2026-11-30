"""A power stage's scope captures against the model (the user, 2026-11-30, with captures of a buck's input: "Can we
improve our results based on this?").

A capture is a CSV of the voltage between two pins over time: the Keysight export (an `x-axis,2` / `second,Volt`
time section, optionally followed by the scope's FFT, `x-axis,F1` / `Hertz,dBV`) or two plain columns (time in s,
voltage in V). It is read here on the computer that draws, never on a compute server (as the measured efficiency).

What is taken from a capture (`analyse_capture`), and why it is guarded:

* the switching events: where the voltage leaves its median by more than EVENT_SIGMA robust standard deviations
  (σ from the median absolute deviation, so the events themselves don't widen it); their spacing gives the
  switching rate, and a rate well below the stage's f_sw is a controller skipping pulses or bursting at light load,
  which the model (continuous conduction) does not do;
* per event its peaks and its fastest 10-90 % transition between its largest excursions of opposite sign, with
  the scope's own rise time removed in quadrature, t = √(t_meas² − (0.35/BW)²) [Johnson 1993] (an edge within 10 %
  of the scope's own is reported as "at most"), and flagged when the record's sample spacing can't resolve it;
* a ring after the event: a damped sinusoid fitted from a little after the peak (its frequency, its decay and the
  Q = π·f·τ it gives [Ogata 2010]) and kept only when its amplitude clears RING_SNR noise standard deviations and the
  fit explains most of the window. The captures that started this showed rings at 40-80 MHz that came from the
  probe's ground lead and cable, not the board: a ring is only reported, never trusted, and a probe check (the tip
  on its own ground at the same spot) is the way to tell;
* the noise between events and the slow ripple (a moving average over 200 ns);
* narrow lines in the spectrum that are not the board's: multiples of 1/16 of the scope's ADC rate (its
  interleaving spurs), the FM broadcast band, and any line a baseline capture (the source alone, or the probe
  check) has too [A140].

What the model predicts at the same pins (`predict_event`): the stage's solves give the voltage between the input
connector's pins per A of hot-loop current (power.pin_transfer, complex, LISN at the pins); a rational fit of it
(transfer.vector_fit) times one edge of the loop current (a step of `i_edge` with a linear rise of `rise_time`,
its Laplace transform i·(1 − e^(−s·t_r))/(s²·t_r)), the hot loop's ringing (power.ringing_rational, when c_oss is
set) and the scope's first-order response 1/(1 + s/(2π·BW)), inverted numerically: the Laplace transform on a line
s = σ + jω, an inverse FFT, times e^(σt) (σ = 6/T keeps the wrap-around of the record's length T below e^(−6))
[Oppenheim 1997] [A140]. The same event analysis then reads the prediction, so measured and modelled figures are
taken the same way. `compare` lines the two up and works out the rise time (and the edge current) that make the
prediction match the capture.
"""
from __future__ import annotations

import csv
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import numpy as np

EVENT_SIGMA = 6.0            # an event: |v − median| above this many robust standard deviations
EVENT_GAP = 0.3e-6           # s: excursions closer than this are one event
MAJOR = 0.3                  # events this share of the largest one's peak-to-peak or more set the switching rate
COARSE_DT = 2e-9             # s: a record sampled coarser than this shows a fast event's peaks at random phases
EVENT_SPAN = 300e-9          # s: an event's window after its first excursion (shorter when the next one is nearer)
EDGE_WINDOW = (-10e-9, 30e-9)   # s around an event's first excursion: where its edge is looked for
SCOPE_RULE = 0.35            # 10-90 % rise time × bandwidth of a single-pole response [Johnson 1993]
RING_SNR = 3.0               # a ring is kept when its fitted amplitude is this many noise σ or more ...
RING_EXPLAINED = 0.5         # ... and the fit removes at least this share of the window's variance
RIPPLE_AVG = 200e-9          # s: the moving average the slow ripple is read through
LINE_DB = 15.0               # a narrow line stands this far (dB) above the spectrum's local median
FM_BAND = (87.5e6, 108e6)    # FM broadcast: picked up by the leads, not made by the board
PIN_GAP = 4.0                # solves of the pins' response further apart than this ratio end the band used
TAPER = 0.75                 # the prediction's band is tapered off from this share of the highest solve up to it
PREDICT_DT = 0.1e-9          # s, the prediction's time step
PREDICT_T = 4e-6             # s, the inverse FFT's record (the event's tail decays well within it)
RISE_SEARCH = (0.2e-9, 50e-9)   # s: the rise times tried when matching a captured edge
GOOD_FIT = 0.6               # a fit explaining this share of the capture's energy or more is taken as a match
FIT_SHIFT = 10e-9            # s: how far the model's event may move from the capture's event start in the fit
MISMATCH = 2.0               # measured / modelled beyond this factor (either way): flagged


# ------------------------------------------------------------------------------------------------ reading
@dataclass
class Capture:
    """A scope capture: t (s), v (V); the scope's own FFT when the file has one (Hz, dBV); a note on reading."""
    path: str
    t: np.ndarray
    v: np.ndarray
    fft_f: Optional[np.ndarray] = None
    fft_db: Optional[np.ndarray] = None
    note: str = ""

    @property
    def name(self) -> str:
        """The file's name."""
        return Path(self.path).name


def read_capture(path) -> Capture:
    """A capture from a CSV: Keysight's sections (each `x-axis,...` line starts one, the next line holds the units:
    `second,...` a time record, `Hertz,...` the scope's FFT) or plain rows of two numbers (time, voltage; header
    rows skipped). Rows with an empty or non-numeric value are skipped (a Keysight record ends with one). Raises
    ValueError when there is no time record."""
    path = Path(path)
    rows: dict[str, list] = {"time": [], "fft": []}
    section = "time"
    with open(path, newline="", encoding="utf-8-sig") as f:
        lines = list(csv.reader(f))
    k = 0
    while k < len(lines):
        line = [c.strip() for c in lines[k]]
        k += 1
        if not line or not line[0]:
            continue
        if line[0].lower() == "x-axis":            # a section header: the next line names its units
            units = [c.strip().lower() for c in lines[k]] if k < len(lines) else []
            k += 1
            section = "fft" if units and units[0].startswith("hertz") else "time"
            continue
        if len(line) < 2:
            continue
        try:
            a, b = float(line[0]), float(line[1])
        except ValueError:
            continue
        if math.isfinite(a) and math.isfinite(b):
            rows[section].append((a, b))
    if len(rows["time"]) < 16:
        raise ValueError(f"{path.name}: no time record (two columns: time in s, voltage in V)")
    tv = np.array(sorted(rows["time"]))
    cap = Capture(str(path), tv[:, 0], tv[:, 1])
    if len(rows["fft"]) >= 8:
        fd = np.array(sorted(rows["fft"]))
        cap.fft_f, cap.fft_db = fd[:, 0], fd[:, 1]
    cap.note = f"{path.name}: {len(tv)} points, {_si(tv[1, 0] - tv[0, 0], 's')} apart over {_si(tv[-1, 0] - tv[0, 0], 's')}"
    return cap


def _si(x: Optional[float], unit: str) -> str:
    """A value with an SI prefix (components.values.format_si, three significant digits)."""
    from ..components.values import format_si
    if x is None or not math.isfinite(x):
        return "–"
    return format_si(float(f"{x:.3g}"), unit)


# ------------------------------------------------------------------------------------------------ analysis
def robust_sigma(x: np.ndarray) -> float:
    """The standard deviation from the median absolute deviation (1.4826·MAD: σ for Gaussian noise), which a few
    large excursions don't move."""
    return float(1.4826 * np.median(np.abs(x - np.median(x)))) if len(x) else 0.0


def find_events(t: np.ndarray, x: np.ndarray, sigma: float) -> list[tuple[int, int]]:
    """(first index, last index) of each event: runs of samples beyond EVENT_SIGMA·σ, joined when closer than
    EVENT_GAP (a quarter of the record at most, for short records)."""
    thr = EVENT_SIGMA * max(sigma, 1e-12)
    hot = np.flatnonzero(np.abs(x) > thr)
    if not len(hot):
        return []
    gap = min(EVENT_GAP, (t[-1] - t[0]) / 4)
    out = [[hot[0], hot[0]]]
    for i in hot[1:]:
        if t[i] - t[out[-1][1]] > gap:
            out.append([i, i])
        else:
            out[-1][1] = i
    return [(int(a), int(b)) for a, b in out]


def edge_of(t: np.ndarray, x: np.ndarray, t0: float, scope_bw: Optional[float] = None) -> Optional[dict]:
    """The event's fastest swing: from its largest excursion of one sign to the largest of the other within
    EDGE_WINDOW of its start, the 10-90 % time between them (linear interpolation), the scope's rise time removed in
    quadrature [Johnson 1993]. {t_meas, t (corrected), at_limit (within 10 % of the scope's own: an upper bound),
    sampled (the sample spacing is more than a third of it: unresolved), lo, hi, t_lo, t_hi}."""
    m = (t >= t0 + EDGE_WINDOW[0]) & (t <= t0 + EDGE_WINDOW[1])
    if m.sum() < 3:
        return None
    tw, xw = t[m], x[m]
    i_lo, i_hi = int(np.argmin(xw)), int(np.argmax(xw))
    a, b = sorted((i_lo, i_hi))
    if b - a < 1:
        return None
    seg, ts = xw[a:b + 1], tw[a:b + 1]
    lo, hi = float(xw[i_lo]), float(xw[i_hi])
    rising = i_lo < i_hi
    y = seg if rising else seg[::-1]
    ty = ts if rising else ts[::-1]
    p10, p90 = lo + 0.1 * (hi - lo), lo + 0.9 * (hi - lo)

    def cross(level: float) -> float:
        """The first time the (rising) run reaches `level`, interpolated between samples."""
        k = int(np.argmax(y >= level))
        if k == 0:
            return float(ty[0])
        return float(ty[k - 1] + (level - y[k - 1]) * (ty[k] - ty[k - 1]) / (y[k] - y[k - 1]))
    t_meas = abs(cross(p90) - cross(p10))
    dt = float(np.median(np.diff(t)))
    t_scope = SCOPE_RULE / scope_bw if scope_bw else 0.0
    at_limit = bool(scope_bw) and t_meas <= 1.1 * t_scope
    t_true = math.sqrt(max(t_meas ** 2 - t_scope ** 2, 0.0)) if not at_limit else t_meas
    return {"t_meas": t_meas, "t": t_true, "at_limit": at_limit, "t_scope": t_scope,
            "sampled": dt > t_meas / 3, "lo": lo, "hi": hi, "t_lo": float(tw[i_lo]), "t_hi": float(tw[i_hi]),
            "rising": rising}


def fit_ring(t: np.ndarray, x: np.ndarray, t_from: float, t_to: float, noise: float) -> Optional[dict]:
    """A damped sinusoid A·e^(−(t−t_from)/τ)·cos(2πf(t−t_from) + φ) + c fitted to the window, its start frequency
    from the window's spectrum. {f, tau, q (π·f·τ [Ogata 2010]), a}, or None when it doesn't clear RING_SNR·noise or
    explain RING_EXPLAINED of the window's variance, or its frequency is outside what the window and the sampling
    can show."""
    from scipy.optimize import curve_fit
    m = (t >= t_from) & (t <= t_to)
    if m.sum() < 16:
        return None
    tt, xx = t[m] - t_from, x[m]
    dt = float(np.median(np.diff(tt)))
    span = float(tt[-1])
    w = np.hanning(len(xx))
    n = 1 << int(math.ceil(math.log2(len(xx) * 8)))
    spec = np.abs(np.fft.rfft((xx - xx.mean()) * w, n))
    fr = np.fft.rfftfreq(n, dt)
    ok = fr > 2.0 / span
    if not ok.any():
        return None
    f0 = float(fr[ok][np.argmax(spec[ok])])

    def model(t_, a, tau, f, ph, c):
        """The damped sinusoid."""
        return a * np.exp(-t_ / tau) * np.cos(2 * np.pi * f * t_ + ph) + c
    try:                       # bounded: a decaying ring (τ > 0) within what the sampling shows
        p, _ = curve_fit(model, tt, xx, p0=[float(np.max(np.abs(xx - xx.mean()))), span / 3, f0, 0.0,
                                             float(xx.mean())],
                         bounds=([-np.inf, dt, 0.5 / span, -np.inf, -np.inf], [np.inf, 100 * span, 0.5 / dt, np.inf,
                                                                                np.inf]), maxfev=20000)
    except (RuntimeError, ValueError):
        return None
    a, tau, f, ph, c = p
    var = float(np.var(xx))
    explained = 1.0 - float(np.var(xx - model(tt, *p))) / var if var > 0 else 0.0
    if not (tau > 0 and 2.0 / span < f < 0.4 / dt and abs(a) >= RING_SNR * noise and explained >= RING_EXPLAINED):
        return None
    return {"f": float(f), "tau": float(tau), "q": float(math.pi * f * tau), "a": float(abs(a)),
            "explained": explained}


def spectrum_of(cap: Capture) -> tuple[np.ndarray, np.ndarray]:
    """(f, dBV): the scope's own FFT when the file has one, else the record's (Hanning window, RMS per bin)."""
    if cap.fft_f is not None:
        return cap.fft_f, cap.fft_db
    x = cap.v - np.mean(cap.v)
    w = np.hanning(len(x))
    amp = np.abs(np.fft.rfft(x * w)) * 2 / w.sum() / math.sqrt(2)
    f = np.fft.rfftfreq(len(x), float(np.median(np.diff(cap.t))))
    return f[1:], 20 * np.log10(np.maximum(amp[1:], 1e-12))


def narrow_lines(f: np.ndarray, db: np.ndarray, top: int = 12) -> list[dict]:
    """Narrow lines: bins LINE_DB above the median of the 41 bins around them and above both neighbours (the
    strongest `top`, by height over the local median). [{f, dbv, over}]."""
    if len(f) < 41:
        return []
    from scipy.ndimage import median_filter
    base = median_filter(db, size=41, mode="nearest")
    over = db - base
    k = np.flatnonzero((over > LINE_DB) & (db >= np.roll(db, 1)) & (db >= np.roll(db, -1)))
    k = k[np.argsort(-over[k])][:top]
    return [{"f": float(f[i]), "dbv": float(db[i]), "over": float(over[i])} for i in sorted(k)]


def line_origin(f: float, adc_rate: Optional[float], baseline_lines: list, df: float) -> str:
    """Why a narrow line is not the board's, or "" [A140]: a multiple of 1/16 of the scope's ADC rate (its
    interleaving spurs), the FM broadcast band, or a line the baseline capture has within two bins."""
    if adc_rate:
        step = adc_rate / 16
        if abs(f / step - round(f / step)) * step <= max(2 * df, 1e-4 * f) and round(f / step) >= 1:
            return "the scope's ADC (interleaving spur)"
    if FM_BAND[0] <= f <= FM_BAND[1]:
        return "FM broadcast picked up by the leads"
    if any(abs(f - b["f"]) <= max(2 * df, 1e-3 * f) for b in baseline_lines):
        return "the baseline has it (the source or the probe)"
    return ""


def analyse_capture(cap: Capture, scope_bw: Optional[float] = None, adc_rate: Optional[float] = None,
                    baselines: tuple = ()) -> dict:
    """What a capture shows (see the module): {dt, span, dc, noise, ripple_pp, events: [{t0, pos, neg, pp, edge,
    ring}], rate, spacing, main (the largest event's index), window (its t, x relative to its start, for drawing),
    lines, notes}. baselines: other captures (the source alone, the probe check) whose lines are not the board's."""
    t, v = cap.t, cap.v
    dt = float(np.median(np.diff(t)))
    dc = float(np.median(v))
    x = v - dc
    sigma = robust_sigma(x)
    evs = find_events(t, x, sigma)
    quiet = np.ones(len(t), bool)
    for a, b in evs:                       # the events and a margin around them are not noise
        quiet &= ~((t >= t[a] - 20e-9) & (t <= t[b] + EVENT_SPAN))
    xq = x[quiet] if quiet.sum() > 16 else x
    noise = float(np.std(xq))
    out = {"file": cap.name, "dt": dt, "span": float(t[-1] - t[0]), "points": len(t), "dc": dc, "noise": noise,
           "sigma": sigma, "events": [], "notes": [cap.note]}
    k = max(1, int(round(RIPPLE_AVG / dt)))
    if quiet.sum() > 2 * k:
        out["ripple_pp"] = float(np.ptp(np.convolve(xq, np.ones(k) / k, "valid")))
    for n, (a, b) in enumerate(evs):
        t0 = float(t[a])
        t_end = min(t0 + EVENT_SPAN, float(t[evs[n + 1][0]]) - 20e-9 if n + 1 < len(evs) else float(t[-1]))
        m = (t >= t0 - 20e-9) & (t <= t_end)
        ev = {"t0": t0, "pos": float(x[m].max()), "neg": float(x[m].min())}
        ev["pp"] = ev["pos"] - ev["neg"]
        ev["edge"] = edge_of(t, x, t0, scope_bw)
        after = max(ev["edge"]["t_lo"], ev["edge"]["t_hi"]) if ev["edge"] else t0
        ev["ring"] = fit_ring(t, x, after + 3e-9, t_end, noise)
        out["events"].append(ev)
    if evs:
        main = int(np.argmax([e["pp"] for e in out["events"]]))
        out["main"] = main
        t0 = out["events"][main]["t0"]
        m = (t >= t0 - 30e-9) & (t <= t0 + EVENT_SPAN)
        out["window"] = (t[m] - t0, x[m])
    out["record"] = (t, x)
    # the switching rate from the events of the switching's own size: a noise burst just over the threshold
    # between two edges would halve the spacing
    major = [e for e in out["events"] if e["pp"] >= MAJOR * max((e["pp"] for e in out["events"]), default=0.0)]
    if len(major) >= 2:
        spacing = np.diff([e["t0"] for e in major])
        out["spacing"] = [float(s) for s in spacing]
        out["rate"] = float(1.0 / np.median(spacing))
    elif len(evs) == 1:
        out["notes"].append(f"one event in {_si(out['span'], 's')}: the switching rate is below "
                            f"{_si(1 / out['span'], 'Hz')}" if out["span"] > 0 else "one event")
    else:
        out["notes"].append(f"no switching event: nothing leaves the noise ({_si(sigma, 'V')}) by "
                            f"{EVENT_SIGMA:g}σ")
    f, db = spectrum_of(cap)
    df = float(np.median(np.diff(f))) if len(f) > 1 else 0.0
    base_lines = [ln for bl in baselines for ln in narrow_lines(*spectrum_of(bl))]
    lines = narrow_lines(f, db)
    for ln in lines:
        ln["origin"] = line_origin(ln["f"], adc_rate, base_lines, df)
    out["lines"], out["spectrum"] = lines, (f, db)
    out["coarse"] = dt > COARSE_DT
    if out["coarse"] and evs:
        out["notes"].append(f"the record's {_si(dt, 's')} sample spacing is too coarse for the events: their edges "
                            "and peak heights are not resolved (a sample lands anywhere on a ring). It shows the "
                            f"switching rate and the ripple; capture an edge at {_si(COARSE_DT, 's')} or finer "
                            "for its shape")
    elif any(e["edge"] and e["edge"]["sampled"] for e in out["events"]):
        out["notes"].append(f"the record's {_si(dt, 's')} sample spacing is too coarse for the edge: capture the "
                            "edge at a faster time base for its rise time")
    return out


# ------------------------------------------------------------------------------------------------ the model's side
def pin_band(pin_transfer: list) -> list:
    """The solves up to the first gap wider than PIN_GAP (a ratio of frequencies): beyond one the response between
    the solves is unknown, and a fit through it would invent it (the radiated band's solves jump from 100 MHz to
    ~1 GHz on a real board when no extra ones were asked for)."""
    pts = sorted(p for p in pin_transfer if p[0] > 0)
    for k in range(1, len(pts)):
        if pts[k][0] > PIN_GAP * pts[k - 1][0]:
            return pts[:k]
    return pts


def _pin_fit(pin_transfer: list):
    """A rational fit (transfer.vector_fit) of the pins' voltage per A of loop current, or None with too few
    solves."""
    from .transfer import vector_fit
    pts = pin_band(pin_transfer)
    if len(pts) < 6:
        return None
    f = np.array([p[0] for p in pts])
    h = np.array([complex(p[1], p[2]) for p in pts])
    try:
        return vector_fit(f, h, max_order=12)
    except (ValueError, np.linalg.LinAlgError):
        return None


def predict_event(pin_transfer: list, rise_time: float, i_edge: float, ringing: Optional[tuple] = None,
                  scope_bw: Optional[float] = None) -> Optional[dict]:
    """The voltage the model puts between the pins at one edge of the loop current (see the module): {t, v, fit
    (its RMS error), f_top (the highest solve: above it the fit extrapolates)}, or None without enough solves.
    ringing: (num, den) of the node current per pulse current (power.ringing_rational)."""
    from .transfer import _evaluate
    fit = _pin_fit(pin_transfer)
    if fit is None:
        return None
    n = int(round(PREDICT_T / PREDICT_DT))
    fk = np.fft.rfftfreq(n, PREDICT_DT)
    sigma = 6.0 / PREDICT_T
    s = sigma + 2j * np.pi * fk
    z = _evaluate(s, fit.poles, fit.c, fit.d, fit.e)
    # the fit is only known up to the highest solve: a raised-cosine taper from TAPER of it to nothing at it, so the
    # fit's poles near and beyond the band's top (fitted to few points there) can't ring in the prediction; the
    # scope's own bandwidth is usually below it
    f_top = max(p[0] for p in pin_band(pin_transfer))
    over = np.clip((fk - TAPER * f_top) / ((1.0 - TAPER) * f_top), 0.0, 1.0)
    z = z * 0.5 * (1.0 + np.cos(np.pi * over))
    tr = max(rise_time, PREDICT_DT)
    i_s = i_edge * (1.0 - np.exp(-s * tr)) / (s * s * tr)
    if ringing is not None:
        num, den = ringing
        i_s = i_s * np.polyval(num, s) / np.polyval(den, s)
    if scope_bw:
        i_s = i_s / (1.0 + s / (2 * np.pi * scope_bw))
    v = np.fft.irfft(z * i_s, n) / PREDICT_DT
    t = np.arange(n) * PREDICT_DT
    v = v * np.exp(sigma * t)
    keep = t <= EVENT_SPAN + 60e-9
    return {"t": t[keep], "v": v[keep], "fit_rms": float(fit.rms), "f_top": f_top}


def read_event(pred: dict, scope_bw: Optional[float] = None, noise: float = 0.0) -> dict:
    """The prediction read as a capture's event (edge_of, fit_ring): {pos, neg, pp, edge, ring, dc (where it
    settles)}. The edge's start is where it first leaves 2 % of its largest swing."""
    t, v = pred["t"], pred["v"]
    dc = float(v[-1])                  # where it settles (the edge's step); the event is read from before the edge
    x = v
    amp = float(np.max(np.abs(x))) if len(x) else 0.0
    k = int(np.argmax(np.abs(x) > 0.02 * amp)) if amp > 0 else 0
    t0 = float(t[k])
    ev = {"t0": t0, "pos": float(x.max()), "neg": float(x.min()), "dc": dc}
    ev["pp"] = ev["pos"] - ev["neg"]
    ev["edge"] = edge_of(t, x, t0, scope_bw)
    after = max(ev["edge"]["t_lo"], ev["edge"]["t_hi"]) if ev["edge"] else t0
    ev["ring"] = fit_ring(t, x, after + 3e-9, float(t[-1]), max(noise, 1e-3 * amp))
    return ev


def first_lobe_end(t: np.ndarray, x: np.ndarray, sigma: float) -> Optional[float]:
    """Where an event's first swing ends: from the first sample beyond EVENT_SIGMA·σ (at or after t = 0, the event's
    start) along its sign until the voltage crosses zero; None when it never does in the window."""
    thr = EVENT_SIGMA * max(sigma, 1e-12)
    k = np.flatnonzero((t >= -2e-9) & (np.abs(x) > thr))
    if not len(k):
        return None
    sign = np.sign(x[k[0]])
    after = np.flatnonzero((np.arange(len(x)) > k[0]) & (x * sign <= 0))
    return float(t[after[0]]) if len(after) else None


def fit_event(pin_transfer: list, t_m: np.ndarray, x_m: np.ndarray, i_edge: float, ringing=None,
              scope_bw: Optional[float] = None, t_end: Optional[float] = None) -> Optional[dict]:
    """The rise time and edge current with which the predicted event matches a captured one best: for each rise
    time of RISE_SEARCH (a log grid) the prediction is shifted in time to the capture (the cross-correlation's
    peak, either polarity: the capture may hold the other edge) and scaled by least squares (a = <m, p>/<p, p>:
    the response is linear in the current); the rise time with the smallest residual wins, refined by a parabola
    through its neighbours in log(t_r) [A140]. {rise, i_edge (scaled), scale, shift, explained (1 − residual /
    capture's energy), table [(rise, explained)]}, or None without a prediction. t_m, x_m: the capture's event
    window, its start at 0, the median removed; t_end: fit up to this time only (the first swing). The model's
    start is kept within FIT_SHIFT of the capture's event start (a shift anywhere would let a short window match
    any part of it)."""
    if len(t_m) < 8:
        return None
    dt = PREDICT_DT
    grid = np.arange(float(t_m[0]), float(t_m[-1] if t_end is None else min(t_end, t_m[-1])), dt)
    if len(grid) < 8:
        return None
    m = np.interp(grid, t_m, x_m)
    energy = float(np.dot(m, m))
    if energy <= 0:
        return None
    trs = np.geomspace(*RISE_SEARCH, 31)
    table = []
    best = None
    for tr in trs:
        p = predict_event(pin_transfer, float(tr), i_edge, ringing, scope_bw)
        if p is None:
            return None
        # the prediction on the capture's grid, then every shift at once by FFT cross-correlation
        pv = p["v"]                    # from its level before the edge, as the capture's median is
        pg = np.zeros(len(grid))
        k = min(len(pv), len(grid))
        pg[:k] = pv[:k]
        n = 1 << int(math.ceil(math.log2(2 * len(grid))))
        xc = np.fft.irfft(np.fft.rfft(m, n) * np.conj(np.fft.rfft(pg, n)), n)
        pp = float(np.dot(pg, pg))
        if pp <= 0:
            continue
        lag0 = int(round(-float(t_m[0]) / dt))           # the model's start on the capture's event start
        span = int(round(FIT_SHIFT / dt))
        lags = np.arange(lag0 - span, lag0 + span + 1) % n
        lag = int(lags[int(np.argmax(np.abs(xc[lags])))])
        a = float(xc[lag]) / pp
        resid = energy - a * a * pp            # |m − a·p|² at the best scale
        explained = 1.0 - max(resid, 0.0) / energy
        shift = (lag if lag < n // 2 else lag - n) * dt
        table.append((float(tr), explained))
        if best is None or explained > best["explained"]:
            best = {"rise": float(tr), "scale": a, "shift": shift, "explained": explained}
    if best is None:
        return None
    # a parabola through the best rise time and its neighbours in log(t_r) (when it is not at an end of the grid)
    k = [r for r, _ in table].index(best["rise"])
    if 0 < k < len(table) - 1:
        (x0, y0), (x1, y1), (x2, y2) = [(math.log(r), e) for r, e in table[k - 1:k + 2]]
        den = (x0 - x1) * (x0 - x2) * (x1 - x2)
        aa = (x2 * (y1 - y0) + x1 * (y0 - y2) + x0 * (y2 - y1)) / den if den else 0.0
        bb = (x2 * x2 * (y0 - y1) + x1 * x1 * (y2 - y0) + x0 * x0 * (y1 - y2)) / den if den else 0.0
        if aa < 0:
            best["rise"] = float(math.exp(min(max(-bb / (2 * aa), x0), x2)))
    best["i_edge"] = i_edge * abs(best["scale"])
    best["at_end"] = k in (0, len(table) - 1)
    best["table"] = table
    return best


# ------------------------------------------------------------------------------------------------ the view
@dataclass
class MeasuredView:
    """A stage's capture against the model, a Results view of its own (kind "measured"): the capture's analysis
    (`capture`), its baselines', the model's predicted event (`predicted`, read as a capture's), the rows measured
    vs modelled, the suggestions (with their arithmetic) and notes."""
    net: str
    file: str
    capture: dict = field(default_factory=dict)
    predicted: Optional[dict] = None
    rows: list = field(default_factory=list)          # [{what, measured, model, ratio, flag}]
    suggestions: list = field(default_factory=list)   # [text]
    notes: list = field(default_factory=list)
    error: str = ""
    kind: str = "measured"

    def label(self) -> str:
        """The view's name in the Results list."""
        return f"{self.net}  measured: {self.file}"


def capture_path(config, name: str) -> Optional[Path]:
    """A capture's file: relative to the board's groundtruth/ folder (or absolute)."""
    if not name:
        return None
    p = Path(name)
    if not p.is_absolute():
        from ..config.settings import PROJECT_DIR
        p = Path(getattr(config, "base_dir", "") or ".") / PROJECT_DIR / p
    return p


def _ratio(a: Optional[float], b: Optional[float]) -> Optional[float]:
    """a / b when both are positive."""
    return a / b if a and b and a > 0 and b > 0 else None


def compare(res, spec, entry, config=None) -> MeasuredView:
    """One capture of a stage against its result: read and analyse the capture (and its baseline and probe check),
    predict the event at the pins, line them up, work out the rise time and edge current that match."""
    view = MeasuredView(spec.name, Path(entry.file).name)
    try:
        cap = read_capture(capture_path(config, entry.file))
    except (OSError, ValueError) as e:
        view.error = f"{entry.file}: {e}"
        return view
    bases = []
    for what in ("baseline", "probe_check"):
        name = getattr(entry, what)
        if name:
            try:
                bases.append(read_capture(capture_path(config, name)))
            except (OSError, ValueError) as e:
                view.notes.append(f"{what} {name}: {e}")
    ana = analyse_capture(cap, entry.scope_bw, entry.adc_rate, tuple(bases))
    view.capture = ana
    view.notes += ana["notes"]
    if entry.probe_check:
        view.notes.append("probe check given: its lines are marked as not the board's")
    else:
        view.notes.append("no probe check: a ring may be the probe's own (its ground lead and cable resonate in the "
                          "tens of MHz); a capture with the tip on its own ground at the same spot tells")
    pins = list(entry.pins) or list(spec.input_connector)
    other_pins = bool(spec.input_connector) and bool(pins) and set(pins) != set(spec.input_connector)
    if other_pins:
        view.notes.append(f"pins {', '.join(pins)}: the model gives the voltage at the input connector "
                          f"({', '.join(spec.input_connector)}) only; no prediction")
    events = ana["events"]
    main = events[ana["main"]] if events else None
    rows = view.rows
    rate = ana.get("rate")
    rows.append({"what": "switching events", "measured": _si(rate, "Hz") if rate else
                 (f"1 in {_si(ana['span'], 's')}" if len(events) == 1 else "none"),
                 "model": _si(spec.f_sw, "Hz"), "ratio": _ratio(rate, spec.f_sw),
                 "flag": bool(rate) and rate < 0.5 * spec.f_sw})
    if (rate and rate < 0.5 * spec.f_sw) or (len(events) == 1 and ana["span"] > 3 / spec.f_sw):
        view.suggestions.append(
            f"the capture switches {'at ' + _si(rate, 'Hz') if rate else 'once in ' + _si(ana['span'], 's')}, far "
            f"below f_sw {_si(spec.f_sw, 'Hz')}: the controller skips pulses or bursts at the capture's load. The "
            "model runs continuously at the stage's load; compare edges and amplitudes, not the rate, or capture at "
            "the stage's load")
    i_edge = entry.load_a or getattr(res, "pulse_a", 0.0) or spec.pulse()[0]
    ringing = _ringing_of(res, spec)
    pred = None
    if not other_pins:
        if not getattr(res, "pin_transfer", None):
            view.notes.append("the model has no voltage at the input pins (no input connector, LISN or conducted "
                              "standard for this stage, or a result from before this was kept)")
        else:
            pred = predict_event(res.pin_transfer, spec.rise_time, i_edge, ringing, entry.scope_bw)
            if pred is None:
                view.notes.append("too few solves at the input pins for a prediction")
    if pred is not None:
        pe = read_event(pred, entry.scope_bw, ana["noise"])
        view.predicted = {"t": pred["t"], "v": pred["v"], "event": pe, "fit_rms": pred["fit_rms"],
                          "f_top": pred["f_top"], "i_edge": i_edge, "rise_time": spec.rise_time}
        if pred["f_top"] < 1.0 / (math.pi * spec.rise_time):
            view.notes.append(f"the pins' response is solved to {_si(pred['f_top'], 'Hz')} only, below the edge's "
                              f"corner 1/(π·t_r) = {_si(1 / (math.pi * spec.rise_time), 'Hz')}: the predicted edge is "
                              "slower than the model's own (run the stage again: a stage with captures is solved to "
                              f"{_si(1e9, 'Hz')})")
        if pred["fit_rms"] > 0.05:
            view.notes.append(f"the fit of the pins' response is coarse ({pred['fit_rms'] * 100:.0f} % RMS)")
        view.notes.append(f"predicted for one edge of {_si(i_edge, 'A')} rising in {_si(spec.rise_time, 's')}"
                          + (f", the scope's {_si(entry.scope_bw, 'Hz')} included" if entry.scope_bw else "")
                          + f"; solved up to {_si(pred['f_top'], 'Hz')}, beyond it the fit's extrapolation")
        if not entry.load_a:
            view.notes.append("no load_a: the edge current is the stage's pulse current; amplitudes compare only "
                              "when the capture was taken at that load")
    if main is not None and ana["coarse"]:
        main = None                       # its peaks and edge are sampled at random phases: not compared
    if main is not None:
        e_m = main["edge"]
        e_p = view.predicted["event"]["edge"] if view.predicted else None
        if e_m:
            bound = "≤ " if e_m["at_limit"] else ""
            rows.append({"what": "edge 10-90 % (as the scope shows it)", "measured": _si(e_m["t_meas"], "s"),
                         "model": _si(e_p["t_meas"], "s") if e_p else "–", "ratio": _ratio(e_m["t_meas"],
                         e_p["t_meas"] if e_p else None), "flag": False})
            rows.append({"what": "edge, the scope's own removed", "measured": bound + _si(e_m["t"], "s"),
                         "model": f"rise_time {_si(spec.rise_time, 's')}", "ratio": None, "flag": False})
        pp_p = view.predicted["event"]["pp"] if view.predicted else None
        rows.append({"what": "spike peak-to-peak", "measured": _si(main["pp"], "V"),
                     "model": _si(pp_p, "V") if pp_p else "–", "ratio": _ratio(main["pp"], pp_p), "flag": False})
        r_m, r_p = main["ring"], view.predicted["event"]["ring"] if view.predicted else None
        rows.append({"what": "ring after the edge",
                     "measured": f"{_si(r_m['f'], 'Hz')}, Q {r_m['q']:.0f}, {_si(r_m['a'], 'V')}" if r_m else "none",
                     "model": f"{_si(r_p['f'], 'Hz')}, Q {r_p['q']:.0f}" if r_p else "none", "ratio": None,
                     "flag": False})
        for r in rows:
            q = r["ratio"]
            if q is not None and r["what"] != "switching events":
                r["flag"] = q > MISMATCH or q < 1 / MISMATCH
        win = ana.get("window")
        if view.predicted and win is not None:
            _fit_suggestions(view, res, spec, entry, win, i_edge, ringing, e_m, ana["sigma"])
        if r_m and spec.c_oss is None and getattr(res, "loop_nh", None):
            l_h = res.loop_nh * 1e-9
            c = 1.0 / ((2 * math.pi * r_m["f"]) ** 2 * l_h)
            view.suggestions.append(
                f"if the {_si(r_m['f'], 'Hz')} ring is the hot loop's ({res.loop_nh:.3g} nH), the switch node holds "
                f"c_oss ≈ 1/((2πf)²L) = {_si(c, 'F')}; check with a probe check first (the probe's own loop rings "
                "too)")
    lines = [ln for ln in ana.get("lines", []) if ln["origin"]]
    if lines:
        view.notes.append("not the board's: " + "; ".join(f"{_si(ln['f'], 'Hz')} ({ln['origin']})" for ln in lines))
    return view


def _fit_suggestions(view: MeasuredView, res, spec, entry, win, i_edge: float, ringing, e_m, sigma: float):
    """The fits of the model's event to the capture (fit_event), the whole event and its first swing alone, as rows
    and suggestions: the rise time and edge current from whichever explains the capture (the whole event when it
    does; else its first swing, with what follows it named as what the model doesn't hold)."""
    rows = view.rows
    whole = fit_event(res.pin_transfer, win[0], win[1], i_edge, ringing, entry.scope_bw)
    t_end = first_lobe_end(win[0], win[1], sigma)
    lobe = (fit_event(res.pin_transfer, win[0], win[1], i_edge, ringing, entry.scope_bw, t_end)
            if t_end is not None else None)
    if whole is None:
        return
    rows.append({"what": "the event's shape explained", "measured": "–",
                 "model": f"{whole['explained'] * 100:.0f} % (best: rise {_si(whole['rise'], 's')})",
                 "ratio": None, "flag": whole["explained"] < GOOD_FIT})
    if lobe is not None:
        rows.append({"what": "its first swing explained", "measured": f"to {_si(t_end, 's')}",
                     "model": f"{lobe['explained'] * 100:.0f} % (best: rise {_si(lobe['rise'], 's')})",
                     "ratio": None, "flag": lobe["explained"] < GOOD_FIT})
    if whole["explained"] >= GOOD_FIT:
        use, part = whole, "the event"
    elif lobe is not None and lobe["explained"] >= GOOD_FIT:
        use, part = lobe, "its first swing"
    else:
        use, part = None, ""
    best = use or max((f for f in (whole, lobe) if f is not None), key=lambda f: f["explained"])
    view.predicted["fit"] = best
    # the model's event at the best rise time, scaled and shifted onto the capture (for drawing)
    pb = predict_event(res.pin_transfer, best["rise"], i_edge, ringing, entry.scope_bw)
    if pb is not None:
        view.predicted["best"] = (pb["t"] + win[0][0] + best["shift"], best["scale"] * pb["v"])
    if use is None:
        view.suggestions.append(
            f"no rise time makes the model's event look like the capture (at best {best['explained'] * 100:.0f} % "
            "explained): the capture holds something the model's pins don't show (the probe, a resonance of a part "
            "left out, another edge)")
        return
    if use["at_end"]:
        view.suggestions.append(
            f"the best match of {part} is at the end of the rise times tried ({_si(use['rise'], 's')}): it is outside "
            "what the model's pins can show (another edge, the probe, or a part of the input path left out)")
        return
    if not 0.8 < use["rise"] / spec.rise_time < 1.25:
        view.suggestions.append(
            f"rise_time {_si(spec.rise_time, 's')} → {_si(use['rise'], 's')}: the model's event between the pins then "
            f"has the shape of {part} ({use['explained'] * 100:.0f} % explained"
            + (", the scope included" if entry.scope_bw else "") + ")"
            + (" — the capture's edge is at the scope's limit: the real edge may be faster"
               if e_m and e_m["at_limit"] else ""))
    view.suggestions.append(
        f"with that edge the height matches at {_si(use['i_edge'], 'A')} of switched current "
        f"({'load_a' if entry.load_a else 'the stage pulse'} is {_si(i_edge, 'A')}): the current at the captured "
        "edge, if the model's input path is complete")
    if use is lobe:
        view.suggestions.append(
            f"what follows the first swing (the event explains {whole['explained'] * 100:.0f} %) is not in the model: "
            "a ring the probe makes (a probe check tells) or a resonance of a part the model leaves out")


def _ringing_of(res, spec) -> Optional[tuple]:
    """(num, den) of the hot loop's ringing (power.ringing_rational) when the stage has c_oss and a solved loop."""
    if not spec.c_oss or not getattr(res, "loop_nh", None):
        return None
    from .power import DEFAULT_R_DAMP, ringing_rational
    r = (res.ringing or {}).get("r_ohm") or (spec.r_damp if spec.r_damp is not None else DEFAULT_R_DAMP)
    snub = (spec.snubber_c, spec.snubber_r) if spec.snubber_c and spec.snubber_r else None
    return ringing_rational(res.loop_nh * 1e-9, r, spec.c_oss, snub)


def measured_views(res, config) -> list:
    """Every stage's captures against the model (one MeasuredView per capture), read from `config`'s board folder."""
    if config is None:
        return []
    out = []
    for cr in getattr(res, "converters", ()):
        if getattr(cr, "bridge", None) or getattr(cr, "error", ""):
            continue
        spec = next((c for c in config.converters if c.name == cr.net), None)
        for entry in (spec.measured if spec is not None else ()):
            out.append(compare(cr, spec, entry, config))
    return out


def view_text(v: MeasuredView) -> list[str]:
    """The comparison as text lines (console report, the Results tab's summary)."""
    if v.error:
        return [f"{v.net}: {v.error}"]
    c = v.capture
    out = [f"{v.net}: {v.file}: DC {c['dc']:.4g} V, noise {_si(c['noise'], 'V')} RMS"
           + (f", slow ripple {_si(c['ripple_pp'], 'V')} p-p" if c.get("ripple_pp") is not None else "")]
    w = max(len(r["what"]) for r in v.rows) if v.rows else 0
    for r in v.rows:
        mark = "  ← differs" if r["flag"] else ""
        out.append(f"  {r['what']:<{w}}  measured {r['measured']:<22} model {r['model']}{mark}")
    out += [f"  → {s}" for s in v.suggestions]
    return out
