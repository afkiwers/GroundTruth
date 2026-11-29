# Validation audit: Signal paths, Converters, DC loads

Round 1 on branch `validation-audit` (merged f171f99, 2026-10-17); round 2 on `audit-2` (2026-10-18, merged c5c313e);
round 3 on `audit-3` (2026-10-18). This file is
the audit's record: the system overview, the validation matrix with every row's outcome, the issue log with
evidence, and the final assessment. The independent checks are `tests/test_validation_audit.py` (56 test functions,
100 cases); each matrix row names its test or the existing test it rests on. Status words: **Verified** (an independent method agrees within the stated tolerance),
**Verified (conditions)** (only under the conditions named), **Covered** (an existing analytic test, reviewed, not
re-derived here), **Limitation** (known model error, quantified, not fixed), **Unverified** (no independent
evidence available), **Fixed** (a defect, corrected, with a regression test that fails on the old code).

## Executive summary

- 10 defects found, all fixed, each with a regression test that fails on the code before its fix and passes now.
  Round 1: ISSUE-1 to -8 (ISSUE-7 then documented); round 2: ISSUE-7 fixed, ISSUE-9 and -10 found and fixed, the
  items left unverified in round 1 checked (the boost loop against a switching simulation, the MIL-STD-461G limits
  against the standard, the Tier 1 rules on constructed geometry, the spread receiver against an independent one),
  and refboard simulated with the old and the new code ("Round 2" below).
- The most consequential:
  - **ISSUE-1**: a boost's losses (switches, inductor, diode), and through them its input current, its thermal
    heat and its current capacity, were wrong at any duty but ½. Example: 5 V → 20 V at 1 A put 0.2 W into the
    switch instead of 0.6 W and 0.018 W into the inductor instead of 0.16 W.
  - **ISSUE-5**: every signal path's line impedance came from closed forms used outside their range and fed with
    the wrong heights. On refboard, Z0 read +21 % (outer layers) and +52 % (inner layers) against the
    field-solved as-built cut, so the line current at high harmonics was underestimated. It is now within +3-4 %
    (outer) and ±8 % (inner).
- Rounds 9 to 11 (2026-11-10) audited the Converters, Bridges and Signal paths tabs again with independent
  time-domain references: 6 + 4 + 2 further defects (F9-1 to F9-6, F10-1 to F10-4, F11-1, F11-2), all fixed with
  regression tests; see "Round 9", "Round 10", "Round 11" below.
- Everything else examined agrees with independent methods: the path circuit (to 1e-4 against a 600-cell ladder),
  spectra, field formula, limits, LISNs, ringing (RK4), node charge, ripple, capacitor sharing, loop gain and its
  margins, DC-load drops (reciprocity, Tellegen, series parts, pins), via capacity and the energy balance at 60
  random operating points.
- Confidence, after the fixes: **Signal paths** good for the circuit, spectra and emission arithmetic; moderate for
  absolute emission levels (the quasi-static loop model's documented limits). **Converters** good for the hot
  loop, ringing, conducted chain, spread receiver, loop gain (both topologies against a switching simulation),
  losses and DC paths (the switch node now RMS), buck and boost alike. **DC loads** high: every result checked
  against circuit identities that must hold exactly.

## Phase 1: the system and the baseline

### Architecture of the three areas

**Signal paths** (`config.nets`; `analysis/route.py`, `rules/checks.py`, `analysis/simulate.py`, `emi/path.py`,
`emi/spectrum.py`, `emi/radiation.py`, `solver/peec.py`, `analysis/transfer.py`).
1. `route.find_route`: the copper path driver → receiver (tracks, vias, pads, passing series parts, pours).
2. Tier 1 (`rules/checks.py`): gap/split crossing, off-plane, layer change without stitching via / decap, edge
   proximity, non-ground reference.
3. Tier 2 (`simulate.prepare_route` → `solve_setups` → `finish_route`): the fine route model and the shared
   board-wide model (plane capacitance); per solve L, R, the loop moment m per ampere.
4. Line current (`emi/path.path_currents`): the driver's trapezoid harmonics (`spectrum.trapezoid_harmonics`)
   through a Thevenin source, a lossless line per stretch (`simulate._line_of` → `spectrum.microstrip` /
   `offset_stripline`), series parts, shunts (loops of their own), op-amp stages, the receivers' load; the mean
   current along the path drives the loop. `current_a` overrides it.
5. Emission (`radiation.emission_arrays`): the dipole field of m·I, the receiver bandwidth, limits, margins;
   issues `return_detour`, `plane_resonance`, `band_unsolved`, `emi_margin`; Bode responses.

**Converters** (`config.converters`; `analysis/power.py`, `emi/conducted.py`, `emi/spread.py`,
`analysis/thermal.part_losses`, `analysis/loop.py`, `analysis/fix_advisor.py`).
1. `ConverterSpec.pulse()`: the hot loop's pulse (amplitude; duty = the high side's conduction time).
2. The hot-loop model: L (series-LC fit at 30 / 100 MHz), R, capacitor shares, maps.
3. Ringing, node-charge factor, overshoot; radiated estimate; conducted chain (input transfer × LISN × port ×
   receiver × limit); boost ripple; common-mode budget; spread spectrum; CE101.
4. DC paths on the whole-board DC model (switch node, input, output, ground return by Kirchhoff); the input
   current from the energy balance (`input_estimate` + `part_losses`); stages combined.
5. Control loop (buck / boost, peak current / voltage mode, gm / op-amp compensator); fix advisor.

**DC loads** (`config.dc_loads`; `analysis/dcload.py` on `power.dc_board_build`).
1. Settings validated by `dc_load_problems` (source, loads > 0 A, returns all or none).
2. One resistive solve of the whole-board copper, injections per A of the total spread over each pad's nodes.
3. `finish_dc_load`: R = Σ V·I_inj (Tellegen), loss, densities, vias against IPC-2221, series parts' shares,
   per-load supply / return drops (+ pin joint / contact I·R), issues `current_density`, `via_overload`, `dc_drop`.

Shared code: the PEEC solver and `RouteExcitation` (all three); `_area_shares` / `dc_summary` / `dc_board_build`
(converter DC paths and DC loads); `thermal.part_losses` (converter input current, thermal, DC loads' series parts,
pins); `radiation` (signal paths and converters); the component models (all three).

### Baseline (before any change)

- **Tests:** the 17 in-scope test files (test_path, test_emission, test_power, test_dcload, test_loop,
  test_transfer, test_spread, test_ce101, test_checks, test_solver, test_multilayer, test_pours, test_fix_advisor,
  test_pins, test_components, test_fields, test_detect): **246 passed, 0 failed, 312 s**
  (`out/audit_validation/baseline_pytest.log`).
- **Baseline copy:** the original `src/` and `tests/` were copied before any edit (the repository had no commit
  of them then; fae19c9, committed during the audit, holds the same sources). Every regression test was then run
  against that copy as well (Phase 6).
- **Environment:** the venv's editable install points at the project's old folder (`...\Dokumente\PCB-EMI\src`).
  pytest's own `pythonpath = src` (pyproject) is used, so the tests run against this tree.

### Independent methods used
- Sampled-waveform FFTs: spectra, ripple, the node-charge current.
- A lumped π-ladder (600 cells per line) solved by nodal analysis: the signal-path circuit.
- RK4 time-domain integration: ringing and overshoot.
- The project's 2D field solver (`solver/xsection.py`, validated separately against Cohn's exact results to 0.2 %)
  and Cohn's elliptic-integral stripline: the line closed forms. On the real board, its cut of the as-built copper
  (`analysis/si.SectionCache`, solder mask included).
- Literature closed forms typed in independently: the dipole field, the LISN networks, Ridley's buck loop gain,
  IPC-2221, the standards' limit tables.
- Circuit identities that must hold exactly: reciprocity, Tellegen, superposition, Kirchhoff, the energy balance.
- Property-based runs: random passive paths, random operating points.

## Phase 2 and 3-5: validation matrix and outcomes

### Signal paths

