"""A part's pads soldered to its metal (simulate.part_lid, peec.LidNode, [A65]): the current hands over to the part
where the copper brings it, as a transmission-line contact [Berger 1972], not at a few sampled points (the user, of
refboard's Q45: 54 A/mm² in a pad corner the current only reached by crowding)."""
import math

import numpy as np
import pytest
from shapely.geometry import box

from groundtruth.solver.kernel import skin_thickness
from groundtruth.solver.peec import (SIGMA_CU, Branch, LidNode, PlaneLayer, PlaneStack, RouteExcitation, SolverError,
                                     build_grid)

D, T = 0.1, 35e-6               # mm pitch, m copper


def _strip(lam_mm: float, pad_from: float = 10.0, pad_to: float = 20.0, out_at_lid: bool = False):
    """A 20 mm strip (21 node rows: 2.1 mm wide) fed with 1 A spread over its left end, its nodes from `pad_from` to
    `pad_to` mm bonded to one lid by a contact of transfer length lam_mm (r_c = R_sheet·λ²; each node's share of
    the area, the bonded run's end columns half), the lid joined by a 1 mΩ part to an island where the current
    leaves; out_at_lid: no part, the current taken out at the lid itself (a tab switch's side, power._area_shares).
    Returns (stack, solution, sheet resistance Ω/sq, strip width mm)."""
    g = build_grid({"A": box(-D / 2, -D / 2, 20 + D / 2, 2 + D / 2), "B": box(25 - D / 2, -D / 2, 26 + D / 2, 1 + D / 2)},
                   (0.0, 0.0, 26.0, 2.0), D)
    rs = 1 / (SIGMA_CU * skin_thickness(T, 10.0, SIGMA_CU))
    rc = rs * (lam_mm * 1e-3) ** 2
    lid = LidNode(0, int(15 / D), 10, 0)
    branches = []
    i0, i1 = int(round(pad_from / D)), int(round(pad_to / D))
    for i in range(i0, i1 + 1):
        area = (D * 1e-3) ** 2 * (0.5 if i in (i0, i1) else 1.0)
        for j in range(21):
            branches.append(Branch((0, i, j), lid, (lambda f, r=rc / area: complex(r)), "P1", "bond"))
    island = (0, int(round(25.5 / D)), 5)
    if not out_at_lid:
        branches.append(Branch(lid, island, lambda f: complex(1e-3), "P1", "part"))
    st = PlaneStack([PlaneLayer("F.Cu", 0.0, g, T)], branches)
    inj = [((0, 0, j), 1 / 21) for j in range(21)] + [(lid if out_at_lid else island, -1.0)]
    sol = RouteExcitation(st, [], injections=inj).solve(10.0)
    return st, sol, rs, 21 * D


def test_the_current_hands_over_like_a_transmission_line_contact():
    """Berger's transmission-line model: under a pad of length L bonded with a contact of transfer length λ, the
    sheet's current falls as I₀·sinh((L−u)/λ)/sinh(L/λ) from the pad's edge (u = 0), and the voltage from the strip
    to the part is the strip's resistance up to the pad plus (R_sheet·λ/w)·coth(L/λ). λ = 1 mm on a 0.1 mm grid."""
    st, sol, rs, w = _strip(1.0)
    L, lam = 10.0, 1.0
    current = sol.I_x[0].real.sum(axis=1)            # each column of x strips: from node i to i+1, at x = (i + ½)·d
    for u in (0.25, 0.55, 1.05, 2.05, 3.05):
        x = 10.0 + u
        i = int(round(x / D - 0.5))
        expect = math.sinh((L - u) / lam) / math.sinh(L / lam)
        assert current[i] == pytest.approx(expect, abs=0.003), u      # measured within 0.001
    # all of it before the pad: to the solve's rounding (GMRES to 1e-5 with a single-precision basis, [A66])
    assert current[int(5 / D)] == pytest.approx(1.0, abs=1e-7)
    v_feed = float(np.mean(sol.V[0, 0, :21].real))
    r = v_feed - float(sol.V_lid[0].real)
    expect = rs * (10.0 / w) + rs * lam / w / math.tanh(L / lam)
    assert r == pytest.approx(expect, rel=0.002)                 # measured 0.01 %
    assert st.n_nodes == st.n_grid + 1 and len(sol.V_lid) == 1


def test_a_tighter_contact_hands_over_sooner_and_a_lid_is_no_grid_node():
    """Half the transfer length: the current under the pad is gone twice as fast; and a lid over a grid node's cell
    is a node of its own (a branch from that grid node to it is a branch, not a loop on one node)."""
    _, wide, _, _ = _strip(1.0)
    _, tight, _, _ = _strip(0.5)
    i = int(round(11.0 / D - 0.5))                   # 1 mm into the pad
    assert tight.I_x[0].real.sum(axis=1)[i] < 0.5 * wide.I_x[0].real.sum(axis=1)[i]
    lid = LidNode(0, 3, 4, 7)
    assert lid != (0, 3, 4) and (0, 3, 4) != lid and lid == LidNode(0, 3, 4, 7) and lid != LidNode(0, 3, 4, 8)
    assert len({lid, (0, 3, 4)}) == 2
    import pickle
    back = pickle.loads(pickle.dumps(lid))
    assert back == lid and back.lid == 7 and tuple(back) == (0, 3, 4)


def test_the_bond_is_a_pin_value_of_any_part():
    """`bond` (µm of solder) reads and writes like the other pin values, from the GT field's words, a part's
    settings entry or the board's defaults, the most specific first (analysis/pins.py)."""
    from types import SimpleNamespace
    from groundtruth.analysis.pins import format_values, params_for, parse_words, values_from_data
    assert parse_words("conv_in, bond:50") == ({"bond": 50.0}, [])
    assert parse_words("bond: 25um")[0] == {"bond": 25.0} and parse_words("bond:0")[0] == {"bond": 0.0}
    assert parse_words("bond:-3")[1] and parse_words("bond:thick")[1]
    assert format_values({"bond": 50.0, "contact": 5e-4}) == "contact:500µΩ, bond:50"
    assert values_from_data({"bond": "40"}, "x") == ({"bond": 40.0}, [])
    cfg = SimpleNamespace(components={"Q1": SimpleNamespace(tht={"bond": 30.0})}, tht={"bond": 60.0})
    assert params_for(None, cfg, "Q1").bond == 30.0 and params_for(None, cfg, "Q1").source["bond"] == "part setting"
    assert params_for(None, cfg, "Q2").bond == 60.0
    assert params_for(None, SimpleNamespace(components={}, tht={}), "Q2").bond is None       # built in (75)


