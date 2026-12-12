"""Preferences (top bar, next to Help): the settings that are the user's on this computer rather than a board's
(those live in the board's settings file): Simulate's resolution, solver threads and GPU, the thermal quality, how
the heatmaps mark vias and parts, the report's author and company, the simulation history, the compute server, the
theme, which of Run checks' checks run and the ESD search distance. Kept in
ui.json (theme.prefs); the working toggles (current arrows, log scale, cross-section, zoom and highlight in KiCad)
remember their state there too (remember)."""
from __future__ import annotations

import math
from typing import Optional

import wx
from .messages import box as message_box   # laid-out message boxes (ui/messages.py)
from .widgets import info_button

from . import theme
from ..config.settings import _sheet_ohms

VIAS_SHOWN = ("All", "5", "10", "20", "50")      # the via markers per map at most
FROM_FILE = "From the settings file"
THREADS = (FROM_FILE, "auto", "1", "2", "4", "8", "16", "32")
GPU = (FROM_FILE, "auto", "on", "off")
SPARSE = (FROM_FILE, "auto", "superlu", "pardiso", "accelerate")     # solver/sparse.py's backends
# a plane between two others as two face sheets (analysis.plane_screening, peec.PlaneStack._faces [A92]): right at high
# frequency, about 1.1x the board-wide solve time on a multi-layer board [A94]; on unless the settings file or this say off
PLANE_SCREENING = (FROM_FILE, "off", "on")
# the generic terminal sheet (analysis.generic_terminal_sheet [A141]): on or off for this computer, or the settings
# file's (on unless it says off). A tick until 2026-12-12 could only switch it on (the user: "i couldn't find a setting
# to turn that on or off, make sure there is one")
GENERIC_TERMINAL = (FROM_FILE, "off", "on")
GENERIC_OHMS_HINT = "0.5mOhm"      # what the empty value field hints: the built-in generic terminal sheet (settings.GENERIC_TERMINAL_SHEET_OHMS)


def generic_ohms_problem(text: str) -> Optional[str]:
    """Why the generic terminal sheet's value `text` can't be used (not a number, negative), else None; empty is fine
    (the settings file's value stands), 0 too (perfect terminals: nothing generic is used, so no note)."""
    if not text.strip():
        return None
    problems: list[str] = []
    # settings._sheet_ohms refuses a negative, unreadable or NaN value and one above 0.1 Ω/□ (a missing unit)
    _sheet_ohms(text.strip(), "Terminal sheet value", problems)
    if problems and "write the unit" in problems[0]:     # read, but far too large: the unit is missing
        return problems[0].replace("Terminal sheet value", "The value", 1)
    if problems:
        return (f"'{text.strip()}' is not a sheet resistance: write a number of ohms per square, e.g. 0.5mOhm "
                "(0 is a perfect terminal)")
    return None
QUALITY = (FROM_FILE, "draft", "normal", "fine")
# the electro-thermal coupling (analysis/electrothermal.py): on or off, its most rounds and its tolerance, each from the
# settings file (thermal.electrothermal, _rounds, _tolerance) unless set here for this computer
ELECTROTHERMAL = (FROM_FILE, "off", "on")
ET_ROUNDS = (FROM_FILE,) + tuple(str(n) for n in range(1, 11))
ET_TOLERANCE = (FROM_FILE, "0.5 %", "1 %", "2 %", "5 %")
# Current capacity's temperature limit (thermal.capacity_c, by default thermal.max_c) for this computer (the user:
# "expose the thermal capacity limit as setting under preferences")
CAPACITY_LIMIT = (FROM_FILE, "85 °C", "100 °C", "105 °C", "110 °C", "125 °C", "150 °C")
# where the board cools (thermal.ambient_c, orientation, convection, airspeed, h_top, h_bottom, radiation) for this
# computer, each from the settings file unless set here (the user: "expose the thermal settings in preferences")
AMBIENT = (FROM_FILE, "20 °C", "25 °C", "30 °C", "35 °C", "40 °C", "45 °C", "50 °C", "55 °C", "60 °C", "70 °C",
           "85 °C")
ORIENTATION = (FROM_FILE, "horizontal", "vertical")
CONVECTION = (FROM_FILE, "natural", "forced", "fixed")
AIRSPEED = (FROM_FILE, "0.5 m/s", "1 m/s", "1.5 m/s", "2 m/s", "3 m/s", "4 m/s", "5 m/s", "7 m/s", "10 m/s")
H_FIXED = (FROM_FILE, "2 W/m²K", "5 W/m²K", "8 W/m²K", "10 W/m²K", "15 W/m²K", "20 W/m²K", "30 W/m²K", "50 W/m²K",
           "75 W/m²K", "100 W/m²K")
RADIATION = (FROM_FILE, "on", "off")
# Run checks' checks the user can switch off (the user: "expose the settings ... under Preferences. Make sure the user
# can enable/disable each of the settings as needed; default enabled"): (ui.json key, label, the check ids it covers
# (core/issues.CHECKS), tooltip). Off: their issues are left out of Run checks and Simulate (Config.checks_off).
CHECK_TOGGLES = (
    ("check_gap_crossing", "Gaps and splits", ("gap_crossing",),
     "a signal path's track crossing a gap or a split in its reference plane (error)"),
    ("check_off_plane", "Off a plane", ("off_plane", "no_reference"),
     "a track running without a reference plane under it (warning), or on a layer with no plane next to it at all "
     "(error)"),
    ("check_edge_proximity", "Plane edges", ("edge_proximity",),
     "a track running close to the edge of its reference plane (warning)"),
    ("check_reference_net", "Non-ground reference", ("reference_net",),
     "a track referenced to a plane that is not ground (info)"),
    ("check_layer_change_stitch", "Layer change: stitching", ("layer_change_stitch",),
     "a layer change with the same reference net on both sides but no return via close by (error)"),
    ("check_layer_change_decap", "Layer change: capacitor", ("layer_change_decap",),
     "a layer change between different reference nets with no decoupling capacitor close by (warning)"),
    ("check_clearance_voltage", "Voltage spacing", ("clearance_voltage",),
     "copper of two nets closer than IPC-2221B asks for their voltage difference (error); off, it is not run "
     "(the slowest of the checks on a big board)"),
    ("check_cap_voltage", "Capacitor ratings", ("cap_voltage",),
     "a capacitor's voltage over its derated rating (warning)"),
    ("check_esd_protection", "ESD at connectors", ("esd_protection",),
     "a connector's pins with no ESD / TVS part on their nets within the distance below (info; a warning for the "
     "board's safety.esd_connectors)"),
    ("check_diff_pairs", "Differential pairs", ("diff_impedance", "diff_skew"),
     "the Signal integrity tab's pairs: impedance outside the target and skew over the limit (warnings)"),
    ("check_impedance", "Impedance targets", ("impedance",),
     "a net's characteristic impedance outside its target along part of its tracks (warning)"),
)
# what each check is based on: a standard, a source, or an assumption of docs/REFERENCES.md (A..), shown beside it
# as links that open the help's References section at that entry (the user: "add the standards used to judge these
# options ... add reference to the assumptions with clickable links that open the doc and jump to the section")
CHECK_BASIS = {
    "check_gap_crossing": ("Johnson 1993", "A26"),
    "check_off_plane": ("A59", "Johnson 1993"),
    "check_edge_proximity": ("Johnson 1993", "A26"),
    "check_reference_net": ("A60",),
    "check_layer_change_stitch": ("A26",),
    "check_layer_change_decap": ("A26",),
    "check_clearance_voltage": ("IPC-2221B",),
    "check_cap_voltage": ("A61",),
    "check_esd_protection": ("A62",),
    "check_diff_pairs": ("Paul 2008", "A33"),
    "check_impedance": ("Paul 2008",),
}
ESD_MM_MIN, ESD_MM_MAX = 0.5, 100.0       # the ESD search distance in Preferences (SafetySettings.esd_mm: 10 mm)
# Voltage spacing's solder mask (SafetySettings.solder_mask): the list's text -> the value ("" the settings file's)
SOLDER_MASK = {"From the settings file": "", "Counts as coating (IPC-2221B B4)": "ipc",
               "Left out (bare copper)": "bare"}
