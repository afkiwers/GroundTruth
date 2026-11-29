# The other analyses

Op-amp circuits and frequency responses, capacitance at DC bias, DC loads, power integrity, the voltage-aware safety checks and signal integrity. Back to the [README](../../README.md).

## Op-amp circuits and the transfer function

A signal path is solved as the circuit it is on the board (`analysis/analog_net.py`, `emi/mna.py`): every part with a model and every op-amp channel on its nets and beyond, up to ground and the supply rails, in any topology (inverting, non-inverting, differential, integrators, transimpedance stages, Sallen-Key / MFB / state-variable filters, instrumentation amplifiers, several op-amps with feedback between them). Every track is a transmission line of its own, every via R + L; an unrouted net is joined as the netlist says. An op-amp is its datasheet's small-signal model (Aol, GBW, a second pole or PM, R_O, Cin, Rin; pins from their names or GT labels); a `Gain` field keeps the old fixed gain block.

The Bode views (Simulate, the Signal paths tab's **Bode**, `groundtruth bode`) show the path's response, each op-amp's output and each op-amp's loop gain with its crossover and phase margin (a tile: amber below 45°, red below 20°), the exact poles and zeros, and the **transfer function**: in the part names for the ideal circuit (SymPy; e.g. a Sallen-Key's `1 / (C1·C2·R1·R2·s² + C2·(R1 + R2)·s + 1)`), and numerically for the full circuit in the normal form `K · Π(1 + s/ω) · Π(1 + s/(Q·ω) + s²/ω²) / […]` with each frequency and Q. Each response also has its **step response** (final value, 10-90 % rise, overshoot and undershoot, settling into ±2 %; a plot under the Bode plot, a `step` tile, `--plots` writes `<path>_step.png`). Where the op-amps' supplies are known (rails named like `+3V3`, PDN rails, `safety: voltages:`) it is in volts: the driver steps from the path's **Low level** (`offset_v`, 0 V by default) to Low level + Amplitude, from the circuit's DC operating point, and each op-amp's output is held within its supply (less its `Output Swing High` / `Low` fields; empty: rail to rail), the limits drawn grey and dotted, the same step without them faint and dashed. An output that would pass its limits at either level is an `output_saturation` warning naming the voltage it would need and the driver's range that stays linear (only during the step, an overshoot cut at the rail: info). Without known supplies it is per volt of a 1 V step at the driver. Not modelled: slew rate, the output's current limit, the inputs' common-mode range, recovery from saturation. The JSON report's responses carry `transfer_function` (`numeric`, `symbolic`), `step` (its figures and the curve) and a loop gain's `phase_margin`. Simulate's emission estimate takes the path's currents from the same circuit. On refboard's ADC path (current-sense amplifier → op-amp follower → 4.7 kΩ / 100 nF → ADC): `H(s) = 1 / (C41·R41·s + 1)`, numerically K 0.9975, poles 451 Hz (the filter), 686 kHz (the follower), the loop's crossover 671 kHz with 89° of margin.

## Capacitance at DC bias

A class II ceramic (X7R, X5R …) loses capacitance as the DC voltage across it rises. A part's `Cbias` (schematic field, HTTP lib parameter, or the Parts tab's **C at bias**) is its DC-bias curve: one value (`75nF`, taken at half the part's Rated Voltage), one point (`75nF@50V`: the curve C0 / (1 + (V/V1)²) through it) or 1-12 points (`95nF@10V, 66nF@30V, 39nF@50V, 20nF@80V`, or `-5%@10V, …`: a monotone cubic through them). The HTTP lib's numeric parameters can't hold the `@`: use a text template **Cbias Curve** (it wins), or **Cbias** with **Cbias Voltage**. Every run gives each capacitor its capacitance at the worst DC voltage across it (`analysis/bias.py`): a net's voltage from its name, PDN rails, the power stages and bridges, the settings' `safety: voltages:`, through series parts; else at most the supply of a low-voltage IC on it (an op-amp's, an MCU's: ≤ 18 V), else at most a divider's top; else 0 V (the nominal C, named in a note). C0G / NP0, tantalum and electrolytics keep their C. The Parts tab's **C in circuit**, the report's *Capacitors at their DC bias* table and the JSON's `capacitors_at_bias` show what was used; the plugin's help (Cbias) has a worked chart.

## A signal at its receiver

**The return under the route.** Each signal path's return within twice its height of the route against what a
perfect plane keeps there (`return_under` in the JSON, [A136]), its lowest away from the ends, and the nearest via
or part carrying the return; under 70 % of ideal (a slot or gap in its plane) the tile is amber and the
cross-section marks the spot. A microstrip 1.51 mm over its plane: 103 % over a whole plane; a slot from one side
ending 4 mm from the trace 0 %, 3 mm 44 %, 2 mm 96 % (within the return's own spread). The
console and HTML reports list the five harmonics closest to the limit.

**Where the emission comes from.** Each signal path's view splits its loop moment at the worst harmonic into 40
stretches along the route (`emission_split` in the JSON, [A135]), names a run of stretches carrying clearly more
than an even share (a layer change, where the return leaves the route, the driver's or receiver's end), and says
what a 2× slower edge would gain at the worst harmonic (the trapezoid envelope: 6 dB above its corner 1/(π t_r)).
Test boards: a plain trace 2.5 % per stretch; a one-sided slot in its plane 26 % where the return leaves the route;
a layer change with its stitching via 8 mm away 23 % there (nothing at 0.8 mm).

**The line.** Each signal path's tile and report give its line (`line` in the JSON, [A134]): length, Z0 (a range
over its stretches), εeff, the one-way delay, and whether it is long for the edge (t_d > t_r/6: a transmission
line) with the reflection coefficient at the driver and at the receiver. It is the line the receiver hangs on:
a series inductor, ferrite or capacitor, or an op-amp, starts a new one; series resistors near the driver count
at its end, shunt resistors near the receiver as its termination. The 190 mm test line: Z0 135 Ω, t_d 1.09
ns, Γ −0.69 at a 25 Ω driver and +1 at a 5 pF receiver: it rings until one end is matched.

Simulate shows each signal path's receivers with the driver's real edge: the path's step response ramped over the
net's `rise_time` and scaled to its swing (`amplitude_v` above `offset_v`), in volts (`transfer.edge_response`,
[A132]): the overshoot, the 10-90 % rise against the driver's and the settling time, in the view's tile and plot,
the report and the JSON (`edges`). Op-amps on known supplies are held within them; one whose supply is not known
leaves the edge linear, marked "unlimited". Over `rules.signal_overshoot_pct` (10 %) the warning `signal_overshoot`
names the damping it needs [A133]: Z0 − R_driver at the driver on a line long for the edge (t_d > t_r/6) that
rings at its round trip, else
the total series resistance that brings the LC's damping to 0.6. On the example `series_path` (1 µH in the path,
5 pF at the receiver, 58 Ω of driver and series resistance): +80 % (5.9 V on a 3.3 V swing), ringing at 66 MHz,
settling in 132 ns; the advice ≈ 490 Ω in series in all (R_total·0.6/ζ; about 2·0.6·√(L/C) with the path's own capacitance, the 5 pF and the line's). A `fall_time` other than `rise_time` is judged too (the falling edge mirrored: its overshoot below the low level).