def test_a_bond_to_a_lid_without_a_return_leaves_it_floating():
    """A lid that only bonds to copper (no part branch out) carries no current: the injections still have to balance
    on the copper itself."""
    g = build_grid(box(-D / 2, -D / 2, 5 + D / 2, 1 + D / 2), (0.0, 0.0, 5.0, 1.0), D)
    lid = LidNode(0, 25, 5, 0)
    st = PlaneStack([PlaneLayer("F.Cu", 0.0, g, T)], [Branch((0, i, 5), lid, lambda f: complex(1e-4), "P", "bond")
                                                      for i in range(20, 31)])
    sol = RouteExcitation(st, [], injections=[((0, 0, 5), 1.0), ((0, 50, 5), -1.0)]).solve(10.0)
    assert abs(sum(sol.I_branch)) < 1e-6                     # whatever enters the lid leaves it again
    with pytest.raises(SolverError):
        RouteExcitation(st, [], injections=[((0, 0, 5), 1.0)]).solve(10.0)


def test_a_current_taken_out_at_a_lid_hands_over_like_a_contact():
    """A switch's tab side takes its stage's current at its lid (power._area_shares): the same transmission-line
    contact [Berger 1972] as through a part, I(u) = I₀·sinh((L−u)/λ)/sinh(L/λ) under the pad and the feed-to-lid
    voltage R_strip + (R_sheet·λ/w)·coth(L/λ)."""
    st, sol, rs, w = _strip(1.0, out_at_lid=True)
    L, lam = 10.0, 1.0
    current = sol.I_x[0].real.sum(axis=1)
    for u in (0.25, 1.05, 3.05):
        i = int(round((10.0 + u) / D - 0.5))
        assert current[i] == pytest.approx(math.sinh((L - u) / lam) / math.sinh(L / lam), abs=0.003), u
    r = float(np.mean(sol.V[0, 0, :21].real)) - float(sol.V_lid[0].real)
    assert r == pytest.approx(rs * (10.0 / w) + rs * lam / w / math.tanh(L / lam), rel=0.002)


def _buck(tmp_path, name, pins=None, tab_mm=None, monkeypatch=None, fields=None, **analysis):
    """tests/boardgen.discrete_buck_board's F.Cu (Q1's drain on the VIN pour, its 1.2 × 1.6 mm pads) with its stage
    configured, Q1's pin values `pins` and symbol fields `fields`, simulate.TAB_MM as tab_mm: (board, model on a
    0.1 mm grid); `analysis` are analysis settings (generic_terminal_sheet=False for a part without a field that
    must stay a perfect plate: the generic sheet is on by default)."""
    from boardgen import discrete_buck_board
    from conftest import make
    from groundtruth.analysis import simulate
    from groundtruth.config.settings import ConverterSpec, SettingsFile
    gen = discrete_buck_board()
    if fields:
        gen.fields("Q1", **fields)
    board, sc, _ = make(tmp_path, gen, name, nets=(), **analysis)
    sc.set_converters([ConverterSpec("buck 5V", "VIN", "GND", "SW", ["Q1"], ["Q2"], f_sw=400e3, i_out=3.0,
                                     v_in=24.0, v_out=5.0)])
    if pins:
        sc.set_component_pins("Q1", pins)
    sc.save()
    if tab_mm is not None:
        monkeypatch.setattr(simulate, "TAB_MM", tab_mm)
    cfg = SettingsFile.load(sc.path).config
    st = simulate.BoardModel(board, cfg).build((5.0, 5.0, 25.0, 27.0), ["F.Cu"], {"VIN", "SW", "GND"}, 0.1, False)
    return board, st


def test_a_switch_with_a_tab_is_soldered_over_it_and_narrow_pads_are_not(tmp_path, monkeypatch):
    """(Generic terminal sheet off: the parts have no field, and a generic sheet would spread every side evenly.)
    simulate.switch_lids: a power-stage switch's side with a pad at least TAB_MM wide (a silicon FET's drain tab)
    is a lid soldered over its pads, and the stage's currents enter it there (power._area_shares); narrower pads (a
    GaN FET's bars) keep the even spread [A51]; the pin value `entry` (tab | even) overrides the size."""
    from groundtruth.analysis.power import _area_shares
    from groundtruth.solver.peec import LidNode
    board, st = _buck(tmp_path, "tab", generic_terminal_sheet=False)
    assert set(st.side_lids) >= {("Q1", "VIN"), ("Q1", "SW"), ("Q2", "SW"), ("Q2", "GND")}
    assert {b.name for b in st.branches if b.kind == "bond"} >= {"Q1", "Q2"}
    drain = [p for p in board.footprint("Q1").pads if p.net == "VIN"]
    assert _area_shares(st, drain, "F.Cu", 1.0) == [(st.side_lids[("Q1", "VIN")], 1.0)]
    _, narrow = _buck(tmp_path, "narrow", tab_mm=2.0, monkeypatch=monkeypatch, generic_terminal_sheet=False)
    assert not [k for k in narrow.side_lids if k[0] in ("Q1", "Q2")]      # C1's (a lumped part) stay
    assert not any(b.kind == "bond" and b.name in ("Q1", "Q2") for b in narrow.branches)
    assert all(not isinstance(n, LidNode) for n, _ in _area_shares(narrow, drain, "F.Cu", 1.0))
    _, forced = _buck(tmp_path, "forced", pins={"entry": "tab"}, tab_mm=2.0, monkeypatch=monkeypatch, generic_terminal_sheet=False)
    assert {k for k in forced.side_lids if k[0] != "C1"} == {("Q1", "VIN"), ("Q1", "SW")}
    monkeypatch.setattr("groundtruth.analysis.simulate.TAB_MM", 1.0)
    _, even = _buck(tmp_path, "even", pins={"entry": "even"}, generic_terminal_sheet=False)
    assert ("Q1", "VIN") not in even.side_lids and ("Q2", "SW") in even.side_lids