GAP = 6                  # the dialog's spacing unit (DIP): rows and labels one apart, groups and margins two
MIN_PANE_DIP = 200       # the scrolled pane of groups is never shorter (the dialog's minimum height)


def remember(ctrl: wx.CheckBox, key: str) -> None:
    """A checkbox that keeps its state for next time (ui.json): its saved value now, every change saved (bound
    after the control's own handler, so it runs first and lets that one run too)."""
    saved = theme.prefs().get(key)
    if isinstance(saved, bool):
        ctrl.SetValue(saved)

    def save(evt):
        """Store the new state and let the control's own handler run too."""
        theme.save_prefs(**{key: ctrl.GetValue()})
        evt.Skip()
    ctrl.Bind(wx.EVT_CHECKBOX, save)


def overrides(prefs: dict) -> dict:
    """The analysis and thermal settings this computer's preferences replace (an empty dict: the file's)."""
    p = defaults(prefs)
    out = {}
    if p["threads"] != FROM_FILE:
        out["threads"] = "auto" if p["threads"] == "auto" else int(p["threads"])
    if p["gpu"] != FROM_FILE:
        out["gpu"] = p["gpu"]
    if p["sparse"] != FROM_FILE:
        out["sparse"] = p["sparse"]
    if p["plane_screening"] != FROM_FILE:
        out["plane_screening"] = p["plane_screening"] == "on"
    if p["generic_terminal"] != FROM_FILE:
        out["generic_terminal_sheet"] = p["generic_terminal"] == "on"
    if p["generic_terminal"] != "off":
        # the generic terminal sheet's value for this computer, only when the text reads (else the file's / the
        # built-in 0.5 mOhm stays); nothing to set while it is off
        problems: list[str] = []
        ohms = _sheet_ohms(p["generic_terminal_ohms"], "generic terminal sheet", problems)
        if not problems and p["generic_terminal_ohms"].strip():        # empty: the file's value stands
            out["generic_terminal_sheet_ohms"] = ohms
    if p["all_cores"]:
        out["all_cores"] = True
    return out


def resolution_label(factor: int, cell_mm: Optional[float] = None) -> str:
    """'4×  (0.21 × 0.21 mm)': a Resolution entry, with its cell size once a Simulate has shown it."""
    text = f"{factor}×" + (" standard" if factor == 1 else "")
    return text + (f"  ({cell_mm:.2f} × {cell_mm:.2f} mm)" if cell_mm is not None else "")


ARROW_MIN_MM, ARROW_MAX_MM = 0.01, 0.3      # line widths of the arrows drawn on the board (the user's defaults)


def return_colour(prefs: dict) -> str:
    """The heatmaps' return-current arrow colour: the preference when it is a #rrggbb colour, else the default
    (results.vectors.RETURN_ARROW_COLOUR)."""
    import re
    from ..results.vectors import RETURN_ARROW_COLOUR
    v = str(prefs.get("return_arrow_colour") or "")
    return v.lower() if re.fullmatch(r"#[0-9a-fA-F]{6}", v) else RETURN_ARROW_COLOUR


def _arrow_range(prefs: dict) -> dict:
    """The board arrows' thinnest and thickest line (mm), each from 0.001 to 2 mm (else its default), the thickest
    at least the thinnest."""
    def mm(key, default):
        """A width from the preferences, or the default when missing or out of range."""
        v = prefs.get(key)
        return float(v) if isinstance(v, (int, float)) and 0.001 <= v <= 2.0 else default
    lo, hi = mm("arrow_min_mm", ARROW_MIN_MM), mm("arrow_max_mm", ARROW_MAX_MM)
    return {"arrow_min_mm": min(lo, hi), "arrow_max_mm": max(lo, hi)}


CONTOUR_LINE_MM, CONTOUR_INDEX_MM = 0.04, 0.1   # Draw contours on board: the lines and the index lines (1, 10, 100)


def _contour_widths(prefs: dict) -> dict:
    """The board contours' line widths (mm): the ordinary lines and the index lines, each from 0.001 to 2 mm (else
    its default)."""
    def mm(key, default):
        """A width from the preferences, or the default when missing or out of range."""
        v = prefs.get(key)
        return float(v) if isinstance(v, (int, float)) and 0.001 <= v <= 2.0 else default
    return {"contour_line_mm": mm("contour_line_mm", CONTOUR_LINE_MM),
            "contour_index_mm": mm("contour_index_mm", CONTOUR_INDEX_MM)}


KICAD_ZOOM_MAX = 6      # the Preferences' "Zoom out in KiCad": KiCad's zoom-out steps after the fit, 0 to this


def _kicad_zoom(prefs: dict) -> int:
    """KiCad's zoom-out steps after fitting an item (0 to KICAD_ZOOM_MAX), else 0. The millimetre setting before it
    (kicad_zoom_mm) is not carried over: its numbers meant something else."""
    v = prefs.get("kicad_zoom_steps")
    return int(v) if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= KICAD_ZOOM_MAX else 0


def _esd_mm(prefs: dict) -> float:
    """The ESD / TVS search distance (mm, ESD_MM_MIN to ESD_MM_MAX), else SafetySettings' 10 mm."""
    from ..config.settings import SafetySettings
    v = prefs.get("esd_mm")
    return float(v) if isinstance(v, (int, float)) and ESD_MM_MIN <= v <= ESD_MM_MAX else SafetySettings.esd_mm


def checks_off(prefs: dict) -> frozenset:
    """The check ids (core/issues.CHECKS) whose tick box in Preferences is off."""
    p = defaults(prefs)
    return frozenset(c for key, _label, checks, _tip in CHECK_TOGGLES if not p[key] for c in checks)


def with_checks(cfg, prefs: dict):
    """The settings with this computer's check choices: the checks switched off (Config.checks_off), the ESD
    search distance (safety.esd_mm, which Preferences replaces) and Voltage spacing's solder mask when one is chosen
    (safety.solder_mask; "From the settings file" keeps the board's). The same object when nothing changes."""
    from dataclasses import replace
    off, esd = checks_off(prefs), _esd_mm(prefs)
    mask = defaults(prefs)["solder_mask"] or (cfg.safety.solder_mask if cfg is not None else "ipc")
    if cfg is None or (cfg.checks_off == off and cfg.safety.esd_mm == esd and cfg.safety.solder_mask == mask):
        return cfg
    return replace(cfg, checks_off=off, safety=replace(cfg.safety, esd_mm=esd, solder_mask=mask))


