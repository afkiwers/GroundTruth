"""Conducted (differential-mode) emission of a switching converter at its power input, measured with a LISN.

The hot loop's pulsed current divides between the input capacitors and the input lines. The solver gives the
fraction that reaches the input connector, where one LISN (line impedance stabilisation network) per line closes
the loop: the differential-mode current runs out on one line and back on the other, through both LISNs in series.
Each LISN's receiver reads the voltage across its 50 ohm port [Paul 2006].

A switching waveform is a set of phase-locked CW harmonics. While f_sw exceeds the receiver bandwidth each reading
holds one harmonic, and peak, quasi-peak and average detectors all read its RMS value [CISPR 16-1-1], so the estimate is
compared with the average limit (the strictest). Below that, neighbouring harmonics add up in one reading
(`receiver_sum`, [A12]). A dithered switching frequency (spread spectrum) is the exception: the detectors then
read differently, and the limit's other detector (quasi-peak for CISPR 22 / 32, peak for CISPR 25) can be the
one that binds: both are read and the smaller margin kept (`conducted_arrays`, [A104]).

Not modelled [A11]: common-mode emission (switch-node dV/dt through stray capacitance to the chassis or heatsink),
which often dominates above a few MHz.

The limit tables were entered from the standards' tables as commonly published: check them against the edition
your test plan cites (CISPR 25 in particular differs between editions and is band-limited [A10]). Source keys in
square brackets: docs/REFERENCES.md.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional

import numpy as np

from .radiation import receiver_bandwidth, receiver_sum, thin_rows


@dataclass(frozen=True)
class Lisn:
    """One line's LISN: series inductance (with resistance and the supply-side capacitor to the reference) towards
    the supply, and the receiver's 50 ohm port behind a coupling capacitor."""
    name: str
    L: float              # H
    R_s: float            # ohm, in series with L on the supply side
    C_s: float            # F, supply-side capacitor to the reference (0: an ideal RF short)
    C_c: float            # F, coupling capacitor to the receiver port (0: none, the nominal network)
    R_m: float = 50.0     # receiver input
    R_p: float = math.inf  # ohm, a resistor across the port inside the network (MIL-STD-461: 1 kΩ), with R_m

    def impedance(self, f) -> tuple[np.ndarray, np.ndarray]:
        """(impedance at the EUT terminal, receiver voltage / terminal voltage) per frequency."""
        w = 2 * np.pi * np.asarray(f, float)
        # the EUT terminal sees the supply branch (R + jwL, plus the supply-side capacitor) in parallel with the
        # measuring branch (coupling capacitor + the port: the receiver's 50 ohm, in parallel with the network's own
        # resistor across it where it has one); the receiver reads the port's share of the terminal voltage (a
        # voltage divider with the coupling capacitor)
        z_supply = self.R_s + 1j * w * self.L
        if self.C_s > 0:
            z_supply = z_supply + 1.0 / (1j * w * self.C_s)
        r_port = self.R_m if math.isinf(self.R_p) else self.R_m * self.R_p / (self.R_m + self.R_p)
        z_meas = r_port + (1.0 / (1j * w * self.C_c) if self.C_c > 0 else 0.0)
        return z_supply * z_meas / (z_supply + z_meas), r_port / z_meas


LISNS = {
    # CISPR 16-1-2 V-network: nominal impedance 50 ohm || (50 uH + 5 ohm) [CISPR 16-1-2]
    "cispr32": Lisn("50 Ω ∥ (50 µH + 5 Ω) (CISPR 16-1-2)", 50e-6, 5.0, 0.0, 0.0),
    "cispr22": Lisn("50 Ω ∥ (50 µH + 5 Ω) (CISPR 16-1-2)", 50e-6, 5.0, 0.0, 0.0),   # the same network [CISPR 22]
    # CISPR 25 artificial network: nominal 50 ohm || 5 uH [CISPR 25]
    "cispr25": Lisn("50 Ω ∥ 5 µH (CISPR 25)", 5e-6, 0.0, 0.0, 0.0),
    # MIL-STD-461G Figure 6 [MIL-STD-461G], as drawn: 50 uH, 8 uF + 5 ohm to the reference on the supply side, 0.25 uF
    # to the signal port with 1 kohm across it (the receiver's 50 ohm in parallel: 47.6 ohm; before 2026-10-18 the 1
    # kohm was left out, 0.4 dB high). Its impedance is specified with the power input unterminated (4.3.6 c), as
    # modelled here
    "mil461": Lisn("50 µH (MIL-STD-461)", 50e-6, 5.0, 8e-6, 0.25e-6, R_p=1e3),
}