| ID | Result / calculation | Independent method | Acceptance | Outcome |
|---|---|---|---|---|
| SP-1 | Trapezoid harmonics (equal / own fall time, duty) | sampled FFT | 0.2 % | Verified (test_SP1, 4 cases) |
| SP-2 | Line Z0 / εeff closed forms | Cohn exact; 2D field solver, t > 0 | 1 % / 2 % | **Fixed** (ISSUE-5), Verified |
| SP-14 | The line of a stretch from the stackup (outer, inner offset) | field solver on the same geometry | 3 % outer, 7 % inner | **Fixed** (ISSUE-5), Verified (conditions: nearer plane ≥ 0.15 of the spacing) |
| SP-3 | Path circuit: mean current, I_in, V_end (lines, series R / L / C / ferrite, shunts, source L / C, termination) | nodal π-ladder | 2 % (found ≤ 1e-4) | Verified (test_SP3, 4 paths) |
| SP-3b | Shunt loop currents | superposition identity | exact | Verified |
| SP-4 | Op-amp stages: gain, pole, z_out, slew cap | composed path solves | 1e-9 | Verified |
| P-1 | 40 random passive paths: passivity, ladder agreement | Re(V·I*) ≥ 0; ladder | 1 % | Verified |
| SP-5 | Loop field with the induction term, ground reflection | magnetic dipole formula | 0.1 % | Verified |
| SP-6 | CISPR 32 radiated limits, distances, band edges | CISPR 32 tables | exact | Verified |
| SP-7 | Receiver bandwidth sum | brute-force window sums | exact | Verified |
| SP-8 | Emission dBµV/m, margin, distance scaling | hand calculation | 0.02 dB | Verified |
| SP-9 | End to end: every emission row = field(m·I); the path current = ladder of the reported stretches | as SP-3/SP-5 | 0.01 dB / 1 % | Verified |
| P-2 | Linearity in the driver's swing | −6.02 dB at half swing | 1e-6 dB | Verified |
| SP-12 | `current_a` = the fundamental's peak | definition (README) | exact | **Fixed** (ISSUE-6), Verified |
| SP-13 | Impossible signals refused | crash / nonsense before | – | **Fixed** (ISSUE-8), Verified (12 cases) |
| SP-10/11 | Tier 1 layer-change rules at their 2 mm / 5 mm thresholds | geometry | flag / no flag | Verified |
| SP-15 | Loop L and \|m\| over a plane (Wheeler, image theory), slots, layer changes, full cut | analytic | 3-6 % | Covered (test_solver, test_multilayer) |
| SP-16 | Plane-pair capacitance, cavity resonance f10 | ε0εrA/t; c/(2a√εr) | exact / 3 % | Covered (test_capacitance) |
| SP-17 | Shunt loops on a board (50 Ω shunt vs load_ohms), op-amp board path | equivalent circuits | 0.1-0.4 dB | Covered (test_path) |
| SP-18 | Signal-path Bode: RC pole, op-amp pole | 1/(2π(R_drv+R)C), GBW/gain | 1 % | Covered (test_transfer) |
| SP-19 | Board-wide resonance heights above 1 GHz | grid convergence (1x / 2x / 4x / 8x) | – | Improved (round 3: strips as wide as their copper, SP-27); round 4: 8x run, 4x vs 8x 0.8 dB rms at 0.5-1 GHz (converged), 2.9 dB rms at 1-1.5 GHz; 16x: the band's worst margin ±2 dB from 4x on (+14.1 / +17.6 / +15.8 dB at 4x / 8x / 16x); the grid note asks for 4x and gives ±2 dB above 1 GHz. Limitation (±2 dB above 1 GHz) |
| SP-20 | Route finding through series parts, `route_missing` | – | – | Covered (test_path, test_checks) |
| SP-21 | Tier 1 gap_crossing: a slot's length, below min_gap_mm none | constructed geometry | 0.01 mm | Verified (round 2, 3 cases) |
| SP-22 | Tier 1 split between two nets named; reference_net over the other net | constructed geometry | 0.05 mm | Verified (round 2) |
| SP-23 | Tier 1 edge_proximity within edge_factor·h, its distance | constructed geometry | 0.01 mm | Verified (round 2; h is the foils' centre spacing: the limit ~17 % wider than with the dielectric, conservative) |
| SP-24 | Tier 1 off_plane for the uncovered length | constructed geometry | 0.05 mm | Verified (round 2) |
| SP-25 | RE102 limit curves (MIL-STD-461G Figs. RE102-1 to -4) | the standard's figures | exact | Verified (round 2, test_CV26); round 3: fixed wing from 2 MHz, helicopter / space curves apart (461H) |
| SP-26 | The path's line: the field-solved cut of the board at the stretch (solder mask, as-built planes) | the 2D field solver on a hand-built section | 1 % | **Fixed** (ISSUE-5's remainder, rounds 3 and 4), Verified (In1.Cu, B.Cu with mask; a stretch whose middle has no cut takes one a quarter along: refboard's 14 paths all field-solved) |
| SP-27 | Strips narrower than the pitch: width, centre, inductance, a neck's resonance on and off the cell rows | the copper's own width; a single strip's integral; the aligned neck | one sub-pitch / 1 % / 2 % | **Fixed** (round 3), Verified (6 cases) |

### Converters

| ID | Result / calculation | Independent method | Acceptance | Outcome |
|---|---|---|---|---|
| CV-1 | Pulse amplitude and duty, buck / boost | ideal CCM | exact | Verified |
| CV-15 | Boost known by its duty only: inductor current, ground split | Kirchhoff | 1 % | **Fixed** (ISSUE-3), Verified |
| CV-2 | Hot-loop L from two reactances | synthetic X(ω) | 1e-9 | Verified |
| CV-3 | Ringing f_r, Q, overshoot (edges 0.05-0.7 periods) | RK4 of the series RLC after a ramp | 3 % | Verified |
| CV-4 | Node-charge factor, bare node and RC snubber | FFT of the time-domain sum | 2 % | Verified |
| CV-5 | Boost ripple harmonics | FFT of the asymmetric triangle | 0.1 % | Verified |
| CV-6 | LISN networks (CISPR 16-1-2, CISPR 25, MIL-STD-461G Fig. 7) | circuit formulas | exact | Verified (MIL-461: input unterminated, as its calibration specifies) |
| CV-7 | Conducted limits (CISPR 32 A/B av., CISPR 25 classes 1-5, CE102 + relaxations) | the standards' tables | exact | Verified |
| CV-8 | Conducted reading I·Z_LISN·port share, RMS | hand calculation | 1e-6 dB | Verified |
| CV-9 | Input-filter advice | f_c rule, L·C, R = √(L/C) | exact | Verified |
| CV-10 | Common-mode budget | linear in C: 0 / −6.02 dB | 0.05 dB | Verified |
| CV-11 | Part losses, buck / boost, synchronous / diode, D ≠ ½ | independent loss budget | 1e-6 | **Fixed** (ISSUE-1), Verified |
| CV-13 | A boost's input current (energy balance) | V_in·I_in = P_out + losses | 1e-6 | **Fixed** (ISSUE-1), Verified |
| P-4 | 60 random operating points: losses ≥ 0, balance, efficiency ≤ 1 | as CV-11 | 1e-9 | Verified |
| CV-12 | Capacitor shares at f_sw | the capacitors' own divider | 2 % / 5 % | Verified |
| CV-14 | Loop gain with ESR and DCR; fc, PM, GM readout | Ridley written out; root search | 1e-9; 0.1 % / 0.2° / 0.05 dB | Verified |
| CV-16 | Fix advisor input side, Middlebrook \|Z_in\| | V_in²/P_in | exact | **Fixed** (ISSUE-2), Verified |
| CV-17 | Voltages contradicting the topology refused | – | – | **Fixed** (ISSUE-8), Verified |
| CV-18 | Hot-loop L per length vs a wide microstrip | Hammerstad | 10 % (−3.6 %) | Covered (test_power) |
| CV-19 | LISN current divider below the capacitor's SRF | Z_C/(Z_C + 2Z_LISN) | 3 % | Covered (test_power) |
| CV-20 | DC paths of a buck: output R by squares, ground split by Kirchhoff | analytic | 10 % / 1 % | Covered (test_power) |
| CV-21 | Boost ground split with the energy balance | Kirchhoff | 1 % | Covered (test_power) |
| CV-22 | Stages' DC currents combined | superposition, 2× | exact | Covered (test_power) |
| CV-23 | Loop gain: buck Ridley (no ESR), voltage-mode LC pair, boost RHP zero and LC pair at D' | written-out models | 1e-9 | Covered (test_loop) |
| CV-24 | Peak-current-mode loop plant, buck and boost (the boost: the code's own derivation) | cycle-by-cycle switching simulation, cycle means | 0.3 dB / 1.5° to f_sw/10 | Verified (round 2: boost 0.06 dB / 0.3°, buck 0.21 dB / 0.9°) |
| CV-25 | Spread spectrum receiver (sinusoidal FM, slow / fast sweeps, random hops) | Bessel, chirp gain, Rayleigh | – | Covered (test_spread) |
| CV-26 | CE101 limit curves (Figs. CE101-1, -4), Table II bandwidths, CE102, the LISN (Fig. 6, 4.3.6) | MIL-STD-461G itself (everyspec) | exact | Verified (round 2); the LISN's 1 kΩ: **Fixed** (ISSUE-9) |
| CV-27/28 | Switch-node copper loss, densities, heat | the two conduction states solved apart | 0.2 % | **Fixed** (ISSUE-7, round 2), Verified |
| CV-29 | Fix advisor on a boost: no-change outcome = the stage's figures; Middlebrook at the input | full Simulate | 1e-9 | Verified (round 2) |
| CV-30 | Spread receiver, triangle sweeps narrow and wide | an independent receiver (direct convolution, dense tuning) | 0.1 dB | **Fixed** (ISSUE-10), Verified (round 2, 4 cases) |

### DC loads

| ID | Result / calculation | Independent method | Acceptance | Outcome |
|---|---|---|---|---|
| DC-1 | Drops: reciprocity of the transfer resistances; the pour's R per length; loss = Σ I·drop; r = loss/I² | Tellegen, reciprocity, ΔL/(σwt) | 1e-3 / 7 % / 1e-4 | Verified |
| DC-2 | With returns: loss over both nets, drop = supply + return | Tellegen | 1e-4 | Verified |
| DC-3 | A series part on the rail: I·ΔR in the drop, I²R its loss | analytic | 1 % | Verified |
| DC-4 | A pin named by two loads | = one load with both currents | 1e-6 | **Fixed** (ISSUE-4), Verified |
| DC-5 | Via capacity | IPC-2221 internal conductor | exact | Verified (barrel π(d+t)t for a finished hole d) |
| DC-6 | A load off the rail's copper | error, no crash | – | Verified |
| DC-7 | Pin joint + contact: I_total·R at the source pin, I_k·R at each load pin; copper unchanged | analytic | 1e-6 | Verified |
| P-3 | Linearity (2× currents: 2× drops, 4× loss), order independence, repeatability | identities | 1e-6 / exact | Verified |
| DC-8 | Drop along a pour = I·ΔL/(σwt) (1x: −5.5 %, 4x: +0.1 %); returns positive; thermal √ law | analytic | – | Covered (test_dcload) |
| DC-9 | Validation: currents > 0, returns all or none, max_drop > 0 | – | – | Covered (`dc_load_problems`) |

### Cross-system (Phase 7)
- Shared `dc_summary` / `_area_shares`: exercised by DC-1-DC-7 (DC loads) and CV-20-CV-22 (converter paths); both
  obey the same identities.
- `part_losses` feeds the converter's input current, the DC input path's current and scale (`_rescale_path`), the
  thermal solve and the current capacity: ISSUE-1's fix reaches all of them (CV-13, P-4).
- The line closed forms feed the path current, the reported Z0 and the Bode responses (ISSUE-5).
- Adversarial inputs: 12 impossible net signals and 3 contradictory converter voltage pairs (SP-13, CV-17).
  Every settings file in the repository and `out/` (14) still loads, and so do the real refboard
  settings (read-only: 14 nets, 4 converters). None of detection's 13 signal classes breaks the new edge rule.

## Issue log

| ID | Area / pathway | Severity | Status |
|---|---|---|---|
| ISSUE-1 | Converter (boost): `part_losses` duty convention → losses, input current, thermal, capacity | High | Fixed, verified |
| ISSUE-5 | Signal paths: line Z0 / εeff (closed forms out of range, wrong heights, centred inner layers) | High | Fixed, verified |
| ISSUE-8 | Signal paths / converters: impossible inputs crash Simulate or give nonsense | Medium | Fixed, verified |
| ISSUE-4 | DC loads: a pin named twice fails the rail with a misleading message | Medium | Fixed, verified |
| ISSUE-2 | Converter (boost): fix advisor's Middlebrook \|Z_in\|, filter current and voltage | Medium | Fixed, verified |
| ISSUE-6 | Signal paths: `current_a` read 2/π of the documented fundamental (−3.9 dB) | Medium | Fixed, verified |
| ISSUE-7 | Converter: switch-node DC path averaged, not RMS | Medium-Low | Fixed (round 2), verified |
| ISSUE-9 | Converter (MIL-461): the LISN's 1 kΩ across its port left out (0.4 dB high) | Low | Fixed (round 2), verified |
| ISSUE-10 | Converter: the spread receiver's tuning search missed mid-band peaks (0.5-0.7 dB optimistic) | Medium | Fixed (round 2), verified |
| ISSUE-3 | Converter (boost) without V_out: pulse amplitude I_out, ground split 1 − d | Low | Fixed, verified |
| ISSUE-11 | PEEC grid: strip widths from the sub-grid's samples (R and J of narrow and angled tracks −58 to +81 %) | High | Fixed (round 5), verified |
| ISSUE-12 | Copper heat for Thermal not the solved I²R (up to 2 × on angled tracks) | High | Fixed (round 5), verified |
| ISSUE-13 | Sustained density diluted by another net's copper in its window (a third low) | Medium | Fixed (round 5), verified |
| ISSUE-14 | Temperature map: cell means, a narrow track 15 % cool | Medium | Fixed (round 5), verified |
| ISSUE-15 | A gap narrower than a cell bridged (a broken track solved as whole) | Medium | Fixed (round 5), verified |
| ISSUE-16 | Skin effect: δ(1 − e^(−t/δ)) up to 58 % too resistive at 1-10 MHz | Medium-Low | Fixed (round 5), verified |
| ISSUE-17 | Plate capacitance through mixed dielectrics: mean εr instead of series | Low | Fixed (round 5), verified |
| ISSUE-18 | References: White's constants, IPC-2221's current fit, Incropera's edition | Low | Corrected / documented (round 5) |
| ISSUE-19 | Plugin: Simulate analyses the board as last read (an edit in KiCad needs Reload board) | Medium | Fixed (round 5, 2026-10-20): read again and compared before every run, verified |
| ISSUE-20 | Thermal's heat without the via barrels, the hot loop's switching current, the inductor's ripple | Medium | Fixed (round 5), verified |
| ISSUE-21 | A change of width placed anywhere within ±d/2 (a 2 mm neck −9 % at 1x) | Medium-Low | Fixed for narrow bands (round 5: −2.9 %), verified; wider bands documented (A39) |
| ISSUE-22 | An edge node's heat in the resin beside its copper (a hot spot 36 % over the track at fine quality) | Medium | Fixed (round 5), verified |
| ISSUE-23 | DC drops and resistances only at 20 °C | Low | Added (round 5): every DC path at its temperature after Thermal |
| ISSUE-24 | Thermal mesh budget on a long narrow track (part of it 5-12 % cool at normal; the note's estimate low) | Medium-Low | Documented (fine quality resolves it); planner kept (refboard's hottest parts) |

### ISSUE-1: a boost's losses took the high side's conduction time for the switch duty
- **Pathway:** `ConverterSpec.pulse()` gives the duty as the high side's conduction time, V_in/V_out for a
  boost. That becomes `ConverterResult.duty`, which feeds `thermal.part_losses`. There `i_l = i_out/(1−d)`,
  `d_hs, d_ls = 1−d, d`, the diode `(1−d)·i_l·V_f` and the connectors' `i_in = i_out/(1−d)` all assumed d was the
  switch's duty.
- **Reaches:** `power.input_estimate` (the stage's input current, the DC input path's current), the thermal solve,
  current capacity.
- **Reproduce:** test_CV11[boost-False-5.0-20.0]: Q1 0.2 W (expected 0.6 W), L1 0.018 W (expected 0.16 W:
  I_L = 4 A, not 1.33 A); test_CV11[boost-True-12.0-36.0]: Q1 0.27 W (expected 0.54 W); test_CV13: the input
  current. The old test used D = ½, where both readings coincide.
- **Root cause:** two duty conventions in one codebase; `part_losses` kept the switch-duty one.
- **Fix:** `thermal.part_losses` treats d as the high side's conduction time in both topologies: I_L = I_out/d for
  a boost, the high side conducts d and the low side 1 − d, a boost diode conducts d, the connectors carry I_out/d.
- **Evidence:** CV-11 (5 cases), CV-13 (2), P-4 (60 random points) pass; on the baseline code CV-11 boost, CV-13
  fail. Buck results unchanged (CV-11 buck cases pass on both).

### ISSUE-5: line impedance of the signal path
- **Pathway:** `simulate._line_of` → `spectrum.stripline` (IPC-2141, centred) or `spectrum.microstrip`
  (single-correction Hammerstad) → `PathLine` → the line current, the reported Z0, the Bode responses.
- **Defects, against the 2D field solver:**
  - (a) IPC-2141 is valid for w/b < 0.35 only: −4 to −6 % at w/b 0.5, −12 % at 0.8, 4.7 Ω for 18 Ω at w/b 2,
    negative beyond about 2.5.
  - (b) The heights were the foils' centre-to-centre distance, not the dielectric: +35 µm on a 0.1 mm core.
  - (c) An inner layer was taken as centred between its neighbours: +30 to +40 % for a strip at a fifth of the
    spacing.
  - (d) The microstrip's εeff ignored the thickness: up to +26 %.
- **On refboard** (read-only, against the as-built cut with solder mask): outer layers old +21-22 %, new
  +3-4 % (the rest is mostly the solder mask, which the closed form ignores); inner layers old +51-53 %, new
  −7.5 to +8 %.
- **Fix:**
  - `spectrum.microstrip` is now Hammerstad & Jensen 1980 with thickness: within 0.8 % / 1.8 % for w/h ≥ 0.3.
  - `spectrum.stripline` is now Wheeler 1978: within 0.5 % for w/b 0.1-4.
  - New `spectrum.offset_stripline`: the combination of the two symmetric halves, within 1.5 % for an offset of
    0.35 or more, 5.5 % at 0.2, 10 % at 0.1, reading high.
  - `_line_of` passes `Stackup.dielectric_between` heights.
- **Evidence:** SP-2, SP-14 (4 geometries) pass; on the baseline code all fail.
- **Remaining:**
  - very asymmetric inner layers (nearer plane < 0.15 of the spacing) still read up to ~10 % high;
  - the solder mask is ignored (Z0 a few per cent high on outer layers);
  - a neighbour that is not a plane is taken as one.
  The SI module's field-solved cut (`SectionCache`) would remove all three, at ~0.1-0.4 s per stretch.

### ISSUE-8: impossible inputs
- **Reproduce** (`scratchpad/adversarial.py`, now SP-13 / CV-17):
  - a net with freq 0 or rise_time 0: `ZeroDivisionError` in Simulate;
  - duty 0: `IndexError`;
  - duty 1.2: a −1.7 dB margin;
  - amplitude −3.3 V: +301 dB;
  - a negative frequency: no result and no error;
  - a buck with V_out ≥ V_in, or a boost with V_out ≤ V_in: solved at a made-up duty of ½, with a buck drawing more
    input current than it delivers.
- **Fix:** `settings.net_problems` requires:
  - f, t_r, t_f > 0, and edges within the high / low time;
  - 0 < D < 1, amplitude > 0, current_a > 0;
  - no negative source or load values;
  - load_ohms > 0.

  The converter checks also refuse voltages that contradict the topology.

  Problems refuse the settings with messages, as the existing converter and DC-load checks do.

### ISSUE-4: a pin named twice in a DC rail
- **Reproduce:** test_DC4: loads (U2.1, 1 A) and (U2.1, 2 A). The rail failed with "the injected currents do not
  balance … a series part without a model, or a pin on another net?". `dcload._injections` keyed its feeds by
  pin, so the second replaced the first.
- **Fix:** a pin's feeds add node by node (as `pin_currents` already counted them). `_potential` takes the plain
  mean when a pin's feeds cancel (a load on the source pin itself).
- **Evidence:** DC-4 now equals one 3 A load to 1e-6.

### ISSUE-2: the fix advisor's input filter for a boost
- **Wrong figures:**
  - `middlebrook` and `filter_responses` used `res.v_in`, the switched V_out for a boost:
    |Z_in| = V_out²/P_in, (V_out/V_in)² too high (×9 for 12 → 36 V), so the stability check read too optimistic.
  - The filter's DCR loss and its current rating used pulse·duty = I_out instead of I_L.
  - Its capacitor's voltage text used V_out.
- **Fix:** `fix_advisor.input_side(spec, res)` gives (V_in, I_in), used at all four places.
- **Evidence:** CV-16.

### ISSUE-6: `current_a`
- **Documented (README):** "peak A at the fundamental".
- **Was:** the harmonics scaled by current_a/amplitude_v, so the fundamental carried c_1/A·current_a: 2/π of it
  for a fast 50 % square wave, 3.9 dB low.
- **Fix:** the spectrum is scaled so that harmonic 1 carries current_a.
- **Evidence:** SP-12.

### ISSUE-3: a boost known by its duty alone
- **Was:** without V_out, `pulse()` returned I_out as the inductor current; the ground split without an energy
  balance used 1 − d.
- **Fix:** I_L = I_out/d; the load's share of the input current is d.
- **Evidence:** CV-15.

### ISSUE-7: switch-node DC path (fixed in round 2)
- **What happened:** the path fed the averaged current: D from the high side's pads, 1 − D from the low side's.
  The copper actually carries the full current from each side in turn.
- **Consequence:** the copper loss and heat read D·(1−D)·I²·R_hl low, R_hl being the resistance between the
  switches' pads along the node. On the test buck that is 5.9 % (D = 0.1), 12.5 % (0.25) and 17 % (0.5) of the
  path's loss; near the high side's pads the heat read lower still. The densities and via currents for the checks
  were means, not RMS.
- **Fix (exact, and linear where it must be):** the time-averaged square of a two-state current is
  |J_mean|² + D(1−D)·|J_hs − J_ls|².
  - One more DC solve per stage (`ConverterSetup.dc_ripple`): 1 A in at the high side's pads, out at the low
    side's, which is J_hs − J_ls.
  - `dc_summary(ripple=)`: RMS densities, via and part currents; R and the loss gain D(1−D)·R_d.
  - The mean (`dc_vectors`) still superposes linearly in `combine_dc`; the variance is kept as `dc_ripple_sq`
    (heat, as a bridge's RMS density) and `dc_ripple_branch` (vias, in quadrature); the stages' switching is taken
    as independent.
  - Thermal adds the variance heat, scaled ∝ s² in the capacity search; Sharper map solves it too; split
    Simulates carry it (`compact_dc_branch`).
- **Evidence:** CV-28 (D = 0.1, 0.5): the loss equals D·P_hs + (1−D)·P_ls of the two states solved apart (0.2 %),
  and the density maps equal their RMS. `test_the_stages_dc_currents_add_up_on_one_board_model` (test_power)
  updated: the combined map is √(|2·J_mean|² + 2·variance), not 2·|J_mean|.

### ISSUE-9: the MIL-STD-461 LISN's port (fixed in round 2)
- MIL-STD-461G Figure 6 has 1 kΩ from the signal port to the case, in parallel with the receiver's 50 Ω (47.6 Ω).
  The code had the 50 Ω alone, so CE102 readings came out 20·log(50/47.6) = 0.42 dB high (conservative); the CE101
  lead model had the same port.
- **Fix:** `Lisn.R_p` (the port's own resistor), 1 kΩ on `mil461` and `CE101_LEAD`. **Evidence:** CV-6.
- Confirmed from the standard while there: the LISN impedance is specified with the power input unterminated
  (4.3.6 c), as modelled; Table II's bandwidths; CE102 Figure CE102-1 and its relaxations; CE101 Figures CE101-1 and
  -4; RE102 Figures -1 to -4. The 15 ms dwell is Table II's (the code cited Table III; comment corrected).

### ISSUE-10: the spread receiver's tuning search (fixed in round 2)
- **Reproduce:** a 500 kHz-wide triangle sweep at 10 kHz (harmonic 5 of 500 kHz, 20 %), RBW 9 kHz.
  `receiver_gain` read −14.01 dB; an independent receiver (direct convolution, tunings every RBW/32) reads
  −13.48 dB. A 400 kHz sweep at 30 kHz: −8.98 dB against −8.25 dB.
- **Root cause:** with the modulation rate near the RBW, the swept harmonic is a comb of lines one rate apart whose
  strongest lies anywhere in the band (here 110 kHz in). The search placed 25 coarse tunings across the band,
  dense ones only at the ends, then refined the 3 best; it missed the peak by 0.5-0.7 dB, optimistically.
- **Fix:** the whole band is scanned at RBW/2 (at most 2000 tunings, as random hopping already was), plus the
  dense ends; the 5 best are refined.
- **Evidence:** CV-30, 4 cases within 0.03 dB.

### Smaller observations (no change)
- The via plating density uses π·d·t, the IPC capacity π·(d+t)·t: ~8 % apart for 0.3 mm vias.
- All receivers' input capacitance sits at the route's end (`load_pf × receivers`).
- The inner-layer εr is the thickness-weighted mean of the dielectrics between the neighbours.
- The Tier 1 edge rule's h is the foils' centre-to-centre height: a limit ~17 % wider than with the dielectric
  (on a 0.2 mm core), so it flags slightly more (conservative).

## Phase 6-8: corrections and verification

Changed code (a diff against the baseline copy shows only these):

| File | Change |
|---|---|
| `analysis/thermal.py` | `part_losses`: the duty convention (ISSUE-1) |
| `analysis/fix_advisor.py` | `input_side`; Middlebrook, filter responses, filter loss and ratings (ISSUE-2) |
| `config/settings.py` | `ConverterSpec.pulse` (ISSUE-3); `net_problems`; converter voltage check (ISSUE-8) |
| `analysis/power.py` | `_output_runs`: a boost's load share d (ISSUE-3) |
| `analysis/dcload.py` | feeds add up per pin; `_potential` fallback (ISSUE-4) |
| `analysis/simulate.py` | `current_a` (ISSUE-6); `_line_of`: dielectric heights, offset stripline (ISSUE-5) |
| `emi/spectrum.py` | H&J 1980 microstrip, Wheeler stripline, `offset_stripline` (ISSUE-5) |
| `docs/ARCHITECTURE.md`, `ui/help.html` | the line model, the duty convention, ISSUE-7 |
| round 2: `analysis/power.py`, `analysis/thermal.py`, `analysis/sharper.py`, `analysis/simulate.py` | ISSUE-7: the switch node's variance run, `dc_summary(ripple=)`, heat, `combine_dc`, portability |
| round 2: `emi/conducted.py`, `emi/spread.py` | ISSUE-9 (`Lisn.R_p`), ISSUE-10 (the tuning search), the Table II citation |
| round 2: `tests/test_power.py` | the combined-view expectation (mean superposed, variance in quadrature) |

Regression evidence:
- Against the baseline code: the 8 regression cases of ISSUE-1/2/3/4/6 failed (the 3 buck and D = ½ cases
  passed, correctly), and so did the 20 cases of ISSUE-5/8.
- On the fixed code, `tests/test_validation_audit.py`: **75 passed** (95 s).
- Quality gates: `tools/dev/py311_check.py` 0 files rejected; `tools/dev/undocumented.py` 0 functions without a
  docstring; ruff finds no new issue in the changed source files.

Full suite on the final code: see "Final run" below.

## Round 2 (2026-10-18, branch `audit-2`)

The user: "continue with fixing the other issues as well a continue your audit", and fix the venv.

- **Venv:** the whole venv had been moved from `...\Dokumente\PCB-EMI\.venv`. Its editable install pointed at
  `PCB-EMI\src`, and every launcher (`pytest.exe`, `groundtruth.exe`, `pip.exe`) had the old interpreter built in,
  so re-linking the package alone would not have fixed it. It was rebuilt in place as `.venv` with the old one's
  exact versions as constraints (`out/audit_validation/venv_constraints.txt`): the editable install now points at
  this folder. Left out: the ad-hoc dev tools the old venv held (py-spy, pyflakes, vulture, pyopencl, pypdf);
  install them again if needed. `src/pcbemi.egg-info` (the project's old name, gitignored) is a harmless leftover
  that pip lists.
- **Fixed:** ISSUE-7 (switch node RMS), ISSUE-9 (MIL-461 LISN port), ISSUE-10 (spread tuning search).
- **Verified, round 1's open items:**
  - CV-24: the loop plant against a switching simulation. A first comparison sampled v_out at the switching
    instants and showed 4-15° of phase difference on the boost; that came from the measurement, not the code
    (the boost's pulsed output ripple), and vanished with cycle means.
  - CV-26 / SP-25: CE101, RE102, CE102, Table II and the LISN against MIL-STD-461G itself.
  - SP-21 to -24: the Tier 1 rules on constructed geometry.
  - CV-29: the fix advisor on a boost.
  - CV-30: the spread receiver.
- **Covered, reviewed:** plane-pair capacitance and cavity resonance (test_capacitance), shunt and op-amp loops on
  boards (test_path), Bode responses (test_transfer), victims' plate coupling and termination divider
  (test_stack, test_stage_victims), the fix advisor's other options (test_fix_advisor: every change against a full
  Simulate with it).
- **refboard, old code (fae19c9) against new (audit-2), every net and converter** (they are switched off
  in the user's file), same settings, the board only read:

  | | Old | New | After rounds 3 and 4 (2026-10-18 evening) |
  |---|---|---|---|
  | Line Z0, outer / inner | 52.7 / 54.5 Ω | 44.8 / 38.6 Ω | field-solved cut: 43.1-43.8 / 35.6-41.7 Ω |
  | Worst margin SPI_SCK / SPI_MISO / SPI_MOSI | +15.3 / +18.8 / +18.8 dB | +13.9 / +18.1 / +17.8 dB | +11.4 / +14.8 / +15.4 dB; with lossy path lines (round 4) +11.7 / +15.1 / +15.7 dB |
  | Other nets' worst margins | – | within −0.7 to +0.6 dB of old | DBG_CLK +32.8 → +40.5 dB; Net-(U41--) +45.7 → +22.1 and ADC_SENSE_1 +34.2 → +21.4 dB, a lossless line at a resonance: with the lines' loss (round 4) +30.1, ADC_SENSE_B +33.6; the rest within −1.5 to +2.1 dB |
  | conv1 switch-node copper loss, sustained density | 19.5 mW, 28.5 A/mm² | 27.7 mW, 35.9 A/mm² | 29.7 mW, 37.4 A/mm² |
  | conv2 switch-node copper loss | 17.6 mW | 20.3 mW | 21.5 mW |
  | Hot-loop L, radiated and conducted margins, other DC paths | – | unchanged | hot loops +6 % (conv1 1.48 → 1.57 nH), margins within 0.2 dB, control loops unchanged |

  The last column: the current board (`Downloads\refboard\refboard.kicad_pcb`, 2026-10-17, the same results as round
  2's board where the code did not change: conv1's loop 11.2 kHz / 76.8° / 20.2 dB, 37 errors, 50 warnings),
  `out/refboard_refresh/now2/`, 18 min on 16 CPU threads; with lossy path lines `out/path_loss/full/` (the converters and the
  issue counts the same).

  The four stages are bucks with CISPR 32 and no spread, so ISSUE-1, -9 and -10 do not show there. The emission
  margins move little because these short lines are capacitive loads at most harmonics; long or terminated lines
  depend on Z0 more.

## Round 3 (2026-10-18, branch `audit-3`)

The user: "Fix this" (inner-layer Z0 and solder mask), "Is that a bad thing?" (interleaved phases), "Try to fix this"
(resonance heights above 1 GHz), and the MIL-STD-461 sources downloaded for review.

- **ISSUE-5's remainder fixed (SP-26).** A path's line is now the field-solved cut of the board at its longest track
  on the main layer (`analysis/si.SectionCache`, the SI module's cuts: as-built planes, laminate between the foils,
  solder mask), once per model (`simulate.line_cache`); the closed forms remain the fallback where no cut can be
  made. Test: the cut against a hand-built section within 1 % on In1.Cu and on B.Cu with its mask; the closed form
  differs by more. On refboard (read-only) the closed forms had read 3-4 % high on the outer layers
  (43.0-43.6 Ω by the cut) and −7.5 to +8.3 % on the inner ones (35.6-41.7 Ω); one stretch (U41−) has no cut there
  and keeps the closed form.
- **MIL-STD-461H** (17 April 2026, supersedes 461G; the full standard is in the downloads). Against 461G, for what
  the code uses: RE102-3 now has "Space and Helicopters" from 10 kHz, fixed wing external from 2 MHz in both
  editions. The aircraft key had the 10 kHz start; it is now three keys: `re102_aircraft_external` (fixed wing,
  2 MHz-18 GHz), `re102_helicopter`, `re102_space` (10 kHz-18 GHz). CE101-1 extends to 20 kHz in 461H; the code
  follows 461G (to 10 kHz). The LISN, CE102, Table II, CE101-4 and RE102-1/-2/-4 are unchanged.
- **Interleaved phases (ISSUE-7's assumption): no error for DC and thermal.** The switching variance
  D(1−D)·|J_hs − J_ls|² is confined to each switch node's own copper, and two stages' switch nodes are different
  nets, so their cross term is exactly zero, locked or not. The combined *emission* of interleaved stages is
  not modelled (README, not done; it followed in round 4, `analysis/interleave.py`).
- **Resonances above 1 GHz (SP-19): the cause and a fix.**
  - The loss physics converges: a plate pair's cavity Q 35.6 against 36.0 by 1/Q = tanδ + δs/h, its peaks within
    0.3 dB from d = 1 to 0.25 mm. The demo board converges within ~1 dB.
  - What does not: copper narrower than the grid. A 15 × 15 mm island joined to its plate by a 0.35 × 3 mm neck
    (~740 MHz) read 900+ / 900+ / 832 / 881 / 722 / 793 / 735 MHz at d = 1.0 / 0.7 / 0.5 / 0.35 / 0.25 / 0.15 / 0.1 mm; the same island with a
    3 mm neck converged at fine grids (1240 / 1243 MHz at 0.15 / 0.1 mm). Every strip was a full cell wide, so a neck
    conducted as if it were a pitch wide, and its inductance was the grid's.
  - Fix (`peec.Grid.wx/wy/ox/oy`, `PlaneStack._widths`, CPU and GPU): a strip is as wide as the copper the sub-grid
    sees cross its border, R/φ and the narrower strip's partial self inductance; side-by-side partial strips get
    their mutual inductance for their real widths and centre distance. Now 797 / 756 / 736 / 764 / 717 MHz from 1.0 to
    0.25 mm, a ±5 % scatter around ~750 MHz where it was 722 to 900+. At 0.15 and 0.1 mm Simulate takes no sub-grid
    (the grid itself is the 0.15 mm sampling), so strips stayed full there (793 / 735 MHz); with the 2 × 2 sub-grid
    every model now takes (branch `small-fixes`), 769 / 742 MHz. The 3 mm neck: 1237 / 1254 / 1269 / 1252 / 1271 MHz from 1.0
    to 0.25 mm (1296 / 1349 / 1324 / 1275 / 1294 before; 1240 at 0.15 mm). On
    one 0.35 mm grid, the neck aligned with a cell row or straddling two reads 751 / 759 MHz (754 / 817 before).
  - Densities follow: the DC maps, peaks, thermal heat and bridge RMS maps take a strip's current over its own
    width (a 0.35 mm neck on a 1 mm grid read about a third of its A/mm²); the heat adds up to the solver's loss
    (CV-28).
  - refboard's SPI_SCK board-wide model at 1x / 2x / 4x, the same 25 harmonics 540-1460 MHz, before
    (`out/converge/spi_sck_head_*.json`, this round's starting code, a worktree of 20ec0a9) and after
    (`spi_sck_widths*.json`). The rms (max) |m| difference between grids, before → after:

    | | 1x vs 2x | 2x vs 4x |
    |---|---|---|
    | 0.5-1 GHz | 2.7 (7.8) → 6.3 (17.2) dB | 1.1 (3.3) → 1.5 (2.7) dB |
    | 1-1.5 GHz | 7.0 (16.7) → 4.0 (8.0) dB | 5.3 (8.3) → 4.4 (7.0) dB |

    The largest mode (F.Cu GND / In1 +3V3 at (119-121, 128-130) mm by C54 / C55) was at 1060 / 1100 / 1060 MHz
    (139 / 61 / 53 mm²) and is at 940 / 1020 / 1020 MHz (113 / 69 / 78 mm²): 2x and 4x agree on it now, 1x places it
    8 % low, inside 0.5-1 GHz, hence that band's 1x-vs-2x number. Above 1 GHz 4x has a peak at 1260-1300 MHz that 2x
    has not. `grid_sensitive_note` now applies from 600 MHz (it was 1 GHz), so the mode is flagged at 1x too. The
    20 MHz loop is the same before and after (14.97 / 15.04 mm²). Which frequency is right for the mode (1020 or
    1060 MHz) would take 8x.
- **Not changed:** the combined emission of interleaved stages. (CE101 to 20 kHz under 461H followed as a setting,
  `analysis.mil461`, on branch `mil461h`.) (The sub-grid for cells of
  0.15 mm and less followed on branch `small-fixes`.)

## Round 4 (2026-10-18, branch `next-steps`, on the bigger machine)
The items left in "Remaining risks" (docs/NEXT_STEPS.md), on the 16-thread, 32 GB machine with an RTX 3050. The
refboard board is the user's copy `refboard.kicad_pcb` (read only); its 1x convergence run reproduces round 3's numbers to
the last digit or two.
- **SP-19, the 8x run.** SPI_SCK's board-wide model at 8x (0.305 mm, 256 152 nodes, the same 25 harmonics,
  `out/converge/spi_sck_widths_8x.json`, 44 min on 4 threads). It first failed to converge at almost every
  frequency: GMRES's Krylov basis was limited to 400 MB (`GMRES_MEMORY`), a restart of ~26 at ~1 M unknowns, and a
  short restart stalls near a resonance (`spi_sck_widths_8x_restart26.log`). With ~150 every solve converged in
  116-163 iterations. A plugin Simulate at 8x builds the same model (the node budget scales with the resolution),
  so the restart now has a floor, `GMRES_RESTART_MIN` = 100 (`peec.gmres_restart`; the memory planner,
  `simulate.solve_bytes`, counts the longer basis): 1020 / 1300 MHz at 8x then converge in 284 / 260 iterations
  (`probe_8x_restart_floor.log`). Smaller models are unchanged (they restart at 200 already).
  The rms (max) |m| difference between grids:

  | | 1x vs 2x | 2x vs 4x | 4x vs 8x |
  |---|---|---|---|
  | 0.5-1 GHz | 6.3 (17.2) dB | 1.5 (2.7) dB | **0.8 (1.6) dB** |
  | 1-1.5 GHz | 4.0 (8.0) dB | 4.4 (7.0) dB | **2.9 (5.1) dB** |

  Below 1 GHz 4x is converged. Above it the differences keep shrinking but ~3 dB remain. 4x's peak at 1260-1300 MHz
  (45-52 mm²) is not at 8x (25-35 mm²): at 1280 MHz both grids excite the same mode, the +3V3 pour on F.Cu against
  the +3V3 plane on In1 around (120-123, 123) mm through the same vias and C53, with 11.6 vs 8.5 A/A of
  displacement current (`hot_1280_4x.log`, `hot_1280_8x.log`): one mode a few per cent apart in frequency, no
  connection that exists on one grid only. The F.Cu/In1 mode by C54/C55 stays at 1020 MHz at 2x, 4x and 8x
  (69 / 78 / 62 mm²). `grid_sensitive_note` now names 4x for a peak below 1 GHz (none from 4x on) and 8x above it
  (from 8x on it says the height is good to a few dB). 16x would need ~4x the nodes again, more than this
  machine's memory alongside the solve.
- **ISSUE-5's remainder (line cuts).** `tools/dev/line_cut_check.py` on all 14 nets: one path fell back on the
  closed forms, Net-(U41--) (1.8 mm of track: the middle of its longest track is in a pad's copper). `_line_of` now
  tries the longest track at its middle, then a quarter from either end, then the next two longest tracks
  (`LINE_CUT_TRACKS`); U41- reads 43.8 Ω (closed form 44.8), and no path falls back. Test: a track that widens
  into a pour of its own net at its middle reads the line of the same track without the pour within 1 %
  (`test_SP26_a_stretch_without_a_cut_at_its_middle_takes_one_further_along`; it fails on the old code).
  Net-(U51-VIB) reads 60.6 Ω against the closed form's 38.6 (In1.Cu): a cut that sees its real neighbourhood,
  not a fallback.
- **Open items after round 4 (the user: "finish those").** Interleaving: CE101 combined per group (each stage's
  harmonics in the limit's range times its complex CE101 transfer; the limit at the stages' input current together),
  tested end to end on a 2 kHz pair (180°: the fundamental cancels, 2·f_sw +6.02 dB) and on two boosts (their
  ripple, the same). GPU: a model larger than 80 % of the device's free memory is solved on the CPU before any
  upload (`DeviceTooSmall`; test: a forced tiny device, the CPU's results). Path loss: the plane from Johnson's
  spread (above). README: the safety figures (38 errors / 13 warnings, C52 over its rating, the switch nodes at
  95.5 / 95.9 V of 100 V) and the PDN grids (0.86 vs 0.59 mm within 1-5 % at 100 MHz, margins within 0.4 dB) from the
  current board.
- **SP-19 at 16x.** SPI_SCK's board-wide model at 16x (493 303 nodes, 1-1.5 GHz, `spi_sck_widths_16x.json`): 8x
  vs 16x 2.3 dB rms point by point; the largest mode 78 / 62 / 57 mm² at 4x / 8x / 16x; the band's worst margin
  +14.1 / +17.6 / +15.8 dB. The worst margin settles to ±2 dB from 4x on and 8x does not narrow it, so the grid note
  now asks for 4x everywhere and gives that ±2 dB above 1 GHz (it asked for 8x there after the 8x run).
- **Copper narrower than the 0.15 mm sampling.** `tools/dev/neck_converge.py`, the 0.35 mm neck on seven grids
  (1.0 to 0.1 mm, `out/neck/`): at Simulate's sampling (0.15 mm, at most 6 × 6 per cell) 763 / 758 / 736 / 762 /
  716 / 768 / 743 MHz, ±3.5 %; at 0.075 mm and up to 12 × 12, 763 / 783 / 775 / 763 / 807 / 768 / 743 MHz, ±4.1 %.
  A finer sampling does not narrow the spread (NEXT_STEPS asked for ±2 % before trying it on refboard), so `RASTER_MM`
  stays: the remaining scatter is how the grid falls on the geometry, ±4 % on a resonance set by a neck narrower
  than the pitch.
- **Loss in the signal path's lines (NEXT_STEPS 6, at the user's "Fix those").** `PathLine.alpha` (copper from the
  skin depth, strip and plane alike [A36]; dielectric G = ωC tan δ with the filling factor), γ = α + jβ in the
  cascade. Verified: a matched 100 mm microstrip's end voltage against e^(-αl) with Pozar's α at 0.3 / 1 / 3 GHz
  within 0.5 %, an open quarter-wave stub's input against Z0·tanh(αl) within 0.5 % (tests/test_path.py). On refboard:
  ADC_SENSE_1 +21.4 → +33.5 dB (C41 carries 1.0 × the input current, not 4.5 ×), ADC_SENSE_B +30.1 → +35.4,
  the SPI nets +0.4 dB, the converters and the issue counts unchanged (`out/path_loss/full/`). With the return
  plane's loss from Johnson's spread instead of "as much as the strip" (A36 revised, `plane_resistance`, the closed
  form within 0.1 % of the integrated spread): +30.1, +33.6, +0.3 dB (`out/path_loss/johnson/`). Net-(U41--) stays at
  +22.1 dB: its worst is a board-wide plane resonance at 1590 MHz, not the path (the grid note applies).
- **What the analog nets' numbers mean.** Net-(U41--), /MCU/ADC_SENSE_1 and _2 ran on detection's generic
  10 MHz / 2 ns (`class: Signal`, unreviewed): a current-sense signal of a few kHz behind an op-amp (0.5 V/µs) has
  nothing near 310 MHz or 1.59 GHz, so their margins there (and the line-loss change on ADC_SENSE_1) describe a
  signal that does not exist. Their real concern is susceptibility (victims.py). Detection now gives a net its
  driving op-amp's fastest full swing where the op-amp has the data [A37]: Net-(U41--) 5.28 µs at 48.2 kHz; the
  ADC paths start at the current-sense amplifier (no such data), so they keep 10 MHz / 2 ns until their signal is set by hand.
  Set by hand on 2026-10-22: 1 kHz, 2 µs (the current-sense amplifier's pulse response at R_GAIN 10 kΩ; 540 ns from its 650 kHz
  bandwidth at 2.5 kΩ already ended the spectrum at 5.9 MHz), so they have no radiated worst case (CISPR starts at
  30 MHz) and no plane-resonance warning.
- **The GPU path on a small GPU (NEXT_STEPS 7).** All of it is complex128, which a GeForce card runs at 1/64 of
  its FP32 rate: the RTX 3050 Laptop GPU was 3.5 × slower than the CPU on a small board and > 6 × on refboard, and two
  processes on it (a split Simulate's workers) stalled each other for hours (`tools/dev/gpu_contention.py`). `auto`
  now times the solver's convolution on the device against the CPU and uses it from 1.5 × (`gpu._speedup`; the
  3050: 0.3-0.8 ×, declined with the reason in the run's summary); one process at a time holds a device
  (`gpu._DeviceLock`, taken before anything runs on it, the speed check included). With the GPU visible,
  test_split's lead-split test passes (it hung for hours), and two `on` processes take turns (38 s and 74 s).
  Tests: a slower device declined with its ratio, a busy device leaves auto on the CPU without touching it.
- **Interleaved stages (the user: "Yes, build it").** `analysis/interleave.py` (ARCHITECTURE "Interleaved stages",
  REFERENCES A35). Verified: the phasors against the DFT of sampled trapezoids and triangles (0.002 rad, 0.2 %),
  the ringing rational against `ringing_response`; 180° and 120° sums exactly; two identical stages end to end
  (180°: the fundamental falls by > 60 dB, 2·f_sw +6.02 dB; in phase +6.02 dB conducted and radiated). On refboard,
  conv1 + conv2 (detection proposes "U43 phases", 0° / 180°): conducted worst −38.6 dB together, −39.6 in phase,
  −38.8 / −27.9 alone (conv1's D = 0.51 fundamental dominates; conv2's D = 0.095 adds little); radiated −21.6 dB
  together at 161 MHz, −25.4 in phase, −19.8 / −21.0 alone (`out/interleave/`).

## Round 5 (2026-10-19 to -20, branch `audit-5`)

A second, deeper round on the physics, the assumptions and the references, with a track narrowed from 0.4 to 0.1 mm
followed through every calculation. The full record (the model-by-model audit, the reference register, the track-
width report, the issue log ISSUE-11 to -24 with evidence, the benchmarks, the real board, the final assessment) is
[PHYSICS_AUDIT.md](PHYSICS_AUDIT.md); the tests are tests/test_track_width.py (TW-1 to TW-15) and
tests/test_physics_audit.py (PA-1 to PA-4), against independent closed forms, shapely's geometry and two reference
solvers written for the round (tests/refsolvers.py). In short:
- The PEEC grid's strips now carry the copper's exact width across their cell border, and its nodes the exact copper
  area, with a density whose heat is the strips' I²R (ISSUE-11, -12): a track's R' within 1 % of ρ/(w·t) for
  0.05-0.4 mm at 0°, 30° and 45° and any grid position (before: 0.43 to 1.81 ×; round 6 found narrower-than-a-cell
  tracks +1 to +3.6 % at shallow and some other angles, ISSUE-31), the thermal heat equal to the solved loss
  (before: up to 2 ×). A narrow band's change of width is taken in series along its strips (ISSUE-21: a 2 mm neck
  −2.9 % at 1x, was −9 %); in copper wider than 4 cells a step stays within ±d/2 (A39).
- The sustained density counts only the net's own copper (ISSUE-13); the temperature map shows each cell's hottest
  point (ISSUE-14); a gap is never bridged (ISSUE-15); the skin effect is the exact one-sided slab's (ISSUE-16); plate
  capacitance takes the dielectrics in series (ISSUE-17); three references corrected (ISSUE-18).
- The thermal solve, given the right heat, matches an independent 2D cross-section within 2 % for 0.1-0.4 mm tracks.
  Its heat now holds the via barrels, the hot loop's switching current and the inductor's ripple (ISSUE-20), each in
  its own copper, not beside it (ISSUE-22: fine quality had shown hot spots 36 % over a track); after Thermal every DC
  path is also given at its temperature (ISSUE-23).
- The plugin's Simulate reads the board again first and reloads it when KiCad's copy changed (ISSUE-19).
- Documented, not changed: the thermal mesh's budget on long narrow tracks (ISSUE-24: fine quality).

## Round 6 (2026-10-20, branch `audit-6`)

A numerical audit: whether the solvers solve the physics accurately and reliably (stopping tests, convergence under
refinement against independent references, adversarial copper, metamorphic properties, stale state, failure
handling). The record is [NUMERICS_AUDIT.md](NUMERICS_AUDIT.md); the tests are tests/test_numerics_audit.py
(ISSUE-25 to -32, NA-1 to NA-8) and one window test. In short:
- Verified adequate as shipped: GMRES's rtol 1e-5 (a 1e-10 rerun moves refboard's results by ≤ 0.007 dB, its DC paths
  not in the 6th digit), the thermal tolerances (1e-5 of the rise), the cross-section solver (≤ 0.3 % of Cohn's exact
  results for w/b 0.02-8, s/b 0.01-1), the DC grid on bends, branches and junctions (≤ 0.8 % at 1x against a sheet
  solve with GroundTruth's own pad feed, falling with the grid), and every metamorphic property (re-drawn and
  reordered copper bit-identical, reciprocity / linearity / Tellegen to 1e-15, rotations and shifts ≤ 0.44 %).
- Fixed: a failed DC path (or a motor bridge leg's solve) was left out of the loss, efficiency and heat silently
  (ISSUE-25); a stalled thermal CG read as settled, and a reused AMG hierarchy out of budget crashed (ISSUE-26); the
  peak current density was the grid's, diverging at corners (ISSUE-27: now over 0.25 mm, A45); the inductance
  kernel's near field read a plane pair's sheet inductance up to 20 % low where the layers are close against the
  cell (ISSUE-28); the plugin showed and heated results of an earlier board or settings (ISSUE-29); zero copper or
  dielectric thickness was accepted silently and inconsistently (ISSUE-30). On the real board: the reported worst emission was an
  interpolation once the solve budget was spent (ISSUE-32: refboard SPI_SCK +13.2 dB reported against +8.4 dB with
  every harmonic solved on the same code; now +7.85 dB, equal to the sweep).
- Documented: a track narrower than a cell is +1 to +3.6 % resistive at shallow and some other angles at 1x
  (ISSUE-31, converging; round 5 had checked 0°, 30°, 45°).
- Model uncertainty kept apart: the pads' feed (A42), the plane pairs' missing fringing capacitance (A46: a cavity
  ~+1.5 % high in the limit).

## Round 7 (2026-10-22, branch `audit-7`)

An independent scientific audit of the analog features (DC-bias derating, MNA, op-amp loop gain and stability,
transfer functions and poles / zeros, the step response, the bandwidth check, the ADC settings, the presentation),
findings documented before any change. The record is [ANALOG_AUDIT.md](ANALOG_AUDIT.md); the benchmarks
`tools/dev/analog_audit.py` (hand-derived expectations) and `tools/dev/lcapy_reference.py` (Lcapy, an independent
symbolic nodal analysis in its own venv; no SPICE simulator is installed here). In short:
- Verified as shipped: the MNA solver (closed forms to 1e-15; seven circuits against Lcapy, H within 3e-13, roots
  within 5e-13), the loop gain (A·β by hand to 1e-10, R_O's capacitive loading included), the DC-bias curve (its
  closed forms exact), the legend and hover notes.
- Fixed (AA-1 to AA-8, AA-12 to AA-14): the voltage across a capacitor is the board's linear DC operating point (it
  was a per-net bound: a divider's midpoint 12 V for 6 V, a feedback capacitor 5 V for 0 V); a negative rail keeps its
  sign (±12 V read 0 V, for the derating and the cap_voltage check); positive feedback is unstable (it read 270°);
  the smallest margin of every crossover (the first read 98° for 27°); the bandwidth below the passband gain (a Q 2
  low-pass read 22 % low and passed its limit); the step resolves its ringing (Q 300: 25 % for 99.5 %) and an
  unstable step has no final value; doublets cancel only within 0.1 % of |Re p| (a Q 2000 pair hid 12 dB).
- Documented: roots below 1 mHz listed at the origin (AA-9), the derating's small-signal scope (AA-10, Murata's
  measurement conditions), the ADC settings' meaning (AA-11).
- Refboard: one of 89 capacitors with a curve moved by more than 0.5 V (C51, 55 → 52.5 V); C41 / C50 unchanged.

## Round 8 (2026-11-04, branch `peec-audit`)

An adversarial audit of the field solver's code changed since round 6 (about 3200 lines: the float32 Krylov basis,
the true-residual stop, memory-planned solve groups, the sparse backends, the plane pairs' face-gap inductance,
whole-pad soldering, terminal sheets, the electro-thermal coupling). Each confirmed defect has a regression test that
fails on the code before its fix, checked against an archive of the old source (pytest takes `pythonpath` from
pyproject.toml: a PYTHONPATH override does not switch the code under test). In short:
- Fixed:
  - P8-2 (high): the electro-thermal rounds from the second on re-solved Thermal with Simulate's 20 °C currents and
    reported the uncoupled result as settled (the test buck at 8 A: 211.47 °C for the fixed point's 212.82 °C);
    `test_every_round_heats_the_board_with_its_own_currents_and_settles_on_a_fixed_point`.
  - S8-1 (high): PARDISO aborted any process that had loaded PyTorch ("OMP: Error #15", exit 3: every Simulate on a
    machine with both `install_gpu.py` and `install_sparse.py`); MKL's sequential threading layer.
  - P8-1: a plane strip's slab impedance froze past 30 skin depths (-10 % at 70 µm and 1 GHz, -43 % at 35 µm and
    10 GHz against the coth form).
  - P8-6: a pad's nodes were those strictly inside it, one cell short on average: a strip with a 10 mm pad read
    0.92-0.98 of its closed form at 0.1-0.4 mm cells, now 0.998 at any grid offset [A88].
  - S8-2 to S8-7: PARDISO's memory planned 1.2-2.2x low [A86]; the least-fill rung switched to SuperLU (3.7-10x the
    memory); a run's backend fallbacks miscounted; an earlier run's backend choice kept; Accelerate's singular status
    taken for memory (by review, no Mac here); int32 index overflow refused.
  - G8-1: kernels computed for the first asker's bit-variant of a layer gap and cached under a rounded key: a
    Simulate's numbers moved by up to 2e-8 with the cache's history (the grouped-solves test's full-suite failure)
    [A85]. Follow-up (2026-11-05, branch `gmres-hygiene`): the same class in the plane stack's frequency key (f to
    1 mHz, computed for the first asker's f), the board models' key (region and pitch to 1 µm / 1 nm, built for
    the first caller's), the ideal reference model's and the cross-section cuts' (rounded geometry); each now
    computes for its key, with a test each.
  - E-series follow-ups of the signal-path audit and a board-wide model that never converged (a 1 TΩ open-part
    branch as a lone pad's only link [A84]) were merged before this round.
- Verified: the float32 basis never reports a wrong answer as converged (162 adversarial systems, extreme copper,
  refboard: iterations equal, errors equal to the float64 basis'); grouping, admission and thread count are
  bit-identical; PARDISO and SuperLU agree within 4e-6 dB with identical iterations; the GPU path on a real GPU
  for the first time (a 4 GB laptop RTX 3050, refboard's clock net and first buck stage, every solve on the
  device): 1879 numbers within 2e-6 dB / 1.4e-6 relative of the CPU's, at 0.56x its speed; two-layer plane pairs within
  0.3-3.6 % of the closed forms and converging; power balance and symmetry of the pad and terminal models.
- Limitations, quantified: a plane between two others reads low at high frequency (-6 % at 0.2 mm / 35 µm, -26 % at
  0.1 mm / 70 µm; +52 % before the face-gap change) and a floating plane does not screen (+5.5 %) (P8-3,
  P8-4: fixed since, branch `plane-screening`, below, as a switch that is off by default: `analysis.plane_screening`, Preferences, `--plane-screening`); thin dielectrics (h < t) +7 % at low frequency (P8-5: explained, below); a via's joints snap per layer, ±3 % of
  a plane-pair port's L at 0.4 mm cells (fixed for the joints since, branch `via-joints` [A89]: one pattern fixed
  to the grid, the same points on every layer; a radial plane pair, the coaxial line from a 0.3 mm via, spread
  ±3.6 % over the grid offsets at 0.4 and 0.2 mm cells and ±2.2 % at 0.1 mm, now ±0.4 % at each, 0.93 / 0.98 / 0.98
  of the closed form; the 20 mm line fed at a pad keeps ±2.5-5 % at 0.4 mm from its pads, clearance holes and the
  joints' centre now on the node: 0.727 / 0.773 / 0.807 nH, ±0.3 % at 0.2 mm); the rounded joints still stepped 15 % where a ring gained its second joint (drill/d 0.70 -> 0.75), fixed since, branch `via-joint-weights` [A95]: bilinear weights over the nodes round the barrel, 0.93-0.96 of the closed form from drill/d 0.5 to 1.25 at 0.4 mm cells, 0.99-1.02 at 0.2 mm; a failing solve could cost twice the operator products (G8-3, fixed since, branch `gmres-hygiene`: a cycle restarts after 4 missed true-residual checks [A91]; 88 products for 56 iterations where it took 1584 for 800, converging solves unchanged); results move by
  up to 6e-7 under memory pressure (diagonal pivots, G8-4); the thermal mesh planner flips refinement on 1e-9 input
  changes. Fixed since (branch `thermal-planner`, [A90]): the planner ranks its blocks' error estimates in 1 % steps,
  ties in block order (where the budget ran out among blocks of equal error their last bits chose), and the
  electro-thermal rounds solve on the first solve's mesh. The test buck's coupled heat moved by 1e-12 to 1e-3
  (7 levels x 4 seeds): before, 4 of 28 runs got 266,388 unknowns instead of 242,388 and t_max 213.42 instead of
  213.04 °C (at 1e-10, 1e-9 and 1e-6); now all 28 the same mesh, t_max within 1e-6 K up to 1e-8 and moving linearly
  with the heat above (±0.06 K at 1e-3); the unperturbed mesh and temperatures identical to before.
  `test_the_mesh_does_not_follow_the_last_bits_of_the_heat`, `test_equal_errors_rank_alike_so_the_last_bits_do_not_pick_the_mesh`.
- Refboard (the 6-layer copy, settings from detection): the pad rule moves DC paths' resistances by up to -7 % and
  a buck's hot loop 1.169 → 1.152 nH.
- Follow-up, branch `plane-screening` (P8-3, P8-4, P8-5; ARCHITECTURE "A plane between two others", REFERENCES A92,
  A93):
  - P8-3 / P8-4 fixed: a layer with copper of other layers above and below it is two current sheets, one per face,
    joined by the slab's one-dimensional two-port [Dowell 1966] [Ferreira 1994] (a sum and a difference mode; the
    free space between the sheets de-embedded, so the pair is exact in 1D at every frequency). Against the exact slab-
    stack values at 0.4 / 0.2 / 0.1 mm cells: the middle plane's L'(f)/L'(1 MHz) within 0.7 / 0.2 / 0.1 % from 10 kHz
    to 100 MHz (before 0.76 at 30 MHz and 0.73 at 100 MHz for 0.1 mm / 70 µm; 0.93 at 100 MHz for 0.2 mm / 35 µm); the
    floating plane against the same stack without it within 0.7 % (before +4.7 % at 30 MHz, +6.7 % at 100 MHz),
    1e-3 at 10 kHz. Absolute L' is the 1D exact value plus the strips' edge fringing, +1.1 to +3.3 % converging.
    tests/test_plane_screening.py fail on the code before (the old archive: the middle plane's trend, the floating
    plane's ratio, the structure and the two-port).
  - Cost: the unknowns of a six-layer board's board-wide model +35 % (the factorised matrix unchanged), kernels
    ×2.8, GMRES iterations ×1.1-1.9 and a solve ×1.3-2.5 at 20-400 MHz; a plane pair and the DC model cost nothing
    more. Since 2026-11-06 (branch `screening-precond`, REFERENCES A94) the iterations are ×1.0-1.2: the face
    pairs did not share the narrow-strip corrections (`dL`, `M_near`), so at every edge strip their difference
    inductance L_aa − L_ab (≈ μ0t, 21 pH) took the corrections whole and went negative (−26 pH): the partial
    inductance matrix was not positive definite, no positive preconditioner followed it. With the corrections
    between the faces too: a clock net's Simulate on the six-layer copy 155 s and 870 iterations on (was 488 s and
    3 054), 129 s and 933 off (unchanged); board-wide solves 51 / 52 / 54 iterations at 20 / 60 / 260 MHz (off 49 / 51
    / 52; was 67 / 100 / 170) and 92 at 1.58 GHz (off 80; was 439). tests/test_plane_screening.py (the difference
    block 15-25 pH, positive definiteness, the iteration ratio) fail on the code before. The answer moves with the
    fix (the old matrix was indefinite): on the copy's first net the board-wide loop inductance +0.2 to +0.8 % and
    its loop resistance −2 % (60 MHz) to −14 % (900 MHz), the reported loop inductance 13.52 → 13.54 nH, emission
    levels up to 1.5 dB (partly the adaptive frequencies). On the 6-layer copy at the same frequencies the first net's loop inductance moves −0.9 to −1.2 % and its
    dipole moment +2.6 to +5.1 %.
  - P8-5 explained, not a model defect: the +7 % came from the audit's 20 / 40 mm point-fed lines (their ends'
    difference over a 10 mm width) and a zero-thickness reference; against two uniform plates' exact energy the line
    reads +8.9 / +2.9 / +1.5 % at 0.4 / 0.2 / 0.1 mm cells (10 mm wide), converging first order; the same cells on
    40 / 80 mm lines +1.1 %.

## Round 9 (2026-11-10, branch `audit-9`)

The power stages' physics again, against references that share nothing with the code: a time-domain simulation of
the switched circuit (each interval's exact exponential, the on-time regulated to the load current), the FFT of the
sampled hot-loop current, closed forms written out. The benchmarks are `tools/dev/converter_audit.py` (34 cases: 10
failed on the code before the round, none after), the regression tests tests/test_converter_audit.py (and
tests/test_efficiency.py for F9-5); REFERENCES A96, A97.

| ID | Finding | Severity | Status |
|---|---|---|---|
| F9-1 | The hot loop's current pulse was a flat trapezoid: the inductor's ripple on its top was left out of the spectrum. Odd harmonics within 0.9 dB, but a stage near D = ½ read its even harmonics up to 12.8 dB low (10 A, 4.9 A p-p, D = 0.509: the 2nd 0.18 A for 0.79 A), and exactly zero at D = ½: the harmonics two phases 180° apart leave at the input. A boost's rectifier pulse (a falling top) likewise. | High (interleaved stages, stages near ½ duty) | Fixed [A97]: `power.pulse_shape`, `pulse_harmonics(ripple=)`, the phase in `interleave.trapezoid_phase`; within 0.01 dB of the sampled waveform |
| F9-2 | The main switch's overlap loss took the mean inductor current at every hard edge. A synchronous stage turns on at the ripple's valley (where the dead-time model already had it): ½·V·(I − ΔI/2)·t·f_sw. 48 V, 5 A, 3.8 A p-p: 0.30 W reported for 0.185 W (+62 %). A diode stage's two edges (valley + peak = 2·I) were right except where the valley is clamped at zero. | Medium | Fixed [A96]: `thermal.hard_edge_current` (the fix advisor's loss change too) |
| F9-3 | A boost with both switches in one IC (`switch:`) had no switching, output-charge or recovery loss: the IC was taken as the rectifier only. | Medium | Fixed: the IC is the main switch |
| F9-4 | A side's parallel main switches each got the whole Q_oss·V·f_sw (`q_oss` is the side's switches together): n times the loss. | Medium | Fixed: shared, as the overlap and the recovery were |
| F9-5 | One operating point had two efficiencies: the stage's (input current, the DC input path's current, the verify gate's `efficiency`) left out the gate drive and the controller's supply, the efficiency view had them (the test buck: 96.45 % against 95.95 %). | Medium-Low | Fixed: `efficiency.fixed_losses` in `power.input_estimate` (`fixed_w`) |
| F9-6 | L·di/dt took the mean current; the loop commutates the ripple's peak at the high side's turn-off: low by ΔI/(2·I). | Medium-Low | Fixed [A96]: L·(I + ΔI/2)/t_r in Simulate, the issue's text and the fix advisor |
| F9-7 | `groundtruth simulate --help` raised (a bare % in the `--plane-screening` help text). | Low | Fixed |

- **Verified as shipped** (the time-domain simulation, its own energy balance within 1e-8 W): a synchronous buck's
  high- and low-side conduction with the ripple (0.5 % / 0.8 %: the model takes the ideal duty, the circuit's is a
  loss's share longer), the dead times' reverse conduction (3e-6), the winding (1e-5), the ripple ΔI (0.16 %), the
  same at a tenth of the load, where the ripple is most of the RMS (0.1 %); a diode buck's catch diode (2.6 %; its
  high side 10 % low at the ideal duty, 0.208 against the real 0.228: the diode's drop, see the limits); a
  synchronous boost's inductor current, both switches, dead times and winding by the model's rules (2-4 %); the
  sweep's categories add up to its loss at every current.
- **Limits, documented** (the sweep's notes, REFERENCES A80, A96, A97): the duty is the ideal V_out/V_in (a stage
  with large drops, a diode's V_f at low V_out, conducts a few per cent longer: its high-side conduction reads low
  by that share); one edge time for both edges; the gate-drive loss is the gates' supply at V_gate (a linear
  regulator from the input: V_in/V_gate times more); not modelled: the winding's AC resistance, the capacitors'
  ESR loss from their ripple current, discontinuous conduction. The inductor's core loss was added after the round
  (a stage's `core_loss`: a point of the maker's data scaled by the Steinmetz exponents and the duty's iGSE factor,
  the same at every load current [A98]; tests/test_core_loss.py: the factor against a numerical integral of
  |dB/dt|^α, the loss in the sweep and the energy balance); without `core_loss` it is left out, with a note. Current capacity fits
  each loss as a quadratic in the load at 0, 1 and 2 times the current: with the valley clamped at zero at no load
  the overlap's fit is exact at the fitted loads only (as the dead times' since round 5).
- **Refboard** (a scratch copy, its two synchronous GaN bucks as one interleave group at 0° / 180°, the signal nets
  left out; the code before in a worktree, the same settings, 15 min each): the hot loops' inductance, the radiated
  worst (−22.8 / −25.5 dB at 193 MHz) and every DC path are unchanged, the issue count too (59).

  | | Before | After |
  |---|---|---|
  | First stage (D = 0.509, ΔI 4.9 A on 10 A): conducted margin at 2·f_sw / 4·f_sw / 6·f_sw | +0.6 / +4.9 / −3.7 dB | −12.8 / −2.4 / −8.4 dB |
  | Its conducted worst (the fundamental) | −40.1 dB | −40.2 dB |
  | Its L·di/dt | 5.5 V | 6.9 V |
  | Its main switch, loss; the stage's efficiency | 1.65 W; 98.74 % | 1.58 W; 98.77 % |
  | Second stage (D = 0.095, ΔI 1.7 A): conducted margins; L·di/dt; main switch | −29.3 dB worst; 5.6 V; 1.51 W | within 0.06 dB; 6.1 V; 1.49 W |
  | The group together: conducted worst / at 2·f_sw; radiated worst | −39.9 / −19.7 dB; −25.1 dB | −40.3 / −19.8 dB; −24.6 dB |

  The first stage alone had passed at its even harmonics and fails there now: near half duty the flat pulse had
  almost none. The group's sum hardly moves, because the second stage's even harmonics (a low duty: no null near
  them) were the larger ones already.

## Round 10 (2026-11-10, branch `audit-10`)

The motor bridges' physics (the Bridges tab): the six-step drive (`analysis/motor.py`), what the legs do together
(`analysis/bridge.py`) and the RMS currents in the copper (`analysis/bridge_rms.py`), against a reference that shares
no code with them: a time-stepping simulation of the three-phase R-L-EMF circuit with ideal switches and
reverse-conducting clamps, started from rest and run until it repeats (`tools/dev/bridge_audit.py`, 95 cases; its
own energy balance within 0.01 % of the bus power). The regression tests are tests/test_bridge_audit.py and one
assertion in tests/test_bridge.py; REFERENCES A99.

| ID | Finding | Severity | Status |
|---|---|---|---|
| F10-1 | The bus capacitors' ripple added the legs' high-side AC RMS in power. That keeps each leg's 120° conduction envelope, a current at the electrical frequency that cancels in the bus. A capacitor taking the whole switching current read 31.1 A for a bus AC of 25.3 A (H-PWM / L-ON), 64.5 A for 24.8 A (H-ON / L-PWM: the high side held on carries no PWM at all), 50.6 A for 47.5 A (bipolar); the ESR loss by the square, up to 6.8 times. | High (capacitor ripple and ESR heat, conservative) | Fixed [A99]: `bridge.caps_at` from the high sides' covariance, the PWM part by the shares and the bus's slow part by the mean share; within 0.1 % of the reference |
| F10-2 | A PWM period's last breakpoint (m·T + T) and the next one's first ((m + 1)·T) differ by a rounding step at some m (17 of 60 boundaries at 20 kHz), and a switching instant was recognised by two breakpoints at exactly one time. The instants there were lost: with a dead time the node's swings into it (the snubbers' loss up to 15 % low, unequal between the legs); with `dead_time: 0` the hard turn-ons themselves (the overlap and output-charge loss 10.8 / 7.8 / 8.7 where the three legs must be equal). | Medium | Fixed: the period's end is recorded as (m + 1)·T; the legs are equal to 1e-6 |
| F10-3 | A low-side sense shunt's RMS current came from the part of its leg's current below f_pwm/2 only: the chopped part was left out. 21.3 A for the low side's 23.1 A on the test bridge (−7 %), its loss −14 %. | Medium | Fixed: the PWM bands' current through a series part is added (`bridge_rms.RmsBasis.evaluate`); −1.9 % |
| F10-4 | In an interval with one leg driven and no current anywhere (a light load without synchronous rectification), the open legs' node voltages took the star point as 0 instead of the driven leg's v − e: their swings (snubber loss) read 14 % high there. | Low | Fixed (`DriveWaveform.node_voltages`) |

- **Verified as shipped** (the drive at the duty GroundTruth found, against the reference): the bus current's mean
  and AC RMS, the phase, high-side and low-side RMS currents within 0.3 % for H-PWM / L-ON with and without
  synchronous rectification, H-ON / L-PWM, bipolar, a sinusoidal EMF, generating, a light load in discontinuous
  conduction and a locked rotor; the channels' mean squares, the reverse conduction's mean currents and the hard
  turn-ons' V·I within 1 %. (The first comparison showed 4-7 % on three cases: a defect of the reference, which
  dropped a clamp-started current of one sign; found by the mirror-image scheme agreeing.)
- **Limits, documented:** a leg's radiated estimate and L·di/dt take a continuous PWM at its largest switched
  current (it chops a third of the time: conservative); the switches' on-resistance in the drive is the mean of the
  two sides'; no reverse-recovery loss for a bridge (GaN assumed, said in the losses' notes) and no gate-drive loss;
  a node's swing when a freewheeling current runs out between switching instants is not counted for the snubber;
  how the slow part of the bus current divides between the capacitors and the source [A99].

## Round 11 (2026-11-10, branch `audit-11`)

The signal paths' physics (the Signal paths tab) once more, for what rounds 1-4, 7, 8 and the 2026-11 signal-path
audit left open: those verified the path's circuit against a nodal ladder, the spectra, the limits' tables, the
field's formula, the line cuts and the MNA. This round's references are of another kind
(`tools/dev/signal_audit.py`, 27 cases; tests/test_signal_audit.py): the line simulated in time, the envelope of the
harmonics' sum, and a look at what the test site and the receiver do with the numbers.

| ID | Finding | Severity | Status |
|---|---|---|---|
| F11-1 | A path through a logic buffer is evaluated at 4000 log-spaced harmonics [A76], and its emission read each kept harmonic alone, although the receiver's bandwidth holds RBW/f0 of the signal's harmonics, which the estimate adds in phase everywhere else [A12]. A 1 kHz signal through a buffer with a 2.5 ns edge read 36 dB low at 50 % duty (60 odd harmonics in 120 kHz), 42 dB where every harmonic is present: a slow sensor line through a Schmitt trigger looked harmless whatever its edge. | High (the paths it applies to: slow signals through buffers) | Fixed: the kept harmonics are the strongest of their neighbourhood (`simulate.thin_harmonics`) and each is weighed by its bandwidth's harmonics (`radiation.window_weight`); the reading from them equals the reading from all 1.3 million within 0.002 dB at 50 % and 30 % duty (0.5 dB at 10 %) |
| F11-2 | The floor's reflection (+6 dB [A7]) was added at every frequency. CISPR 32 measures above 1 GHz over absorber on the floor (free-space conditions), so the estimate read 6 dB high there against the standard's method. | Medium-Low (conservative) | Fixed: CISPR 32 up to 1 GHz only (`radiation.CISPR_FLOOR_TOP`); a user limit (RE102) keeps it. Results above 1 GHz are 6 dB lower than before, for power stages too |

- **Verified as shipped:**
  - the path's circuit (`emi/path.path_currents`) against a travelling-wave simulation of the line in time (a
    trapezoid source behind a resistance, 60 unit-delay sections, a capacitive load, 40 periods, then a Fourier
    transform): the mean current along the line, the current into it and the end voltage of harmonics 1-15 as
    complex values within 0.03 % for three lines (a mismatched driver, a ringing short line, a matched one);
  - the loop's field with exact constants (η0 = μ0·c) within 0.07 % (the code's 1.316e-14 takes c = 3e8), the
    induction term at 1 m down to 2 MHz;
  - the in-phase sum of the harmonics within a bandwidth [A12] against the envelope of their sum in time: exact at
    50 % duty, 2.0 dB over it at 30 % (the two edges of a period beat), never under.