def thermal_overrides(p: dict) -> dict:
    """The thermal settings Preferences set for this computer (`p`: defaults()), as Config.thermal fields: the
    electro-thermal coupling, its rounds and tolerance, Current capacity's limit, and where the board cools (ambient,
    orientation, convection, air speed, fixed coefficients, radiation); those "From the settings file" are left
    out."""
    out = {}
    if p["electrothermal"] != FROM_FILE:
        out["electrothermal"] = p["electrothermal"] == "on"
    if p["et_rounds"] != FROM_FILE:
        out["electrothermal_rounds"] = int(p["et_rounds"])
    if p["et_tolerance"] != FROM_FILE:
        out["electrothermal_tolerance"] = float(p["et_tolerance"].rstrip(" %")) / 100.0
    if p["capacity_limit"] != FROM_FILE:
        out["capacity_c"] = float(p["capacity_limit"].split()[0])        # "125 °C"
    # where the board cools: each value's number is the first word of its choice ("2 m/s", "10 W/m²K", "40 °C")
    if p["ambient"] != FROM_FILE:
        out["ambient_c"] = float(p["ambient"].split()[0])
    if p["orientation"] != FROM_FILE:
        out["orientation"] = p["orientation"]
    if p["convection"] != FROM_FILE:
        out["convection"] = p["convection"]
    if p["airspeed"] != FROM_FILE:
        out["airspeed"] = float(p["airspeed"].split()[0])
    if p["h_top"] != FROM_FILE:
        out["h_top"] = float(p["h_top"].split()[0])
    if p["h_bottom"] != FROM_FILE:
        out["h_bottom"] = float(p["h_bottom"].split()[0])
    if p["radiation"] != FROM_FILE:
        out["radiation"] = p["radiation"] == "on"
    return out


def generic_choice(v) -> str:
    """The Terminal sheet choice from a ui.json value: one of GENERIC_TERMINAL, or a tick of the older dialog (true:
    "on"; false, the old default, meant "the settings file's", so FROM_FILE)."""
    if v in GENERIC_TERMINAL:
        return v
    return "on" if v is True else FROM_FILE


def defaults(prefs: dict) -> dict:
    """The preferences with their defaults filled in."""
    from ..analysis.simulate import RESOLUTIONS
    vias = prefs.get("max_vias")
    return {"resolution": prefs.get("resolution", 1) if prefs.get("resolution", 1) in RESOLUTIONS else 1,
            "threads": str(prefs.get("threads")) if str(prefs.get("threads")) in THREADS else FROM_FILE,
            "gpu": prefs.get("gpu") if prefs.get("gpu") in GPU else FROM_FILE,
            "sparse": prefs.get("sparse") if prefs.get("sparse") in SPARSE else FROM_FILE,
            "plane_screening": prefs.get("plane_screening") if prefs.get("plane_screening") in PLANE_SCREENING
            else FROM_FILE,
            "generic_terminal": generic_choice(prefs.get("generic_terminal")),
            "generic_terminal_ohms": str(prefs.get("generic_terminal_ohms") or ""),
            "all_cores": bool(prefs.get("all_cores", False)),
            "thermal_quality": prefs.get("thermal_quality") if prefs.get("thermal_quality") in QUALITY else FROM_FILE,
            "electrothermal": prefs.get("electrothermal") if prefs.get("electrothermal") in ELECTROTHERMAL
            else FROM_FILE,
            "et_rounds": prefs.get("et_rounds") if prefs.get("et_rounds") in ET_ROUNDS else FROM_FILE,
            "et_tolerance": prefs.get("et_tolerance") if prefs.get("et_tolerance") in ET_TOLERANCE else FROM_FILE,
            "capacity_limit": prefs.get("capacity_limit") if prefs.get("capacity_limit") in CAPACITY_LIMIT
            else FROM_FILE,
            **{k: prefs.get(k) if prefs.get(k) in choices else FROM_FILE
               for k, choices in (("ambient", AMBIENT), ("orientation", ORIENTATION), ("convection", CONVECTION),
                                  ("airspeed", AIRSPEED), ("h_top", H_FIXED), ("h_bottom", H_FIXED),
                                  ("radiation", RADIATION))},
            "via_markers": bool(prefs.get("via_markers", True)),
            "max_vias": vias if isinstance(vias, int) and vias > 0 else None,
            "outlines": bool(prefs.get("outlines", False)),
            # the references came with the outlines before they had a switch of their own
            "names": bool(prefs.get("names", prefs.get("outlines", False))),
            "terminals": bool(prefs.get("terminals", False)),
            "return_arrow_colour": return_colour(prefs),
            "author": str(prefs.get("author", "") or ""),
            "company": str(prefs.get("company", "") or ""),
            "history": bool(prefs.get("history", True)),
            "history_report": bool(prefs.get("history_report", True)),
            **_arrow_range(prefs),
            **_contour_widths(prefs),
            "kicad_zoom_steps": _kicad_zoom(prefs),
            **{key: bool(prefs.get(key, True)) for key, *_ in CHECK_TOGGLES},
            "esd_mm": _esd_mm(prefs),
            "solder_mask": prefs.get("solder_mask") if prefs.get("solder_mask") in ("ipc", "bare") else "",
            "compute": "server" if prefs.get("compute") == "server" else "local",
            "server": str(prefs.get("server", "") or ""),
            "server_key": str(prefs.get("server_key", "") or ""),
            "theme": prefs.get("theme", "system") if prefs.get("theme") in theme.THEMES else "system"}


COMPUTE = ("This computer", "A GroundTruth compute server")
def compute_server(prefs: dict) -> Optional[tuple[str, str]]:
    """(address, access key) when the preferences send the analyses to a compute server, else None."""
    p = defaults(prefs)
    return (p["server"], p["server_key"]) if p["compute"] == "server" else None