# Receiver resolution bandwidth tables [(upper frequency, bandwidth)]
BANDS = {
    "cispr32": [(150e3, 200.0), (30e6, 9e3), (np.inf, 120e3)],          # [CISPR 16-1-1] bands A, B, C/D
    "cispr22": [(150e3, 200.0), (30e6, 9e3), (np.inf, 120e3)],
    "cispr25": [(150e3, 200.0), (30e6, 9e3), (np.inf, 120e3)],
    "mil461": [(150e3, 1e3), (30e6, 10e3), (np.inf, 100e3)],            # [MIL-STD-461G, Table II]
}

# Limits: [(f_lo, f_hi, dBµV at f_lo, dBµV at f_hi)], linear in log f within a band; the lowest applies where
# bands meet or overlap.
CISPR32_AV = {   # CISPR 32's tables for the AC mains power port, average detector [CISPR 32, Annex A]
    "B": [(0.15e6, 0.5e6, 56.0, 46.0), (0.5e6, 5e6, 46.0, 46.0), (5e6, 30e6, 50.0, 50.0)],
    "A": [(0.15e6, 0.5e6, 66.0, 66.0), (0.5e6, 30e6, 60.0, 60.0)],
}
# CISPR 22 Tables 1 / 2 (mains terminals, average detector) [CISPR 22]: the values CISPR 32 took over when it
# replaced CISPR 22 (withdrawn 2017), kept as a standard of its own for test plans and tools (TI WEBENCH) that name it
CISPR22_AV = CISPR32_AV
# The quasi-peak limits of the same tables [CISPR 22] [CISPR 32, Annex A]: what TI WEBENCH draws for CISPR 22. Not used
# for the estimate (a switcher's harmonic reads the same on every detector, so the lower average line decides), only
# for the help's charts beside the average ones
CISPR22_QP = {
    "B": [(0.15e6, 0.5e6, 66.0, 56.0), (0.5e6, 5e6, 56.0, 56.0), (5e6, 30e6, 60.0, 60.0)],
    "A": [(0.15e6, 0.5e6, 79.0, 79.0), (0.5e6, 30e6, 73.0, 73.0)],
}

# The classes each standard has, in the order the window lists them, and the one taken when a stage names a
# standard but no class: the strictest (CISPR 22 / 32 class B, CISPR 25 class 5, MIL-STD-461's basic curve)
CLASSES = {"cispr22": ("A", "B"), "cispr25": ("1", "2", "3", "4", "5"), "cispr32": ("A", "B"),
           "mil461": ("basic", "115V", "220V", "270V", "440V")}
DEFAULT_CLASS = {"cispr22": "B", "cispr25": "5", "cispr32": "B", "mil461": "basic"}
# CISPR 25 voltage method, average detector, class 5 and the step to each lower class (class 1 = class 5 + 4 steps)
# [CISPR 25] [A10]
CISPR25_AV5 = [   # (f_lo, f_hi, class 5 dBµV, dB per class, peak limit above the average one in dB)
    (0.15e6, 0.30e6, 50.0, 10.0, 20.0),     # LW
    (0.53e6, 1.8e6, 34.0, 8.0, 20.0),       # MW
    (5.9e6, 6.2e6, 33.0, 6.0, 20.0),        # SW
    (26e6, 28e6, 24.0, 6.0, 20.0),          # CB
    (30e6, 54e6, 24.0, 6.0, 20.0),          # VHF
    (41e6, 88e6, 24.0, 6.0, 10.0),          # TV band I: peak 34 dBµV in class 5, the one band 10 dB apart
    (68e6, 87e6, 18.0, 6.0, 20.0),          # VHF
    (76e6, 108e6, 18.0, 6.0, 20.0),         # FM
]
# The last column: the peak limits are the average ones + 20 dB in every class [CISPR 25] (TI WEBENCH's CISPR 25
# lines; class 5: LW 70, MW 54, SW 53 dBµV), except TV band I, + 10 dB [A10]; for the help's charts only. Before
# 2026-11-12 + 20 dB there too (audit round 12, R-1).
# CE102's relaxation for sources above 28 V, dB [MIL-STD-461G, Figure CE102-1]
MIL461_RELAX = {"basic": 0.0, "28v": 0.0, "115v": 6.0, "220v": 9.0, "270v": 10.0, "440v": 12.0}