## Frequency responses: Bode plots, poles and zeros

Simulate gives each signal path, power stage and PDN rail its complex frequency responses, with their poles and
zeros (`analysis/transfer.py`):

| Owner | Response | How |
|---|---|---|
| signal path | v at the receivers / v of the driver (lines, series parts, shunts, op-amp stages without slew), each op-amp stage's gain | the path's circuit swept 300 points from a hundredth of its first harmonic to the top of its band; vector fitting |
| power stage | the hot loop's ringing (node current per A of load pulse) | exact rational of L, C_oss, damping and an RC snubber |
| power stage | the input transfer (LISN current per A of loop current) | the conducted band's solves, vector fitted |
| PDN rail | each IC's supply impedance Z(f) | the rail's solves (10 kHz-1 GHz), vector fitted with an s·e term |

Vector fitting (Gustavsen & Semlyen) fits Σ r/(s−a) + d + s·e to the samples, weighting each by 1/|H|; the order
rises until the RMS error is under 1 %, and negligible poles are pruned. The largest error is reported, and a
coarse fit is noted. Poles and zeros are given as natural frequency f0 = |s|/2π and Q = |s|/(−2σ); RHP marks a
right-half-plane zero (a line's delay, approximated). The plugin shows each owner as a **Bode / poles and zeros**
view on the Results tab (magnitude and phase, the s-plane below, the dominant pole in the tiles). The HTML report
puts both plots and a table in each net's, stage's and rail's article, and the console prints the poles and zeros.
Validated against known rational functions and closed forms (tests/test_transfer.py): an RC path's pole at
1/(2π·(R_drv + R)·C) within 1 %, an op-amp stage's at GBW/gain, the ringing's at 1/(2π·sqrt(L·C_oss)) with its Q,
and a PDN rail's poles at its impedance peaks.

## DC loads

A supply rail with the currents its loads draw (a connector feeding other boards, a fused output): the **DC loads**
tab, or `dc_loads:` in the settings (`{name, source: J1.2, source_return: J1.1, max_drop: 200mV, loads: [{pin: J2.2,
return: J2.1, current: 500mA}]}`). Simulate solves it on the whole board's copper: the drop each load sees (supply and
return), the current density and loss, the busiest vias (issues `current_density`, `via_overload`, `dc_drop`);
Thermal and Current capacity include it. In the tab, **Fill from net…** picks the rail's net and ground, then the
part feeding it and the parts drawing from it (each one's rail pin and ground pin found for you); typing in the Source
pin, Source return and Loads fields lists the board's pins with their nets (Ctrl+Space on an empty field), the
fitting ones first.

## Power integrity (PDN impedance)

A supply rail's impedance as its ICs see it between their supply and ground pins, from 10 kHz to 1 GHz: the decaps,
the planes' capacitance, the vias and the regulator together, solved on one model of the whole board. Below a target
impedance `Z_t = V · ripple / I_step` the rail holds its voltage within the ripple whatever the frequency of the IC's
current step. Without `i_step` the rail still gets a target: the load step is half the sum of its ICs' maximum supply currents, from each IC's `Supply Current` field, else ESTIMATED from its pin count (8 pins 20 mA, 20 pins 50 mA, 48 pins 100 mA, 100 pins 250 mA, 256 pins 500 mA, more 1.5 A). An estimated step is marked as such on the tiles, the plot and the report, and its findings are warnings at most: set `i_step` (or the ICs' fields) to make them firm. A regulator on the rail (a part with a power_out pin) is not counted (its own load's current is not known: set the step), and a Supply Current field that does not read as 10 µA … 100 A (a bare `150` reads 150 A) is not used: the note says so. In the settings:

```yaml
pdn:
  - {rail: +3V3, i_step: 300mA}                     # ripple 5 %, the voltage from the name, the source found
  - {rail: VDD_CORE, voltage: 1.2V, ripple: 3%, i_step: 2A, source: U7, vrm_r: 2mΩ, vrm_l: 10nH, check_to: 50MHz}
```

`ground` (default the first reference net), `source` (the part feeding the rail: found as the part with a `power_out`
pin on it, else a switching regulator's output inductor (its other pad on an IC's `power_out` switch pin),
else a connector; `none` for no source), `vrm_r` / `vrm_l` (its output resistance and inductance: a
regulator's flat output impedance and the inductance above its loop bandwidth; defaults 5 mΩ, 20 nH), `parts` (the
ICs to check; default every part with `power_in` pins on the rail and a pad on the ground), `check_to` (the target
applies up to here, default 100 MHz: above, the package and the die decouple), `decap_mm` (default 3 mm). Simulate
gives per IC |Z(f)|, which part holds the rail at each frequency (its share of the current), the anti-resonance peaks,
the inductance it sees above its decaps and the worst margin to the target; issues `pdn_impedance` (over the target,
naming the part holding the rail there) and `decap_missing` (a supply pin without a decap pad within `decap_mm`). The
HTML report and the plugin's **Power integrity** tab (Find rails lists the rails ICs draw from; the Results tab
shows each rail's curves and what holds it at each frequency). An IC whose pads the model's grid cannot join to the
rail's copper (pads smaller than a cell) is left out with a note: raise the resolution. The rail's board-wide model is built at resolution 2 at least (a higher Resolution in Preferences, or `--resolution`, applies as it is): at 1 a rail's decap peaks were not grid-converged on a real board (2.5 Ω at 4.2 MHz at 1 against 0.9 / 0.8 Ω at 5.6 MHz at 2 / 4) [A130]. Each port's loop is also
solved on a fine model of its own, and what the board-wide grid gets wrong there (the inductance at small pads and
vias, and of the current's spread in the planes) is added to its board-wide curve. That fine model holds the decaps
that actually carry the port's current at high frequency, read off the board-wide model near 100 MHz, not only the
nearest ones: by an output connector whose nearest capacitor is a polymer one (8 nH) the current closes through
ceramics farther away. The pins and their nearby decaps get a finer model still. On refboard's first output rail
(a 5 A step at its output connector, 2026-11-15, `tools/dev/pdn_check.py --budgets 40000,80000`) the 1.15 mm and
0.78 mm board-wide grids then agree within 2.4 % from 10 to 100 MHz (the margin to the target -4.8 / -4.6 dB; before,
with only the nearest decap in the fine model, 27-31 % apart and -3.2 / -5.6 dB), and on its +3V3 the ICs within
0.3-5 % at 100 MHz. A note says when that fine model holds only part of a port's current (its far decaps would make
it too large to be fine) or its correction is not one inductance.

