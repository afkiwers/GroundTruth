"""A power stage's scope captures against the model (the user, 2026-11-30, with captures of a buck's input: "Can we
improve our results based on this?").

A capture is a CSV of the voltage between two pins over time: the Keysight export (an `x-axis,2` / `second,Volt`
time section, optionally followed by the scope's FFT, `x-axis,F1` / `Hertz,dBV`) or plain columns (time, voltage),
commas or semicolons (then decimal commas too), the units from the header (second / ms / µs / ns, Volt / mV). It is
read here on the computer that draws, never on a compute server (as the measured efficiency).

What is taken from a capture (`analyse_capture`), and why it is guarded [A140]:

* the switching events: where the voltage leaves its median by more than EVENT_SIGMA robust standard deviations
  (σ from the median absolute deviation, so the events themselves don't widen it); their spacing gives the
  switching rate (events smaller than a baseline capture's own spikes are not counted), and a rate well below the
  stage's f_sw is a controller skipping pulses or bursting at light load, which the model (continuous conduction)
  does not do;
* per event its peaks and its first swing: from the baseline to the first excursion's extreme, its 10-90 % time
  (the scope's own rise time removed in quadrature, t = √(t_meas² − (0.35/BW)²) [Johnson 1993], approximate for a
  spike; a swing faster than an impulse through the scope, 0.22/BW, is a glitch or a sampling artefact, not an
  edge); a record sampled
  coarser than COARSE_DT shows the rate and ripple only; samples at the record's limits (clipped) are flagged;
* a ring after the event: a damped sinusoid fitted from after its largest excursion to where its envelope sinks into
  the noise (its frequency, decay and Q = π·f·τ [Ogata 2010]), kept when it clears RING_SNR noise σ and explains most
  of that window. Rings at 40-80 MHz in the captures that started this came from the probe's ground lead and cable:
  a ring is reported, never trusted, and a probe check (the tip on its own ground at the same spot) tells;
* the noise between events, the slow ripple (a moving average over 200 ns), narrow spectral lines that are not the
  board's: multiples of 1/16 of the scope's ADC rate (interleaving spurs), the FM band, a baseline's lines.

What the model predicts at the same pins (`predict_event`): the stage's solves give the voltage between the input
connector's pins per A of hot-loop current (power.pin_transfer, complex, LISN at the pins [A139]); a rational fit of
it (transfer.vector_fit) times the loop current's excitation, the hot loop's ringing (power.ringing_rational, with
c_oss) and the scope's response, inverted numerically on s = σ + jω (an inverse FFT times e^(σt), σ = 6/T keeping
the wrap-around below e^(−6)) [Oppenheim 1997]. The excitation is a step of `i_edge` rising in `t_r`,
i·(1 − e^(−s·t_r))/(s²·t_r) (continuous conduction: the edge switches the load current), or a pulse of width w, the
same times (1 − e^(−s·w)): at light load the inductor current starts from zero each cycle and the turn-on edge
switches only the switch node's charge, a short pulse. The scope is a Gaussian response, |H| = e^(−ln2·(f/BW)²/2):
−3 dB at BW, a 10-90 % rise of 0.34/BW, and far steeper than a single pole above it (a 200 MHz scope does not show
1 GHz), delayed as a real scope's is so that it starts after the edge. `fit_event` scans rise times and pulse widths (step included), shifting and scaling the prediction onto the
capture by least squares: the best one and the range that explains about as much, since a short swing through the
scope fixes the current's slope di/dt far better than the rise time and the current apart.
"""
from __future__ import annotations

import csv
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import numpy as np

EVENT_SIGMA = 6.0            # an event: |v − median| above this many robust standard deviations
EVENT_GAP = 0.3e-6           # s: excursions closer than this are one event
MAJOR = 0.3                  # events this share of the largest one's peak-to-peak or more set the switching rate
BASELINE_MARGIN = 1.2        # ... and larger than this times the baseline capture's largest event
COARSE_DT = 2e-9             # s: a record sampled coarser than this shows a fast event's peaks at random phases
EVENT_SPAN = 300e-9          # s: an event's window after its first excursion (shorter when the next one is nearer)
SCOPE_RULE = 0.35            # 10-90 % rise time × bandwidth of a scope [Johnson 1993]
IMPULSE_RULE = 0.2235       # 10-90 % of an impulse's leading edge through a Gaussian scope × its bandwidth:
                             # 1.687·σ_t with σ_t = √ln2/(2π·BW), the fastest swing the scope can show [Johnson 1993]
GLITCH = 0.9                 # a swing faster than this share of that is not an edge
RING_SNR = 3.0               # a ring is kept when its fitted amplitude is this many noise σ or more ...
RING_EXPLAINED = 0.5         # ... and the fit removes at least this share of its window's variance
RING_MIN = 30e-9             # s: the shortest ring window
RIPPLE_AVG = 200e-9          # s: the moving average the slow ripple is read through
CLIP_RUN = 3                 # this many samples at the record's very top or bottom: clipped
LINE_DB = 15.0               # a narrow line stands this far (dB) above the spectrum's local median
FM_BAND = (87.5e6, 108e6)    # FM broadcast: picked up by the leads, not made by the board
PIN_GAP = 4.0                # solves of the pins' response further apart than this ratio end the band used
TAPER = 0.75                 # the prediction's band is tapered off from this share of the highest solve up to it
PREDICT_DT = 0.1e-9          # s, the prediction's time step
PREDICT_T = 4e-6             # s, the inverse FFT's record (the event's tail decays well within it)
RISES = np.geomspace(0.3e-9, 30e-9, 17)             # s: the rise times the fit tries ...
WIDTHS = (None,) + tuple(np.geomspace(1e-9, 100e-9, 11))   # ... with a step (None) or a pulse of these widths
NEAR_BEST = 0.03             # fits within this share of the best one's explained energy count as as good
PULSE_BETTER = 0.03          # a pulse is taken over a step only when it explains this share more
GOOD_FIT = 0.6               # a fit explaining this share of the capture's energy or more is taken as a match
FIT_SHIFT = 10e-9            # s: how far the model's event may move from the capture's event start in the fit
MISMATCH = 2.0               # measured / modelled beyond this factor (either way): flagged
TIME_UNITS = {"ps": 1e-12, "ns": 1e-9, "us": 1e-6, "µs": 1e-6, "ms": 1e-3, "s": 1.0, "second": 1.0}
VOLT_UNITS = {"uv": 1e-6, "µv": 1e-6, "mv": 1e-3, "mvolt": 1e-3, "v": 1.0, "volt": 1.0, "kv": 1e3}