- **Follow-up to F11-2** (2026-11-11, branch `refine-floor`): with 6 dB less field above 1 GHz the gaps there fell
  out of the refinement's window (REFINE_MARGIN_DB below the warning level), so the board-wide model was solved at
  fewer frequencies. On the refboard a data line's resonance near 1.07 GHz went unsolved and its row read 39.6 dB
  from the interpolation where the solve gives 31.7 dB; the reported resonance moved to 1.59 GHz. The refinement
  now chooses its gaps by the margin with the reflection at every frequency (`simulate._margin_curve(refine=True)`
  [A100]): the solves are those of a site that reflects everywhere, the reported rows keep the 6 dB.
- **Limits, documented** (REFERENCES A7, A12, A76): a peak reading is compared with CISPR 32's quasi-peak limit
  (below 1 GHz) and average limit (above): for a signal that repeats slower than about 1 kHz a quasi-peak detector
  reads several dB to tens of dB less than the peak, so slow signals read conservatively; the estimate is
  differential mode only and quasi-static (rows above the board's quasi-static limit are marked indicative).

## Round 12 (2026-11-11 / 12, branch `audit-12`)

A round across the whole tool, asked for as "another full audit of the physics", with the help and the references
checked against the code and their sources. Independent reviewers read one area each and reported findings; every
finding was then checked against the code or recomputed before anything was changed. Reviewed: the references,
the help, the field solver's and the emission estimates' physics, the thermal and DC models, power integrity /
signal integrity / the circuit solver, and a second pass over the converters, bridges and signal paths (the T-, C-
and P- findings below). The items it left open were closed on 2026-11-29 ("Open items, closed" below).

| ID | Finding | Severity | Status |
|---|---|---|---|
| E-1 | A signal path radiated as a small loop carrying its MEAN current, also when the route is not short against the wavelength. The mean is the broadside radiation integral only: on a standing wave it goes through nulls while the trace radiates towards its ends. Against the exact far field of a trace over a plane (image theory, end posts and displacement current included) the estimate read 8 to 20 dB low from about a quarter wavelength of route (50 mm from 0.9 GHz, 100 mm from 0.45 GHz), 30 dB and more at the nulls. | High (optimistic; fast nets on long routes) | Fixed: the current's phase along the route counts, the maximum over direction of the radiation integral (`emi.path.radiating_current`, `PathResult.i_rad`) [A103]; within 0.2 dB of the exact field for 20-150 mm, 30 MHz-6 GHz |
| E-2 | With spread spectrum a CISPR conducted estimate was judged on the average detector against the average limit only. That is the strictest for undithered harmonics, but a dithered one's average reading falls by about RBW / sweep while its quasi-peak reading hardly falls when the modulation is slower than the bandwidth: the quasi-peak limit binds. A 10 % triangle at 1 kHz was credited 3 to 7 dB too much from 0.8 MHz up (class B). | Medium (optimistic; stages with a slow dither) | Fixed: both detectors are read (the second with the simulated peak detector, 0.9-1.5 dB over a quasi-peak one) and the smaller margin kept (`conducted.conducted_arrays`) [A104]; checked against an independent quasi-peak detector in time |
| E-3 | The loop moment's height is foil centre to foil centre at every frequency, while the inductance uses the facing surfaces [A79]: 0.9 to 2.3 dB high for 35 µm foils on 0.1-0.2 mm dielectrics. | Low (conservative) | Documented [A105], not changed |
| R-1 | CISPR 25's peak limit was taken as the average one + 20 dB in every band; TV band I (41-88 MHz) is + 10 dB. Only the help chart's peak line used it. | Low | Fixed (`conducted.CISPR25_AV5`'s last column) [A10] |
| R-2, R-3 | The recovered-charge loss was cited as Erickson §4.6 (the 2nd edition has no such section: §4.3.2) and the diode's recovery as Mohan §20-3 (the breakdown-voltage section: §20-5). | Low (citations) | Fixed |
| R-5, R-6 | Peaceman's equivalent radius of a source cell (0.198·Δx, the thermal solver's via model) had no source; the FR-4 and foil defaults of a board without stackup data and the tied-cell cluster's radius were not listed as assumptions. | Low | Added: [Peaceman 1978], [A101], [A102] |
| R-4, R-7 to R-12, R-15 | Table numbers, editions and details of the list (CISPR 32's tables, CISPR 16-1-1 / 16-1-2 / 25 editions, the V-network's band, Jackson §5.4, a proceedings' year). | Low | Fixed in docs/REFERENCES.md |
| H-1 to H-17, H-19, H-20, H-24 | The help against the code: it denied a common-mode estimate the tool makes; the loss lists lacked the dead times, the recovered charge, the core loss and connector pins; the power-integrity and control-loop issues' thresholds; the floor rule's exception for a limit of the user's and the refinement's choice were missing; 18 of the 45 checks were never named; the rules' thresholds had no numbers. | Documentation | Fixed in `ui/help.html` |
| T-1 | A series part in several stages' input paths (the input pass FET, a common fuse or shunt) was heated with the sum of each path's I²R, not with the summed current: half the heat for two equal stages; the reference board's pass FET 0.18 W where its 6.16 A give 0.25 W. | Medium-High (optimistic) | Fixed: the cross terms are added (`thermal.part_losses`) [A106] |
| T-3 | An integrated switch with an external catch diode was charged conduction for the whole period, and the diode its share as well: 1/D too much (4× at D = ¼). | Medium (pessimistic) | Fixed: the whole period only when both switches are inside |
| T-4 | The current-capacity search scaled a DC rail's path currents but not its loads, so the connector pins' joint and contact heat stayed at the operating point's. | Low-Medium (optimistic above the operating point) | Fixed (`thermal._scaled`) |
| T-2 | A FET's R_DS(on) and a winding's DCR stayed at their entered values in Thermal and Current capacity while the copper followed its temperature: the capacity read high where conduction dominates. | Medium (optimistic) | Fixed: 0.5 %/K (a stage's `rds_on_tc`) and copper's 0.393 %/K from 25 °C in the coupled iteration [A108] |
| T-5 | Gate-drive and controller losses counted in the efficiency but heated no part. | Low-Medium | Fixed: heat in the stage's controller IC in Thermal and Current capacity [A107] |
| T-6 | `analysis.via_plating_um` changed a via's capacity and density, not its resistance, heat or heat conduction. | Low | Fixed: one setting for all of them (`peec.set_via_plating`) [A3] |
| C-1 | A rail's voltage from its name misread the decimal form ("+1.8V" as 8 V, "+5.0V" as 0 V, "+3.3V" as 3 V): the PDN target, the capacitors' voltages and DC-bias derating followed. | High (boards whose rails are named that way) | Fixed (`pdn.rail_voltage`) |
| C-2 | A part's Value with a rating or tolerance after a space was read with it: "1u 50V" as 1.5 µF, "10k 1%" as 10.1 kΩ, "0R 0603" as 0.06 Ω. | High (silent wrong part values) | Fixed (`values._leading_value`); also "10UF", "1meg" |
| C-3 | Crosstalk was the matched-line closed forms only; an unterminated receiver sees about twice as much. | Medium (optimistic) | Fixed: 2·max(FEXT, NEXT/2) at the receiver is judged too [A109] |
| C-4 | An inverting gain block's bandwidth was GBW/\|gain\|, not GBW/(1 + \|gain\|): a −1 inverter twice too wide. | Medium-Low | Fixed (`ComponentModel.amp_corner`) |
| C-5 | A connector found as a rail's source got the regulator's default 5 mΩ + 20 nH: below the decaps' range up to ~30 dB low. | Low | Fixed: a harness's 20 mΩ + 500 nH while the defaults are left, said in the source's description [A110] |
| C-6 | A signal net named after its supply domain (PG_3V3, EN_1V8, ADC_12V_MON) counted as a supply: never a crosstalk victim, never a pair. | Low-Medium (optimistic) | Fixed: a voltage in the name is a supply only with a power pin, a pour or a supply's name (`si.supply_nets`) |
| P-1 | A converter's RC snubber on the board lost nothing in its resistor (a bridge leg's and a proposed one were counted): C·V²·f_sw, 2.3 W for 2 nF at 48 V and 500 kHz. | Medium (optimistic: Thermal, capacity, efficiency) | Fixed (`thermal.part_losses`) |
| P-2 | The switch node's charge current (C·dv/dt) multiplied the whole pulse, the ripple's ramp included, though the node's voltage is a flat trapezoid: the flat pulse's nulls read up to 50 dB high, and at light load (ΔI > 2·I) the whole envelope ΔI/(2·I) high. | Medium (conservative, unbounded towards no load) | Fixed: the charge goes on the flat part only (`power.edge_charge_term`, also its phase in `interleave.loop_phase`); every harmonic within 0.3 dB of the sampled waveform's |
| P-3 | The hot loop's RMS current for its copper heat was the flat pulse's, without the ripple on its top. | Low (optimistic) | Fixed: D(1−D)·I² + D·ΔI²/12 |
| P-4 | At current reversal (I < ΔI/2) the overlap loss was zero while the output-charge loss stayed whole and no switch conducted in that dead time. | Low | Fixed: the reversed current swings the node in the dead time; the output charge scales with the voltage left², the main switch's body diode carries the rest [A111]; checked against a time-stepped node |
| P-5 | A motor bridge's CISPR conducted reading used the average detector only; the bus current's PWM groups read up to 14 dB higher on a peak detector at low speed. | Low | Fixed: both detectors, the smaller margin, as for a dithered converter [A104] (`bridge.conducted_rows`) |
| names | Real net names and part designators of the reference board stood in comments, tests, docs and the help. | Repository rule | Replaced by generic ones in every tracked file (one consistent mapping) |

- **Verified as shipped** (by the reviewers, by recomputation or against the sources they could see): the small
  loop's field and its constant, the loop moment's terms, the CISPR 32 / 22 radiated and conducted tables, CISPR
  25's average table, CE102 and its LISN, the receiver bandwidths, the trapezoid spectrum and `pulse_shape`, the
  spread receiver's average detector (0.2 dB), the path line's limits, IPC-2221B's spacing table and capacity
  constants, copper's constants, the convection correlations.
- **Open items, closed (2026-11-29, branch `audit-12-open`):**
  - A user radiated limit with CISPR bandwidths below 30 MHz read with 120 kHz there: several harmonics of a slow
    switching frequency in one reading (seven of a 20 kHz PWM's, 16.9 dB high). Fixed: CISPR 16-1-1's band A
    (200 Hz, 9-150 kHz) and band B (9 kHz, 150 kHz-30 MHz) in `radiation.RBW_BANDS` (CISPR 32's own limits start
    at 30 MHz: unchanged); tests/test_audit12_open.py.
  - `edge_charge_factor` on the ripple ramp's harmonics: settled by P-2 (the charge on the flat pulse only) and its
    sampled-waveform test; the case P-2's test lacked, an RC snubber with the ramp, now checked the same way: every
    harmonic within 0.3 dB (tests/test_audit12_open.py).
  - RE102 below 30 MHz (a rod antenna's vertical field): the loop's field formula is right there (the near-field
    term, checked against the exact dipole), but the rod's reading in a real setup is mostly from electric sources
    the model leaves out; documented [A131], and a route's or power stage's notes say so whenever one of its
    harmonics below 30 MHz is judged (first written as a note on the whole run, which no view showed: found on
    screen and moved; the Results summary line cuts it at the window's edge, so its tooltip holds every note
    whole), and the help and settings guide say it too. The spectrum's legend said "CISPR 32 limit" whatever the
    limit, and drew it as steps through the harmonics' values: the line is now drawn from the limit itself on a
    fine grid (CISPR's bands step at their edges, an RE102 curve keeps its slope) and the limit is named in the
    plot. The bandwidth change also changes the shown readings below 30 MHz of a CISPR 32 run (9 kHz there
    instead of 120 kHz); its judged margins start at 30 MHz and are unchanged.
  - MIL-STD-461's CE101 / RE102 figure values, re-read from MIL-STD-461G (11 December 2015), its figures' vector
    paths where the PDF has them (CE101-1, CE101-4, CE102-1, RE102-2, RE102-4) and the scanned ones by eye (RE102-1,
    RE102-3; ±0.5 dB, ±5 % on a knee): every built-in breakpoint and Table II's bandwidths match, the submarine
    internal curve's unlabelled low end (88 dBµV/m at 10 kHz to 50 at 0.8 MHz) included. A code comment had the
    ships' CE101 slope as 20 dB/decade (it is ~32.5): corrected. Not modelled, now said in the help and the settings
    guide: AC-powered ship equipment's CE101-2 / -3 (`ships` is the DC curve). Not confirmed (no copy of 461H was
    available): 461H's CE101-1 continued to 66 dBµA at 20 kHz (461G's slope continued gives 66.2), the "lesser of"
    relaxation and the space curve's label. Re-read once more on 2026-11-29 from the published 461G (figures
    CE101-1, CE101-4, RE102-1 to -4 rendered from its PDF): every breakpoint the same. The three 461H points then
    confirmed from a copy of MIL-STD-461H (17 April 2026) published by a test lab (not on the DoD index yet):
    Figure CE101-1 95 dBuA to 2.6 kHz, 66 dBuA at 20 kHz; its relaxation "the lesser of 20 log (I/3) or 35 dB";
    Figure RE102-3's curve "Space and Helicopters (10 kHz to 18 GHz)". All as built in.
  - The help's menus, Results panels, Server section and the guides in full: two reviews (one per half, each with
    a Simulate on the reference board's copy). Fixed in the help: Simulate runs the ticked rows (it said every row);
    the Power integrity view's plots in their real order and its tiles named; every Results view kind listed; the
    Bode view's step plot; what is greyed on a curve view; the drop-down entries' names; a Compute server row in the
    Preferences table; the temperature view's parts bar chart; History's Load its configuration and its Resolution /
    What-if columns; the Fixes buttons; the static contents list. In the guides: the checks table (22 checks were
    missing, among them `dc_unsolved`, named nowhere); plane screening's cost (1.1x since [A94], not 3.5x); the
    estimated load step where a text still said "no target"; dangling cross-references made links; the CLI's
    `--sparse`, `--config`, `--nets` (DC loads, rails), `bode` and `serve` exit codes and the step PNG; the keys
    `analysis.sparse`, `analysis.max_frequency`, `rds_on_tc` and a bridge leg's `ground_return` / `shunt`; a broken
    table and two PDN fields under the wrong tab in the part fields; an outdated interleaving line and
    Preferences list in the status; the plugin's per-computer check ticks and ESD distance, which a CLI run on the
    same file does not have. By the way: the JSON report's step data left out its kind, band and label
    (`transfer._plain_step`), so a reader of the JSON could not tell a load step from a signal step; no view was
    affected (the plugin, History and the compute server pass the result objects, not the JSON); now kept, with a
    test.

## Remaining risks and unverified items
- SP-19: above 1 GHz a board-wide resonance's worst margin moves about ±2 dB between the 4x, 8x and 16x grids on
  refboard (converged within 0.8 dB below 1 GHz); the grid note asks for 4x and says so (round 4).
- ISSUE-5: where no cut can be made at any of the places tried (three tracks, three places each), the closed forms
  remain: very asymmetric inner layers up to ~10 % high, no solder mask. None of refboard's 14 paths does (round 4).
- A resonance set by copper narrower than the grid pitch scatters by about ±4 % from grid to grid (the 0.35 mm neck
  case); a finer copper sampling does not reduce it (round 4).
- MIL-STD-461H: selectable since branch `mil461h` (`analysis.mil461`, default G); between 10 and 20 kHz its ships
  CE101 reads the CE102 band's solves (the LISN as specified, REFERENCES A34).
- The emission estimate's model limits are unchanged: quasi-static, differential mode only, no cables; it ranks
  layouts, it is not a compliance prediction.
- The signal path's lines carry their copper and dielectric loss since round 4, the return plane's from Johnson's
  spread of a thin strip over an infinite plane (A36): the strip's edge crowding is left out (a few per cent more
  loss on a thin foil).
- Published refboard numbers: refreshed in round 4 (the table under Round 2; the README's loop, Sharper-map, safety
  and PDN figures).
- The GPU path has run only on a 4 GB laptop GPU, which `gpu: auto` declines (0.3-0.8x the CPU); a big GPU's
  speed-up and the memory guard on a real large model are untested.

## Final run
- **Round 12, full suite** on `main` with every round 12 fix merged (2026-11-12, 124 files, 63 min): **1549 passed, 10
  skipped, 4 failed**: tests/test_physics_audit.py's hand sum of the hot loop's RMS current (stale: P-3 added the
  ripple; updated), and three tests of tests/test_report_filter.py that drive headless Edge, which returns no page on
  this machine since 2026-11-12 (they fail on the code from before the round too: the environment, not the code;
  to be run again when Edge answers). The compute server's update prompt and installable options were merged after
  this run; their own files and the Preferences tests pass on the merged code (97 tests).
- **Rounds 9 to 11, full suite** on `audit-11` (2026-11-11, `tools/dev/run_tests_split.py`, 122 files, 113 min):
  **1486 passed, 10 skipped, 1 failed**, then fixed: `tests/test_all_cores.py` asks that Use all cores solves
  more frequencies than the default, and with F11-2 its board's gaps above 1 GHz lie more than
  REFINE_MARGIN_DB below the warning level (6 dB less field there), where the refinement leaves gaps alone by
  design: both runs solved the same 12. The solver was right; the test's signal is 6.6 V now, which gives the
  refinement its gaps back (13 against 15 solves, as before the round), its assertions unchanged. It passes on
  `main`, `audit-9` and `audit-10` as it was. No other file needed a change.
- **Rounds 9 to 11, per round** (2026-11-10, branches `audit-9`, `audit-10`, `audit-11`, each on the one before), before the full
  suite above. Run per round: its benchmark tool (34 / 95 / 27 cases, all pass) and the test
  files of its area: round 9 the converter files (354 passed) and the core loss's (121); round 10 the bridge,
  thermal, fields and core-loss files (133); round 11 the signal-path files (210 passed, 1 hand formula updated
  for F11-2) and the emission-related solver files (195). `tools/dev/gui_probe.py` on a refboard copy for the Converters
  form's five Core loss fields (load, Run checks, every tab twice, Save settings; no Simulate): 0 stalls over
  150 ms, every step within 0.1 s of `main`'s.
- **Round 3, full suite** (`out/audit_validation/full_round3.log`, 76 min, the machine also running neck sweeps):
  **859 passed, 1 skipped, 4 failed**: the launcher's git mode (as before) and three GUI timing tests (0.53-1.06 s
  against 0.5 s). Re-run under the same load, two of them fail on round 3's code and on the code before it
  (HEAD 20ec0a9, a worktree: 0.64 s and 0.87 s), so the load, not the change. After the run, the grid note's
  threshold and one test line changed; their files (test_capacitance, test_validation_audit, test_ce101) were
  run again: 113 passed.