**A power stage as the source.** A rail that is a power stage's output (Converters tab) has the stage in closed
loop as its source, found by itself or named as `source: stage:NAME`: the stage's averaged model with its loop as
an admittance (the same as its [load step](power.md#load-step-of-a-buck-or-boost-stage)), attached where its feedback
divider senses the output; the sweep then starts at the loop's crossover / 30 instead of 10 kHz. A rail with no IC
on it (an output to an off-board load) is read at `ports`, pin pairs supply / return:

```yaml
pdn:
  - {rail: VOUT, voltage: 5V, i_step: 2A, source: stage:buck1, ports: [J2.1/J2.2],
     load_step: {rise: 1us, cable_l: 1uH, c_load: 100uF}}
```

Find rails lists every stage's output beside the rails ICs draw from (read at its output connector when no IC draws
from it; its step half the stage's load current). Checked on the loop test board: the field solve's |Z| at the
buck's output capacitor equals the analytic closed loop within 5 % from 1 to 100 kHz (tests/test_load_step.py).

**Peaks explained.** Each IC's peaks below check_to and its worst point say why: the anti-resonance of the part holding the rail below the peak (inductive above its own resonance) with the one above it (capacitive), Q from the curve's fitted pole (the mounting's inductance in it) and Z0 = |Z_peak| / Q, or at the worst point the inductance above the decaps or too little capacitance; for a point over the target or within 3 dB of it, fixes are tried by a rank-one update of the solved network (no new model): a capacitor resonating at the peak, a damping capacitor (ESR about Z0), one more of the part there, each beside the decap where it helps most and judged by the highest |Z| within a decade of the point (a fix often moves a peak rather than lowering it: kept only when that highest |Z| falls by 1 dB or more and nothing judged rises, and no point further away goes over the target; the text says whether it meets the target; not for a soft bump of Q below 1, the peak's Q read from the curve's fitted pole; where no fix is tried or none helps, the reason is given, and at the inductive rise the advice is the layout's: decaps closer to the pins, more and shorter vias, planes closer). The `pdn_impedance` issue names the cause and the best fix, the plot labels the parts ringing at each peak near the target, the report has a table. Each decap also gets its "without it" figure: the largest rise of |Z| at one of the peaks or worst points when it is taken out, exact there and a lower bound on the harm (taking a decap out moves the peaks it takes part in, which this does not judge: it never says removing one helps); shown in the decap plot's legend and the report. A port whose curve turns non-physical (the fine model's correction larger than the board-wide model's inductance) is said so and not judged [A128] [A129].

**Which decaps work.** From the solve's own branch currents, each part's share of each IC's current against frequency (the plot under the curves, for the worst IC); per decap its largest share below check_to and at which IC, its useful band (where it carries at least 10 %), its own resonance 1/(2π√(ESL·C)) with C at its DC bias, and "does little" when it never carries 5 % (the info `decap_ineffective`: too far from every IC, or resonating where other parts already hold the rail); frequencies where the decaps ring (their currents add to more than 1.5 times the IC's, an anti-resonance) are shaded and not judged, and a decap beside an IC left out of the model is not flagged; the tile counts the decaps that work [A126].

**The DC voltage at each IC.** The rail's own DC run from its source pin to every IC's supply pins, each IC drawing its maximum current (its `Supply Current` field, else the pin-count estimate) and returning through its ground pins, on the whole-board DC model; each IC's worst supply pin's voltage is the rail's voltage less the supply and return drop, against its `Supply Voltage Min` field, else the rail's voltage less its ripple; the issue `pdn_dc_voltage` below it. The run is also its own Results view, "<rail> (PDN DC)": its current density map, busiest vias and copper loss. Without a source no DC run (a note) [A125]. An LDO (or other regulator) fed from the rail draws its output rail's ICs' maximum current (one level). The run uses the ICs' maximum, often estimated currents: it heats nothing in Thermal or Current capacity and is not in the combined DC view. ICs left out of the impedance ports are still loaded and checked.

**The step over time.** With a load step (set as `i_step`, or estimated) and a voltage, each port's voltage when its IC's current steps: its solved
impedance fitted (vector fitting), the current the board sees passing the IC's package and die above `check_to` (a
first-order low-pass there, as the target assumes [A19]), with a `load_step`'s ramp, harness, load capacitance or
switched coil as on a converter. First the copper's inductance shows (L·ΔI·2π·check_to), then the decaps' and the
source's dip; the issue `pdn_step` when that dip (after the spike: the spike is the impedance above the decaps, which `pdn_impedance` judges) moves by more than the ripple.  The tile **load step** shows the largest dip after the spike (the figure pdn_step judges) against the allowed ripple, with the spike beside it; the plot under the impedance curves draws each IC's ΔV in mV on a log time axis, the allowed band dashed, the spike's first nanoseconds shaded grey (the step is fitted on the impedance up to three times the check frequency; an IC whose fitted step would first move against the load step gets a note, no figures); the reports' IC table has the dip. On the test board the step after
10 ns matches the analytic closed-loop step within 1 % of its dip. A rail with nothing holding it at DC (no source found) gets no step response, only a note: a constant step current would drain
its decaps without limit (I·t/C), which is not a dip a real board shows; set `source`.

