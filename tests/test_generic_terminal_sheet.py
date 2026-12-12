"""The generic terminal sheet (analysis.generic_terminal_sheet [A141]): a lumped part without its own Terminal Sheet
Resistance gets a typical SMD terminal when the option is on, a part's own value (0 included) always wins, and a run
that used it says so in its notes."""
import pytest

from boardgen import hot_loop_board, terminal_strip_board
from conftest import make
from groundtruth.analysis import simulate
from groundtruth.analysis.simulate import (generic_terminal_notes, is_terminal_note, terminal_of,
                                           terminal_sheet_for)
from groundtruth.cli import main
from groundtruth.config.settings import (GENERIC_TERMINAL_SHEET_OHMS, ConfigError, SettingsFile, config_from_data)
from test_power import SPEC, run


class Fp:
    """A footprint stand-in: only the fields terminal_sheet reads."""

    def __init__(self, **fields):
        """The part's fields by name."""
        self.fields = fields
        self.reference = "C1"
        self.properties = fields


def _analysis(on: bool, ohms="0.5mOhm"):
    """An AnalysisSettings with the option set."""
    return config_from_data({"analysis": {"generic_terminal_sheet": on, "generic_terminal_sheet_ohms": ohms}}).analysis


# ------------------------------------------------------------------------------------------------ settings
def test_the_settings_parse_units_default_on_and_reject_a_negative_value():
    """On and 0.5 mΩ/□ when not set; "0.5mOhm", "2m" and a plain number read; a negative one is an error."""
    a = config_from_data({}).analysis
    assert a.generic_terminal_sheet is True and a.generic_terminal_sheet_ohms == GENERIC_TERMINAL_SHEET_OHMS
    assert GENERIC_TERMINAL_SHEET_OHMS == pytest.approx(0.5e-3)
    assert _analysis(True, "0.8mOhm").generic_terminal_sheet_ohms == pytest.approx(0.8e-3)
    assert _analysis("on", 0.0007).generic_terminal_sheet is True
    assert _analysis(True, "2m").generic_terminal_sheet_ohms == pytest.approx(2e-3)
    with pytest.raises(ConfigError) as e:
        _analysis(True, "-1mOhm")
    with pytest.raises(ConfigError) as e2:
        _analysis(True, -0.001)                                 # a YAML number: read, then refused as negative
    assert "negative" in str(e2.value)
    assert "generic_terminal_sheet_ohms" in str(e.value)
    with pytest.raises(ConfigError):
        _analysis("maybe")


def test_a_settings_file_without_the_key_reads_generic_on_and_false_reads_off():
    """analysis without generic_terminal_sheet (or without an analysis block) is on; an explicit false is off."""
    assert config_from_data({"analysis": {"grid_mm": 1.0}}).analysis.generic_terminal_sheet is True
    assert config_from_data({"analysis": {"generic_terminal_sheet": False}}).analysis.generic_terminal_sheet is False
    assert config_from_data({"analysis": {"generic_terminal_sheet": True}}).analysis.generic_terminal_sheet is True


def test_the_terminal_sheet_choice_maps_to_overrides_and_old_ticks_migrate():
    """prefs_dialog: generic_choice reads "on" / "off"; the settings-file choice, an old tick, nothing or junk all
    mean the default "on"; overrides always sets generic_terminal_sheet, and the value only while on."""
    from groundtruth.ui import prefs_dialog as pd
    assert pd.GENERIC_TERMINAL == ("on", "off")
    assert pd.generic_choice(True) == "on" and pd.generic_choice(False) == "on"
    assert pd.generic_choice(None) == "on" and pd.generic_choice("off") == "off"
    assert pd.generic_choice("on") == "on" and pd.generic_choice("junk") == "on"
    assert pd.generic_choice("From the settings file") == "on"
    assert pd.defaults({"generic_terminal": True})["generic_terminal"] == "on"
    assert pd.defaults({"generic_terminal": False})["generic_terminal"] == "on"
    assert pd.defaults({})["generic_terminal"] == "on"
    assert pd.defaults({})["generic_terminal_ohms"] == "0.5mOhm"
    assert pd.defaults({"generic_terminal_ohms": ""})["generic_terminal_ohms"] == "0.5mOhm"
    on = pd.overrides({"generic_terminal": "on", "generic_terminal_ohms": "0.8mOhm"})
    assert on["generic_terminal_sheet"] is True and on["generic_terminal_sheet_ohms"] == pytest.approx(0.8e-3)
    off = pd.overrides({"generic_terminal": "off", "generic_terminal_ohms": "0.8mOhm"})
    assert off == {"generic_terminal_sheet": False}
    default = pd.overrides({})
    assert default["generic_terminal_sheet"] is True and default["generic_terminal_sheet_ohms"] == pytest.approx(0.5e-3)
    old = pd.overrides({"generic_terminal": pd.FROM_FILE, "generic_terminal_ohms": ""})
    assert old == default