def test_a_tab_takes_its_current_at_the_edge_the_copper_brings_it_to(tmp_path):
    """(Generic terminal sheet off, as the parts have no field.) Q1's drain pad (x 14.9-16.1 mm) fed from the VIN pour on its left: soldered as a tab, its current hands over
    within the transfer length (~0.14 mm) of the pad's left edge, so the copper under the pad's middle carries
    almost none; spread evenly over the pad (entry:even, as before) about half of it still crosses the middle."""
    from groundtruth.analysis.power import _area_shares, dc_path
    board, tab = _buck(tmp_path, "edge", generic_terminal_sheet=False)
    _, even = _buck(tmp_path, "edge_even", pins={"entry": "even"}, generic_terminal_sheet=False)
    drain = [p for p in board.footprint("Q1").pads if p.net == "VIN"]

    def density(st, x):
        """The DC density (A/mm²) at (x, 9.0) on F.Cu of 1 A from the VIN pour at (7, 9) into Q1's drain."""
        inj = _area_shares(st, drain, "F.Cu", -1.0) + [(st.node("F.Cu", 7.0, 9.0, "VIN", 0.3), 1.0)]
        _, maps = dc_path(st, inj, 1.0, "drain")
        g = st.grids[0]
        return float(maps["F.Cu"][int(round((x - g.x0) / g.d)), int(round((9.0 - g.y0) / g.d))])
    edge_t, mid_t = density(tab, 14.85), density(tab, 15.5)
    edge_e, mid_e = density(even, 14.85), density(even, 15.5)
    assert edge_t == pytest.approx(edge_e, rel=0.2)          # the same current reaches the pad
    assert mid_t < 0.1 * edge_t
    assert 0.3 * edge_e < mid_e < 0.8 * edge_e


def test_a_fets_die_spread_over_its_tab_hands_over_evenly():
    """A vertical FET's on-resistance spread over its drain tab [A68] (simulate.die_branches: each node N·R to the
    source side): a transmission-line contact [Berger 1972] with r_c = R·A, so with a 6.5 mΩ FET over a 10 × 2.1 mm
    tab the transfer length is ~17 mm, not the solder's ~0.14 mm: the current leaves the copper all along the tab,
    I(u) = I₀·sinh((L−u)/λ)/sinh(L/λ), nearly linear: about half still in the copper halfway (the solder alone: none)."""
    g = build_grid({"A": box(-D / 2, -D / 2, 20 + D / 2, 2 + D / 2), "B": box(25 - D / 2, -D / 2, 26 + D / 2, 1 + D / 2)},
                   (0.0, 0.0, 26.0, 2.0), D)
    rs = 1 / (SIGMA_CU * skin_thickness(T, 10.0, SIGMA_CU))
    r_fet, L, w = 6.5e-3, 10.0, 21 * D
    i0, i1 = int(round(10 / D)), int(round(20 / D))
    island = (0, int(round(25.5 / D)), 5)
    cells = [(i, j, 0.5 if i in (i0, i1) else 1.0) for i in range(i0, i1 + 1) for j in range(21)]
    total = sum(s for _, _, s in cells)                        # each node's share of the tab: its conductance's
    branches = [Branch((0, i, j), island, (lambda f, r=r_fet * total / s: complex(r)), "Q1", "part")
                for i, j, s in cells]
    st = PlaneStack([PlaneLayer("F.Cu", 0.0, g, T)], branches)
    sol = RouteExcitation(st, [], injections=[((0, 0, j), 1 / 21) for j in range(21)] + [(island, -1.0)]).solve(10.0)
    lam = math.sqrt(r_fet * (L * w * 1e-6) / rs) * 1e3            # mm
    assert 15.0 < lam < 18.0
    current = sol.I_x[0].real.sum(axis=1)
    for u in (0.55, 3.05, 6.05, 9.05):
        i = int(round((10.0 + u) / D - 0.5))
        assert current[i] == pytest.approx(math.sinh((L - u) / lam) / math.sinh(L / lam), abs=0.01), u


def test_a_transistor_modelled_as_a_resistor_spreads_its_die_over_its_wider_side():
    """simulate.die_side: a Q part modelled as a resistor (R > 0) with one side's pad ≥ TAB_MM wider than the other's
    is a vertical FET with its die on that side; `entry: tab`, a capacitor, a 0R (short) or a U part keep the lid on
    both sides."""
    from types import SimpleNamespace as N
    from groundtruth.analysis.simulate import die_side
    pad = lambda w, h: N(size=(w, h))                                  # noqa: E731
    sides = [[pad(0.6, 0.8)] * 3, [pad(5.2, 6.9)]]
    fet = N(kind="resistor", params={"R": 6.5e-3})
    assert die_side(N(reference="Q45"), fet, sides, None) == 1
    assert die_side(N(reference="Q45"), fet, sides[::-1], None) == 0
    assert die_side(N(reference="Q45"), fet, sides, "tab") is None
    assert die_side(N(reference="U1"), fet, sides, None) is None
    assert die_side(N(reference="Q1"), N(kind="short", params={}), sides, None) is None
    assert die_side(N(reference="Q1"), fet, [[pad(0.6, 0.8)], [pad(0.6, 0.8)]], None) is None


def _terminal_strip_r(tmp_path, name, metal, d=0.1, offset=0.0):
    """The DC resistance (Ω) of boardgen.terminal_strip_board between its end pads, C1's solder a perfect bond (its
    pin value bond:0) and its Terminal Metal `metal`, on a grid of pitch d (mm) shifted by `offset` of a cell in x
    and y (0: the pads' edges on grid nodes; 0.5: halfway between)."""
    from boardgen import terminal_strip_board
    from conftest import make
    from groundtruth.analysis import simulate
    from groundtruth.analysis.power import _area_shares, dc_path
    from groundtruth.components.models import ComponentModel
    board, sc, _ = make(tmp_path, terminal_strip_board(metal), name, nets=())
    # 10 Ω of ESR: the even entry's branches (1 % of it per side) are then large against the sheet and add no shortcut
    sc.set_component("C1", ComponentModel("cap", {"C": 1e-6, "ESR": 10.0}))
    sc.set_component_pins("C1", {"bond": 0.0})
    x0, y0 = 2.0 - offset * d, 6.0 - offset * d
    st = simulate.BoardModel(board, sc.config).build((x0, y0, x0 + 34.0, y0 + 12.0), ["F.Cu"], {"PWR", "AUX"}, d,
                                                     False)
    inj = _area_shares(st, [board.find_pin("U1.1")], "F.Cu", 1.0) + \
        _area_shares(st, [board.find_pin("U2.1")], "F.Cu", -1.0)
    path, _ = dc_path(st, inj, 1.0, "strip")
    return path["r_mohm"] * 1e-3