**Power tree.** The tab's (and the Converters tab's) **Power tree…** draws the board's power as a flow chart, read
from the board and the settings (`analysis/power_tree.py`, `report/power_tree.py`): sources (connectors with a pad
on a rail and on ground, a stage's input connector), series links (a pass FET, a filter inductor, a 0R or ferrite, a
shunt up to 1 Ω), the switching stages (SMPS: V out, I out, f_sw, the efficiency at its load after a Simulate; also a
switching regulator that is no stage: a `power_out` pin through an inductor to another rail, or an isolated module
with two grounds) and linear regulators (LDO: a part with a `power_in` pin on one rail and a `power_out` pin on another), each rail with its
voltage, and under it its loads (the ICs drawing from it, an output connector; each in its own box) and its
capacitors grouped by value. Fit, Refresh, Copy and Save image… (PNG or SVG) in its window.

## Voltage-aware safety checks

What a net's voltage asks of the copper and the parts around it. Each net's voltage comes from: grounds and the
reference nets (0 V); its name (+12V, VDD_3V3, 48V_BUS); a power stage's input rail and switch node (its v_in; a
boost's v_out), its output after the inductor; a motor bridge's bus and phases; a PDN rail; and through parts in
series with (nearly) no drop (shorts, 0R, shunts and resistors up to 10 Ω, inductors, ferrites, a pass FET given a
short or resistor model: its drain and source, not its gate). Your own win:

```yaml
safety:
  voltages: {/Surge/V_SUPPLY: 58V, Net-(U43-BOOST1): 57V}   # peak, V
  coated: false             # a conformally coated assembly: IPC-2221B A5 / A7 where the solder mask is open
  solder_mask: ipc          # ipc: the mask counts as coating where it covers a gap (B4); bare: left out
  clearance_mm: [[50, 0.6], [100, 1.5]]   # your own table for external layers ([V, mm], e.g. B3 above 3050 m)
  cap_derating: {ceramic: 50%, tantalum: 50%, electrolytic: 80%}
  resistor_derating: 50%
  vds_derating: 80%
  esd_mm: 10mm              # an ESD / TVS part on a connector pin's net this close
  esd_connectors: [J1, J4]  # the board's outside world: warnings (empty: every connector, info)
```

**Run checks** (the whole board, no solve):
- `clearance_voltage`: copper of two nets on one layer closer than IPC-2221B Table 6-1 asks for their voltage
  difference (over 30 V only: below, the fab's basic spacing applies). The column follows the solder mask at the gap,
  read from the board (pads' mask openings and margins, vias' tenting, openings drawn on F.Mask / B.Mask): B1 on
  inner layers; B4 where the mask covers both conductors and the gap (a permanent polymer coating: 0.13 mm at
  31-100 V); where a pad lies open in its mask opening the larger of the bare board's B2 and the assembly's A6
  (0.6 mm up to 100 V, A6's 0.8 mm at 101-150 V); B2 where
  bare copper lies open (a via that isn't tented, a track or pour in an opening: 0.6 mm). With `coated: true` (a
  conformally coated assembly) A7 for the pads and A5 for bare copper. A board read from KiCad whose mask cannot be
  matched counts as bare (B2; B4 with `coated`), as before. Solder mask counts as coating for IPC-2221B's spacing
  only: safety standards (IEC 62368-1, IEC 60664) don't credit it as insulation; `solder_mask: bare` leaves it out
  (all outer copper uncoated) for a board you want spaced that way. Measured edge to edge at the
  closest point, the largest difference at any moment: a switch node swings
  from 0 V to its rail (so beside its rail it is the rail's voltage apart at times), a FET's gate rides on its source
  and a bootstrap net (a capacitor to the switch node and a driver pin) on its switch node, up to `gate_drive_v`
  (10 V) above it, and on through gate resistors (≤ 100 Ω) to the driver's pins. A part's own pads against each
  other don't count (its maker spaces and rates them); a track against them does. An error; a warning when the
  other net's voltage is not known (taken as 0 V; give it under `voltages`).
- `cap_voltage`: a capacitor's voltage against its rating (its **Rated Voltage** field, the HTTP lib's name, or
  Voltage; else "50V" in its value), derated by kind: over the rating an error, over the derated value a warning.
  Capacitors at 10 V or more without a rating: one info issue naming them.
- `esd_protection`: a connector's pins (not ground, not unconnected) with no ESD / TVS part (by its value or
  library name: TVS, ESD, SMBJ, PESD, TPD, USBLC …) on the same net within `esd_mm` (in the plugin, Preferences → **ESD search distance** replaces it on that computer).

**Simulate** (from the solved currents and voltages):
- `resistor_power`: a resistor's loss I²R in the DC paths (all stages together where combined, DC loads) or a motor
  bridge's RMS current, against its **Rated Power** field (or Power; "1/16W" as written; else by package: 0402
  1/16 W … 2512 1 W, 0612 shunts 1 W), derated. Resistors dissipating 50 mW or more without a rating: one info
  issue naming them.