# ------------------------------------------------------------------------------------------------ reading
@dataclass
class Capture:
    """A scope capture: t (s), v (V); the scope's own FFT when the file has one (Hz, dBV); notes on reading."""
    path: str
    t: np.ndarray
    v: np.ndarray
    fft_f: Optional[np.ndarray] = None
    fft_db: Optional[np.ndarray] = None
    note: str = ""
    notes: list = field(default_factory=list)

    @property
    def name(self) -> str:
        """The file's name."""
        return Path(self.path).name


def _unit_scale(text: str, table: dict) -> Optional[float]:
    """The scale of a unit named in a header cell ("second", "mVolt", "time (us)"), None when none is named."""
    t = text.strip().lower()
    m = re.search(r"\(([^)]*)\)|\[([^]]*)\]", t)
    if m:
        t = (m.group(1) or m.group(2) or "").strip()
    t = t.replace(" ", "")
    return table.get(t) if t in table else None


def read_capture(path) -> Capture:
    """A capture from a CSV (see the module): Keysight's sections (each `x-axis,...` line starts one, the next line
    holds the units: `second,...` a time record, `Hertz,...` the scope's FFT) or plain rows (time, voltage; a header
    row's units are read, other header rows skipped). Commas or semicolons (then a decimal comma is read as a point);
    rows with an empty or non-numeric value skipped; repeated time stamps averaged; a record with several channels
    read from its first (a note says so). Raises ValueError when there is no time record."""
    path = Path(path)
    with open(path, newline="", encoding="utf-8-sig") as f:
        text = f.read()
    first = next((ln for ln in text.splitlines() if ln.strip()), "")
    delim = ";" if first.count(";") > first.count(",") else ","
    lines = list(csv.reader(text.splitlines(), delimiter=delim))
    rows: dict[str, list] = {"time": [], "fft": []}
    section, t_scale, v_scale, channels = "time", 1.0, 1.0, 1
    notes = []
    k = 0
    while k < len(lines):
        line = [c.strip() for c in lines[k]]
        k += 1
        if not line or not line[0]:
            continue
        if line[0].lower() == "x-axis":            # a section header: the next line names its units
            units = [c.strip() for c in lines[k]] if k < len(lines) else []
            k += 1
            section = "fft" if units and units[0].lower().startswith("hertz") else "time"
            if section == "time":
                channels = max(len([c for c in line[1:] if c]), 1)
                t_scale = _unit_scale(units[0], TIME_UNITS) or 1.0 if units else 1.0
                v_scale = _unit_scale(units[1], VOLT_UNITS) or 1.0 if len(units) > 1 else 1.0
            continue
        if len(line) < 2:
            continue
        cells = [c.replace(",", ".") for c in line] if delim == ";" else line
        try:
            a, b = float(cells[0]), float(cells[1])
        except ValueError:
            # a plain file's header row: its units, when it names them
            if section == "time" and not rows["time"]:
                t_scale = _unit_scale(line[0], TIME_UNITS) or t_scale
                v_scale = _unit_scale(line[1], VOLT_UNITS) or v_scale
                channels = max(channels, len(line) - 1)
            continue
        if math.isfinite(a) and math.isfinite(b):
            rows[section].append((a * (t_scale if section == "time" else 1.0),
                                  b * (v_scale if section == "time" else 1.0)))
    if len(rows["time"]) < 16:
        raise ValueError(f"{path.name}: no time record: rows of time and voltage (s and V, or the units its header "
                         "names), separated by commas or semicolons")
    tv = np.array(sorted(rows["time"]))
    t_u, inv, counts = np.unique(tv[:, 0], return_inverse=True, return_counts=True)
    if len(t_u) < len(tv):                         # repeated time stamps (a coarse time column): averaged
        notes.append(f"{len(tv) - len(t_u)} repeated time stamp(s) averaged")
        v_u = np.bincount(inv, weights=tv[:, 1]) / counts
        tv = np.column_stack([t_u, v_u])
    if len(tv) < 16:
        raise ValueError(f"{path.name}: fewer than 16 distinct times")
    if channels > 1:
        notes.append(f"{channels} channels in the file: the first read")
    if v_scale != 1.0 or t_scale != 1.0:
        notes.append("units from the header: time × %g, voltage × %g" % (t_scale, v_scale))
    cap = Capture(str(path), tv[:, 0], tv[:, 1], notes=notes)
    if len(rows["fft"]) >= 8:
        fd = np.array(sorted(rows["fft"]))
        cap.fft_f, cap.fft_db = fd[:, 0], fd[:, 1]
    cap.note = (f"{path.name}: {len(tv)} points, {_si(sample_dt(cap.t), 's')} apart over "
                f"{_si(tv[-1, 0] - tv[0, 0], 's')}")
    return cap


def sample_dt(t: np.ndarray) -> float:
    """The record's sample spacing: the median of its positive steps."""
    d = np.diff(t)
    d = d[d > 0]
    return float(np.median(d)) if len(d) else 1.0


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


def first_lobe(t: np.ndarray, x: np.ndarray, t0: float, thr: float) -> Optional[tuple[int, int, int]]:
    """(start, extreme, end) indices of an event's first swing: from its first sample beyond `thr` at or after t0
    (less 2 ns) along that sign to where the voltage crosses zero; the extreme is the swing's largest sample.
    None when no sample clears thr."""
    k = np.flatnonzero((t >= t0 - 2e-9) & (np.abs(x) > thr))
    if not len(k):
        return None
    k0 = int(k[0])
    sign = np.sign(x[k0])
    after = np.flatnonzero((np.arange(len(x)) > k0) & (x * sign <= 0))
    end = int(after[0]) if len(after) else len(x) - 1
    before = np.flatnonzero((np.arange(len(x)) < k0) & (x * sign <= 0))
    start = int(before[-1]) if len(before) else 0
    ext = start + int(np.argmax(x[start:end + 1] * sign))
    return start, ext, end