def test_a_terminal_sheet_conducts_beside_the_copper_under_it(tmp_path):
    """A part's terminal as a resistive sheet (simulate.part_lid's `sheet`, the Terminal Metal field [A70]): over a
    4 mm strip, a capacitor's 10 mm pad (open at DC: its terminal only conducts alongside the copper), soldered
    perfectly. That stretch is then two sheets in parallel: with the terminal's sheet resistance equal to the
    copper's it conducts twice as well, R drops by (R_cu/2)·L/w = 0.62 mΩ; a terminal 1000x the copper's changes
    nothing; a perfect one (Terminal Metal 0, the plate of [A65]) shorts the stretch, −R_cu·L/w."""
    from groundtruth.solver.kernel import skin_thickness
    from groundtruth.solver.peec import SIGMA_CU
    r_cu = 1 / (SIGMA_CU * skin_thickness(35e-6, 10.0, SIGMA_CU))          # Ω per square, 35 µm at DC
    squares = 10.0 / 4.0
    base = _terminal_strip_r(tmp_path, "thin", f"{1000 * r_cu}ohm")          # with its unit (a bare number is Ω too)
    same = _terminal_strip_r(tmp_path, "same", f"{r_cu}ohm")
    perfect = _terminal_strip_r(tmp_path, "perfect", "0")
    assert base - same == pytest.approx(r_cu / 2 * squares, rel=0.04)
    assert base - perfect == pytest.approx(r_cu * squares, rel=0.04)


@pytest.mark.parametrize("offset", [0.0, 0.25, 0.5])
def test_a_pad_covers_its_whole_length_at_any_grid_offset(tmp_path, offset):
    """A pad's nodes are those whose cell it overlaps (simulate.cells_overlap [A88]), so a pad a whole number of
    cells long spans exactly its length between its first and last node, wherever the grid falls on it, and a
    terminal sheet over it is as wide as the pad. boardgen.terminal_strip_board's 10 mm pad over the 4 mm strip on a
    0.4 mm grid: a perfect terminal shorts the stretch, −R_cu·L/w; one of the copper's sheet resistance halves it,
    −(R_cu/2)·L/w (two equal sheets in parallel). With only the nodes inside the outline (before 2026-11-04) the
    pad spanned L − 2d with its edges on nodes and L − d half a cell off: the perfect terminal read 0.916 and 0.958
    of the closed form, the sheet 0.867 and 0.957 (audit round 8, P8-6). The rest of the error, 0.2-0.4 %, is the
    strip's own discretisation (0.998 at 0.1 mm as at 0.4)."""
    r_cu = _r_sheet_cu()
    squares = 10.0 / 4.0
    tag = f"o{int(offset * 100)}"
    base = _terminal_strip_r(tmp_path, "thin" + tag, f"{1000 * r_cu}ohm", 0.4, offset)
    same = _terminal_strip_r(tmp_path, "same" + tag, f"{r_cu}ohm", 0.4, offset)
    perfect = _terminal_strip_r(tmp_path, "perfect" + tag, "0", 0.4, offset)
    assert base - perfect == pytest.approx(r_cu * squares, rel=0.01)
    assert base - same == pytest.approx(r_cu / 2 * squares, rel=0.01)


@pytest.mark.parametrize("generic", [False, True])
@pytest.mark.parametrize("d", [0.2, 0.4, 0.8])
def test_pads_of_two_nets_closer_than_a_cell_never_share_a_node(tmp_path, d, generic):
    """Two pads of a part 0.1 mm apart, each on a pour of its own net with the same 0.1 mm gap: a cell half a pitch
    round either pad's outline overlaps both (cells_overlap [A88]), but a node holds one net's copper
    (peec.Grid.label), so neither pad, nor the part's lids (part_lid's bonds), nor a current fed in at a pad
    (power._pad_nodes) takes a node of the other net, at any grid offset: a node in both would short the two nets.
    Each pad keeps at least one node. Without the generic terminal sheet each pad has one lid (a perfect plate); with
    it (the default) a pad's terminal is a sheet with a bond per node, so there are more lids but each still holds
    one net."""
    from boardgen import BoardGen
    from conftest import make
    from groundtruth.analysis import simulate
    from groundtruth.analysis.power import _pad_nodes
    from groundtruth.components.models import ComponentModel
    g = BoardGen(layers=2, size=(20.0, 20.0))
    g.zone("A", "F.Cu", [(2.0, 6.0), (9.95, 6.0), (9.95, 14.0), (2.0, 14.0)])
    g.zone("B", "F.Cu", [(10.05, 6.0), (18.0, 6.0), (18.0, 14.0), (10.05, 14.0)])
    g.footprint("C1", "1u", "Capacitor_SMD:Fake_0402", (10.0, 10.0), [
        {"number": 1, "at": (-0.35, 0.0), "net": "A", "size": (0.6, 0.6)},
        {"number": 2, "at": (0.35, 0.0), "net": "B", "size": (0.6, 0.6)}])
    board, sc, _ = make(tmp_path, g, f"gap{int(d * 10)}{int(generic)}", nets=(),
                        generic_terminal_sheet=generic)
    sc.set_component("C1", ComponentModel("cap", {"C": 1e-6, "ESR": 0.01}))
    pa, pb = board.find_pin("C1.1"), board.find_pin("C1.2")
    for offset in (0.0, 0.125, 0.25, 0.375, 0.5):
        x0 = y0 = 1.0 - offset * d
        st = simulate.BoardModel(board, sc.config).build((x0, y0, x0 + 18.0, y0 + 18.0), ["F.Cu"], {"A", "B"}, d,
                                                         False)
        grid = st.grids[0]
        net_at = lambda n: grid.nets[grid.label[n[1], n[2]]]                    # noqa: E731
        under_a, under_b = simulate.pad_nodes(st, [pa]), simulate.pad_nodes(st, [pb])
        fed_a, fed_b = _pad_nodes(st, pa, "F.Cu"), _pad_nodes(st, pb, "F.Cu")
        assert under_a and under_b and fed_a and fed_b, offset
        assert not set(under_a) & set(under_b) and not set(fed_a) & set(fed_b), offset
        assert {net_at(n) for n in under_a + fed_a} == {"A"} and {net_at(n) for n in under_b + fed_b} == {"B"}, offset
        bonded = {}
        for b in st.branches:
            if b.kind == "bond" and b.name == "C1":
                bonded.setdefault(b.b, set()).add(net_at(b.a))
        assert (generic or len(bonded) == 2) and len(bonded) >= 2 and all(len(nets) == 1 for nets in bonded.values()), offset