- **Round 2, full suite** on the final code with the rebuilt venv (`out/audit_validation/full_round2.log`, 37 min):
  **852 passed, 1 skipped, 3 failed**, none from the audit:
  - `test_server_setup::test_the_mac_launcher_is_lf_and_executable`: the launcher's git mode (below);
  - `test_gui::test_a_new_board_gets_its_power_stages_detected` and
    `…::test_the_bridges_tab_detects_a_motor_bridge_simulates_it_and_shows_its_drive`: the window's busy-gap timing
    (0.70 s and 0.61 s against 0.5 s) on the loaded machine. Re-run alone: both pass.
- Round 2's regression tests on round 1's code (b479e10): CV-6, CV-28 (both duties) and the two wide CV-30 sweeps
  fail, as they should; the verification-only checks (CV-24, CV-26, CV-29, SP-21 to -24) pass on both.
- **Round 1, full suite** on its final code (`out/audit_validation/full_final.log`, 36 min): **835 passed, 1 skipped,
  3 failed**. None of the three failures is caused by the audit's changes:
  - `test_server_setup::test_the_mac_launcher_is_lf_and_executable`: `tools/install_server.command` is in the
    repository's new first commit (fae19c9, made during the audit) with mode 100644. The test wants 100755 once
    it is committed. Cure: `git update-index --chmod=+x tools/install_server.command`.
  - `test_split::test_a_simulate_sent_to_a_member_is_split_by_the_lead_and_equals_one_run` and
    `…_a_lost_member_s_part_runs_on_the_lead_and_cancel_stops_every_part`: the cluster splits a Simulate by each
    server's free memory, and the full run's log shows the machine at 0.5 GB free. Re-run alone, all 10 test_split
    tests pass on the final code (89 s), as both did on the baseline code.
- **Tested code = final code:** nothing under `src/` or `tests/` changed after the full run started. The audit's
  changes are exactly `git diff` against fae19c9 (8 source and doc files, 195 lines added, 43 removed) plus the
  two new files. fae19c9's sources match the baseline copy the audit started from.