def band_limits(standard: str, cls: str = "B", detector: str = "average") -> list[tuple[float, float, float, float]]:
    """The limit line of a standard and class as bands [(f_lo, f_hi, dB_lo, dB_hi)]. detector "average" (what the
    estimates are checked against), or for the help's charts the line a datasheet or WEBENCH draws: "qp" for CISPR
    22 / 32, "peak" for CISPR 25 (MIL-STD-461's line is a peak one already)."""
    std = standard.lower()
    c = str(cls).strip().lower()
    if std in ("cispr32", "cispr22"):
        table = CISPR22_QP if detector == "qp" else CISPR32_AV if std == "cispr32" else CISPR22_AV
        return table["A" if c == "a" else "B"]
    if std == "cispr25":
        k = int(c) if c.isdigit() and 1 <= int(c) <= 5 else 5
        peak = detector == "peak"
        return [(lo, hi, v + (5 - k) * step + (up if peak else 0.0), v + (5 - k) * step + (up if peak else 0.0))
                for lo, hi, v, step, up in CISPR25_AV5]
    if std == "mil461":       # CE102 basic curve: 94 dBµV at 10 kHz falling 20 dB/decade to 60 dBµV at 500 kHz
        r = MIL461_RELAX.get(c.replace(" ", ""), 0.0)
        return [(10e3, 500e3, 94.0 + r, 60.0 + r), (500e3, 10e6, 60.0 + r, 60.0 + r)]
    return []


def frequency_range(standard: str, cls: str = "B") -> Optional[tuple[float, float]]:
    """The lowest and highest frequency a standard's limits cover, or None for no standard."""
    bands = band_limits(standard, cls)
    if not bands:
        return None
    return min(b[0] for b in bands), max(b[1] for b in bands)


def limit_line(freqs, standard: str, cls: str = "B", detector: str = "average") -> np.ndarray:
    """dBµV per frequency, NaN outside the standard's bands (detector: see band_limits)."""
    f = np.asarray(freqs, float)
    out = np.full(f.shape, np.nan)
    for lo, hi, a, b in band_limits(standard, cls, detector):
        sel = (f >= lo) & (f <= hi)
        if not sel.any():
            continue
        v = a + (b - a) * np.log(f[sel] / lo) / math.log(hi / lo)    # straight on a log-frequency axis
        out[sel] = np.fmin(out[sel], v)            # fmin ignores the NaN of not-yet-set entries
    return out


def describe(standard: str, cls: str = "B") -> str:
    """The standard and class in words, for reports ("CISPR 32 class B (average)")."""
    std = standard.lower()
    if std in ("cispr32", "cispr22"):
        return f"CISPR {std[-2:]} class {'A' if str(cls).upper() == 'A' else 'B'} (average)"
    if std == "cispr25":
        c = str(cls)
        return f"CISPR 25 class {c if c.isdigit() and 1 <= int(c) <= 5 else '5'} (voltage method, average)"
    if std == "mil461":
        return "MIL-STD-461 CE102" + ("" if str(cls).lower() in ("basic", "28v", "b") else f" ({cls})")
    return "none"


# The standards' and classes' names in the window, as TI WEBENCH writes them ("CISPR 25", "CLASS 5")
STANDARD_NAMES = {"cispr22": "CISPR 22", "cispr25": "CISPR 25", "cispr32": "CISPR 32", "mil461": "MIL-STD-461 CE102",
                  "none": "none"}