def test_a_new_settings_file_writes_the_option_and_reads_it_back(tmp_path):
    """SettingsFile.new writes both keys (on, 0.5mOhm); what is saved reads back the same."""
    board, sc, path = make(tmp_path, terminal_strip_board(), "rt", nets=(), generic_terminal_sheet=True,
                           generic_terminal_sheet_ohms="0.8mOhm")
    assert sc.config.analysis.generic_terminal_sheet is True
    assert sc.config.analysis.generic_terminal_sheet_ohms == pytest.approx(0.8e-3)
    fresh = SettingsFile.new(tmp_path / "fresh.groundtruth.yaml", board)
    assert fresh.doc["analysis"]["generic_terminal_sheet"] is True
    assert fresh.doc["analysis"]["generic_terminal_sheet_ohms"] == "0.5mOhm"
    fresh.save()
    assert SettingsFile.load(fresh.path).config.analysis.generic_terminal_sheet_ohms == pytest.approx(0.5e-3)


# ------------------------------------------------------------------------------------------------ the fallback
def test_the_generic_value_fills_in_only_where_a_part_has_none(monkeypatch):
    """terminal_sheet_for: off keeps the perfect plate; on gives 0.5 mΩ to a part without a value; the part's own
    field wins, and a field of 0 is its own perfect plate (not generic)."""
    import groundtruth.components.fields as fields

    own = {}
    monkeypatch.setattr(fields, "terminal_sheet", lambda fp: own.get(fp.reference))
    fp = Fp()
    assert terminal_sheet_for(fp, None) == (None, False)
    assert terminal_sheet_for(fp, _analysis(False)) == (None, False)
    assert terminal_of(fp, None, _analysis(False)) is None
    assert terminal_sheet_for(fp, _analysis(True)) == (pytest.approx(0.5e-3), True)
    assert terminal_of(fp, None, _analysis(True)) == pytest.approx(0.5e-3)
    own["C1"] = 0.2e-3
    assert terminal_sheet_for(fp, _analysis(True)) == (pytest.approx(0.2e-3), False)
    own["C1"] = 0.0
    assert terminal_sheet_for(fp, _analysis(True)) == (None, False)              # its own: perfect
    own.pop("C1")
    assert terminal_sheet_for(fp, _analysis(True, "0")) == (None, False)         # a generic 0 is a plate, not "used"


def test_the_notes_name_the_parts_and_count_the_ones_with_their_own():
    """The note's two wordings, the list cut at ten parts, and nothing without a generic part."""
    assert generic_terminal_notes({"C1": False, "C2": False}, 0.5e-3) == []
    assert generic_terminal_notes({}, 0.5e-3) == []
    mixed = generic_terminal_notes({"C3": True, "C1": True, "L1": False, "R1": False}, 0.5e-3)
    assert mixed == ['generic Terminal Sheet Resistance used where a part gives none: 0.5 mΩ/□ (assumed: an SMD end cap of about 35 µm copper-equivalent metal with its solder, an estimate; give a part its Terminal Sheet Resistance field to replace it) for 2 parts (C1, C3); 2 parts carry their own']
    other = generic_terminal_notes({"C1": True}, 2e-3)
    assert "2 mΩ/□ (the value set in Preferences or the settings file, not the part's own) for 1 part (C1)" in other[0]
    only = generic_terminal_notes({"C1": True}, 0.5e-3, " in this stage's models")
    assert only[0].startswith("generic Terminal Sheet Resistance used in this stage's models where a part gives none:")
    assert only[0].endswith("for 1 part (C1); none carries its own Terminal Sheet Resistance")
    # tabs are listed apart, at the lead frame's value, never above the generic one
    tabs = generic_terminal_notes({"C1": True, "U1": "tab", "L1": False}, 0.5e-3)
    assert tabs == ["generic Terminal Sheet Resistance used where a part gives none: 0.5 mΩ/□ (assumed: an SMD end cap of about 35 µm copper-equivalent metal with its solder, an estimate; give a part its Terminal Sheet Resistance field to replace it) for 1 part (C1); 0.1 mΩ/□ on the tabs of U1 (assumed: a power package's lead frame of about 0.2 mm copper alloy, an estimate); 1 part carries its own"]
    assert generic_terminal_notes({"U1": "tab"}, 0.5e-3) == [
        "generic Terminal Sheet Resistance used where a part gives none: 0.1 mΩ/□ on the tabs of U1 (assumed: a power package's lead frame of about 0.2 mm copper alloy, an estimate); none carries its own Terminal Sheet Resistance"]
    many = generic_terminal_notes({f"C{k:02d}": True for k in range(15)} | {"L1": False}, 0.5e-3)
    assert "(C00, C01, C02, C03, C04, C05, C06, C07, C08, C09, …)" in many[0] and "C10" not in many[0] and "1 part carries its own" in many[0]
    # natural order (C3 before C28), and an unreadable field's own line
    nat = generic_terminal_notes({"C28": True, "C3": True, "C1": True, "L1": True}, 2.0,
                                 problems={"R5": "Terminal Sheet Resistance of R5 ('abc') can't be read: a "
                                                 "perfect terminal"})
    assert "for 4 parts (C1, C3, C28, L1)" in nat[0] and "2 Ω/□" in nat[0] and nat[1].startswith("Terminal Sheet Resistance of R5")
    assert all(is_terminal_note(n) for n in nat) and not is_terminal_note("input current 0.8 A")