def _r_sheet_cu() -> float:
    """35 µm copper's sheet resistance at DC, Ω per square."""
    return 1 / (SIGMA_CU * skin_thickness(35e-6, 10.0, SIGMA_CU))


def test_a_fed_tab_sheet_conducts_beside_the_copper_and_takes_its_current_evenly(tmp_path):
    """A power stage's tab as a resistive sheet (simulate.part_lid's `fed`, st.side_spread [A70]), here C1's 10 mm pad
    over boardgen.terminal_strip_board's 4 mm strip, soldered perfectly, its sheet the copper's. With no current of
    its own it conducts beside the copper as a part's terminal does (the stretch's R drops by (R_cu/2)·L/w); with 1 A
    fed in, it enters evenly over the tab (no hub between its nodes): towards U2 the lateral current grows linearly,
    I·u/L, and the copper carries half of it, density(u)/density(beyond) = u/(2L). A perfect tab (no sheet) takes it
    all in at its edge nearest U2: the copper under its middle carries none."""
    from boardgen import terminal_strip_board
    from conftest import make
    from groundtruth.analysis import simulate
    from groundtruth.analysis.power import _area_shares, dc_path
    from groundtruth.components.models import ComponentModel
    r_cu = _r_sheet_cu()

    def model(name, sheet):
        """The strip with C1 an open part and its first pad a fed tab of `sheet` Ω/□ (None: perfect)."""
        board, sc, _ = make(tmp_path, terminal_strip_board(), name, nets=())
        sc.set_component("C1", ComponentModel("open", {}))
        st = simulate.BoardModel(board, sc.config).build((2.0, 6.0, 36.0, 18.0), ["F.Cu"], {"PWR", "AUX"}, 0.1, False)
        pad = board.find_pin("C1.1")
        lid, bonds = simulate.part_lid(st, [pad], "C1", 0.3, 0.0, sheet, fed=True)
        st.branches += bonds
        st.side_lids[("C1", "PWR")] = lid
        return board, st, pad

    def strip_r(board, st):
        """U1 to U2 through the strip, Ω."""
        inj = _area_shares(st, [board.find_pin("U1.1")], "F.Cu", 1.0) + \
            _area_shares(st, [board.find_pin("U2.1")], "F.Cu", -1.0)
        return dc_path(st, inj, 1.0, "strip")[0]["r_mohm"] * 1e-3

    def profile(board, st, pad):
        """1 A fed in at the tab, out at U2: the copper's density at x (mm, y = 10) over the one at x = 29."""
        inj = _area_shares(st, [pad], "F.Cu", 1.0) + _area_shares(st, [board.find_pin("U2.1")], "F.Cu", -1.0)
        assert sum(a for _, a in inj) == pytest.approx(0.0, abs=1e-12)
        maps = dc_path(st, inj, 1.0, "tab")[1]["F.Cu"]
        g = st.grids[0]
        at = lambda x: float(maps[int(round((x - g.x0) / g.d)), int(round((10.0 - g.y0) / g.d))])   # noqa: E731
        return lambda x: at(x) / at(29.0)

    board, thin, _ = model("thin", 1000 * r_cu)
    board, same, pad = model("same", r_cu)
    assert len(same.side_spread[("C1", "PWR")]) > 1000                  # 10 × 4 mm at 0.1 mm
    assert strip_r(board, thin) - strip_r(board, same) == pytest.approx(r_cu / 2 * 10.0 / 4.0, rel=0.05)
    even = profile(board, same, pad)
    for x in (16.5, 19.0, 21.5):                                         # the pad spans x 14-24
        assert even(x) == pytest.approx((x - 14.0) / 20.0, abs=0.03), x
    _, plate, pad = model("plate", None)
    assert ("C1", "PWR") not in plate.side_spread
    assert profile(board, plate, pad)(19.0) < 0.05


def test_a_switch_tab_reads_its_terminal_sheet_resistance(tmp_path):
    """simulate.switch_lids takes a tab switch's Terminal Sheet Resistance (the HTTP lib's field [A70]): Q1's drain
    tab is then a sheet whose nodes the stage's current enters evenly (power._area_shares); without it and with the
    generic terminal sheet switched off (it is on by default) a perfect plate taking it all at its lid."""
    from groundtruth.analysis.power import _area_shares
    board, st = _buck(tmp_path, "sheet", fields={"Terminal Sheet Resistance": "0.1mOhm"})
    tops = st.side_spread[("Q1", "VIN")]
    assert len(tops) > 10 and st.side_lids[("Q1", "VIN")] in tops
    assert any(b.kind == "sheet" and isinstance(b.a, LidNode) and isinstance(b.b, LidNode) and
               complex(b.z(0.0)).real == pytest.approx(1e-4) for b in st.branches)
    drain = [p for p in board.footprint("Q1").pads if p.net == "VIN"]
    shares = _area_shares(st, drain, "F.Cu", 1.0)
    assert {n for n, _ in shares} == set(tops)
    assert [a for _, a in shares] == pytest.approx([1.0 / len(tops)] * len(tops))
    _, plain = _buck(tmp_path, "plain", generic_terminal_sheet=False)
    assert not plain.side_spread and ("Q1", "VIN") in plain.side_lids


