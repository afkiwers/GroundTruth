"""Tier 2: solve the return current of each configured net and estimate its emission.

Two plane models per route, because the two jobs need very different resolution:

* fine model (route region + margin, grid pitch ≈ the trace height, inductive): where the return current
  flows next to the trace. Gives loop inductance vs. an ideal reference, heatmaps, the vias/parts that
  carry the return between layers and nets, and the detour issues. Solved at f0 and at the worst harmonic.
* cavity model (the whole board, coarser grid, plane-pair capacitance from the stackup's εr, thickness and
  tanδ): how displacement current and plane resonances change the loop's magnetic moment across the band.
  Shared by every route on the board. Solved at the route's own harmonics: a few log-spaced ones first, then
  more where the moment changes quickly (resonances). Calibrated to the fine model at f0.
  Truncating planes to a route region would create artificial cavity edges, hence the whole board.

With `analysis.plane_capacitance: false` only the fine model runs, at the harmonics.

Reference frequency: loop inductance, the ideal comparison and the board-wide offset are taken at
f_ref = max(f0, 1 MHz) [A20]. Below about 1 MHz the return still follows resistance rather than inductance, so a
DC-DC converter switching at 10 kHz is judged where its edges radiate, not at its fundamental.

Parallel: solves at different frequencies, for different routes and in the final per-route step are independent,
so they run in a thread pool (`analysis.threads`). SciPy's sparse LU, the FFTs and BLAS release the GIL; on a
4-core laptop four board-wide solves ran 2.3x faster than one after another, with identical results.

Emission: harmonic current on the line (driver resistance, line Z0/εeff, receiver load) × loop moment per
ampere → far-field estimate → CISPR 32 margin. Source keys in square brackets: docs/REFERENCES.md.
"""
from __future__ import annotations

import gc
import math
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from typing import Callable, Optional

import numpy as np
from shapely.geometry import LineString, MultiLineString, Point, box
from shapely.ops import unary_union

from ..components.models import model_pads
from ..config.settings import Config, NetSpec
from ..core.board import Board, Pad
from ..core.issues import Issue, dedupe, resolve_severity, sort_issues
from ..emi.radiation import emission_arrays, emission_table, floor_absorbed, limit_range
from ..emi.path import (PathAmp, PathBuffer, PathLine, PathLoad, PathPart, PathShunt, PathSource, amplified_path,
                        path_currents)
from ..emi.spectrum import analysis_band, microstrip, offset_stripline, trapezoid_at, trapezoid_harmonics
from ..geometry.copper import CopperMap, reference_layers
from ..geometry.shapes import arc_points
from ..rules.checks import CheckResult, run_checks
from ..solver.peec import (EPS0, GMRES_FIRST_ROWS, cache_value, gmres_restart, Branch, Grid, LidNode, PlaneLayer, PlanePair,
                           PlaneStack, RouteExcitation, Solution, SolverError, TraceSegment, build_grid,
                           set_via_plating, thread_budget, track_impedance, via_impedance)
from ..solver import gpu, peec, stats
from ..solver import sparse as sparse_solver
from .progress import Phases
from .pins import SOLDER_RHO, column_conductance, feed_layer, params_cache, segment_impedance, solder_span
from .route import SHUNT_KINDS, Route, RouteSegment, RouteVia, return_pad, shunt_parts, signal_nets  # noqa: F401
from .section import corridor_mm, route_section

MOUNT_L = 0.3e-9            # pad + escape inductance added to lumped parts (vias are modelled explicitly) [A21]
MAX_PART_BRANCHES = 8       # part_pairs (the PDN's source): spread over its pads as up to this many parallel branches
INJECT_MAX_MM = 3.0         # return pin must be within this distance of its net's copper
INJECT_FALLBACK_MM = 5.0    # ...or of any plane copper
GRID_MIN_MM, GRID_MAX_MM = 0.05, 0.25
RESOLUTION_MIN_MM = 0.02           # the finest cell a higher resolution goes to
RESOLUTIONS = (1, 2, 4, 8, 16, 20, 25)   # the plugin's Resolution choices: x the nodes of every model
CAVITY_MIN_MM = 0.25        # the cavity model never goes finer than this
IDEAL_STITCH_MM = 2.0       # stitching pitch of the ideal reference planes
IDEAL_NET = "ideal"
F_SOLVE_MAX = 6e9           # highest harmonic solved (CISPR 32 ends at 6 GHz)
LIMIT_F_MIN = 30e6          # lowest frequency with a radiated limit
REFINE_DB = 3.0             # solve between two harmonics whose loop moments differ by more than this
REFINE_OCTAVE_DB = 3.0      # ...or (with plane capacitance) that are far apart: an octave counts as 3 dB
REFINE_MARGIN_DB = 20.0     # ...unless the emission there stays this far below the warning level
WORST_SOLVED_LOG = 0.05     # the worst harmonic gets its own solve unless one lies within ±5 %
QS_FRACTION = 0.25          # the board-wide model is quasi-static while the board is under this many wavelengths
                            # across [A47]: above, its emissions are indicative upper bounds (quasi_static_limit)
WORST_EXTRA = 3             # ... even past analysis.max_solves, at most this many more (VALIDATION_AUDIT.md round 6,
                            # ISSUE-32: with the budget spent, the reported worst was an interpolation)
SHUNT_MIN_SHARE = 0.01      # a shunt part on a signal path gets a loop of its own when it carries this share of the
                            # path's current at any harmonic (find_shunts, prepare_route)
GRID_SENSITIVE_F = 600e6    # a worst emission above this from a board-wide plane resonance (rise >= GRID_SENSITIVE_RISE
GRID_SENSITIVE_RISE_DB = 6.0  # dB over the low-frequency loop moment) within GRID_SENSITIVE_DB of the warning level
GRID_SENSITIVE_DB = 10.0    # gets a note: such peaks moved several dB between grids (grid_sensitive_note)
GRID_CHECK_F = 1e9          # above this, a peak's height stays uncertain by about GRID_ABOVE_DB from 4x on
GRID_ABOVE_DB = 2.0         # (refboard's worst margin at 1-1.5 GHz: 4x / 8x / 16x +14.1 / +17.6 / +15.8 dB)
RASTER_MM = 0.15            # copper is sampled at this pitch or finer, so thin webs between antipads conduct
F_REF_MIN = 1e6             # loop L, the ideal reference and the board-wide offset at max(f0, this): inductive regime
LINE_CUTS = 3               # _line_of takes the median Z0 of this many clean cuts along a stretch [A137]
LINE_CUT_TRACKS = 3        # _line_of tries the cut on this many of a stretch's longest tracks before the closed forms
MAX_THREADS = 4           # "auto" thread count: physical cores, at most this (memory: ~300 MB per board-wide solve)
ALL_CORES_K = 4             # "Use all cores": at most this many frequencies per run and refinement round

Progress = Callable[[str, float], None]


@dataclass
class RouteResult:
    """One route's results: where its return current flows (maps per layer, the share each layer carries, the vias
    and parts carrying it between layers, the cross-section), its loop against an ideal layout, the emission
    estimate per harmonic and the worst margin, and notes. The window's views and the reports read these; a power
    stage's and a bridge's results extend it."""
    kind = "route"      # a class attribute, not in summary(): the result subclasses set their own
    net: str
    driver: str
    receiver: str
    reference_layer: str = ""                 # layer carrying the largest share of the plane current
    height_mm: float = 0.0                    # route to nearest reference plane
    plane_layers: list[str] = field(default_factory=list)
    grid: Optional[Grid] = None               # xy grid shared by all layers (first layer's mask)
    layer_grids: dict = field(default_factory=dict)       # layer -> Grid
    sheet_current: dict = field(default_factory=dict)     # layer -> |K| (A/m per A of signal)
    sheet_vectors: dict = field(default_factory=dict)     # layer -> (Kx, Ky) at the dominant phase (same units)
    # layer -> the parts' terminal sheets' current over it, sparse (terminal_vectors, same units): shown added to the
    # copper's with the Preferences' Terminal current (results/terminals.py), never in a figure or check
    terminal_vectors: dict = field(default_factory=dict)
    layer_share: dict = field(default_factory=dict)       # layer -> fraction of plane current (incl. induced)
    transfers: list[dict] = field(default_factory=list)   # vias/parts/plane capacitance carrying the return
    section: dict = field(default_factory=dict)           # return per layer along the route (analysis/section.py)
    board_maps: dict = field(default_factory=dict)        # board-wide model at the worst harmonic (board_maps())
    map_frequency: float = 0.0
    solves: list[dict] = field(default_factory=list)      # fine model
    cavity_solves: list[dict] = field(default_factory=list)
    cavity: dict = field(default_factory=dict)            # pitch, nodes, layers, calibration
    ideal: dict = field(default_factory=dict)
    l_ratio: Optional[float] = None
    m_excess_db: Optional[float] = None
    resonance: Optional[dict] = None          # strongest rise of the loop moment over its f0 value
    unsolved: Optional[dict] = None           # {"from", "failed"} Hz: the band above "from" is held, not solved
    band: dict = field(default_factory=dict)  # the band evaluated: f_max (Hz, the top harmonic's limit), natural (the
                                              # edge's own), capped (analysis.max_frequency below it), and with the
                                              # board-wide model f_qs (quasi_static_limit) [A47]
    dc_connected: bool = True                # conductive return path between the return pins
    plane_capacitance: bool = False
    z0: float = 0.0
    eeff: float = 0.0
    series_ohms: float = 0.0
    path: dict = field(default_factory=dict)              # the signal path at the worst harmonic (path_summary)
    responses: list = field(default_factory=list)         # Bode / pole-zero responses (analysis/transfer.Response)
    emissions: list[dict] = field(default_factory=list)
    # the receivers' answer to the driver's real edge, in volts (transfer.edge_response): one per receiver
    # response, {"name", "t", "v", "metrics", "t_r", "swing", "low"} [A132]
    edges: list = field(default_factory=list)
    # the line the signal travels (line_properties): Z0 range, εeff, delay, electrical length against the edge,
    # the reflection coefficients at the driver and at the receiver [A134]
    line: Optional[dict] = None
    # where the radiating loop is (emission_split.split_moment at the worst harmonic's nearest fine solve): the
    # stretches' shares along the route, the largest named, and what a 2x slower edge gains [A135]
    emission_split: Optional[dict] = None
    # the return under the route along it (return_under): its lowest share away from the ends and where [A136]
    return_under: Optional[dict] = None
    limit_name: str = ""                      # the radiated limit the emissions are judged against, in words
    limit_spec: object = None                 # and that limit itself (a CISPR 32 class, or emi.RadiatedLimit): the plot
    worst: Optional[dict] = None
    route_xy: list[tuple[str, list[tuple[float, float]]]] = field(default_factory=list)
    signal_nets: list[str] = field(default_factory=list)  # the route's own nets (its signal): the rest is its return
    return_pins: tuple[str, str] = ("", "")
    notes: list[str] = field(default_factory=list)
    error: str = ""
    seconds: float = 0.0

    def summary(self) -> dict:
        """The result as plain data for the JSON report: the large arrays (maps, grids, cross-section) left out,
        the grid described by its origin, pitch and size."""
        skip = ("grid", "layer_grids", "sheet_current", "sheet_vectors", "terminal_vectors", "section", "board_maps")
        d = {k: v for k, v in self.__dict__.items() if k not in skip}
        d["responses"] = [r.summary() for r in getattr(self, "responses", ())]
        d["edges"] = [_plain_edge(e) for e in getattr(self, "edges", ())]
        if d.get("limit_spec") is not None and not isinstance(d["limit_spec"], str):
            import dataclasses
            d["limit_spec"] = dataclasses.asdict(d["limit_spec"])      # a user / RE102 limit as plain data
        if self.grid is not None:
            d["grid"] = {"x0": self.grid.x0, "y0": self.grid.y0, "d_mm": self.grid.d, "nx": self.grid.nx,
                         "ny": self.grid.ny}
        return d

    def main_layers(self, min_share: float = 0.02) -> list[str]:
        """Layers carrying a noticeable share of the plane current, biggest first."""
        return [l for l, s in sorted(self.layer_share.items(), key=lambda kv: -kv[1]) if s >= min_share]


@dataclass
class SimulationResult:
    """A whole Simulate: the rule checks, every route's, power stage's and bridge's result, the issues, and (for
    the fix search) the setups and models it solved; where the solves ran and in how many groups."""
    checks: CheckResult
    routes: list[RouteResult] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    setups: list = field(default_factory=list)       # RouteSetup per solved route (for fix suggestions)
    model: Optional["BoardModel"] = None
    converters: list = field(default_factory=list)          # ConverterResult per power stage
    converter_setups: list = field(default_factory=list)
    bridges: list = field(default_factory=list)             # BridgeResult per motor bridge (its legs are converters)
    dc_combined: object = None                              # every stage's DC paths together (power.combine_dc)
    dc_loads: list = field(default_factory=list)            # DcLoadResult per DC rail with loads (analysis/dcload.py)
    dc_load_setups: list = field(default_factory=list)
    pdn: list = field(default_factory=list)                 # PdnResult per supply rail checked (analysis/pdn.py)
    pdn_setups: list = field(default_factory=list)
    solver: dict = field(default_factory=dict)              # gpu.Run.summary(): device, GPU fallbacks
    notes: list[str] = field(default_factory=list)          # about the whole run (a stack's placement)
    # the parts' terminal sheets (note_generic_terminals): reference -> generic (True) or its own (False), and the
    # parts whose field can't be read (reference -> the note); a split Simulate's merge_parts rebuilds its one note
    generic_terminals: dict = field(default_factory=dict)
    terminal_problems: dict = field(default_factory=dict)
    cap_bias: list = field(default_factory=list)            # bias.CapBias per capacitor with a DC-bias curve
    groups: int = 1                         # model groups solved one after the other (solve_groups: memory)
    # a split Simulate's part (simulate(part=)): its issues by origin, not yet deduplicated/sorted, for merge_parts:
    # {"issues", "route_issues", "stage_issues", "checks": whether its result.checks are the whole job's}
    part: Optional[dict] = None

    def drop_factorisations(self):
        """Free the cached per-frequency factorisations (hundreds of MB on a big board) and the GPU copies but
        keep models, kernels and solutions, so the result can still seed fix suggestions; they factorise (and
        upload) again when needed."""
        drop_factorisations(self.setups + self.converter_setups + self.dc_load_setups + self.pdn_setups)

    def model_bytes(self) -> int:
        """About what the models and solutions kept for the fix search hold (bytes): their arrays and sparse
        matrices, each stack once. The maps and rows the window shows are not counted: they stay anyway."""
        return models_bytes(self.setups + self.converter_setups + self.dc_load_setups + self.pdn_setups)

    def drop_models(self):
        """Let the models and solutions go (only the routes, stages and issues stay): the fix search then simulates
        its own baseline. ~2.3 GB on refboard with every net and stage (tools/dev/mem_profile.py)."""
        self.setups, self.converter_setups, self.dc_load_setups, self.model = [], [], [], None
        self.pdn_setups = []


def _model_runs(s) -> list:
    """Every model run of a setup (route or stage): fine, board-wide, and the extra runs."""
    return [r for r in (s.fine, s.cavity, *getattr(s, "extra_runs", ())) if r is not None]   # extra: DC paths too


def _array_bytes(obj) -> int:
    """Bytes of the numpy arrays and scipy sparse matrices among an object's attributes (and in dicts of them)."""
    total = 0
    values = list(vars(obj).values()) if hasattr(obj, "__dict__") else []
    for v in values:
        for x in (v.values() if isinstance(v, dict) else (v,)):
            if isinstance(x, np.ndarray):
                total += x.nbytes
            elif hasattr(x, "data") and hasattr(x, "nnz") and isinstance(getattr(x, "data"), np.ndarray):
                total += sum(a.nbytes for a in (x.data, getattr(x, "indices", None), getattr(x, "indptr", None),
                                                getattr(x, "row", None), getattr(x, "col", None))
                             if isinstance(a, np.ndarray))
    return total


def models_bytes(setups: list) -> int:
    """The models' (stacks') and solutions' arrays of these setups, each stack once (SimulationResult.model_bytes)."""
    seen, total = set(), 0
    for s in setups:
        for run in _model_runs(s):
            for st in (run.exc.stack, run.exc.stack._base):
                if st is not None and id(st) not in seen:
                    seen.add(id(st))
                    total += _array_bytes(st)
            total += sum(_array_bytes(sol) for sol in run.sols.values() if sol is not None)
    return total


def drop_factorisations(setups: list):
    """The setups' models' cached factorisations and GPU copies, freed (see SimulationResult.drop_factorisations)."""
    for s in setups:
        for run in (s.fine, s.cavity, *getattr(s, "extra_runs", ())):
            if run is not None:
                for st in (run.exc.stack, run.exc.stack._base):
                    if st is not None:
                        st._ops.clear()
                        gpu.release(st)


# --------------------------------------------------------------------------- plane system of a region
class StackBuild:
    """Plane layers, grids, vias/parts and plane-pair capacitance of one region: shared by every route."""

    def __init__(self, names: list[str], grids: list[Grid], z_phys: dict[str, float], bbox, d: float,
                 t_phys: Optional[dict[str, float]] = None):
        """The layers `names` with their grids, heights (m, up = +) and copper thicknesses, the region bbox (mm)
        and the pitch d (mm); branches and plane pairs are added by the builder."""
        self.names = names
        self.grids = grids
        self.z = [z_phys[n] for n in names]
        self.t = [(t_phys or {}).get(n, 35e-6) for n in names]      # copper thickness per layer, m
        self.bbox = bbox
        self.d = d
        self.branches: list[Branch] = []
        self.pairs: list[PlanePair] = []
        self.n_lids = 0                     # the parts' lids made so far (part_lid: each one's number)
        # (reference, net) -> the lid of that part's side: a current fed in or taken out at those pads goes through
        # its metal (power._area_shares, power.switch_filaments), the lumped parts' and the tab switches' (switch_lids)
        self.side_lids: dict[tuple[str, str], LidNode] = {}
        # (reference, net) -> a tab switch's terminal nodes, when its tab is a resistive sheet (its Terminal Sheet
        # Resistance, part_lid's `fed`): the current fed in at that side enters them evenly instead of at its lid
        self.side_spread: dict[tuple[str, str], list[LidNode]] = {}
        self._plane: Optional[PlaneStack] = None
        # a layer with copper on both sides gets a sheet per face (peec.PlaneStack._faces [A93]) when
        # analysis.plane_screening is on (BoardModel sets it on the models it builds; on unless the settings say off:
        # about 1.1x the board-wide solve time on a six-layer board [A94]); a DC model keeps one sheet per layer whatever it says
        # (power.dc_board_build: at DC both faces are one conductor)
        self.screen = False
        # a through-hole pin whose solder does not reach its part's side: the layer its current enters the board on
        # (pins.feed_layer; power._pad_node takes it instead of the part's side)
        self.pin_feed: dict[str, str] = {}
        # the through-hole pins whose barrel the model has (add_pin joined it to two layers or more): a lid on one of
        # them may join one layer, the column the others (tht_bonds); a pin outside the model's region has none
        self.pin_columns: set[str] = set()
        # a fitted pin in a hole cut out of the copper, of a part without a model (a connector's): the pin's metal as
        # a node of its own, joined to the hole's wall on every layer (pin_lids [A122]); its fed current enters there
        self.pin_lids: dict[str, LidNode] = {}
        # the lumped parts and tab switches with SMD terminals in this model: reference -> whether the terminal sheet is
        # the generic one (analysis.generic_terminal_sheet [A141]) and not the part's own (terminal_sheet_for); the
        # run's and the views' "generic values were used" notes read it (generic_terminal_notes)
        self.terminals: dict[str, bool] = {}
        # the parts whose terminal field is written but unreadable (kept a perfect plate): reference -> the note's text
        self.terminal_problems: dict[str, str] = {}

    def index(self, layer: str) -> Optional[int]:
        """A layer's index in the model, None when the model does not have it."""
        return self.names.index(layer) if layer in self.names else None

    def node(self, layer: str, x: float, y: float, net: Optional[str], radius: float):
        """The (layer index, i, j) node of `net`'s copper nearest to (x, y) mm on `layer`, within radius; None."""
        k = self.index(layer)
        if k is None:
            return None
        n = self.grids[k].nearest_node(x, y, radius, net=net)
        return (k, *n) if n is not None else None

    def plane_layers(self) -> list[PlaneLayer]:
        """The layers as the solver's PlaneLayers."""
        return [PlaneLayer(n, z, g, t) for n, z, g, t in zip(self.names, self.z, self.grids, self.t)]

    @property
    def plane(self) -> PlaneStack:
        """The solver's PlaneStack of this model (made on first use, then shared by every route on it)."""
        if self._plane is None:
            # Plane-pair cavities need their sheet inductance in the preconditioner (resonances); the
            # inductive fine model converges best with the plain diagonal.
            self._plane = PlaneStack(self.plane_layers(), self.branches, self.pairs,
                                     precond="sheet" if self.pairs else "diag", screen=self.screen)
        return self._plane

    def xy(self, node) -> tuple[float, float]:
        """A node's board position (mm)."""
        x, y = self.grids[node[0]].xy(node[1], node[2])
        return float(x), float(y)

    @property
    def nodes(self) -> int:
        """The model's copper node count (its size, for progress and notes)."""
        return int(sum(g.node.sum() for g in self.grids))


class BoardModel:
    """Copper geometry plus cached plane systems of one board and configuration."""

    def __init__(self, board: Board, config: Config, copper: Optional[CopperMap] = None):
        """The board's model cache (copper map, layer heights in metres with up positive, thicknesses); models are
        built on demand and kept for every route and stage that needs the same one."""
        self.board = board
        self.config = config
        self.copper = copper or CopperMap(board)
        self.z_phys = {l.name: -l.z * 1e-3 for l in board.stackup.copper}   # metres, up = +
        self.t_phys = {l.name: (l.thickness or 0.035) * 1e-3 for l in board.stackup.copper}
        self._builds: dict[tuple, StackBuild] = {}
        self._ideals: dict[tuple, StackBuild] = {}
        self._lock = threading.RLock()      # geometry builds share cached shapely objects: one thread at a time

    @property
    def capacitance(self) -> bool:
        """Whether plane-pair capacitance (the board-wide model) is modelled."""
        return bool(self.config.analysis.plane_capacitance)

    def route_region(self, route: Route, pins: list[Pad]) -> tuple[float, float, float, float]:
        """The route model's region: the route and its pins' bounding box grown by analysis.margin_mm, clipped to
        the board outline (mm)."""
        pts = [p for s in route.segments for p in (s.start, s.end)] + [p.position for p in pins]
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        m = self.config.analysis.margin_mm
        outline = self.copper.outline
        ob = outline.bounds if not outline.is_empty else (min(xs) - m, min(ys) - m, max(xs) + m, max(ys) + m)
        return (max(min(xs) - m, ob[0]), max(min(ys) - m, ob[1]), min(max(xs) + m, ob[2]), min(max(ys) + m, ob[3]))

    def board_region(self) -> Optional[tuple[float, float, float, float]]:
        """The whole board's bounding box plus 0.5 mm (the board-wide model's region), None without an outline."""
        outline = self.copper.outline
        if outline.is_empty:
            return None
        x0, y0, x1, y1 = outline.bounds
        return (x0 - 0.5, y0 - 0.5, x1 + 0.5, y1 + 0.5)

    def pour_nets(self) -> set[str]:
        """Nets with filled zones (planes, and pours of power or switch nets)."""
        return {z.net for z in self.board.zones if z.net and not z.is_rule_area and z.is_filled}

    def plane_layers(self, region, extra: set[str], exclude_nets: set[str]) -> list[str]:
        """The layers with plane copper (zones not of `exclude_nets`) in the region, plus `extra`, in stackup
        order."""
        layers = set(extra)
        for layer in self.board.copper_layers:
            if any(net not in exclude_nets and g.intersects(region) for net, g in self.copper.planes(layer).items()):
                layers.add(layer)
        return [l for l in self.board.copper_layers if l in layers]

    def plane_nets(self, region, layers: list[str], exclude_nets: set[str]) -> set[str]:
        """The nets solved as copper: the reference nets and every net with a zone on these layers in the region,
        except `exclude_nets` (the signal itself)."""
        nets = set(self.config.reference_nets)
        for layer in layers:
            nets |= {n for n, g in self.copper.planes(layer).items() if n and n not in exclude_nets
                     and g.intersects(region)}
        return nets - exclude_nets

    def build(self, bbox, layers: list[str], plane_nets: set[str], d: float, capacitance: bool) -> StackBuild:
        """The model of this region, layers, nets and pitch: built once, then shared (routes over the same region
        reuse it, and its factorisations).

        Keyed by the region and pitch to KERNEL_DIGITS significant digits (peec.cache_value) and built for those
        values, so a model depends on its key alone [A85]. Until 2026-11-05 the key rounded them to 1 µm and 1 nm
        while the model was built for the exact values of whichever caller asked first: two callers whose regions
        or pitches differ by less (a sum of layer thicknesses taken in another order, as face_gap's G8-1) would
        have got the first one's grid. No caller was found to do so (the callers that share a model compute its
        region and pitch the same way; the board-wide model's pitch starts at CAVITY_MIN_MM whatever the route's
        height), but what the cache gives no longer depends on it."""
        bbox = tuple(cache_value(v) for v in bbox)
        d = cache_value(d)
        key = (bbox, tuple(layers), frozenset(plane_nets), d, capacitance)
        hit = self._builds.get(key)
        if hit is None:
            hit = self._builds[key] = self._make_build(bbox, layers, plane_nets, d, capacitance)
        return hit

    def converter_nets(self) -> tuple[set[str], set[str]]:
        """(nets, component layers) of the configured power stages: solved copper in the board-wide model too."""
        from .power import _side, converter_nets
        nets, layers = set(), set()
        for spec in self.config.stages():        # converters and motor bridges' legs
            nets |= converter_nets(self.board, self.config, spec)
            for ref in spec.parts:
                fp = self.board.footprint(ref)
                if fp is not None:
                    layers.add(_side(fp))
        return nets & set(self.board.nets), layers & set(self.board.copper_layers)

    def cavity_build(self, h_mm: float) -> Optional[StackBuild]:
        """The whole-board model with plane-pair capacitance, shared by all routes and power stages."""
        bbox = self.board_region()
        if bbox is None:
            return None
        signal = set()
        for spec in self.config.nets:          # nets being analysed are not planes ...
            if spec.name in self.board.nets:
                signal |= signal_nets(self.board, self.config, spec.name, spec.through)
        signal -= self.pour_nets()             # ... unless they have pours: those are solved copper
        power_nets, power_layers = self.converter_nets()
        signal -= power_nets                   # ... and converter nets are solved copper as well
        region = box(*bbox)
        layers = self.plane_layers(region, power_layers, signal)
        if not layers:
            return None
        nets = self.plane_nets(region, layers, signal) | power_nets
        a = self.config.analysis
        d = _choose_pitch(max(h_mm, CAVITY_MIN_MM), bbox, len(layers), a.cavity_max_nodes, "auto", a.resolution)
        return self.build(bbox, layers, nets, d, True)

    def _make_build(self, bbox, layers: list[str], plane_nets: set[str], d: float, capacitance: bool) -> StackBuild:
        """Build a model: each layer's copper of the plane nets rasterised (seeded at vias and pads so small
        rings connect, track centrelines forced so thin tracks conduct), vias and through-hole pads as vertical
        branches, tracks bridged across another net's cells, lumped parts (decaps, 0R, ferrites) between plane
        nets, and (with capacitance) every pair of layers' capacitance from the stackup."""
        board, config, copper = self.board, self.config, self.copper
        region = box(*bbox)
        rb = region.buffer(1.0)
        seeds: dict[str, dict[str, list]] = {l: {} for l in layers}
        vias = [v for v in board.vias if v.net in plane_nets and rb.contains(Point(v.position))]
        pads = [p for p in board.pads() if p.net in plane_nets and rb.contains(Point(p.position))]
        from ..geometry.shapes import cut_hole
        # a pad whose hole is cut out (a slot, a wide hole [A121]) has no copper at its centre: no seed there (it made
        # a node of its own in the hole, joined to nothing, and a share of the pin's fed current was lost on it)
        for item, ls in [(v, v.layers) for v in vias] + [(p, p.layers) for p in pads if cut_hole(p) is None]:
            for l in ls:
                if l in seeds:
                    seeds[l].setdefault(item.net, []).append(item.position)
        # Track centrelines of plane nets: kept conductive even when narrower than the grid pitch
        lines: dict[str, dict[str, list]] = {l: {} for l in layers}
        for t in board.tracks:
            if t.net in plane_nets and t.layer in lines:
                pts = arc_points(t.start, t.mid, t.end) if t.is_arc else [t.start, t.end]
                lines[t.layer].setdefault(t.net, []).append((pts, t.width))
        names, grids = [], []
        # sample the copper at RASTER_MM or finer (2 x 2 to 6 x 6 per cell), so thin webs between antipads conduct
        # and every strip carries its copper's width (peec.Grid.wx): with one sample per cell (cells of RASTER_MM and
        # less, before 2026-10-18) the strips were full cells, and a 0.35 mm neck's island resonance read 793 MHz at
        # 0.15 mm cells against 769 with 2 x 2 (and 736-797 on the coarser grids, which had their sub-grid)
        sub = max(2, min(6, math.ceil(d / RASTER_MM - 1e-9)))
        for layer in layers:
            geoms = {}
            # the reference nets first: where two nets' copper share a node, the first one keeps it
            for net in sorted(plane_nets, key=lambda n: (n not in config.reference_nets, n)):
                g = copper.get(layer, net)
                if not g.is_empty and g.intersects(region):
                    geoms[net] = g.intersection(region.buffer(d))
            if geoms:
                names.append(layer)
                grids.append(build_grid(geoms, bbox, d, seeds[layer], lines[layer], sub))
        if not grids:
            raise SolverError("no plane copper near the route")
        st = StackBuild(names, grids, self.z_phys, bbox, d, self.t_phys)
        st.screen = bool(self.config.analysis.plane_screening)

        # Vertical branches: stitching vias and through-hole pads of plane nets
        snap = max(1.5 * d, 0.4)
        for v in vias:
            # joined around its barrel where the grid is finer than the drill (add_pin; one node otherwise): at
            # one node the plane read the current as a point source, its spreading inductance growing with each
            # finer grid, mu0*h/(2*pi)*ln(r_via/r_node) too high (~80 pH at 0.1 mm cells on 0.2 mm FR4 [A79])
            add_pin(st, v.net, v.position, v.layers, v.drill,
                    f"via {v.net} @({v.position[0]:.2f}, {v.position[1]:.2f})", snap)
        pin_params = params_cache(board, config)
        for p in pads:
            if p.pad_type == "thru_hole" and len(p.layers) > 1:
                fp = board.footprint(p.footprint)
                filled = fp is not None and not fp.dnp
                column = None
                if filled:
                    # the part's pin values (analysis/pins.py: its GT field, its settings entry, the board's
                    # defaults, else built in); the built-in column is the copper-filled hole as before
                    pp = pin_params(fp.reference)
                    if not pp.plain:
                        side = "B.Cu" if fp.layer == "B.Cu" else "F.Cu"
                        column = pin_column(pp, p.drill or 0.8, side, self.z_phys)
                        feed = feed_layer(pp, side, [l for l in p.layers if l in st.names], self.z_phys)
                        if feed:
                            st.pin_feed[p.pin] = feed
                # joined all around its barrel (add_pin): a big connector pin is not a point source
                if add_pin(st, p.net, p.position, p.layers, p.drill or 0.8, f"pad {p.pin}", snap,
                           filled=filled, column=column, pad=p):
                    st.pin_columns.add(p.pin)
        # Tracks across another net's grid cells: the bridges that keep them joined (peec._rasterise_lines)
        for k, g in enumerate(grids):
            for i0, j0, i1, j1, length, width in g.bridges:
                x, y = g.xy(i0, j0)
                st.branches.append(Branch((k, i0, j0), (k, i1, j1),
                                          track_impedance(length * 1e-3, width * 1e-3, st.t[k]),
                                          f"track {g.nets[g.label[i0, j0]]} on {names[k]} @({x:.2f}, {y:.2f})",
                                          "track"))
        # Lumped parts between plane nets (decaps, 0R, ferrites)
        for fp in board.footprints:
            model = config.model_for(fp.reference)
            if model is None or model.kind == "open":
                continue
            fpads =[p for p in model_pads(fp, model) if p.net in plane_nets]   # a sensor IC: IP+ / IP- only
            if len({p.net for p in fpads}) != 2:
                continue
            pa = fpads[0]
            pb = next(p for p in fpads if p.net != pa.net)
            # each side's metal (a terminal, a FET's drain or source) is one node, its lid, soldered to every grid
            # node under that side's pads (part_lid): the copper decides where the current hands over to the part.
            # Until 2026-10-24 the part joined up to 8 sampled nodes per side (the pads' corners first): each a point
            # sink, refboard's Q45 drain read 54 A/mm² at a corner its current only reaches by crowding (the user)
            bond = pin_params(fp.reference).bond         # the part's own solder thickness (pins.py), else built in
            sides = [[p for p in fpads if p.net == pa.net], [p for p in fpads if p.net == pb.net]]
            # each side's terminal: a perfect plate, or a resistive sheet (its Terminal Sheet Resistance field [A70])
            # a vertical FET's drain tab (die_side [A68]) is a lead frame, not an end cap: its generic sheet the
            # lead frame's (terminal_sheet_for's tab)
            die = die_side(fp, model, sides, pin_params(fp.reference).entry)
            sheet, generic = terminal_sheet_for(fp, config.analysis, tab=die is not None or power_tab(fp, fpads))
            # the even entry's resistance r_e per side: ENTRY_SHARE of the part's own DC resistance, large against the
            # terminal sheet so the current divides evenly over it and does not take the hub as a shortcut between
            # the terminal's nodes; the part's branch is that much less, so the part keeps its value (a shunt's
            # exactly). A part without DC resistance (a capacitor without ESR, open at DC): one square [A70]
            from .power import DC_F                      # here: power imports this module
            z_part = part_impedance(model)
            r_dc = complex(z_part(DC_F)).real if sheet else 0.0
            entry = ENTRY_SHARE * r_dc if sheet and r_dc > 0 else sheet
            # a through-hole side's pins are joined to their holes' walls on the layer the current enters there
            side_layer = "B.Cu" if fp.layer == "B.Cu" else "F.Cu"
            # where the part's element joins each side's terminal: its `metal` rectangles [A78], else all of it
            metal = pin_params(fp.reference).metal
            rects = [terminal_rect(fp, side, metal) for side in sides]
            # a through-hole side is joined at its pins' barrels (tht_bonds): no terminal sheet, so no even entry r_e
            # to take off the part's branch for it (taken off for it anyway, a through-hole shunt read 2 % low)
            smd = [not tht_pins(side) for side in sides]
            if any(smd):                                 # a through-hole side ignores the sheet: not counted
                record_terminal(st, fp, generic)
            if die is not None:
                # a vertical FET: its on-resistance spread over its tab (die_branches [A68]), the tab's metal a sheet
                # under the die when given; the other side's metal (the source clip and leads) a lid as at any part,
                # its even entry (r_e) taken off the die's branches
                other = sides[1 - die]
                lid, bonds = part_lid(st, other, fp.reference, snap, bond, sheet, entry, rect=rects[1 - die],
                                      side=side_layer)
                less = entry if sheet and r_dc > 0 and smd[1 - die] else 0.0
                spread = die_branches(st, sides[die], lid, fp.reference, model, bond, sheet, less, rect=rects[die]) \
                    if lid is not None else []
                if not spread:
                    continue
                st.branches += spread + bonds
                st.side_lids[(fp.reference, other[0].net)] = lid
                continue
            lid_a, bonds_a = part_lid(st, sides[0], fp.reference, snap, bond, sheet, entry, rect=rects[0],
                                      side=side_layer)
            lid_b, bonds_b = part_lid(st, sides[1], fp.reference, snap, bond, sheet, entry, rect=rects[1],
                                      side=side_layer)
            if lid_a is None or lid_b is None:
                continue
            # each side's even entry (r_e) off the part's branch, for the sides part_lid gave one (an SMD side whose
            # pads cover two grid nodes or more: a smaller one is bonded plainly, without an entry). Taken off for
            # every SMD side until 2026-12-12: a 2 mΩ shunt with a one-node side was 1 % short of its value
            with_entry = sum(any(isinstance(b.a, LidNode) and isinstance(b.b, LidNode) for b in bonds)
                             for bonds in (bonds_a, bonds_b))
            if sheet and r_dc > 0 and with_entry:
                z_part = (lambda f, z=z_part, r=with_entry * entry: z(f) - r)
            if part_conducts(model):
                st.branches.append(Branch(lid_a, lid_b, z_part, fp.reference, "part"))
            # (an op-amp or a buffer keeps its pads' metal, the lids and their joints, but nothing joins the two: not
            # even 1 TΩ, which made a piece of copper joined only by it nearly singular [A84])
            st.branches += bonds_a + bonds_b
            st.side_lids[(fp.reference, pa.net)], st.side_lids[(fp.reference, pb.net)] = lid_a, lid_b
        switch_lids(st, board, config, plane_nets, pin_params, snap)
        pin_lids(st, board, pads, pin_params, snap)
        lone_terminals(st, board, config, plane_nets, pin_params)
        # Plane-pair capacitance from the physical stackup (εr, insulation thickness, loss tangent): the dielectrics
        # between two planes in series (Stackup.epsilon_series [Pozar 2012])
        if capacitance:
            stk = board.stackup
            for k in range(len(names)):
                for l in range(k + 1, len(names)):
                    a, b = names[k], names[l]
                    t = stk.dielectric_between(a, b) * 1e-3
                    st.pairs.append(PlanePair(k, l, EPS0 * stk.epsilon_series(a, b) / t,
                                              stk.loss_tangent_series(a, b)))
        return st

    def ideal_stack(self, route: Route, ref_layers: list[str], bbox, d) -> StackBuild:
        """The route's own reference planes, solid (outside a keep-out around traces on those layers) and
        stitched every IDEAL_STITCH_MM: what a careful layout of the same route could achieve."""
        with self._lock:          # called from parallel finish steps; the solve itself runs outside the lock
            return self._ideal_stack(route, ref_layers, bbox, d)

    def _ideal_stack(self, route: Route, ref_layers: list[str], bbox, d) -> StackBuild:
        """Build (or reuse) the ideal reference model (see ideal_stack); keyed by the region, layers, pitch and
        the route's geometry on those layers, all exact: the model is built from them, so a key rounded coarser
        than them would hand a second route the first one's model (until 2026-11-05 they were rounded to 1 µm
        [A85]). The same route asks with the same floats, so the reuse that matters (a fix verification
        finishing the route again) is kept."""
        keep_segs = tuple((s.layer, tuple(map(float, s.start)), tuple(map(float, s.end)), float(s.width))
                          for s in route.segments if s.layer in ref_layers and s.start != s.end)
        vias = tuple(tuple(map(float, v.position)) for v in route.vias)
        key = (tuple(map(float, bbox)), tuple(ref_layers), float(d), keep_segs, vias)
        hit = self._ideals.get(key)
        if hit is not None:
            return hit
        outline = self.copper.outline
        region = outline.intersection(box(*bbox)) if not outline.is_empty else box(*bbox)
        grids = []
        for layer in ref_layers:
            segs = [s for s in route.segments if s.layer == layer and s.start != s.end]
            keep_out = unary_union([LineString([s.start, s.end]).buffer(max(0.3, 2 * s.width)) for s in segs]) \
                if segs else None
            geom = region.difference(keep_out) if keep_out is not None else region
            grids.append(build_grid({IDEAL_NET: geom}, bbox, d))
        st = StackBuild(list(ref_layers), grids, self.z_phys, bbox, d, self.t_phys)
        st.screen = bool(self.config.analysis.plane_screening)      # the same model as the route's, less its tracks
        step = max(int(round(IDEAL_STITCH_MM / d)), 1)
        for k in range(len(grids) - 1):
            both = grids[k].node & grids[k + 1].node
            lattice = np.zeros_like(both)
            lattice[::step, ::step] = True
            zl = via_impedance(abs(st.z[k] - st.z[k + 1]), 0.3e-3)
            for i, j in np.argwhere(both & lattice):
                st.branches.append(Branch((k, int(i), int(j)), (k + 1, int(i), int(j)), zl, "ideal stitch", "via"))
            for v in route.vias:   # a good layout puts a return via right next to every signal via
                for dxy in ((1.0, 0.0), (-1.0, 0.0), (0.0, 1.0), (0.0, -1.0)):
                    na = st.node(ref_layers[k], v.position[0] + dxy[0], v.position[1] + dxy[1], IDEAL_NET, d)
                    nb = st.node(ref_layers[k + 1], v.position[0] + dxy[0], v.position[1] + dxy[1], IDEAL_NET, d)
                    if na and nb and na[1:] == nb[1:]:
                        st.branches.append(Branch(na, nb, zl, "ideal return via", "via"))
                        break
        self._ideals[key] = st
        return st