# ------------------------------------------------------------------------------------------------ the model
def _build(tmp_path, name, analysis, metal=None):
    """The terminal strip board's model (BoardModel.build) under `analysis` settings; returns (board, config, stack)."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    board, sc, _ = make(tmp_path, terminal_strip_board(metal), name, nets=(), **analysis)
    from groundtruth.components.models import ComponentModel
    sc.set_component("C1", ComponentModel("cap", {"C": 1e-6, "ESR": 10.0}))
    sc.set_component_pins("C1", {"bond": 0.0})
    d = 0.1
    st = simulate.BoardModel(board, sc.config).build((2.0, 6.0, 36.0, 18.0), ["F.Cu"], {"PWR", "AUX"}, d, False)
    return board, sc.config, st


def _strip_r(tmp_path, name, analysis, metal=None):
    """The DC resistance (Ω) between the strip's end pads (as tests/test_pad_bond._terminal_strip_r) under
    `analysis` settings."""
    from groundtruth.analysis.power import _area_shares, dc_path
    board, _, st = _build(tmp_path, name, analysis, metal)
    inj = _area_shares(st, [board.find_pin("U1.1")], "F.Cu", 1.0) + \
        _area_shares(st, [board.find_pin("U2.1")], "F.Cu", -1.0)
    path, _ = dc_path(st, inj, 1.0, "strip")
    return path["r_mohm"] * 1e-3, st


def test_the_model_records_which_parts_got_the_generic_sheet(tmp_path):
    """Off (set explicitly: on is the default): no part is generic and the result is the perfect plate's (the same
    as a field of 0). On, also by default: the part without a field is generic; its own field wins (0.2 mΩ, and 0)."""
    _, _, off = _build(tmp_path / "a", "off", {"generic_terminal_sheet": False})
    assert off.terminals == {"C1": False}
    _, _, on = _build(tmp_path / "b", "on", {"generic_terminal_sheet": True})
    assert on.terminals == {"C1": True}
    _, _, dflt = _build(tmp_path / "e", "dflt", {})
    assert dflt.terminals == {"C1": True}                  # not set: on
    _, _, own = _build(tmp_path / "c", "own", {"generic_terminal_sheet": True}, metal="0.2mOhm")
    assert own.terminals == {"C1": False}
    _, _, zero = _build(tmp_path / "d", "zero", {"generic_terminal_sheet": True}, metal="0")
    assert zero.terminals == {"C1": False}


def test_the_copper_under_a_terminal_conducts_with_the_generic_sheet_and_the_total_moves_little(tmp_path):
    """terminal_strip_board's capacitor C1 sits on 10 mm of a 4 mm strip. Without a value and with the generic sheet
    switched off its terminal is a perfect plate and shorts that stretch (R drops by R_cu·L/w); with the generic 0.5 mΩ/□ (about the copper's own 0.49)
    the terminal conducts beside the copper, two sheets in parallel: R drops by (R_cu − R_cu‖R_g)·L/w, about half
    as much, the copper under the pad carries current again. The off result is the field-0 result exactly."""
    from groundtruth.solver.kernel import skin_thickness
    from groundtruth.solver.peec import SIGMA_CU
    r_cu = 1 / (SIGMA_CU * skin_thickness(35e-6, 10.0, SIGMA_CU))
    squares = 10.0 / 4.0
    off = {"generic_terminal_sheet": False}                                            # no generic sheet: a plate
    thin, _ = _strip_r(tmp_path / "t", "thin", off, metal=f"{1000 * r_cu}ohm")     # the copper alone
    perfect, _ = _strip_r(tmp_path / "p", "perfect", off)
    zero, _ = _strip_r(tmp_path / "z", "zero", off, metal="0")
    generic, st = _strip_r(tmp_path / "g", "generic", {"generic_terminal_sheet": True})
    assert perfect == pytest.approx(zero, rel=1e-9)                                    # (a) off = a perfect plate
    assert st.terminals == {"C1": True}
    r_g = GENERIC_TERMINAL_SHEET_OHMS
    parallel = r_cu * r_g / (r_cu + r_g)
    assert thin - perfect == pytest.approx(r_cu * squares, rel=0.04)
    assert thin - generic == pytest.approx((r_cu - parallel) * squares, rel=0.05)
    assert perfect < generic < thin                                                    # the copper takes current again
    assert abs(generic - thin) < 0.6 * abs(perfect - thin)                             # the total moved only a little
    own, _ = _strip_r(tmp_path / "o", "own", {"generic_terminal_sheet": True}, metal=f"{1000 * r_cu}ohm")
    assert own == pytest.approx(thin, rel=1e-9)                                        # its own value wins


# ------------------------------------------------------------------------------------------------ the run's notes
def _hot(tmp_path, name, **analysis):
    """A Simulate of the hot-loop stage with two input capacitors, C1 with its own Terminal Sheet Resistance and C2
    without; returns (the stage's result, the run's result)."""
    gen = hot_loop_board(20.0, caps=(("C1", "10u", "end", 0.0), ("C2", "10u", "top", 6.0)))
    gen.fields("C1", **{"Terminal Sheet Resistance": "0.2mOhm"})
    tmp_path.mkdir(parents=True, exist_ok=True)
    r, res, _ = run(tmp_path, gen, name, spec=SPEC, **analysis)
    return r, res


def test_a_run_with_generic_sheets_says_so_in_its_notes_and_the_stage_s(tmp_path):
    """On (the default): the run's notes and the stage's notes name C2 (generic end cap), list U1 apart as a tab at
    the lead frame's 0.1 mΩ/□, and count C1 (its own), with the assumptions in the text. Explicitly off: no such note."""
    r, res = _hot(tmp_path / "on", "on")
    run_note = [n for n in res.notes if n.startswith("generic Terminal Sheet Resistance")]
    stage_note = [n for n in r.notes if n.startswith("generic Terminal Sheet Resistance")]
    assert len(run_note) == 1 and len(stage_note) == 1
    # C2: an end cap at the generic value; U1: the stage's tab switch (switch_lids), a lead frame (the tab's value)
    assert run_note[0] == "generic Terminal Sheet Resistance used where a part gives none: 0.5 mΩ/□ (assumed: an SMD end cap of about 35 µm copper-equivalent metal with its solder, an estimate; give a part its Terminal Sheet Resistance field to replace it) for 1 part (C2); 0.1 mΩ/□ on the tabs of U1 (assumed: a power package's lead frame of about 0.2 mm copper alloy, an estimate); 1 part carries its own"
    assert "in this stage's models" in stage_note[0] and "(C2)" in stage_note[0] and "on the tabs of U1" in stage_note[0]
    r, res = _hot(tmp_path / "off", "off", generic_terminal_sheet=False)
    assert not [n for n in res.notes + r.notes if "generic Terminal Sheet" in n]


def test_the_note_names_only_the_parts_left_without_a_value(tmp_path):
    """Option on, both capacitors have a Terminal Sheet Resistance: only the stage's switch U1 (a tab switch, read by
    switch_lids; listed as a tab) is generic, and with U1's own field too nothing is generic and nothing is said."""
    gen = hot_loop_board(20.0, caps=(("C1", "10u", "end", 0.0), ("C2", "10u", "top", 6.0)))
    gen.fields("C1", **{"Terminal Sheet Resistance": "0.2mOhm"})
    gen.fields("C2", **{"Terminal Sheet Resistance": "0.3mOhm"})
    tmp_path.mkdir(parents=True, exist_ok=True)
    r, res, _ = run(tmp_path, gen, "all_own", spec=SPEC, generic_terminal_sheet=True)
    assert [n for n in res.notes if "generic Terminal Sheet" in n] == [
        "generic Terminal Sheet Resistance used where a part gives none: 0.1 mΩ/□ on the tabs of U1 (assumed: a power package's lead frame of about 0.2 mm copper alloy, an estimate); 2 parts carry their own"]
    gen.fields("U1", **{"Terminal Sheet Resistance": "0.1mOhm"})
    (tmp_path / "u").mkdir()
    r, res, _ = run(tmp_path / "u", gen, "all_own", spec=SPEC, generic_terminal_sheet=True)
    assert not [n for n in res.notes + r.notes if "generic Terminal Sheet" in n]


# ------------------------------------------------------------------------------------------------ the CLI
def test_the_command_line_flags_override_the_file(tmp_path):
    """--generic-terminal-sheet on|off and --generic-terminal-sheet-ohms replace the settings file's values; a
    negative value is a configuration error."""
    import argparse

    from groundtruth.cli import CliError, _solver_options
    cfg = config_from_data({"analysis": {"generic_terminal_sheet": False}})
    _solver_options(cfg, argparse.Namespace(generic_terminal_sheet="on", generic_terminal_sheet_ohms="0.8mOhm"))
    assert cfg.analysis.generic_terminal_sheet is True and cfg.analysis.generic_terminal_sheet_ohms == pytest.approx(0.8e-3)
    _solver_options(cfg, argparse.Namespace(generic_terminal_sheet="off"))
    assert cfg.analysis.generic_terminal_sheet is False
    with pytest.raises(CliError):
        _solver_options(cfg, argparse.Namespace(generic_terminal_sheet_ohms="-1mOhm"))
    from groundtruth.cli import build_parser
    ns = build_parser().parse_args(["simulate", "b.kicad_pcb", "--generic-terminal-sheet", "on",
                                    "--generic-terminal-sheet-ohms", "0.6mOhm"])
    assert ns.generic_terminal_sheet == "on" and ns.generic_terminal_sheet_ohms == "0.6mOhm"
    assert main(["simulate", str(tmp_path / "missing.kicad_pcb"), "-q", "--generic-terminal-sheet", "on"]) == 2


# ------------------------------------------------------------------------------------------------ review fixes
@pytest.mark.parametrize("generic", [False, True])
def test_the_even_entry_is_the_parts_own_resistance_and_not_a_solder_joint(tmp_path, generic):
    """A resistor of 100 mΩ between two pours, its terminals sheets (its own field, or the generic one): the path's
    breakdown shows the part at its full 100 mΩ and its solder joints at their ~0.02 mΩ (the even entry's branches,
    1 % of the part's R per side, were booked as 'solder joints': the part read 98, the joints 2 mΩ)."""
    from boardgen import split_strip_board
    from groundtruth.analysis.power import _area_shares, dc_path
    from groundtruth.components.models import ComponentModel
    board, sc, _ = make(tmp_path, split_strip_board(metal=None if generic else "0.1mOhm"), "entry", nets=(),
                        generic_terminal_sheet=generic)
    sc.set_component("R1", ComponentModel("resistor", {"R": 0.1}))
    st = simulate.BoardModel(board, sc.config).build((0.0, 4.0, 34.0, 16.0), ["F.Cu"], {"PWR", "OUT"}, 0.1, False)
    inj = _area_shares(st, [board.find_pin("U1.1")], "F.Cu", 1.0) + \
        _area_shares(st, [board.find_pin("U2.1")], "F.Cu", -1.0)
    path, _ = dc_path(st, inj, 1.0, "strip")
    assert path["parts"][0]["name"] == "R1" and path["parts"][0]["r_mohm"] == pytest.approx(100.0, abs=0.05)
    assert path["r_joints_mohm"] < 0.1 and path["r_copper_mohm"] == pytest.approx(
        path["r_mohm"] - 100.0 - path["r_joints_mohm"], abs=1e-3)


def test_a_part_is_not_listed_twice_for_its_own_loss_and_its_joints():
    """thermal's loss text: one cause said once ('in DC input' and 'solder joints, DC input' were both listed)."""
    from groundtruth.analysis import thermal
    import inspect
    assert "if what not in e[\"what\"]" in inspect.getsource(thermal)


@pytest.mark.parametrize("text", ["abc", "-1mOhm"])
def test_an_unreadable_field_keeps_the_perfect_plate_and_the_note_says_so(tmp_path, text):
    """A Terminal Sheet Resistance that is written but can't be read ('abc', negative) is not 'without its own': it
    does not get the generic value (a perfect terminal as before) and the run and view notes name it."""
    gen = hot_loop_board(20.0, caps=(("C1", "10u", "end", 0.0), ("C2", "10u", "top", 6.0)))
    gen.fields("C1", **{"Terminal Sheet Resistance": text})
    tmp_path.mkdir(parents=True, exist_ok=True)
    r, res, _ = run(tmp_path, gen, "bad", spec=SPEC, generic_terminal_sheet=True)
    msg = f"Terminal Sheet Resistance of C1 ('{text}') can't be read: a perfect terminal"
    assert msg in res.notes and msg in r.notes
    note = next(n for n in res.notes if n.startswith("generic Terminal Sheet"))
    assert "for 1 part (C2)" in note and "on the tabs of U1" in note and "C1" not in note
    assert res.terminal_problems == {"C1": msg} and res.generic_terminals["C2"] is True \
        and "C1" not in res.generic_terminals
    from groundtruth.analysis.simulate import terminal_sheet_for
    import types
    fp = types.SimpleNamespace(reference="C1", fields={"Terminal Sheet Resistance": text})
    assert terminal_sheet_for(fp, _analysis(True)) == (None, False)


def test_a_split_simulate_merges_into_one_generic_note(tmp_path):
    """Each stage of two as a part of its own: the parts' notes differ (each saw its own models' parts), the merged
    run has ONE generic note from the union, equal to the whole run's."""
    from dataclasses import replace

    from test_split import twins
    from groundtruth.analysis.split import merge_parts
    from groundtruth.remote import protocol
    board, cfg = twins(tmp_path)
    cfg = replace(cfg, analysis=replace(cfg.analysis, generic_terminal_sheet=True))
    whole = simulate.simulate(board, cfg)
    names = [c.name for c in cfg.converters]
    parts = []
    for k, name in enumerate(names):
        p = simulate.simulate(board, cfg, nets=[name], part={"checks": k == 0, "job_nets": None})
        p.drop_factorisations()
        p.drop_models()
        parts.append(protocol.loads(protocol.dumps(p)))
    merged = merge_parts(cfg, None, parts)
    pick = lambda r: [n for n in r.notes if n.startswith("generic Terminal Sheet")]
    assert len(pick(whole)) == 1 and pick(merged) == pick(whole)
    assert merged.generic_terminals == whole.generic_terminals and merged.generic_terminals


def test_a_run_keeps_its_model_options_and_the_comparison_shows_a_change(tmp_path):
    """run.json keeps plane screening and the generic terminal sheet as the run used them; two runs that differ only
    in one are not 'same board, settings, resolution and model options'."""
    from datetime import datetime

    from groundtruth.report.history import History, compare, comparison_text, run_meta, run_options
    a_on = _analysis(True, "0.8mOhm")
    assert run_options(a_on) == {"plane_screening": True, "generic_terminal_sheet": pytest.approx(0.8e-3)}
    assert run_options(_analysis(False))["generic_terminal_sheet"] == "off"
    h = History(tmp_path / "h")
    runs = []
    for k, an in enumerate((_analysis(False), a_on)):
        meta = run_meta("C:/p/b.kicad_pcb", "file", by="cli", options=run_options(an))
        runs.append(h.record(b"BOARD", "nets: []\n", '{"summary": {}, "items": []}', meta,
                             now=datetime(2026, 10, 9, 9 + k, 0, 0)))
    cmp = compare(runs[0], runs[1])
    assert cmp["how"] == ["generic terminal sheet: off → 0.8 mΩ/□"]
    assert "same board" not in comparison_text(cmp)


def test_a_path_ending_at_a_part_leaves_the_parts_entry_out_of_the_path(tmp_path):
    """A DC path that ENDS at a lumped part's hub (the path 'switch node -> inductor'; here U1's pour to the lid of
    R1's first side, its own Terminal Sheet Resistance, 100 mΩ): the whole current enters the terminal through the
    even entry, ENTRY_SHARE (1 %) of the part's R = 1.00 mΩ, and the part carries none of it (it is not a series
    part of the path). That mΩ is a share of the part's own resistance, beyond the path's end: not the path's, so
    neither its copper nor its joints, and the total is copper + joints (the solder, ~0.01 mΩ). Until 2026-12-12 it
    stayed in the path as joints: a real board's switch node path read 13.78 mΩ, 12.1 of it 1 % of the inductor's
    1.21 Ω, and Thermal heated it beside the inductor's whole DCR. (Booked to the copper before that: 'copper 13.67 mΩ
    instead of 1.09'.)"""
    from boardgen import split_strip_board
    from groundtruth.analysis.power import _area_shares, dc_path
    from groundtruth.components.models import ComponentModel
    board, sc, _ = make(tmp_path, split_strip_board(metal="0.1mOhm"), "ends", nets=())
    sc.set_component("R1", ComponentModel("resistor", {"R": 0.1}))
    st = simulate.BoardModel(board, sc.config).build((0.0, 4.0, 34.0, 16.0), ["F.Cu"], {"PWR", "OUT"}, 0.1, False)
    inj = _area_shares(st, [board.find_pin("U1.1")], "F.Cu", 1.0) + [(st.side_lids[("R1", "PWR")], -1.0)]
    path, _ = dc_path(st, inj, 1.0, "ends at R1")
    assert path["parts"] == []                                       # R1 carries none of it
    assert path["r_joints_mohm"] == pytest.approx(0.01, abs=0.02)    # its solder joint (and none of the entry)
    assert path["r_copper_mohm"] + path["r_joints_mohm"] == pytest.approx(path["r_mohm"], abs=1e-6)
    assert 0.8 < path["r_copper_mohm"] < 1.6                         # the strip's own ~1.1 mΩ (not + the entry)
    assert path["drop_mv"] == pytest.approx(path["r_mohm"], rel=1e-6)    # 1 A: the drop without the entry too


def test_changes_tags_only_options_both_runs_recorded(tmp_path):
    """history.changes: an old run without options next to a new one with them, otherwise the same: no 'model options'
    tag; two runs recording different options: tagged; the same options: not."""
    from datetime import datetime

    from groundtruth.report.history import History, changes, run_meta, run_options
    h = History(tmp_path / "h")
    kept = []
    for k, opts in enumerate((None, run_options(_analysis(False)), run_options(_analysis(False)),
                              run_options(_analysis(True)))):
        meta = run_meta("C:/p/b.kicad_pcb", "file", by="cli", options=opts)
        kept.append(h.record(b"BOARD", "nets: []\n", '{"summary": {}, "items": []}', meta,
                             now=datetime(2026, 10, 9, 9 + k, 0, 0)))
    ch = changes(list(reversed(kept)))                 # newest first, as History.runs gives them
    assert "model options" in ch[kept[3].id]           # generic off -> on
    assert "model options" not in ch[kept[2].id]       # same options
    assert "model options" not in ch[kept[1].id]       # the older run recorded none
    assert ch[kept[0].id] == ["first"]


def test_a_ticked_generic_sheet_at_zero_is_recorded_as_off():
    """run_options: the generic sheet on with 0 Ω/□ means perfect terminals, nothing generic: 'off'."""
    from groundtruth.report.history import run_options
    assert run_options(_analysis(True, "0"))["generic_terminal_sheet"] == "off"
    assert run_options(_analysis(True, "0.5mOhm"))["generic_terminal_sheet"] == pytest.approx(0.5e-3)


def test_a_sheet_value_without_its_unit_is_refused_in_the_settings():
    """A bare 0.5 (0.5 Ω/□, a thousand times a terminal's) or YAML true (1.0) in the settings file is an error that
    asks for the unit, as Preferences refuses it; 0.1 Ω/□ (the part field's own range) still reads."""
    for bad in (0.5, "0.5", True):
        with pytest.raises(ConfigError) as e:
            _analysis(True, bad)
        assert "write the unit" in str(e.value)
    assert _analysis(True, "100mOhm").generic_terminal_sheet_ohms == pytest.approx(0.1)


def test_a_run_kept_before_the_options_counts_as_generic_off(tmp_path):
    """history: a run kept before options were recorded did not use a generic sheet (it did not exist), so a newer
    run with it on is tagged and compared as changed; plane screening, unknown for that run, is not compared."""
    from datetime import datetime

    from groundtruth.report.history import History, changes, compare, run_meta, run_options
    h = History(tmp_path / "h")
    kept = []
    for k, opts in enumerate((None, run_options(_analysis(True)))):
        meta = run_meta("C:/p/b.kicad_pcb", "file", by="cli", options=opts)
        kept.append(h.record(b"BOARD", "nets: []\n", '{"summary": {}, "items": []}', meta,
                             now=datetime(2026, 10, 9, 9 + k, 0, 0)))
    assert "model options" in changes(list(reversed(kept)))[kept[1].id]
    how = compare(kept[0], kept[1])["how"]
    assert any(t.startswith("generic terminal sheet: off →") for t in how)
    assert not any(t.startswith("plane screening") for t in how)


def test_nan_is_refused_and_the_dialog_asks_for_the_unit():
    """A NaN sheet value (YAML .nan) is a configuration error, not a silent "no generic sheet"; Preferences' check of a
    bare '0.5' says to write the unit (not "not a sheet resistance")."""
    with pytest.raises(ConfigError):
        _analysis(True, float("nan"))
    from groundtruth.ui.prefs_dialog import generic_ohms_problem
    assert "write the unit" in generic_ohms_problem("0.5")
    assert "not a sheet resistance" in generic_ohms_problem("abc")


# ------------------------------------------------------------------------------------------------ lone parts, tabs, low-R parts
def _lone_build(tmp_path, name, **analysis):
    """The terminal strip board's model with only PWR among the model's nets: C1's first pad is on it, its second (AUX)
    is not, so C1 is no lumped part of this model (one side only). Returns (board, stack)."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    board, sc, _ = make(tmp_path, terminal_strip_board(), name, nets=(), **analysis)
    from groundtruth.components.models import ComponentModel
    sc.set_component("C1", ComponentModel("cap", {"C": 1e-6, "ESR": 10.0}))
    return board, simulate.BoardModel(board, sc.config).build((2.0, 6.0, 36.0, 18.0), ["F.Cu"], {"PWR"}, 0.1, False)


def test_a_part_with_one_side_on_the_models_nets_gets_a_generic_terminal_over_its_pad(tmp_path):
    """lone_terminals: C1 sits on the PWR strip with its other pad on AUX, which is not one of the model's nets, so it
    is no lumped part of the model; its pad is still metal, so it gets the generic terminal sheet over the pad (branches
    named after the part, recorded as generic) and a current crossing the pad shares itself with it. With the
    generic sheet off the pad stays bare copper (no branches, nothing recorded); the part's own field wins."""
    _, st = _lone_build(tmp_path / "on", "on")
    assert ("C1", "PWR") not in st.side_lids and st.terminals == {"C1": True}
    assert [b for b in st.branches if b.name == "C1"]
    _, off = _lone_build(tmp_path / "off", "off", generic_terminal_sheet=False)
    assert not [b for b in off.branches if b.name == "C1"] and off.terminals == {}


def test_a_generic_sheet_on_a_power_tab_is_the_lead_frames_not_the_end_caps():
    """terminal_sheet_for(tab=True): a part without a field gets min(generic, GENERIC_TAB_SHEET_OHMS) = 0.1 mΩ/□ and
    is recorded as "tab"; a generic value below that stays; the part's own field wins; a generic 0 is a plate."""
    import groundtruth.components.fields as fields
    from groundtruth.config.settings import GENERIC_TAB_SHEET_OHMS
    assert GENERIC_TAB_SHEET_OHMS == pytest.approx(0.1e-3)
    fp = Fp()
    assert terminal_sheet_for(fp, _analysis(True), tab=True) == (pytest.approx(0.1e-3), "tab")
    assert terminal_sheet_for(fp, _analysis(True, "0.05mOhm"), tab=True) == (pytest.approx(0.05e-3), "tab")
    assert terminal_sheet_for(fp, _analysis(True), tab=False) == (pytest.approx(0.5e-3), True)
    assert terminal_sheet_for(fp, _analysis(False), tab=True) == (None, False)
    assert terminal_sheet_for(fp, _analysis(True, "0"), tab=True) == (None, False)
    own = fields.terminal_sheet
    try:
        fields.terminal_sheet = lambda f: 0.3e-3
        assert terminal_sheet_for(fp, _analysis(True), tab=True) == (pytest.approx(0.3e-3), False)
    finally:
        fields.terminal_sheet = own


def test_a_stages_tab_is_listed_under_on_the_tabs_of_in_the_run_notes(tmp_path):
    """The hot loop's switch U1 (a tab switch) has no field: the run records it as "tab" and its note says "on the tabs
    of U1" at 0.1 mΩ/□, apart from the capacitor C2 at the end caps' 0.5 mΩ/□."""
    r, res = _hot(tmp_path / "tab", "tab")
    assert res.generic_terminals["U1"] == "tab" and res.generic_terminals["C2"] is True
    note = next(n for n in res.notes if n.startswith("generic Terminal Sheet Resistance"))
    assert "0.1 mΩ/□ on the tabs of U1" in note and "0.5 mΩ/□" in note


def test_a_low_resistance_part_keeps_its_own_value_with_the_generic_sheet_on(tmp_path):
    """A 100 µΩ part between two pours with the generic terminal sheet on (the default; the part has no field): the
    path books it at its own 0.1 mΩ (the even entry's share of it is the part's, not the joints'), and the total is
    the copper plus the joints plus the parts."""
    from boardgen import split_strip_board
    from groundtruth.analysis.power import _area_shares, dc_path
    from groundtruth.components.models import ComponentModel
    board, sc, _ = make(tmp_path, split_strip_board(), "lowr", nets=(), generic_terminal_sheet=True)
    sc.set_component("R1", ComponentModel("resistor", {"R": 100e-6}))
    st = simulate.BoardModel(board, sc.config).build((0.0, 4.0, 34.0, 16.0), ["F.Cu"], {"PWR", "OUT"}, 0.1, False)
    assert st.terminals == {"R1": True}
    inj = _area_shares(st, [board.find_pin("U1.1")], "F.Cu", 1.0) + \
        _area_shares(st, [board.find_pin("U2.1")], "F.Cu", -1.0)
    path, _ = dc_path(st, inj, 1.0, "strip")
    assert path["parts"][0]["name"] == "R1" and path["parts"][0]["r_mohm"] == pytest.approx(0.1, rel=0.02)
    parts = sum(p["r_mohm"] for p in path["parts"])
    assert path["r_copper_mohm"] + path["r_joints_mohm"] + parts == pytest.approx(path["r_mohm"], abs=1e-3)