def test_a_fets_tab_sheet_lengthens_its_transfer_and_shares_the_current_with_the_copper(tmp_path):
    """A vertical FET (simulate.die_side) with a Terminal Sheet Resistance: its drain tab is that sheet under the die
    (die_branches' `sheet` [A70]), soldered perfectly to the copper beneath. The two then act as one sheet of
    R_cu ∥ R_tab under the die's contact r_c = R·A [A68], so the transmission-line contact [Berger 1972] has
    λ' = √(r_c / (R_cu ∥ R_tab)) and the copper carries R_tab / (R_cu + R_tab) of the lateral current:
    I_cu(u) = R_tab / (R_cu + R_tab) · sinh((L−u)/λ')/sinh(L/λ'). The tab equal to the copper: half, λ' = √2·λ.
    Without the field (and the generic terminal sheet switched off, it is on by default) the tab adds nothing beside
    the copper: I_cu(u) = sinh((L−u)/λ)/sinh(L/λ)."""
    from boardgen import fet_tab_board
    from conftest import make
    from groundtruth.analysis import simulate
    from groundtruth.analysis.power import _area_shares, dc_path
    from groundtruth.components.models import ComponentModel
    r_cu, r_fet, L, w = _r_sheet_cu(), 6.5e-3, 10.0, 2.1

    def profile(name, metal):
        """The copper's density along the tab (x 14-24, y 8) over the strip's before it (x 9), 1 A U1 -> U2."""
        board, sc, _ = make(tmp_path, fet_tab_board(metal), name, nets=(), generic_terminal_sheet=False)
        sc.set_component("Q1", ComponentModel("resistor", {"R": r_fet}))
        sc.set_component_pins("Q1", {"bond": 0.0})
        st = simulate.BoardModel(board, sc.config).build((2.0, 4.0, 32.0, 12.0), ["F.Cu"], {"PWR", "OUT"}, 0.1, False)
        assert {b.kind for b in st.branches if b.name == "Q1"} >= {"part", "bond"}
        inj = _area_shares(st, [board.find_pin("U1.1")], "F.Cu", 1.0) + \
            _area_shares(st, [board.find_pin("U2.1")], "F.Cu", -1.0)
        maps = dc_path(st, inj, 1.0, "fet")[1]["F.Cu"]
        g = st.grids[0]
        at = lambda x: float(maps[int(round((x - g.x0) / g.d)), int(round((8.0 - g.y0) / g.d))])   # noqa: E731
        return lambda u: at(14.0 + u) / at(9.0)

    rc = r_fet * L * w * 1e-6                                            # Ω·m²: the die's contact over the tab
    for metal, share, rs in ((None, 1.0, r_cu), (f"{r_cu}ohm", 0.5, r_cu / 2)):
        lam = math.sqrt(rc / rs) * 1e3                                   # mm
        cu = profile(f"tab_{share}", metal)
        for u in (2.55, 5.05, 7.55):
            assert cu(u) == pytest.approx(share * math.sinh((L - u) / lam) / math.sinh(L / lam), abs=0.025), (metal, u)


def test_the_terminal_current_shown_with_the_copper_is_the_whole_lateral_current(tmp_path):
    """The Preferences' Terminal current (results/terminals.with_terminals over simulate.terminal_vectors [A70]):
    under a FET's drain tab of the copper's own sheet resistance the copper carries half of the lateral current,
    the tab the other half; added, the map shows all of it, the transmission-line contact's
    I(u) = sinh((L−u)/λ')/sinh(L/λ') [Berger 1972], with no step at the tab's edge. The copper's own map is left
    as it was, and a view without terminal sheets is returned unchanged."""
    from types import SimpleNamespace
    from boardgen import fet_tab_board
    from conftest import make
    from groundtruth.analysis import simulate
    from groundtruth.analysis.power import _area_shares, dc_summary, dc_vector_maps
    from groundtruth.components.models import ComponentModel
    from groundtruth.results.terminals import with_terminals
    r_cu, r_fet, L = _r_sheet_cu(), 6.5e-3, 10.0
    board, sc, _ = make(tmp_path, fet_tab_board(f"{r_cu}ohm"), "shown", nets=())
    sc.set_component("Q1", ComponentModel("resistor", {"R": r_fet}))
    sc.set_component_pins("Q1", {"bond": 0.0})
    st = simulate.BoardModel(board, sc.config).build((2.0, 4.0, 32.0, 12.0), ["F.Cu"], {"PWR", "OUT"}, 0.1, False)
    inj = _area_shares(st, [board.find_pin("U1.1")], "F.Cu", 1.0) + \
        _area_shares(st, [board.find_pin("U2.1")], "F.Cu", -1.0)
    sol = RouteExcitation(st.plane, [], injections=inj).solve(10.0)
    _, maps = dc_summary(st, sol, 1.0, "fet")
    rr = SimpleNamespace(sheet_current=maps, sheet_vectors=dc_vector_maps(st, sol, 1.0),
                         terminal_vectors=simulate.terminal_vectors(st, sol, 1.0, density=True))
    assert set(rr.terminal_vectors) == {"F.Cu"}
    shown = with_terminals(rr)
    g = st.grids[0]
    at = lambda m, x: float(m["F.Cu"][int(round((x - g.x0) / g.d)), int(round((8.0 - g.y0) / g.d))])   # noqa: E731
    lam = math.sqrt(r_fet * L * 2.1e-6 / (r_cu / 2)) * 1e3
    for u in (0.55, 2.55, 5.05, 7.55):
        expect = math.sinh((L - u) / lam) / math.sinh(L / lam)
        assert at(shown.sheet_current, 14.0 + u) / at(maps, 9.0) == pytest.approx(expect, abs=0.03), u
        assert at(maps, 14.0 + u) / at(maps, 9.0) == pytest.approx(expect / 2, abs=0.025), u
    vx = shown.sheet_vectors["F.Cu"][0]
    i, j = int(round((19.0 - g.x0) / g.d)), int(round((8.0 - g.y0) / g.d))
    assert vx[i, j] == pytest.approx(2 * rr.sheet_vectors["F.Cu"][0][i, j], rel=0.05)    # the arrows too
    assert shown.terminals_shown and rr.sheet_current is maps                            # the copper's own untouched
    assert with_terminals(SimpleNamespace(sheet_current=maps, terminal_vectors={})).sheet_current is maps