def class_label(standard: str, cls: str) -> str:
    """A class as the window shows it: "CLASS B", "CLASS 5"; MIL-STD-461's by source voltage ("basic (≤ 28 V)")."""
    if standard.lower() == "mil461":
        return "basic (≤ 28 V)" if cls == "basic" else f"{cls[:-1]} V source"
    return f"CLASS {cls}"


def normal_class(standard: str, cls) -> Optional[str]:
    """cls as CLASSES spells it for that standard (case ignored; MIL-STD-461's "28V" and an old file's default "B"
    are its basic curve), or None when the standard has no such class."""
    std = (standard or "").lower()
    c = str(cls or "").strip().lower().replace(" ", "")
    if std == "mil461" and c in ("28v", "b"):
        return "basic"
    return next((k for k in CLASSES.get(std, ()) if k.lower() == c), None)


def stage_limit(stage_standard: Optional[str], stage_class: Optional[str], analysis) -> tuple[str, str]:
    """(standard, class) a power stage or bridge is checked against. The stage's own standard, else the settings'
    analysis.conducted; its own class, else analysis.conducted_class, but that one only while the standard is the
    analysis' too (a stage that names CISPR 25 must not read the analysis' CISPR 32 class "B"), else the standard's
    strictest class (DEFAULT_CLASS). "none" gives ("none", "")."""
    std = (stage_standard or analysis.conducted or "none").lower()
    if std not in CLASSES:
        return std, ""
    if stage_class:
        cls = stage_class
    elif not stage_standard or stage_standard.lower() == (analysis.conducted or "").lower():
        cls = analysis.conducted_class
    else:
        cls = None
    return std, normal_class(std, cls) or DEFAULT_CLASS[std]


def lisn_loop_impedance(standard: str):
    """Impedance of the differential-mode loop through both lines' LISNs, as a function of f (for the solver).
    Within CE101_LEAD_F the leads of the CE101 test instead (CE101_LEAD: the supply behind the LISN's 50 µH)."""
    lisn = LISNS[standard.lower()]

    def z(f, lisn=lisn):
        """Out on one line and back on the other: the two lines' LISNs are in series in the loop."""
        net = CE101_LEAD if CE101_LEAD_F[0] <= f < CE101_LEAD_F[1] else lisn
        return complex(2.0 * net.impedance(f)[0])
    return z


def detector(standard: str) -> str:
    """The detector the limits are written for: MIL-STD-461 uses peak; the CISPR limits here are the average ones."""
    return "peak" if standard.lower() == "mil461" else "average"


SECOND_DETECTOR = {"cispr22": "qp", "cispr32": "qp", "cispr25": "peak"}    # band_limits' name of the other limit line