def swing_of(t: np.ndarray, x: np.ndarray, t0: float, thr: float, scope_bw: Optional[float] = None
             ) -> Optional[dict]:
    """An event's first swing (see the module): from its start (where it last sat at the baseline) to the extreme of
    its first excursion, the 10-90 % time (interpolated) and that time with the scope's own removed in quadrature
    [Johnson 1993]. {t_meas, t, peak (signed), t_peak, end (where it crosses back), t_scope, at_limit (within 10 % of
    the scope's own: an upper bound), glitch (faster than GLITCH × an impulse through the scope, IMPULSE_RULE/BW:
    faster than anything the scope can show; or a single sample above
    half its height: not an edge), sampled (the spacing over a third of it)}; None without a swing."""
    lobe = first_lobe(t, x, t0, thr)
    if lobe is None:
        return None
    start, ext, end = lobe
    peak = float(x[ext])
    y = np.abs(x[start:ext + 1])
    ty = t[start:ext + 1]
    a = abs(peak)

    def cross(level: float) -> float:
        """The last time before the extreme the swing is below `level`, interpolated to where it reaches it."""
        k = np.flatnonzero(y < level)
        if not len(k):
            return float(ty[0])
        k = int(k[-1])
        if k + 1 >= len(y):
            return float(ty[-1])
        return float(ty[k] + (level - y[k]) * (ty[k + 1] - ty[k]) / (y[k + 1] - y[k]))
    t_meas = max(cross(0.9 * a) - cross(0.1 * a), 0.0)
    dt = sample_dt(t)
    t_scope = SCOPE_RULE / scope_bw if scope_bw else 0.0
    wide = int(np.sum(np.abs(x[start:end + 1]) > 0.5 * a))
    # a spike never reaches a plateau, so it rises faster than the scope's step rise; an impulse is the limit
    glitch = wide < 2 or (bool(scope_bw) and t_meas < GLITCH * IMPULSE_RULE / scope_bw)
    at_limit = bool(scope_bw) and not glitch and t_meas <= 1.1 * t_scope
    t_true = math.sqrt(max(t_meas ** 2 - t_scope ** 2, 0.0)) if not at_limit else t_meas
    return {"t_meas": t_meas, "t": t_true, "peak": peak, "t_peak": float(t[ext]), "end": float(t[end]),
            "t_scope": t_scope, "at_limit": at_limit, "glitch": glitch, "sampled": dt > t_meas / 3}


def ring_window_end(t: np.ndarray, x: np.ndarray, t_from: float, t_to: float, noise: float) -> float:
    """Where a ring after t_from sinks into the noise: the first time its envelope (the largest |x| over the next
    15 ns) stays under RING_SNR·noise, at least RING_MIN after t_from, at most t_to."""
    m = (t >= t_from) & (t <= t_to)
    tt, ax = t[m], np.abs(x[m])
    if len(tt) < 4:
        return t_to
    span = max(1, int(round(15e-9 / sample_dt(t))))
    env = np.array([ax[i:i + span].max() for i in range(len(ax))])
    quiet = np.flatnonzero((env < RING_SNR * noise) & (tt >= t_from + RING_MIN))
    return float(tt[quiet[0]]) if len(quiet) else t_to


def fit_ring(t: np.ndarray, x: np.ndarray, t_from: float, t_to: float, noise: float) -> Optional[dict]:
    """A damped sinusoid A·e^(−(t−t_from)/τ)·cos(2πf(t−t_from) + φ) + c fitted from t_from to where the ring sinks
    into the noise (ring_window_end), its start frequency from that window's spectrum. {f, tau, q (π·f·τ
    [Ogata 2010]), a, explained, t_from, t_to}, or None when it doesn't clear RING_SNR·noise or explain RING_EXPLAINED
    of the window's variance, or its frequency is outside what the window and the sampling can show."""
    from scipy.optimize import curve_fit
    t_to = ring_window_end(t, x, t_from, t_to, noise)
    m = (t >= t_from) & (t <= t_to)
    if m.sum() < 16:
        return None
    tt, xx = t[m] - t_from, x[m]
    dt = sample_dt(tt)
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
    # the start: at f0 and a few decays the ring is linear in its cosine and sine parts and the offset, so their least
    # squares give its amplitude and phase (a start at phase 0 can settle in a minimum of a fraction of the ring)
    best0 = None
    for tau0 in (span / 6, span / 3, span):
        env = np.exp(-tt / tau0)
        basis = np.column_stack([env * np.cos(2 * np.pi * f0 * tt), env * np.sin(2 * np.pi * f0 * tt),
                                 np.ones(len(tt))])
        coef, *_ = np.linalg.lstsq(basis, xx, rcond=None)
        err = float(np.sum((basis @ coef - xx) ** 2))
        if best0 is None or err < best0[0]:
            best0 = (err, tau0, coef)
    _, tau0, (ca, cb, c0) = best0
    try:                       # bounded: a decaying ring (τ > 0) within what the sampling shows
        p, _ = curve_fit(model, tt, xx, p0=[float(math.hypot(ca, cb)), tau0, f0, float(math.atan2(-cb, ca)),
                                             float(c0)],
                         bounds=([-np.inf, dt, 0.5 / span, -np.inf, -np.inf],
                                 [np.inf, 100 * span, 0.5 / dt, np.inf, np.inf]), maxfev=20000)
    except (RuntimeError, ValueError):
        return None
    a, tau, f, ph, c = p
    var = float(np.var(xx))
    explained = 1.0 - float(np.var(xx - model(tt, *p))) / var if var > 0 else 0.0
    if not (tau > 0 and 2.0 / span < f < 0.4 / dt and abs(a) >= RING_SNR * noise and explained >= RING_EXPLAINED):
        return None
    return {"f": float(f), "tau": float(tau), "q": float(math.pi * f * tau), "a": float(abs(a)),
            "explained": explained, "t_from": t_from, "t_to": t_to}