def _die_profile(tmp_path, name, metal, gt):
    """boardgen.fet_tab_board's Q1 (a 6.5 mΩ FET, its drain tab x 14-24 mm, 2.1 mm wide) with its Terminal Sheet
    Resistance `metal` (None: none, and the generic terminal sheet is off, so a perfect plate) and GT field `gt`,
    soldered perfectly: the copper's density along the tab (y 8) over the
    strip's before it (x 9) with 1 A from U1 to U2, as a function of u (mm from the tab's left edge); and the model."""
    from boardgen import fet_tab_board
    from conftest import make
    from groundtruth.analysis import simulate
    from groundtruth.analysis.power import _area_shares, dc_path
    from groundtruth.components.models import ComponentModel
    g = fet_tab_board(metal)
    if gt:
        g.fields("Q1", GT=gt)
    board, sc, _ = make(tmp_path, g, name, nets=(), generic_terminal_sheet=False)    # no field: a plate
    sc.set_component("Q1", ComponentModel("resistor", {"R": 6.5e-3}))
    sc.set_component_pins("Q1", {"bond": 0.0})
    st = simulate.BoardModel(board, sc.config).build((2.0, 4.0, 32.0, 12.0), ["F.Cu"], {"PWR", "OUT"}, 0.1, False)
    inj = _area_shares(st, [board.find_pin("U1.1")], "F.Cu", 1.0) + \
        _area_shares(st, [board.find_pin("U2.1")], "F.Cu", -1.0)
    maps = dc_path(st, inj, 1.0, "fet")[1]["F.Cu"]
    grid = st.grids[0]
    at = lambda x: float(maps[int(round((x - grid.x0) / grid.d)), int(round((8.0 - grid.y0) / grid.d))])   # noqa: E731
    return (lambda u: at(14.0 + u) / at(9.0)), st


def test_a_die_smaller_than_its_tab_takes_the_current_only_under_it(tmp_path):
    """The part's `metal` pin value [A78] (GT 1=5x2.1@2.5/0: the die over the far half of Q1's 10 mm drain tab, pad 1),
    the tab a sheet equal to the copper, soldered perfectly. Over the first half nothing leaves: the copper and the
    tab share the lateral current as two equal sheets, the copper carries half. Over the die, Berger's
    transmission-line contact [Berger 1972] of length L/2 with r_c = R·A_die and the sheet R_cu ∥ R_tab:
    I_cu(u) = ½·sinh((L−u)/λ')/sinh((L/2)/λ'), λ' = √(r_c / (R_cu/2)). The die's branches stand on the nodes
    inside it only; without a sheet the tab is a perfect plate and takes it all at the edge the copper reaches."""
    r_cu, r_fet, L, w = _r_sheet_cu(), 6.5e-3, 10.0, 2.1
    cu, st = _die_profile(tmp_path, "half", f"{r_cu}ohm", "1=5x2.1@2.5/0")
    die = [b for b in st.branches if b.name == "Q1" and b.kind == "part"]
    xs = [st.xy(b.a)[0] for b in die]
    assert min(xs) >= 19.0 - 1e-6 and max(xs) <= 24.0 and 900 < len(die) < 1200       # 5 × 2.1 mm at 0.1 mm
    for u in (1.05, 2.55, 4.05):
        assert cu(u) == pytest.approx(0.5, abs=0.02), u
    lam = math.sqrt(r_fet * (L / 2) * w * 1e-6 / (r_cu / 2)) * 1e3                    # mm
    for u in (6.05, 7.55, 9.05):
        expect = 0.5 * math.sinh((L - u) / lam) / math.sinh((L / 2) / lam)
        assert cu(u) == pytest.approx(expect, abs=0.025), u
    plate, pst = _die_profile(tmp_path, "plate", None, "1=5x2.1@2.5/0")
    assert len([b for b in pst.branches if b.name == "Q1" and b.kind == "part"]) == 1   # the die on the plate
    assert plate(2.55) < 0.05


def test_a_fed_tab_takes_its_current_inside_its_metal_rectangle(tmp_path):
    """switch_lids / part_lid's `fed` with a `metal` rectangle [A78]: the stage's current enters the tab's sheet only
    at the terminal nodes inside it (st.side_spread), the lid among them; the whole tab is still soldered and a
    sheet. A rectangle smaller than a cell takes the node nearest its centre."""
    from groundtruth.analysis.simulate import part_lid, terminal_rect
    board, st = _buck(tmp_path, "rect", fields={"Terminal Sheet Resistance": "0.1mOhm"})
    every = st.side_spread[("Q1", "VIN")]
    fp = board.footprint("Q1")
    drain = [p for p in fp.pads if p.net == "VIN"]
    name = drain[0].number
    rect = terminal_rect(fp, drain, ((name, 0.6, 0.6, 0.0, 0.0),))
    assert rect is not None and rect.area == pytest.approx(0.36)
    assert terminal_rect(fp, drain, (("X", 1.0, 1.0, 0.0, 0.0),)) is None             # names no pad of this side
    lid, bonds = part_lid(st, drain, "Q1", 0.3, None, 1e-4, fed=True, rect=rect)
    inside = st.side_spread[("Q1", "VIN")]
    assert 9 <= len(inside) <= 64 and len(inside) < len(every) and lid in inside
    tiny = terminal_rect(fp, drain, ((name, 0.01, 0.01, 0.0, 0.0),))
    part_lid(st, drain, "Q1", 0.3, None, 1e-4, fed=True, rect=tiny)
    assert len(st.side_spread[("Q1", "VIN")]) == 1