def conducted_arrays(freqs, line_current, standard: str, cls: str = "B", spread=None) -> dict[str, np.ndarray]:
    """Receiver reading at each harmonic (RMS dBµV, receiver bandwidth applied) from the peak differential-mode
    line current per harmonic, the limit and the margin (NaN where no limit applies). spread = (f0, Spread): the
    switching frequency is dithered; the receiver is simulated (emi/spread.py) within the standard's range. That
    model takes one harmonic per receiver bandwidth; for f0 at or below the bandwidth the spread is ignored and
    the harmonics add coherently as without it (conservative).

    With spread on a CISPR limit the detectors no longer read alike: a dithered harmonic's average reading falls by
    about the bandwidth over the sweep's width, its quasi-peak and peak readings far less while the modulation is
    slower than the bandwidth, so the quasi-peak limit (CISPR 22 / 32: 10 dB over the average one in class B, 13 in
    A) or CISPR 25's peak limit becomes the one that binds. Both are read, the second with the simulated peak
    detector (it is at most ~1.5 dB over a quasi-peak one here [A104]), and per harmonic the reading, limit and
    margin of the smaller margin are returned; "second_detector" is True there. Before 2026-11-12 the average
    reading alone: up to 7 dB of margin too many for a 10 % triangle at 1 kHz (audit round 12, E-2)."""
    from .spread import spread_readings
    f = np.asarray(freqs, float)
    i_pk = np.abs(np.asarray(line_current, complex))
    std = standard.lower()
    lisn = LISNS[std]
    z, frac = lisn.impedance(f)
    v_pk = i_pk * np.abs(z) * np.abs(frac)         # the line current through one LISN, its port's share
    bands = BANDS[std]
    rng = frequency_range(standard, cls)
    # spread spectrum only where each reading holds one harmonic (f0 above every bandwidth used)
    if spread is not None and spread[0] > float(np.max(receiver_bandwidth(f, bands), initial=0.0)):
        f0, sp = spread
        reading = spread_readings(f, v_pk, f0, sp, lambda x: float(receiver_bandwidth([x], bands)[0]),
                                  detector(std), rng[1] if rng else math.inf) / math.sqrt(2)
        second = SECOND_DETECTOR.get(std)
    else:
        reading = receiver_sum(f, v_pk, bands) / math.sqrt(2)
        second = None
    v_db = 20 * np.log10(np.maximum(reading, 1e-30) / 1e-6)
    lim = limit_line(f, standard, cls)
    margin = lim - v_db
    binds = np.zeros(f.shape, bool)
    if second is not None:
        f0, sp = spread
        peak = spread_readings(f, v_pk, f0, sp, lambda x: float(receiver_bandwidth([x], bands)[0]), "peak",
                               rng[1] if rng else math.inf) / math.sqrt(2)
        v2 = 20 * np.log10(np.maximum(peak, 1e-30) / 1e-6)
        lim2 = limit_line(f, standard, cls, second)
        with np.errstate(invalid="ignore"):
            binds = (lim2 - v2) < margin                 # False where either is NaN (no limit there)
        v_db, lim, margin = np.where(binds, v2, v_db), np.where(binds, lim2, lim), np.where(binds, lim2 - v2, margin)
    return {"f": f, "current_a": i_pk, "v_dbuv": v_db, "limit_dbuv": lim, "margin_db": margin,
            "second_detector": binds}


def conducted_table(freqs, line_current, standard: str, cls: str = "B", per_decade: Optional[int] = None,
                    spread=None) -> list[dict]:
    """Report rows within the standard's range: one per receiver bin (the strongest reading in it), with
    per_decade at most that many per decade (see radiation.thin_rows)."""
    a = conducted_arrays(freqs, line_current, standard, cls, spread)
    f = a["f"]
    rng = frequency_range(standard, cls)
    inside = (f >= rng[0]) & (f <= rng[1]) if rng else np.ones(len(f), bool)
    idx = thin_rows(f, a["v_dbuv"], np.nonzero(inside)[0], BANDS[standard.lower()], per_decade)
    rows = []
    for j in idx:
        lim = a["limit_dbuv"][j]
        rows.append({"f": float(f[j]), "current_a": float(a["current_a"][j]), "v_dbuv": float(a["v_dbuv"][j]),
                     "limit_dbuv": None if np.isnan(lim) else float(lim),
                     "margin_db": None if np.isnan(lim) else float(a["margin_db"][j])})
        if a["second_detector"][j]:           # read against the limit's other detector (spread spectrum [A104])
            rows[-1]["detector"] = SECOND_DETECTOR[standard.lower()]
    return rows