CELL_TIE = 1e-6             # cells_overlap: a cell edge on a shape's outline counts on its +x / +y side (x the pitch)


def cells_overlap(poly, xs, ys, d: float) -> np.ndarray:
    """Which of the grid nodes at (xs, ys) mm have their cell, the d x d mm square centred on the node, overlapping
    `poly` (a pad, a terminal's rectangle) over an area, not only along its outline: a bool array [A88].

    Each node stands for its cell, so a cell the shape covers in part belongs to it: these are the nodes within
    half a cell of the shape (round its corners: within d/2 in x and in y). Keeping only the nodes inside the
    outline (until 2026-11-04) made a pad L long span (N−1)·d ≈ L − d between its first and last node on average,
    L − 2d when its edges lay on nodes: a pad's contact or a perfect terminal shorted a cell less copper than it
    covers, and how much less hung on how the grid fell on the pad (audit round 8, P8-6). Over the cells the shape
    overlaps the span is L on average, exactly L when the pad is a whole number of cells long. A cell edge exactly on
    the outline (a pad half a cell off the grid) would put a node in or out by round-off: the cells are tested
    shifted by CELL_TIE·d towards −x and −y, so such a cell counts on the +x / +y side of the shape and not on the
    −x / −y side, as rounding half up does."""
    import shapely
    xs, ys = np.asarray(xs, float), np.asarray(ys, float)
    e = CELL_TIE * d
    # a node whose centre lies inside the shape: its cell overlaps it, no box test needed
    hit = shapely.contains_xy(poly, xs - e, ys - e)
    rest = np.flatnonzero(~hit)
    if len(rest):
        h = d / 2
        cells = shapely.box(xs[rest] - h - e, ys[rest] - h - e, xs[rest] + h - e, ys[rest] + h - e)
        # an overlap of interiors: the cell and the shape meet, and not only along their outlines
        hit[rest] = shapely.intersects(cells, poly) & ~shapely.touches(cells, poly)
    return hit


def cell_areas(poly, xs, ys, d: float) -> np.ndarray:
    """How much of `poly` lies in the cell of each node at (xs, ys) mm, the d x d square centred on it: mm² (0 to
    d²) [A88]. A pad's current fed in by these shares enters where the pad is: a node whose cell the pad covers in
    part takes that part, so the fed region is the pad's own, not a half cell wider all round."""
    import shapely
    xs, ys = np.asarray(xs, float), np.asarray(ys, float)
    h = d / 2
    return shapely.area(shapely.intersection(shapely.box(xs - h, ys - h, xs + h, ys + h), poly))


def grid_cells_of(g: Grid, poly, net: Optional[str]) -> tuple[np.ndarray, np.ndarray]:
    """The (i, j) arrays of `g`'s copper nodes of `net` (any net with a grid without labels) whose cell overlaps
    `poly` (cells_overlap [A88]). Another net's node is never taken, however near the shape: two pads of different
    nets closer than a cell keep their own nodes, each node holding one net's copper (peec.Grid.label)."""
    x0, y0, x1, y1 = poly.bounds
    i0, i1 = max(int(math.floor((x0 - g.x0) / g.d)) - 1, 0), min(int(math.ceil((x1 - g.x0) / g.d)) + 2, g.nx)
    j0, j1 = max(int(math.floor((y0 - g.y0) / g.d)) - 1, 0), min(int(math.ceil((y1 - g.y0) / g.d)) + 2, g.ny)
    if i0 >= i1 or j0 >= j1:
        return np.zeros(0, int), np.zeros(0, int)
    ii, jj = np.meshgrid(np.arange(i0, i1), np.arange(j0, j1), indexing="ij")
    ii, jj = ii.ravel(), jj.ravel()
    keep = g.node[ii, jj]
    if g.label is not None and g.nets:
        keep &= g.label[ii, jj] == (g.nets.index(net) if net in g.nets else -1)
    ii, jj = ii[keep], jj[keep]
    if not len(ii):
        return ii, jj
    xs, ys = g.xy(ii, jj)
    inside = cells_overlap(poly, xs, ys, g.d)
    return ii[inside], jj[inside]


def pad_nodes(st: StackBuild, pads: list) -> list[tuple]:
    """The grid nodes of each pad's own net whose cell overlaps the pad (grid_cells_of: within half a cell of its
    outline [A88]), on its first layer in the model (an SMD pad's side; a through-hole pad's first); [] where none
    is (no copper of its net in the cells the pad covers)."""
    from ..geometry.shapes import pad_shape
    out = []
    for p in pads:
        layer = next((l for l in p.layers if l in st.names), None)
        poly = pad_shape(p)
        if layer is None or poly is None or not p.net:
            continue
        k = st.names.index(layer)
        ii, jj = grid_cells_of(st.grids[k], poly, p.net)
        out += [(k, int(i), int(j)) for i, j in zip(ii, jj)]
    return list(dict.fromkeys(out))


def _spread(st: StackBuild, nodes: list, k: int) -> list:
    """k of the nodes spread over their area (farthest-point sampling, from the one nearest their centre)."""
    if len(nodes) <= k:
        return list(nodes)
    xy = np.array([st.xy(n) for n in nodes])
    pick = [int(np.argmin(np.hypot(*(xy - xy.mean(axis=0)).T)))]
    dist = np.hypot(*(xy - xy[pick[0]]).T)
    while len(pick) < k:
        nxt = int(np.argmax(dist))
        pick.append(nxt)
        dist = np.minimum(dist, np.hypot(*(xy - xy[nxt]).T))
    return [nodes[i] for i in pick]


def part_pairs(st: StackBuild, pads_a: list, pads_b: list) -> list[tuple]:
    """Node pairs for a lumped part spread over its pads: up to MAX_PART_BRANCHES nodes under the pads on each
    side, spread over their area, paired in order across the part (sorted along the line at right angles to the
    one joining the two sides' centres), so the branches run side by side like the current through a wide part.
    [] when either side has no node under its pads."""
    a, b = pad_nodes(st, pads_a), pad_nodes(st, pads_b)
    if not a or not b:
        return []
    k = min(MAX_PART_BRANCHES, len(a), len(b))
    a, b = _spread(st, a, k), _spread(st, b, k)
    ca = np.mean([st.xy(n) for n in a], axis=0)
    cb = np.mean([st.xy(n) for n in b], axis=0)
    axis = cb - ca
    perp = np.array([-axis[1], axis[0]]) if np.hypot(*axis) > 1e-9 else np.array([1.0, 0.0])
    a.sort(key=lambda n: float(np.dot(st.xy(n), perp)))
    b.sort(key=lambda n: float(np.dot(st.xy(n), perp)))
    return [(na, nb) for na, nb in zip(a, b) if na != nb]


SOLDER_UM = 75.0            # the solder between an SMD pad and the part's metal after reflow, µm [A65]
BOND_RC = SOLDER_RHO * SOLDER_UM * 1e-6     # that joint's resistance per area, Ω·m²: ρ·t across its thickness [A65]
BOND_MIN_UM = 0.1           # a perfect bond (the part's `bond:0`) as this thin a joint: a finite branch impedance
ENTRY_SHARE = 0.01          # a terminal's even entry: this share of the part's DC resistance per side (taken off it)


def terminal_of(fp, model=None, analysis=None) -> Optional[float]:
    """A lumped part's terminal metal as a sheet resistance (Ω per square) for part_lid: its `Terminal Sheet
    Resistance` field, else its `Terminal Metal` (thickness and material; components/fields.terminal_sheet), None
    without either or with 0: a perfect plate [A70], unless `analysis` (AnalysisSettings) has the generic terminal
    sheet on (the default since 2026-12-12 [A141]): terminal_sheet_for. With it off a part whose terminal is not
    given shows its pad dark with a sharp rim (the user, 2026-10-26, when nothing was assumed: "treated as perfect
    conductor so the User can identify it by seeing black areas and the knife's edge")."""
    return terminal_sheet_for(fp, analysis)[0]


def terminal_sheet_for(fp, analysis=None, tab: bool = False) -> tuple[Optional[float], object]:
    """(the part's terminal sheet in Ω per square or None for a perfect plate, whether it is the generic one: False,
    True, or "tab" for a power package's tab).
    The part's own value (its field, 0 included: a perfect plate it was given) always wins; a part without one gets
    analysis.generic_terminal_sheet_ohms when analysis.generic_terminal_sheet is on [A141], else it stays a perfect
    plate as before (terminal_of). A generic value of 0 is a perfect plate too, and not counted as generic.
    `tab`: the terminal is a power package's tab (a switch's or a vertical FET's drain, a lead frame about 0.2 mm of
    copper alloy, not a 35 µm end cap): its generic sheet is GENERIC_TAB_SHEET_OHMS, or the generic value when that is
    lower. The end cap's 0.5 mΩ/□ on a tab made the copper under it carry too much: a buck's hot loop read 27 % more
    resistance than with the tab's own lead frame (the verifier, 2026-12-12)."""
    from ..components.fields import terminal_problem, terminal_sheet
    own = terminal_sheet(fp)
    if own is not None:
        return own or None, False
    if terminal_problem(fp):            # a field that is there but unreadable: not the generic value, a perfect plate
        return None, False
    if analysis is not None and getattr(analysis, "generic_terminal_sheet", False):
        ohms = float(analysis.generic_terminal_sheet_ohms)
        if ohms > 0:
            from ..config.settings import GENERIC_TAB_SHEET_OHMS
            return (min(ohms, GENERIC_TAB_SHEET_OHMS), "tab") if tab else (ohms, True)
    return None, False


def record_terminal(st: StackBuild, fp, generic):
    """Note in the model `st` how a part's terminal sheet came about: generic (st.terminals True; "tab" for a power
    package's tab, the lead frame's value: it stays "tab" once any of the part's sides was one), its own (False), or
    an unreadable field (st.terminal_problems: the part keeps a perfect plate, terminal_sheet_for)."""
    from ..components.fields import terminal_problem
    bad = terminal_problem(fp)
    if bad:
        st.terminal_problems[fp.reference] = bad
    elif st.terminals.get(fp.reference) != "tab":
        st.terminals[fp.reference] = generic


GENERIC_NOTE_REFS = 10      # the parts a generic-terminal note names before "…"
GENERIC_NOTE_HEAD = "generic Terminal Sheet Resistance"     # how every generic-terminal note starts (merge_parts)


def natural_key(ref: str) -> list:
    """A reference's sort key that reads its number as a number (C1, C3, C28, L1, not C1, C28, C3)."""
    import re
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", ref)]


def is_terminal_note(text: str) -> bool:
    """Whether a note is one of the generic-terminal notes (generic_terminal_notes, the unreadable fields' lines):
    split.merge_parts rebuilds them from the parts' maps instead of keeping each part's own."""
    return text.startswith(GENERIC_NOTE_HEAD) or (" can't be read: a perfect terminal" in text
                                                  and text.startswith("Terminal "))


def sheet_text(ohms: float) -> str:
    """A sheet resistance as the notes and the report's settings table write it: "0.5 mΩ/□", "2 Ω/□"."""
    return f"{ohms:.3g} Ω/□" if ohms >= 1 else f"{ohms * 1e3:.3g} mΩ/□"


def assumed_text(ohms: float) -> str:
    """What a generic terminal sheet of `ohms` stands for, for the notes (the user, 2026-12-12: "make a note what is
    assumed for the Terminal Sheet Resistance if none is available"): the built-in value's assumption [A141], or that
    the value was set by hand."""
    from ..config.settings import GENERIC_TERMINAL_SHEET_OHMS
    if math.isclose(ohms, GENERIC_TERMINAL_SHEET_OHMS, rel_tol=1e-9):
        return ("assumed: an SMD end cap of about 35 µm copper-equivalent metal with its solder, an estimate; give a "
                "part its Terminal Sheet Resistance field to replace it")
    return "the value set in Preferences or the settings file, not the part's own"


def generic_terminal_notes(terminals: dict[str, bool], ohms: float, where: str = "", problems: Optional[dict] = None
                           ) -> list[str]:
    """The notes about terminal sheets for a set of parts `terminals` (StackBuild.terminals: reference -> generic or the
    part's own): the generic value used, naming the first GENERIC_NOTE_REFS parts (natural order) and how many carry
    their own value, or that none does [A141]; none when no part is generic. `problems` {ref: text}: each part whose
    Terminal Sheet Resistance / Terminal Metal is written but unreadable (kept a perfect terminal, not given the
    generic one) gets its own line. `where`: " in this stage's models" for a stage's view, "" for the run's note."""
    out = []
    generic = sorted((r for r, g in terminals.items() if g), key=natural_key)
    if generic:
        from ..config.settings import GENERIC_TAB_SHEET_OHMS
        own = len(terminals) - len(generic)
        caps = [r for r in generic if terminals[r] != "tab"]        # end caps and clips: the generic value
        tabs = [r for r in generic if terminals[r] == "tab"]        # power packages' tabs: the lead frame's
        listed = lambda refs: ", ".join(refs[:GENERIC_NOTE_REFS]) + (", …" if len(refs) > GENERIC_NOTE_REFS else "")  # noqa: E731
        parts = []
        if caps:
            parts.append(f"{sheet_text(ohms)} ({assumed_text(ohms)}) for {len(caps)} part{'s' if len(caps) != 1 else ''} "
                         f"({listed(caps)})")
        if tabs:
            tab = min(ohms, GENERIC_TAB_SHEET_OHMS)
            why = ("assumed: a power package's lead frame of about 0.2 mm copper alloy, an estimate"
                   if tab == GENERIC_TAB_SHEET_OHMS else "the value set in Preferences or the settings file")
            parts.append(f"{sheet_text(tab)} on the tabs of {listed(tabs)} ({why})")
        tail = ("none carries its own Terminal Sheet Resistance" if own == 0 else
                f"{own} part{'s' if own != 1 else ''} {'carry' if own != 1 else 'carries'} "
                f"{'their' if own != 1 else 'its'} own")
        out.append(f"{GENERIC_NOTE_HEAD} used{where} where a part gives none: {'; '.join(parts)}; {tail}")
    out += [problems[r] for r in sorted(problems or {}, key=natural_key)]
    return out


def view_wording(setup) -> str:
    """Where a view's generic-terminal note says it applies: " in this stage's models" for a power stage (its models
    include the DC input model), " in this path's models" for a route, " in this load's / rail's models" else."""
    kind = type(setup).__name__
    word = {"ConverterSetup": "stage", "RouteSetup": "path", "DcLoadSetup": "load", "PdnSetup": "rail"}.get(kind, "view")
    return f" in this {word}'s models"


def merge_terminals(into: dict, more: dict) -> dict:
    """Add one model's terminal map (StackBuild.terminals) to `into`: a part that is a tab ("tab") in any model stays
    one, so its note names the lead frame's value."""
    for ref, g in more.items():
        if into.get(ref) != "tab":
            into[ref] = g
    return into


def note_generic_terminals(setups: list, config: Config, result: Optional["SimulationResult"] = None) -> list[str]:
    """Add each setup's terminal-sheet notes to its result's notes (the views: Results tab and report) and return
    the run's notes (every model's parts together; none when no part got a generic sheet and no field is unreadable).
    A view's parts are those of its own models (fine and extra runs), the board-wide model is the run's. With
    `result` its `generic_terminals` / `terminal_problems` are filled, so a split Simulate's merge_parts can rebuild
    ONE run note from its parts' maps. Nothing without analysis.generic_terminal_sheet: the perfect plates stand
    unsaid, as before."""
    if not config.analysis.generic_terminal_sheet:
        return []
    ohms = config.analysis.generic_terminal_sheet_ohms
    everyone: dict[str, bool] = {}
    bad_all: dict[str, str] = {}
    for s in setups:
        mine: dict[str, bool] = {}
        bad: dict[str, str] = {}
        for run in _model_runs(s):
            stack = {"terminals": dict(getattr(run.build, "terminals", {})),
                     "bad": dict(getattr(run.build, "terminal_problems", {}))}
            merge_terminals(everyone, stack["terminals"])
            bad_all.update(stack["bad"])
            if run is not getattr(s, "cavity", None):       # the board-wide model is the run's, not this view's
                merge_terminals(mine, stack["terminals"])
                bad.update(stack["bad"])
        res = getattr(s, "res", None)
        if res is not None and hasattr(res, "notes"):
            res.notes += [n for n in generic_terminal_notes(mine, ohms, view_wording(s), bad) if n not in res.notes]
    if result is not None:
        result.generic_terminals, result.terminal_problems = everyone, bad_all
    return generic_terminal_notes(everyone, ohms, "", bad_all)