def spectrum_of(cap: Capture) -> tuple[np.ndarray, np.ndarray]:
    """(f, dBV): the scope's own FFT when the file has one, else the record's (Hanning window, RMS per bin)."""
    if cap.fft_f is not None:
        return cap.fft_f, cap.fft_db
    x = cap.v - np.mean(cap.v)
    w = np.hanning(len(x))
    amp = np.abs(np.fft.rfft(x * w)) * 2 / w.sum() / math.sqrt(2)
    f = np.fft.rfftfreq(len(x), sample_dt(cap.t))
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


def largest_event(cap: Capture) -> float:
    """The largest event's peak-to-peak in a capture (0 without one): what a baseline's own spikes reach."""
    x = cap.v - np.median(cap.v)
    evs = find_events(cap.t, x, robust_sigma(x))
    return max((float(np.ptp(x[a:b + 1])) for a, b in evs), default=0.0)


def analyse_capture(cap: Capture, scope_bw: Optional[float] = None, adc_rate: Optional[float] = None,
                    baselines: tuple = ()) -> dict:
    """What a capture shows (see the module): {dt, span, dc, noise, ripple_pp, events: [{t0, pos, neg, pp, swing,
    ring, clipped}], rate, spacing, main (the largest event's index), window (its t, x from its start), record, lines,
    clipped, coarse, notes}. baselines: other captures (the source alone, the probe check) whose lines and spikes are
    not the board's."""
    t, v = cap.t, cap.v
    dt = sample_dt(t)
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
           "sigma": sigma, "events": [], "notes": [cap.note] + list(cap.notes), "record": (t, x)}
    k = max(1, int(round(RIPPLE_AVG / dt)))
    if quiet.sum() > 2 * k:
        out["ripple_pp"] = float(np.ptp(np.convolve(xq, np.ones(k) / k, "valid")))
    # samples at the record's very top or bottom: the scope's screen cut the waveform there
    # (a run of CLIP_RUN consecutive samples pinned at the record's top or bottom, standing well clear of the noise:
    # an 8-bit scope repeats codes everywhere, so single repeated extremes are not clipping)
    clip_idx = np.array([], int)
    if np.ptp(v) > 2 * EVENT_SIGMA * max(sigma, 1e-12):
        for lim in (float(v.max()), float(v.min())):
            pinned = np.flatnonzero(v == lim)
            runs = np.split(pinned, np.flatnonzero(np.diff(pinned) > 1) + 1)
            clip_idx = np.concatenate([clip_idx] + [r for r in runs if len(r) >= CLIP_RUN])
    out["clipped"] = len(clip_idx) > 0
    if out["clipped"]:
        out["notes"].append(f"{len(clip_idx)} samples at the record's very top or bottom: the waveform may be clipped "
                            "there (peaks cut: a larger volts per division shows them)")
    thr = EVENT_SIGMA * max(sigma, 1e-12)
    for n, (a, b) in enumerate(evs):
        t0 = float(t[a])
        t_end = min(t0 + EVENT_SPAN, float(t[evs[n + 1][0]]) - 20e-9 if n + 1 < len(evs) else float(t[-1]))
        m = (t >= t0 - 20e-9) & (t <= t_end)
        ev = {"t0": t0, "pos": float(x[m].max()), "neg": float(x[m].min()),
              "clipped": bool(np.any(np.isin(np.flatnonzero(m), clip_idx)))}
        ev["pp"] = ev["pos"] - ev["neg"]
        ev["swing"] = swing_of(t, x, t0, thr, scope_bw)
        if ev["clipped"] and ev["swing"]:
            ev["swing"]["glitch"] = False          # a cut-off real edge, not a sampling artefact: its height a bound
        k_big = np.flatnonzero(m)[int(np.argmax(np.abs(x[m])))]
        ev["ring"] = fit_ring(t, x, float(t[k_big]) + 3e-9, t_end, noise) if dt <= COARSE_DT else None
        out["events"].append(ev)
    if evs:
        main = int(np.argmax([e["pp"] for e in out["events"]]))
        out["main"] = main
        t0 = out["events"][main]["t0"]
        m = (t >= t0 - 30e-9) & (t <= t0 + EVENT_SPAN)
        out["window"] = (t[m] - t0, x[m])
    # the switching rate from the events of the switching's own size: a noise burst just over the threshold between
    # two edges would halve the spacing, and the source's own spikes (a baseline's) are not the board's
    floor = BASELINE_MARGIN * max((largest_event(b) for b in baselines), default=0.0)
    biggest = max((e["pp"] for e in out["events"]), default=0.0)
    major = [e for e in out["events"] if e["pp"] >= max(MAJOR * biggest, floor)]
    if floor and len(major) < len(out["events"]):
        out["notes"].append(f"{len(out['events']) - len(major)} event(s) no larger than the baseline's own spikes "
                            f"({_si(floor / BASELINE_MARGIN, 'V')}) or a small share of the largest: not counted "
                            "for the rate")
    if len(major) >= 2:
        spacing = np.diff([e["t0"] for e in major])
        out["spacing"] = [float(s) for s in spacing]
        out["rate"] = float(1.0 / np.median(spacing))
        if len(spacing) >= 3 and spacing.max() > 3 * np.median(spacing):
            # bursts: pulses at f_sw in groups, long gaps between them (light load)
            out["burst_gap"] = float(spacing.max())
            out["notes"].append(f"the events come in bursts: {_si(1 / np.median(spacing), 'Hz')} within a burst, "
                                f"gaps of up to {_si(spacing.max(), 's')} between them")
    elif len(evs) == 1:
        out["notes"].append(f"one event in {_si(out['span'], 's')}: the switching rate is below "
                            f"{_si(1 / out['span'], 'Hz')}" if out["span"] > 0 else "one event")
    elif not evs:
        out["notes"].append(f"no switching event: nothing leaves the noise ({_si(sigma, 'V')}) by "
                            f"{EVENT_SIGMA:g}σ")
    f, db = spectrum_of(cap)
    df = float(np.median(np.diff(f))) if len(f) > 1 else 0.0
    base_lines = [ln for bl in baselines for ln in narrow_lines(*spectrum_of(bl))]
    lines = narrow_lines(f, db)
    for ln in lines:
        ln["origin"] = line_origin(ln["f"], adc_rate, base_lines, df)
    out["lines"], out["spectrum"] = lines, (f, db)
    out["coarse"] = dt > COARSE_DT * 1.01             # a 2 ns record is not coarse (float rounding)
    # a level step (a load step, a sag): the first and last tenth of the record sit at different levels
    tenth = max(len(x) // 10, 1)
    out["level_step"] = abs(float(np.median(x[:tenth]) - np.median(x[-tenth:]))) > 4 * EVENT_SIGMA * max(sigma, 1e-12)
    if out["level_step"]:
        out["notes"].append("the level differs between the record's start and end (a load step or a sag): the noise and "
                            "the events are read around one median, so a step shows as an event and widens the noise")
    if out["coarse"] and evs:
        out["notes"].append(f"the record's {_si(dt, 's')} sample spacing is too coarse for the events: their swings "
                            "and peak heights are not resolved (a sample lands anywhere on a ring). It shows the "
                            f"switching rate and the ripple; capture an edge at {_si(COARSE_DT, 's')} or finer "
                            "for its shape")
    elif not out["level_step"] and any(e["swing"] and e["swing"]["glitch"] and not e["clipped"]
                                       for e in out["events"]):
        out["notes"].append("an event faster than the scope can show, or a sample or two high: a glitch or a "
                            "sampling artefact, not an edge (no swing time read)")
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


class PinResponse:
    """The pins' response on the inverse FFT's grid, made once and driven by any excitation (predict_event,
    fit_event): the fitted transfer, the band taper, the hot loop's ringing and the scope's Gaussian response."""

    def __init__(self, pin_transfer: list, ringing: Optional[tuple] = None, scope_bw: Optional[float] = None):
        """The grid (PREDICT_T, PREDICT_DT), s = σ + jω, and the response there; `ok` False without a fit."""
        from .transfer import _evaluate
        self.fit = _pin_fit(pin_transfer)
        self.ok = self.fit is not None
        if not self.ok:
            return
        self.n = int(round(PREDICT_T / PREDICT_DT))
        fk = np.fft.rfftfreq(self.n, PREDICT_DT)
        self.sigma = 6.0 / PREDICT_T
        self.s = self.sigma + 2j * np.pi * fk
        z = _evaluate(self.s, self.fit.poles, self.fit.c, self.fit.d, self.fit.e)
        # the fit is only known up to the highest solve: a raised-cosine taper from TAPER of it to nothing at it
        self.f_top = max(p[0] for p in pin_band(pin_transfer))
        over = np.clip((fk - TAPER * self.f_top) / ((1.0 - TAPER) * self.f_top), 0.0, 1.0)
        z = z * 0.5 * (1.0 + np.cos(np.pi * over))
        if ringing is not None:
            num, den = ringing
            z = z * np.polyval(num, self.s) / np.polyval(den, self.s)
        if scope_bw:
            # a scope's Gaussian response: −3 dB at its bandwidth [Johnson 1993]. Zero-phase, its impulse response
            # (a Gaussian of σ_t = √ln2/(2π·BW)) would start before the edge and be cut off at t = 0; a real scope
            # delays it, so it is delayed by 4·σ_t here (causal to e^(−8)); the fit's shift and the event's start
            # take the delay out
            z = z * np.exp(-0.5 * math.log(2) * (fk / scope_bw) ** 2)
            z = z * np.exp(-self.s * 4.0 * math.sqrt(math.log(2)) / (2 * math.pi * scope_bw))
        self.z = z
        self.t = np.arange(self.n) * PREDICT_DT
        self.keep = self.t <= EVENT_SPAN + 60e-9

    def event(self, rise: float, i_edge: float, width: Optional[float] = None) -> np.ndarray:
        """The voltage at the pins (from its level before the edge) for a step of i_edge rising in `rise`, or a pulse
        of that height lasting `width` (its fall as its rise), on the kept part of the grid."""
        s = self.s
        tr = max(float(rise), PREDICT_DT)
        i_s = i_edge * (1.0 - np.exp(-s * tr)) / (s * s * tr)
        if width is not None:
            i_s = i_s * (1.0 - np.exp(-s * float(width)))
        v = np.fft.irfft(self.z * i_s, self.n) / PREDICT_DT
        return (v * np.exp(self.sigma * self.t))[self.keep]


def predict_event(pin_transfer: list, rise_time: float, i_edge: float, ringing: Optional[tuple] = None,
                  scope_bw: Optional[float] = None, width: Optional[float] = None) -> Optional[dict]:
    """The voltage the model puts between the pins at one edge of the loop current (a step; a pulse with `width`):
    {t, v, fit_rms, f_top (the highest solve used)}, or None without enough solves or a rise time. ringing: (num,
    den) of the node current per pulse current (power.ringing_rational)."""
    if not rise_time or not pin_transfer:
        return None
    pr = PinResponse(pin_transfer, ringing, scope_bw)
    if not pr.ok:
        return None
    return {"t": pr.t[pr.keep], "v": pr.event(rise_time, i_edge, width), "fit_rms": float(pr.fit.rms),
            "f_top": pr.f_top}


def read_event(pred: dict, scope_bw: Optional[float] = None, noise: float = 0.0) -> dict:
    """The prediction read as a capture's event (swing_of, fit_ring): {pos, neg, pp, swing, ring, dc (where it
    settles)}, from its level before the edge."""
    t, x = pred["t"], pred["v"]
    amp = float(np.max(np.abs(x))) if len(x) else 0.0
    thr = 0.02 * amp
    k = int(np.argmax(np.abs(x) > thr)) if amp > 0 else 0
    t0 = float(t[k])
    ev = {"t0": t0, "pos": float(x.max()), "neg": float(x.min()), "dc": float(x[-1])}
    ev["pp"] = ev["pos"] - ev["neg"]
    ev["swing"] = swing_of(t, x, t0, thr, scope_bw)
    k_big = int(np.argmax(np.abs(x)))
    ev["ring"] = fit_ring(t, x, float(t[k_big]) + 3e-9, float(t[-1]), max(noise, 1e-3 * amp))
    return ev


def fit_event(pin_transfer: list, t_m: np.ndarray, x_m: np.ndarray, i_edge: float, ringing=None,
              scope_bw: Optional[float] = None, t_end: Optional[float] = None) -> Optional[dict]:
    """The excitation with which the model's event matches a captured one best (see the module): for each rise
    time of RISES with a step or a pulse of each width of WIDTHS, the prediction shifted in time (within FIT_SHIFT of
    the capture's event start, either polarity: the capture may hold the other edge) and scaled by least squares
    (a = <m, p>/<p, p>: the response is linear in the current). {rise, width (None: a step), scale, i_edge (scaled),
    charge (a pulse's: i·width), di_dt (i/rise), shift, explained (1 − residual / the capture's energy), near:
    {rise, i_edge, di_dt, charge: (low, high)} over the fits within NEAR_BEST of it, at_end (the best rise or width at
    an end of its range)}, or None without a prediction. t_m, x_m: the capture's event window, its start at 0, the
    median removed; t_end: fit up to this time only."""
    if len(t_m) < 8:
        return None
    pr = PinResponse(pin_transfer, ringing, scope_bw)
    if not pr.ok:
        return None
    dt = PREDICT_DT
    grid = np.arange(float(t_m[0]), float(t_m[-1] if t_end is None else min(t_end, t_m[-1])), dt)
    if len(grid) < 8:
        return None
    m = np.interp(grid, t_m, x_m)
    energy = float(np.dot(m, m))
    if energy <= 0:
        return None
    n = 1 << int(math.ceil(math.log2(2 * len(grid))))
    fm = np.fft.rfft(m, n)
    lag0 = int(round(-float(t_m[0]) / dt))           # the model's start on the capture's event start
    span = int(round(FIT_SHIFT / dt))
    lags = np.arange(lag0 - span, lag0 + span + 1) % n
    fits = []
    for width in WIDTHS:
        for tr in RISES:
            if width is not None and width < tr:
                continue                              # a pulse shorter than its own edge is no pulse
            pv = pr.event(float(tr), i_edge, width)
            pg = np.zeros(len(grid))
            k = min(len(pv), len(grid))
            pg[:k] = pv[:k]
            pp = float(np.dot(pg, pg))
            if pp <= 0:
                continue
            xc = np.fft.irfft(fm * np.conj(np.fft.rfft(pg, n)), n)
            lag = int(lags[int(np.argmax(np.abs(xc[lags])))])
            a = float(xc[lag]) / pp
            explained = 1.0 - max(energy - a * a * pp, 0.0) / energy
            shift = (lag if lag < n // 2 else lag - n) * dt
            fits.append({"rise": float(tr), "width": width, "scale": a, "shift": shift, "explained": explained})
    if not fits:
        return None
    # a pulse has a parameter more than a step (its width) and a long one is a step within the window: it is taken
    # only when it explains clearly more
    steps = [f_ for f_ in fits if f_["width"] is None]
    pulses = [f_ for f_ in fits if f_["width"] is not None]
    best = max(steps, key=lambda f_: f_["explained"]) if steps else None
    if pulses:
        bp = max(pulses, key=lambda f_: f_["explained"])
        if best is None or bp["explained"] > best["explained"] + PULSE_BETTER:
            best = bp
    best = dict(best)
    near = [f_ for f_ in fits if f_["explained"] >= best["explained"] - NEAR_BEST
            and (f_["width"] is None) == (best["width"] is None)]

    def span_of(key):
        """(low, high) of a figure over the fits near the best."""
        vals = [key(f_) for f_ in near]
        return (min(vals), max(vals))
    best["i_edge"] = i_edge * abs(best["scale"])
    best["di_dt"] = best["i_edge"] / best["rise"]
    best["charge"] = best["i_edge"] * best["width"] if best["width"] is not None else None
    best["near"] = {"rise": span_of(lambda f_: f_["rise"]),
                    "i_edge": span_of(lambda f_: i_edge * abs(f_["scale"])),
                    "di_dt": span_of(lambda f_: i_edge * abs(f_["scale"]) / f_["rise"])}
    if best["width"] is not None:
        best["near"]["charge"] = span_of(lambda f_: i_edge * abs(f_["scale"]) * f_["width"])
        # the widths are a geometric grid: the best is known to within half a step either way
        step = math.sqrt(WIDTHS[2] / WIDTHS[1])
        lo_w, hi_w = span_of(lambda f_: f_["width"])
        best["near"]["width"] = (lo_w / step, hi_w * step)
    widths = [w for w in WIDTHS if w is not None]
    best["at_end"] = best["rise"] in (RISES[0], RISES[-1]) or best["width"] in (widths[0], widths[-1])
    return best


# ------------------------------------------------------------------------------------------------ the view
@dataclass
class MeasuredView:
    """A stage's capture against the model, a Results view of its own (kind "measured"): the capture's analysis
    (`capture`), the model's predicted event (`predicted`, read as a capture's) and the best fit's, the rows measured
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


def _range(lo: float, hi: float, unit: str) -> str:
    """A range in words: one value when its ends are within 15 %. A/ns: a slope in A/s written per ns (MA/s reads
    as mA/s)."""
    if unit == "A/ns":
        a, b = lo * 1e-9, hi * 1e-9
        return f"{(a + b) / 2:.2g} A/ns" if b <= 1.15 * a else f"{a:.2g} to {b:.2g} A/ns"
    return _si((lo + hi) / 2, unit) if hi <= 1.15 * lo else f"{_si(lo, unit)} to {_si(hi, unit)}"


def compare(res, spec, entry, config=None) -> MeasuredView:
    """One capture of a stage against its result: read and analyse the capture (and its baseline and probe check),
    predict the event at the pins, line them up, fit the excitation that matches. Never raises: what goes wrong is
    the view's error."""
    view = MeasuredView(spec.name, Path(entry.file).name)
    try:
        _compare(view, res, spec, entry, config)
    except (OSError, ValueError) as e:
        view.error = f"{entry.file}: {e}"
    except Exception as e:                                  # a capture must never cost the run its results
        view.error = f"{entry.file}: could not be compared ({type(e).__name__}: {e})"
    return view


def _compare(view: MeasuredView, res, spec, entry, config):
    """compare's work (see there)."""
    cap = read_capture(capture_path(config, entry.file))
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
    if not entry.probe_check:
        view.notes.append("no probe check: a ring may be the probe's own (its ground lead and cable resonate in the "
                          "tens of MHz); a capture with the tip on its own ground at the same spot tells")
    if not entry.scope_bw:
        view.notes.append("no scope_bw: the scope's own rise time is not removed, nor its bandwidth put on the model")
    pins = list(entry.pins) or list(spec.input_connector)
    other_pins = bool(spec.input_connector) and bool(pins) and set(pins) != set(spec.input_connector)
    if other_pins:
        view.notes.append(f"pins {', '.join(pins)}: the model gives the voltage at the input connector "
                          f"({', '.join(spec.input_connector)}) only; no prediction")
    events = ana["events"]
    rows = view.rows
    rate = ana.get("rate")
    bursting = (bool(rate) and rate < 0.5 * spec.f_sw or (len(events) == 1 and ana["span"] > 3 / spec.f_sw)
                or bool(ana.get("burst_gap")))
    rows.append({"what": "switching events", "measured": _si(rate, "Hz") if rate else
                 (f"1 in {_si(ana['span'], 's')}" if len(events) == 1 else "none"),
                 "model": _si(spec.f_sw, "Hz"), "ratio": _ratio(rate, spec.f_sw), "flag": bursting})
    if bursting:
        view.suggestions.append(
            (f"the capture switches in bursts, gaps of {_si(ana['burst_gap'], 's')} between them" if
             ana.get("burst_gap") else
             f"the capture switches {'at ' + _si(rate, 'Hz') if rate else 'once in ' + _si(ana['span'], 's')}, far "
             f"below f_sw {_si(spec.f_sw, 'Hz')}")
            + ": the controller bursts or skips pulses at the capture's load, its "
            "inductor current starting from zero each pulse. Its turn-on edge then switches the switch node's charge, "
            "not the stage's load current: neither the rate nor the amplitude is the stage's operating point. A "
            "capture at the stage's load compares with the model's step")
    i_edge = entry.load_a or getattr(res, "pulse_a", 0.0) or spec.pulse()[0]
    ringing = _ringing_of(res, spec)
    pred = None
    if not other_pins:
        if not getattr(res, "pin_transfer", None):
            view.notes.append("the model has no voltage at the input pins (no input connector, LISN or conducted "
                              "standard for this stage, or a result kept before this was added)")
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
                              "slower than the model's own (Simulate again: a stage with captures is solved to "
                              f"{_si(1e9, 'Hz')})")
        if pred["fit_rms"] > 0.05:
            view.notes.append(f"the fit of the pins' response is coarse ({pred['fit_rms'] * 100:.0f} % RMS)")
        view.notes.append(f"model: one edge of {_si(i_edge, 'A')} rising in {_si(spec.rise_time, 's')}"
                          + (f", seen through the scope's {_si(entry.scope_bw, 'Hz')}" if entry.scope_bw else "")
                          + f"; the pins solved to {_si(pred['f_top'], 'Hz')}")
    main = events[ana["main"]] if events else None
    if main is not None and ana["coarse"]:
        main = None                       # its peaks and swing are sampled at random phases: not compared
    if main is None:
        return
    if main["clipped"]:
        view.notes.append("the largest event touches the record's top or bottom: its height and fit are lower bounds")
    s_m = main["swing"] if main["swing"] and not main["swing"]["glitch"] else None
    pe = view.predicted["event"] if view.predicted else None
    s_p = pe["swing"] if pe and pe["swing"] and not pe["swing"]["glitch"] else None
    if s_m:
        rows.append({"what": "first swing, height", "measured": _si(s_m["peak"], "V"),
                     "model": _si(s_p["peak"], "V") if s_p else "–",
                     "ratio": _ratio(abs(s_m["peak"]), abs(s_p["peak"]) if s_p else None), "flag": False})
        rows.append({"what": "first swing, 10-90 % (as the scope shows it)", "measured": _si(s_m["t_meas"], "s"),
                     "model": _si(s_p["t_meas"], "s") if s_p else "–",
                     "ratio": _ratio(s_m["t_meas"], s_p["t_meas"] if s_p else None), "flag": False})
    rows.append({"what": "peak-to-peak", "measured": _si(main["pp"], "V"),
                 "model": _si(pe["pp"], "V") if pe else "–", "ratio": _ratio(main["pp"], pe["pp"] if pe else None),
                 "flag": False})
    r_m, r_p = main["ring"], pe["ring"] if pe else None
    rows.append({"what": "ring after it",
                 "measured": f"{_si(r_m['f'], 'Hz')}, Q {r_m['q']:.0f}, {_si(r_m['a'], 'V')}" if r_m else "none",
                 "model": f"{_si(r_p['f'], 'Hz')}, Q {r_p['q']:.0f}" if r_p else "none", "ratio": None,
                 "flag": bool(r_m) != bool(r_p)})
    for r in rows:
        q = r["ratio"]
        if q is not None and r["what"] != "switching events":
            r["flag"] = q > MISMATCH or q < 1 / MISMATCH
    win = ana.get("window")
    if view.predicted and win is not None and not main["clipped"]:
        _fit_suggestions(view, res, spec, entry, win, i_edge, ringing, s_m, main["t0"], bursting)
    if r_m and spec.c_oss is None and getattr(res, "loop_nh", None):
        l_h = res.loop_nh * 1e-9
        c = 1.0 / ((2 * math.pi * r_m["f"]) ** 2 * l_h)
        view.suggestions.append(
            f"if the {_si(r_m['f'], 'Hz')} ring is the hot loop's ({res.loop_nh:.3g} nH), the switch node holds "
            f"c_oss ≈ 1/((2πf)²L) = {_si(c, 'F')}: take a probe check first (the probe's own loop rings too)")
    lines = [ln for ln in ana.get("lines", []) if ln["origin"]]
    if lines:
        view.notes.append("not the board's: " + "; ".join(f"{_si(ln['f'], 'Hz')} ({ln['origin']})" for ln in lines))


def _fit_suggestions(view: MeasuredView, res, spec, entry, win, i_edge: float, ringing, s_m, t0: float,
                     bursting: bool):
    """The fit of the model's event to the whole captured event (fit_event: a step or a pulse), and of its first
    swing alone, as rows and suggestions: a rise time only where the fit pins one down; else the slope di/dt (what a
    short swing through the scope fixes) or a pulse's charge."""
    rows = view.rows
    fit = fit_event(res.pin_transfer, win[0], win[1], i_edge, ringing, entry.scope_bw)
    if fit is None:
        return
    view.predicted["fit"] = fit
    pr = PinResponse(res.pin_transfer, ringing, entry.scope_bw)
    view.predicted["best"] = (pr.t[pr.keep] + win[0][0] + fit["shift"],
                              fit["scale"] * pr.event(fit["rise"], i_edge, fit["width"]))
    near = fit["near"]
    what = ("a step" if fit["width"] is None else
            f"a pulse of {_range(*near['charge'], 'C')} ({_range(*near['width'], 's')} long)")
    rows.append({"what": "the event explained by the model", "measured": f"{fit['explained'] * 100:.0f} %",
                 "model": f"with {what}, di/dt {_range(*near['di_dt'], 'A/ns')}", "ratio": None,
                 "flag": fit["explained"] < GOOD_FIT})
    lobe_end = s_m["end"] - t0 if s_m else None     # the window's times are from the event's start
    if lobe_end is not None:
        lobe = fit_event(res.pin_transfer, win[0], win[1], i_edge, ringing, entry.scope_bw, lobe_end)
        if lobe is not None:
            rows.append({"what": "its first swing alone explained", "measured": f"{lobe['explained'] * 100:.0f} %",
                         "model": f"di/dt {_range(*lobe['near']['di_dt'], 'A/ns')}", "ratio": None, "flag": False})
    if fit["explained"] < GOOD_FIT or fit["at_end"]:
        view.suggestions.append(
            f"the model's event explains {fit['explained'] * 100:.0f} % of the capture at best"
            + (" (at the end of the rise times or widths tried)" if fit["at_end"] else "")
            + ": the capture holds something the model's pins don't show (the probe's own ring, a resonance of a "
              "part left out, another edge). No edge time is read from it")
        return
    if fit["width"] is not None:
        view.suggestions.append(
            f"the event is a pulse, not a step: {_range(*near['charge'], 'C')} in {_range(*near['width'], 's')} "
            f"(a peak of {_range(*near['i_edge'], 'A')})"
            + (": the switch node's charge at a light-load turn-on" if bursting else "")
            + f". It explains {fit['explained'] * 100:.0f} % of the capture")
    lo, hi = near["rise"]
    if hi <= 1.5 * lo:
        rise = math.sqrt(lo * hi)
        if not 0.8 < rise / spec.rise_time < 1.25 and fit["width"] is None and not bursting:
            view.suggestions.append(
                f"rise_time {_si(spec.rise_time, 's')} → {_si(rise, 's')}: the model's event between the pins then "
                f"has the capture's shape ({fit['explained'] * 100:.0f} % explained, rises from {_si(lo, 's')} to "
                f"{_si(hi, 's')} about as good)")
    else:
        view.suggestions.append(
            f"rise times from {_si(lo, 's')} to {_si(hi, 's')} explain the capture about as well (with currents of "
            f"{_range(*near['i_edge'], 'A')}): what the capture fixes is the current's slope, di/dt "
            f"{_range(*near['di_dt'], 'A/ns')}" + ("" if entry.scope_bw else " (no scope_bw: the scope's own rise "
                                                   "is in it)"))


def _ringing_of(res, spec) -> Optional[tuple]:
    """(num, den) of the hot loop's ringing (power.ringing_rational) when the stage has c_oss and a solved loop."""
    if not spec.c_oss or not getattr(res, "loop_nh", None):
        return None
    from .power import DEFAULT_R_DAMP, ringing_rational
    r = (res.ringing or {}).get("r_ohm") or (spec.r_damp if spec.r_damp is not None else DEFAULT_R_DAMP)
    snub = (spec.snubber_c, spec.snubber_r) if spec.snubber_c and spec.snubber_r else None
    return ringing_rational(res.loop_nh * 1e-9, r, spec.c_oss, snub)


def measured_views(res, config) -> list:
    """Every stage's captures against the model (one MeasuredView per capture), read from `config`'s board folder;
    a capture that can't be compared is a view with its error (never an exception: the run keeps its results)."""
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
    """The comparison as text lines (console report, the Results tab's table under the plots)."""
    if v.error:
        return [f"{v.net}: {v.error}"]
    c = v.capture
    out = [f"{v.net}: {v.file}: DC {c['dc']:.4g} V, noise {_si(c['noise'], 'V')} RMS"
           + (f", slow ripple {_si(c['ripple_pp'], 'V')} p-p" if c.get("ripple_pp") is not None else "")]
    w = max(len(r["what"]) for r in v.rows) if v.rows else 0
    for r in v.rows:
        mark = "  ← differs" if r["flag"] else ""
        out.append(f"  {r['what']:<{w}}  measured {r['measured']:<14} model {r['model']}{mark}")
    out += [f"  → {s}" for s in v.suggestions]
    return out