class PreferencesDialog(wx.Dialog):
    """cell_mm: the 1× cell of the last Simulate's coarsest model (None before one): each Resolution entry shows
    its own."""

    def __init__(self, parent, prefs: dict, cell_mm: Optional[float] = None, past_jobs=None):
        """The dialog with `prefs` (ui.json; missing entries at their defaults) in its controls, in groups of
        label/control rows laid out in two columns on a pane that scrolls when the screen is shorter than the
        dialog (the user, on a laptop: "settings space is tight. make it a double row and add some vertical scroll
        bars for smaller screens"). Nothing is saved here: the caller reads values() after OK; except the past
        jobs' password, saved when it is set (only its hash, jobs_password). past_jobs: the window's (count(),
        clear() -> number cleared) of the Server jobs tab's past jobs, for Clear past jobs (None: greyed)."""
        self.past_jobs = past_jobs
        super().__init__(parent, title="Preferences", style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        from ..analysis.simulate import RESOLUTION_MIN_MM, RESOLUTIONS
        p = defaults(prefs)
        gap = self.FromDIP(GAP)
        root = wx.BoxSizer(wx.VERTICAL)
        intro = wx.StaticText(self, label="Your settings on this computer, for every board. A board's own settings "
                                          "(nets, converters, rules) are in its settings file. Hover over a setting "
                                          "for what it does.")
        intro.SetName("muted")
        root.Add(intro, 0, wx.LEFT | wx.RIGHT | wx.TOP, 2 * gap)
        root.AddSpacer(gap)

        # the groups sit in two columns on a scrolled pane; the columns share the width equally
        pane = wx.ScrolledWindow(self, style=wx.VSCROLL)
        pane.SetScrollRate(0, self.FromDIP(20))
        columns = wx.BoxSizer(wx.HORIZONTAL)
        cols = {"left": wx.BoxSizer(wx.VERTICAL), "right": wx.BoxSizer(wx.VERTICAL)}
        columns.Add(cols["left"], 1, wx.EXPAND | wx.LEFT, 2 * gap)
        columns.Add(cols["right"], 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 2 * gap)
        boxes = {}                          # grid -> the static box it sits in (its rows' parent)
        labels: dict[str, list] = {"left": [], "right": []}     # per column, to line their controls up

        def group(title: str, side: str) -> wx.FlexGridSizer:
            """A titled box with a two-column grid (labels, controls), added to the `side` column."""
            box = wx.StaticBoxSizer(wx.VERTICAL, pane, title)
            grid = wx.FlexGridSizer(2, gap, 2 * gap)
            grid.AddGrowableCol(1)
            box.Add(grid, 1, wx.EXPAND | wx.ALL, gap)
            cols[side].Add(box, 0, wx.EXPAND | wx.BOTTOM, 2 * gap)
            boxes[id(grid)] = (box.GetStaticBox(), side)
            return grid

        def row(grid, label: str, ctrl, tip: str, extra=()):
            """A label and its control in `grid`, both with the explanation as tooltip, and `extra` windows after
            the control on the same line (a check's basis links). All belong to the group's static box: wx 3.3
            wants a StaticBoxSizer's items to be children of its box (it logs every other one as an error)."""
            sb, side = boxes[id(grid)]
            ctrl.Reparent(sb)
            text = wx.StaticText(sb, label=label)
            text.SetToolTip(tip)
            ctrl.SetToolTip(tip)
            labels[side].append(text)
            grid.Add(text, 0, wx.ALIGN_CENTER_VERTICAL)
            if not extra:
                grid.Add(ctrl, 1, wx.EXPAND)
                return
            line = wx.BoxSizer(wx.HORIZONTAL)
            line.Add(ctrl, 0, wx.ALIGN_CENTER_VERTICAL)
            for w in extra:
                w.Reparent(sb)
                line.Add(w, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, gap)
            grid.Add(line, 1, wx.EXPAND)

        sim = group("Simulation", "left")
        self.resolution = wx.Choice(self, choices=[
            resolution_label(r, None if cell_mm is None else max(cell_mm / math.sqrt(r), RESOLUTION_MIN_MM))
            for r in RESOLUTIONS])
        self.resolution.SetSelection(RESOLUTIONS.index(p["resolution"]))
        row(sim, "Resolution", self.resolution,
            "every model gets this many times the nodes, its cells 1/√ of that in size (the sizes in brackets are "
            "the coarsest model's of the last Simulate of this board, shown once one has run; smaller model regions "
            "get finer cells). Memory and time grow about as "
            "much as the nodes: 2× to 4× on a laptop, 8× and up on a machine with lots of memory; short of memory, "
            "Simulate works around it and finishes. A supply rail's PDN model is built at 2 at least. Sharper map "
            "gives what was simulated 4× the nodes. Applies from the next Simulate.")
        self.threads = wx.Choice(self, choices=list(THREADS))
        self.threads.SetStringSelection(p["threads"])
        row(sim, "Solver threads", self.threads,
            "how many models are solved at once: auto = the physical cores (at most 4). More is faster on a big "
            "machine but needs a model's memory each; fewer keeps a busy laptop responsive and within its memory. "
            "From the settings file: its analysis.threads.")
        self.gpu = wx.Choice(self, choices=list(GPU))
        self.gpu.SetStringSelection(p["gpu"])
        row(sim, "GPU", self.gpu,
            "the solver's iterations on a graphics card (PyTorch with CUDA or AMD ROCm, see Help): auto uses one if this "
            "computer has one, on refuses to run without it, off never uses it. From the settings file: its "
            "analysis.gpu.")
        self.sparse = wx.Choice(self, choices=list(SPARSE))
        self.sparse.SetStringSelection(p["sparse"])
        row(sim, "Sparse solver", self.sparse,
            "the factorisation behind every solve: auto takes Apple Accelerate on a Mac and Intel MKL PARDISO on "
            "Windows when it is installed, else SuperLU (always there). The faster ones factorise 10-50x quicker in "
            "less memory; the results are the same to the solver's tolerance. From the settings file: its "
            "analysis.sparse (auto when not set).")
        # Plane screening: a choice with an info button that opens the help at its section (the user, 2026-11-05:
        # "make it switchable, default off ... add an info icon that opens the help beside the switch")
        screening_holder = wx.Panel(self)
        ss = wx.BoxSizer(wx.HORIZONTAL)
        self.plane_screening = wx.Choice(screening_holder, choices=list(PLANE_SCREENING))
        self.plane_screening.SetStringSelection(p["plane_screening"])
        screening_info = info_button(screening_holder, "What plane screening does and what it costs",
                                     "screening")
        self.plane_screening_info = screening_info
        ss.Add(self.plane_screening, 0, wx.ALIGN_CENTER_VERTICAL)
        ss.Add(screening_info, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, self.FromDIP(6))
        screening_holder.SetSizer(ss)
        row(sim, "Plane screening", screening_holder,
            "a plane with other planes on both sides (ground / power / ground) as two face sheets, so it screens one "
            "side from the other at high frequency: right where one sheet per layer reads 7-27 % off, but a "
            "board-wide solve on a multi-layer board takes about 1.1 times as long. Off: the one sheet per layer "
            "(a little faster). From the settings file: its analysis.plane_screening (on when not set); the command line's "
            "--plane-screening replaces it too. Press (i) for the help.")
        # the generic terminal sheet: on / off / the file's, and its value (analysis.generic_terminal_sheet [A141])
        gen_holder = wx.Panel(self)
        gs = wx.BoxSizer(wx.HORIZONTAL)
        self.generic_terminal = wx.Choice(gen_holder, choices=list(GENERIC_TERMINAL))
        self.generic_terminal.SetStringSelection(p["generic_terminal"])
        # the value means nothing while the sheet is off: greyed then
        self.generic_terminal.Bind(wx.EVT_CHOICE, lambda e: (e.Skip(), self._generic_value_enabled()))
        self.generic_terminal_ohms = wx.TextCtrl(gen_holder, value=p["generic_terminal_ohms"],
                                                 size=self.FromDIP(wx.Size(100, -1)))
        self.generic_terminal_ohms.SetHint(GENERIC_OHMS_HINT)
        # a value marked red on OK loses the mark as soon as it is edited
        self.generic_terminal_ohms.Bind(wx.EVT_TEXT, self._clear_generic_mark)
        gs.Add(self.generic_terminal, 0, wx.ALIGN_CENTER_VERTICAL)
        gs.Add(self.generic_terminal_ohms, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, self.FromDIP(6))
        self._generic_value_enabled()
        gs.Add(wx.StaticText(gen_holder, label="Ω/□"), 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, self.FromDIP(4))
        # its (i): what is assumed and what Off does, in the help (like Plane screening's)
        self.generic_terminal_info = info_button(gen_holder, "The generic Terminal Sheet Resistance: what is assumed "
                                                 "for parts without their own", "terminalsheet")
        gs.Add(self.generic_terminal_info, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, self.FromDIP(6))
        gen_holder.SetSizer(gs)
        # named as the part field is (the user looked for "Terminal Sheet Resistance" and did not find "Terminal sheet")
        row(sim, "Generic terminal R", gen_holder,
            "the generic terminal sheet for parts without their own Terminal Sheet Resistance / Terminal Metal field. "
            "On: each such part's terminals get this sheet resistance (empty: the settings file's value, else "
            "0.5 mOhm per square, an ESTIMATE of a typical SMD part's end cap with its solder; 0 means perfect "
            "terminals, nothing generic), so its pads' copper shares the current with the terminal as on a real "
            "board. Off: such a terminal is a perfect plate, which takes the current within about 0.1 mm of the "
            "pad's edge and leaves the pad's copper dark (not physical; shows which parts lack a value). A part's "
            "own field, 0 included, always wins, and the results and the report say which parts got the generic "
            "value. From the settings file: its analysis.generic_terminal_sheet (on when not set); the command "
            "line's --generic-terminal-sheet replaces it too.")
        # "Use all cores": opt-in, with an info button on what it costs (the user: "make it an opt-in 'use all
        # cores' setting. and add an info icon to explain its potential issues")
        holder = wx.Panel(self)
        hs = wx.BoxSizer(wx.HORIZONTAL)
        self.all_cores = wx.CheckBox(holder, label="Use every core (faster on big machines)")
        self.all_cores.SetValue(p["all_cores"])
        # the help's section, like Plane screening's (i) (the user: "remove that [message box] and put text
        # into our help like plane screening is. make sure that applies to all info icons")
        info = info_button(holder, "What 'Use all cores' changes, and its potential issues", "allcores")
        self.all_cores_info = info
        hs.Add(self.all_cores, 0, wx.ALIGN_CENTER_VERTICAL)
        hs.Add(info, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, self.FromDIP(6))
        holder.SetSizer(hs)
        row(sim, "All cores", holder,
            "Solver threads 'auto' uses every physical core (not at most 4) and the refinement solves several "
            "frequencies at once while cores would idle; off: the same result on every computer. Press (i) for its "
            "potential issues.")

        comp = group("Compute server", "left")
        self.compute = wx.Choice(self, choices=list(COMPUTE))
        self.compute.SetSelection(1 if p["compute"] == "server" else 0)
        row(comp, "Run analyses on", self.compute,
            "Simulate, Suggest fixes, Check in Simulate, Compare what-if, Thermal and Current capacity run on this "
            "computer, or on a powerful PC on the local network running 'groundtruth serve' (see Help). The board is "
            "still read here, and the results show here as usual. If the server can't be reached you are asked "
            "whether to run the job here instead.")
        self.server = wx.TextCtrl(self, value=p["server"])
        self.server.SetHint("e.g. 192.0.2.20 or bigpc:8765")
        row(comp, "Server address", self.server, "the compute server's name or IP address on the local network, "
                                                 "optionally :port (default 8765)")
        # masked, with an eye that shows it after Windows Hello (or this computer's password) says it is the user
        # (ui/secret_field.py; the user: "add an eye icon to display the server key ... guard it behind windows hello")
        from .secret_field import SecretField
        self.server_key = SecretField(self, p["server_key"])
        row(comp, "Access key", self.server_key,
            "the key the server's window shows when it starts (groundtruth_server.cmd). Every job and result is "
            "signed with it; kept in this computer's ui.json. The eye shows it after Windows Hello verifies you "
            "(without Windows Hello: this computer's administration password, set in Server administration…)")
        self.test = wx.Button(self, label="Test connection")
        row(comp, "Connection", self.test, "ask the server for its version, GPUs, memory and queue")
        self.test.Bind(wx.EVT_BUTTON, self.on_test)
        self.find = wx.Button(self, label="Find servers")
        row(comp, "On this network", self.find,
            "list the compute servers on the local network that use this access key (the cluster's lead first) and "
            "pick one for the address. Servers on another subnet aren't found: type their address")
        self.find.Bind(wx.EVT_BUTTON, self.on_find)
        # everything guarded by this computer's administration password in one window (ui/server_admin.py; the
        # user: "put everything in one new window maybe combined with the installation so all password protected
        # stuff is contained in there"): server versions and updates, options, how long results are kept, past jobs
        self.admin = wx.Button(self, label="Server administration…")
        row(comp, "Administration", self.admin,
            "versions and updates of the servers, their optional packages, how long they keep results, clearing "
            "past jobs, and the administration password that guards all of these (asked when it opens)")
        self.admin.Bind(wx.EVT_BUTTON, lambda e: self.on_admin())

        def server_fields(_=None):
            """The address and key only matter for the server."""
            on = self.compute.GetSelection() == 1
            for ctrl in (self.server, self.server_key, self.test, self.find):
                ctrl.Enable(on)
        self.compute.Bind(wx.EVT_CHOICE, server_fields)
        server_fields()

        therm = group("Thermal", "left")
        self.thermal_quality = wx.Choice(self, choices=list(QUALITY))
        self.thermal_quality.SetStringSelection(p["thermal_quality"])
        row(therm, "Quality", self.thermal_quality,
            "the thermal mesh: draft is quick, fine is detailed and needs more memory (the solve stops with a "
            "message above 60 % of this computer's memory). From the settings file: its thermal.quality.")
        self.electrothermal = wx.Choice(self, choices=list(ELECTROTHERMAL))
        self.electrothermal.SetStringSelection(p["electrothermal"])
        row(therm, "Electro-thermal", self.electrothermal,
            "on: after the first thermal solve the DC paths are solved again with the copper at its temperature "
            "(a hotter via or track is more resistive and gives current to cooler ones), then Thermal again, round "
            "after round until no path's loss or via's current moves by more than the tolerance; off: the copper at "
            "20 °C. From the settings file: its thermal.electrothermal (off unless set).")
        self.et_rounds = wx.Choice(self, choices=list(ET_ROUNDS))
        self.et_rounds.SetStringSelection(p["et_rounds"])
        row(therm, "Rounds at most", self.et_rounds,
            "the electro-thermal rounds before it stops, settled or not (each: one DC solve and one thermal solve). "
            "From the settings file: its thermal.electrothermal_rounds (3).")
        self.et_tolerance = wx.Choice(self, choices=list(ET_TOLERANCE))
        self.et_tolerance.SetStringSelection(p["et_tolerance"])
        row(therm, "Settled within", self.et_tolerance,
            "settled when no path's loss and no via's current (of its path's) moved more than this in a round. From "
            "the settings file: its thermal.electrothermal_tolerance (1 %).")
        self.capacity_limit = wx.Choice(self, choices=list(CAPACITY_LIMIT))
        self.capacity_limit.SetStringSelection(p["capacity_limit"])
        row(therm, "Capacity limit", self.capacity_limit,
            "Current capacity: the load current at which the hottest copper or part junction reaches this "
            "temperature. From the settings file: its thermal.capacity_c, else its thermal.max_c (105 °C).")
        # where the board cools (Thermal and Current capacity; the help's "What cooling is assumed")
        self.ambient = wx.Choice(self, choices=list(AMBIENT))
        self.ambient.SetStringSelection(p["ambient"])
        row(therm, "Ambient", self.ambient,
            "the air around the board (inside a warm housing: its inside temperature). From the settings file: its "
            "thermal.ambient_c (25 °C).")
        self.orientation = wx.Choice(self, choices=list(ORIENTATION))
        self.orientation.SetStringSelection(p["orientation"])
        row(therm, "Orientation", self.orientation,
            "how the board stands for natural convection: lying flat (horizontal) or on its edge (vertical). From "
            "the settings file: its thermal.orientation (horizontal).")
        self.convection = wx.Choice(self, choices=list(CONVECTION))
        self.convection.SetStringSelection(p["convection"])
        row(therm, "Convection", self.convection,
            "natural: still air, no fan (the flat-plate correlations); forced: air blowing along the board at the "
            "air speed below, blended with natural convection; fixed: your own coefficients below (from a "
            "measurement). From the settings file: its thermal.convection (natural).")
        self.airspeed = wx.Choice(self, choices=list(AIRSPEED))
        self.airspeed.SetStringSelection(p["airspeed"])
        row(therm, "Air speed", self.airspeed,
            "forced convection: the air's speed along the board. From the settings file: its thermal.airspeed "
            "(1 m/s).")
        self.h_top = wx.Choice(self, choices=list(H_FIXED))
        self.h_top.SetStringSelection(p["h_top"])
        row(therm, "h top", self.h_top,
            "fixed convection: the top face's heat-transfer coefficient. From the settings file: its "
            "thermal.h_top (10 W/m²K).")
        self.h_bottom = wx.Choice(self, choices=list(H_FIXED))
        self.h_bottom.SetStringSelection(p["h_bottom"])
        row(therm, "h bottom", self.h_bottom,
            "fixed convection: the bottom face's heat-transfer coefficient. From the settings file: its "
            "thermal.h_bottom (5 W/m²K).")
        self.radiation = wx.Choice(self, choices=list(RADIATION))
        self.radiation.SetStringSelection(p["radiation"])
        row(therm, "Radiation", self.radiation,
            "heat radiated from the faces (emissivity 0.9 on solder mask, 0.1 on bare copper). From the settings "
            "file: its thermal.radiation (on).")

        def cooling_fields(_evt=None):
            """Air speed only for forced convection, the fixed coefficients only for fixed (each also while the
            convection comes from the settings file, which may say either)."""
            c = self.convection.GetStringSelection()
            self.airspeed.Enable(c in (FROM_FILE, "forced"))
            self.h_top.Enable(c in (FROM_FILE, "fixed"))
            self.h_bottom.Enable(c in (FROM_FILE, "fixed"))
        self.convection.Bind(wx.EVT_CHOICE, cooling_fields)
        cooling_fields()

        maps = group("Heatmaps", "right")
        self.via_markers = wx.CheckBox(self, label="Mark the vias carrying the current (▲)")
        self.via_markers.SetValue(p["via_markers"])
        row(maps, "Via markers", self.via_markers,
            "the ▲ on every via with at least 1 % of the current, with its share from 5 % up; unticked: none "
            "(parts' ■ and issue circles stay). The checks look at every via either way.")
        self.vias_shown = wx.Choice(self, choices=list(VIAS_SHOWN))
        self.vias_shown.SetStringSelection(str(p["max_vias"]) if p["max_vias"] else "All")
        row(maps, "Vias shown", self.vias_shown, "at most this many via markers per map, the busiest first")
        self.via_markers.Bind(wx.EVT_CHECKBOX, lambda e: self.vias_shown.Enable(self.via_markers.GetValue()))
        self.vias_shown.Enable(p["via_markers"])
        self.outlines = wx.CheckBox(self, label="Draw every part's outline over the maps")
        self.outlines.SetValue(p["outlines"])
        row(maps, "Part outlines", self.outlines,
            "its courtyard, else its fabrication outline, else a box around its pads; top-side parts solid, "
            "bottom-side dashed")
        self.names = wx.CheckBox(self, label="Write every part's reference over the maps")
        self.names.SetValue(p["names"])
        row(maps, "Part names", self.names, "at the middle of its outline (also without the outlines)")
        self.terminals = wx.CheckBox(self, label="Add the current in the parts' terminals to the copper's")
        self.terminals.SetValue(p["terminals"])
        row(maps, "Terminal current", self.terminals,
            "a part with a Terminal Sheet Resistance (a FET's tab, an inductor's clip) carries some of its pad's "
            "current in its own metal; the maps show the copper only, which reads low under it with a sharp edge. "
            "Ticked, they show what flows there, copper and terminal together, in the copper's units. The figures, "
            "issues and Thermal stay the copper's.")
        self.return_colour = wx.ColourPickerCtrl(self, colour=wx.Colour(p["return_arrow_colour"]))
        row(maps, "Return current arrows", self.return_colour,
            "the colour of the arrows on the return current's copper (the ground of a power stage, a DC path or a "
            "load; the planes under a signal path); the current itself stays white. Also the report's maps")

        board = group("Drawing on the board", "right")
        why = ("Draw on board › Arrows: each arrow's line width follows the current density there, on the heatmap's "
               "log scale: the thickest at the result's peak, the thinnest three decades below it and lower")
        self.arrow_min = wx.SpinCtrlDouble(self, min=0.001, max=2.0, inc=0.01, initial=p["arrow_min_mm"])
        self.arrow_max = wx.SpinCtrlDouble(self, min=0.001, max=2.0, inc=0.01, initial=p["arrow_max_mm"])
        for ctrl in (self.arrow_min, self.arrow_max):
            ctrl.SetDigits(3)
        row(board, "Thinnest arrow line (mm)", self.arrow_min, why)
        row(board, "Thickest arrow line (mm)", self.arrow_max, why)
        self.contour_line = wx.SpinCtrlDouble(self, min=0.001, max=2.0, inc=0.01, initial=p["contour_line_mm"])
        self.contour_index = wx.SpinCtrlDouble(self, min=0.001, max=2.0, inc=0.01, initial=p["contour_index_mm"])
        for ctrl in (self.contour_line, self.contour_index):
            ctrl.SetDigits(3)
        row(board, "Contour line (mm)", self.contour_line,
            "Draw on board › Contours: the width of the contour lines (2, 5, 20, 50 ...)")
        row(board, "Index contour line (mm)", self.contour_index,
            "Draw on board › Contours: the width of the index lines, every decade (1, 10, 100 ...) or every fifth "
            "isotherm, drawn thicker like a map's index contours")
        self.kicad_zoom = wx.SpinCtrl(self, min=0, max=KICAD_ZOOM_MAX, initial=p["kicad_zoom_steps"])
        row(board, "Zoom out in KiCad (steps)", self.kicad_zoom,
            "when an issue, a map's marker, a cross-section's via bar or a current-density tile is shown in KiCad: "
            "KiCad fits the item to the view, then zooms out this many of its own steps (each about 1.6x) to show "
            "more of the board around it. 0: the fit alone (an item under 1 mm, such as a via, is zoomed out to "
            "about 1 mm first)")

        report = group("Report", "left")
        self.author = wx.TextCtrl(self, value=p["author"])
        row(report, "Author", self.author, "the exported report's 'Prepared by' (a board's own report.author wins)")
        self.company = wx.TextCtrl(self, value=p["company"])
        row(report, "Company", self.company, "the exported report's company (a board's own report.company wins)")

        hist = group("History", "right")
        self.history = wx.CheckBox(self, label="Keep every Simulate in the board's groundtruth\\history folder")
        self.history.SetValue(p["history"])
        row(hist, "Keep runs", self.history,
            "after each Simulate: a copy of the board as simulated (with unsaved edits; boards that did not change "
            "share one zipped copy), the settings, the results; listed and compared on the History tab. The folder "
            "is next to the board: groundtruth/history/")
        self.history_report = wx.CheckBox(self, label="With the report page")
        self.history_report.SetValue(p["history_report"])
        row(hist, "Report", self.history_report,
            "also the run's HTML report (as Export report writes it), made in the background after the results "
            "show: a few MB per run")
        self.history.Bind(wx.EVT_CHECKBOX, lambda e: self.history_report.Enable(self.history.GetValue()))
        self.history_report.Enable(p["history"])

        checks = group("Run checks", "right")
        self.checks = {}
        self.basis_links: dict[str, list[str]] = {}       # check key -> the references linked beside it
        # every check on or off at once (the user: "add select/de-select all"), above the checks
        all_row = wx.BoxSizer(wx.HORIZONTAL)
        self.checks_all = wx.Button(self, label="Select all")
        self.checks_none = wx.Button(self, label="Deselect all")
        all_row.Add(self.checks_all, 0, wx.RIGHT, gap)
        all_row.Add(self.checks_none, 0)
        holder = wx.Panel(self)
        for b in (self.checks_all, self.checks_none):
            b.Reparent(holder)
        holder.SetSizer(all_row)
        row(checks, "All checks", holder, "tick or untick every check below at once (OK saves it)")
        self.checks_all.Bind(wx.EVT_BUTTON, lambda e: self.set_all_checks(True))
        self.checks_none.Bind(wx.EVT_BUTTON, lambda e: self.set_all_checks(False))
        for key, label, _ids, tip in CHECK_TOGGLES:
            self.checks[key] = wx.CheckBox(self, label="Check")
            self.checks[key].SetValue(p[key])
            row(checks, label, self.checks[key], tip + ". Unticked: Run checks and Simulate leave it out on this "
                                                       "computer.", extra=self._basis_links(key))
        self.solder_mask = wx.Choice(self, choices=list(SOLDER_MASK))
        self.solder_mask.SetStringSelection(next(k for k, v in SOLDER_MASK.items() if v == p["solder_mask"]))
        row(checks, "Solder mask", self.solder_mask,
            "Voltage spacing: whether the solder mask counts as IPC-2221B's permanent polymer coating where it covers "
            "a gap (B4: 0.13 mm at 31-100 V), or is left out and all outer copper taken as bare (B2: 0.6 mm), as "
            "safety standards treat ordinary mask. From the settings file: the board's safety.solder_mask (else it "
            "counts). Replaces it on this computer (the command line keeps reading the file's)")
        spacing = self.checks["check_clearance_voltage"]
        spacing.Bind(wx.EVT_CHECKBOX, lambda e: self.solder_mask.Enable(spacing.GetValue()))
        self.solder_mask.Enable(p["check_clearance_voltage"])
        self.esd_mm = wx.SpinCtrlDouble(self, min=ESD_MM_MIN, max=ESD_MM_MAX, inc=0.5, initial=p["esd_mm"])
        self.esd_mm.SetDigits(1)
        row(checks, "ESD search distance (mm)", self.esd_mm,
            "ESD at connectors: an ESD / TVS part on a connector pin's net at most this far from the pin counts as "
            "its protection. Replaces the settings file's safety.esd_mm on this computer (the command line keeps "
            "reading the file's)")
        esd = self.checks["check_esd_protection"]
        esd.Bind(wx.EVT_CHECKBOX, lambda e: self.esd_mm.Enable(esd.GetValue()))
        self.esd_mm.Enable(p["check_esd_protection"])
        for box in self.checks.values():
            box.Bind(wx.EVT_CHECKBOX, lambda e: (self._all_checks_buttons(), e.Skip()))
        self._all_checks_buttons()

        look = group("Appearance", "right")
        self.theme = wx.Choice(self, choices=["System", "Light", "Dark"])
        self.theme.SetSelection(theme.THEMES.index(p["theme"]))
        row(look, "Theme", self.theme, "System follows the Windows app setting (light or dark); a new choice "
                                       "applies the next time GroundTruth opens")

        # every label of a column as wide as its widest: the controls of all its groups start on one line
        for texts in labels.values():
            w = max((t.GetBestSize().width for t in texts), default=0)
            for t in texts:
                t.SetMinSize((w, -1))
        pane.SetSizer(columns)
        root.Add(pane, 1, wx.EXPAND)
        root.Add(wx.StaticLine(self), 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 2 * gap)
        buttons = self.CreateStdDialogButtonSizer(wx.OK | wx.CANCEL)
        self.Bind(wx.EVT_BUTTON, self._on_ok, id=wx.ID_OK)
        root.Add(buttons, 0, wx.EXPAND | wx.ALL, 2 * gap)
        self.SetSizer(root)
        self._fit_to_screen(pane, columns, intro)
        theme.style_tree(self)

    def _on_ok(self, evt):
        """OK: refused with a message while the generic terminal sheet is not off and its value can't be read (a
        negative number, text); the field turns red until it is fixed."""
        text = self.generic_terminal_ohms.GetValue()
        problem = generic_ohms_problem(text) if self.generic_terminal.GetStringSelection() != "off" else None
        self.generic_terminal_ohms.SetBackgroundColour(wx.Colour(255, 190, 190) if problem else wx.NullColour)
        self.generic_terminal_ohms.Refresh()
        if problem:
            message_box(problem, "Terminal sheet: value not usable", wx.ICON_WARNING)
            self.generic_terminal_ohms.SetFocus()
            return
        evt.Skip()

    def _generic_value_enabled(self):
        """The generic terminal sheet's value field: usable unless the choice is "off"."""
        self.generic_terminal_ohms.Enable(self.generic_terminal.GetStringSelection() != "off")

    def _clear_generic_mark(self, evt):
        """The generic terminal sheet's value edited: drop the red mark an earlier OK gave it."""
        self.generic_terminal_ohms.SetBackgroundColour(wx.NullColour)
        self.generic_terminal_ohms.Refresh()
        evt.Skip()

    def _fit_to_screen(self, pane: wx.ScrolledWindow, columns: wx.Sizer, intro: wx.StaticText):
        """Size the dialog to show every group when the screen is tall enough, else as tall as the screen allows
        with the pane scrolling; never wider than the screen, never smaller than MIN_PANE_DIP tall."""
        area = wx.Display(max(wx.Display.GetFromWindow(self.GetParent()) if self.GetParent() else 0, 0)
                          ).GetClientArea()
        content = columns.GetMinSize()
        bar = wx.SystemSettings.GetMetric(wx.SYS_VSCROLL_X)
        width = min(content.width + bar, int(area.width * 0.95))
        intro.Wrap(width - self.FromDIP(4 * GAP))
        pane.SetVirtualSize(content)
        pane.SetMinSize((width, self.FromDIP(MIN_PANE_DIP)))
        self.Layout()
        chrome = self.GetSizer().GetMinSize().height - self.FromDIP(MIN_PANE_DIP)   # intro, line, buttons
        frame = self.GetSize().height - self.GetClientSize().height                 # title bar and border
        height = min(content.height + chrome + frame, int(area.height * 0.92))
        self.SetMinSize((min(width, area.width), self.FromDIP(MIN_PANE_DIP) + chrome + frame))
        self.SetSize((self.GetSizer().GetMinSize().width + self.GetSize().width - self.GetClientSize().width,
                      height))
        self.CentreOnParent()

    def _basis_links(self, key: str) -> list:
        """A check's basis (CHECK_BASIS) as links: "basis" in the muted colour, then one link per entry, each opening
        the help at its row of the References section; its tooltip is the entry's text from docs/REFERENCES.md."""
        import wx.adv
        from .help import reference_entry
        keys = CHECK_BASIS.get(key, ())
        if not keys:
            return []
        note = wx.StaticText(self, label="basis:")
        note.SetName("muted")
        out = [note]
        accent = theme.colour(theme.palette().accent)
        for ref in keys:
            link = wx.adv.HyperlinkCtrl(self, wx.ID_ANY, label=ref, url="",
                                        style=wx.adv.HL_ALIGN_LEFT | wx.NO_BORDER)
            for set_colour in (link.SetNormalColour, link.SetVisitedColour, link.SetHoverColour):
                set_colour(accent)
            link.SetToolTip(f"{ref}: {reference_entry(ref) or 'see References'}\n(click: open the help there)")
            # not skipped: the control would open its (empty) URL in the browser
            link.Bind(wx.adv.EVT_HYPERLINK, lambda e, r=ref: self.open_reference(r))
            out.append(link)
        self.basis_links[key] = [w.GetLabel() for w in out[1:]]
        return out

    def open_reference(self, ref: str):
        """A basis link: the help opens at that References entry (the window that opened the dialog shows it)."""
        parent = self.GetParent()
        if hasattr(parent, "show_reference"):
            parent.show_reference(ref)

    def set_all_checks(self, on: bool) -> None:
        """Select all / Deselect all: every Run checks box ticked or unticked, with what follows a box (the solder
        mask choice with Voltage spacing, the ESD distance with ESD at connectors) and the two buttons."""
        for box in self.checks.values():
            box.SetValue(on)
        self.solder_mask.Enable(on)
        self.esd_mm.Enable(on)
        self._all_checks_buttons()

    def _all_checks_buttons(self) -> None:
        """Select all greyed when every check is on, Deselect all when every one is off."""
        states = [box.GetValue() for box in self.checks.values()]
        self.checks_all.Enable(not all(states))
        self.checks_none.Enable(any(states))

    def on_admin(self):
        """Server administration…: the administration password, then its window (ui/server_admin.py), with the
        address and key as typed here now and the main window's past jobs."""
        from .server_admin import open_admin
        open_admin(self, lambda: (self.server.GetValue().strip(), self.server_key.GetValue().strip()),
                   self.past_jobs)

    def values(self) -> dict:
        """The dialog's choices, as ui.json entries (vias shown "all" is None: no limit)."""
        from ..analysis.simulate import RESOLUTIONS
        v = self.vias_shown.GetStringSelection()
        return {"resolution": RESOLUTIONS[self.resolution.GetSelection()],
                "threads": self.threads.GetStringSelection(),
                "gpu": self.gpu.GetStringSelection(),
                "sparse": self.sparse.GetStringSelection(),
                "plane_screening": self.plane_screening.GetStringSelection(),
                "generic_terminal": self.generic_terminal.GetStringSelection(),
                "generic_terminal_ohms": self.generic_terminal_ohms.GetValue().strip(),
                "all_cores": self.all_cores.GetValue(),
                "thermal_quality": self.thermal_quality.GetStringSelection(),
                "electrothermal": self.electrothermal.GetStringSelection(),
                "et_rounds": self.et_rounds.GetStringSelection(),
                "et_tolerance": self.et_tolerance.GetStringSelection(),
                "capacity_limit": self.capacity_limit.GetStringSelection(),
                **{k: getattr(self, k).GetStringSelection() for k in ("ambient", "orientation", "convection",
                                                                       "airspeed", "h_top", "h_bottom", "radiation")},
                "author": self.author.GetValue().strip(),
                "company": self.company.GetValue().strip(),
                "history": self.history.GetValue(),
                "history_report": self.history_report.GetValue(),
                **_arrow_range({"arrow_min_mm": self.arrow_min.GetValue(),
                                "arrow_max_mm": self.arrow_max.GetValue()}),
                **_contour_widths({"contour_line_mm": self.contour_line.GetValue(),
                                   "contour_index_mm": self.contour_index.GetValue()}),
                "kicad_zoom_steps": _kicad_zoom({"kicad_zoom_steps": self.kicad_zoom.GetValue()}),
                **{key: box.GetValue() for key, box in self.checks.items()},
                "esd_mm": _esd_mm({"esd_mm": self.esd_mm.GetValue()}),
                "solder_mask": SOLDER_MASK[self.solder_mask.GetStringSelection()],
                "via_markers": self.via_markers.GetValue(),
                "max_vias": int(v) if v.isdigit() else None,
                "outlines": self.outlines.GetValue(),
                "names": self.names.GetValue(),
                "terminals": self.terminals.GetValue(),
                "return_arrow_colour": return_colour(
                    {"return_arrow_colour": self.return_colour.GetColour().GetAsString(wx.C2S_HTML_SYNTAX)}),
                "compute": "server" if self.compute.GetSelection() == 1 else "local",
                "server": self.server.GetValue().strip(),
                "server_key": self.server_key.GetValue().strip(),
                "theme": theme.THEMES[self.theme.GetSelection()]}

    def on_test(self, _=None):
        """Test connection: the server's status, asked in a background thread (a dead address takes seconds),
        then shown in a message box."""
        address, key = self.server.GetValue(), self.server_key.GetValue()
        self.test.Disable()
        self.test.SetLabel("Testing…")
        import threading

        def ask():
            """(background) Ask the server; show the answer on the GUI thread."""
            from .. import build_version
            from ..remote.client import Remote
            from ..remote.protocol import code_id
            from .server_info import server_summary
            try:
                summary, text = server_summary(Remote(address, key).status(), code_id(), build_version()), ""
            except Exception as e:              # noqa: BLE001 - every failure is the answer here
                summary, text = None, str(e)
            wx.CallAfter(self._tested, address, summary, text)
        threading.Thread(target=ask, name="gt-test-server", daemon=True).start()

    def _tested(self, address: str, summary: Optional[dict], error: str):
        """(GUI thread) Show the test's answer (the dialog may be closed by now): the server laid out
        (ui/server_info.py), or why it could not be asked."""
        if self:
            self.test.Enable()
            self.test.SetLabel("Test connection")
        if summary is None:
            message_box(error, "Compute server: not reachable", wx.ICON_WARNING)
            return
        from .server_info import ServerInfoDialog
        dlg = ServerInfoDialog(self if self else None, address, summary)
        dlg.ShowModal()
        dlg.Destroy()

    def on_find(self, _=None):
        """Find servers: a query signed with the access key, broadcast on the local network (remote/cluster.py);
        only servers with this key answer. Asked in a background thread (it listens for two seconds)."""
        key = self.server_key.GetValue().strip()
        if not key:
            message_box("Enter the access key first: only the servers that use it answer (the key shows in the "
                          "server's window, or with install_server.cmd key on the server).", "Find servers",
                          wx.ICON_INFORMATION)
            return
        self.find.Disable()
        self.find.SetLabel("Searching…")
        import threading

        def ask():
            """(background) Ask the network; show the answers on the GUI thread."""
            import socket
            from ..remote.cluster import find_servers
            try:
                found, error = find_servers(key), ""
            except OSError as e:
                found, error = [], str(e)
            from ..remote.cluster import address_candidates, own_addresses, reachable
            try:
                own = own_addresses()
            except Exception:                           # noqa: BLE001 - only the order of the tries depends on it
                own = []
            for m in found:
                # its address: the one of those it announced that this computer reaches (the datagram's source may be
                # a virtual adapter's, the user saw build-pc at 172.20.0.1); then the host name when it leads there
                # (it survives a new DHCP address), else that address
                tries = address_candidates(m["address"], (m.get("info") or {}).get("addresses"), own)
                m["address"] = reachable(tries, m.get("port") or 8765) or tries[0]
                try:
                    m["name"] = m["host"] if socket.gethostbyname(str(m["host"])) == m["address"] else m["address"]
                except (OSError, UnicodeError):
                    m["name"] = m["address"]
            wx.CallAfter(self._found, found, error)
        threading.Thread(target=ask, name="gt-find-servers", daemon=True).start()

    def _found(self, found: list, error: str):
        """(GUI thread) List the servers found and put the one picked into the address field (the dialog may be
        closed by now)."""
        if not self:
            return
        self.find.Enable()
        self.find.SetLabel("Find servers")
        if not found:
            message_box((f"The search failed: {error}" if error else
                           "No compute server with this access key answered on this network.") +
                          "\n\nCheck the key, that the server runs (install_server.cmd status on it) and that this "
                          "computer is on the same subnet; a server elsewhere can still be used by its address.",
                          "Find servers", wx.ICON_WARNING)
            return
        from ..remote.protocol import DEFAULT_PORT

        def text(m: dict) -> str:
            """One server, for the list."""
            info = m.get("info") or {}
            gpus = ", ".join(info.get("gpus") or []) or "no GPU"
            role = "lead" if m.get("lead") == m.get("id") else ("member" if m.get("lead") else "standalone")
            return (f"{m.get('host')} ({m.get('address')}) — {role}, {info.get('cores', '?')} cores, "
                    f"{info.get('memory_gb', '?')} GB, {gpus}")
        dlg = wx.SingleChoiceDialog(self, "Compute servers with this access key (a cluster's jobs go to its lead):",
                                    "Find servers", [text(m) for m in found])
        try:
            if dlg.ShowModal() == wx.ID_OK:
                m = found[dlg.GetSelection()]
                port = int(m.get("port") or DEFAULT_PORT)
                self.server.SetValue(str(m.get("name") or m.get("address")) +
                                     ("" if port == DEFAULT_PORT else f":{port}"))
        finally:
            dlg.Destroy()