def terminal_rect(fp, pads: list, metal: tuple):
    """Where a part's element joins the terminal on `pads` (one side of the part), from its `metal` pin value
    (analysis/pins.py [A78]): the first rectangle whose terminal name (pad number or schematic pin name) is one of
    these pads', W x H mm in the footprint's frame turned with it (KiCad's angle, geometry.shapes.rotate), centred on
    the side's largest pad when that pad holds at least half of their area (a tab: its few small leads beside it
    don't pull the die off it), else on their area-weighted centre, moved by its @dx/dy (the footprint's frame).
    A shapely polygon in board mm, or None: no rectangle for this side (the whole terminal, as before)."""
    from shapely.geometry import Polygon
    from ..geometry.shapes import pad_shape, rotate
    from .pins import terminal_pads
    if not metal or fp is None:
        return None
    ids = {id(p) for p in pads}
    hit = next((r for r in metal if any(id(p) in ids for p in terminal_pads(fp, r[0]))), None)
    if hit is None:
        # the pads of a side are the model's (a copy per what-if board): match by number as well
        numbers = {str(p.number) for p in pads}
        hit = next((r for r in metal if any(str(p.number) in numbers for p in terminal_pads(fp, r[0]))), None)
    if hit is None:
        return None
    _, w, h, dx, dy = hit
    areas = np.array([getattr(pad_shape(p), "area", 0.0) or 0.0 for p in pads])
    big = int(np.argmax(areas)) if len(areas) else 0
    if areas.sum() > 0 and areas[big] >= areas.sum() / 2:
        cx, cy = pads[big].position
    else:
        wt = areas if areas.sum() > 0 else np.ones(len(pads))
        cx = float(np.dot(wt, [p.position[0] for p in pads]) / wt.sum())
        cy = float(np.dot(wt, [p.position[1] for p in pads]) / wt.sum())
    ox, oy = rotate((dx, dy), fp.angle)
    corners = [rotate((sx * w / 2, sy * h / 2), fp.angle) for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
    return Polygon([(cx + ox + x, cy + oy + y) for x, y in corners])


def _in_rect(st: StackBuild, nodes: list, rect) -> list:
    """The grid nodes whose cell overlaps `rect` (terminal_rect; cells_overlap, as a pad's nodes [A88]), else the
    one nearest its centre (no node of `nodes` in the cells it covers): never none, so the part keeps its
    connection."""
    xy = np.array([st.xy(n) for n in nodes])
    inside = cells_overlap(rect, xy[:, 0], xy[:, 1], st.d)
    if inside.any():
        return [n for n, keep in zip(nodes, inside) if keep]
    c = rect.centroid
    return [nodes[int(np.argmin(np.hypot(xy[:, 0] - c.x, xy[:, 1] - c.y)))]]


def part_lid(st: StackBuild, pads: list, ref: str, snap: float, bond_um: Optional[float] = None,
             sheet: Optional[float] = None, entry_r: Optional[float] = None, fed: bool = False, rect=None,
             side: str = "F.Cu") -> tuple[Optional[LidNode], list[Branch]]:
    """One side of a lumped part (its pads of one net): the part's metal on that side as a node of its own (its lid,
    peec.LidNode, over the pads' area-weighted centre) and a `bond` branch from every grid node of their net under
    the pads (pad_nodes: the cells they overlap [A88]; the nearest node when none is there) to the lid. The bonds share
    the side's solder joint, SOLDER_RHO × its thickness over the pads' area [A65], in parallel (each N times it):
    `bond_um` µm (the part's pin value `bond`, analysis/pins.py; 0 a perfect bond, as BOND_MIN_UM), else SOLDER_UM.
    The metal itself is taken as a perfect conductor: the current hands over where the copper brings it, within the
    transfer length √(r_c / R_sheet) of where it reaches the pad [Berger 1972] (~0.14 mm in 35 µm copper at 75 µm).

    `sheet` (Ω per square; terminal_of): the metal is a resistive sheet instead [A70]: a terminal node above every
    grid node under the pads (each soldered to its own with that node's share of the joint), neighbouring terminal
    nodes joined by `sheet` (a strip of metal a pitch long, as wide as the pads across it: terminal_nodes [A88]),
    the part's current entering the
    terminal evenly over it: from the lid (returned: the part's branch ends there) to every terminal node, equal
    branches of `entry_r` in all (else one square, `sheet`). A thin terminal (an inductor's clip) then shares a pad
    with the copper under it, as two sheets in parallel, instead of bypassing it from its edge. `fed`: a power
    stage's tab, whose current is fed in rather than carried by a part branch (switch_lids): no hub, the current
    enters the terminal's nodes evenly (st.side_spread), and the returned lid is the terminal node nearest the centre.
    `rect` (terminal_rect, the part's `metal` pin value [A78]): with a sheet, the current enters and leaves it only
    over the terminal nodes inside that rectangle (the whole terminal is still soldered to the copper and conducts);
    without a sheet the plate is perfect and the rectangle changes nothing.
    A through-hole side (its pins in plated holes: tht_pins) is joined at the pins' barrels instead, on every layer
    (tht_bonds), on the layer its current enters (`side`, the part's; st.pin_feed where the solder ends short of
    it); `sheet` and `rect` do not apply to a pin.
    (None, []) when no node of the pads' net is near."""
    from ..geometry.shapes import pad_shape
    pins = tht_pins(pads)
    if pins and not fed:
        return tht_bonds(st, pads, pins, ref, snap, bond_um, side)
    nodes = pad_nodes(st, pads)
    if not nodes:
        p = pads[0]
        n = next((n for n in (st.node(l, *p.position, p.net, snap) for l in p.layers) if n), None)
        nodes = [n] if n else []
    if not nodes:
        return None, []
    areas = np.array([getattr(pad_shape(p), "area", 0.0) or 0.0 for p in pads])      # mm²
    w = areas if areas.sum() > 0 else np.ones(len(pads))
    cx = float(np.dot(w, [p.position[0] for p in pads]) / w.sum())
    cy = float(np.dot(w, [p.position[1] for p in pads]) / w.sum())
    k = nodes[0][0]
    g = st.grids[k]
    lid = LidNode(k, min(max(int(round((cx - g.x0) / g.d)), 0), g.nx - 1),
                  min(max(int(round((cy - g.y0) / g.d)), 0), g.ny - 1), st.n_lids)
    st.n_lids += 1
    rc = BOND_RC if bond_um is None else SOLDER_RHO * max(bond_um, BOND_MIN_UM) * 1e-6
    r = rc / (max(float(areas.sum()), 1e-3) * 1e-6) * len(nodes)            # N bonds in parallel: the side's joint
    if not sheet or len(nodes) < 2:
        return lid, [Branch(n, lid, (lambda f, r=r: complex(r)), ref, "bond") for n in nodes]
    top, branches = terminal_nodes(st, nodes, r, sheet, ref, pads_outline(pads))
    # where the part's element joins the terminal: all of it, or the nodes inside its `metal` rectangle [A78]
    entering = _in_rect(st, nodes, rect) if rect is not None else nodes
    if rect is not None:            # the lid over the rectangle's centre: where the element's current stands (its
        c = rect.centroid           # position counts for the loop's moment)
        lid = LidNode(lid[0], min(max(int(round((c.x - g.x0) / g.d)), 0), g.nx - 1),
                      min(max(int(round((c.y - g.y0) / g.d)), 0), g.ny - 1), lid.lid)
    if fed:
        # a tab whose current is fed in (switch_lids): no hub. The stage's current enters the terminal's nodes evenly
        # (st.side_spread, power._area_shares / switch_filaments), and the lid is the terminal node nearest the pads'
        # centre (where the switch's filament stands): a hub would join the terminal's nodes through its branches, a
        # path beside the sheet, and its r_e would add to the loop a resistance the package does not have
        near = min(entering, key=lambda n: (n[1] - lid[1]) ** 2 + (n[2] - lid[2]) ** 2)
        st.side_spread[(ref, pads[0].net)] = [top[n] for n in entering]
        return top[near], branches
    # the part's current enters its terminal evenly over it (the user, 2026-10-26: "spread evenly"; where a winding or
    # element joins its terminal is not known [A70]): from the lid (the part's side, where its branch ends) to every
    # terminal node, N branches of N·r_e in parallel (r_e in all), equal, so the current divides evenly as long as
    # r_e is large against the sheet's own differences; r_e is one square of the terminal at most (entry_r)
    re_ = entry_r if entry_r is not None else sheet
    n = len(entering)
    branches += [Branch(lid, top[nd], (lambda f, r=n * re_: complex(r)), ref, "bond") for nd in entering]
    return lid, branches


def pin_lids(st: StackBuild, board, pads: list, pin_params, snap: float) -> None:
    """The pins of fitted parts in holes cut out of the copper (shapes.cut_hole: a slot, a wide hole [A121]) whose
    side is not already a lumped part's terminal (st.side_lids): each pin's metal a lid joined to its holes' walls on
    every layer (tht_bonds), kept in st.pin_lids by pin name, for a current fed into the pin (power._barrel_feed).
    The pin is one piece of metal, so the copper decides where round the wall it hands its current over: fed evenly
    round the wall (or over the pad's face), the far side's share ran round the ring to where the copper leads away
    [A122]. The lid joins the wall on the layer the current enters (tht_bonds: the part's side, or where the
    solder ends); the pin's column (add_pin, with its own values) carries it on to the other layers."""
    from ..geometry.shapes import cut_hole
    groups: dict[str, list] = {}
    for p in pads:
        fp = board.footprint(p.footprint)
        if fp is None or fp.dnp or cut_hole(p) is None or (p.footprint, p.net) in st.side_lids:
            continue
        groups.setdefault(p.pin, []).append(p)
    for pin, ps in groups.items():
        # its solder joints named after the part: their I²R is the part's (power.dc_summary's joints, Thermal)
        fp = board.footprint(ps[0].footprint)
        lid, bonds = tht_bonds(st, ps, ps, fp.reference, snap, pin_params(fp.reference).bond,
                               "B.Cu" if fp.layer == "B.Cu" else "F.Cu")
        if lid is not None:
            st.branches += bonds
            st.pin_lids[pin] = lid


def lone_terminals(st: StackBuild, board, config: Config, plane_nets: set, pin_params) -> None:
    """The terminal metal of a fitted, modelled part whose pads lie on the model's copper but which is not a lumped
    part of this model (only one of its sides is on the model's nets: a damping resistor or a capacitor beside a power
    path, whose own current this model does not carry): over each such side's pads its terminal sheet (terminal_nodes
    [A70]: the part's own Terminal Sheet Resistance, else the generic one [A141]), soldered to the copper under it, with
    nothing feeding it. A current that crosses the pad then shares itself between the copper and the terminal, as on
    the lumped parts' pads; before 2026-12-12 such a pad was bare copper (the user: "all pad should have a generic
    Terminal Sheet Resistance if non was defined in the part itself"; a damping resistor's pad on an input path read
    full brightness beside the half-dim terminals of its neighbours). Nothing without a sheet (generic off, or the
    part's own 0): the pad stays bare copper, as before. A through-hole side, a side already a lid (st.side_lids) or a
    pin's own metal (st.pin_lids) is left alone."""
    for fp in board.footprints:
        if getattr(fp, "dnp", False):
            continue
        model = config.model_for(fp.reference)
        if model is None or model.kind == "open":
            continue
        fpads = [p for p in model_pads(fp, model) if p.net in plane_nets]
        # a part this model already gave its terminals (a lumped part, a vertical FET's drain under its die, a stage's
        # tab: record_terminal noted it; a FET's drain side is no side_lids entry) keeps them: a second sheet over its
        # pads would double its metal
        done = fp.reference in st.terminals or fp.reference in st.terminal_problems
        if not fpads or done or all((fp.reference, p.net) in st.side_lids for p in fpads):
            continue
        if not part_conducts(model):     # an op-amp's or a buffer's pins: an IC's leads, no end cap to assume
            continue
        sheet, generic = terminal_sheet_for(fp, config.analysis, tab=power_tab(fp, fpads))
        if not sheet:
            continue
        bond_um = pin_params(fp.reference).bond
        rc = BOND_RC if bond_um is None else SOLDER_RHO * max(bond_um, BOND_MIN_UM) * 1e-6
        for net in dict.fromkeys(p.net for p in fpads):
            side = [p for p in fpads if p.net == net]
            if (fp.reference, net) in st.side_lids or tht_pins(side) or any(p.pin in st.pin_lids for p in side):
                continue
            nodes = pad_nodes(st, side)
            if len(nodes) < 2:
                continue
            from ..geometry.shapes import pad_shape
            area = sum(getattr(pad_shape(p), "area", 0.0) or 0.0 for p in side)
            r = rc / (max(float(area), 1e-3) * 1e-6) * len(nodes)       # the side's joint over its nodes
            _, branches = terminal_nodes(st, nodes, r, sheet, fp.reference, pads_outline(side))
            st.branches += branches
            record_terminal(st, fp, generic)


PIN_DRILL_SHARE = 0.5       # a through-hole pad holds the part's pin when its hole is at least this share of the widest


def tht_pins(pads: list) -> list:
    """The pads of one side of a part whose plated holes hold its pin: through-hole pads (spanning layers) with the
    side's widest hole, or one at least PIN_DRILL_SHARE of it. A footprint's small plated holes beside them (a
    current sensor's or a power connector's stitching vias) are vias, not pins. [] when the side is not through-hole
    (an SMD part, or a side with any SMD pad: its metal sits on the pads)."""
    tht = [p for p in pads if p.pad_type == "thru_hole" and len(p.layers) > 1 and p.drill > 0]
    if not tht or len(tht) < len([p for p in pads if p.pad_type != "np_thru_hole"]):
        return []
    widest = max(p.drill for p in tht)
    return [p for p in tht if p.drill >= PIN_DRILL_SHARE * widest]


def tht_bonds(st: StackBuild, pads: list, pins: list, ref: str, snap: float, bond_um: Optional[float] = None,
              side: str = "F.Cu") -> tuple[Optional[LidNode], list[Branch]]:
    """One through-hole side of a lumped part: its lid (over the pins' area-weighted centre) joined to the copper
    where the pins' barrels meet each layer (joint_weights round each hole, barrel_rows per layer), every joint a
    `bond` branch with its share of the side's solder joint (part_lid's: SOLDER_RHO x thickness over the pads' area,
    split over the joints by their weights, the layers and the pins). The pin's current then reaches every layer
    through the barrel and spreads from there over the pad and the pours, as round a soldered pin. Until 2026-11-27
    such a side was bonded across its pads' whole face on its first layer like an SMD part's: a perfect plate over
    the pad (its copper dark, carrying nothing), every inner layer's current forced up through whichever via stood
    next to that face (one via read 142 % of its rating while its neighbours carried little) [A121].
    The joints are on one layer: where the pin's current enters the board, the part's `side`, or where its solder
    ends short of that side (st.pin_feed, pins.feed_layer), else the nearest of the pin's layers in the model by
    height; a pin without a column in the model (st.pin_columns: outside its region) on every layer it has. The
    pin's column (add_pin: a copper-filled hole, or the pin's own values) joins the other layers with its resistance
    and inductance: bonded on every layer, the lid was an inductance-free path between the layers beside it (a
    connector's ground pin a perfect stitch in the AC models) and bypassed a pin's own values."""
    from ..geometry.shapes import pad_shape
    areas = np.array([getattr(pad_shape(p), "area", 0.0) or 0.0 for p in pins])
    w = areas if areas.sum() > 0 else np.ones(len(pins))
    cx = float(np.dot(w, [p.position[0] for p in pins]) / w.sum())
    cy = float(np.dot(w, [p.position[1] for p in pins]) / w.sum())
    joints_of = []                       # per pin: [(node, its share within the pin)]
    for p in pins:
        jw = joint_weights(st, p.position, p.drill, p)
        pts = [(i, j) for i, j, _ in jw]
        if p.pin not in getattr(st, "pin_columns", {p.pin}):
            # no column in this model (the pin outside its region): joined on every layer it has, as nothing else
            # joins them here
            rows = barrel_rows(st, p.net, p.position, list(p.layers), pts, snap + hole_reach(p))
        else:
            feed = st.pin_feed.get(p.pin, side)
            # the feed layer, else the pin's layers the model has, nearest the feed layer's height first (a bottom
            # part on a model of inner layers enters on the lower one); the part's side when the height is unknown
            z = dict(zip(st.names, st.z))
            z_feed = z.get(feed, max(st.z) if feed != "B.Cu" else min(st.z))
            order = sorted([l for l in p.layers if l in z], key=lambda l: (l != feed, abs(z[l] - z_feed)))
            rows = []
            for layer in order:
                rows = barrel_rows(st, p.net, p.position, [layer], pts, snap + hole_reach(p))
                if rows:
                    break
        if rows:
            joints_of.append([(n, wt / len(rows)) for row in rows for n, (_, _, wt) in zip(row, jw)])
    if not joints_of:
        return None, []
    k = joints_of[0][0][0][0]
    g = st.grids[k]
    lid = LidNode(k, min(max(int(round((cx - g.x0) / g.d)), 0), g.nx - 1),
                  min(max(int(round((cy - g.y0) / g.d)), 0), g.ny - 1), st.n_lids)
    st.n_lids += 1
    rc = BOND_RC if bond_um is None else SOLDER_RHO * max(bond_um, BOND_MIN_UM) * 1e-6
    all_area = float(sum(getattr(pad_shape(p), "area", 0.0) or 0.0 for p in pads))
    r = rc / (max(all_area, 1e-3) * 1e-6)                # the side's joint in all
    share: dict[tuple, float] = {}                        # a node's share of it, the pins' joints together
    for js in joints_of:
        for n, wt in js:
            share[n] = share.get(n, 0.0) + wt / len(joints_of)
    return lid, [Branch(n, lid, (lambda f, r=r / s: complex(r)), ref, "bond") for n, s in share.items() if s > 0]


def pads_outline(pads: list):
    """The pads' outlines as one shape (their union, overlapping pads of a pin once), None without any."""
    from ..geometry.shapes import pad_shape
    shapes = [s for s in (pad_shape(p) for p in pads) if s is not None and not s.is_empty]
    return unary_union(shapes) if shapes else None


def sheet_widths(st: StackBuild, pairs: list, shape) -> np.ndarray:
    """The width of `shape` (the pads' outline) across each terminal sheet branch, a fraction of the pitch (0 to 1):
    for a branch from node (k, i, j) to its +x neighbour the length of the line half a pitch beyond the node, across
    its row's band (y ± d/2), inside the shape; likewise for a +y neighbour [A88]. A terminal's nodes are those whose
    cell overlaps its pads (pad_nodes), so its outer rows stand for cells the pad covers only in part: taken a full
    pitch wide, a 4 mm terminal on a 0.4 mm grid whose edges lay on nodes conducted as 4.4 mm (+10 %). Across the
    branches the widths add up to the shape's own, as the copper's strips' do (peec.Grid.wx: the copper crossing the
    strip's midpoint line), at every grid offset. The cuts are shifted as cells_overlap's cells (CELL_TIE), so a cut
    on the shape's outline counts as its nodes do."""
    import shapely
    if not pairs:
        return np.zeros(0)
    d = st.d
    h, e = d / 2, CELL_TIE * d
    ends = np.array([(a[1], a[2], b[1] - a[1]) for a, b in pairs])
    g = st.grids[pairs[0][0][0]]
    x, y = g.xy(ends[:, 0], ends[:, 1])
    x, y = x - e, y - e
    along_x = ends[:, 2] == 1
    # the cut through the branch's middle, a pitch long: across y for an x branch, across x for a y branch; both end
    # at (x + d/2, y + d/2)
    start = np.stack([np.where(along_x, x + h, x - h), np.where(along_x, y - h, y + h)], 1)
    cuts = shapely.linestrings(np.stack([start, np.stack([x + h, y + h], 1)], 1))
    return np.clip(shapely.length(shapely.intersection(cuts, shape)) / d, 0.0, 1.0)


def terminal_nodes(st: StackBuild, nodes: list, r_bond: float, sheet: float, ref: str, shape=None
                   ) -> tuple[dict, list[Branch]]:
    """A part's terminal metal as a resistive sheet over the grid nodes `nodes` under its pads [A70]: a terminal node
    (a LidNode) above each, soldered to it by a `bond` branch of r_bond (that node's share of the joint), and
    neighbouring terminal nodes joined by `sheet` Ω per square, each a `sheet` branch from a node to its +x or +y
    neighbour (terminal_vectors draws their currents). A branch is a strip a pitch long and as wide as `shape` (the
    pads' outline) is across it (sheet_widths [A88]): `sheet` / that width's fraction of the pitch, none where the
    shape does not reach across; without `shape` every branch a full square.
    ({grid node: its terminal node}, the branches); part_lid and die_branches join the part to the terminal nodes."""
    top = {}
    for n in nodes:
        top[n] = LidNode(n[0], n[1], n[2], st.n_lids)
        st.n_lids += 1
    branches = [Branch(n, top[n], (lambda f, r=r_bond: complex(r)), ref, "bond") for n in nodes]
    pairs = [(n, nb) for n in top for nb in ((n[0], n[1] + 1, n[2]), (n[0], n[1], n[2] + 1)) if nb in top]
    widths = sheet_widths(st, pairs, shape) if shape is not None else np.ones(len(pairs))
    for (a, b), w in zip(pairs, widths):
        if w > 1e-3:                # narrower than a thousandth of the pitch: no metal across (a cut on the outline)
            branches.append(Branch(top[a], top[b], (lambda f, R=sheet / float(w): complex(R)), ref, "sheet"))
    return top, branches


def terminal_vectors(st: StackBuild, sol: Solution, scale: float = 1.0, density: bool = False) -> dict:
    """The current the parts' terminal sheets carry over each layer (terminal_nodes' `sheet` branches [A70]), as
    sol.sheet_vectors gives the copper's: at each terminal node the mean of the sheet branches touching it in x and
    in y, per pitch (A/m per A), at the solution's dominant phase, times `scale`; density: also over the layer's
    copper thickness in A/mm² (as dc_vector_maps), so it adds to the copper's density as the current that flows
    there in the part's metal instead (the Preferences' "Terminal current", results/terminals.py).
    Sparse, only the terminal nodes: {layer: (i, j, Kx, Ky)} (int32, float32 arrays); {} without terminal sheets."""
    branches = st.plane.branches
    picks = [(n, b) for n, b in enumerate(branches) if b.kind == "sheet"]
    if not picks:
        return {}
    cur = np.asarray(sol.I_branch)[[n for n, _ in picks]] * np.exp(-1j * sol.dominant_phase())
    cur = cur.real
    a = np.array([tuple(b.a) for _, b in picks])
    b_ = np.array([tuple(b.b) for _, b in picks])
    along_x = b_[:, 1] != a[:, 1]                      # a branch to its +x neighbour, else to its +y one
    out = {}
    for k in np.unique(a[:, 0]):
        on = a[:, 0] == k
        # both ends of every branch, each with its current in x or in y
        ends = np.concatenate([a[on][:, 1:], b_[on][:, 1:]])
        c2, x2 = np.concatenate([cur[on]] * 2), np.concatenate([along_x[on]] * 2)
        keys, inv = np.unique(ends, axis=0, return_inverse=True)
        inv = np.ravel(inv)
        sx = np.bincount(inv, np.where(x2, c2, 0.0), len(keys))
        nx = np.bincount(inv, x2.astype(float), len(keys))
        sy = np.bincount(inv, np.where(x2, 0.0, c2), len(keys))
        ny = np.bincount(inv, (~x2).astype(float), len(keys))
        f = scale / (st.d * 1e-3) * (1.0 / st.t[int(k)] * 1e-6 if density else 1.0)
        kx = np.where(nx > 0, sx / np.maximum(nx, 1), 0.0) * f
        ky = np.where(ny > 0, sy / np.maximum(ny, 1), 0.0) * f
        out[st.names[int(k)]] = (keys[:, 0].astype(np.int32), keys[:, 1].astype(np.int32),
                                 kx.astype(np.float32), ky.astype(np.float32))
    return out


def add_terminal_vectors(fields: list[dict], weights: Optional[list[float]] = None) -> dict:
    """Several terminal_vectors fields on one grid added (each times its weight): the DC paths together
    (power.combine_dc). Nodes several fields share are summed."""
    out = {}
    for layer in {l for f in fields for l in f}:
        parts = [(f[layer], w) for f, w in zip(fields, weights or [1.0] * len(fields)) if layer in f]
        ii = np.concatenate([p[0] for p, _ in parts])
        jj = np.concatenate([p[1] for p, _ in parts])
        keys, inv = np.unique(np.stack([ii, jj], axis=1), axis=0, return_inverse=True)
        inv = np.ravel(inv)
        kx = np.bincount(inv, np.concatenate([p[2] * w for p, w in parts]), len(keys))
        ky = np.bincount(inv, np.concatenate([p[3] * w for p, w in parts]), len(keys))
        out[layer] = (keys[:, 0].astype(np.int32), keys[:, 1].astype(np.int32), kx.astype(np.float32),
                      ky.astype(np.float32))
    return out


def power_tab(fp, pads: list) -> bool:
    """Whether a part's terminals are a power package's lead frame (its generic sheet the tab's,
    terminal_sheet_for's `tab`): a transistor, a diode or an IC (reference Q, D or U) with a pad at least TAB_MM
    wide (its narrower side) among `pads`, the switch_lids rule [A65], whatever its model (a resistor, the short a
    series pass FET gets, a switch) or pin values. Before 2026-12-12 only die_side's resistor FETs and switch_lids'
    tabs counted: a pass FET modelled as a short got the 0.5 mΩ/□ end cap on its 10 mm drain tab (the verifier)."""
    ref = fp.reference.upper()
    if not ref[:1] in ("Q", "D", "U"):
        return False
    return max((min(p.size) for p in pads), default=0.0) >= TAB_MM


def die_side(fp, model, sides: list, entry: Optional[str]) -> Optional[int]:
    """Which side (0 / 1) of a lumped part is a vertical FET's drain tab with the die's resistance on it, or None
    [A68]: a transistor (reference Q...) modelled as a resistor with R > 0, its widest pad at least TAB_MM wide on
    exactly that side; the pin value `entry: tab` keeps the old single soldered metal (part_lid on both sides)."""
    if entry == "tab" or model.kind != "resistor" or not (model.params.get("R") or 0) > 0:
        return None
    if not fp.reference.upper().startswith("Q"):
        return None
    width = [max((min(p.size) for p in pads), default=0.0) for pads in sides]
    k = int(width[1] > width[0])
    return k if width[k] >= TAB_MM and width[k] > width[1 - k] else None


def die_branches(st: StackBuild, pads: list, lid, ref: str, model, bond_um: Optional[float] = None,
                 sheet: Optional[float] = None, less: float = 0.0, rect=None) -> list[Branch]:
    """A vertical FET's die over its drain tab [A68]: one `part` branch from every grid node under the tab's pads
    (pad_nodes) to the source side's lid, each N × the part's impedance plus that node's share of the solder joint
    (part_lid's r), so the N in parallel are the part (its currents add by name, as part_pairs' do). The on-resistance
    is the die's vertical cells' in parallel, evenly over its area, and r_ds·A ≫ the solder's r_c and the copper's
    spreading: the current leaves the copper evenly over the tab, not where it first reaches it.

    `sheet` (Ω per square, the part's Terminal Sheet Resistance [A70]): the tab's metal (the lead frame under the die)
    as a resistive sheet (terminal_nodes), soldered to the copper node by node, the die's branches standing on its
    nodes: the tab then conducts beside the copper under it. `less` Ω is taken off the part (the source side's even
    entry, part_lid's r_e), so the die and its entry together keep the part's value.

    `rect` (terminal_rect, the part's `metal` pin value for its drain [A78]): the die is that rectangle, smaller than
    the tab. With a sheet its branches stand only on the terminal nodes inside it (N_die × R each), the rest of the
    tab soldered and conducting as before. Without a sheet the tab is a perfect plate [A70]: every node under the pads
    soldered to one plate node (part_lid's bonds) and the die one branch from it, so the current hands over where the
    copper brings it, as at any perfect terminal."""
    from ..geometry.shapes import pad_shape
    nodes = pad_nodes(st, pads)
    if not nodes:
        return []
    area = max(float(sum(getattr(pad_shape(p), "area", 0.0) or 0.0 for p in pads)), 1e-3)     # mm²
    rc = BOND_RC if bond_um is None else SOLDER_RHO * max(bond_um, BOND_MIN_UM) * 1e-6
    n = len(nodes)
    r_joint = rc / (area * 1e-6) * n                    # one node's share of the tab's joint, as part_lid's bonds
    z = part_impedance(model)
    if sheet and n >= 2:
        top, bonds = terminal_nodes(st, nodes, r_joint, sheet, ref, pads_outline(pads))
        die = _in_rect(st, nodes, rect) if rect is not None else nodes
        m = len(die)
        return bonds + [Branch(top[nd], lid, (lambda f, z=z, m=m, c=less: m * (z(f) - c)), ref, "part")
                        for nd in die]
    if rect is not None:
        # a die smaller than its perfect tab: the tab a plate over the die's centre, soldered over all of its pads
        k, g, c = nodes[0][0], st.grids[nodes[0][0]], rect.centroid
        plate = LidNode(k, min(max(int(round((c.x - g.x0) / g.d)), 0), g.nx - 1),
                        min(max(int(round((c.y - g.y0) / g.d)), 0), g.ny - 1), st.n_lids)
        st.n_lids += 1
        return [Branch(nd, plate, (lambda f, r=r_joint: complex(r)), ref, "bond") for nd in nodes] + \
            [Branch(plate, lid, (lambda f, z=z, c=less: z(f) - c), ref, "part")]
    return [Branch(nd, lid, (lambda f, z=z, n=n, r=r_joint, c=less: n * (z(f) - c) + r), ref, "part")
            for nd in nodes]


TAB_MM = 1.0                # a switch's side with a pad this wide (its narrower side, mm) is a tab [A65]


def switch_lids(st: StackBuild, board: Board, config: Config, plane_nets: set[str], pin_params, snap: float):
    """Every power stage's switches (power.elements_of: FETs, catch diodes, integrated stages) whose side is a tab:
    that side's metal as a lid soldered over its pads (part_lid, its bonds added to the model, st.side_lids), so the
    stage's currents hand over where the copper brings them, as at a lumped part. A side is a tab by the part's pin
    value `entry` (analysis/pins.py), else when one of its pads is at least TAB_MM wide: a silicon FET's drain tab
    (LFPAK, PowerPAK, D2PAK), a diode's cathode. Narrower pads (a chip-scale GaN FET's bars and bumps, an IC's
    pins) keep the even spread over each pin's copper [A51]: there the die spreads the current over them. The lid
    floats otherwise (no part branch): the tab joins its pads' copper, and power._area_shares feeds it. A part with a
    Terminal Sheet Resistance (terminal_of [A70]) has its tab as that sheet, the current fed in evenly over it
    (part_lid's `fed`, st.side_spread); without one the tab is a perfect plate, as before."""
    from .power import ConverterError, elements_of
    done = set(st.side_lids)
    for spec in config.stages():
        try:
            elements = elements_of(board, spec)
        except ConverterError:
            continue
        for el in elements:
            entry = pin_params(el.ref).entry
            if entry == "even":
                continue
            for pads in (el.a, el.b):
                net = pads[0].net
                if net not in plane_nets or (el.ref, net) in done:
                    continue
                done.add((el.ref, net))
                if entry != "tab" and max(min(p.size) for p in pads) < TAB_MM:
                    continue
                sheet, generic = terminal_sheet_for(el.fp, config.analysis, tab=True)     # a lead frame
                record_terminal(st, el.fp, generic)
                rect = terminal_rect(el.fp, pads, pin_params(el.ref).metal)     # its die or clip's contact [A78]
                lid, bonds = part_lid(st, pads, el.ref, snap, pin_params(el.ref).bond, sheet, fed=True, rect=rect)
                if lid is not None:
                    st.branches += bonds
                    st.side_lids[(el.ref, net)] = lid


def part_conducts(model) -> bool:
    """Whether a part's model is a branch of the copper models: one with an impedance (a short, resistor, capacitor,
    inductor or ferrite). A part without one (an op-amp's `amplifier`, a `buffer`, a capacitor without capacitance:
    ComponentModel.impedance is None at every frequency) keeps its pads' metal (its lids, part_lid) but no branch
    joins its two sides [A84]; an `open` part is left out altogether, as before.

    It used to be a 1 TΩ branch (part_impedance). That carries nothing, but it counts as a connection: a piece of
    copper joined to the rest by nothing else (a supply pad the coarse board-wide grid leaves alone, with the part's
    lid) lost its own potential reference (PlaneStack._components), and its potential was set by 1e-12 S beside the
    lid's ~5e5 S solder joint, below double precision's resolution [Higham 2002]: the Schur complement's LU had a
    pivot of round-off size (|U_ii| from 1e-12 to 4.6e6), its solves were wrong by 7x, and GMRES stalled at every
    frequency (a sense path on a second real board: 1528 iterations, residual 0.89 -> 0.75; without the 1 TΩ branches
    38-169 iterations)."""
    # impedance() is None for these kinds whatever the frequency (a capacitor's is finite at every f > 0)
    return model is not None and model.impedance(1.0) is not None


def part_impedance(model) -> Callable[[float], complex]:
    """A part model as a branch impedance: its own impedance (an open part as 1 TΩ; the copper models make no branch
    of such a part, part_conducts) plus the mounting inductance MOUNT_L of its pads and escapes."""
    return lambda f, mdl=model: (mdl.impedance(f) or complex(1e12)) + 2j * math.pi * f * MOUNT_L


def add_vertical(st: StackBuild, net: str, pos, span: list[str], drill_mm: float, name: str, snap: float,
                 filled: bool = False) -> int:
    """Chain a via/pad's connections between consecutive plane layers where it touches its own net (filled: a
    part's pin in the hole, see via_impedance)."""
    nodes = [n for n in (st.node(l, pos[0], pos[1], net, snap) for l in span if l in st.names) if n]
    added = 0
    for a, b in zip(nodes, nodes[1:]):
        length = abs(st.z[a[0]] - st.z[b[0]])
        st.branches.append(Branch(a, b, via_impedance(length, drill_mm * 1e-3, filled=filled), name, "via",
                                  drill_mm * 5e-4))
        added += 1
    return added


RING_POINTS = 8                 # the fewest points a barrel's circle has (joint_weights)
WEIGHT_MIN = 0.01               # a joint node's smallest share of the barrel's current
PIN_JOINTS_MAX = 48         # a through-hole pin's joints to each layer, around its barrel, at most (about 1.5 cells apart)


def pin_joints(drill_mm: float, d_mm: float) -> int:
    """How many joints a through-hole pin of `drill_mm` gets to each layer on a grid of pitch `d_mm`: one per ~1.5
    cells of its ring's circumference (radius drill/2 + d/2), 1 to PIN_JOINTS_MAX. A ring about one cell round (a
    small via) keeps one joint."""
    return max(1, min(PIN_JOINTS_MAX, int(round(math.pi * drill_mm / (1.5 * d_mm)))))


def pin_column(params, drill_mm: float, part_side: str, z_phys: dict) -> tuple:
    """What add_pin needs for a pin with its own values (analysis/pins.py): (soldered and unsoldered conductance
    per metre, the soldered height (z_low, z_high) in metres)."""
    t = z_phys.get("F.Cu", max(z_phys.values())) - z_phys.get("B.Cu", min(z_phys.values()))
    g_solder, g_open = column_conductance(params, drill_mm, t)
    return g_solder, g_open, solder_span(params, part_side, z_phys)


def _column_z(column: Optional[tuple], drill_mm: float, filled: bool, za: float, zb: float):
    """A pin's piece between heights za and zb as an impedance: the built-in via / copper-filled hole
    (via_impedance), or its column's soldered and unsoldered parts in series (pins.segment_impedance)."""
    length = abs(za - zb)
    if column is None:
        return via_impedance(length, drill_mm * 1e-3, filled=filled)
    g_solder, g_open, (lo, hi) = column
    soldered = max(0.0, min(max(za, zb), hi) - max(min(za, zb), lo))
    return segment_impedance(length, soldered, drill_mm, g_solder, g_open)


def joint_weights(st: StackBuild, pos, drill_mm: float, pad=None) -> list[tuple[int, int, float]]:
    """The joints of a via or pin at `pos` as (i, j, weight): its barrel's current spread over the grid nodes round
    the hole, weights summing to 1, the same nodes on every layer (one origin and pitch, `_make_build`) [A95].

    The barrel is `pin_joints` (at least RING_POINTS) points evenly round a circle of radius drill/2, each shared
    over the four nodes round it by bilinear weights, so the weights move continuously with the hole's position and
    size: the centre of the spread current is the hole's own and the ring's radius is the barrel's. (Joints rounded
    to whole cells, as before 2026-11-06, jumped when the ring gained a joint: a radial plane pair's inductance by
    15 % between drill/d 0.70 and 0.75 at 0.4 mm cells.) Weights below WEIGHT_MIN are dropped and the rest scaled
    to sum to 1.

    `pad`: a pad whose hole is cut out of its copper (shapes.cut_hole: a slot, or HOLE_CUT_MM and wider): the points
    go evenly round its hole's own outline, half a cell out from the wall (where the copper is), a slot's along its
    straight sides too [A121]; the barrel then meets every layer where its wall really is."""
    from ..geometry.shapes import cut_hole, hole_ring
    g = st.grids[0]
    w: dict[tuple[int, int], float] = {}
    hole = cut_hole(pad) if pad is not None else None
    if hole is not None:
        ring = hole.buffer(st.d / 2).exterior.length
        k = max(RING_POINTS, min(PIN_JOINTS_MAX, int(round(ring / (1.5 * st.d)))))
        for x, y in hole_ring(pad, st.d / 2, k):
            fi, fj = (x - g.x0) / st.d, (y - g.y0) / st.d
            i0, j0 = int(math.floor(fi)), int(math.floor(fj))
            ti, tj = fi - i0, fj - j0
            for di, dj, a in ((0, 0, (1 - ti) * (1 - tj)), (1, 0, ti * (1 - tj)), (0, 1, (1 - ti) * tj),
                              (1, 1, ti * tj)):
                w[(i0 + di, j0 + dj)] = w.get((i0 + di, j0 + dj), 0.0) + a / k
        keep = {ij: a for ij, a in w.items() if a >= WEIGHT_MIN}
        tot = sum(keep.values())
        return [(i, j, a / tot) for (i, j), a in sorted(keep.items())]
    k = max(RING_POINTS, pin_joints(drill_mm, st.d))
    ci, cj = int(round((pos[0] - g.x0) / st.d)), int(round((pos[1] - g.y0) / st.d))      # the nearest node
    rho = drill_mm / (2 * st.d)                                 # the circle's radius in cells
    for m in range(k):
        fi = ci + rho * math.cos(2 * math.pi * m / k)           # in cells from that node
        fj = cj + rho * math.sin(2 * math.pi * m / k)
        i0, j0 = int(math.floor(fi)), int(math.floor(fj))
        ti, tj = fi - i0, fj - j0
        for di, dj, a in ((0, 0, (1 - ti) * (1 - tj)), (1, 0, ti * (1 - tj)), (0, 1, (1 - ti) * tj), (1, 1, ti * tj)):
            w[(i0 + di, j0 + dj)] = w.get((i0 + di, j0 + dj), 0.0) + a / k
    keep = {ij: a for ij, a in w.items() if a >= WEIGHT_MIN}
    tot = sum(keep.values())
    return [(i, j, a / tot) for (i, j), a in sorted(keep.items())]


def barrel_rows(st: StackBuild, net: str, pos, span: list[str], pts: list, snap: float) -> list[list]:
    """Per layer of `span` the barrel at `pos` joins: its joint nodes at the points `pts` (joint_weights' (i, j)),
    each the layer's own node there, else its copper nearest that point within 0.75 cells, else the copper nearest
    the hole's centre within `snap`. A layer without the net's copper near the hole is left out."""
    rows = []
    for layer in span:
        li = st.index(layer)
        if li is None:
            continue
        centre = st.node(layer, pos[0], pos[1], net, snap)
        if centre is None:
            continue                                # no copper of this net here: the barrel does not join this layer
        g = st.grids[li]
        own = g.nets.index(net) if g.label is not None and net in g.nets else None
        row = []
        for i, j in pts:
            if 0 <= i < g.nx and 0 <= j < g.ny and g.node[i, j] and (own is None or g.label[i, j] == own):
                row.append((li, i, j))              # the shared point: the same xy as on every other layer
            else:
                x, y = g.xy(i, j)
                row.append(st.node(layer, float(x), float(y), net, 0.75 * st.d) or centre)
        rows.append(row)
    return rows


def hole_reach(pad) -> float:
    """How far a pad's copper can be from its centre at most because of its cut hole (shapes.cut_hole): half the
    hole's longer side, 0 when its hole is not cut (the nearest copper is then within the usual snap)."""
    from ..geometry.shapes import cut_hole
    if pad is None or cut_hole(pad) is None:
        return 0.0
    return max(pad.slot) / 2 if pad.slot else pad.drill / 2


def add_pin(st: StackBuild, net: str, pos, span: list[str], drill_mm: float, name: str, snap: float,
            filled: bool = False, column: Optional[tuple] = None, pad=None) -> int:
    """A via's or through-hole pad's barrel between consecutive layers, joined to each layer all around it: one
    branch per joint node (joint_weights) between the same grid points on every layer, each with the barrel's
    impedance over the node's share of the current (together the barrel's own) [A89] [A95]. The user, of a big connector pin's map: "the current density around
    that area looks odd": joined at the one node nearest its centre, the whole pin current entered a layer at one
    cell on the ring's edge, a point source with a hot spot that is not there. A ring smaller than a cell is a smear
    over the four nodes round it. A layer without the net's copper at a joint point (a pad smaller than the ring, a
    thermal relief's gap) takes its own copper nearest that point within 0.75 cells, else the copper nearest the
    hole's centre within `snap`; a layer with no copper of the net near the hole is not joined (a blind or buried
    via's span ends there, an antipad). `column` (pin_column): the pin's own values (material, solder fill) instead
    of a copper-filled hole. `pad`: the through-hole pad, whose hole may be cut out of the copper (a slot, a big
    hole): the joints round its outline (joint_weights), its copper looked for beyond the hole [A121]."""
    joints = joint_weights(st, pos, drill_mm, pad)
    pts = [(i, j) for i, j, _ in joints]
    rows = barrel_rows(st, net, pos, span, pts, snap + hole_reach(pad))     # per layer: its joint nodes
    added = 0
    for a, b in zip(rows, rows[1:]):
        z = _column_z(column, drill_mm, filled, st.z[a[0][0]], st.z[b[0][0]])
        for na, nb, (_, _, wgt) in zip(a, b, joints):
            st.branches.append(Branch(na, nb, (lambda f, z=z, wgt=wgt: z(f) / wgt), name, "via", drill_mm * 5e-4, wgt))
            added += 1
    return added


def via_groups(st: StackBuild, branches) -> list[tuple]:
    """Every via or pin barrel segment of `branches` as one: [(branch indices, name, radius m, x mm, y mm, layer
    index a, layer index b)]. add_pin joins a via to each layer at k points around its barrel, k parallel branches
    with the via's name between the same two layers: their currents add, and the segment sits at the joints' mean
    weighted by their shares of the current [A95] (the via's centre; one joint: its node). Reports, Thermal and the DC models count vias through this, so a via
    is one via however many joints it has."""
    groups: dict[tuple, list] = {}
    for k, b in enumerate(branches):
        if b.kind != "via":
            continue
        x, y = st.xy(b.a)
        w = float(b.weight)
        g = groups.get((b.name, b.a[0], b.b[0]))
        if g is None:
            groups[(b.name, b.a[0], b.b[0])] = [[k], float(b.radius), w * x, w * y, w]
        else:
            g[0].append(k)
            g[2] += w * x
            g[3] += w * y
            g[4] += w
    return [(tuple(ix), name, r, sx / sw, sy / sw, a, b)
            for (name, a, b), (ix, r, sx, sy, sw) in groups.items()]


def vertical_branches(st: StackBuild, net: str, pos, span: list[str], drill_mm: float, name: str) -> list[Branch]:
    """The branches add_vertical would create, without adding them (fix candidates)."""
    snap = max(1.5 * st.d, 0.4)
    nodes = [n for n in (st.node(l, pos[0], pos[1], net, snap) for l in span if l in st.names) if n]
    return [Branch(a, b, via_impedance(abs(st.z[a[0]] - st.z[b[0]]), drill_mm * 1e-3), name, "via", drill_mm * 5e-4)
            for a, b in zip(nodes, nodes[1:])]


# --------------------------------------------------------------------------- one route
@dataclass
class ModelRun:
    """One plane model of one route: its stack, the route's excitation on it, and the solutions."""
    build: StackBuild
    exc: RouteExcitation
    sols: dict = field(default_factory=dict)      # f -> Solution (None when the solve failed)
    planned: list[float] = field(default_factory=list)
    loops: list = field(default_factory=list)     # RouteExcitation per shunt loop of a signal path (find_shunts)
    loop_m: dict = field(default_factory=dict)    # f -> [loop moment per ampere (complex 3-vector) or None]

    def ok(self) -> dict:
        """The solutions that succeeded, by frequency."""
        return {f: s for f, s in self.sols.items() if s is not None}


@dataclass
class RouteSetup:
    """Everything needed to solve (and re-solve with modifications) one route."""
    spec: NetSpec
    route: Route
    res: RouteResult
    fine: ModelRun
    cavity: Optional[ModelRun]
    drv_ret: Pad
    rcv_ret: Pad
    route_refs: list[str]
    main_ref: str
    h_mm: float
    harmonics: np.ndarray
    issues: list[Issue] = field(default_factory=list)
    t_start: float = 0.0
    currents: Optional[np.ndarray] = None      # signal current per harmonic (A peak)
    path: Optional[tuple] = None               # (summary rows, emi.path.PathResult) of the signal path
    response_fn: Optional[Callable] = None     # f array -> v_receiver / v_source (complex) of the path's circuit
    amp_gains: list = field(default_factory=list)   # [(op-amp, f array -> its stage gain)]
    loop_weights: Optional[Callable] = None    # f array -> [complex weight per shunt loop ..., the receivers'
                                               # loop]: loop current / path mean current (band_moments)
    f_ref: float = 0.0                         # inductive reference frequency, max(f0, F_REF_MIN)
    network: Optional["NetworkPath"] = None    # the path's whole circuit for its currents (NetworkPath), or None
    bode_end: str = ""                         # a path through a logic buffer: the first buffer's input pin, where
                                               # its linear response (the Bode) ends; "" for the receiver

    # the fine model (kept as attributes for callers that only need one model)
    @property
    def build(self) -> StackBuild:
        """The fine model's build."""
        return self.fine.build

    @property
    def exc(self) -> RouteExcitation:
        """The route's excitation on the fine model."""
        return self.fine.exc

    @property
    def spectrum_run(self) -> ModelRun:
        """The model whose loop moment feeds the emission estimate."""
        return self.cavity if self.cavity is not None else self.fine

    def issue(self, rules, check, message, loc, severity=None, **kw):
        """Add an issue for this route (unless its check is switched off)."""
        sev = resolve_severity(check, rules.severity, severity)
        if sev != "off":
            self.issues.append(Issue(check, sev, self.spec.name, message, (round(loc[0], 4), round(loc[1], 4)), **kw))


def _route_references(board: Board, route: Route) -> tuple[list[str], str, float]:
    """(reference layers of the route in stackup order, the dominant one, its height in mm)."""
    weight: dict[str, float] = {}
    for seg in route.segments:
        for name, _ in reference_layers(board, seg.layer):
            weight[name] = weight.get(name, 0.0) + seg.length
    if not weight:
        return [], "", 0.0
    best = max(weight, key=weight.get)
    users = {s.layer for s in route.segments if best in [r[0] for r in reference_layers(board, s.layer)]}
    h = min(board.stackup.distance(best, l) for l in users)
    order = board.copper_layers
    return sorted(weight, key=order.index), best, h


def _choose_pitch(h_mm: float, bbox, n_layers: int, max_nodes: int, grid_mm="auto", resolution: float = 1.0
                  ) -> float:
    """The grid pitch (mm): the dielectric height (or grid_mm), coarser until the node budget holds. A
    resolution r > 1 starts at that pitch / sqrt(r) with r x the budget (where the budget does not bind, a larger
    budget alone would change nothing)."""
    d = float(grid_mm) if grid_mm != "auto" else min(max(h_mm, GRID_MIN_MM), GRID_MAX_MM)
    d = max(d / math.sqrt(max(resolution, 1.0)), RESOLUTION_MIN_MM)
    max_nodes = max_nodes * max(resolution, 1.0)
    w, hgt = bbox[2] - bbox[0], bbox[3] - bbox[1]
    while n_layers * (w / d + 1) * (hgt / d + 1) > max_nodes:
        d *= 1.1
    return d


def _line(board: Board, route: Route, ref_layer: str, cache=None) -> tuple[float, float]:
    """(Z0, εeff) of the route's main layer."""
    return _line_of(board, route.segments, ref_layer, cache)


def line_cache(model: "BoardModel"):
    """The board's cross-section cache (analysis/si.SectionCache) for the signal paths' lines, made once per model:
    equal cuts (a straight run) are solved once for every route."""
    with model._lock:
        if getattr(model, "_line_cache", None) is None:
            from .si import SectionCache
            model._line_cache = SectionCache(model.board, model.copper)
        return model._line_cache


def _line_of(board: Board, segments: list, ref_layer: str, cache=None) -> tuple[float, float]:
    """(Z0, εeff) of a stretch of route: its longest layer, the median track width there.

    With `cache` (line_cache: what Run checks' signal-integrity checks solve): the 2D field solver on the board's own
    cuts across the stretch's longest track, at its middle and a quarter from either end (the copper of every net in
    the cut, the stackup's dielectrics and solder mask; within 0.2 % of exact, tests/test_xsection.py), then the
    next longest tracks (LINE_CUT_TRACKS), until LINE_CUTS cuts are clean: their median [A137]. Where no clean cut exists at any of them (the track
    widens into a pad or a pour there, no reference copper in the cut) and without a cache, the closed forms
    below. (Before 2026-10-18 the closed forms always: ~10 % high on very asymmetric inner layers, a few per cent on
    outer layers for the solder mask they leave out; VALIDATION_AUDIT.md ISSUE-5.)"""
    lengths: dict[str, float] = {}
    for s in segments:
        lengths[s.layer] = lengths.get(s.layer, 0.0) + s.length
    layer = max(lengths, key=lengths.get) if lengths else ref_layer
    widths = [s.width for s in segments if s.layer == layer and s.kind == "track"] or [0.2]
    w = float(np.median(widths))
    if cache is not None:
        tracks = [s for s in segments if s.layer == layer and s.kind == "track" and s.length > 0 and s.net]
        # the longest tracks first, each at its middle, then a quarter from either end: a cut at one place can fail
        # (a pad, a via or a pour's edge in it) where one a little further along is clean. On refboard,
        # Net-(U41--) (1.8 mm of track) had no cut at its longest track's middle and 43.8 ohm at three quarters
        # (2026-10-18; before, the closed forms took over at the first failed cut)
        # LINE_CUTS clean cuts and their median Z0 [A137]: one cut that lands on a slot, a gap or a neck in the
        # reference read that spot's Z0 as the whole line's (221 ohm over a slot where the line is ~135 ohm elsewhere)
        got_all = []
        for s in sorted(tracks, key=lambda x: -x.length)[:LINE_CUT_TRACKS]:
            (ax, ay), (bx, by) = s.start, s.end
            n = math.hypot(bx - ax, by - ay)
            for t in (0.5, 0.25, 0.75):
                got = cache.solve_at((ax + t * (bx - ax), ay + t * (by - ay)), ((bx - ax) / n, (by - ay) / n), layer,
                                     [s.net], s.width)
                if got is not None and got[0].z0() > 0:
                    got_all.append((float(got[0].z0()), float(got[0].eeff()), t == 0.5 and not got_all))
                if len(got_all) >= LINE_CUTS:
                    break
            if len(got_all) >= LINE_CUTS:
                break
        if len(got_all) == 2:
            # two clean cuts have no median: the longest track's middle if it is one (the old single cut; the lower
            # of the two was a cut beside a pad or a corner on a 1 mm piece), else their mean
            mid = [g for g in got_all if g[2]]
            if mid:
                return mid[0][0], mid[0][1]
            return 0.5 * (got_all[0][0] + got_all[1][0]), 0.5 * (got_all[0][1] + got_all[1][1])
        if got_all:
            z, e, _ = sorted(got_all)[(len(got_all) - 1) // 2]   # one cut: itself; three: their median
            return z, e
    st = board.stackup
    neigh = st.neighbours(layer)
    t = st.layer(layer).thickness if st.layer(layer) else 0.035
    # the closed forms want the dielectric heights from the strip's faces to the planes (Stackup.dielectric_between),
    # not the foils' centre-to-centre distance (35 µm more on a 0.1 mm core: Z0 ~10 % high), and an inner layer is
    # rarely centred between its neighbours (a thin prepreg on one side, a core on the other): an offset stripline.
    # Before 2026-10-17: the centred IPC-2141 stripline on the centre-to-centre spacing (+30-40 % for a strip at a
    # fifth of the spacing, negative Z0 for wide strips) and the microstrip on the centre-to-centre height
    if len(neigh) == 2:
        h1, h2 = (st.dielectric_between(layer, n) for n in neigh)
        return offset_stripline(w, h1, h2, st.epsilon_between(neigh[0], neigh[1]), t)
    ref = neigh[0] if neigh else ref_layer
    return microstrip(w, st.dielectric_between(layer, ref), st.epsilon_between(layer, ref), t)


def _line_loss(board: Board, segments: list, ref_layer: str) -> dict:
    """A stretch's loss parameters for emi/path.PathLine: its longest layer's median track width and foil
    thickness, and the dielectric between that layer and its neighbouring copper (thickness-weighted εr and tan δ,
    Stackup.epsilon_between / loss_tangent_between), as _line_of picks the layer."""
    lengths: dict[str, float] = {}
    for s in segments:
        lengths[s.layer] = lengths.get(s.layer, 0.0) + s.length
    layer = max(lengths, key=lengths.get) if lengths else ref_layer
    st = board.stackup
    cu = st.layer(layer) if layer else None
    widths = [s.width for s in segments if s.layer == layer and s.kind == "track"]
    if cu is None or not widths:
        return {}
    neigh = st.neighbours(layer) or ([ref_layer] if ref_layer and ref_layer != layer else [])
    if not neigh:
        return {}
    er = sum(st.epsilon_between(layer, n) for n in neigh) / len(neigh)
    tan_d = sum(st.loss_tangent_between(layer, n) for n in neigh) / len(neigh)
    hs = tuple(st.dielectric_between(layer, n) * 1e-3 for n in neigh[:2])
    return {"width_m": float(np.median(widths)) * 1e-3, "thickness_m": cu.thickness * 1e-3, "er": er,
            "tan_d": tan_d, "planes_h_m": hs}


def find_shunts(model: "BoardModel", route: Route) -> list[dict]:
    """Parts from the signal path to a return: a 2-net passive part (resistor, capacitor, inductor, ferrite, 0R)
    with one pin on a net of the path and the other on a reference net or a poured net (a rail), not one of the
    path's series parts. Each with its place along the path: the nearest point of the route's segments to its
    path pin ({"ref", "model", "path_pad", "ret_pad", "seg", "t", "at"}: segment index, fraction, point)."""
    board, config = model.board, model.config
    returns = set(config.reference_nets) | model.pour_nets()
    segs = route.segments
    out = []
    for fp, m, pin, ret in shunt_parts(board, config, route, returns):     # which parts: route.shunt_parts
        best = None
        for k, sg in enumerate(segs):
            if sg.kind == "part":
                continue
            (ax, ay), (bx, by) = sg.start, sg.end
            dx, dy = bx - ax, by - ay
            ll = dx * dx + dy * dy
            t = 0.0 if ll == 0 else min(max(((pin.position[0] - ax) * dx + (pin.position[1] - ay) * dy) / ll, 0.0), 1.0)
            pt = (ax + t * dx, ay + t * dy)
            dist = math.dist(pt, pin.position) + (0.0 if sg.net == pin.net else 1e3)   # its own net first
            if best is None or dist < best[0]:
                best = (dist, k, t, pt)
        if best is not None:
            out.append({"ref": fp.reference, "model": m, "path_pad": pin, "ret_pad": ret, "seg": best[1],
                        "t": best[2], "at": best[3]})
    out.sort(key=lambda x: (x["seg"], x["t"]))
    return out


def shunt_route(route: Route, shunt: dict) -> Route:
    """The route of a shunt's loop: along the signal path up to the shunt's place, to its path pin, through the
    part to its return pin (the loop's "receiver")."""
    seg = route.segments[shunt["seg"]]
    j = next(i for i, x in enumerate(route.steps) if x is seg)
    steps = list(route.steps[:j])
    steps.append(RouteSegment(seg.start, shunt["at"], seg.layer, seg.width, seg.kind, seg.uuid, seg.line, seg.net))
    pp, rp = shunt["path_pad"], shunt["ret_pad"]
    steps.append(RouteSegment(shunt["at"], pp.position, seg.layer, 0.2, "track", "", 0, pp.net))
    steps.append(RouteSegment(pp.position, rp.position, pp.layers[0], 0.3, "part", "", 0, ""))
    return Route(route.net, route.driver, rp, steps, set(route.nets), list(route.parts))


def path_elements(board: Board, config: Config, route: Route, ref_layer: str,
                  shunts: Optional[list[dict]] = None, cache=None) -> tuple[list, list[dict]]:
    """The route as emi/path.py elements: a line per stretch between series parts (its own Z0 and εeff, from the
    board's cut when `cache`, line_cache, is given: _line_of), each
    part a series impedance (its component model; none: a short), each shunt (find_shunts) at its place. Also the
    summary rows for the result."""
    elements, rows, stretch = [], [], []
    parts = iter(route.parts)
    by_seg: dict[int, list] = {}
    for sh in shunts or []:
        by_seg.setdefault(sh["seg"], []).append(sh)

    def close():
        """End the current stretch of track: one line element with its own Z0 and eps_eff (from its layer and
        median width) and its length, and its summary row."""
        if stretch:
            z0, eeff = _line_of(board, stretch, ref_layer, cache)
            length = sum(s.length for s in stretch)
            loss = _line_loss(board, stretch, ref_layer)
            elements.append(PathLine(z0, eeff, length * 1e-3, **loss))
            rows.append({"kind": "line", "length_mm": length, "z0": z0, "eeff": eeff,
                         "nets": sorted({s.net for s in stretch if s.net}),
                         **({"width_mm": loss["width_m"] * 1e3, "thickness_mm": loss["thickness_m"] * 1e3,
                             "er": loss["er"], "tan_d": loss["tan_d"],
                             "planes_h_mm": [h * 1e3 for h in loss["planes_h_m"]]} if loss else {})})
            stretch.clear()
    for i, seg in enumerate(route.segments):
        if seg.kind != "part":
            start = seg.start
            for sh in sorted(by_seg.get(i, []), key=lambda x: x["t"]):
                stretch.append(RouteSegment(start, sh["at"], seg.layer, seg.width, seg.kind, net=seg.net))
                close()
                elements.append(PathShunt(sh["ref"], sh["model"].impedance))
                rows.append({"kind": "shunt", "ref": sh["ref"], "model": sh["model"].kind, "to": sh["ret_pad"].net,
                             "length_mm": 0.0})
                start = sh["at"]
            stretch.append(seg if start == seg.start else
                           RouteSegment(start, seg.end, seg.layer, seg.width, seg.kind, net=seg.net))
            continue
        close()
        ref = next(parts, "?")
        model = config.model_for(ref)
        z = model.impedance if model is not None else (lambda f: 1e-3)
        elements.append(PathPart(ref, z, seg.length * 1e-3))
        rows.append({"kind": "part", "ref": ref, "model": model.kind if model is not None else "none",
                     "length_mm": seg.length})
    close()
    return elements, rows


def _shunt_loops(model: "BoardModel", setup: RouteSetup, shunts: list[dict], elements: list, source, load, pr,
                 n_drv, cavity: Optional["ModelRun"]):
    """A loop of its own (on the fine and the board-wide model) for each shunt carrying SHUNT_MIN_SHARE of the
    path's current at some harmonic; the others' currents go to the next loop. Sets setup.loop_weights."""
    res, route = setup.res, setup.route
    scale = float(np.max(np.abs(pr.i_in))) or 1.0
    keep = []
    for k, sh in enumerate(shunts):
        if float(np.max(np.abs(pr.shunt_i[sh["ref"]]))) < SHUNT_MIN_SHARE * scale:      # the part's own current
            continue
        r = shunt_route(route, sh)
        try:
            built = []
            for run in (setup.fine, cavity):
                if run is None:
                    continue
                st = run.build
                n0 = n_drv if run is setup.fine else _inject(model, st, setup.drv_ret)
                n1 = _inject(model, st, sh["ret_pad"])
                if n0 is None or n1 is None:
                    raise SolverError(f"{sh['ret_pad'].pin} is not near any plane copper")
                chain, sections = make_chain_with_pours(r, st, n0, n1, model.z_phys)
                built.append((run, RouteExcitation(st.plane, chain, n0, n1, injections=_pour_injections(st, sections))))
        except SolverError as e:
            res.notes.append(f"shunt {sh['ref']} on the path left out of the loops ({e}): its current is counted "
                             "with the next loop")
            continue
        for run, exc in built:
            run.loops.append(exc)
        keep.append(k)
    if not keep:
        return
    kept = set(keep)

    def weights(fs: np.ndarray) -> list:
        """Each kept loop's current per ampere of the path's mean current at frequencies fs (complex): what
        band_moments weights the loops' moments with. A shunt too small for its own loop passes its current on
        to the next kept loop (carry)."""
        net = getattr(setup, "network", None)
        if net is not None:
            q = net.results(fs, np.ones(len(fs)))[0]
        else:
            q = path_currents(fs, np.ones(len(fs)), elements, source, load)
        lc = q.loop_currents()
        out, carry = [], 0
        for k in range(len(shunts)):
            if k in kept:
                out.append(lc[k] + carry)
                carry = 0
            else:
                carry = carry + lc[k]
        out.append(lc[-1] + carry)
        mean = np.where(np.abs(q.i_mean) > 0, q.i_mean, 1.0)
        return [x / mean for x in out]
    setup.loop_weights = weights
    res.notes.append(f"{len(keep)} part(s) from the path to a return carry part of its current: "
                     f"{', '.join(shunts[k]['ref'] for k in keep)}, each a loop of its own (signal path)")



def _stage_routes(route: Route, config: Config) -> Optional[list[list]]:
    """The route's steps cut at its op-amp stages and logic buffers: [(steps, the amp's or buffer's ref and model
    ending the stage, or None, None for the last, the series parts inside the stage)], or None without either on
    the route. Part segments
    pair with route.parts in order; each stage gets its own parts (all of the route's but the op-amp, as before,
    paired the stage after an op-amp's R41 with the op-amp U41: a 4.7 kΩ resistor modelled as the op-amp)."""
    parts = iter(route.parts)
    cuts, owner = [], {}                    # owner: step index -> the part of that part segment
    for i, step in enumerate(route.steps):
        if isinstance(step, RouteSegment) and step.kind == "part":
            ref = next(parts, None)
            owner[i] = ref
            m = config.model_for(ref) if ref else None
            if m is not None and m.kind in ("amplifier", "buffer"):
                cuts.append((i, ref, m))
    if not cuts:
        return None
    out, start = [], 0
    for i, ref, m in cuts + [(len(route.steps), None, None)]:
        inside = [owner[k] for k in range(start, i) if k in owner]
        out.append((list(route.steps[start:i]), ref, m, inside))
        start = i + 1
    return out


class NetworkPath:
    """A signal path's currents for the emission estimate from its whole circuit (analysis/analog_net, emi/mna;
    docs/ANALOG_AC.md step 4): per stage of the route (the whole route, or its pieces between op-amps) what the
    cascade (emi/path.path_currents / amplified_path) gave, a PathResult with the same meaning: each group's (the
    route between shunts) length-weighted mean current, each shunt's current, the share passing each shunt, the
    current into the stage and the voltage at its end, the series parts' |Z|. From the circuit's solution, so an
    op-amp's real closed-loop gain and output impedance (its feedback network), a filter's response and every
    track's line drive the loops' currents; the loops themselves (their geometry and the field solves) are the
    cascade's. A track's mean current is its line's exact one [Pozar 2012]: I(z) = I₁ cosh γz − (V₁/Zc) sinh γz
    averaged over its length."""

    def __init__(self, net, stages: list, shunt_sets: list, board: Board, config: Config):
        """net: the path's AnalogNetwork (lines, not lumped); stages: the route's stage Routes in order; shunt_sets:
        each stage's shunts (find_shunts)."""
        self.net, self.stages, self.shunt_sets = net, stages, shunt_sets
        self.board, self.config = board, config
        nodes = net.circuit.nodes
        self.ys = [(nodes.get(x["a"], -1), nodes.get(x["b"], -1), x, line_y_of(x["line"])) for x in net.lines]

    def _node_v(self, x: np.ndarray, node: str) -> np.ndarray:
        """A node's voltage at every frequency (ground: 0)."""
        i = self.net.circuit.nodes.get(node, -1)
        return x[:, i] if i >= 0 else np.zeros(len(x), complex)

    def _pad_node(self, pad: Pad) -> str:
        """The circuit node of a pad (the network's own map)."""
        return self.net.node_of.get(f"{pad.footprint}.{pad.number}", self.net.circuit.ground)

    def results(self, f, v_source) -> list:
        """One PathResult per stage at frequencies f, scaled by the source's amplitude per frequency v_source."""
        from ..emi.path import PathResult, radiating_current
        f = np.asarray(f, float)
        v_src = np.asarray(v_source, complex)
        x = self.net.circuit.solve(f) * v_src[:, None]
        # every line's mean current and its end currents, both directions
        lines = []
        for ia, ib, meta, yfun in self.ys:
            va = x[:, ia] if ia >= 0 else np.zeros(len(f), complex)
            vb = x[:, ib] if ib >= 0 else np.zeros(len(f), complex)
            y = yfun(f)
            line = meta["line"]
            zc = line.zc(f)
            gl = line.gamma_l(f)
            g = np.where(np.abs(gl) > 1e-12, gl, 1e-12)
            i_a = y[:, 0, 0] * va + y[:, 0, 1] * vb           # into the line at a (flowing a -> b)
            i_b = y[:, 1, 0] * va + y[:, 1, 1] * vb           # into the line at b (flowing b -> a)
            mean_ab = i_a * np.sinh(g) / g - (va / zc) * (np.cosh(g) - 1) / g
            mean_ba = i_b * np.sinh(g) / g - (vb / zc) * (np.cosh(g) - 1) / g
            # the line's two travelling waves seen from each end (emi.path.radiating_current)
            gam = gl / line.length_m if line.length_m > 0 else gl
            lines.append({**meta, "i_a": i_a, "i_b": i_b, "mean_ab": mean_ab, "mean_ba": mean_ba,
                          "wave_ab": ((i_a - va / zc) / 2, (i_a + va / zc) / 2, gam),
                          "wave_ba": ((i_b - vb / zc) / 2, (i_b + vb / zc) / 2, gam)})
        out = []
        for k, sr in enumerate(self.stages):
            out.append(self._stage(sr, self.shunt_sets[k] if k < len(self.shunt_sets) else [], f, x, lines))
        return out

    def _stage(self, sr: Route, shunts: list, f: np.ndarray, x: np.ndarray, lines: list):
        """A stage's PathResult from the circuit's solution x (see results)."""
        from ..emi.path import PathResult, radiating_current
        n = len(f)
        pieces = []         # (segment index, place along it 0..1, length m, mean current, current entering it)
        parts = iter(sr.parts)
        part_z = {}
        last = np.zeros(n, complex)
        for si, seg in enumerate(sr.segments):
            if seg.kind == "part":
                ref = next(parts, None)
                got = self.net.part_nodes.get(ref) if ref else None
                if got is not None:
                    na, nb, m, pa, pb = got
                    zf = np.array([complex(m.impedance(float(fk)) or 1e12) for fk in f])
                    # oriented along the route: from the pad nearer the segment's start
                    first = pa if math.dist(pa.position, seg.start) <= math.dist(pb.position, seg.start) else pb
                    v1 = self._node_v(x, self._pad_node(first))
                    v2 = self._node_v(x, self._pad_node(pb if first is pa else pa))
                    last = (v1 - v2) / zf
                    part_z[ref] = np.abs(zf)
                pieces.append((si, 0.5, seg.length * 1e-3, last, last))
                continue
            own = [ln for ln in lines if seg.kind == "track" and ln["uuid"] == seg.uuid
                   and _on_segment(ln["pa"], seg) and _on_segment(ln["pb"], seg)]
            if not own:                               # a pour, a pad: the current of the copper before it
                pieces.append((si, 0.5, seg.length * 1e-3, last, last))
                continue
            d = (seg.end[0] - seg.start[0], seg.end[1] - seg.start[1])
            for ln in own:
                fwd = (ln["pb"][0] - ln["pa"][0]) * d[0] + (ln["pb"][1] - ln["pa"][1]) * d[1] >= 0
                cur = ln["mean_ab"] if fwd else ln["mean_ba"]
                entry = ln["i_a"] if fwd else ln["i_b"]   # the current entering it at its start along the route
                mid = ((ln["pa"][0] + ln["pb"][0]) / 2, (ln["pa"][1] + ln["pb"][1]) / 2)
                pieces.append((si, _seg_place(mid, seg), ln["line"].length_m, cur, entry,
                               ln["wave_ab"] if fwd else ln["wave_ba"]))
                last = cur
        # groups between the shunts (their places along the route), as the cascade's path_elements makes them
        marks = sorted(shunts, key=lambda sh: (sh["seg"], sh["t"]))
        groups, g_len, shunt_i, split = [], [], {}, []
        for sh in marks:              # each shunt's current from its nodes' voltages, wherever it is along the route
            na, nb, m, pa, pb = self.net.part_nodes[sh["ref"]]
            path_node = self._pad_node(sh["path_pad"])
            other = nb if path_node == na else na
            zf = np.array([complex(m.impedance(float(fk)) or 1e12) for fk in f])
            shunt_i[sh["ref"]] = (self._node_v(x, path_node) - self._node_v(x, other)) / zf
            part_z[sh["ref"]] = np.abs(zf)            # as the cascade lists them (the report's |Z|)
        acc, length, j = np.zeros(n, complex), 0.0, 0
        before = np.zeros(n, complex)
        order = sorted(pieces, key=lambda p: (p[0], p[1]))
        for si, t, ln_m, cur, *_rest in order:
            while j < len(marks) and (si, t) > (marks[j]["seg"], marks[j]["t"]):
                sh = marks[j]
                groups.append(acc / length if length > 0 else before)
                g_len.append(length)
                split.append(np.where(np.abs(before) > 0, (before - shunt_i[sh["ref"]])
                                      / np.where(np.abs(before) > 0, before, 1.0), 0.0))
                acc, length = np.zeros(n, complex), 0.0
                j += 1
            acc = acc + ln_m * cur
            length += ln_m
            before = cur
        while j < len(marks):                          # shunts past the last piece
            sh = marks[j]
            groups.append(acc / length if length > 0 else before)
            g_len.append(length)
            acc, length = np.zeros(n, complex), 0.0
            split.append(np.where(np.abs(before) > 0, (before - shunt_i[sh["ref"]])
                                  / np.where(np.abs(before) > 0, before, 1.0), 0.0))
            j += 1
        groups.append(acc / length if length > 0 else before)
        g_len.append(length)
        total = sum(p[2] for p in order)
        i_mean = sum(p[2] * p[3] for p in order) / total if total > 0 else before
        # the current into the stage: what enters its first piece (a line's mean current along it differs from it,
        # 4 % on SP-9's 30 mm microstrip at 450 MHz)
        i_in = order[0][4] if order else np.zeros(n, complex)
        v_end = self._node_v(x, self._pad_node(sr.receiver))
        # the route's current with its phase along it: a line's two waves, a part's or a pour's one current
        waves = [(p[2], *p[5]) if len(p) > 5 else (p[2], p[3], None, None) for p in order]
        return PathResult(f, i_mean, i_in, v_end, part_z, groups, shunt_i, g_len, split,
                          i_rad=radiating_current(f, waves) if total > 0 else np.abs(i_mean))


def line_y_of(line):
    """A PathLine's admittance-matrix function (emi/mna.line_y)."""
    from ..emi.mna import line_y
    return line_y(line.zc, line.gamma_l)


def _seg_place(p, seg) -> float:
    """Where point p lies along a route segment, 0 at its start, 1 at its end."""
    dx, dy = seg.end[0] - seg.start[0], seg.end[1] - seg.start[1]
    ll = dx * dx + dy * dy
    return 0.0 if ll == 0 else min(max(((p[0] - seg.start[0]) * dx + (p[1] - seg.start[1]) * dy) / ll, 0.0), 1.0)


def _on_segment(p, seg, tol: float = 2e-3) -> bool:
    """Whether point p (mm) lies on the route segment (within tol of its straight line, between its ends)."""
    t = _seg_place(p, seg)
    q = (seg.start[0] + t * (seg.end[0] - seg.start[0]), seg.start[1] + t * (seg.end[1] - seg.start[1]))
    return math.dist(p, q) <= tol


def network_path(model: "BoardModel", spec: NetSpec, route: Route, stages: list, shunt_sets: list,
                 notes: list) -> Optional[NetworkPath]:
    """The path's NetworkPath, or None (a note says why) when its circuit can't be made: the cascade then."""
    from .analog_net import analog_network
    try:
        net = analog_network(model.board, model.config, spec, route.receiver.pin, cache=line_cache(model))
        np_ = NetworkPath(net, stages, shunt_sets, model.board, model.config)
        np_.results(np.array([1e6]), np.ones(1))      # it must solve
        return np_
    except (ValueError, KeyError, SolverError, np.linalg.LinAlgError, RuntimeError) as e:
        notes.append(f"the path's circuit could not be solved ({e}): its currents from the path cascade")
        return None


def _amp_circuit(model: "BoardModel", route: Route, main_ref: str, notes: list) -> Optional[tuple]:
    """The circuit of a signal path through op-amp stages (part model `amplifier`), without plane models: (stages
    [Route per stage], amps [PathAmp], their ground pins [Pad], elements per stage, shunts per stage, report rows).
    None when the route has no op-amp, or one whose input, output or ground pin can't be told (a note says so: the
    path is then one stage). The path is cut at each op-amp: the driver (or the op-amp before) drives the stage, its
    receivers' end is the next op-amp's input (loaded by its input impedance) or the receivers."""
    from ..components.models import amplifier_units, buffer_pins
    board, config = model.board, model.config
    raw = _stage_routes(route, config)
    if raw is None:
        return None
    stages, pamps, rows, grounds = [], [], [], []
    drv = route.driver
    for steps, ref, m, inside in raw:
        if ref is None:
            rcv = route.receiver
        else:
            fp = board.footprint(ref)
            if m.kind == "buffer":          # the buffer's channel on this route: its input and output on its nets
                chans = [c for c in buffer_pins(fp, m) if c[0].net in route.nets and c[1].net in route.nets] \
                    if fp is not None else []
                pads = chans[0] if chans else None
            else:                           # the op-amp's channel on this route (a quad op-amp: U3A's, not U3B's),
                # entered at IN+ or IN− (an inverting stage whose IN+ is on a bias net: its signal comes in at IN−)
                chans = [(p, out) for _, ins, out in amplifier_units(fp, m) for p in ins
                         if p.net in route.nets and out.net in route.nets and p.net != out.net] \
                    if fp is not None else []
                pads = chans[0] if chans else None
            ret = return_pad(board, config, pads[0], None) if pads else None
            if pads is None or ret is None:
                what = "buffer" if m.kind == "buffer" else "op-amp"
                notes.append(f"{what} {ref}: its input, output or ground pin can't be told: the path is treated as "
                             "one stage")
                return None
            rcv = pads[0]
        nets = {sg.net for sg in steps if isinstance(sg, RouteSegment) and sg.net} | {drv.net, rcv.net}
        sr = Route(route.net, drv, rcv, steps, nets, inside)
        stages.append(sr)
        if ref is not None:
            grounds.append(ret)
            if m.kind == "buffer":          # its own edge comes later (_buffer_sources): per volt until then
                pamps.append(PathBuffer(ref, m.buf_z_in, m.buf_z_out()))
            else:
                pamps.append(PathAmp(ref, m.amp_gain, m.amp_z_in, m.amp_z_out_at, m.params.get("slew")))
            drv = pads[1]
    # the circuit of each stage, its shunts, its rows for the report
    els, shunt_sets = [], []
    for k, sr in enumerate(stages):
        sh = find_shunts(model, sr)
        e, r = path_elements(board, config, sr, main_ref, sh, line_cache(model))
        els.append(e)
        shunt_sets.append(sh)
        rows += r
        if k < len(pamps):
            rows.append({"kind": "amp", "ref": pamps[k].name, "length_mm": 0.0,
                         "model": "buffer" if isinstance(pamps[k], PathBuffer) else "amplifier"})
    return stages, pamps, grounds, els, shunt_sets, rows


def _small_signal(pamps: list) -> list:
    """The stages' amps without their slew limit and the buffers per volt of their own edge (v None): the path's
    linear response, or each stage's per volt of the source that drives it."""
    return [PathBuffer(a.name, a.z_in, a.z_out) if isinstance(a, PathBuffer) else PathAmp(a.name, a.gain, a.z_in,
                                                                                          a.z_out) for a in pamps]


def _amp_response(els: list, pamps: list, source, load) -> tuple[Callable, list]:
    """(response_fn, amp_gains) of an op-amp path's circuit: v_receiver / v_source at any frequencies (the amps
    without their slew limit: a small-signal sweep), and each amp's own gain. A logic buffer is not linear: the
    response then ends at the first buffer's input (the stretch the source drives), with the op-amps before it."""
    linear = _small_signal(pamps)
    first = next((k for k, a in enumerate(pamps) if isinstance(a, PathBuffer)), None)
    end = -1 if first is None else first
    response = lambda fs: amplified_path(fs, np.ones(len(fs)), els, linear, source, load)[end].v_end   # noqa: E731
    gains = [(a.name, lambda fs, g=a.gain: np.array([complex(g(float(x))) for x in fs]))
             for k, a in enumerate(pamps) if isinstance(a, PathAmp) and (first is None or k < first)]
    return response, gains


def _amplified_route(model: "BoardModel", setup: RouteSetup, freqs, amps, source, load, cavity,
                     main_ref: str) -> bool:
    """A signal path through op-amp stages (_amp_circuit): False when the route has none. Each stage's current
    returns to the pin its source returns to: the driver's return pin, or the op-amp's ground pin (its nearest
    reference-net pin). So every stage is a current loop of its own (its shunts too), solved on the fine and
    board-wide models; the main loop is the last stage's (the op-amp to the receivers: the maps, loop inductance and
    ideal comparison refer to it). Loop weights are per volt of the source, and setup.currents the source's
    harmonics (× a slew cap)."""
    res = setup.res
    got = _amp_circuit(model, setup.route, main_ref, res.notes)
    if got is None:
        return False
    stages, pamps, grounds, els, shunt_sets, rows = got
    returns = [setup.drv_ret, *grounds, setup.rcv_ret]
    buffered = any(isinstance(a, PathBuffer) for a in pamps)
    # each stage's own source spectrum S(f): the path's for the stages up to the first buffer, a buffer's edge for
    # those after it (an op-amp passes its stage's source on). Without buffers there is one: the path's
    spectra, src_of = _buffer_sources(model, setup.spec, pamps, res.notes) if buffered else ([], [])
    for a in pamps:
        if isinstance(a, PathBuffer):
            a.v = spectra[src_of[pamps.index(a) + 1]]
    results = amplified_path(freqs, amps, els, pamps, source, load)
    slews = any(isinstance(a, PathAmp) and a.slew for a in pamps)
    unclamped = amplified_path(freqs, amps, els, [PathAmp(a.name, a.gain, a.z_in, a.z_out) for a in pamps],
                               source, load) if slews and not buffered else results
    clamp = np.where(np.abs(unclamped[-1].v_end) > 0,
                     np.abs(results[-1].v_end) / np.maximum(np.abs(unclamped[-1].v_end), 1e-300), 1.0)
    if slews and buffered:
        res.notes.append("a slew rate on an op-amp of a path through a logic buffer is not applied")
    # the stages' currents from the path's whole circuit where it can be made (NetworkPath: the op-amps' real
    # closed loops, their feedback networks, every track a line), else the cascade's; the slew cap above stays.
    # A logic buffer is no linear part of a circuit: such a path stays the cascade
    setup.network = None if buffered else network_path(model, setup.spec, setup.route, stages, shunt_sets,
                                                         res.notes)
    if setup.network is not None:
        results = setup.network.results(freqs, amps)
        res.notes.append("signal path currents from its whole circuit (every track a line, every part and op-amp "
                         "on its nets, the op-amps' closed loops)")
    # the loops: every stage's kept shunts, then the stage itself; the last stage's own loop is the main one
    loops, keep_sets = [], []
    for k, sr in enumerate(stages):
        q = results[k]
        scale = float(np.max(np.abs(q.i_in))) or 1.0
        kept = []
        for j, sh in enumerate(shunt_sets[k]):
            if float(np.max(np.abs(q.shunt_i[sh["ref"]]))) >= SHUNT_MIN_SHARE * scale:
                loops.append((shunt_route(sr, sh), returns[k], sh["ret_pad"], (k, j)))
                kept.append(j)
        keep_sets.append(set(kept))
        loops.append((sr, returns[k], returns[k + 1], None))
    built = {id(setup.fine): [], id(cavity): []}
    for r, ret0, ret1, shunt in loops:
        made, failed = {}, ""
        for run in (setup.fine, cavity):
            if run is None:
                continue
            st = run.build
            n0, n1 = _inject(model, st, ret0), _inject(model, st, ret1)
            if n0 is None or n1 is None:
                failed = f"its return pin {(ret1 if n0 else ret0).pin} is not near any plane copper"
                break
            try:
                chain, sections = make_chain_with_pours(r, st, n0, n1, model.z_phys)
                res.notes += [n for n in r.notes if n not in res.notes]      # a pour stretch simplified
                made[id(run)] = RouteExcitation(st.plane, chain, n0, n1, injections=_pour_injections(st, sections))
            except SolverError as e:
                failed = str(e)
                break
        if failed and shunt is None:            # a stage's own loop: the path can't be modelled
            res.error = f"op-amp path: {failed}"
            return True
        if failed:
            # a shunt's loop that can't close in the model (a capacitor to a floating supply: a gate driver's
            # bootstrap, on the user's phase-voltage path, 2026-11-03) is left out in every model, its weight too
            # (keep_sets), as _shunt_loops does, rather than losing the path
            k, j = shunt
            keep_sets[k].discard(j)
            res.notes.append(f"shunt {shunt_sets[k][j]['ref']} on the path left out of the loops ({failed}): its "
                             "current is counted with the next loop")
            continue
        for key, exc in made.items():
            built[key].append(exc)
    for run in (setup.fine, cavity):
        if run is not None:
            *others, main = built[id(run)]
            run.exc, run.loops = main, others
    setup.route, setup.drv_ret = stages[-1], returns[-2]

    def weights(fs: np.ndarray) -> list:
        """Each loop's current at frequencies fs, per volt of the source (stage by stage: the shunt loops kept,
        then the stage's terminal loop), for band_moments."""
        if setup.network is not None:
            qs = setup.network.results(fs, np.ones(len(fs)))
        else:
            qs = amplified_path(fs, np.ones(len(fs)), els, _small_signal(pamps), source, load)
        # through a logic buffer: each stage per volt of its OWN source, times that source's share of
        # setup.currents (the largest of the stages' spectra at each frequency, _buffer_harmonics): exact, and
        # never a division by a null of one spectrum
        if buffered:
            fs_ = np.asarray(fs, float)
            each = [sp(fs_) for sp in spectra]
            top = np.maximum(np.max(each, axis=0), 1e-300)
            share = [each[src_of[k]] / top for k in range(len(qs))]
        out = []
        for k, q in enumerate(qs):
            lc, carry = q.loop_currents(), 0
            if buffered:
                lc = [x * share[k] for x in lc]
            for j in range(len(shunt_sets[k])):
                if j in keep_sets[k]:
                    out.append(lc[j] + carry)
                    carry = 0
                else:
                    carry = carry + lc[j]
            out.append(lc[-1] + carry)
        return out
    setup.loop_weights = weights
    if buffered:                        # the largest of the stages' spectra (the weights carry each one's share)
        f_ = np.asarray(freqs, float)
        setup.currents = np.max([sp(f_) for sp in spectra], axis=0)
    else:
        setup.currents = np.abs(np.asarray(amps, float)) * clamp
    merged = _merge_results(results, pamps)
    setup.path = (rows, merged)
    setup.response_fn, setup.amp_gains = _amp_response(els, pamps, source, load)
    first = next((k for k, a in enumerate(pamps) if isinstance(a, PathBuffer)), None)
    if first is not None:               # the Bode ends at the first buffer's input: it makes a new edge after it
        setup.bode_end = stages[first].receiver.pin
    names = ", ".join(a.name for a in pamps)
    kinds = "logic buffer(s) and op-amp(s)" if buffered and len({type(a) for a in pamps}) > 1 else \
        "logic buffer(s)" if buffered else "op-amp(s)"
    res.notes.append(f"signal path through {kinds} {names}: {len(stages)} stages, {len(loops)} current loop(s); the "
                     "maps and loop inductance show the last stage's loop (to the receivers)")
    return True


def _buffer_swing(model: "BoardModel", ref: str) -> tuple[Optional[float], str]:
    """(the output swing of logic buffer `ref`: its supply pin's net voltage, how it is known), or (None, why not).
    The supply pin: a pin named VCC / VDD / V+ (analog_net.pin_role), else a power-input pin, not on ground."""
    from .analog_net import pin_role
    from .safety import is_ground, voltage_model
    fp = model.board.footprint(ref)
    if fp is None:
        return None, f"{ref} not on the board"
    pads = [p for p in fp.pads if p.net and not is_ground(p.net)
            and ((pin_role(p.pin_function or "") or ("", ""))[0] == "supply" or p.pin_type == "power_in")]
    if not pads:
        return None, f"{ref}: no supply pin found (VCC, VDD or a power input)"
    volts = model.__dict__.get("_gt_volts")
    if volts is None:
        volts = model.__dict__["_gt_volts"] = voltage_model(model.board, model.config)
    v = max(volts.hi(p.net) for p in pads)
    return (v, f"{ref}'s supply {pads[0].net}") if v > 0 else (None, f"{ref}: its supply {pads[0].net} has no "
                                                               "known voltage")


def _buffer_sources(model: "BoardModel", spec: NetSpec, pamps: list, notes: list) -> tuple[list, list]:
    """The stages' source spectra of a path through logic buffers: (spectra, src_of). spectra[0](f) is the path's
    trapezoid (trapezoid_at: the net's frequency, rise / fall, amplitude, duty); each buffer adds its own edge: the
    same frequency and duty, the buffer's rise time and its supply's swing (_buffer_swing; else the net's amplitude,
    with a note) [Paul 2006]. src_of[k]: the spectrum stage k is driven by (an op-amp passes its stage's on)."""
    spectra = [lambda f, s=spec: trapezoid_at(f, s.freq, s.rise_time, s.amplitude_v, s.duty, s.fall_time)]
    src_of = [0]
    for a in pamps:
        if isinstance(a, PathBuffer):
            m = model.config.model_for(a.name)
            v, why = _buffer_swing(model, a.name)
            if v is None:
                v = spec.amplitude_v
                notes.append(f"logic buffer {why}: its output swing taken as the path's amplitude, {v:g} V")
            rise = m.buf_rise() if m is not None else None
            spectra.append(lambda f, s=spec, r=rise, sw=v: trapezoid_at(f, s.freq, r, sw, s.duty))
            src_of.append(len(spectra) - 1)
        else:
            src_of.append(src_of[-1])
    return spectra, src_of


HARMONICS_MAX = 4000      # a path through a logic buffer evaluates at most this many harmonics (log-spaced above)


def _route_buffers(config: Config, route: Route) -> list:
    """The logic buffers (part model `buffer`) a route runs through, as their models."""
    return [m for ref in route.parts if (m := config.model_for(ref)) is not None and m.kind == "buffer"]


def thin_harmonics(n_max: int, duty: float, count: Optional[int] = None) -> np.ndarray:
    """`count` (HARMONICS_MAX) harmonic numbers log-spaced from 1 to n_max, each moved to the nearby harmonic
    where a trapezoid of this duty is strongest: |sin(nπD)| is the beat of its two edges [Paul 2006] (every even
    harmonic null at 50 %, every tenth at 30 %), so the kept harmonics lie on the edges' envelope and stand for
    their neighbours (emi.radiation.window_weight) [A76]."""
    n = np.unique(np.round(np.geomspace(1, n_max, count or HARMONICS_MAX)).astype(np.int64))
    span = int(min(math.ceil(0.5 / max(min(duty, 1.0 - duty), 1e-3)), 50))      # half a beat period each way
    cand = np.clip(n[:, None] + np.arange(-span, span + 1)[None, :], 1, n_max)
    # the first maximum from the middle outwards: the nearest strongest harmonic (ties to the lower one)
    strength = np.round(np.abs(np.sin(np.pi * duty * cand)), 9) - 1e-12 * np.abs(cand - n[:, None])
    return np.unique(cand[np.arange(len(n)), np.argmax(strength, axis=1)])


def _buffer_harmonics(config: Config, spec: NetSpec, buffers: list) -> tuple[np.ndarray, np.ndarray, dict]:
    """A path through logic buffers: (harmonic frequencies, the path's own amplitudes there, the band record). The
    band reaches the fastest edge of the path and its buffers (a buffer's 2.5 ns after a Hall sensor's
    microseconds); the harmonics are n·f0, all of them up to HARMONICS_MAX, else HARMONICS_MAX log-spaced ones
    (thin_harmonics: the strongest of their neighbourhood): a slow signal with a fast buffer would have millions
    [A76]. Harmonics where every stage's spectrum is null are left out."""
    f0 = spec.freq
    edge = min([spec.rise_time, spec.fall_time or spec.rise_time] + [m.buf_rise() for m in buffers])
    top, band = band_top(config, analysis_band(f0, edge))
    n_max = max(1, int(top // f0))
    if n_max <= HARMONICS_MAX:
        n = np.arange(1, n_max + 1)
    else:
        n = thin_harmonics(n_max, spec.duty)
        band["thinned"] = int(len(n))
        # what the receiver's reading needs to weigh in the harmonics left out within its bandwidth [A12, A76]
        band["harmonic_of"] = (float(f0), float(spec.duty))
    f = n * f0
    own = trapezoid_at(f, f0, spec.rise_time, spec.amplitude_v, spec.duty, spec.fall_time)
    edges = [trapezoid_at(f, f0, m.buf_rise(), 1.0, spec.duty) for m in buffers]
    keep = (own > spec.amplitude_v * 1e-9) | np.any([e > 1e-9 for e in edges], axis=0)
    return f[keep], own[keep], band


def _merge_results(results: list, pamps: list):
    """One PathResult-like summary of an op-amp path's stages (for path_summary): the parts' |Z| and shunt currents
    of every stage, each amp's |gain|, the current into the first stage, the last stage's mean and end voltage."""
    from types import SimpleNamespace
    part_z, shunt_i = {}, {}
    for q in results:
        part_z.update(q.part_z)
        shunt_i.update(q.shunt_i)
    for a in pamps:
        if isinstance(a, PathAmp):          # a logic buffer has no gain: it makes its own edge
            part_z[a.name] = np.abs(np.array([complex(a.gain(float(fk))) for fk in results[0].freqs]))
    return SimpleNamespace(freqs=results[0].freqs, part_z=part_z, shunt_i=shunt_i, i_in=results[0].i_in,
                           i_mean=results[-1].i_mean, v_end=results[-1].v_end)


PATH_SWEEP = 300               # frequencies of a signal path's Bode sweep (unless the net sets sweep_points)


def sweep_range(spec: NetSpec, harmonics) -> np.ndarray:
    """The Bode sweep's frequencies: log-spaced from the net's sweep_from to its sweep_to with sweep_points; each
    unset one as before: a hundredth of the first harmonic (at least 1 Hz), the top of the harmonics' band (at
    least ten times the first), PATH_SWEEP points. A from above the to (one set, the other the default) is moved a
    decade below it."""
    fs = np.asarray(harmonics, float)
    lo = getattr(spec, "sweep_from", None) or max(fs.min() / 100, 1.0)
    hi = getattr(spec, "sweep_to", None) or max(fs.max(), fs.min() * 10)
    if lo >= hi:
        lo = hi / 10 if getattr(spec, "sweep_to", None) else lo
        hi = max(hi, lo * 10)
    return np.geomspace(lo, hi, getattr(spec, "sweep_points", None) or PATH_SWEEP)


POLE_SPAN = 10.0               # poles and zeros up to this many times the sweep's top are listed and written out
DOUBLET = 1e-3                 # a pole and a zero this close (relative) cancel in the lists and the written-out
                               # H(s) [A54]
LOOP_LEAD = 60                 # a loop gain's points from near DC to its sweep's start (phase_margin's `lead`)
LOOP_ROOTS_MAX = 400           # a loop gain's own roots (a dense QZ per op-amp channel) up to this many unknowns
POLES_EXACT_MAX = 2000         # a path's circuit up to this many unknowns gets exact poles (QZ, O(N³): ~90 s at
                               # 2000, once per circuit), else fitted


def cancel_doublets(poles, zeros) -> tuple[list, list, int]:
    """Poles and zeros without the pairs closer than DOUBLET of the pole's distance from the jω axis, |Re p|: such a
    doublet changes |H| by less than that fraction anywhere on the axis (|s − p| ≥ |Re p| there, so |(s − z)/(s − p)|
    lies within 1 ± |z − p|/|Re p|), but writing it out doubles the transfer function's length (refboard's op-amp
    output: 451 Hz twice, 0.02 % apart: the R41 / C41 load its closed loop hardly sees). Audit round 7, AA-8: within
    DOUBLET of |p| instead, a pair of Q 2000 0.05 % apart was cancelled though it moves |H| by 7.7 dB near it.
    (poles, zeros, pairs removed)."""
    p, z, n = list(poles), list(zeros), 0
    for zi in list(z):
        best = min(p, key=lambda pi: abs(pi - zi), default=None)
        if best is not None and abs(best - zi) <= DOUBLET * max(abs(best.real), 1e-12):
            p.remove(best)
            z.remove(zi)
            n += 1
    return p, z, n


def path_pins(driver: str, receiver: str) -> str:
    """A signal path's own response's name: its driver and receiver pins ("U1.3 → U13.5"), the receiver's voltage per
    volt of the driver's; "receiver / source" when a pin is not known."""
    return f"{driver} → {receiver}" if driver and receiver else "receiver / source"


def network_responses(board: Board, config: Config, spec: NetSpec, receiver: str, f: np.ndarray,
                      cache=None) -> tuple[list, list[str], list[dict]]:
    """The path's responses from its whole circuit (analysis/analog_net: every op-amp and part on its nets, any
    topology [A53]; docs/ANALOG_AC.md): the receiver per volt of the source, swept with every track a line; its
    poles and zeros exact, from the circuit with each track as its π section (emi/mna.Circuit.poles_zeros), up to POLE_SPAN
    times the sweep's top; the numeric normal form (transfer.normal_form) and the ideal circuit's H(s) in its part
    names (analysis/symbolic.py); each op-amp's output as a response of its own; each op-amp's loop gain. Findings:
    the path's bandwidth above its max_bandwidth, an op-amp stage's above its Bandwidth field (bandwidth_limit), a
    loop's phase margin below 45° (opamp_stability; below 20°: an error). (responses, notes, findings: [{check,
    severity, message, at (x, y mm)}])."""
    from .analog_net import analog_network
    from .symbolic import symbolic_transfer
    from .transfer import Response, normal_form
    net = analog_network(board, config, spec, receiver, cache=cache)
    lumped = analog_network(board, config, spec, receiver, lumped=True, f_top=float(f[-1]), cache=cache)
    f_max = POLE_SPAN * float(f[-1])
    keep = lambda roots: [r for r in roots if r == 0 or abs(r) / (2 * math.pi) <= f_max]     # noqa: E731
    # the path's own response, named by its pins: the receiver per volt of the driver ("U1.3 → U13.5")
    outs = [(f"{spec.name}: {path_pins(spec.driver, receiver)}", net.out_node, lumped.out_node)]
    for name, _kind in net.opamps:              # each op-amp channel's output (not one on AC ground)
        node, lnode = net.amp_out.get(name), lumped.amp_out.get(name)
        # only the channels the signal passes (net.on_path): the others are in the circuit for their loading
        if node in net.circuit.nodes and lnode in lumped.circuit.nodes and node != net.out_node and net.on_path(name):
            outs.append((f"{name}: output", node, lnode))
    out = []
    # a circuit too large for the exact roots (a dense QZ, O(N³): 90 s at 2000 unknowns, ~3 min at 2400): its poles and
    # zeros fitted to the sweep instead (transfer.fitted_response, vector fitting [Gustavsen 1999]), its step by BDF2
    # on the lumped circuit (sparse), a note says so (audit 2026-11, M-13)
    big = lumped.circuit.size > POLES_EXACT_MAX
    for title, node, lnode in outs:
        h = net.circuit.transfer(f, node)
        if big:
            from .transfer import fitted_response
            r = fitted_response(title, spec.name, "voltage gain", np.asarray(f, float), h)
            r.notes.append(f"the circuit has {lumped.circuit.size} unknowns: its poles and zeros are fitted to the "
                           f"sweep (the exact solve, O(N³), is kept to {POLES_EXACT_MAX})")
            s0 = 2j * math.pi * float(f[0])
            shape = np.prod([1 - s0 / z for z in r.zeros]) / np.prod([1 - s0 / p for p in r.poles]) if r.poles \
                else 1.0
            r.normal = normal_form(r.poles, r.zeros, complex(h[0]) / complex(shape), f_max=f_max)
            r.step = _step_of(lumped, lnode, r.poles, r.normal, f, None)
            if r.step and r.step.get("note"):
                r.notes.append(r.step["note"])
            out.append(r)
            continue
        poles, zeros, k = lumped.circuit.poles_zeros(lnode)
        poles, zeros, n_doublets = cancel_doublets(poles, zeros)
        r = Response(title, spec.name, "voltage gain", np.asarray(f, float), h, keep(poles), keep(zeros), exact=True)
        r.normal = normal_form(poles, zeros, k, f_max=f_max)
        r.step = _step_of(lumped, lnode, poles, r.normal, f, zeros)      # every root: the step is exact (audit M-2)
        if r.step and r.step.get("note"):
            r.notes.append(r.step["note"])
        if n_doublets:
            r.notes.append(f"{n_doublets} pole-zero pair(s) within {DOUBLET:.1%} of each other cancelled (doublets: "
                           "a load the output hardly sees)")
        out.append(r)
    # each op-amp's output held within its supply (analysis/swing.py [A123]): the large-signal step in volts, the
    # outputs that clip over the driver's swing (output_saturation)
    from . import swing
    amp_nets = {nm: o for nm, _i, _n, o, _g in lumped.schematic.get("opamps", ())}
    pairs = [(r, lnode, amp_nets.get(title.split(": ", 1)[0]) if title.endswith(": output")
              else lumped.schematic.get("out")) for r, (title, _node, lnode) in zip(out, outs)]
    try:
        saturation, sat_notes = swing.apply(board, config, spec, lumped, pairs)
    except (ValueError, RuntimeError, np.linalg.LinAlgError) as e:
        saturation, sat_notes = [], [f"the op-amps' output limits were not applied: {e}"]
    sym = symbolic_transfer(net.schematic)
    if sym is not None and out:
        out[0].symbolic = {"text": sym.text, "latex": sym.latex, "mathml": sym.mathml, "note": "; ".join(sym.notes)}
    # each op-amp's loop gain and phase margin (emi/mna.Circuit.loop_gain): a loop that rings or oscillates shows
    from .transfer import PM_WARN, fmt_hz, phase_margin
    for name in net.circuit.opamps:
        t = net.circuit.loop_gain(name, f)
        r = Response(f"{name}: loop gain", spec.name, "loop gain", np.asarray(f, float), t)
        # T from near DC (nine decades below the sweep) up to the sweep: its phase unwrapped from DC and its sign
        # there (positive feedback), not only the sweep's (transfer.phase_margin, audit round 7, AA-3)
        f_lead = np.geomspace(max(float(f[0]) * 1e-9, 1e-9), float(f[0]), LOOP_LEAD, endpoint=False)
        # refined on T itself near its lightly damped roots (the lumped circuit's) and between samples that differ
        # much: a narrow |T| = 1 excursion between two sweep points counts (audit M-3)
        # (each channel's roots are a dense QZ of their own: only for a circuit up to LOOP_ROOTS_MAX unknowns, else the
        # bisection between samples alone, which found every crossover of the audit's resonant-loop fuzz too: eight
        # op-amp channels of a 1740-unknown circuit took ~8 min, M-13)
        try:
            roots = np.concatenate(lumped.circuit.loop_roots(name)) \
                if name in lumped.circuit.opamps and lumped.circuit.size <= LOOP_ROOTS_MAX else None
        except (ValueError, np.linalg.LinAlgError):
            roots = None
        pm = phase_margin(f, t, lead=net.circuit.loop_gain(name, f_lead), lead_f=f_lead, roots=roots,
                          fn=lambda x, nm=name: net.circuit.loop_gain(nm, x))
        r.margin = pm
        if pm is None:
            r.notes.append("its loop gain does not fall through 1 in the sweep (sweep higher for the phase margin)")
        elif pm.get("positive_feedback"):
            r.notes.append("its loop gain is negative at low frequency (positive feedback: the stage latches or "
                           "oscillates; check its inputs' connections)")
        else:
            r.notes.append(f"crossover {fmt_hz(pm['f_c'])}, phase margin {pm['pm']:.0f}°"
                           + (" (it rings: below 45°)" if pm["pm"] < PM_WARN else "")
                           + (f"; the smallest of {len(pm['crossings'])} crossovers"
                              if len(pm.get("crossings") or ()) > 1 else ""))
        out.append(r)
    notes = list(dict.fromkeys(net.notes + lumped.notes))
    kinds = ", ".join(f"{n} ({k})" for n, k in net.opamps)
    notes.insert(0, f"circuit: {len(net.nets)} net(s), {len(net.parts)} part(s), {net.tracks} track segment(s)"
                 + (f", op-amps {kinds}" if kinds else ""))
    # every loop is checked for stability (a bias buffer that rings matters), but the plot shows the path's own
    # channels: the others' loop gains go into the findings only
    besides = [n for n, _ in net.opamps if not net.on_path(n)]
    findings = _bandwidth_and_stability(board, config, spec, receiver, net, f, out) + saturation
    notes += sat_notes
    if besides:
        notes.append(f"in the circuit for their loading, not plotted: {', '.join(besides)} (their outputs and loop "
                     "gains; a loop of theirs that rings is still flagged)")
        out = [r for r in out if not (r.quantity == "loop gain" and r.name.split(": ", 1)[0] in besides)]
    return out, notes, findings


def step_share(p: complex, poles: list, zeros: list) -> float:
    """A pole's share of a step response, relative to its final value: the residue of H(s)/s at p over H(0), for
    H = K·Π(1 − s/z)/Π(1 − s/p): |Π(1 − p/z)| / |Π_{q≠p}(1 − p/q)| (partial fractions [Ogata 2010]), summed as
    logarithms (hundreds of roots stay finite)."""
    lz = sum(math.log(max(abs(1 - p / z), 1e-300)) for z in zeros if z != 0)
    lp = sum(math.log(max(abs(1 - p / q), 1e-300)) for q in poles if q != 0 and q != p)
    return math.exp(min(lz - lp, 700.0))


from .transfer import STEP_SHARE  # noqa: E402  (a pole whose share of the step is below it: _step_of)


def _step_of(lumped, node: str, poles: list, normal: dict, f: np.ndarray, zeros: Optional[list] = None
             ) -> Optional[dict]:
    """A response's step response, from its poles, zeros and normal form (k, m: emi/mna.Circuit.poles_zeros, every
    root, not only the listed ones) in closed form (transfer.exact_step: partial fractions [Ogata 2010]; its figures
    exact, transfer.exact_step_metrics); where that is ill-conditioned or the zeros are not given, integrated on the
    lumped circuit (emi/mna.Circuit.step, BDF2 [Gear 1971]) on a graded grid (_bdf2_step). The final value is the DC
    gain, 0 for a zero at the origin (AC-coupled: H(0) = 0 exactly; audit M-1, the last sample was taken and read an
    overshoot of 16 million %); a pole in the right half-plane: unstable, no final value. None for a pole at the
    origin (an integrator: no final value), H ≡ 0, or when it can't be stepped. {"t", "y", "metrics", "capped",
    "method", "note"}: the note says what the curve or figures lack, for the response's notes."""
    from .transfer import STEP_MAX, exact_step, exact_step_response
    m = normal.get("m", 0)
    k = normal.get("k")
    if m < 0 or k is None or complex(k) == 0:
        return None
    ex = exact_step(poles, zeros, k, m) if zeros is not None else None
    if ex is not None:
        st = exact_step_response(ex, float(f[0]))
        if st["capped"]:
            st["note"] = (f"step: its ringing is drawn under-resolved (more than {STEP_MAX:,} points would be needed "
                          "over the slowest pole's settling); its figures are exact")
        return st
    st = _bdf2_step(lumped, node, poles, k, m, f, zeros)
    if st and st["capped"]:
        st["note"] = (f"step: its ringing is under-resolved (more than {STEP_MAX:,} steps would be needed for a "
                      "lightly damped pole over the slowest one's settling): its overshoot may read low, its rise "
                      "and settling times are approximate")
    return st


def _bdf2_step(lumped, node: str, poles: list, k, m: int, f: np.ndarray, zeros: Optional[list]) -> Optional[dict]:
    """_step_of's fallback: the lumped circuit stepped by BDF2 (emi/mna.Circuit.step [Gear 1971]) on a graded grid
    (transfer.step_grid): STEP_SPAN time constants of the slowest pole that shows in the step (step_share at least
    STEP_SHARE, given the zeros and m = 0; else every pole), its first steps a twentieth of the fastest such pole's
    time constant and at most STEP_PER_PERIOD per period of its fastest lightly damped one (Q ≥ STEP_Q). Audit M-2:
    the window was sized by the slowest pole listed whatever its share, the steps uniform, so a fast rise fell in one
    or two of them. Five growth times of a pole in the right half-plane (unstable, no final value: audit round 7,
    AA-7)."""
    from .transfer import STEP_PER_PERIOD, STEP_POINTS, STEP_Q, STEP_SPAN, step_grid, step_metrics
    nz = [p for p in poles if p != 0]
    grow = [p.real for p in nz if p.real > 1e-9 * max(abs(p), 1.0)]
    shows = [p for p in nz if p.real < 0 and (zeros is None or m != 0 or step_share(p, poles, zeros) >= STEP_SHARE)]
    if grow:
        span = 5.0 / max(grow)
        t = np.linspace(0.0, span, STEP_POINTS)
        capped = False
    else:
        span = STEP_SPAN / (min(abs(p.real) for p in shows) if shows else 2 * math.pi * float(f[0]))
        fast = max((abs(p) for p in shows), default=STEP_SPAN / span)
        # (a track's GHz resonance in a kHz filter's output hardly shows: its share of the step decides)
        ring = [abs(p.imag) for p in shows if p.imag != 0 and abs(p) / (-2 * p.real) >= STEP_Q]
        h_max = min([span / STEP_POINTS] + [2 * math.pi / w / STEP_PER_PERIOD for w in ring])
        t, capped = step_grid(span, 1.0 / fast / 20, h_max)
    try:
        y = lumped.circuit.step(node, t)
    except (ValueError, RuntimeError, np.linalg.LinAlgError):
        return None
    if grow:
        i = int(np.argmax(np.abs(y)))
        metrics = {"final": None, "peak": float(y[i]), "t_peak": float(t[i]), "rise": None, "overshoot_pct": None,
                   "undershoot_pct": None, "settling": None, "unstable": True}
        return {"t": t, "y": y, "metrics": metrics, "capped": capped, "method": "bdf2"}
    final = complex(k).real if m == 0 else 0.0
    return {"t": t, "y": y, "metrics": step_metrics(t, y, final), "capped": capped, "method": "bdf2"}


def _bandwidth_and_stability(board: Board, config: Config, spec: NetSpec, receiver: str, net, f: np.ndarray,
                             responses: list) -> list[dict]:
    """The findings of a path's circuit (network_responses) [A55]: its bandwidth at the receiver against the net's
    max_bandwidth, each op-amp stage solved as a circuit against its Bandwidth field (the stage's own transfer, from
    the previous op-amp's output or the driver pin to its output: an upstream filter does not count against it),
    each loop's phase margin (without a route to order the op-amps by, an unrouted board: each from the driver pin).
    A bandwidth is transfer.upper_3db (3 dB below the passband gain: the low-frequency gain of a response flat at the
    sweep's start, else the peak); a limit is exceeded by more than BW_TOL, or the response does not fall that far
    within the sweep while the sweep reaches above the limit (then the bandwidth is at least the sweep's top); a sweep
    that ends below the limit before it falls leaves the limit unchecked (an info issue)."""
    from .route import RouteError, find_route
    from .transfer import BW_TOL, PM_ERROR, PM_WARN, fmt_hz, upper_3db
    out = []
    rx = board.find_pin(receiver)
    rx_at = rx.position if rx is not None else (0.0, 0.0)

    def over(bw, limit) -> Optional[str]:
        """The bandwidth's text when it is above the limit, else None."""
        if bw is None:
            return f"above {fmt_hz(float(f[-1]))} (it does not fall 3 dB within the sweep)" if f[-1] > limit else None
        return fmt_hz(bw) if bw > limit * (1 + BW_TOL) else None
    if getattr(spec, "max_bandwidth", None) and responses:
        main = responses[0]
        bw = upper_3db(main.f, main.h)
        text = over(bw, spec.max_bandwidth)
        if text:
            out.append({"check": "bandwidth_limit", "severity": None, "at": rx_at,
                        "message": f"{spec.name}: its bandwidth at {receiver} is {text}, above its max_bandwidth "
                                   f"{fmt_hz(spec.max_bandwidth)}"})
        elif bw is None and f[-1] <= spec.max_bandwidth:
            # the sweep stops below the limit before the response has fallen 3 dB: the limit is not checked (AA-13:
            # it was silently passed)
            out.append({"check": "bandwidth_limit", "severity": "info", "at": rx_at,
                        "message": f"{spec.name}: its bandwidth at {receiver} is not checked against its max_bandwidth "
                                   f"{fmt_hz(spec.max_bandwidth)}: the sweep ends at {fmt_hz(float(f[-1]))} before it "
                                   "falls 3 dB (sweep higher)"})
    # the op-amp stages in the path's order, each one's input: the previous stage's output, else the driver pin
    refs = []
    try:
        route = find_route(board, config, spec.name, spec.driver, receiver, spec.through)
        refs = [ref for _, ref, _, _ in (_stage_routes(route, config) or []) if ref]
    except RouteError:
        pass
    ordered = bool(refs)
    if not ordered:           # no route to order them by (an unrouted board): each from the driver pin
        refs = [name for name, _ in net.opamps]
    kinds = dict(net.opamps)
    prev = net.node_of.get(spec.driver)
    for ref in refs:
        # the part's channel: U3 itself, else U3A / U3.1, never another part U31 (audit 2026-11, E-9)
        name = next((c for c in net.amp_out if c == ref), None) or next(
            (c for c in net.amp_out if c.startswith(ref) and not c[len(ref):len(ref) + 1].isdigit()), None)
        if name is None:
            continue
        node = net.amp_out[name]
        limit = net.amp_params.get(name, {}).get("bandwidth")
        if limit and kinds.get(name) == "macromodel" and prev in net.circuit.nodes and node in net.circuit.nodes:
            h_in = net.circuit.transfer(f, prev)
            h = net.circuit.transfer(f, node) / np.where(np.abs(h_in) > 0, h_in, 1e-300)
            text = over(upper_3db(f, h), limit)
            fp = board.footprint(ref)
            if text:
                out.append({"check": "bandwidth_limit", "severity": None,
                            "at": fp.position if fp is not None else rx_at,
                            "message": f"{name}: its stage's bandwidth is {text}, above its Bandwidth field "
                                       f"{fmt_hz(limit)}"})
        if ordered:
            prev = node
    for r in responses:
        m = getattr(r, "margin", None)
        if r.quantity != "loop gain" or not m or m["pm"] >= PM_WARN:
            continue
        name = r.name.split(":")[0]
        fp = board.footprint(name) or board.footprint(name.rstrip("ABCD"))
        if m.get("positive_feedback"):           # T(0) < −1: unstable whatever its crossover (AA-3)
            message = (f"{name}: its loop gain is negative at low frequency: positive feedback, the stage latches or "
                       "oscillates (check which input its feedback goes to)")
        else:
            message = (f"{name}: its loop's phase margin is {m['pm']:.0f}° at {fmt_hz(m['f_c'])}: "
                       + ("close to oscillating" if m["pm"] < PM_ERROR else "it rings"))
        out.append({"check": "opamp_stability", "severity": "error" if m["pm"] < PM_ERROR else None,
                    "at": fp.position if fp is not None else rx_at, "message": message})
    return out


def path_responses(setup, net: str, model: Optional["BoardModel"] = None) -> list:
    """The signal path's Bode responses (analysis/transfer.py) over the net's sweep (sweep_range: by default a
    hundredth of its first harmonic to the top of its band). With the board's `model`: from the path's whole circuit
    (network_responses: any op-amp topology, exact poles and zeros, the transfer function written out); without
    one, or when that circuit can't be made (a note says why): the path model's v_receiver / v_source (source, lines,
    series parts, shunts, op-amp stages as gain blocks) with poles and zeros by vector fitting, each op-amp stage's
    gain too."""
    from .transfer import fitted_response
    f = sweep_range(setup.spec, setup.harmonics)
    end = getattr(setup, "bode_end", "") or setup.res.receiver
    if end != setup.res.receiver:       # through a logic buffer: the linear part, the driver to its input
        setup.res.notes.append(f"Bode: to the logic buffer's input {end} (the buffer makes a new edge after it; the "
                               "stretch after it has no response to the source)")
    if model is not None:
        try:
            out, notes, findings = network_responses(model.board, model.config, setup.spec, end, f,
                                                     line_cache(model))
            setup.res.notes += [f"Bode: {n}" for n in notes]
            for fd in findings:
                if hasattr(setup, "issue"):          # Simulate: an issue; the Bode button: its note
                    setup.issue(model.config.rules, fd["check"], fd["message"], fd["at"], fd["severity"])
                setup.res.notes.append(f"{fd['check']}: {fd['message']}")
                if out:                              # and on the path's response: the Bode view lists it
                    out[0].notes.append(f"{fd['check']}: {fd['message']}")
            if out:
                return out
        except (ValueError, SolverError, KeyError, ZeroDivisionError, np.linalg.LinAlgError) as e:
            setup.res.notes.append(f"Bode: the path's circuit could not be solved ({e}): the path model instead")
    out = []
    try:
        out.append(fitted_response(f"{net}: {path_pins(setup.spec.driver, end)}", net, "voltage gain", f, setup.response_fn(f)))
    except (ValueError, ZeroDivisionError, FloatingPointError) as e:
        setup.res.notes.append(f"Bode: the path's response could not be computed ({e})")
    for name, gain in setup.amp_gains:
        out.append(fitted_response(f"{name}: stage gain", net, "voltage gain", f, gain(f)))
    return out


def path_summary(rows: list[dict], pr, f: float) -> dict:
    """The signal path for the result at harmonic f: its stretches and series parts (|Z| there), the current into
    the path and its mean along it, the voltage at the receivers (peak, per harmonic amplitude)."""
    j = int(np.argmin(np.abs(pr.freqs - f)))
    out = []
    for r in rows:
        r = dict(r)
        if r["kind"] in ("part", "shunt") and r["ref"] in pr.part_z:
            r["z_ohm"] = float(pr.part_z[r["ref"]][j])
        if r["kind"] == "amp" and r["ref"] in pr.part_z:
            r["gain"] = float(pr.part_z[r["ref"]][j])
        if r["kind"] == "shunt" and r["ref"] in pr.shunt_i:
            r["i_ma"] = float(abs(pr.shunt_i[r["ref"]][j])) * 1e3
        out.append(r)
    return {"f": float(pr.freqs[j]), "elements": out, "i_in_ma": float(abs(pr.i_in[j])) * 1e3,
            "i_mean_ma": float(abs(pr.i_mean[j])) * 1e3, "v_end_v": float(abs(pr.v_end[j]))}


def _route_xy(route: Route) -> list:
    """The route as polylines per layer [(layer, points)] for the maps (consecutive segments joined)."""
    out: list = []
    for s in route.steps:
        if isinstance(s, RouteSegment):
            if out and out[-1][0] == s.layer and out[-1][1][-1] == s.start:
                out[-1][1].append(s.end)
            else:
                out.append((s.layer, [s.start, s.end]))
    return out


def _inject(model: BoardModel, st: StackBuild, pad: Pad, notes: Optional[list] = None):
    """Grid node where the return current enters the planes at a return pin."""
    d = st.d
    r = max(1.5 * d, max(pad.size) / 2 + d)
    for l in pad.layers:
        n = st.node(l, *pad.position, pad.net, r)
        if n:
            return n
    by_z = sorted(st.names, key=lambda n: abs(model.z_phys[n] - model.z_phys[pad.layers[0]]))
    for l in by_z:
        n = st.node(l, *pad.position, pad.net, INJECT_MAX_MM)
        if n:
            if notes is not None:
                notes.append(f"{pad.pin}: return enters {pad.net} copper on {l} (no {pad.net} copper at the pin)")
            return n
    for l in by_z:
        n = st.node(l, *pad.position, None, INJECT_FALLBACK_MM)
        if n:
            if notes is not None:
                notes.append(f"{pad.pin}: no {pad.net} copper within {INJECT_MAX_MM} mm; return assumed to enter "
                             f"the {st.grids[n[0]].net_at(n[1:])} plane on {l}")
            return n
    return None


def _signal_harmonics(config: Config, spec: NetSpec) -> tuple[np.ndarray, np.ndarray, tuple]:
    """The signal's trapezoid harmonics up to the top of its analysis band: (frequencies, amplitudes, the band)."""
    edge = min(spec.rise_time, spec.fall_time or spec.rise_time)
    top, band = band_top(config, analysis_band(spec.freq, edge))
    freqs, amps = trapezoid_harmonics(spec.freq, spec.rise_time, spec.amplitude_v, spec.duty, top, spec.fall_time)
    return freqs, amps, band


def _source_load(config: Config, spec: NetSpec) -> tuple[PathSource, PathLoad]:
    """The path's Thevenin source (R + jωL, an output capacitance) and its receivers' load (their capacitance in
    parallel, a termination), each from the net's settings or the analysis defaults."""
    a = config.analysis
    source = PathSource(spec.driver_ohms if spec.driver_ohms is not None else a.driver_ohms,
                        (spec.driver_nh or 0.0) * 1e-9, (spec.driver_pf or 0.0) * 1e-12)
    # the receivers' loads together at the line's end: their capacitances added, their resistances in parallel
    loads = [spec.load_at(rx, a.load_pf) for rx in spec.receivers] or [spec.load_at("", a.load_pf)]
    rs = [r for r, _ in loads if r]
    load = PathLoad(sum(c for _, c in loads) * 1e-12, 1.0 / sum(1.0 / r for r in rs) if rs else None)
    return source, load


def bode_paths(board: Board, config: Config, nets: Optional[list[str]] = None,
               progress: Optional[Progress] = None) -> list[RouteResult]:
    """The signal paths' Bode sweeps alone (Signal paths tab "Bode", `groundtruth bode`): per path and receiver
    its circuit (source, lines with their cross-sections' Z0, series parts, shunts, op-amp stages, the receivers'
    load: what Simulate solves the path with) swept over the net's sweep range and fitted for poles and zeros
    (path_responses), without the plane models or the field solve: seconds, not minutes. A RouteResult per path
    and receiver with `responses` (bode_views shows them), or `error` when its route or circuit can't be made.
    nets: these paths only (switched off ones too, when named); else every enabled path. `progress` is called
    between paths (the window's raises to cancel)."""
    from types import SimpleNamespace
    from .bias import at_dc
    from .route import RouteError, find_route
    active, _, _ = at_dc(board, config.active(nets))     # each capacitor at its own DC voltage (analysis/bias.py)
    specs = [s for s in active.nets if not nets or s.name in nets]
    model = BoardModel(board, active)
    jobs = [(s, rx) for s in specs for rx in s.receivers]
    out = []
    for k, (spec, rx) in enumerate(jobs):
        if progress is not None:
            progress(f"Bode: {spec.name} → {rx}", k / max(len(jobs), 1))
        res = RouteResult(spec.name, spec.driver, rx)
        out.append(res)
        try:
            route = find_route(board, active, spec.name, spec.driver, rx, spec.through)
        except RouteError as e:
            res.error = f"no route: {e}"
            continue
        _, main_ref, _ = _route_references(board, route)
        if not main_ref:
            res.error = "no reference layer next to the route (the lines' impedance needs one)"
            continue
        source, load = _source_load(active, spec)
        notes: list[str] = []
        got = _amp_circuit(model, route, main_ref, notes)
        if got is not None:
            _, pamps, _, els, _, _ = got
            response_fn, amp_gains = _amp_response(els, pamps, source, load)
        else:
            elements, _ = path_elements(board, active, route, main_ref, find_shunts(model, route), line_cache(model))
            response_fn = lambda fs, e=elements: path_currents(fs, np.ones(len(fs)), e, source, load).v_end   # noqa
            amp_gains = []
        res.notes += notes
        freqs, _, _ = _signal_harmonics(active, spec)
        sweep = SimpleNamespace(spec=spec, harmonics=freqs, response_fn=response_fn, amp_gains=amp_gains, res=res)
        res.responses = path_responses(sweep, spec.name, model)
    if progress is not None:
        progress("Bode: done", 1.0)
    return out


def prepare_route(model: BoardModel, spec: NetSpec, route: Route) -> tuple[Optional[RouteSetup], RouteResult,
                                                                              list[Issue]]:
    """Build (or reuse) the plane models for a route and its excitations. Returns (setup or None, result, issues)."""
    t_start = time.time()
    board, config = model.board, model.config
    a = config.analysis
    res = RouteResult(spec.name, spec.driver, route.receiver.pin, plane_capacitance=model.capacitance)
    res.route_xy = _route_xy(route)
    issues: list[Issue] = []

    def issue(check, message, loc, severity=None, **kw):
        """Record an issue of this route (unless its check is switched off)."""
        sev = resolve_severity(check, config.rules.severity, severity)
        if sev != "off":
            issues.append(Issue(check, sev, spec.name, message, (round(loc[0], 4), round(loc[1], 4)), **kw))

    route_refs, main_ref, h_mm = _route_references(board, route)
    if not main_ref:
        res.error = "no reference layer next to the route"
        return None, res, issues
    res.reference_layer, res.height_mm = main_ref, h_mm

    drv_ret = return_pad(board, config, route.driver, spec.driver_return)
    rcv_ret = return_pad(board, config, route.receiver, spec.receiver_return)
    if drv_ret is None or rcv_ret is None:
        missing = spec.driver if drv_ret is None else route.receiver.pin
        res.error = f"no {'/'.join(config.reference_nets)} pin found near {missing}"
        issue("return_path_broken", res.error + "; set driver_return/receiver_return in the settings",
              (route.driver if drv_ret is None else route.receiver).position, key=f"noret:{missing}")
        return None, res, issues
    res.return_pins = (drv_ret.pin, rcv_ret.pin)

    # Fine model: route region, inductive. Where the route runs through a pour of its own net, that copper
    # is solved too (the current spreads through it) instead of being a line.
    bbox = model.route_region(route, [drv_ret, rcv_ret])
    region = box(*bbox)
    pours = {seg.net for seg in route.segments if seg.kind == "zone"}
    signal = set(route.nets) - pours
    pour_layers = {seg.layer for seg in route.segments if seg.kind == "zone"}
    if a.planes == "nearest":
        layers = [l for l in model.board.copper_layers if l == main_ref or l in pour_layers]
    else:
        layers = model.plane_layers(region, set(route_refs) | set(drv_ret.layers[:1]) | set(rcv_ret.layers[:1])
                                    | pour_layers, signal)
    plane_nets = model.plane_nets(region, layers, signal) | pours
    d = _choose_pitch(h_mm, bbox, len(layers), a.max_nodes, a.grid_mm, a.resolution)
    try:
        st = model.build(bbox, layers, plane_nets, d, False)
    except SolverError:
        res.error = "no plane copper near the route"
        issue("return_path_broken", "no plane copper on any layer near the route", route.driver.position,
              key=f"noplane:{route.receiver.pin}")
        return None, res, issues
    res.plane_layers = st.names
    res.grid = st.grids[0]
    res.layer_grids = dict(zip(st.names, st.grids))

    n_drv, n_rcv = _inject(model, st, drv_ret, res.notes), _inject(model, st, rcv_ret, res.notes)
    if n_drv is None or n_rcv is None:
        pad = drv_ret if n_drv is None else rcv_ret
        res.error = f"return pin {pad.pin} is not near any plane copper"
        issue("return_path_broken", res.error, pad.position, key=f"inject:{pad.pin}")
        return None, res, issues
    try:
        chain, sections = make_chain_with_pours(route, st, n_drv, n_rcv, model.z_phys)
        res.notes += [n for n in route.notes if n not in res.notes]      # a pour stretch simplified
        exc = RouteExcitation(st.plane, chain, n_drv, n_rcv, injections=_pour_injections(st, sections))
    except SolverError:
        res.error = "return pins not connected"
        issue("return_path_broken",
              f"{route.driver.pin}→{route.receiver.pin}: no copper connection between the return pins "
              f"{drv_ret.pin} and {rcv_ret.pin} on {', '.join(st.names)} (split plane without via or bridging part)",
              route.driver.position, key=f"split:{route.driver.pin}:{route.receiver.pin}")
        return None, res, issues

    # Cavity model: whole board with plane capacitance (shared by all routes)
    cavity = None
    if model.capacitance:
        cst = model.cavity_build(h_mm)
        if cst is not None:
            cd, cr = _inject(model, cst, drv_ret), _inject(model, cst, rcv_ret)
            if cd is not None and cr is not None:
                try:
                    cchain, csections = make_chain_with_pours(route, cst, cd, cr, model.z_phys)
                    cexc = RouteExcitation(cst.plane, cchain, cd, cr, injections=_pour_injections(cst, csections))
                    cavity = ModelRun(cst, cexc)
                    res.cavity = {"d_mm": cst.d, "nodes": cst.nodes, "layers": cst.names}
                except SolverError as e:
                    res.notes.append(f"cavity model: {e}")
        if cavity is None:
            res.notes.append("plane capacitance not modelled for this route (no board outline or plane copper)")
    res.dc_connected = exc.dc_connected

    f0 = spec.freq
    buffers = _route_buffers(config, route) if spec.current_a is None else []
    if buffers:                         # the band of the fastest edge on the way, thinned (_buffer_harmonics)
        freqs, amps, res.band = _buffer_harmonics(config, spec, buffers)
        if res.band.get("thinned"):
            res.notes.append(f"through a logic buffer: {res.band['thinned']} of the harmonics up to "
                             f"{res.band['f_max'] / 1e6:.4g} MHz evaluated, log-spaced")
    else:
        freqs, amps, res.band = _signal_harmonics(config, spec)
    setup = RouteSetup(spec, route, res, ModelRun(st, exc), cavity, drv_ret, rcv_ret, route_refs, main_ref, h_mm,
                       freqs, issues=issues, t_start=t_start)
    # Current on the line per harmonic: driver resistance (+ series parts), line Z0/εeff, receiver load
    res.z0, res.eeff = _line(board, route, main_ref, line_cache(model))
    for ref in route.parts:
        mdl = config.model_for(ref)
        if mdl is not None and mdl.kind == "resistor":
            res.series_ohms += mdl.get("R")
    if spec.current_a is not None:
        # current_a is the line's peak current at the fundamental (README, settings): the driver's harmonics scaled
        # so harmonic 1 carries it. (Before 2026-10-17 they were scaled by current_a / amplitude_v, which gave the
        # fundamental c_1/A·current_a: 2/π of it for a fast 50 % square wave, 3.9 dB low.)
        k1 = int(np.argmin(np.abs(freqs - f0)))
        setup.currents = amps / amps[k1] * spec.current_a
    else:
        # the path: a Thevenin source, a line per stretch between series parts, each part's impedance at its
        # place, the receivers' load (emi/path.py). Before, one line with the resistors' R added to the source
        source, load = _source_load(config, spec)
        if _amplified_route(model, setup, freqs, amps, source, load, cavity, main_ref):
            if res.error:
                issue("return_path_broken", res.error, route.driver.position, key=f"amp:{route.receiver.pin}")
                return None, res, issues
        else:
            shunts = find_shunts(model, route)
            elements, rows = path_elements(board, config, route, main_ref, shunts, line_cache(model))
            pr = path_currents(freqs, amps, elements, source, load)
            # the currents from the path's whole circuit where it can be made (NetworkPath), else the cascade's
            setup.network = network_path(model, spec, route, [route], [shunts], res.notes)
            if setup.network is not None:
                pr = setup.network.results(freqs, amps)[0]
                res.notes.append("signal path currents from its whole circuit (every track a line, every part "
                                 "and op-amp on its nets)")
            # what the path radiates with: its current with the phase along the route, never under the mean's
            # (emi.path.radiating_current; the mean alone before 2026-11-12, audit round 12 E-1)
            setup.currents = np.abs(pr.i_mean) if pr.i_rad is None else np.maximum(pr.i_rad, np.abs(pr.i_mean))
            setup.path = (rows, pr)
            setup.response_fn = lambda fs: path_currents(fs, np.ones(len(fs)), elements, source, load).v_end
            if shunts:
                _shunt_loops(model, setup, shunts, elements, source, load, pr, n_drv, cavity)
    setup.f_ref = float(max(f0, F_REF_MIN))
    spectral = initial_frequencies(setup, a.solve_points, limit_range(a.limit_spec()))
    if cavity is not None:
        setup.fine.planned = [setup.f_ref]
        cavity.planned = spectral
    else:
        setup.fine.planned = spectral
    return setup, res, issues


def initial_frequencies(setup: RouteSetup, points: int, band: tuple = (LIMIT_F_MIN, F_SOLVE_MAX)) -> list[float]:
    """The reference frequency plus log-spaced harmonics across the radiated-limit band (`band`: the active
    limit's, emi/radiation.limit_range; solving at real harmonics means no interpolation error where the emission is
    evaluated)."""
    f_ref = setup.f_ref or setup.spec.freq
    H = setup.harmonics
    cand = H[(H >= band[0]) & (H <= min(band[1], F_SOLVE_MAX)) & (np.abs(H - f_ref) > 1e-6 * f_ref)]
    picks = {float(f_ref)}
    n = max(points - 1, 1)
    if len(cand):
        idx = np.unique(np.round(np.geomspace(1, len(cand), min(n, len(cand)))).astype(int) - 1)
        picks |= {float(cand[i]) for i in idx}
    return sorted(picks)


def next_frequencies(setup: RouteSetup, run: ModelRun, max_solves: int, config: Optional[Config] = None,
                     k: int = 1, gaps_only: bool = False) -> list[float]:
    """Up to k harmonics to solve next (from different gaps), or [] when the band is resolved well enough.

    Every gap between solved neighbours gets an uncertainty: the change of the loop moment across it or,
    with plane capacitance (resonances possible), REFINE_OCTAVE_DB per octave of width, whichever is larger;
    a narrow resonance can sit inside a wide gap whose ends look alike. Gaps below REFINE_DB count as
    resolved. Among the rest, the gaps whose estimated emission comes closest to the limit are split at their
    log-midpoint harmonic; gaps that stay more than REFINE_MARGIN_DB below the warning level are left alone
    (resolving a resonance far below the limit changes nothing). Once no gap qualifies, the harmonic with the
    worst estimated margin gets a solve of its own (with plane capacitance), so the reported worst case is not
    an interpolation across a possible resonance. k > 1 lets parallel workers refine several gaps at once.
    For all these choices the floor's reflection counts at every frequency, also where the reported field leaves
    it out (CISPR 32 above 1 GHz [A7]): the solves are then the same whatever the test site above 1 GHz, and a
    resonance there is resolved as one below is (`_margin_curve(refine=True)` [A100]).

    The gaps share the budget max_solves; the worst harmonic's own solve does not stop at it, up to WORST_EXTRA
    more. It did: with the budget spent the function returned before that rule, and the reported worst could be an
    interpolation across a resonance (refboard's SPI_SCK at 1x: +13.2 dB at 1220 MHz from the solves at
    1020 and 1580 MHz, where solving every harmonic gives +8.4 dB: ISSUE-32). finish_route says when it still is.
    gaps_only: the gaps' midpoints only, never the worst's own solve (unresolved_gaps_note asks what the gaps want)."""
    k = min(k, max_solves - len(run.sols))
    if k <= 0 and len(run.sols) >= max_solves + WORST_EXTRA:
        return []
    fs, ms = band_moments(setup) if run is setup.spectrum_run else (sorted(run.ok()), None)
    if ms is None:
        ms = np.array([_m(run.ok()[f]) for f in fs])
    if len(fs) < 2:
        return []
    weigh = config is not None and setup.currents is not None
    floor = (config.rules.emi_margin_db + REFINE_MARGIN_DB) if weigh else None
    octave_db = REFINE_OCTAVE_DB if setup.cavity is not None and run is setup.cavity else 0.0
    H_all = setup.harmonics
    # per harmonic, NaN without a limit; what is worth a solve: with the floor's reflection everywhere [A100]
    margins = _margin_curve(setup, config, fs, ms, refine=True) if weigh else None
    tried = np.round(np.array(sorted(run.sols)), 3)
    solvable = (H_all <= F_SOLVE_MAX) & ~np.isin(np.round(H_all, 3), tried)
    gaps = []
    for g in range(len(fs) - 1 if k > 0 else 0):        # the gaps only within the budget
        fa, fb = fs[g], fs[g + 1]
        lo, hi = np.searchsorted(H_all, fa * 1.0001), np.searchsorted(H_all, fb * 0.9999)
        inside = np.arange(lo, hi)[solvable[lo:hi]]
        if not len(inside) or ms[g] <= 0 or ms[g + 1] <= 0:
            continue
        unc = max(abs(20 * math.log10(ms[g + 1] / ms[g])), octave_db * math.log2(fb / fa))
        if unc < REFINE_DB:
            continue
        score = unc
        if weigh:
            seg = margins[np.searchsorted(H_all, fa):np.searchsorted(H_all, fb, side="right")]
            seg = seg[np.isfinite(seg)]
            if not len(seg) or seg.min() > floor:
                continue
            score = unc - float(seg.min())       # closeness to the limit first, uncertainty breaks ties
        between = H_all[inside]
        mid = between[int(np.argmin(np.abs(np.log(between) - 0.5 * (math.log(fa) + math.log(fb)))))]
        gaps.append((score, float(mid)))
    # A failed solve leaves the band between it and the solved frequency below it to interpolation, or above the
    # last solved one to a held value: close in on it from below first
    nearest: dict[float, float] = {}                 # solved frequency -> the first failure above it
    for ff in sorted(f for f, s in run.sols.items() if s is None and k > 0):
        fa = max((f for f in fs if f < ff), default=None)
        if fa is not None:
            nearest.setdefault(fa, ff)
    for fa, ff in nearest.items():
        lo, hi = np.searchsorted(H_all, fa * 1.0001), np.searchsorted(H_all, ff * 0.9999)
        inside = np.arange(lo, hi)[solvable[lo:hi]]
        if len(inside):
            between = H_all[inside]
            mid = between[int(np.argmin(np.abs(np.log(between) - 0.5 * (math.log(fa) + math.log(ff)))))]
            gaps.append((math.inf, float(mid)))
    if gaps:
        return list(dict.fromkeys(f for _, f in sorted(gaps, reverse=True)))[:k]
    if weigh and octave_db and not gaps_only:     # a purely inductive model is smooth: interpolating it is accurate
        inner = (H_all > fs[0]) & (H_all < fs[-1]) & solvable & np.isfinite(margins)
        if inner.any():
            j = np.nonzero(inner)[0][int(np.argmin(margins[inner]))]
            f = float(H_all[j])
            if margins[j] <= floor and min(abs(math.log(f / x)) for x in fs) > WORST_SOLVED_LOG:
                return [f]
    return []


def solve_at(setup: RouteSetup, run: ModelRun, f: float) -> Optional[Solution]:
    """Solve one model run at f and keep the solution (None, with a note, when it fails); a signal path's shunt
    loops on the same model are solved at f too (their moments only)."""
    try:
        sol = run.exc.solve(f)
    except SolverError as e:
        setup.res.notes.append(str(e))
        run.sols[f] = None
        return None
    run.sols[f] = sol
    if run.loops:       # a signal path's shunt loops: the same model and frequency (its factorisation), moments only
        ms = []
        for exc in run.loops:
            try:
                ms.append(exc.solve(f).m)
            except SolverError as e:
                setup.res.notes.append(f"a shunt loop at {f / 1e6:.4g} MHz: {e}")
                ms.append(None)
        run.loop_m[f] = ms
    return sol


def _m(sol: Solution) -> float:
    """|m|: the magnitude of a solution's dipole moment (A m^2 per A)."""
    return float(np.linalg.norm(sol.m))


def route_model_fallback(setups: list) -> list:
    """The routes whose board-wide model (plane resonances, the emission spectrum) failed at every frequency while
    their route model solved, set to solve the spectrum's frequencies on the route model instead, as a route without
    a board-wide model does (cavity None: spectrum_run is the fine run). Before, such a route gave "no result: solver
    did not converge" (the user's phase-voltage sense path, 2026-11-03: the route model converged at 10 MHz in 65
    iterations, the board-wide one at none after 1528), though everything but the plane resonances could be had.
    Returns those setups, to solve again (solve_setups); their notes say what was left out."""
    out = []
    for s in setups:
        cav = getattr(s, "cavity", None)
        if not isinstance(s, RouteSetup) or cav is None or cav.ok() or not cav.sols or not s.fine.ok():
            continue
        planned = sorted(set(cav.planned) | set(cav.sols))
        s.res.notes.append("the board-wide model (the whole board's planes: their resonances) did not converge at "
                           "any frequency: the loop and emission figures come from the route model alone (the planes "
                           "near the route), without plane resonances")
        s.res.cavity = {}
        s.cavity = None
        s.fine.planned = [f for f in planned if f not in s.fine.sols]
        out.append(s)
    return out


def _plain_edge(e: dict, points: int = 400) -> dict:
    """A receiver edge (receiver_edges) as JSON data: its figures and the curve decimated to `points`."""
    t, v = np.asarray(e["t"]), np.asarray(e["v"])
    k = np.unique(np.linspace(0, len(t) - 1, min(points, len(t))).astype(int))
    return {**{key: e[key] for key in ("name", "metrics", "t_r", "swing", "low", "held", "unlimited", "linear_final", "fall") if key in e},
            "t": [float(t[i]) for i in k], "v": [float(v[i]) for i in k]}


def receiver_edges(responses: list, spec, path: Optional[dict] = None) -> list:
    """Each receiver's answer to the driver's real rising edge (transfer.edge_response), in volts: from every
    response through the path to a receiver ("NET: DRIVER → RECEIVER", a voltage ratio with a step), the edge of the
    net's rise_time and its swing (amplitude_v above offset_v). Where the path's op-amps have known supplies the step
    in volts with their outputs held within them (step["large"], analysis/swing.py) is the one ramped (the ramp's
    average over a held stretch is approximate: the hold is not linear); an op-amp without known supplies leaves the
    edge unlimited, and the edge says so ("unlimited": a level a real output cannot reach)."""
    from .transfer import edge_response
    amps = [e for e in (path or {}).get("elements", ()) if e.get("kind") == "amp"]
    out = []
    for r in responses:
        st = getattr(r, "step", None)
        if not st or getattr(r, "quantity", "") == "impedance" or getattr(r, "margin", None) or "→" not in r.name:
            continue
        lg = st.get("large")
        if lg:                                  # in volts, the outputs held within their supplies
            y = np.asarray(lg["y"], float)
            y0 = float(y[0])
            held = {"t": lg["t"], "y": y - y0, "metrics": {"final": float(lg["final"]) - y0}}
            e = edge_response(held, spec.rise_time, 1.0, y0)
            if e is not None:
                e["swing"], e["low"] = spec.amplitude_v, spec.offset_v or 0.0     # the driver's, for the plot
                e["held"] = list(lg.get("rails") or ())
                fin = (st.get("metrics") or {}).get("final")
                if fin is not None:             # where the unheld circuit would settle, in volts
                    e["linear_final"] = (spec.offset_v or 0.0) + spec.amplitude_v * float(fin)
        else:
            e = edge_response(st, spec.rise_time, spec.amplitude_v, spec.offset_v or 0.0)
            if e is not None and amps:
                e["unlimited"] = True           # an op-amp in the path with no known supply: not held
            if e is not None and spec.fall_time and spec.fall_time != spec.rise_time:
                # the falling edge: the same linear path, ramped over fall_time, mirrored (its overshoot is the
                # undershoot below the low level); kept when it rings more than the rising one
                f = edge_response(st, spec.fall_time, spec.amplitude_v, spec.offset_v or 0.0)
                if f is not None:
                    e["fall"] = {"metrics": f["metrics"], "t_r": f["t_r"]}
        if e is not None:
            out.append({"name": r.name, **e})
    return out


LIGHT_C = 299_792_458.0      # m/s
DAMPED_ZETA = 0.6            # the damping a fix aims at: ~10 % overshoot for a second-order step [Ogata 2010]


def line_delay(res) -> float:
    """The one-way delay (s) of the line the driver sees: its segment (line_segments: up to the first op-amp or
    non-resistive series part, a series resistor included), Σ length·√εeff / c; 0 when the path has none."""
    segs = line_segments(res, 0.0)
    return segs[0]["t_d"] if segs and segs[0]["from"] == "driver" else 0.0


RESISTIVE = ("resistor", "short")      # series parts that do not break a line into segments (a series R, a 0R)
NEAR_END = 0.15                         # a series R or a shunt R within this share of a segment's delay of its end


def line_segments(res, edge: float = 0.0, config=None) -> list[dict]:
    """The path split into the lines a reflection can ring on (RouteResult.path elements) [A134]: at each op-amp and
    each series part that is not a resistor or a short (an inductor, a ferrite, a capacitor isolates the lines on its
    two sides at a fast edge). Each segment: its line stretches' length, delay and Z0s, what starts and ends it
    ("driver", "receiver", or a part's reference), the series resistors within NEAR_END of its start and the shunt
    resistors within NEAR_END of its end (or, whichever is more, within edge/10 of delay of it: electrically at the end
    for an edge of `edge` seconds)."""
    out, cur, begin = [], [], "driver"
    f_knee = 0.35 / edge if edge > 0 else 0.0     # the edge's knee frequency [Johnson 1993]

    def isolates(e) -> bool:
        """A series part that splits the line: an op-amp; a part other than a resistor or a short whose impedance at
        the edge's knee is more than the line's Z0 (a 1 µH inductor, a ferrite), not a coupling capacitor that is
        a short for the edge (100 nF: a few ohms at GHz). Without the part's model or the edge: every non-resistive
        part splits."""
        if e.get("kind") == "amp":
            return True
        if e.get("kind") != "part" or e.get("model") in RESISTIVE:
            return False
        m = config.model_for(e["ref"]) if config is not None and e.get("ref") else None
        if m is None or not f_knee:
            return True
        z = m.impedance(f_knee)
        z0 = next((x.get("z0") for x in reversed(cur) if x.get("kind") == "line" and x.get("z0")), 50.0)
        return z is None or abs(z) > z0

    def close(end):
        """The segment so far, ended by `end`."""
        lines = [e for e in cur if e.get("kind") == "line"]
        if lines:
            out.append({"from": begin, "to": end, "elements": list(cur), "lines": lines})
    for e in (res.path or {}).get("elements", ()):
        if isolates(e):
            close(e.get("ref") or "an op-amp")
            cur, begin = [], e.get("ref") or "an op-amp"
            continue
        cur.append(e)
    close("receiver")
    for seg in out:
        delay, at = 0.0, []
        for e in seg["elements"]:
            if e.get("kind") == "line":
                delay += e["length_mm"] * 1e-3 * math.sqrt(max(e.get("eeff") or 1.0, 1.0)) / LIGHT_C
            at.append(delay)
        total = max(delay, 1e-18)
        near = max(NEAR_END * total, edge / 10)
        seg["t_d"] = delay
        seg["length_mm"] = sum(e["length_mm"] for e in seg["lines"])
        seg["eeff"] = sum(e["length_mm"] * (e.get("eeff") or 1.0) for e in seg["lines"]) / max(seg["length_mm"], 1e-9)
        seg["z0s"] = [e["z0"] for e in seg["lines"] if e.get("z0")]
        seg["series_r"] = [e for e, d in zip(seg["elements"], at)
                           if e.get("kind") == "part" and e.get("model") in RESISTIVE and d <= near
                           and e.get("z_ohm") is not None]
        seg["mid_r"] = [e for e, d in zip(seg["elements"], at)        # a series R further along: it damps, too
                        if e.get("kind") == "part" and e.get("model") in ("resistor",) and d > near]
        seg["end_r"] = [e for e, d in zip(seg["elements"], at)
                        if e.get("kind") == "shunt" and e.get("model") in ("resistor",) and d >= total - near
                        and e.get("z_ohm")]
    return out


def line_properties(res, spec, config) -> Optional[dict]:
    """The line the receiver hangs on (line_segments' last segment) [A134]: its length, Z0's range and length-weighted
    εeff, its one-way delay t_d = Σ length·√εeff / c, whether it is electrically long for the edge (t_d > t_r / 6
    [Johnson 1993]: a transmission line, its ends' match matters), and the reflection coefficients
    Γ = (R − Z0)/(R + Z0) at its driver end (the driver's resistance and the series resistors near it; None when the
    segment starts behind an inductor, a capacitor or an op-amp, which the tile names) and at the receiver (the
    termination: load_ohms in parallel with the shunt resistors near the receiver; else +1, an input capacitance
    reflecting a fast edge as an open end). The whole path's delay and its segments are kept too."""
    edge = min(spec.rise_time, spec.fall_time or spec.rise_time)
    segs = line_segments(res, edge, config)
    if not segs:
        return None
    seg = segs[-1]
    a = config.analysis
    z_first = seg["lines"][0].get("z0") or 0.0
    z_last = seg["lines"][-1].get("z0") or 0.0
    r_src = None
    if seg["from"] == "driver":
        r_src = (spec.driver_ohms if spec.driver_ohms is not None else a.driver_ohms) + sum(
            e["z_ohm"] for e in seg["series_r"])
    r_load = None
    c_load = 0.0
    if seg["to"] == "receiver":
        # this receiver's own load, else the path's: its R with the shunt resistors near it, and its C
        r_rx, c_rx = spec.load_at(getattr(res, "receiver", ""), a.load_pf)
        c_load = (c_rx or 0.0) * 1e-12
        for r in ([r_rx] if r_rx else []) + [e["z_ohm"] for e in seg["end_r"]]:
            r_load = r if r_load is None else r_load * r / (r_load + r)
    gs = (r_src - z_first) / (r_src + z_first) if r_src is not None and z_first else None
    # the receiver's end: its C counts when it is still charging well after the edge, τ = C·(R ∥ Z0) > 10·t_r (a
    # device's µF input capacitors: a short, −1); a pin's few pF charge within a few edges (a short dip, then the
    # reflection of its R, or +1 open), so the edge sees R alone [A134]. Counted, Z_L = R ∥ 1/(jωC) at the edge's
    # knee frequency 0.5/t_r [Johnson 1993], Γ kept as its size with the sign of its real part
    f_knee = 0.5 / edge
    r_par = (r_load * z_last / (r_load + z_last) if r_load else z_last) if z_last else (r_load or 0.0)
    if not (c_load * r_par > 10 * edge):          # well past the edge: a dip within it still ends at R
        c_load = 0.0
    y = (1.0 / r_load if r_load else 0.0) + 2j * math.pi * f_knee * c_load
    if z_last and abs(y) > 0:
        g = (1.0 / y - z_last) / (1.0 / y + z_last)
        gl = math.copysign(abs(g), g.real) if abs(g.real) > 1e-12 else abs(g)
    else:
        gl = 1.0
    return {"length_mm": seg["length_mm"], "z0_min": min(seg["z0s"]) if seg["z0s"] else None,
            "z0_max": max(seg["z0s"]) if seg["z0s"] else None, "eeff": seg["eeff"], "t_d": seg["t_d"],
            "long": seg["t_d"] > edge / 6, "edge": edge, "from": seg["from"], "r_source": r_src,
            "series": [e["ref"] for e in seg["series_r"]], "series_further": [e["ref"] for e in seg["mid_r"]],
            "gamma_source": gs, "gamma_load": gl,
            "load_ohms": r_load, "load_f": c_load, "f_knee": f_knee, "terminations": [e["ref"] for e in seg["end_r"]],
            "t_d_path": sum(x["t_d"] for x in segs), "segments": len(segs)}


def layer_changes(sec: Optional[dict]) -> list[tuple]:
    """The signal's layer changes along the route from its cross-section's via pieces (analysis/section.py lists a
    via's barrel piece by piece: F.Cu→In1.Cu, In1.Cu→In2.Cu, In2.Cu→B.Cu at one position): one (s_mm, from, to) per
    position, from the first piece's top layer to the last piece's bottom one."""
    by_s: dict = {}
    for s, a, b in (sec or {}).get("vias", ()):
        key = round(float(s), 3)
        by_s.setdefault(key, []).append((a, b))
    return [(s, pieces[0][0], pieces[-1][1]) for s, pieces in sorted(by_s.items())]


RETURN_LOW = 0.70             # the return under the route below this share somewhere: said so (tile, section) [A136]


def return_under(sec: Optional[dict], transfers_: list = (), route_xy: list = (), h_mm: float = 0.0,
                 full: Optional[dict] = None) -> Optional[dict]:
    """The return current under the route along it, from a cross-section in a narrow band (analysis/section.py: the
    return crossing each cut within ±half, per layer, in phase with the signal): the share at each station (all
    layers added) against the ideal one, the share a return spreading as 1/(1 + (x/h)²) under a trace h above its
    plane leaves in that band, (2/π)·atan(half/h) [Johnson 1993] (100 %: as under a perfect plane), its lowest away
    from the route's ends (within max(1 mm, 5 % of the length) of an end the ICs' own pins
    and return vias carry it, a step the section shows but that is not a gap), where, and the layer changes near it
    [A136], and the via or part carrying the return nearest to that spot (transfers_, with route_xy to place it on
    the board): where the return can cross to another plane or net there. {"s_mm", "share", "low" (below
    RETURN_LOW), "mean", "near" (the nearest layer change, or None), "nearest" ({"name", "distance_mm", "fraction"}
    or None)}."""
    if not sec or not len(sec.get("s_mm", ())):
        return None
    s = np.asarray(sec["s_mm"], float)
    ideal = 2 / math.pi * math.atan(sec["half_mm"] / h_mm) if h_mm > 0 else 1.0
    total = np.asarray(sec["I"]).real.sum(axis=0) / ideal
    length = float(sec.get("length_mm") or (s[-1] if len(s) else 0.0))
    end = max(1.0, 0.05 * length)
    inner = (s > end) & (s < length - end)
    if not inner.any():
        return None
    k = int(np.argmin(np.where(inner, total, np.inf)))
    vias = [(abs(v[0] - s[k]), v) for v in layer_changes(full or sec)]
    near = min(vias)[1] if vias else None
    nearest = None
    points = [t for t in transfers_ if t.get("kind") != "capacitance" and t.get("x") is not None]
    if points and route_xy:
        from .emission_split import _points_at, _polyline
        poly = _polyline(route_xy)
        if len(poly) >= 2:
            x, y = _points_at(poly, np.array([s[k]]))[0]
            t = min(points, key=lambda q: math.hypot(q["x"] - x, q["y"] - y))
            nearest = {"name": t["name"], "distance_mm": float(math.hypot(t["x"] - x, t["y"] - y)),
                       "fraction": float(t.get("fraction", 0.0))}
    return {"s_mm": float(s[k]), "share": float(total[k]), "low": bool(total[k] < RETURN_LOW),
            "mean": float(np.mean(total[inner])), "half_mm": float(sec["half_mm"]), "ideal": ideal,
            "near": {"s_mm": near[0], "from": near[1], "to": near[2]} if near is not None else None,
            "nearest": nearest}


def emission_split_of(setup, res) -> Optional[dict]:
    """The route's radiating moment split along it (emission_split.split_moment) at the fine model's solve nearest the
    worst harmonic, its largest stretches named by the layer changes there, and the gain of a 2x slower edge
    (edge_gain_db) [A135]; None without a solve or a worst harmonic."""
    from .emission_split import edge_gain_db, split_moment, top_stretches
    sols = setup.fine.ok() if setup.fine is not None else {}
    if not sols or res.worst is None:
        return None
    f = min(sols, key=lambda x: abs(math.log(x / res.worst["f"])))
    g0 = setup.fine.build.grids[0]
    try:
        sp = split_moment(setup.fine.exc.stack, setup.fine.exc.trace, sols[f], (g0.x0, g0.y0), res.route_xy)
    except (ValueError, IndexError, AttributeError):    # a model this cannot read: no split, the rest stands
        sp = None
    if sp is None:
        return None
    feats = [(s, f"the layer change {a}→{b}") for s, a, b in layer_changes(res.section)]
    ru = res.return_under
    if ru and ru["low"]:                  # where the return leaves the route (a slot or gap under it) [A136]
        feats.insert(0, (ru["s_mm"], "where the return leaves the route (a gap in its plane)"))
    feats += [(0.0, "the driver's end (its pin and return)"), (sp["length_mm"], "the receiver's end (its pin and "
                                                                                 "return)")]
    # the edge that shapes the spectrum's top: the faster of rise and fall (simulate._signal_harmonics' edge)
    edge = min(setup.spec.rise_time, setup.spec.fall_time or setup.spec.rise_time)
    sp.update(f=f, top=top_stretches(sp, feats), slower=edge_gain_db(res.emissions, edge))
    return sp


def ringing_period(e: dict) -> float:
    """The period (s) of a receiver edge's ringing: twice the time from its peak to the next minimum below the
    final level (0 when it does not ring)."""
    t, v = np.asarray(e["t"]), np.asarray(e["v"])
    m = e["metrics"]
    fin = m.get("v_final")
    k = int(np.argmax(v))
    if fin is None or k >= len(v) - 2:
        return 0.0
    after = v[k:] - fin
    below = np.nonzero(after < 0)[0]
    if not len(below):
        return 0.0
    j = k + int(below[0])
    j = j + int(np.argmin(v[j:j + max(len(v) // 4, 2)]))
    return 2 * float(t[j] - t[k])


def overshoot_text(res, e: dict, spec, a) -> str:
    """A signal_overshoot issue's message: the receiver's overshoot with the driver's real edge, and what damps it
    [A133]. A line electrically long for the edge (t_d > t_r / 6 [Johnson 1993], t_d its delay from the driver to the
    first part) that rings at its round trip (a period within 2-8 t_d) rings by reflection: a series resistance at
    the driver of Z0 in all (Z0 less the driver's and the series parts' already there) matches it. Otherwise it rings
    as a lumped LC: its damping ζ, read from the overshoot p (ζ = −ln p / √(π² + ln² p) [Ogata 2010]), grows in
    proportion to the series resistance, so R_total · DAMPED_ZETA / ζ brings it to about 10 %."""
    from ..components.values import format_si
    m = e["metrics"]
    p = (m["overshoot_pct"] or 0.0) / 100
    name = e["name"].split(": ", 1)[-1]
    t_r, which = e["t_r"], e.get("edge", "rising")
    head = (f"{name}: the driver's {format_si(float(f'{t_r:.3g}'), 's')} {which} edge "
            f"overshoots {m['overshoot_pct']:.0f} % at the receiver ("
            + (f"to {e['low'] - m['overshoot_pct'] / 100 * e['swing']:.2f} V, below its low level"
               if which == "falling" else f"peak {m['v_peak']:.2f} V")
            + f" on a {e['swing']:.3g} V swing)")
    r_drv = spec.driver_ohms if spec.driver_ohms is not None else a.driver_ohms
    r_now = r_drv + (res.series_ohms or 0.0)
    t_d = line_delay(res)
    period = ringing_period(e)
    if t_d > 0 and t_d > e["t_r"] / 6 and res.z0 and 2 * t_d <= period <= 8 * t_d:
        r_add = res.z0 - r_now
        fix = (f"about {r_add:.0f} Ω more in series at the driver (Z0 {res.z0:.0f} Ω in all; now {r_now:.0f} Ω)"
               if r_add > 1 else f"the series resistance is already Z0 ({r_now:.0f} Ω): a termination at the "
               "receiver instead")
        return (head + f"; the line is electrically long for the edge (t_d {format_si(float(f'{t_d:.3g}'), 's')}"
                f" > t_r/6) and rings at its round trip: by reflection. {fix[0].upper() + fix[1:]} matches it")
    if 0 < p < 1:
        zeta = -math.log(p) / math.sqrt(math.pi ** 2 + math.log(p) ** 2)
        r_new = r_now * DAMPED_ZETA / zeta
        ring = (f"its ringing ({format_si(float(f'{1 / period:.3g}'), 'Hz')}) is an LC's, not the line's round trip"
                if period > 0 else "it rings as an LC")
        return (head + f"; {ring} (damping ζ ≈ {zeta:.2f}): about "
                f"{r_new:.0f} Ω in series in all (now {r_now:.0f} Ω: driver and series parts) damps it to ~10 %, "
                "or less inductance in the path")
    return head


def finish_route(model: BoardModel, setup: RouteSetup) -> RouteResult:
    """Ideal reference, emissions, layer shares, transfers and Tier 2 issues from the solved frequencies."""
    config = model.config
    rules, a = config.rules, config.analysis
    res, spec, route = setup.res, setup.spec, setup.route
    fine = setup.fine.ok()
    spec_run = setup.spectrum_run
    spectral = spec_run.ok()
    if not fine or not spectral:
        res.error = "solver did not converge"
        return res
    res.solves = [_solve_row(f, s) for f, s in sorted(fine.items())]
    if setup.cavity is not None:
        res.cavity_solves = [_solve_row(f, s) for f, s in sorted(spectral.items())]
    f_ref = setup.f_ref or spec.freq
    s0 = fine.get(f_ref) or fine[min(fine)]

    # Ideal reference at f0 (inductive regime), on the fine grid
    try:
        ist = model.ideal_stack(route, setup.route_refs, setup.fine.build.bbox, setup.fine.build.d)

        def ideal_node(pad: Pad):
            """The ideal plane's node under a pad: the ideal layer nearest the pad's layer in z that has a node
            there."""
            for l in sorted(ist.names, key=lambda n: abs(model.z_phys[n] - model.z_phys[pad.layers[0]])):
                n = ist.node(l, *pad.position, IDEAL_NET, INJECT_FALLBACK_MM)
                if n:
                    return n
            raise SolverError(f"no ideal plane near {pad.pin}")

        nd, nr = ideal_node(setup.drv_ret), ideal_node(setup.rcv_ret)
        stats.label(ist.plane, "ideal reference", setup.spec.name)      # the run's solver statistics (stats.py)
        ideal = RouteExcitation(ist.plane, make_chain(route, ist, nd, nr, model.z_phys), nd, nr).solve(s0.f)
        res.ideal = {"f": s0.f, "L_nH": ideal.L_loop * 1e9, "m_mm2": _m(ideal) * 1e6, "layers": setup.route_refs}
        res.l_ratio = s0.L_loop / ideal.L_loop if ideal.L_loop > 0 else None
        # Don't credit near-perfect cancellation in the ideal (e.g. F.Cu/B.Cu halves of a route): compare
        # with at least the moment of a plain loop of the route's length at its reference height.
        m_ref = max(_m(ideal), route.length * setup.h_mm * 1e-6)
        res.m_excess_db = 20 * math.log10(_m(s0) / m_ref) if m_ref > 0 else None
    except SolverError as e:
        res.notes.append(f"ideal reference failed: {e}")

    # Loop moment per ampere across the band: the fine model's loop plus what plane capacitance adds
    fs, ms = band_moments(setup)
    if setup.cavity is not None:
        for row, m in zip(res.cavity_solves, ms):
            row["m_used_mm2"] = float(m) * 1e6        # what the emission estimate uses
        c0 = spectral.get(f_ref) or spectral[min(spectral)]
        bias = 20 * math.log10(_m(c0) / _m(s0)) if _m(s0) > 0 and _m(c0) > 0 else 0.0
        res.cavity["bias_db"] = bias
        if abs(bias) > 10:
            res.notes.append(f"the board-wide grid ({setup.cavity.build.d:.2f} mm) cannot resolve this route's "
                             f"return ({bias:+.0f} dB at {f_ref / 1e6:.4g} MHz); only its plane-capacitance "
                             "contribution is used")

    # Emission: current on the line per harmonic × loop moment per ampere
    freqs = setup.harmonics
    m_curve = moment_curve(setup, freqs, fs, ms)
    currents = setup.currents
    res.emissions = emission_table(freqs, currents, m_curve, a.limit_spec(), a.distance_m, a.ground_reflection,
                                   harmonic_of=res.band.get("harmonic_of"))
    # the plot names the limit and draws it from the standard itself (CISPR 32 class B, an RE102 curve, ...)
    res.limit_name, res.limit_spec = a.limit_text(), a.limit_spec()
    from ..emi.radiation import low_band_note
    low = low_band_note(res.emissions, a.limit_spec())  # harmonics below 30 MHz judged: what the estimate is [A131]
    compared = [r for r in res.emissions if r["margin_db"] is not None]
    mark_quasi_static(res, model.board)
    res.notes += band_notes(res)
    if low:
        res.notes.append(low)
    if compared:
        res.worst = min(compared, key=lambda r: r["margin_db"])
        res.unsolved = unsolved_band(setup.spectrum_run, max(r["f"] for r in compared))
    if setup.path is not None:
        res.path = path_summary(*setup.path, res.worst["f"] if res.worst else float(freqs[0]))
    if setup.response_fn is not None:
        res.responses = path_responses(setup, res.net, model)
        res.edges = receiver_edges(res.responses, setup.spec, res.path)
    res.line = line_properties(res, setup.spec, model.config)

    # Plane resonance: strongest rise of the loop moment over its low-frequency value
    if setup.cavity is not None and len(fs) > 1:
        k = int(np.argmax(ms))
        rise = 20 * math.log10(ms[k] / ms[0]) if ms[0] > 0 else 0.0
        if rise > 1.0:
            res.resonance = {"f": fs[k], "rise_db": rise, "pair": _top_plane_pair(spec_run.build, spectral[fs[k]])}
        if res.worst is not None:
            j = int(np.argmin(np.abs(freqs - res.worst["f"])))
            note = grid_sensitive_note(res.worst, float(m_curve[j]), float(ms[0]), rules.emi_margin_db,
                                       a.resolution)
            if note:
                res.notes.append(note)
            note = interpolated_worst_note(res.worst, fs, rules.emi_margin_db)
            if note:
                res.notes.append(note)
            note = unresolved_gaps_note(setup, config)
            if note:
                res.notes.append(note)

    # Maps and transfers from the fine model at the solved frequency nearest the worst harmonic. With the
    # board-wide model on, the fine model is only solved at f0: it is inductive, so its current pattern
    # hardly changes above a few MHz, and the frequency-dependent part comes from the board-wide model.
    target = res.worst["f"] if res.worst else max(fine)
    rep = fine[min(fine, key=lambda f: abs(math.log(f / target)))]
    res.map_frequency = rep.f
    # return statistics count the return copper only: a pour the route runs through carries the signal itself
    # (its current density still shows in the heatmap)
    own = set(route.nets)
    res.signal_nets = sorted(own)
    share = rep.layer_share(_return_masks(setup.fine.build, own))
    names = setup.fine.build.names
    res.layer_share = {n: float(s) for n, s in zip(names, share)}
    # the heat-consistent magnitude per copper width (node_field's copper=True, as the DC maps): the plain mean of a
    # node's strips cancels where the return current enters a plane and spreads (a stitching via's node read 0)
    # [VALIDATION_AUDIT round 5, ISSUE-12]
    res.sheet_current = {n: rep.sheet_current(k, setup.fine.build.d, True) for k, n in enumerate(names)}
    res.sheet_vectors = {n: tuple(v.astype(np.float32) for v in rep.sheet_vectors(k, setup.fine.build.d, True))
                         for k, n in enumerate(names)}
    res.terminal_vectors = terminal_vectors(setup.fine.build, rep)
    res.reference_layer = names[int(np.argmax(share))]
    res.section = route_section(rep, setup.fine.build, route, own, corridor_mm(setup.h_mm))
    pins = [setup.drv_ret.position, setup.rcv_ret.position]
    res.transfers = transfers(setup.fine.build, setup.fine.exc.stack, rep, route, pins, own)
    # the return under the route in a band of max(2h, 1.5 cells) (the section's ±5 mm corridor hid a detour 3.5 mm
    # aside), against the ideal spread's share in that band [A136]
    half = max(2 * setup.h_mm, 1.5 * setup.fine.build.d)
    res.return_under = return_under(route_section(rep, setup.fine.build, route, own, half), res.transfers,
                                    res.route_xy, setup.h_mm, res.section)
    res.emission_split = emission_split_of(setup, res)      # after the section and the return: it names them
    if setup.cavity is not None:
        crep = spectral[min(spectral, key=lambda f: abs(math.log(f / target)))]
        caps = [t for t in transfers(setup.cavity.build, setup.cavity.exc.stack, crep, route, pins)
                if t["kind"] == "capacitance"]
        # the 3D view's board-wide picture keeps the vias at the return pins: at a resonance they carry the current
        # circulating with the plane capacitance (the demo board's ICs' GND vias: 11.9x the signal current)
        res.board_maps = board_maps(setup.cavity.build, setup.cavity.exc.stack, crep,
                                    transfers(setup.cavity.build, setup.cavity.exc.stack, crep, route, []))
        # ties (a capacitor and its via in series carry the same current, to 1e-15) go to the one nearest the
        # route, then by name: sorting on the fraction alone let rounding noise pick the one the issue names
        res.transfers = sorted(res.transfers + caps, key=lambda t: (-round(t["fraction"], 6),
                                                                     t.get("distance_mm", 0.0), t["name"]))[:8]

    _route_issues(setup, rules, a)
    res.seconds = time.time() - setup.t_start
    return res


def quasi_static_limit(board: Board) -> Optional[dict]:
    """{"f": Hz, "size_mm", "epsilon_r"}: the frequency at which the board's longer outline side is QS_FRACTION of a
    wavelength in its densest dielectric, f = QS_FRACTION·c / (size·√εr) [A47] (100 mm of FR-4, εr 4.5: 354 MHz).
    Above it the board-wide model, whose partial inductances and capacitances are static [A1], leaves out the
    retardation across the board and the planes' radiation loss: its resonances are placed about right (the cells'
    L and C carry the standing wave) but their peaks are too high. None without an outline."""
    pts = [pt for poly in board.outline for pt in poly[0]]
    if not pts:
        return None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    size = max(max(xs) - min(xs), max(ys) - min(ys))
    if size <= 0:
        return None
    er = max((d.epsilon_r for d in board.stackup.dielectrics), default=4.5)
    from ..emi.radiation import C0
    return {"f": QS_FRACTION * C0 / (size * 1e-3 * math.sqrt(er)), "size_mm": size, "epsilon_r": er}


def band_top(config: Config, natural: float) -> tuple[float, dict]:
    """(the highest frequency to evaluate, the result's `band` record): the edge's own band (`natural`: a decade above
    its second corner [A6], or the ringing's reach), cut at analysis.max_frequency when that is set and lower. A cut
    band is not a passed one: band_notes says so and the plots grey it out."""
    cap = config.analysis.max_frequency
    top = natural if cap is None else min(natural, cap)
    return top, {"f_max": float(top), "natural": float(natural), "capped": bool(cap is not None and cap < natural)}


def mark_quasi_static(res: RouteResult, board: Board):
    """With the board-wide model (res.cavity): every emission row above quasi_static_limit gets "indicative": True,
    the band record its f_qs, and a note says what that means when any row lies there [A47]. A route's or hot loop's
    own loop is thin against the wavelength far higher (a long route's phase along it is in its current,
    emi.path.radiating_current [A103]): without the board-wide model nothing is marked."""
    qs = quasi_static_limit(board) if res.cavity else None
    if qs is None:
        return
    res.band["f_qs"] = qs["f"]
    above = [r for r in res.emissions if r["f"] > qs["f"]]
    for r in above:
        r["indicative"] = True
    if above:
        res.notes.append(f"above {qs['f'] / 1e6:.0f} MHz the board ({qs['size_mm']:.0f} mm, εr {qs['epsilon_r']:g}) is "
                         f"more than a quarter wavelength across: the board-wide model's static fields leave out the "
                         "retardation across it and the planes' radiation loss, so the emissions there are indicative "
                         "upper bounds (resonances about where they are, their peaks too high)")


def indicative_text(worst: Optional[dict]) -> str:
    """What an emission issue adds when its worst harmonic lies in the indicative band (mark_quasi_static)."""
    if not worst or not worst.get("indicative"):
        return ""
    return "; above the board's quasi-static range: an indicative upper bound"


def resonance_text(res: RouteResult, r: dict) -> str:
    """What a plane_resonance issue adds when its resonance lies above the board's quasi-static limit [A47]."""
    f_qs = res.band.get("f_qs")
    return "; above the board's quasi-static range: an indicative upper bound" if f_qs and r["f"] > f_qs else ""


def band_notes(res: RouteResult) -> list[str]:
    """The note for a band cut by analysis.max_frequency: nothing above it was computed (not passed)."""
    b = res.band
    if not b.get("capped"):
        return []
    return [f"evaluated up to {b['f_max'] / 1e6:.4g} MHz (analysis.max_frequency); the edge's spectrum reaches "
            f"{b['natural'] / 1e6:.4g} MHz: nothing above {b['f_max'] / 1e6:.4g} MHz was computed, so it is not "
            "checked against the limit"]


def interpolated_worst_note(worst: dict, fs: list, warn_db: float) -> Optional[str]:
    """A note when the worst emission is not a solved value: no solve of the board-wide model within ±WORST_SOLVED_LOG
    of it (the budget and its WORST_EXTRA solves spent), so its moment is interpolated between the solves around it
    and a resonance between them is not excluded (ISSUE-32). Only near the warning level (as REFINE_MARGIN_DB)."""
    f = worst["f"]
    if worst["margin_db"] > warn_db + REFINE_MARGIN_DB or not fs:
        return None
    if min(abs(math.log(f / x)) for x in fs) <= WORST_SOLVED_LOG:
        return None
    lo = max((x for x in fs if x < f), default=None)
    hi = min((x for x in fs if x > f), default=None)
    where = (f"between the solves at {lo / 1e6:.4g} and {hi / 1e6:.4g} MHz" if lo and hi else "beyond the last solve")
    return (f"the worst emission ({f / 1e6:.4g} MHz, margin {worst['margin_db']:+.1f} dB) is interpolated {where}: a "
            "resonance there would be missed; raise analysis.max_solves to solve the band more finely")


def unresolved_gaps_note(setup: RouteSetup, config: Config) -> Optional[str]:
    """A note when the solve budget (analysis.max_solves) ended the board-wide model's refinement while gaps near the
    limit were still uncertain (next_frequencies would split them with more solves): between their ends the moment
    is interpolated, and a resonance there would be missed (ISSUE-32). None when the refinement ended by itself."""
    run, n = setup.spectrum_run, config.analysis.max_solves
    if run is None or run is not setup.cavity or len(run.sols) < n:
        return None
    left = next_frequencies(setup, run, len(run.sols) + 10 ** 6, config, 10 ** 6, gaps_only=True)
    if not left:
        return None
    where = ", ".join(f"{f / 1e6:.4g}" for f in sorted(left)[:4]) + (" …" if len(left) > 4 else "")
    return (f"the solve budget (analysis.max_solves: {n}) ended with {len(left)} gap(s) near the limit not resolved "
            f"(around {where} MHz): the moment there is interpolated and a resonance would be missed; raise "
            "analysis.max_solves to solve them")


def grid_sensitive_note(worst: dict, m_worst: float, m_low: float, warn_db: float, resolution: float = 1.0
                        ) -> Optional[str]:
    """A note when the worst emission comes from a board-wide plane resonance above GRID_SENSITIVE_F (the loop
    moment per ampere there, m_worst, at least GRID_SENSITIVE_RISE_DB over its low-frequency value m_low) and its
    margin is within GRID_SENSITIVE_DB of the warning level: on refboard (6 layers) such peaks changed by
    several dB between the 1x, 2x and 4x grids (two resonances near each other reinforce on one grid and not on
    the next; ARCHITECTURE "Board-wide resonances above 1 GHz"). The threshold was 1 GHz; since the strips carry
    their copper's width (2026-10-18) the 1x grid places refboard's largest mode (F.Cu/In1) at 940 MHz, where 2x and 4x
    have it at 1020, and the grids disagree from ~620 MHz up (they agree within 0.5 dB at 540-580 MHz), so 600 MHz.
    Where to check (the 8x and 16x runs, 2026-10-18 / 19): 4x and 8x agree within 0.8 dB rms at 0.5-1 GHz, so the
    note asks for 4x and none is given from 4x on below GRID_CHECK_F. Above it the grids keep differing point by point
    (4x/8x 2.9, 8x/16x 2.3 dB rms: sharp resonances a few per cent apart in frequency), but the band's worst margin
    moves about ±2 dB around its value from 4x on, 8x no closer to 16x than 4x is (+14.1 / +17.6 / +15.8 dB): so 4x
    there too, and from 4x on the note gives that uncertainty (GRID_ABOVE_DB)."""
    if worst is None or worst.get("margin_db") is None or worst["f"] < GRID_SENSITIVE_F or m_low <= 0 or m_worst <= 0:
        return None
    rise = 20 * math.log10(m_worst / m_low)
    if rise < GRID_SENSITIVE_RISE_DB or worst["margin_db"] > warn_db + GRID_SENSITIVE_DB:
        return None
    target = 4.0
    head = (f"the worst emission ({worst['f'] / 1e6:.4g} MHz, margin {worst['margin_db']:+.1f} dB) comes from a "
            f"plane resonance above {GRID_SENSITIVE_F / 1e6:g} MHz ({rise:+.0f} dB over the loop's low-frequency "
            f"value)")
    if resolution < target:
        return (f"{head}: on a coarse grid such a peak can sit several per cent off in frequency and several dB off "
                f"in height. Check it at {target:g}x resolution (Preferences, or --resolution)")
    if worst["f"] < GRID_CHECK_F:
        return None
    return (f"{head}: above {GRID_CHECK_F / 1e9:g} GHz such a peak's height moved by about ±{GRID_ABOVE_DB:g} dB "
            f"between the 4x, 8x and 16x grids on a test board, so read its margin to within that")


def unsolved_band(run: ModelRun, f_limit: float) -> Optional[dict]:
    """{"from", "failed"} when a solve above every solved frequency failed and harmonics up to f_limit lie above the
    last solved one: there the loop moment is held at its last value (_interp_loglog), so a plane resonance in that
    band would be missed and the margin there is not a result."""
    ok = run.ok()
    if not ok:
        return None
    top = max(ok)
    above = [f for f, s in run.sols.items() if s is None and f > top]
    if not above or top >= f_limit:
        return None
    return {"from": top, "failed": min(above)}


def unsolved_issue(setup, rules, who: str, loc, layer: str, key: str):
    """The band_unsolved warning for setup.res.unsolved."""
    u = setup.res.unsolved
    if u is None:
        return
    setup.issue(rules, "band_unsolved",
                f"{who}: the solver did not converge at {u['failed'] / 1e6:.4g} MHz; above {u['from'] / 1e6:.4g} MHz "
                "the emission is held at its value there, so a plane resonance in that band would be missed: "
                "simulate again at another resolution (Preferences)", loc, layer=layer, key=key, details=dict(u))


def _solve_row(f: float, s: Solution) -> dict:
    """One solve as a report row: frequency, loop L and R, |m| in mm^2, GMRES iterations."""
    return {"f": f, "L_nH": s.L_loop * 1e9, "R_ohm": s.Z_loop.real, "m_mm2": _m(s) * 1e6, "iterations": s.iterations}


def _route_issues(setup: RouteSetup, rules, a):
    """A route's Tier 2 issues: a return detour (loop inductance against the ideal reference), a plane resonance
    raising the loop moment, an unsolved part of the band, and the emission margin."""
    res, route = setup.res, setup.route
    mid = route.segments[len(route.segments) // 2] if route.segments else None
    loc = mid.start if mid else route.driver.position
    key_base = f"{route.driver.pin}->{route.receiver.pin}"
    if res.l_ratio is not None and res.l_ratio >= rules.detour_warning:
        sev = "error" if res.l_ratio >= rules.detour_error else "warning"
        peak = _peak_detour(res)
        top = next(iter(point_transfers(res.transfers)), None)
        via_note = (f"; largest layer/net transfer through {top['name']} ({top['fraction'] * 100:.0f} %, "
                    f"{top['distance_mm']:.1f} mm from the route)") if top else ""
        setup.issue(rules, "return_detour",
                    f"{route.driver.pin}→{route.receiver.pin}: loop inductance {res.solves[0]['L_nH']:.2f} nH is "
                    f"{res.l_ratio:.2f}× the ideal {res.ideal['L_nH']:.2f} nH"
                    + (f"; loop moment {res.m_excess_db:+.1f} dB vs reference" if res.m_excess_db is not None else "")
                    + via_note, peak[1] if peak else loc, severity=sev,
                    layer=peak[0] if peak else res.reference_layer, key=f"detour:{key_base}",
                    details={"l_ratio": res.l_ratio, "m_excess_db": res.m_excess_db})
    if res.resonance and res.resonance["rise_db"] >= rules.resonance_db:
        r = res.resonance
        pair = f" between {r['pair'][0]} and {r['pair'][1]}" if r.get("pair") else ""
        setup.issue(rules, "plane_resonance",
                    f"{route.driver.pin}→{route.receiver.pin}: the loop moment rises {r['rise_db']:+.1f} dB at "
                    f"{r['f'] / 1e6:.4g} MHz over its value at {(setup.f_ref or setup.spec.freq) / 1e6:.4g} MHz: a plane-pair "
                    f"resonance{pair} is excited by this net's return current{resonance_text(res, r)}", loc,
                    layer=r["pair"][0] if r.get("pair") else res.reference_layer, key=f"resonance:{key_base}",
                    details=dict(r))
    unsolved_issue(setup, rules, f"{route.driver.pin}→{route.receiver.pin}", loc, res.reference_layer,
                   f"unsolved:{key_base}")
    # each receiver's rising edge, and its falling edge where fall_time differs (mirrored: the same overshoot
    # below the low level); the worst of them
    cands = [e for e in res.edges if not e.get("unlimited")]
    cands += [{**e, "metrics": e["fall"]["metrics"], "t_r": e["fall"]["t_r"], "edge": "falling"}
              for e in res.edges if e.get("fall") and not e.get("unlimited")]
    worst_edge = max(cands, key=lambda e: e["metrics"].get("overshoot_pct") or 0.0, default=None)
    if worst_edge and (worst_edge["metrics"].get("overshoot_pct") or 0.0) > rules.signal_overshoot_pct:
        setup.issue(rules, "signal_overshoot", overshoot_text(res, worst_edge, setup.spec, a), loc,
                    layer=res.reference_layer, key=f"overshoot:{key_base}",
                    details={k: worst_edge["metrics"].get(k) for k in ("overshoot_pct", "v_peak", "rise",
                                                                       "settling")})
    if res.worst is not None and res.worst["margin_db"] < rules.emi_margin_db:
        w = res.worst
        sev = "error" if w["margin_db"] < 0 else "warning"
        setup.issue(rules, "emi_margin",
                    f"{route.driver.pin}→{route.receiver.pin}: estimated {w['e_dbuv']:.1f} dBµV/m at "
                    f"{w['f'] / 1e6:.4g} MHz ({w['distance_m']:g} m) vs {a.limit_text()} limit "
                    f"{w['limit_dbuv']:.1f} dBµV/m (margin {w['margin_db']:+.1f} dB){indicative_text(w)}", loc,
                    severity=sev, layer=res.reference_layer, key=f"emi:{key_base}",
                    details={**{k: w[k] for k in ("f", "e_dbuv", "limit_dbuv", "margin_db")},
                             "indicative": bool(w.get("indicative"))})


def _interp_loglog(f, fs, vs):
    """Interpolate positive values vs at fs to f linearly in log-log (exact for power laws, the usual shape of a
    transfer or moment between resonances [A22]); one point: a constant."""
    fs = np.asarray(fs, float)
    vs = np.maximum(np.asarray(vs, float), 1e-30)
    if len(fs) == 1:
        return np.full_like(np.asarray(f, float), vs[0])
    return np.exp(np.interp(np.log(f), np.log(fs), np.log(vs)))


def make_chain(route: Route, st: StackBuild, n_drv, n_rcv, z_phys) -> list[TraceSegment]:
    """The signal loop from the driver's return node, along the route, to the receiver's return node, every
    step a filament with a known current (used where pours are not solved copper, e.g. the ideal reference)."""
    return _chain(route, st, n_drv, n_rcv, z_phys, pours=False)[0]


def make_chain_with_pours(route: Route, st: StackBuild, n_drv, n_rcv, z_phys):
    """Like make_chain, but a stretch of the route through pours of its own net (pour segments and the vias
    between them) is left to the solved copper: the filaments stop where the route enters the pour and resume
    where it leaves it, and the pour carries the current in between, spread over its width and all its
    stitching vias. Returns (chain, sections), sections = [(node in, node out)]: the grid nodes of the pour where
    the current enters and leaves it (the filaments run exactly to them, so the loop stays closed)."""
    return _chain(route, st, n_drv, n_rcv, z_phys, pours=True)


def _chain(route: Route, st: StackBuild, n_drv, n_rcv, z_phys, pours: bool):
    """make_chain / make_chain_with_pours: the closed filament path from the driver's return node up to the
    driver pad, along every route step (segments and vias at their layers' heights), to the receiver pad and
    down to its return node."""
    g0 = st.grids[0]

    def P(x, y, z):
        """A board point (mm) at height z (m) as a solver point (m, relative to the grid's node (0, 0))."""
        return np.array([(x - g0.x0) * 1e-3, (y - g0.y0) * 1e-3, z])

    chain: list[TraceSegment] = []
    sections = []

    def add(a, b, w=0.2e-3):
        """Append a filament from a to b of width w (a zero-length one is dropped)."""
        if np.linalg.norm(b - a) > 1e-12:
            chain.append(TraceSegment(a, b, w))

    def at_node(n):
        """A model node's solver position."""
        x, y = g0.xy(*n[1:])
        return P(x, y, st.z[n[0]])

    snap = max(1.5 * st.d, 0.5)
    # from the driver's return node in the plane, up to the driver pad's layer, across to the pad
    dx, dy = g0.xy(*n_drv[1:])
    rx, ry = g0.xy(*n_rcv[1:])
    dl, rl = route.driver.layers[0], route.receiver.layers[0]
    add(P(dx, dy, st.z[n_drv[0]]), P(dx, dy, z_phys[dl]))
    cur = P(dx, dy, z_phys[dl])
    add(cur, P(*route.driver.position, z_phys[dl]))
    cur = P(*route.driver.position, z_phys[dl])
    steps = route.steps
    k = 0
    while k < len(steps):
        s = steps[k]
        if pours and isinstance(s, RouteSegment) and s.kind == "zone" and _net_is_solved(st, s.net, s.layer):
            last, j = k, k + 1
            while j < len(steps):
                nxt = steps[j]
                if isinstance(nxt, RouteSegment) and nxt.kind == "zone" and nxt.net == s.net:
                    last = j
                elif not isinstance(nxt, RouteVia):
                    break
                j += 1
            end = steps[last]
            na, nb = st.node(s.layer, *s.start, s.net, snap), st.node(end.layer, *end.end, s.net, snap)
            if na is not None and nb is not None:
                entry, exit_ = P(*s.start, z_phys[s.layer]), P(*end.end, z_phys[end.layer])
                add(cur, entry)                              # up to where the route enters the pour,
                add(entry, at_node(na))                      # into its copper at the grid node,
                sections.append((na, nb))                    # the pour carries the current from there
                add(at_node(nb), exit_)                      # to where the route leaves it
                cur = exit_
                k = last + 1
                continue
            # the pour's copper is not in the model where the route enters or leaves it (a neck narrower than the
            # grid resolves): this stretch along the route's own steps, as without pours, rather than failing the
            # route (the user's phase-voltage path to its second receiver, 2026-11-03: "no result")
            note = (f"the {s.net} pour is too narrow for the model's grid where the route enters or leaves it: that "
                    "stretch is modelled along the route's copper, not spread over the pour")
            if note not in route.notes:
                route.notes.append(note)
        if isinstance(s, RouteSegment):
            a, b = P(*s.start, z_phys[s.layer]), P(*s.end, z_phys[s.layer])
            add(cur, a)
            add(a, b, s.width * 1e-3)
            cur = b
        elif isinstance(s, RouteVia):
            a, b = P(*s.position, z_phys[s.from_layer]), P(*s.position, z_phys[s.to_layer])
            add(cur, a)
            add(a, b, max(s.drill, 0.2) * 1e-3)
            cur = b
        k += 1
    end_pad = P(*route.receiver.position, z_phys[rl])
    add(cur, end_pad)
    add(end_pad, P(rx, ry, z_phys[rl]))
    add(P(rx, ry, z_phys[rl]), P(rx, ry, st.z[n_rcv[0]]))
    return chain, sections


def _net_is_solved(st: StackBuild, net: str, layer: str) -> bool:
    """Is this net's copper part of the solved model on that layer?"""
    if layer not in st.names:
        return False
    return net in (st.grids[st.names.index(layer)].nets or [])


def _pour_injections(st: StackBuild, sections) -> list:
    """+1 A where the route enters a pour, -1 A where it leaves it (nodes of the pour's own net)."""
    out = []
    for na, nb in sections:
        if na != nb:
            out += [(na, 1.0), (nb, -1.0)]
    return out


def _top_plane_pair(st: StackBuild, sol: Solution) -> Optional[tuple[str, str]]:
    """The plane pair carrying the most displacement current in a solution (the resonating cavity), or None."""
    plane = st.plane
    if not plane.ncap or not len(sol.I_cap):
        return None
    cu = plane.cap[:, :2].astype(int)
    best, best_v = None, 0.0
    for k, l in {(int(a), int(b)) for a, b in cu}:
        sel = (cu[:, 0] == k) & (cu[:, 1] == l)
        v = float(np.abs(sol.I_cap[sel]).sum())
        if v > best_v:
            best, best_v = (st.names[k], st.names[l]), v
    return best


def _return_masks(st: StackBuild, own: set[str]) -> list:
    """Per layer (x strips, y strips): True where a strip belongs to a return net, False for the route's own
    copper (pours it runs through)."""
    masks = []
    for g in st.grids:
        ids = [k for k, n in enumerate(g.nets or []) if n in own]
        lab = g.label if g.label is not None else np.zeros((g.nx, g.ny), int)
        mine = np.isin(lab, ids) if ids else np.zeros(lab.shape, bool)
        masks.append((~mine[:-1, :], ~mine[:, :-1]))
    return masks


def transfers(st: StackBuild, plane: PlaneStack, sol: Solution, route: Optional[Route], return_pins: list,
              own: Optional[set] = None) -> list[dict]:
    """Vias, parts and plane capacitance that carry return current between layers or nets, biggest first.

    One entry per via/part (its layer pairs merged) and per capacitively coupled plane pair (net displacement
    current). Vias at the return pins themselves are left out: every return current has to pass them. So are
    vias of the route's own nets (`own`): in a pour they carry the signal, not its return.

    A plane-pair entry is spread over the whole pair ("distributed": its x/y are only the current-weighted
    centre) and is taken at the solution's frequency ("f"). Its fraction can exceed 1: KCL holds, so at a
    resonance of the plane capacitance with the vias joining the planes, the displacement current and the vias'
    current circulate in antiphase, each several times the signal current (tools/dev/transfer_check.py; the demo
    board: 12.9 A per A across In1-In2 at 1.45 GHz, 11.9 A back through the vias)."""
    route_lines = MultiLineString([LineString([s.start, s.end]) for s in route.segments if s.start != s.end]) \
        if route is not None and route.segments else None
    merged: dict[str, dict] = {}
    part_sum: dict[str, complex] = {}       # a part spread over parallel branches (part_pairs): their currents add
    joint_sum: dict[tuple, complex] = {}    # a via's or pin's joints (add_pin): add up per layer pair
    centre = {}                             # and are reported at the via's centre, not at one joint on its ring
    for _, name, _, gx, gy, _, _ in via_groups(st, plane.branches):
        centre.setdefault(name, (gx, gy))
    for b, cur in zip(plane.branches, sol.I_branch):
        frac = float(abs(cur))
        if b.kind == "part":
            part_sum[b.name] = part_sum.get(b.name, 0j) + complex(cur)
            frac = abs(part_sum[b.name])
        elif b.kind == "via":
            key = (b.name, b.a[0], b.b[0])
            joint_sum[key] = joint_sum.get(key, 0j) + complex(cur)
            frac = abs(joint_sum[key])
        x, y = centre[b.name] if b.kind == "via" else st.xy(b.a)
        if b.kind in ("track", "bond", "sheet"):    # a piece of track on one layer, a part's solder joint or terminal: no
            continue                          # transfer between layers or nets of its own
        if b.kind == "via" and any(math.dist((x, y), p) < 1.0 for p in return_pins):
            continue
        if b.kind == "via" and own and st.grids[b.a[0]].net_at(b.a[1:]) in own:
            continue
        layers = sorted({st.names[b.a[0]], st.names[b.b[0]]}, key=st.names.index)
        t = merged.get(b.name)
        if t is None:
            dist = route_lines.distance(Point(x, y)) if route_lines is not None else 0.0
            merged[b.name] = {"name": b.name, "kind": b.kind, "layers": layers, "x": x, "y": y,
                              "fraction": frac, "distance_mm": float(dist)}
        else:
            t["fraction"] = frac if b.kind == "part" else max(t["fraction"], frac)
            t["layers"] = sorted(set(t["layers"]) | set(layers), key=st.names.index)
    if plane.ncap and len(sol.I_cap):
        cu = plane.cap[:, :4].astype(int)
        for k, l in sorted({(int(a), int(b)) for a, b in cu[:, :2]}):
            sel = (cu[:, 0] == k) & (cu[:, 1] == l)
            I = sol.I_cap[sel]
            net = abs(I.sum())
            if net < 0.02:
                continue
            wts = np.abs(I)
            gx, gy = st.grids[0].xy(cu[sel, 2], cu[sel, 3])
            x, y = float((gx * wts).sum() / wts.sum()), float((gy * wts).sum() / wts.sum())
            dist = route_lines.distance(Point(x, y)) if route_lines is not None else 0.0
            name = f"plane capacitance {st.names[k]}–{st.names[l]}"
            merged[name] = {"name": name, "kind": "capacitance", "layers": [st.names[k], st.names[l]], "x": x,
                            "y": y, "fraction": float(net), "distance_mm": float(dist), "distributed": True,
                            "f": float(sol.f)}
    out = [t for t in merged.values() if t["fraction"] >= 0.01]        # every carrier (the maps can show fewer)
    # biggest first; equal shares (symmetric vias) by name, so the order does not depend on the dict's history
    out.sort(key=lambda t: (-t["fraction"], t["name"]))
    return out


def board_maps(st: StackBuild, plane: PlaneStack, sol: Solution, board_transfers: list[dict]) -> dict:
    """The board-wide model's picture at one frequency, for the 3D view (report/view3d.py): per layer |K| and
    (Kx, Ky) at the solution's dominant phase (A/m per A of signal), per plane pair the displacement current
    density between the two planes at the same phase (A/m² per A, + = from the upper plane to the lower), and the
    vias and parts that carry current between layers there. All layers share one grid (the board's)."""
    d = st.d
    rot = np.exp(-1j * sol.dominant_phase())
    out = {"f": float(sol.f), "layers": list(st.names), "grids": dict(zip(st.names, st.grids)),
           "sheet_current": {n: sol.sheet_current(k, d, True).astype(np.float32) for k, n in enumerate(st.names)},
           "sheet_vectors": {n: tuple(v.astype(np.float32) for v in sol.sheet_vectors(k, d, True))
                             for k, n in enumerate(st.names)},
           "displacement": {}, "transfers": point_transfers(board_transfers)}
    if plane.ncap and len(sol.I_cap):
        cu = plane.cap[:, :4].astype(int)
        cell = (d * 1e-3) ** 2
        for k, l in sorted({(int(a), int(b)) for a, b in cu[:, :2]}):
            sel = (cu[:, 0] == k) & (cu[:, 1] == l)
            m = np.zeros(st.grids[0].node.shape, np.float32)
            m[cu[sel, 2], cu[sel, 3]] = (sol.I_cap[sel] * rot).real / cell
            out["displacement"][(st.names[k], st.names[l])] = m
    return out


def layer_crossing(plane: PlaneStack, sol: Solution, k: int) -> tuple[complex, complex]:
    """(displacement current, via/part current) flowing from plane layers 0..k down to layers k+1.. (per A of
    signal). By KCL their sum is what the injections above the cut put in: 1 for a return that changes from an
    upper to a lower plane, 0 for one that stays above."""
    cap = complex(0)
    if plane.ncap and len(sol.I_cap):
        up, lo = plane.cap[:, 0].astype(int), plane.cap[:, 1].astype(int)
        cap = complex(sol.I_cap[(up <= k) & (lo > k)].sum())
    via = complex(0)
    for b, cur in zip(plane.branches, sol.I_branch):
        if b.a[0] <= k < b.b[0]:
            via += cur
        elif b.b[0] <= k < b.a[0]:
            via -= cur
    return cap, via


def point_transfers(transfers: list[dict]) -> list[dict]:
    """The transfers through a via, pad or part, biggest first: the "main transfer" of a route. A plane pair's
    displacement current is spread over the pair, not at one place."""
    return [t for t in transfers if t.get("kind") != "capacitance"]


def displacement(transfers: list[dict]) -> Optional[dict]:
    """The largest plane-pair displacement current among the transfers, or None."""
    return next((t for t in transfers if t.get("kind") == "capacitance"), None)


def _peak_detour(res: RouteResult) -> Optional[tuple[str, tuple[float, float]]]:
    """(layer, location) of the strongest plane current far from the route: where the detour is."""
    import shapely
    if not res.route_xy:
        return None
    lines = MultiLineString([LineString(pts) for _, pts in res.route_xy if len(pts) >= 2])
    best = None
    for layer, K in res.sheet_current.items():
        g = res.layer_grids[layer]
        if K.max() <= 0:
            continue
        ii, jj = np.nonzero(0.05 * K.max() < K)
        X, Y = g.xy(ii, jj)
        dist = shapely.distance(shapely.points(X, Y), lines)
        score = K[ii, jj] * dist * res.layer_share.get(layer, 0.0)
        k = int(np.argmax(score))
        if dist[k] >= 3 * max(res.height_mm, g.d) and (best is None or score[k] > best[0]):
            best = (score[k], layer, (float(X[k]), float(Y[k])))
    return (best[1], best[2]) if best else None


# --------------------------------------------------------------------------- all nets
def solver_threads(config: Config) -> int:
    """analysis.threads: a number, or "auto" = the physical cores (half the logical ones), at most MAX_THREADS."""
    t = getattr(config.analysis, "threads", "auto")
    if isinstance(t, (int, float)) and t >= 1:
        return int(t)
    if getattr(config.analysis, "all_cores", False):
        return max(1, (os.cpu_count() or 2) // 2)          # "Use all cores": every physical core
    return max(1, min(MAX_THREADS, (os.cpu_count() or 2) // 2))


def refine_width(config: Config, threads: int, runs: int) -> int:
    """How many frequencies each refining run takes per round: 1 (the default: exactly the sequence one thread
    would choose, the same result on every machine), or with analysis.all_cores ("Use all cores", the user: "make it
    an opt-in") enough to keep `threads` busy with `runs` runs refining, at most ALL_CORES_K. Refining several gaps
    at once once spent the budget elsewhere and missed a resonance peak on the real board, so solve_setups raises
    the budget by the same factor: the extra frequencies come on top."""
    if not getattr(config.analysis, "all_cores", False):
        return 1
    return max(1, min(ALL_CORES_K, threads // max(1, runs)))


FILL_PER_UNKNOWN = peec.FILL_PER_UNKNOWN       # SuperLU fill per branch unknown until measured [A38]
MEMORY_SHARE = 0.8                              # of the available memory the parallel solves may plan with
DC_LIKE_HZ = 1e3                                # a model solved at or below this before any solve of it was
                                                # measured plans GMRES_FIRST_ROWS basis rows (a DC path: 1-2
                                                # iterations on refboard at 8x, docs/SPEED.md 4.3)
BASIS_MARGIN = 1.5                              # the basis planned for this many times a model's most iterations


def factor_bytes(stack: PlaneStack) -> int:
    """About the memory one factorisation of this model takes: its fill, as SuperLU commits it (measured once the
    model has one: peec.lu_bytes)."""
    return peec.lu_bytes(stack)


def basis_rows(stack: PlaneStack, f: Optional[float] = None) -> int:
    """The GMRES basis rows a solve of this model plans for: the basis grows from GMRES_FIRST_ROWS by doubling up to
    the restart length (peec._gmres), so the rows its most iterations so far needed (`its_max`, times BASIS_MARGIN:
    another frequency may take more); before any solve of it, GMRES_FIRST_ROWS for a solve at or below DC_LIKE_HZ
    (a resistive DC path converges in a few iterations) and the full restart length otherwise. It was always the
    full length before 2026-10-25: a DC model of 5.3 M unknowns planned 8.6 GB of basis for solves of 1-2
    iterations (docs/SPEED.md 4.3)."""
    n = stack.nb + stack.n_nodes
    full = gmres_restart(n) + 1
    its = getattr(stack, "its_max", 0)
    if its:
        want = BASIS_MARGIN * its + 1
    elif f is not None and f <= DC_LIKE_HZ:
        want = GMRES_FIRST_ROWS
    else:
        return full
    rows = GMRES_FIRST_ROWS
    while rows < want and rows < full:
        rows *= 2
    return min(rows, full)


def solve_bytes(stack: PlaneStack, f: Optional[float] = None) -> int:
    """About the memory one solve of this model (at f, when known) needs on top of the model itself: a
    factorisation being made (its fill, as the platform counts it: peec.lu_bytes) and the GMRES basis (basis_rows;
    single precision when the compiled Gram-Schmidt is there, peec._Basis32Vectors), and a dozen work vectors."""
    n = stack.nb + stack.n_nodes
    per_row = 8 if peec._gs_kernels() is not None else 16
    return int(factor_bytes(stack) + basis_rows(stack, f) * n * per_row + 12 * n * 16)


def run_bytes(run) -> int:
    """solve_bytes for a run's solves (its highest planned frequency: a DC run's are all DC)."""
    planned = getattr(run, "planned", None)
    return solve_bytes(run.exc.stack, max(planned) if planned else None)


def _stacks_of(run) -> list:
    """The stacks a run's solves touch: its own, and the base of a derived one (whose factorisations it uses)."""
    st = run.exc.stack
    return [st] if st._base is None else [st, st._base]


def kept_bytes(runs: list) -> int:
    """The factorisation memory runs [(setup, run)] keep while they are solved: per base model OPERATOR_CACHE
    factorisations, or as many as the distinct frequencies its runs plan when none of them refines (a DC model:
    one); none for a derived model (its solves update its base's factorisations, PlaneStack.with_branches)."""
    freqs: dict[int, set] = {}
    refines: set[int] = set()
    bases: dict[int, PlaneStack] = {}
    for s, r in runs:
        st = r.exc.stack if r.exc.stack._base is None else r.exc.stack._base
        bases[id(st)] = st
        freqs.setdefault(id(st), set()).update(getattr(r, "planned", None) or ())
        if r is getattr(s, "spectrum_run", None) or r is getattr(s, "cond", None):
            refines.add(id(st))
    return sum(factor_bytes(st) * (peec.OPERATOR_CACHE if k in refines or not freqs[k]
                                   else min(peec.OPERATOR_CACHE, len(freqs[k])))
               for k, st in bases.items())


def solve_groups(runs: list, threads: int, available: Optional[int], admitted: bool = False) -> list[list]:
    """The runs [(setup, run)] in groups solved one after the other, so that the factorisations alive at once fit
    in MEMORY_SHARE of the available memory: one group (everything together, as before) when they fit or the
    available memory is unknown.

    A group is made of whole components: runs that share a model (a stack, or the base of a derived one) are never
    split, so every model sees the same rounds as when everything is solved together and every number stays the
    same (a run's refinement depends only on its own model's solutions and its setup's planned ones). The
    components with a board-wide model (shared by every route and stage) come last: their refinement weighs the
    route and stage models' planned solves (band_moments, the ringing). Peak per group: the factorisations its
    models keep (held: OPERATOR_CACHE per model, one for a model solved at one frequency only, none of its own for a
    derived model, whose solves are low-rank updates of its base's), plus the solves in flight: `threads` of the
    largest, or one when each round's solves are admitted by memory (`admitted`: solve_setups' Admission keeps the
    rest within the memory then available). Until 2026-10-25 every model counted OPERATOR_CACHE and four in flight:
    refboard's job B at 8x ran as 13 groups one after the other on the M2 (docs/SPEED.md 5.2)."""
    if available is None or len(runs) < 2:
        return [runs]
    parent: dict[int, int] = {}

    def root(k: int) -> int:
        """Union-find: a stack's component representative (with path halving)."""
        while parent.setdefault(k, k) != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k
    for _, r in runs:
        ids = [id(x) for x in _stacks_of(r)]
        for k in ids[1:]:
            parent[root(k)] = root(ids[0])
    comps: dict[int, list] = {}
    for s, r in runs:
        comps.setdefault(root(id(r.exc.stack)), []).append((s, r))
    boardwide = lambda c: any(r is s.cavity for s, r in c)                                   # noqa: E731
    own = lambda c: any(r is getattr(s, "fine", None) for s, r in c)                         # noqa: E731
    refining = lambda c: any(r is getattr(s, "cond", None) for s, r in c)                   # noqa: E731
    # the setups' own models first (a stage's conducted refinement weighs the ringing its hot loop's planned solves
    # give: planned_solved), then the refining conducted bands together (in one group they refine side by side, not
    # one stage after the other: refboard's job B, docs/SPEED.md 5.2), then the rest; the board-wide model last
    rank = lambda c: 3 if boardwide(c) else 0 if own(c) else 1 if refining(c) else 2        # noqa: E731
    order = sorted(comps.values(), key=rank)            # stable: the runs' own order within a rank

    held = kept_bytes
    in_flight = (1 if admitted else threads) * max(run_bytes(r) for _, r in runs)
    room = MEMORY_SHARE * available - in_flight
    if sum(held(c) for c in order) <= room or len(order) < 2:
        return [runs]
    groups, size = [[]], 0
    for c in order:
        h = held(c)
        if groups[-1] and size + h > room:
            groups.append([])
            size = 0
        groups[-1] += c
        size += h
    return groups


def memory_need(groups: list) -> int:
    """The least memory the solves need without any MemoryRelief rung: the largest group's planned kept
    factorisations (kept_bytes) plus its largest single solve (run_bytes), the most a group holds while solving one
    frequency at a time. An estimate (the planner's figures; measured within ~15 % on refboard, HANDOFF 2026-11-23)
    used only for a note: a run is never stopped for it (the user, 2026-10-19: "It should not fail")."""
    return max((kept_bytes(g) + max(run_bytes(r) for _, r in g) for g in groups if g), default=0)


def memory_threads(threads: int, stacks: list, available: Optional[int]) -> int:
    """`threads` (from analysis.threads "auto"), fewer when that many solves of the largest model would not fit in
    MEMORY_SHARE of the available memory: a run that fits beats one that runs out and retries solves one by one
    (run_parallel). At least 1; unchanged when the available memory is unknown. Results don't depend on it."""
    if available is None or not stacks:
        return threads
    need = max(solve_bytes(st) for st in stacks)
    return max(1, min(threads, int(MEMORY_SHARE * available // max(need, 1))))


class MemoryRelief:
    """What a run does when a solve runs out of memory (peec's memory gate keeps most from it; see "memory under
    pressure" there), and what it did, for the run's notes. The ladder, one solve at a time once the others are
    done (run_parallel):

    1. again alone, with every cached factorisation of every model freed first (they are made again, identically,
       when needed);
    2. again, with the run's models (`stacks`; every live one when not given) factorising with diagonal pivots
       only from now on (the least fill; GMRES corrects the weaker preconditioner: the results stand, the solves
       take more iterations) [A38]; a faster backend's factorisations stay the backend's (less fill than that
       already, peec._factorise [A86]);
    3. `on_short(task, error)`: Simulate leaves that frequency unsolved, with a note (as when GMRES does not
       converge: the band_unsolved warning names what it misses); without it the MemoryError is raised.

    `shorts` counts the solves that ran out beside others; solve_setups halves its threads for the rounds after."""

    def __init__(self, on_short: Optional[Callable] = None, stacks: Optional[list] = None):
        """No shortage yet; `on_short(task, error)` is the last rung, `stacks` the models rung 2 switches (see the
        class)."""
        self.on_short, self.stacks = on_short, stacks
        self.shorts = 0         # solves that ran out of memory beside others (retried alone)
        self.freed = 0          # cached factorisations freed by the ladder
        self.low = False        # rung 2 taken: every model factorises with the least fill
        self.unsolved = 0       # solves given up (rung 3)
        self.planned_short = None   # (need, available) bytes when the plan did not fit at the start (memory_need)
        self._lock = threading.Lock()

    def step(self, rung: int):
        """Make room before the solve's next try: rung 0 frees the cached factorisations, rung 1 also switches every
        model to the least fill."""
        n = peec.free_factorisations()
        if rung >= 1:
            peec.low_memory_everywhere(self.stacks)
            self.low = True
        gc.collect()
        with self._lock:
            self.freed += n

    def give_up(self, task, error: MemoryError):
        """The last rung: on_short's answer, or the MemoryError with advice (no on_short)."""
        if self.on_short is None:
            raise MemoryError("not enough memory for this model, even solved on its own with every cached "
                              "factorisation freed and the least-fill factorisation: close other programs, or lower "
                              "analysis.max_nodes in the settings") from error
        with self._lock:
            self.unsolved += 1
        return self.on_short(task, error)


def memory_notes(relief: MemoryRelief, stacks, gate0: tuple = (0, 0)) -> list[str]:
    """What the run did because memory was short, for its notes (none when it never was): the memory gate's waits
    and freed caches (since `gate0`, its counters before the run: the gate serves the whole process), the
    least-fill factorisations, the solves retried alone, the frequencies given up."""
    out = []
    if relief.planned_short is not None:
        # said whether or not a rung was taken: the estimate is the planner's, the run went ahead regardless
        need, avail = relief.planned_short
        out.append(f"this run needs ~{need / 2 ** 30:.1f} GB for its solves and {avail / 2 ** 30:.1f} GB was free "
                   "when they started, so it may have run slower than usual (it never stops for memory; the results "
                   "stand): more free memory, fewer jobs at once on the compute server or a lower resolution make "
                   "it faster")
    freed = peec.GATE.freed - gate0[0] + relief.freed
    waits = peec.GATE.waits - gate0[1]
    low = sum(getattr(x, "lu_memory_fallbacks", 0) for x in stacks)
    if freed or waits or low or relief.shorts or relief.low:
        what = [f"{freed} cached factorisation(s) freed early" if freed else "",
                f"{waits} factorisation(s) waited for others to finish" if waits else "",
                f"{relief.shorts} solve(s) retried on their own" if relief.shorts else "",
                f"{low} factorisation(s) made with diagonal pivots only (the least fill)" if low else "",
                "every later factorisation made with the least fill" if relief.low else ""]
        out.append("memory was short during the solves, so the run worked around it: " + "; ".join(w for w in what if w)
                   + ". The results stand (a freed factorisation is made again identically; a least-fill one only "
                     "costs GMRES iterations), the run took longer")
    if relief.unsolved:
        out.append(f"{relief.unsolved} frequency solve(s) could not be done even so and were left unsolved (each "
                   "model's notes name them; a band_unsolved warning says what that misses): a lower resolution, "
                   "fewer jobs at once on the compute server or more free memory solves them")
    return out


class Admission:
    """Lets tasks run side by side while the memory they plan to use (`need` bytes each) fits in `budget`; a task
    that does not fit waits for running ones to finish, and runs alone when nothing else is running (never waits
    for memory nothing will free). `peak`: the most that ran at once; `used_peak`: the most memory they planned at
    once (the run's statistics set it against what the process then used)."""

    def __init__(self, budget: float):
        """Nothing running."""
        self.budget = budget
        self.used = 0.0
        self.used_peak = 0.0
        self.running = 0
        self.peak = 0
        self.cond = threading.Condition()

    @contextmanager
    def hold(self, need: float):
        """Wait until `need` fits (or nothing runs), then hold it while the task runs."""
        with self.cond:
            while self.running and self.used + need > self.budget:
                self.cond.wait()
            self.used += need
            self.used_peak = max(self.used_peak, self.used)
            self.running += 1
            self.peak = max(self.peak, self.running)
        try:
            yield
        finally:
            with self.cond:
                self.used -= need
                self.running -= 1
                self.cond.notify_all()


def run_parallel(tasks: list, work: Callable, threads: int, relief: Optional[MemoryRelief] = None,
                 need: Optional[Callable] = None, budget: Optional[float] = None,
                 admission: Optional[Admission] = None) -> list:
    """work(task) for every task, in a thread pool when threads > 1. The FFTs inside share the cores (each
    worker gets cpu_count / threads of them). An exception in any task (e.g. Cancelled from a progress
    callback) cancels the tasks not started yet and is raised once the running ones have finished. A task out of
    memory goes through `relief`'s ladder once the others are done (MemoryRelief; a default one without
    on_short).

    need(task) -> bytes and `budget` (bytes): the tasks are admitted by memory (Admission, or the `admission`
    given), the largest first, so a big solve and small ones run side by side where they fit, and big ones one at
    a time where they don't. Results don't depend on it (which factorisation a solve uses is fixed per round:
    PlaneStack.next_round)."""
    relief = relief if relief is not None else MemoryRelief()
    if threads <= 1 or len(tasks) <= 1:
        return [_alone(work, t, relief) for t in tasks]
    n = min(threads, len(tasks))
    share = max(1, (os.cpu_count() or 2) // n)
    short = object()
    gate = admission if admission is not None else Admission(budget) if need is not None and budget is not None \
        else None
    if gate is not None and need is not None:
        order = sorted(range(len(tasks)), key=lambda k: -need(tasks[k]))      # the largest first, fewest waits
    else:
        order = list(range(len(tasks)))

    def one(t):
        """Run one task in a pool thread with its share of the FFT threads (admitted by memory with a gate); out
        of memory marks it for a retry."""
        with thread_budget(share), (gate.hold(need(t)) if gate is not None and need is not None else nullcontext()):
            try:
                return work(t)
            except MemoryError:
                return short                 # retried alone below, once the others have freed their memory
    with ThreadPoolExecutor(n, thread_name_prefix="groundtruth-solve") as pool:
        futures = {k: pool.submit(one, tasks[k]) for k in order}
        try:
            out = [futures[k].result() for k in range(len(tasks))]
        except BaseException:
            for f in futures.values():
                f.cancel()
            raise
    # Out of memory in parallel (refboard's four power stages and four nets: ~2 GB per model at once,
    # with ~5 GB free beside the user's other programs): those solves again, one at a time.
    for k, r in enumerate(out):
        if r is short:
            relief.shorts += 1
            gc.collect()
            out[k] = _alone(work, tasks[k], relief)
    return out


def _alone(work: Callable, task, relief: MemoryRelief):
    """Run one task by itself; out of memory, the relief's ladder (MemoryRelief): freed caches, then the least
    fill, then its last rung."""
    for rung in range(2):
        try:
            return work(task)
        except MemoryError:
            relief.step(rung)
    try:
        return work(task)
    except MemoryError as e:
        gc.collect()
        return relief.give_up(task, e)


def solve_cost(run: ModelRun) -> float:
    """A solve's relative cost on this model (progress plans): its unknowns per 100 000. A 34 000-node board-wide
    solve and a DC solve on a small stage model are not the same step of the bar."""
    return max(run.exc.stack.nb / 1e5, 0.05)


def solve_limit(s, r, max_solves: int) -> int:
    """The most solves run r of setup s takes in solve_setups (the progress count "solve k of ≤ n"): its planned
    frequencies; a spectrum run's refinement up to max_solves and the worst harmonic's WORST_EXTRA past it
    (next_frequencies); an extra run's what its setup's own solve_limit says (a power stage's conducted band, a PDN
    rail's ports)."""
    if r is s.spectrum_run:
        return max(len(r.planned), max_solves + WORST_EXTRA)
    own = getattr(s, "solve_limit", None)
    return max(len(r.planned), own(r)) if own is not None else len(r.planned)


def run_kind(s, r) -> str:
    """What run r of setup s solves on, for the solver statistics (solver/stats.py): "board-wide", "conducted" (a
    power stage's input-path model when it has one of its own), "victims", "DC" (a stage's DC paths), else the
    setup's own model ("route", "power-stage" = a stage's hot loop, a DC load's "DC", "PDN")."""
    if r is getattr(s, "cavity", None):
        return "board-wide"
    if r is s.fine:
        return getattr(s, "model_label", "route")
    if r is getattr(s, "cond", None):
        return "conducted" if r.exc.stack is not s.fine.exc.stack else getattr(s, "model_label", "route")
    if r is getattr(s, "victim_run", None):
        return "victims"
    dc = [x for _, _, x in getattr(s, "dc_runs", ())] + [x for _, x in getattr(s, "dc_ripple", {}).values()]
    hot = getattr(s, "dc_hot", None)
    if hot:
        dc.append(hot[2])
    if any(r is x for x in dc):
        return "DC"
    return getattr(s, "model_label", "other")


def _memory_limit(stacks: list) -> Optional[tuple]:
    """(the model whose solve memory_threads plans with: the largest solve_bytes, those bytes), None without models."""
    if not stacks:
        return None
    st = max(stacks, key=solve_bytes)
    return st, solve_bytes(st)


def solve_setups(setups: list, config: Config, progress=None, rest: float = 0.0, free_done: bool = False,
                 relief: Optional[MemoryRelief] = None):
    """Solve every route (and power stage): the planned frequencies first, then refinement rounds. Each round's
    solves are independent (different frequencies, routes and models) and run in parallel; within a model, a
    factorisation serves every route at that frequency (and, as a preconditioner, its neighbours).

    A setup may bring extra runs (`extra_runs`, refined by its own `refine(run, config)`, e.g. a converter's
    conducted band) and a `planned_solved()` hook called after the first round.

    progress: a callback or a Phases plan; this step's share is its planned solves (each weighted by its model's
    size, solve_cost) against `rest`, the estimated work after it; within it the bar moves by the solves counted
    ("solve k of ≤ n").

    free_done: after each round, the factorisations of the models no run still refining uses are freed (Simulate:
    it frees them all after the solves anyway). Results don't change: a freed one is made again identically when
    needed (PlaneStack.operator). With it, when the factorisations kept at once would not fit in the available
    memory, the models are solved in groups, one after the other (solve_groups; the same numbers).

    Out of memory: `relief` (MemoryRelief; one is made without it) takes a solve that ran out through its ladder,
    and its last rung leaves that frequency unsolved with a note: the run always finishes. After a round in which
    solves ran out beside others, the rounds after it run on half the threads. With threads "auto" each round's
    solves are admitted by memory (run_parallel's Admission): each plans solve_bytes at its frequency (the model's
    measured fill and iterations so far) against MEMORY_SHARE of the memory available when the round starts, the
    largest first; the threads are the cores' (solver_threads). Until 2026-10-25 every round ran on
    memory_threads of the largest model of the whole run: refboard's 8x jobs one solve at a time (docs/SPEED.md 4.3).

    Returns the number of groups."""
    from ..core.sysmem import available_bytes
    max_solves = max(config.analysis.max_solves, 1)
    threads = solver_threads(config)
    runs = [(s, s.fine) for s in setups] + [(s, s.cavity) for s in setups if s.cavity is not None]
    runs += [(s, r) for s in setups for r in getattr(s, "extra_runs", ())]
    t = getattr(config.analysis, "threads", "auto")
    auto = not (isinstance(t, (int, float)) and t >= 1)    # "auto" (a number is the user's choice)
    avail0 = available_bytes()          # before this run's own factorisations take any of it
    threads_cpu = threads
    c = stats.active()
    if c is not None:
        # the run's solver statistics: every model named by what it is and who uses it, and how the threads were
        # planned (the model memory_threads divided the free memory by)
        for s, r in runs:
            name, kind = getattr(s.spec, "name", None) or getattr(s.spec, "label", ""), run_kind(s, r)
            for st in (r.exc.stack, r.exc.stack._base):
                if st is not None:
                    c.label(st, kind, name)
                    c.planned(st, factor_bytes(st))     # the estimate before its first factorisation
        lim = _memory_limit([r.exc.stack for _, r in runs])
        figures = {"threads_setting": str(t), "threads_cpu": threads_cpu,
                   "threads_memory": memory_threads(threads, [r.exc.stack for _, r in runs], avail0) if auto
                   else threads, "admission": auto, "sparse": peec._sparse.report(),
                   "available_gb": None if avail0 is None else round(avail0 / 2 ** 30, 2),
                   "memory_limit": None if lim is None else {"model": c.entry(lim[0])["label"],
                                                             "gb": round(lim[1] / 2 ** 30, 2)}}
        if "available_gb" in c.info:
            # a later call in the same run (Simulate's route_model_fallback retry): kept apart, so the main
            # solves' figures stay those of the main solves (on 2026-11-16 the retry's 1.0 GB stood for them)
            c.info.setdefault("later_calls", []).append(figures)
        else:
            c.info.update(figures)

    def unsolved(task, error: MemoryError):
        """The relief's last rung: the frequency is left unsolved, with a note (as a SolverError in solve_at)."""
        s, r, f = task
        r.sols[f] = None
        kind = "board-wide" if r is s.cavity else getattr(s, "model_label", "route")
        s.res.notes.append(f"{f / 1e6:.4g} MHz on the {kind} model ({r.build.nodes} nodes): not solved, not enough "
                           f"memory even on its own with the least-fill factorisation ({error}); a lower "
                           "resolution, fewer jobs at once on the server or more free memory solves it")
    relief = relief if relief is not None else MemoryRelief()
    if relief.on_short is None:
        relief.on_short = unsolved
    if relief.stacks is None:           # rung 2 switches this run's models (and their bases) only
        relief.stacks = list({id(x): x for _, r in runs for x in _stacks_of(r)}.values())
    seen = [relief.shorts]

    def plan(threads: int) -> int:
        """The threads for the next round: halved after solves ran out beside others (the memory the solves plan
        is admitted per round: parallel). Never more than before: results don't depend on it."""
        if relief.shorts > seen[0]:
            seen[0] = relief.shorts
            threads = max(1, threads // 2)
        return threads
    # "Use all cores": several frequencies per refining run and round, the budget raised as much (refine_width)
    width = refine_width(config, threads, sum(1 for s, r in runs if r is s.spectrum_run or
                                              any(r is x for x in getattr(s, "extra_runs", ()))))
    max_solves *= width

    def extra(s, r) -> bool:
        """Whether run r is one of setup s's extra runs (refined by the setup itself)."""
        return any(r is x for x in getattr(s, "extra_runs", ()))
    # this step's share of the bar: the solve budget, each solve weighted by its model's size, against the rest
    budget = {id(r): max(len(r.planned), max_solves) if r is s.spectrum_run else len(r.planned) for s, r in runs}
    planned = sum(budget[id(r)] * solve_cost(r) for _, r in runs)
    ph = progress if isinstance(progress, Phases) or progress is None else Phases(progress)
    if ph is not None:
        ph.start(planned, rest=rest)
    # within it the bar moves by the solves counted, as the message says them: weighted by model size it stood at
    # 82 % beside "solve 76 of ≤ 119" (the user: "the percentage still does not add up"). n is the most solves
    # left possible: each run's limit (solve_limit; the budget alone was passed: "solve 14 of ≤ 14"), down to the
    # solves it made once its refinement ends, so n only shrinks and the bar never goes back
    limit = {id(r): solve_limit(s, r, max_solves) for s, r in runs}
    made = {id(r): 0 for _, r in runs}
    done = [0, 0]                       # the solves finished, started (parallel ones start together)
    busy = [0.0]                        # the round's solves' seconds summed (solver statistics)
    lock = threading.Lock()

    def finished(rs):
        """Runs `rs` solve no more: their limit becomes the solves they made."""
        with lock:
            for r in rs:
                limit[id(r)] = made[id(r)]

    def run(task):
        """One solve (setup, run, frequency), with a progress report before it and the count after."""
        s, r, f = task
        if ph is not None:
            kind = "board-wide" if r is s.cavity else getattr(s, "model_label", "route")
            with lock:
                done[1] += 1
                n, d, k = sum(limit.values()), done[0], done[1]
            ph.report(f"{s.spec.name}: {f / 1e6:.4g} MHz, {kind} model ({r.build.nodes} nodes), "
                      f"solve {k} of ≤ {max(n, k)}", d / max(n, 1))
        t0 = time.perf_counter()
        solve_at(s, r, f)
        with lock:
            done[0] += 1
            made[id(r)] += 1
            busy[0] += time.perf_counter() - t0

    rounds = [0]

    def parallel(tasks: list, group: int, step: str):
        """One round's solves in parallel (run_parallel, by frequency); with solver statistics its figures: the
        tasks by model kind, the threads, the wall time and the solves' summed time (their difference: threads
        waiting for the round's slowest solve)."""
        t0 = time.perf_counter()
        with lock:
            busy[0] = 0.0
        gate = None
        if auto:
            # this round's solves admitted by the memory each plans (its model's fill and iterations so far, at its
            # frequency) against the memory available now, between rounds: what this run's cached
            # factorisations hold is already taken from it
            avail = available_bytes()
            if avail is not None:
                gate = Admission(MEMORY_SHARE * avail)
        need = lambda t: solve_bytes(t[1].exc.stack, t[2])          # noqa: E731
        # what the round plans to run at once, taken before it runs (a solve's factorisation replaces the model's
        # estimate by its measured fill): without the gate the largest needs of as many solves as threads
        ahead = sorted((need(t) for t in tasks), reverse=True)[:max(min(threads, len(tasks)), 1)] if c else []
        # with statistics, the round's memory is sampled throughout (its peak against what was planned)
        with (stats.RoundSampler() if c is not None else nullcontext()) as sampler:
            run_parallel(sorted(tasks, key=lambda t: t[2]), run, threads, relief, need=need, admission=gate)
        if c is not None:
            kinds: dict[str, int] = {}
            for s, r, _ in tasks:
                k = run_kind(s, r)
                kinds[k] = kinds.get(k, 0) + 1
            planned_mb = round((gate.used_peak if gate is not None and gate.used_peak else sum(ahead)) / 2 ** 20)
            # a round of one solve (or one thread) runs without the gate (run_parallel): at_once from the threads
            c.round(round=rounds[0], group=group, step=step, tasks=len(tasks), by_kind=kinds,
                    threads=min(threads, len(tasks)), at_once=gate.peak if gate is not None and gate.peak else
                    min(threads, len(tasks)), wall_s=round(time.perf_counter() - t0, 2), busy_s=round(busy[0], 2),
                    memory={"budget_mb": None if gate is None else round(gate.budget / 2 ** 20),
                            "planned_at_once_mb": planned_mb, **sampler.figures()})
        rounds[0] += 1

    stacks = list({id(r.exc.stack): r.exc.stack for _, r in runs}.values())

    def next_round():
        """Start a new round on every stack."""
        # Factorisations decided in a round are borrowed only from the next one on (PlaneStack.next_round): which
        # one a solve uses must not depend on which solve of its round finished first
        for st in stacks:
            st.next_round()

    def free(still: list):
        """Free the factorisations of every stack no run in `still` uses (with free_done only)."""
        if not free_done:
            return
        keep = {id(x) for _, r in still for x in (r.exc.stack, r.exc.stack._base) if x is not None}
        for st in stacks:
            for x in (st, st._base):
                if x is not None and id(x) not in keep and x._ops:
                    x._ops.clear()
                    gpu.release(x)
    # in groups only when freeing between them lowers the peak and the factorisations kept would not fit otherwise
    groups = [runs]
    if free_done:
        groups = solve_groups(runs, threads, available_bytes(), admitted=auto)
    # the plan past the free memory even in groups: a note says so (memory_notes), the run goes ahead regardless,
    # MemoryRelief's ladder making room as it goes. The first call only (a later retry's plan is not the run's)
    need = memory_need(groups)
    if avail0 is not None and need > MEMORY_SHARE * avail0 and relief.planned_short is None:
        relief.planned_short = (need, avail0)
        if c is not None:
            c.info["memory_short_planned"] = {"need_gb": round(need / 2 ** 30, 2),
                                              "available_gb": round(avail0 / 2 ** 30, 2)}
    if c is not None and "group_plan" not in c.info:
        # each group's planned factorisation memory kept while it is solved, and its largest solve (the main
        # solves'; a later call's groups are not recorded), set against the rounds' measured memory
        c.info["group_plan"] = [{"group": gi, "runs": len(g), "keeps_mb": round(kept_bytes(g) / 2 ** 20),
                                 "largest_solve_mb": round(max((run_bytes(r) for _, r in g), default=0) / 2 ** 20)}
                                for gi, g in enumerate(groups)]
    hooked: set[int] = set()
    for gi, group in enumerate(groups):
        next_round()
        first = [(s, r, f) for s, r in group for f in r.planned if f not in r.sols]
        threads = plan(threads)
        parallel(first, gi, "planned")
        for s in setups:        # its own model's planned solves are done (they come first: solve_groups)
            hook = getattr(s, "planned_solved", None)
            if hook is not None and id(s) not in hooked and any(r is s.fine for _, r in group):
                hooked.add(id(s))
                hook()
        pending = [(s, r) for s, r in group if r is s.spectrum_run or extra(s, r)]
        finished([r for s, r in group if not (r is s.spectrum_run or extra(s, r))])
        free(pending)
        while pending:
            # one frequency per route and round, exactly as one thread would choose them: the thread count must not
            # change which harmonics get solved (refining several gaps at once spent the budget elsewhere and
            # missed a resonance peak on the real board). Different routes still refine in parallel. With "Use all
            # cores" (refine_width) a run takes up to `k` at once while threads would idle, on a larger budget.
            k = refine_width(config, threads, len(pending)) if width > 1 else 1
            wanted = []
            for s, r in pending:
                fs = next_frequencies(s, r, max_solves, config, k) if r is s.spectrum_run else s.refine(r, config)
                wanted += [(s, r, f) for f in fs]
            going = {id(r) for _, r, _ in wanted}
            finished([r for _, r in pending if id(r) not in going])
            if not wanted:
                break
            next_round()
            threads = plan(threads)
            parallel(wanted, gi, "refine")
            pending = list({id(r): (s, r) for s, r, _ in wanted}.values())
            free(pending)
        finished([r for _, r in group])
        if len(groups) > 1:
            free([])            # the next group's peak without this one's factorisations
    next_round()        # what comes after (finishing, the fix search) may borrow the last round's
    return len(groups)


def band_moments(setup: RouteSetup, extra: Optional[dict] = None) -> tuple[list[float], np.ndarray]:
    """|loop moment| per ampere at the solved frequencies of the spectrum model (plus `extra` solutions of that
    model, {f: Solution}, which the run itself does not keep).

    With the board-wide model: m(f) = m_fine(f0) + [m_board(f) - m_board(f0)] (complex vectors). The fine
    model resolves the inductive loop next to the trace (frequency-independent above a few MHz); the
    board-wide model adds what plane capacitance changes (displacement current, resonances). Its own grid
    bias at f0 cancels in the difference.
    """
    run = setup.spectrum_run
    sols = {**run.ok(), **(extra or {})}
    fs = sorted(sols)
    if getattr(setup, "loop_weights", None) is not None and fs:     # signal paths only (not power stages)
        return fs, _loop_moments(setup, run, sols, fs)
    fs, vs = band_vectors(setup, extra)
    return fs, np.array([float(np.linalg.norm(v)) for v in vs])


def band_vectors(setup, extra: Optional[dict] = None) -> tuple[list[float], list[np.ndarray]]:
    """The loop moment per ampere as complex vectors (A m² per A, x/y/z) at the solved frequencies of the spectrum
    model: band_moments' m(f) before its magnitude is taken (with the board-wide model, m_fine(f0) + m_board(f) -
    m_board(f0)). The interleaved stages' fields add as these vectors (analysis/interleave.py)."""
    run = setup.spectrum_run
    sols = {**run.ok(), **(extra or {})}
    fs = sorted(sols)
    if setup.cavity is None or not fs:
        return fs, [sols[f].m for f in fs]
    fine = setup.fine.ok()
    f_ref = setup.f_ref or setup.spec.freq
    s0 = fine.get(f_ref) or (fine[min(fine)] if fine else None)
    if s0 is None:
        return fs, [sols[f].m for f in fs]
    c0 = sols.get(f_ref) or sols[fs[0]]
    offset = s0.m - c0.m
    return fs, [sols[f].m + offset for f in fs]


def _loops_at(run: ModelRun, f: float, main: np.ndarray) -> list:
    """[each shunt loop's moment ..., the receivers' (main)] at f; a loop not solved there (a solve that failed,
    or `extra` solutions of the fix search, which re-solve the main loop only) takes the main loop's."""
    ms = run.loop_m.get(f) or [None] * len(run.loops)
    return [main if m is None else m for m in ms] + [main]


def _loop_moments(setup: RouteSetup, run: ModelRun, sols: dict, fs: list[float]) -> np.ndarray:
    """|Σ_k w_k(f)·m_k(f)| per solved frequency: each loop's moment per ampere weighted by its current over the
    path's mean current (emi/path.py loop_currents), complex vectors. With the board-wide model each loop is
    m_fine(f0) + [m_board(f) - m_board(f0)], as for a single loop."""
    w = setup.loop_weights(np.array(fs, float))
    vec = _loop_vectors(setup, run, sols, fs)
    out = []
    for j, f in enumerate(fs):
        m = sum(w[k][j] * vec[f][k] for k in range(len(vec[f])))
        out.append(float(np.linalg.norm(m)))
    return np.array(out)


def _loop_vectors(setup: RouteSetup, run: ModelRun, sols: dict, fs: list[float]) -> dict:
    """{solved f: [each loop's moment vector per ampere ..., the main loop's]} (the board-wide offset applied)."""
    vec = {f: _loops_at(run, f, sols[f].m) for f in fs}
    if setup.cavity is not None:
        fine = setup.fine.ok()
        f_ref = setup.f_ref or setup.spec.freq
        f0 = f_ref if f_ref in fine else (min(fine) if fine else None)
        if f0 is not None:
            fine_loops = _loops_at(setup.fine, f0, fine[f0].m)
            c0 = f_ref if f_ref in sols else fs[0]
            board0 = vec[c0]
            vec = {f: [a + (fv - b) for a, fv, b in zip(fine_loops, v, board0)] for f, v in vec.items()}
    return vec


def moment_curve(setup, freqs, fs: Optional[list[float]] = None, ms=None) -> np.ndarray:
    """|loop moment| per ampere at the harmonics `freqs`. One loop: |m| interpolated log-log between the solved
    frequencies (fs, ms from band_moments). Several loops (a signal path's shunts or op-amp stages): each loop's
    moment VECTOR is interpolated (linear in log f, complex components) and the loops are combined at every
    harmonic with that harmonic's weights. Combining at the solved frequencies first and interpolating the sum
    missed what the weights do in between: on an op-amp test board the output line's resonance turned the two
    loops' weights opposite at 3.2 GHz, and the sum interpolated from 60 MHz to 3.2 GHz came out up to 14 dB low."""
    loop_weights = getattr(setup, "loop_weights", None)
    if loop_weights is None:
        if fs is None:
            fs, ms = band_moments(setup)
        return _interp_loglog(freqs, fs, ms)
    run = setup.spectrum_run
    sols = run.ok()
    sf = sorted(sols)
    f = np.asarray(freqs, float)
    if not sf:
        return np.zeros(len(f))
    vec = _loop_vectors(setup, run, sols, sf)
    n = len(vec[sf[0]])
    w = loop_weights(f)
    total = np.zeros((len(f), 3), complex)
    logs, logt = np.log(np.asarray(sf, float)), np.log(np.maximum(f, 1e-30))
    for k in range(n):
        v = np.array([vec[x][k] for x in sf])                       # (solved, 3) complex
        if len(sf) == 1:
            vi = np.repeat(v, len(f), axis=0)
        else:
            vi = np.stack([np.interp(logt, logs, v[:, c].real) + 1j * np.interp(logt, logs, v[:, c].imag)
                           for c in range(3)], axis=1)
        total += w[k][:, None] * vi
    return np.maximum(np.linalg.norm(total, axis=1), 1e-30)


def _margin_curve(setup: RouteSetup, config: Config, fs: list[float], ms, refine: bool = False) -> np.ndarray:
    """Estimated emission margin (dB) at every harmonic, with the loop moment interpolated between the solved
    frequencies (refinement decisions). NaN where no limit applies.
    refine: the margin by which next_frequencies chooses the frequencies to solve: the floor's reflection counted
    at every frequency (6 dB less margin where the reported field leaves it out, CISPR 32 above 1 GHz [A7]). The
    window REFINE_MARGIN_DB allows for what an unsolved resonance may add, and that does not shrink with the test
    site: without this a resonance above 1 GHz within 26 dB of the warning level went unsolved and its row was
    read off an interpolation (refboard, a data line near 1.07 GHz: 39.6 dB where the solve gives 31.7) [A100]."""
    a = config.analysis
    m = moment_curve(setup, setup.harmonics, fs, ms)
    margin = emission_arrays(setup.harmonics, setup.currents, m, a.limit_spec(), a.distance_m,
                             a.ground_reflection, harmonic_of=setup.res.band.get("harmonic_of"))["margin_db"]
    if refine:
        absorbed = floor_absorbed(setup.harmonics, a.limit_spec(), a.ground_reflection)
        margin = margin - np.where(absorbed, 20 * math.log10(2.0), 0.0)
    return margin


def simulate(board: Board, config: Config, nets: Optional[list[str]] = None,
             progress: Optional[Progress] = None, copper: Optional[CopperMap] = None,
             model: Optional[BoardModel] = None, keep_factorisations: bool = False,
             part: Optional[dict] = None) -> SimulationResult:
    """Tier 1 + Tier 2 for the configured nets and power stages. `nets` limits the run to these names (nets
    and/or converters). The solver iterations run on a GPU per `analysis.gpu` (solver/gpu.py); `result.solver`
    says where they ran. Nets, converters and bridges switched off (enabled: false) are left out unless named
    in `nets` (Config.active). The factorisations are freed once the solves are done, unless
    keep_factorisations (the fix search's baseline: its candidates are low-rank updates of them).

    `part`: this run is one part of a Simulate split over several compute servers (remote/split.py), `nets` its
    items; merge_parts joins the parts into the whole run's result. {"checks": True, "job_nets": [...] or None}
    makes this part the one that runs every rule check of the whole run (the others check only their items'
    routes, which they need). A part leaves out what only the whole run can do: the stages' DC paths together
    (combine_dc; each stage's paths are kept portable instead, compact_dc_branch) and the issues' final
    dedupe/waivers/sort; see `SimulationResult.part`."""
    full = config
    set_via_plating(config.analysis.via_plating_um)     # the via barrels of every model built below [A3]
    # every capacitor with a DC-bias curve at its own DC voltage (analysis/bias.py), for every solver below
    from .bias import at_dc
    # what the solver does and where the time goes, kept with the result (solver/stats.py, docs/SPEED.md)
    with stats.collect() as st:
        config, cap_bias, bias_notes = at_dc(board, config.active(nets))
        stats.mark("capacitor bias")
        # the factorisation backend (solver/sparse.py): the settings' or Preferences' choice, else the process's
        # default (not whatever an earlier Simulate in this process chose)
        sparse_solver.configure(getattr(config.analysis, "sparse", None))
        sparse0 = sparse_solver.counts()
        with gpu.use(getattr(config.analysis, "gpu", "auto")) as run:
            result = _simulate(board, config, nets, progress, copper, model, keep_factorisations, part,
                               full if part is not None else None)
    result.solver = run.summary()
    if st is not None:
        # this run's own fallbacks and perturbed pivots, counted after its solves (solve_setups' entry is the
        # backend as the solves began)
        st.info["sparse"] = sparse_solver.report(since=sparse0)
        result.solver["stats"] = st.as_dict()
    result.cap_bias = cap_bias
    result.notes += bias_notes
    return result


def _simulate(board: Board, config: Config, nets: Optional[list[str]], progress: Optional[Progress],
              copper: Optional[CopperMap], model: Optional[BoardModel],
              keep_factorisations: bool = False, part: Optional[dict] = None,
              full: Optional[Config] = None) -> SimulationResult:
    """simulate's work: the rule checks (they trace the routes), every route's and power stage's (and bridge's)
    models built, all their solves scheduled together (solve_setups), the factorisations freed, then each one's
    result finished (in parallel; bridges after), the issues collected, waivers applied and sorted. `part` /
    `full` (the settings before Config.active): a split Simulate's part (see simulate)."""
    from .power import ConverterSetup, finish_converter, prepare_converters
    ph = Phases(progress) if progress else None
    stack_notes: list[str] = []
    if model is None and config.stack:      # a stack of boards (analysis/stack.py): one model of all of them
        from .stack import stack_board
        board, stack_notes = stack_board(board, config)
        copper = None
    model = model or BoardModel(board, config, copper)
    if part and part.get("checks"):
        # the part that runs the whole job's rule checks (its routes are all the job's routes; only its own items'
        # are simulated below, `todo`)
        checks = run_checks(board, full or config, model.copper, part.get("job_nets"))
    else:
        checks = run_checks(board, config, model.copper, nets)
    stats.mark("checks")
    result = SimulationResult(checks, model=model, notes=stack_notes)
    if getattr(config.analysis, "all_cores", False):
        result.notes.append(f"Use all cores: {solver_threads(config)} solver threads, up to {ALL_CORES_K} frequencies "
                            "per refinement round on a budget raised as much; figures can differ slightly from a "
                            "run without it, or on a computer with another number of cores")
    issues = [] if part is not None else list(checks.issues)        # a part's check issues stay in result.checks
    specs = {s.name: s for s in config.nets}
    todo = [(k, r) for k, r in checks.routes.items() if not nets or k[0] in nets]
    conv = [c for c in config.converters if not nets or c.name in nets]
    brid = [b for b in config.bridges if not nets or b.name in nets or any(b.leg_name(l) in nets for l in b.legs)]
    dl = [d for d in getattr(config, "dc_loads", ()) if not nets or d.name in nets]
    pl = [d for d in getattr(config, "pdn", ()) if not nets or d.label in nets]
    # each PDN rail's DC run (analysis/pdn.dc_load_spec): a DC load from its source to its ICs at their maximum
    # current, solved with the DC loads (its own Results view: the map, densities, vias); the voltage at each IC from
    # it goes onto the rail's ports after finishing (pdn.ic_dc_voltages)
    pdn_dc = []
    if pl:
        from .pdn import dc_load_spec
        for d in pl:
            dspec, why = dc_load_spec(board, config, d)
            pdn_dc.append((d, dspec, why))
        auto = [x[1] for x in pdn_dc if x[1] is not None]
        dl = dl + auto
        # the whole-board DC model takes its nets from the config's DC loads (power.dc_board_build): these runs'
        # too, or a rail on tracks only (no plane) has no copper in it. A model built before without them is
        # built again.
        # built again. Earlier runs' entries are replaced (a reused model: the parts or fields may have changed).
        names = {s.name for s in auto}
        keep = [d for d in getattr(model.config, "dc_loads", ()) if d.name not in names]
        if keep + auto != list(getattr(model.config, "dc_loads", ())):
            model.config = replace(model.config, dc_loads=keep + auto)
            if hasattr(model, "_dc_board"):
                del model._dc_board
    if ph is not None:      # building a model takes about what a solve or two does (6-layer board: 3-4 s)
        a = config.analysis
        # every kind of item counts, a bridge's legs as power stages: a run of a motor bridge alone estimated
        # nothing, and a phase of no cost with no rest after it takes the whole bar (Phases.start), so the bar
        # stood at 100 % through all the bridge's solves (the user: "it sits at 100% for ages")
        stages = len(conv) + sum(len(b.legs) for b in brid)
        est = (len(todo) * (a.solve_points + a.max_solves) + stages * (a.solve_points + a.max_solves + 10) * 1.5
               + (len(dl) + len(pl)) * a.solve_points)
        ph.start(1.5 * (len(todo) + 2 * stages + len(dl) + len(pl)), rest=est,
                 steps=len(todo) + sum(1 for x in (conv, brid, dl, pl) if x))
    def step(msg):
        """A progress step (a no-op context without progress)."""
        return ph.step(msg) if ph is not None else nullcontext()
    setups: list[RouteSetup] = []
    for (net, _rx), route in todo:
        with step(f"{net}: building plane models"):
            setup, res, route_issues = prepare_route(model, specs[net], route)
        result.routes.append(res)
        if setup is None:
            issues.extend(route_issues)
        else:
            setups.append(setup)
    with step("power stages: building their models") if conv else nullcontext():
        csetups, result.converters, conv_issues = prepare_converters(model, conv)
    issues.extend(conv_issues)
    bsetups = []
    if brid:
        from .bridge import prepare_bridges
        with step("motor bridges: the drive and the legs' models"):
            bsetups, leg_setups, leg_results, result.bridges, b_issues = prepare_bridges(model, brid)
            for br in result.bridges:
                br.notes[:0] = stack_notes
        csetups += leg_setups
        result.converters += leg_results
        issues.extend(b_issues)
    # DC rails with loads (analysis/dcload.py): one DC run each on the whole-board DC model
    dsetups = []
    if dl:
        from .dcload import prepare_dc_loads
        with step("DC loads: their model"):
            dsetups, result.dc_loads, d_issues = prepare_dc_loads(model, dl)
        for d, dspec, _ in pdn_dc:              # mark the PDN rails' own runs (not an operating point)
            for r in result.dc_loads:
                if dspec is not None and r.net == dspec.name:
                    r.pdn_rail = d.label
        issues.extend(d_issues)
    # supply rails' PDN impedance (analysis/pdn.py): one whole-board model per rail, its ICs as ports
    psetups = []
    if pl:
        from .pdn import prepare_pdn
        with step("PDN: the rails' models"):
            psetups, result.pdn, p_issues = prepare_pdn(model, pl)
        issues.extend(p_issues)
    everything = setups + csetups + dsetups + psetups
    stats.mark("models")
    # finishing: the ideal reference (a route-model solve), emissions, the power stages' DC paths and maps
    finish_cost = sum(solve_cost(s.fine) * (1.0 if isinstance(s, ConverterSetup) else 1.5) for s in everything)
    relief = MemoryRelief()
    gate0 = (peec.GATE.freed, peec.GATE.waits)
    result.groups = solve_setups(everything, config, ph, rest=finish_cost, free_done=not keep_factorisations,
                                 relief=relief)
    # a route whose board-wide model failed at every frequency is solved on its route model alone (the spectrum's
    # frequencies too), rather than giving no result (route_model_fallback)
    retry = route_model_fallback(setups)
    if retry:
        solve_setups(retry, config, None, free_done=not keep_factorisations, relief=relief)
    sc = stats.active()
    if sc is not None:      # what memory made the solves do (memory_notes says it in words)
        sc.info.update({"groups": result.groups, "gate_freed": peec.GATE.freed - gate0[0],
                        "gate_waits": peec.GATE.waits - gate0[1], "retried_alone": relief.shorts,
                        "least_fill_everywhere": relief.low, "unsolved_for_memory": relief.unsolved})
    stats.mark("solves")
    # factorisations past SuperLU's size limit, made with diagonal pivots instead (peec._factorise_diagonal)
    runs_all = [r for s in everything for r in [s.fine, getattr(s, "cavity", None), *getattr(s, "extra_runs", ())]
                if r is not None and getattr(r, "exc", None) is not None]
    stacks = {id(x): x for r in runs_all for x in (r.exc.stack, getattr(r.exc.stack, "_base", None)) if x is not None}
    result.notes += note_generic_terminals(everything, config, result)
    n_diag = sum(getattr(x, "lu_fallbacks", 0) for x in stacks.values())
    if n_diag:
        result.notes.append(f"{n_diag} model(s) at this resolution passed the sparse solver's usual size limit "
                            "(SuperLU, ~2.1 billion entries) and were factorised with diagonal pivots only (the "
                            "least fill): the results stand, their solves took more iterations; a lower resolution "
                            "avoids it")
    result.notes += memory_notes(relief, stacks.values(), gate0)
    if not keep_factorisations:
        # finishing needs none of them (it solves only new models: a route's ideal reference): freed before it,
        # not after. On refboard (7 nets and stages) 41 were alive at the peak, ~2.6 GB of fill, each
        # SuperLU object committing ~6x its fill (tools/dev/mem_profile.py)
        drop_factorisations(everything)
    if ph is not None:
        ph.start(finish_cost, steps=len(everything))

    from .dcload import DcLoadSetup, finish_dc_load
    from .pdn import PdnSetup, finish_pdn

    def finish(s):
        """Finish one route, stage, DC load or PDN rail (its ideal reference solve and emission estimate; a DC
        load's drops; a rail's impedance curves and checks)."""
        name = s.spec.label if isinstance(s, PdnSetup) else s.spec.name
        with step(f"{name}: ideal reference and emission"):
            if isinstance(s, ConverterSetup):
                finish_converter(model, s)
            elif isinstance(s, DcLoadSetup):
                finish_dc_load(model, s)
            elif isinstance(s, PdnSetup):
                finish_pdn(model, s)
            else:
                finish_route(model, s)
    def unfinished(s, error: MemoryError):
        """The relief's last rung in finishing: this route, stage, DC load or rail keeps an error, the others finish
        (the run is not lost for one of them)."""
        s.res.error = (f"not enough memory to finish it (its ideal reference and emission), even on its own with every "
                       f"cached factorisation freed and the least fill ({error}): a lower resolution, fewer jobs at "
                       "once on the compute server or more free memory finishes it")
    # rung 2 here switches every live model: finishing makes models of its own (a route's ideal reference, a stage's
    # DC paths), and this run's are the ones that matter now
    run_parallel(setups + csetups + dsetups + psetups, finish, solver_threads(config), MemoryRelief(on_short=unfinished))
    stats.mark("finishing")
    for s in psetups:
        issues.extend(s.issues)
    if pdn_dc:
        from .pdn import dc_issues, ic_dc_voltages
        for d, dspec, why in pdn_dc:
            res = next((r for r in result.pdn if r.name == d.label and not r.error), None)
            if res is None:
                continue
            dres = next((x for x in result.dc_loads if dspec is not None and x.net == dspec.name), None)
            if dres is None:
                res.notes.append(f"DC voltage at the ICs: {why}")
                continue
            ic_dc_voltages(res, dres, d, board)
            issues.extend(dc_issues(res, config.rules))
    if bsetups:
        from .bridge import finish_bridge
        # one thread from here (the receiver, the sweep): a short switch interval lets a waiting GUI thread have
        # the GIL at once (ui/gil.py; the solver's default interval only keeps many waiting threads from spinning)
        saved = sys.getswitchinterval()
        sys.setswitchinterval(min(saved, 0.0005))
        try:
            for bs in bsetups:
                finish_bridge(model, bs)
                issues.extend(bs.issues)
        finally:
            sys.setswitchinterval(saved)
        stats.mark("bridges")
    result.setups = setups
    result.converter_setups = csetups
    result.dc_load_setups = dsetups
    result.pdn_setups = psetups
    route_issues = [i for s in setups for i in s.issues]
    # a DC load's issues count as a stage's: its density and via ones give way to the combined view's
    stage_issues = [i for s in csetups + dsetups for i in s.issues]
    if part is not None:
        # a split Simulate's part: the stages' DC paths portable for merge_parts (it combines every part's stages),
        # the issues by origin (merge_parts drops the stages' DC-path ones when the combination works, as below)
        from .power import compact_dc_branch
        for s in csetups + dsetups:
            compact_dc_branch(s.res)
        result.part = {"issues": issues, "route_issues": route_issues, "stage_issues": stage_issues,
                       "checks": bool(part.get("checks"))}
        stats.mark("issues")
        if ph is not None:
            ph.report(_done_message(), 1.0)
        return result
    result.issues = finish_issues(result, issues, route_issues, stage_issues,
                                  [s.res for s in csetups] + [d for d in result.dc_loads if not d.pdn_rail],
                                  config, board)
    stats.mark("issues")
    if ph is not None:
        ph.report(_done_message(), 1.0)
    return result


def _done_message() -> str:
    """A Simulate's last progress message: "done", with the solver statistics' one-line summary while they are
    collected (solver/stats.py; the Server jobs tab shows it as a server job's last step)."""
    c = stats.active()
    return "done" if c is None else f"done: {c.summary_line()}"


def finish_issues(result: SimulationResult, issues: list, route_issues: list, stage_issues: list, converters: list,
                  config: Config, board: Optional[Board] = None) -> list:
    """The end of a Simulate (and of merge_parts): every stage's DC paths together (combine_dc: the combined view in
    result.dc_combined, its issues replacing each stage's own DC-path ones: the copper carries all loads at once),
    the interleave groups' emissions (analysis/interleave.py: their stages' phasors added, the group on each member),
    the stages' DC branch currents released, then all issues (the checks' and the preparations' `issues`, then the
    combination's, the routes', the stages') deduplicated, waivers applied and sorted. With the board: the
    voltage-aware checks of the solved results (analysis/safety.after_simulate: resistor losses with every stage's
    DC currents together, switch-node peaks against the Vds rating)."""
    from .power import combine_dc
    combo, combo_issues, combo_notes = combine_dc(converters, config.rules, config.analysis.via_plating_um)
    result.notes += combo_notes
    if combo is not None:
        result.dc_combined = combo
        issues = issues + combo_issues
        stage_issues = [i for i in stage_issues if not (i.check in ("current_density", "via_overload")
                                                        and (":dc:" in (i.key or "") or ":via:" in (i.key or "")))]
    # interleaved stages (analysis/interleave.py): each group's stages' phasors added, its figures on its members
    from .interleave import interleave_groups
    group_issues, group_notes = interleave_groups(result.converters, config)
    issues = issues + group_issues
    result.notes += group_notes
    if board is not None:
        from .safety import after_simulate
        issues = issues + after_simulate(board, config, result)
    # the paths' branch currents were kept for combine_dc only: they hold the whole-board DC model (hundreds of MB
    # on a large board) for as long as the window shows the result, and its branches' impedance closures keep the
    # result from being pickled (the compute server sends results back pickled)
    for r in converters:
        r.dc_branch = {}
        if hasattr(r, "dc_ripple_branch"):
            r.dc_ripple_branch = {}
    issues = dedupe(issues + route_issues + stage_issues)
    for w in config.waivers:
        for i in issues:
            if i.fingerprint == w.fingerprint:
                i.waived, i.waiver_reason = True, w.reason
    return sort_issues(issues)