# --------------------------------------------------------------------------- MIL-STD-461G / H CE101
# CE101, "conducted emissions, audio frequency currents, power leads": the current in each power lead (and return),
# 30 Hz to 10 kHz (461H: to 20 kHz for surface ships and submarines), read with a current probe 5 cm from the LISN
# (Figure CE101-6) and a peak detector, in dBµA. Limits and bandwidths entered from MIL-STD-461G (11 December 2015)
# and MIL-STD-461H (17 April 2026), checked against both: Figures CE101-1 and CE101-4, Table II [MIL-STD-461G]
# [MIL-STD-461H]. The revision is the user's choice (analysis.mil461). Between them only CE101 differs here: 461H's
# CE101-1 continues the same line from 76 dBµA at 10 kHz to 66 dBµA at 20 kHz, and its relaxation above 3 A is "the
# lesser of 20 log(I/3) or 35 dB" (461G: 20 log(I/3) from 3 to 185 A, 35 dB from 185 A); CE101-4 (aircraft, 30 Hz to
# 10 kHz) and the LISN, CE102, Table II are the same.
MIL461_REVISIONS = ("G", "H")
CE101_RANGE = (30.0, 10e3)              # Hz (461G; 461H aircraft)
CE101_RANGE_H_SHIPS = (30.0, 20e3)      # Hz, 461H surface ships and submarines (5.4.1)
CE101_TOP_SOLVE = 9.9e3                 # the highest CE101 solve: CE102's band starts at 10 kHz with another LISN
CE101_LEAD_F = (15.0, 9.95e3)           # where a LISN branch is the CE101 lead (above the DC solves' 10 Hz)
CE101_PLATFORMS = ("none", "aircraft", "ships")
CE101_BANDS = [(1e3, 10.0), (10e3, 100.0), (np.inf, 1e3)]   # Table II: 10 Hz to 1 kHz, 100 Hz to 10 kHz
# The lead below 10 kHz: the LISN's 50 µH to the power source, which is stiff there (a bench supply's output
# capacitors and regulation; the 8 µF + 5 Ω to the reference sits across it and carries little), and the 0.25 µF
# to the terminated port. A stiff source takes the most current out of the board's capacitors: conservative. In
# series CE101_LEAD_R per line: the LISN coil's and the 2 m test lead's resistance and the source's (a few tens of
# mΩ together). Without it the leads' 100 µH and the board's bus capacitors resonate in band with a Q of hundreds
# (45 µF of ceramics: ~2.4 kHz), set only by the capacitors' ESR; with it the Q of such a resonance is ~10-15.
CE101_LEAD_R = 0.05                     # Ω per line
CE101_LEAD = Lisn("50 µH + 50 mΩ to a stiff source (CE101)", 50e-6, CE101_LEAD_R, 0.0, 0.25e-6, R_p=1e3)
CE101_CURVES = {   # (f Hz, dBµA) breakpoints, straight on a log-frequency axis between them
    # Figure CE101-4: Army aircraft (including flight line) and Navy ASW aircraft, AC and DC, by nominal EUT
    # source voltage: curve #1 above 28 V, curve #2 at 28 V or below
    "aircraft_above_28v": ((30.0, 110.0), (1e3, 110.0), (10e3, 90.0)),
    "aircraft_28v": ((30.0, 100.0), (1e3, 100.0), (10e3, 80.0)),
    # Figure CE101-1: surface ships and submarines, DC (relaxed with the load current, Ce101.relax_db); 461G to
    # 10 kHz, 461H to 20 kHz
    "ships_dc": ((30.0, 95.0), (2.6e3, 95.0), (10e3, 76.0)),
    "ships_dc_h": ((30.0, 95.0), (2.6e3, 95.0), (20e3, 66.0)),
}


@dataclass(frozen=True)
class Ce101:
    """The CE101 limit that applies: the platform (aircraft: Figure CE101-4; ships: Figure CE101-1, DC), the
    nominal source voltage (picks CE101-4's curve), the EUT's load current (relaxes CE101-1) and the standard's
    revision (MIL461_REVISIONS: 461H takes CE101-1 to 20 kHz)."""
    platform: str
    source_v: float
    load_a: float = 0.0
    revision: str = "G"

    @property
    def curve(self) -> str:
        """The key of the curve in CE101_CURVES."""
        if self.platform == "ships":
            return "ships_dc_h" if self.revision == "H" else "ships_dc"
        return "aircraft_above_28v" if self.source_v > 28.0 else "aircraft_28v"

    @property
    def range(self) -> tuple[float, float]:
        """The frequencies the limit applies at (Hz): 30 Hz to 10 kHz, for ships under 461H to 20 kHz."""
        return CE101_RANGE_H_SHIPS if self.platform == "ships" and self.revision == "H" else CE101_RANGE

    @property
    def relax_db(self) -> float:
        """CE101-1's relaxation above 3 A: 461G 20·log(I/3) between 3 and 185 A and 35 dB from 185 A; 461H the
        lesser of 20·log(I/3) and 35 dB. CE101-4 has none for DC sources."""
        if self.platform != "ships" or self.load_a <= 3.0:
            return 0.0
        db = 20.0 * math.log10(self.load_a / 3.0)
        if self.revision == "H":
            return min(db, 35.0)
        return 35.0 if self.load_a >= 185.0 else db

    def describe(self) -> str:
        """In words, for reports ("MIL-STD-461G CE101 (Figure CE101-4 curve #1, source above 28 V)")."""
        std = f"MIL-STD-461{self.revision} CE101"
        if self.platform == "ships":
            relax = f", relaxed {self.relax_db:.1f} dB for {self.load_a:.3g} A" if self.relax_db else ""
            top = "20 kHz" if self.range[1] > CE101_RANGE[1] else "10 kHz"
            return f"{std} (Figure CE101-1, ships DC to {top}{relax})"
        which = "#1, source above 28 V" if self.source_v > 28.0 else "#2, source 28 V or below"
        return f"{std} (Figure CE101-4 curve {which})"