def test_a_metal_rectangle_turns_with_its_footprint_and_reads_from_the_gt_field():
    """terminal_rect: W x H in the footprint's own frame, turned with it (a part at 90°: H along x), its @dx/dy
    turned too; the GT field's words (the user's own S=1x2, D=5x0.5 G=0.3x0.3) are pin values, not labels, and
    a name that is no pad of the part is a problem."""
    from types import SimpleNamespace as N
    from groundtruth.analysis.pins import format_values, metal_problems, parse_words, values_from_data
    from groundtruth.analysis.simulate import terminal_rect
    from groundtruth.analysis.tags import parse
    pad = N(number="3", pin_function="D", position=(10.0, 20.0), size=(6.0, 6.0), angle=0.0, shape="rect",
            polygon=None, roundrect_ratio=0.0)
    for angle, span in ((0.0, (4.0, 2.0)), (90.0, (2.0, 4.0))):
        fp = N(angle=angle, pads=[pad])
        r = terminal_rect(fp, [pad], (("D", 4.0, 2.0, 1.0, 0.0),))
        x0, y0, x1, y1 = r.bounds
        assert (x1 - x0, y1 - y0) == pytest.approx(span)
        assert r.centroid.x == pytest.approx(11.0 if angle == 0 else 10.0)
        assert r.centroid.y == pytest.approx(20.0 if angle == 0 else 19.0)               # KiCad: +90° turns x to -y
    values, problems = parse_words("conv1_hs, S=1x2, D=5x0.5 G=0.3x0.3, contact:0.5m")
    assert not problems and values["metal"] == (("D", 5.0, 0.5, 0.0, 0.0), ("G", 0.3, 0.3, 0.0, 0.0),
                                                ("S", 1.0, 2.0, 0.0, 0.0))
    tags, _, tag_problems = parse("conv1_hs, S=1x2, D=5x0.5 G=0.3x0.3", "Q1")
    assert [t.role for t in tags] == ["hs"] and not tag_problems
    line = format_values(values)
    assert parse_words(line)[0] == values and "metal:D=5x0.5 G=0.3x0.3 S=1x2" in line
    assert values_from_data({"metal": "D=5x4@0.3/-0.2"}, "Q1")[0]["metal"] == (("D", 5.0, 4.0, 0.3, -0.2),)
    assert parse_words("D=0x4")[1] and values_from_data({"metal": "five"}, "Q1")[1]
    fp = N(reference="Q1", pads=[pad])
    assert metal_problems(fp, (("D", 1, 1, 0, 0), ("3", 1, 1, 0, 0))) == []
    assert "no pad numbered or named S" in metal_problems(fp, (("S", 1, 1, 0, 0),))[0]


def test_the_terminal_contact_field_gives_any_parts_metal_by_its_pin_names():
    """The Terminal Contact field (a parts database's value for `metal` [A78], since the GT field holds the board's
    own labels): read for any part, its terminals by schematic pin name or pad number, after the GT field (which
    wins) and before the part's Pins cell; a name that is no pad of the part is a label problem naming the field."""
    from types import SimpleNamespace as N
    from groundtruth.analysis.pins import field_metal, params_for
    from groundtruth.analysis.tags import _read_tags

    def part(ref, fields, pads):
        """A footprint with these fields and (number, pin name) pads."""
        return N(reference=ref, fields=fields, dnp=False, pads=[N(number=n, pin_function=f) for n, f in pads])

    fet = part("Q1", {"Terminal Contact": "D=4.09x3.86 S=4.5x0.9"}, [("1", "G"), ("2", "S"), ("3", "D")])
    ind = part("L1", {"terminal contact": "1=2x5, 2=2x5"}, [("1", ""), ("2", "")])
    both = part("Q2", {"Terminal Contact": "D=4x4", "GT": "D=3x3"}, [("3", "D")])
    bad = part("Q3", {"Terminal Contact": "Drain=4x4"}, [("3", "D")])
    board = N(footprint=lambda r: {p.reference: p for p in (fet, ind, both, bad)}.get(r),
              footprints=[fet, ind, both, bad])
    p = params_for(board, None, "Q1")
    assert p.metal == (("D", 4.09, 3.86, 0.0, 0.0), ("S", 4.5, 0.9, 0.0, 0.0))
    assert p.source["metal"] == "Terminal Contact field"
    assert params_for(board, None, "L1").metal == (("1", 2.0, 5.0, 0.0, 0.0), ("2", 2.0, 5.0, 0.0, 0.0))
    assert params_for(board, None, "Q2").metal == (("D", 3.0, 3.0, 0.0, 0.0),)                 # the GT field wins
    cfg = N(components={"Q1": N(tht={"metal": (("D", 1.0, 1.0, 0.0, 0.0),)})}, tht={})
    assert params_for(board, cfg, "Q1").metal[0][1] == 4.09                                     # before the Pins cell
    assert field_metal(fet) == (p.metal, [])
    assert any("Q3: Terminal Contact Drain=…: no pad numbered or named Drain" in m
               for m in _read_tags(board).problems)
    assert field_metal(part("Q4", {"Terminal Contact": "four"}, []))[1]                         # unreadable: said


def test_a_lids_potential_is_read_by_its_place_in_the_stack():
    """Solution.at: a lid's potential from V_lid at the lid's place in the stack (lid numbers left unused by a model,
    a part whose other side found no copper, leave gaps), a grid node's from V. 1 A fed into lid 7 through a 1 Ω bond
    to the copper: the lid is 1 V above the node it is bonded to. Read as V[lid] it was the grid cell under it, and
    V_lid[lid number] was out of range."""
    g = build_grid(box(-D / 2, -D / 2, 5 + D / 2, 1 + D / 2), (0.0, 0.0, 5.0, 1.0), D)
    lid = LidNode(0, 25, 5, 7)                       # the only lid, numbered 7: its place in V_lid is 0
    st = PlaneStack([PlaneLayer("F.Cu", 0.0, g, T)], [Branch((0, 25, 5), lid, lambda f: complex(1.0), "P", "bond")])
    sol = RouteExcitation(st, [], injections=[(lid, 1.0), ((0, 50, 5), -1.0)]).solve(10.0)
    assert sol.lid_at == {7: 0} and len(sol.V_lid) == 1
    assert (sol.at(lid) - sol.at((0, 25, 5))).real == pytest.approx(1.0, rel=1e-6)
    assert sol.at((0, 25, 5)) == sol.V[0, 25, 5]