- `vds_rating`: a power stage's switch-node peak (its rail plus the overshoot of the ringing) against the switches'
  **Vds** field, above `vds_derating` a warning, above the rating an error.

On refboard (2026-10-19, the current board, +VBUS 55 V as in the scratch settings, uncoated): clearance 38
errors and 13 warnings (since the voltage ranges and riding nets of 2026-10-17 the gate-drive and bootstrap nets carry
their switch node's voltage, so most of the earlier warnings became errors), none coated; ESD infos at J42, J43,
J44, J41; C52 (10 nF, 50 V) over its rating (65 V between GND and the surge stopper's gate), 23 capacitors over
the 50 % ceramic derating. Simulate of conv1 and conv2: the switch nodes peak at 95.5 / 95.9 V (55 V + the ringing's
~40 V, as the hot-loop check estimates it with the default damping) against the GaN FET's 100 V: over 80 % of it, a
warning each; no resistor over its derated power. (Before, with +VBUS 51.8 V: 16 errors, 27 warnings, 89.6 / 89.9 V.)

## Signal integrity

Run checks solves cross-sections of the board along the listed nets and the differential pairs: a cut across every
copper layer perpendicular to the track (every `step_mm`, 2 mm), with all the copper in it (other nets, pours and
planes as the reference at 0 V), the stackup's dielectrics and solder mask, solved as a 2D electrostatic problem
(`solver/xsection.py`: within 0.2 % of Cohn's exact stripline and coupled-stripline results and of Hammerstad &
Jensen's microstrip). From each cut: Z0 and εeff of a line; Zdiff and Zcomm of a pair; the crosstalk coefficients
of two tracks side by side.

```yaml
si:
  impedance:                       # targets: nets by name or pattern, or a KiCad net class (the .kicad_pro)
    - {nets: [/MCU/SPI_*], z0: 50Ω, tol: 10%}
    - {class: HighSpeed, z0: 45Ω, layers: [F.Cu, B.Cu]}
  pairs:                           # `groundtruth detect` suggests them by name (unreviewed)
    - {p: /USB/D_P, n: /USB/D_N, zdiff: 90Ω, tol: 10%, rise_time: 500ps, max_skew: 10ps}
  crosstalk_max: 5%                # NEXT or FEXT of the aggressor's swing
  stub_factor: 3                   # a via stub resonating below 3 × the knee 0.35/t_r
  step_mm: 2
```

**KiCad 10 tuning profiles** (Board Setup > Tuning Profiles, assigned to net classes) are read from the project
file: a profile's target impedance becomes its class's Z0 target (a Differential profile's, its pairs' Zdiff), and
with time-domain tuning on, its unit delay per layer is checked against the cross-sections' (`tuning_delay`: KiCad
converts lengths to delays with the figure typed there; FR-4 microstrip is ~60 ps/cm, not 100). A profile on the
Default class applies to the listed nets only.

Issues: `impedance` (a net's Z0 outside its target, with the length and the worst cut), `diff_impedance` (a pair's
Zdiff where its nets run together), `diff_skew` (the routed lengths' delay mismatch over max_skew, by default a tenth
of the edge), `crosstalk` (a listed net into a track beside it: NEXT = K_b·min(1, 2·T_d/t_r), FEXT = |K_f|·T_d/t_r on matched lines, and 2·max(FEXT, NEXT/2) at an unterminated receiver,
from the pair's cross-section at its closest stretch and the coupled length), `via_stub` (a via's barrel past the
layers its net uses, resonating at c/(4·l·sqrt(εr))). Listed nets without a target get their Z0 shown. Pairs are
found by name (_P/_N, +/-, CAN_H/CAN_L, DP/DM, X and X*); USB gets 90 Ω, Ethernet / LVDS / HDMI / MIPI / SATA 100 Ω,
PCIe 85 Ω, CAN and RS-485 no target. In the plugin: the **Signal integrity** tab (pairs, targets, limits, Find
pairs, each row's result after Run checks); the console, JSON and HTML reports carry the figures.

On refboard (6 layers, 0.1 mm to the planes): the SPI nets 43.1-43.7 Ω (SPI_MISO up to 62 Ω over 0.27 mm
where In1 has a void under it), DBG_CLK 35.6-36.7 Ω on its inner layer, CAN_H / CAN_L 88-98 Ω differential, routed
13.0 / 15.6 mm (17 ps apart), the strongest crosstalk 1.7 % (ADC_SENSE_B into ADC_RAIL_B, 42 mm side by side),
the lowest via stub resonance 25 GHz. Run checks with these 8 nets and the pair: about 10 s more (156 cuts, solved in
the solver threads).