def ce101_limit(freqs, ce: Ce101) -> np.ndarray:
    """dBµA per frequency (RMS, as the standard's limits), NaN outside the limit's range (Ce101.range)."""
    f = np.asarray(freqs, float)
    pts = CE101_CURVES[ce.curve]
    fs, vs = np.log([p[0] for p in pts]), np.array([p[1] for p in pts])
    out = np.interp(np.log(np.maximum(f, 1e-30)), fs, vs) + ce.relax_db
    lo, hi = ce.range
    return np.where((f >= lo) & (f <= hi), out, np.nan)


def ce101_arrays(freqs, line_current, ce: Ce101) -> dict[str, np.ndarray]:
    """The current probe's reading per harmonic (RMS dBµA; the lines within one bandwidth add as receiver_sum),
    from the peak line current per harmonic, with the limit and the margin."""
    f = np.asarray(freqs, float)
    i_pk = np.abs(np.asarray(line_current, complex))
    reading = receiver_sum(f, i_pk, CE101_BANDS) / math.sqrt(2)
    i_db = 20 * np.log10(np.maximum(reading, 1e-30) / 1e-6)
    lim = ce101_limit(f, ce)
    return {"f": f, "current_a": i_pk, "i_dbua": i_db, "limit_dbua": lim, "margin_db": lim - i_db}


def ce101_rows(f, i_dbua, current_a, ce: Ce101, per_decade: Optional[int] = None) -> list[dict]:
    """Report rows {f, current_a, i_dbua, limit_dbua, margin_db} within the limit's range (Ce101.range): one per
    receiver bin (the strongest reading in it), with per_decade at most that many per decade (radiation.thin_rows)."""
    f = np.asarray(f, float)
    i_dbua = np.asarray(i_dbua, float)
    lim = ce101_limit(f, ce)
    inside = np.nonzero((f >= ce.range[0]) & (f <= ce.range[1]))[0]
    rows = []
    # thinned by the excess over the limit, not the reading: the limit falls with frequency (aircraft 20 dB/decade
    # above 1 kHz, ships ~32.5 dB/decade above 2.6 kHz: 95 to 76 dBµA by 10 kHz), so the strongest reading of a
    # decade need not be its worst margin
    for j in thin_rows(f, np.nan_to_num(i_dbua - lim, nan=-1e9), inside, CE101_BANDS, per_decade):
        ok = not np.isnan(lim[j])
        rows.append({"f": float(f[j]), "current_a": float(current_a[j]), "i_dbua": float(i_dbua[j]),
                     "limit_dbua": float(lim[j]) if ok else None,
                     "margin_db": float(lim[j] - i_dbua[j]) if ok else None})
    return rows


def ce101_table(freqs, line_current, ce: Ce101, per_decade: Optional[int] = None) -> list[dict]:
    """ce101_arrays as report rows (ce101_rows)."""
    a = ce101_arrays(freqs, line_current, ce)
    return ce101_rows(a["f"], a["i_dbua"], a["current_a"], ce, per_decade)
