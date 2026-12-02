"""The Results tab's KPI tiles: the key numbers of a view (signal route, power stage, DC path, thermal), each as
(title, value, sub-line, status, tooltip). Status: "ok" | "warn" | "error" | "" (no judgement), from the
settings' rules. No wx here: the tiles themselves are theme.Tile."""
from __future__ import annotations

from typing import Optional

Kpi = tuple  # (title, value, sub, status, tip)


def _ce101_row(r, warn_db: float) -> list:
    """The CE101 row of a stage or bridge (MIL-STD-461 input lead current, 30 Hz-10 kHz; 461H ships to 20 kHz),
    when CE101 is set."""
    from ..components.values import format_si
    w = getattr(r, "ce101_worst", None)
    if not w:
        return []
    m = w["margin_db"]
    return [("CE101 margin", f"{m:+.1f} dB", f"@ {format_si(w['f'], 'Hz')}", _margin_status(m, warn_db),
             f"input lead current (CE101) against {r.ce101_limit} (negative: over)")]


def _margin_status(margin_db: Optional[float], warn_db: float) -> str:
    """A margin's status: over the limit (negative) error, under warn_db above it warn, else ok."""
    if margin_db is None:
        return ""
    return "error" if margin_db < 0 else "warn" if margin_db < warn_db else "ok"


def _level(v: float, warn: float, error: float) -> str:
    """A value's status against its warning and error thresholds (larger is worse)."""
    return "error" if v >= error else "warn" if v >= warn else "ok"


def kpis(rr, rules=None) -> list[Kpi]:
    """The tiles for the result `rr` shown on the Results tab, by what it is: a thermal result, a motor bridge
    (one operating point or its sweep), a power stage (its hot loop, a DC path or its RMS view) or a signal route.
    rules: the settings' rules (their thresholds judge the values; defaults without them)."""
    if getattr(rr, "error", None):
        return [("result", "no result", rr.error, "error", rr.error)]
    if rr.kind == "thermal":
        return _thermal(rr, rules)
    if rr.kind == "bridge":
        return _sweep(rr, rules) if rr.view == "sweep" else _bridge(rr, rules)
    if rr.kind == "dcload":                     # a DC rail with loads (analysis/dcload.py): its DC path's tiles
        return _dc(rr, rules)
    if rr.kind == "pdn":                        # a supply rail's PDN impedance (analysis/pdn.py)
        return _pdn(rr)
    if rr.kind == "efficiency":                 # a power stage's efficiency sweep (analysis/efficiency.py)
        return _efficiency(rr)
    if rr.kind == "fb_ripple":                  # the ripple at a controller's FB pin (analysis/fb_ripple.py)
        return _fb_ripple(rr)
    if rr.kind == "measured":                   # a stage's scope capture against the model (analysis/measured.py)
        return _measured(rr)
    if rr.kind == "converter_sweep":            # a stage's operating-point sweep (analysis/converter_sweep.py)
        return _converter_sweep(rr, rules)
    if rr.kind == "bode":                       # responses with their poles and zeros (analysis/transfer.py)
        return _bode(rr)
    if rr.kind == "converter":
        if getattr(rr, "rms_of", None):
            return _rms(rr.rms_of, rules)
        return _dc(rr, rules) if getattr(rr, "view_of", None) else _converter(rr, rules)
    return _route(rr, rules)


def _bode(rr) -> list[Kpi]:
    """A Bode view: the first gain's figures (its gain at the sweep's low end, the −3 dB frequency: the user asked
    for "the DC gain and the −3 dB bandwidth"), then per response its dominant pole (the lowest natural frequency,
    with Q), up to four tiles."""
    from ..analysis.transfer import fmt_hz, gain_figures, pz_rows
    out = []
    g = next((x for x in map(gain_figures, rr.responses) if x is not None), None)
    if g is not None:
        out.append(("gain", f"{g['low_db']:+.2f} dB",
                    (f"−3 dB at {fmt_hz(g['f_3db'])}" if g["f_3db"] else "no −3 dB point in the sweep")
                    + (f" · peaks +{g['peak_db']:.1f} dB" if g["peak_db"] else ""),
                    "warn" if g["peak_db"] and g["peak_db"] >= 3.0 else "",
                    f"the receiver's voltage per volt of the driver at {fmt_hz(g['low_f'])} (the sweep's lowest "
                    f"frequency: the DC gain when it starts low enough; {g['low_ratio']:.4g}×), and where it has "
                    "fallen 3 dB below that (the bandwidth)" + (f"; it peaks {g['peak_db']:.1f} dB above it at "
                                                                f"{fmt_hz(g['peak_f'])} (a resonance)"
                                                                if g["peak_db"] else "")))
    # the lowest phase margin of the op-amps' loops (emi/mna.Circuit.loop_gain): a loop that rings or oscillates
    from ..analysis.transfer import PM_ERROR, PM_WARN
    loops = [r for r in rr.responses if getattr(r, "margin", None)]
    if loops:
        worst = min(loops, key=lambda r: r.margin["pm"])
        pm = worst.margin["pm"]
        positive = worst.margin.get("positive_feedback")
        out.append(("phase margin", "unstable" if positive else f"{pm:.0f}°",
                    f"{worst.name.split(':')[0]}: positive feedback" if positive else
                    f"{worst.name.split(':')[0]} at {fmt_hz(worst.margin['f_c'])}",
                    "error" if pm < PM_ERROR else "warn" if pm < PM_WARN else "",
                    "the lowest phase margin of the op-amps' loops (180° + the loop gain's phase where it falls "
                    "through 1): below 45° the circuit rings, near 0° it oscillates"))
    # the path's step response: its overshoot and settling time (emi/mna.Circuit.step)
    from ..analysis.transfer import fmt_s
    st = next((r.step for r in rr.responses if getattr(r, "step", None)), None)
    lg = (st or {}).get("large")
    if st and len(out) < 4 and lg and lg.get("held"):
        # an op-amp held at its supply's limit (analysis/swing.py): that, not the small-signal step's figures
        lo, hi = lg["levels"]
        out.append(("step", f"clips at {lg['final']:.3g} V", f"{', '.join(lg['held'])} at its limit · driver "
                    f"{lo:g} → {hi:g} V", "warn",
                    "the receiver's step with the driver going from its low level to its high one (the path's Low "
                    "level and Amplitude), each op-amp's output held within its supply (less its Output Swing): an "
                    "op-amp reaches its limit, so the path clips (see the output_saturation issue and the plot)"))
        st = None
    if st and len(out) < 4:
        m = (lg or {}).get("metrics") or st["metrics"]
        if m.get("unstable"):
            out.append(("step", "unstable", "a pole in the right half-plane", "error",
                        "the receiver's response to a 1 V step at the driver grows without bound: the circuit has a "
                        "pole in the right half-plane (see the poles and zeros)"))
        elif m.get("rise") is not None:
            out.append(("step", f"{m['overshoot_pct']:.1f} % overshoot",
                        f"rise {fmt_s(m['rise'])} · settles {fmt_s(m['settling'])}",
                        "warn" if m["overshoot_pct"] >= 20 else "",
                        "the receiver's response to a 1 V step at the driver: its overshoot above the final value, "
                        "the 10-90 % rise time and the time it stays within ±2 % of the final value (the plot below "
                        "the Bode plot)"))
    # a bandwidth limit exceeded (the path's max_bandwidth, an op-amp's Bandwidth field: network_responses)
    over = [n for r in rr.responses for n in r.notes if n.startswith("bandwidth_limit: ")]
    if over:
        out.append(("bandwidth limit", "exceeded", over[0].split(": ", 2)[-1][:60], "warn",
                    "; ".join(n.split(": ", 1)[1] for n in over)))
    for r in [x for x in rr.responses if x.quantity != "loop gain"][:4]:
        if len(out) >= 4:
            break
        rows = pz_rows(r.poles)
        if not rows:
            continue
        p = rows[0]
        how = "exact" if r.exact else (f"fitted, ±{r.fit_error_db:.2f} dB" if r.fit_error_db is not None else "")
        out.append((r.name.split(": ", 1)[-1][:28], fmt_hz(p["f0"]),
                    (f"Q {p['q']:.2g}" if p["q"] else "real pole") + (f" · {how}" if how else ""), "",
                    "the response's dominant pole (its lowest natural frequency); every pole and zero is in the "
                    "map below and the report"))
    return out


def _fb_ripple_tile(r) -> Kpi:
    """The FB ripple's tile: its peak-to-peak, judged against the controller's limits when it has them."""
    status = {"low": "error", "high": "warn", "ok": "ok"}.get(r.status, "")
    lim = ", ".join(f"{k} {v[0] * 1e3:.3g} mV" for k, v in sorted(r.limits.items())) or "no limit given"
    return ("FB ripple", f"{r.fb_pp * 1e3:.3g} mV", f"p-p at {r.fb_pin}; {lim}", status,
            "the switching ripple at the controller's FB pin (analysis/fb_ripple.py): the output's ripple through the "
            "divider, the ground between the divider and the controller, and an injection network from the switch "
            "node; checked against the controller's FB Ripple Min / Max fields")


def _converter_sweep(s, rules=None) -> list[Kpi]:
    """A stage's operating-point sweep: its points, and over them the worst of each output it has."""
    ok = [r for r in s.rows if not r.get("error")]
    out = [("points", f"{len(ok)}", f"of {len(s.rows)}; V in and I out swept", "" if len(ok) == len(s.rows) else "warn",
            "the operating points worked out on this Simulate's solves (a failed point says why in the tooltip)")]

    def worst(key, low=True):
        """The row with the lowest (or highest) value of key, None without one."""
        rows = [r for r in ok if r.get(key) is not None]
        return (min if low else max)(rows, key=lambda r: r[key]) if rows else None

    def where(r):
        """A row's operating point in words."""
        return f"at {r['v_in']:g} V, {r['i_out']:g} A"
    warn = s.limits.get("margin_db", 6.0)
    for key, title in (("radiated_db", "worst radiated"), ("conducted_db", "worst conducted")):
        r = worst(key)
        if r is not None:
            status = "error" if r[key] < 0 else "warn" if r[key] < warn else "ok"
            out.append((title, f"{r[key]:+.1f} dB", where(r), status, f"the smallest {title.split()[1]} margin over "
                        "the sweep's points"))
    r = worst("efficiency")
    if r is not None:
        out.append(("lowest efficiency", f"{r['efficiency'] * 100:.1f} %", where(r), "",
                    "the lowest efficiency over the points (the losses at each: the tooltip's table)"))
    lo, hi = worst("fb_pp"), worst("fb_pp", low=False)
    if lo is not None:
        bad = (s.limits.get("fb_min") is not None and lo["fb_pp"] < s.limits["fb_min"]) or \
            (s.limits.get("fb_max") is not None and hi["fb_pp"] > s.limits["fb_max"])
        out.append(("FB ripple", f"{lo['fb_pp'] * 1e3:.3g}–{hi['fb_pp'] * 1e3:.3g} mV",
                    "p-p over the points", "error" if bad else ("ok" if any(k in s.limits for k in ("fb_min", "fb_max"))
                                                                 else ""),
                    "the ripple at the controller's FB pin over the points, against its FB Ripple Min / Max"))
    r = worst("pm_deg")
    if r is not None:
        out.append(("lowest phase margin", f"{r['pm_deg']:.0f}°", where(r),
                    "error" if r["pm_deg"] < 30 else "warn" if r["pm_deg"] < 45 else "ok",
                    "the control loop's smallest phase margin over the points"))
    r = worst("t_max_c", low=False)
    if r is not None:
        status = ("error" if r["t_max_c"] >= s.limits.get("max_c", 105) else "warn"
                  if r["t_max_c"] >= s.limits.get("warn_c", 85) else "ok")
        out.append(("hottest copper", f"{r['t_max_c']:.0f} °C", where(r), status,
                    "the hottest copper over the points (a draft-mesh thermal solve each)"))
    return out


def _fb_ripple(r) -> list[Kpi]:
    """A stage's FB ripple view: at FB, at the divider's tap, the inductor's ripple, the injection's share."""
    out = [_fb_ripple_tile(r),
           ("at the tap", f"{r.tap_pp * 1e3:.3g} mV", "p-p, the output where the divider takes it", "",
            "the output's ripple at the divider's top pad against the controller's ground pin"
            + (" (copper and parts)" if r.copper else " (the parts alone)")),
           ("inductor ripple", f"{r.delta_i:.3g} A", f"p-p at {r.f_sw / 1e3:.0f} kHz", "",
            "the inductor's ripple current, the triangle that drives it all")]
    if r.paths.get("injection"):
        out.append(("from the injection", f"{r.paths['injection'] * 1e3:.3g} mV", "p-p from the switch node", "",
                    "what the ripple-injection network from the switch node brings to FB alone"))
    return out


def _measured(m) -> list[Kpi]:
    """A stage's capture against the model: the noise, the switching events, the first swing, how much of the event
    the model explains (amber under 60 %), the current's slope the fit fixes and the excitation (a step or a
    pulse)."""
    from ..analysis.measured import GOOD_FIT, _range, _si
    if m.error:
        return [("capture", "error", m.error[:40], "warn", m.error)]
    c = m.capture
    out = [("noise", _si(c["noise"], "V"), "RMS between events", "",
            "the capture's noise where no switching event is (its standard deviation)")]
    if c.get("rate"):
        out.append(("events", _si(c["rate"], "Hz"), "switching rate", "",
                    "the rate of the capture's switching events (well below f_sw: the controller skips pulses or "
                    "bursts at the capture's load)"))
    ev = c["events"][c["main"]] if c.get("events") else None
    sw = ev["swing"] if ev else None
    if sw and not sw["glitch"] and not c.get("coarse"):
        out.append(("first swing", _si(sw["peak"], "V"), _si(sw["t_meas"], "s") + " 10-90 % as captured", "warn" if sw["at_limit"] else "",
                    "the event's first swing: its height and 10-90 % time from the baseline to its extreme, as the scope "
                    "shows it (a spike through the scope: no rise time can be taken out of it; amber at the scope's "
                    "limit)"))
    fit = (m.predicted or {}).get("fit")
    if fit is not None:
        status = "ok" if fit["explained"] >= GOOD_FIT else "warn"
        near = fit["near"]
        out.append(("explained", f"{fit['explained'] * 100:.0f} %", "of the event by the model", status,
                    "how much of the captured event's energy the model's event explains at best (shifted, scaled, "
                    "its rise time and a step or a pulse tried)"))
        out.append(("di/dt", _range(*near["di_dt"], "A/ns"), "the current's slope", status,
                    "the slope of the switched current the fits that explain about as well agree on: a short swing "
                    "through the scope fixes it far better than the rise time and the current apart"))
        if fit["width"] is None:
            out.append(("excitation", "a step", _range(*near["i_edge"], "A") + " in " + _range(*near["rise"], "s"),
                        status, "the switched current and its rise time (the range: about as good fits)"))
        else:
            out.append(("excitation", "a pulse", _range(*near["charge"], "C") + " in "
                        + _range(*near["width"], "s"), status,
                        "a short pulse of current, not a step: at light load the turn-on switches the switch "
                        "node's charge, the inductor current starting from zero"))
    return out


def _efficiency(e) -> list[Kpi]:
    """A power stage's efficiency sweep: at its own load current, the peak (and where), the loss there, where
    continuous conduction ends, and the largest gap to the measured points when there are any."""
    k = e.at(e.i_ref)
    best = max(range(len(e.efficiency)), key=lambda j: e.efficiency[j])
    out = [("efficiency", f"{100 * e.efficiency[k]:.1f} %", f"at {e.currents[k]:.3g} A", "",
            "the model's efficiency at the stage's own load current (P_out / (P_out + P_loss))"),
           ("peak", f"{100 * e.efficiency[best]:.1f} %", f"at {e.currents[best]:.3g} A", "",
            "the highest efficiency over the sweep"),
           ("loss", f"{e.p_loss[k]:.3g} W", f"at {e.currents[k]:.3g} A", "",
            "every loss the model has at the stage's own current (the bars below: by cause)")]
    if e.ccm_from:
        out.append(("continuous from", f"{e.ccm_from:.3g} A", "inductor current", "",
                    "below this load current the inductor current reaches zero each cycle: a controller may skip "
                    "pulses or run discontinuous there, the model stays continuous (shaded)"))
    if e.measured:
        import numpy as np
        mi = [p[0] for p in e.measured if e.currents[0] <= p[0] <= e.currents[-1]]
        if mi:
            model = np.interp(mi, e.currents, e.efficiency)
            gaps = [100 * (m - p[1]) for m, p in zip(model, e.measured) if e.currents[0] <= p[0] <= e.currents[-1]]
            g = max(gaps, key=abs)
            out.append(("model − measured", f"{g:+.1f} pt", f"{len(gaps)} point(s)", "",
                        "the largest difference between the model's efficiency and the measured points (percentage "
                        "points; positive: the model reads higher)"))
    return out


def _pdn(rr) -> list[Kpi]:
    """A rail's PDN: the target, the worst margin (and where), the ICs, the highest peak, the source."""
    from ..components.values import format_si as _full

    def format_si(v, unit=""):
        """Three significant digits on a tile (format_si keeps six, for values read back)."""
        return _full(float(f"{v:.3g}"), unit) if isinstance(v, (int, float)) else _full(v, unit)
    how = getattr(rr, "i_step_source", "set")
    step = getattr(rr, "i_step", None)
    sub = (f"to {format_si(rr.check_to, 'Hz')}" if how == "set" else
           f"step {format_si(step, 'A')} from Supply Current" if how == "fields" else
           f"step {format_si(step, 'A')} ESTIMATED" if how in ("estimate", "partly") else "")
    out = [("target", format_si(rr.target_ohm, "Ω") if rr.target_ohm else "none",
            sub if rr.target_ohm else "set the step current", "warn" if how in ("estimate", "partly") else "",
            "V · ripple / I_step: below it the rail holds its voltage for that current step"
            + ("; I_step is estimated from the ICs' pin counts (half their typical maximum current): set Load step "
               "on the Power integrity tab, or the ICs' Supply Current field" if how in ("estimate", "partly") else ""))]
    if rr.worst:
        w = rr.worst
        st = ("error" if w["margin_db"] < 0 and how not in ("estimate", "partly") else "warn" if w["margin_db"] < 3
              else "ok")
        # why it is the worst, and the best fix tried there (pdn._explain_peaks), in the tile's hover text
        port = next((p for p in rr.ports if p["part"] == w["part"]), {})
        at = next((pk for pk in port.get("peaks", ()) if pk["f"] == w["f"]), port.get("worst") or {})
        from ..analysis.pdn import point_advice
        why = (f"; {at['cause']}" if at.get("cause") else "") + (f"; {point_advice(at)}" if point_advice(at) else "")
        out.append(("worst margin", f"{w['margin_db']:+.1f} dB", f"{w['part']} @ {format_si(w['f'], 'Hz')}", st,
                    f"the IC furthest over (or nearest to) the target, held there by {w['holds']}{why}"))
    dcs = [(d, d["part"]) for d in getattr(rr, "dc_ics", ())]
    if dcs:
        d, part = min(dcs, key=lambda t: t[0]["v"] - t[0]["limit"])
        st = "error" if d["v"] < d["limit"] else "ok"
        out.append(("lowest DC", f"{d['v']:.3f} V", f"{part}: −{d['drop_mv']:.1f} mV, min {d['limit']:.3g} V", st,
                    f"the DC voltage at each IC's supply pins with every IC drawing its maximum current: the rail's "
                    f"voltage less the IR drop in the copper (supply {d['supply_mv']:.1f} mV + return "
                    f"{d['return_mv']:.1f} mV at {part}); the limit is {d['limit_how']}. The map is the view "
                    f"'{getattr(rr, 'dc_view', '')}'"))
    steps = [(p["step"], p["part"]) for p in rr.ports if p.get("step") and p["step"].get("peak_late") is not None]
    if steps and rr.voltage:
        m, part = max(steps, key=lambda t: t[0]["peak_late"])
        # the band the run judged with (kept with the step; a run kept before PdnResult.ripple: the step's own)
        allowed = rr.voltage * getattr(rr, "ripple", None) if getattr(rr, "ripple", None) else \
            rr.voltage * float(next((r.step.get("max_dev") for r in getattr(rr, "responses", ())
                                     if getattr(r, "step", None) and r.step.get("max_dev")), 0.05))
        est = how in ("estimate", "partly")
        st = ("error" if m["peak_late"] > allowed and not est else "warn" if m["peak_late"] > allowed or est
              else "ok")
        # the move shown is the one ranked and judged: the largest |ΔV| after the spike, with its sign (a dip, or
        # an overshoot when that is larger)
        move = m["dip_late"] if abs(m["dip_late"]) >= m["peak_late"] - 1e-12 else m["peak_late"]
        spike = m.get("peak", abs(m.get("dip") or 0.0))
        out.append(("load step", f"{move * 1e3:+.3g} mV",
                    f"{part} of ±{allowed * 1e3:.3g} mV" + (f"; spike ±{spike * 1e3:.3g} mV" if spike
                                                             and spike > m["peak_late"] else ""), st,
                    f"the rail's largest move at an IC when its load steps by {format_si(step, 'A')}"
                    + (" (ESTIMATED)" if est else "") + ", after the copper's first nanoseconds (that spike is the "
                    "impedance above the decaps, which the target judges): the decaps' and the source's dip, against "
                    "the allowed ripple; the plot below the curves shows it against time"))
    used = [c for c in getattr(rr, "decaps", ()) if "little" in c]
    if used:
        little = [c["ref"] for c in used if c["little"]]
        out.append(("decaps", f"{len(used) - len(little)} of {len(used)} work",
                    ("doing little: " + ", ".join(little[:4]) + (" …" if len(little) > 4 else "")) if little
                    else "each carries ≥5 % somewhere", "warn" if little else "ok",
                    "decaps that carry at least 5 % of an IC's current somewhere below the check frequency; the "
                    "others are too far from every IC or resonate where other parts already hold the rail (the "
                    "plot under the curves: each part's share of the worst IC's current)"))
    out.append(("ICs", str(len(rr.ports)), ", ".join(p["part"] for p in rr.ports[:4])
                + (" …" if len(rr.ports) > 4 else ""), "", "the ICs with supply pins on the rail (ports)"))
    # the highest peak below check_to (where the target applies; above it the package and die decouple), of a port
    # whose curve is physical (pdn.nonphysical_from), with its cause (pdn._explain_peaks)
    peaks = [(pk, p["part"]) for p in rr.ports if p.get("nonphysical_from") is None for pk in p["peaks"]
             if pk["f"] <= rr.check_to]
    if peaks:
        pk, part = max(peaks, key=lambda t: t[0]["z_ohm"])
        pair = (f"{pk['low'].replace('source ', '')}↔{pk['high'].replace('source ', '')}"
                if pk.get("low") and pk.get("high") and pk["low"] != pk["high"] else "")
        out.append(("highest peak", format_si(pk["z_ohm"], "Ω"),
                    f"{part} @ {format_si(pk['f'], 'Hz')}" + (f" ({pair})" if pair else ""), "",
                    "the highest anti-resonance below the check frequency"
                    + (f": {pk['cause']}" if pk.get("cause") else ": two decaps, or the decaps and the planes, "
                       "ringing together")
                    + (f"; Z0 {format_si(pk['z0'], 'Ω')}, Q {pk['q']:.2g}" if pk.get("z0") else "")))
    if rr.source:
        out.append(("source", rr.source.split(" ", 1)[0], "R + jωL", "", rr.source))
    return out


def _route(rr, rules) -> list[Kpi]:
    """A signal route: where its return current flows, the loop inductance against the ideal one, the via or
    part carrying most of the return, plane displacement, loop moment and the radiated margin."""
    warn_db = getattr(rules, "emi_margin_db", 6.0)
    out = []
    shares = sorted(rr.layer_share.items(), key=lambda kv: -kv[1])
    if shares:
        main, s = shares[0]
        rest = ", ".join(f"{l} {v * 100:.0f} %" for l, v in shares[1:] if v >= 0.05)
        out.append(("return current", f"{s * 100:.0f} % {main}", rest or "on one layer", "",
                    "share of the return current per plane layer"))
    if rr.solves:
        ratio = f"{rr.l_ratio:.2f}× ideal" if rr.l_ratio else ""
        st = _level(rr.l_ratio, getattr(rules, "detour_warning", 1.25), getattr(rules, "detour_error", 2.0)) \
            if rr.l_ratio else ""
        out.append(("loop inductance", f"{rr.solves[-1]['L_nH']:.2f} nH", ratio, st,
                    "the signal's loop; ideal = a continuous plane under the whole route"))
    from ..analysis.simulate import displacement, point_transfers
    from ..report.formats import share
    t = next(iter(point_transfers(rr.transfers)), None)
    if t is not None:
        out.append(("main transfer", share(t["fraction"]), f"{t['name']}, {t['distance_mm']:.1f} mm away",
                    "", "the via or part carrying most of the return between layers or nets"))
    t = displacement(rr.transfers)
    if t is not None:
        out.append(("plane displacement", share(t["fraction"]),
                    f"{'–'.join(t['layers'])} @ {t.get('f', 0) / 1e6:.4g} MHz", "",
                    "net displacement current through the plane capacitance between these two layers (board-wide "
                    "model, at the frequency shown), spread over the whole pair. Above 1× it is a resonant current "
                    "circulating between the planes and the vias joining them; the model has no radiation loss, so "
                    "a peak is an upper estimate."))
    if rr.m_excess_db is not None:
        out.append(("loop moment", f"{rr.m_excess_db:+.1f} dB", "vs the ideal return", "",
                    "radiating loop moment compared with a perfect return path"))
    if rr.worst:
        m = rr.worst["margin_db"]
        out.append(("radiated margin", f"{m:+.1f} dB", f"@ {rr.worst['f'] / 1e6:.4g} MHz",
                    _margin_status(m, warn_db), "worst harmonic against the radiated limit (negative: over)"))
    out += _return_tiles(rr)
    out += _split_tiles(rr)
    out += _line_tiles(rr)
    out += _receiver_tiles(rr, rules)
    return out


def _return_tiles(rr) -> list[Kpi]:
    """A signal route's return under it (RouteResult.return_under [A136]): its lowest share away from the ends, where,
    and the layer change near it; amber under 70 %."""
    ru = getattr(rr, "return_under", None)
    if not ru:
        return []
    near = ru.get("near")
    at = f"at {ru['s_mm']:.1f} mm" + (f", {abs(near['s_mm'] - ru['s_mm']):.1f} mm from the layer change "
                                      f"{near['from']}→{near['to']}" if near and abs(near["s_mm"] - ru["s_mm"]) < 5
                                      else "")
    nb = ru.get("nearest")
    if nb:                                  # the via or part nearest the spot that carries the return across
        at += f"; nearest return path {nb['name']} {nb['distance_mm']:.1f} mm away"
    tip = (f"the return current right under the route (all layers, within ±{ru['half_mm']:.1f} mm, twice the trace's "
           "height over its plane, in phase with the signal) against what a perfect plane keeps there "
           f"({ru['ideal'] * 100:.0f} % of it), its lowest away from the route's ends: {ru['share'] * 100:.0f} % of "
           f"ideal {at}; along the route on average {ru['mean'] * 100:.0f} %. Under 70 % the return has left the route "
           "there (a gap or slot in its plane): the cross-section below marks it")
    return [("return under the route", f"{ru['share'] * 100:.0f} % of ideal", at, "warn" if ru["low"] else "ok",
             tip)]


def _split_tiles(rr) -> list[Kpi]:
    """Where a signal route's emission comes from (RouteResult.emission_split [A135]): the stretch that stands out,
    or spread along it; and what a 2x slower edge gains at the worst harmonic."""
    from ..report.formats import split_line
    sp = getattr(rr, "emission_split", None)
    if not sp:
        return []
    top = sp.get("top") or []
    value = (f"{top[0]['share'] * 100:.0f} % (even {top[0].get('even', 0) * 100:.0f} %) {top[0]['what']}" if top
             else "spread along the route")
    value += f" @ {sp['f'] / 1e6:.4g} MHz"
    sl = sp.get("slower")
    sub = (f"a 2x slower edge: {sl['gain_db']:+.1f} dB" if sl and sl["gain_db"] >= 0.5 else
           "a slower edge gains little (the worst harmonic is below its corner)" if sl else "")
    return [("emission from", value, sub, "", split_line(sp))]


def _line_tiles(rr) -> list[Kpi]:
    """A signal route's line (RouteResult.line [A134]): the line the receiver hangs on (behind the path's last
    op-amp or inductor / capacitor, if any): its Z0, delay, and whether it is a transmission line for the edge
    (then the match at its ends: Γ at the driver and at the receiver)."""
    from ..components.values import format_si
    ln = getattr(rr, "line", None)
    if not ln or ln.get("z0_min") is None:
        return []
    z = (f"{ln['z0_min']:.0f} Ω" if ln["z0_max"] - ln["z0_min"] < 2 else f"{ln['z0_min']:.0f}-{ln['z0_max']:.0f} Ω")

    def t(x):
        """A time in words, 3 digits."""
        return format_si(float(f"{x:.3g}"), "s")
    where = "" if ln["from"] == "driver" else f" after {ln['from']}"
    gs, gl = ln["gamma_source"], ln["gamma_load"]
    if ln["long"]:
        ends = (f"Γ {gs:+.2f} at the driver, " if gs is not None else f"from {ln['from']}, ") + f"{gl:+.2f} at the receiver"
        sub = f"{ln['length_mm']:.0f} mm{where}, {t(ln['t_d'])}: long for the edge; {ends}"
        # amber when both ends reflect and the simulated edge does ring (a series R further along may damp it)
        rings = max(((e["metrics"].get("overshoot_pct") or 0.0) for e in (getattr(rr, "edges", None) or [])),
                    default=100.0) > 10.0
        # |Γ|: a large C at the receiver reflects negatively (−1) and rings with a low-ohm driver too
        st = "warn" if (gs is None or abs(gs) > 0.33) and abs(gl) > 0.33 and rings else "ok"
    else:
        sub, st = f"{ln['length_mm']:.0f} mm{where}, {t(ln['t_d'])}: short for the edge (lumped)", "ok"
    src = (f"the driver's end {ln['r_source']:.0f} Ω (driver" + (f" and {', '.join(ln['series'])}" if ln["series"]
                                                                 else "") + ")") if ln["r_source"] is not None else         f"it starts behind {ln['from']}, which isolates it from the driver at a fast edge"
    # the receiver's capacitance and the frequency its reflection is taken at (line_properties: Z_L = R ∥ C there)
    c_f, f_k = ln.get("load_f") or 0.0, ln.get("f_knee")
    load_c = f", {format_si(float(f'{c_f:.3g}'), 'F')} to ground" if c_f else ""
    knee = (f" (Γ at the edge's knee frequency {format_si(float(f'{f_k:.3g}'), 'Hz')}: a small C is an open end, "
            "a large one a short)") if f_k else ""
    tip = (f"the line the receiver hangs on: {ln['length_mm']:.0f} mm{where}, Z0 {z}, εeff {ln['eeff']:.2f}, one-way "
           f"delay {t(ln['t_d'])} (the whole path {t(ln['t_d_path'])}, {ln['segments']} line(s) between op-amps and "
           f"series L / C). Longer than a sixth of the edge ({t(ln['edge'])}) it is a transmission line: reflecting "
           "at both ends it rings; matching one end stops it (a series resistor at the driver making it Z0, or a "
           f"termination at the receiver). Here {src}"
           + (f"; {', '.join(ln['series_further'])} further along the line damps it too" if ln.get("series_further")
              else "") + "; the receiver "
           + (f"terminated with {ln['load_ohms']:.0f} Ω ({', '.join(ln['terminations']) or 'load_ohms'})"
              if ln["load_ohms"] else "an input capacitance")
           + load_c + knee)
    return [("line", f"Z0 {z}", sub, st, tip)]


def _receiver_tiles(rr, rules) -> list[Kpi]:
    """A signal route's receiver: the driver's real edge there (RouteResult.edges [A132]): the overshoot (the worst
    receiver), its rise against the driver's and when it settles."""
    from ..components.values import format_si
    edges = list(getattr(rr, "edges", None) or [])
    if not edges:
        return []

    def over(e):
        """An edge's overshoot in % (0 when it has none, or no final level: AC-coupled)."""
        return e["metrics"].get("overshoot_pct") or 0.0
    e = max(edges, key=over)
    m = e["metrics"]
    name = e["name"].split("→")[-1].strip()
    limit = getattr(rules, "signal_overshoot_pct", 10.0)
    high = e["low"] + e["swing"]
    def t(x):
        """A time in words, 3 digits ("2.6 ns")."""
        return format_si(float(f"{x:.3g}"), "s")
    settles = m.get("settling")
    lin = e.get("linear_final")
    if e.get("held") and lin is not None and abs(lin - m["v_final"]) > 0.05 * max(e["swing"], 1e-9):
        return [("at the receiver", f"held at {m['v_final']:.3g} V", f"{name}: an op-amp's supply limit "
                 f"(unheld: {lin:.3g} V)", "warn",
                 "the driver's edge at the receiver with the path's op-amps held within their supplies: an output "
                 "runs into its rail, so the receiver sits there; the linear circuit would settle at the level in "
                 "brackets (an inverting stage on a single supply, or too much gain for the supply)")]
    if m.get("rise") is None:               # AC-coupled (no final level): its peak, and when it has decayed
        return [("at the receiver", f"{m['v_peak']:.3g} V peak",
                 f"{name}: AC-coupled" + (f", decays in {t(settles)}" if settles else ""), "",
                 "the driver's edge at the receiver: the path blocks DC (a series capacitor), so the edge arrives "
                 "as a peak that decays")]
    if e.get("unlimited"):                  # an op-amp with no known supply: a level no real output reaches
        return [("at the receiver", "supply unknown", f"{name}: an op-amp's output is not held (linear "
                 f"{m['v_final']:.3g} V)", "warn",
                 "the driver's edge at the receiver through the path's op-amp, linear: its supply pins are not on "
                 "known rails, so its output is not held within them and this level may be one it cannot reach. "
                 "Name the supply rails (a net with its voltage in the name, or safety: voltages) to see the real "
                 "edge")]
    past = max(m["v_peak"] - high, e["low"] - m["v_min"], 0.0)
    sub = (f"{name}: rise {t(m['rise'])} (driver {t(m['t_r_in'])})"
           + (f", settles {t(settles)}" if settles else ""))
    tip = ("the driver's real edge (its rise time and swing) at the receiver, from the path's circuit: overshoot over "
           "the final level, the 10-90 % rise, the settling into ±2 %"
           + (f". It peaks {past:.2g} V past the driver's rail: in a real receiver its input clamps (ESD diodes) "
              "carry that, and the ringing is the path's (a series resistor at the driver near Z0 minus the driver's "
              "own resistance damps it)" if past > 0.05 else ""))
    st = "warn" if over(e) > limit else "ok"
    return [("at the receiver", f"{over(e):+.0f} % overshoot" if over(e) else "no overshoot", sub, st, tip)]


def _bridge(b, rules) -> list[Kpi]:
    """A motor bridge: its drive at the operating point and what the legs do together."""
    warn_db = getattr(rules, "emi_margin_db", 6.0)
    op, d = b.operating, b.drive
    out = [("drive", f"duty {op['duty']:.3f}", f"{op['mode']}, {op['speed_rpm']:g} rpm, {op['f_pwm'] / 1e3:g} kHz",
            "" if op["reached"] else "warn",
            "six-step: the PWM duty that drives the phase current at this speed and bus voltage"
            + ("" if op["reached"] else "; the current asked for is not reached"))]
    out.append(("phase current", f"{max(d['phase_rms']):.4g} A RMS",
                f"edges up to {max(d['edges']):.4g} A", "",
                "current in the motor's phases, and the largest current a switch turns on or off"))
    if b.caps:
        top = b.caps[0]
        out.append(("bus ripple", f"{d['bus_ac_rms']:.4g} A RMS",
                    f"{'input' if top['lisn'] else top['name']} {top['rms_a']:.3g} A", "",
                    "AC part of the current the legs draw from the bus; and the bus capacitor carrying most of it"))
    wl = b.worst_leg
    if wl.get("overshoot_v") is not None and op.get("v_bus"):
        frac = wl["overshoot_v"] / op["v_bus"]
        st = _level(frac, getattr(rules, "overshoot_warning", 0.25), getattr(rules, "overshoot_error", 0.5))
        out.append(("L·di/dt", f"{wl['overshoot_v']:.1f} V", f"{frac * 100:.0f} % of {op['v_bus']:g} V, "
                    f"{wl['overshoot_leg'].split()[-1]}", st,
                    "the worst leg's spike from its hot-loop inductance at the largest switched current"))
    if b.conducted_worst:
        m = b.conducted_worst["margin_db"]
        out.append(("conducted margin", f"{m:+.1f} dB", f"@ {b.conducted_worst['f'] / 1e6:.4g} MHz",
                    _margin_status(m, warn_db), "all legs together at the input, read by a simulated receiver"))
    out += _ce101_row(b, warn_db)
    if wl.get("radiated"):
        m = wl["radiated"]["margin_db"]
        out.append(("radiated margin", f"{m:+.1f} dB", f"leg {wl['radiated_leg'].split()[-1]}",
                    _margin_status(m, warn_db), "the worst leg's hot loop against the radiated limit"))
    if b.losses:
        top = b.losses[0]
        out.append(("losses", f"{sum(x['power_w'] for x in b.losses):.2f} W",
                    f"{top['ref']} {top['power_w']:.2f} W", "",
                    "the parts' losses from the drive: switches (conduction, reverse conduction, hard turn-on, output "
                    "charge), snubbers, capacitor ESR, series parts; the copper's on the RMS view"))
    noise = [v for v in getattr(b, "victims", []) if v["kind"] == "net"]
    if noise:
        v = max(noise, key=lambda r: r["peak"])
        out.append(("victim noise", f"{v['peak']:.2f} V", f"{v['name'].split('/')[-1]} at {v['to']}",
                    "warn" if v["peak"] > v["limit"] else "",
                    "the largest noise a victim net's receiver sees at the switching edges (its ground against the "
                    "driver's, and what the hot loop induces along it)"))
    return out


def _converter(c, rules) -> list[Kpi]:
    """A power stage: hot-loop inductance, the L·di/dt overshoot against the input voltage, ringing, the input
    capacitors' shares, conducted and radiated margins and the common-mode budget."""
    warn_db = getattr(rules, "emi_margin_db", 6.0)
    out = [("hot loop", f"{c.loop_nh:.2f} nH", f"{c.loop_mohm:.0f} mΩ at {c.loop_f / 1e6:g} MHz", "",
            "inductance of the switching loop (switches and input capacitors)")]
    frac = c.overshoot_v / c.v_in if c.v_in else None
    st = _level(frac, getattr(rules, "overshoot_warning", 0.25), getattr(rules, "overshoot_error", 0.5)) \
        if frac is not None else ""
    out.append(("L·di/dt", f"{c.overshoot_v:.1f} V", f"{frac * 100:.0f} % of {c.v_in:g} V" if frac is not None
                else "set v_in to judge it", st, "voltage spike from the hot loop's inductance at the switching edge"))
    if c.ringing:
        out.append(("ringing", f"{c.ringing['f'] / 1e6:.0f} MHz", f"Q {c.ringing['q']:.1f}", "",
                    "the hot loop's inductance with the switches' C_oss"))
    rec = getattr(c, "recovery", None)
    if rec:
        out.append(("recovery", f"{rec['i_rr']:.1f} A", f"{rec['q_rr'] * 1e9:g} nC in {rec['t_rr'] * 1e9:.1f} ns"
                    + (f", ≈{rec['overshoot_v']:.0f} V" if rec.get("overshoot_v") else ""), "",
                    "the rectifier's reverse-recovery spike at the hard turn-on (q_rr: a silicon body diode)"))
    caps = [x for x in c.caps if not x["lisn"]][:3]
    if caps:
        out.append(("input capacitors", f"{caps[0]['share_hf'] * 100:.0f} % {caps[0]['name']}",
                    ", ".join(f"{x['name']} {x['share_hf'] * 100:.0f} %" for x in caps[1:]) or "one capacitor", "",
                    "share of the loop current at 100 MHz"))
    if c.conducted_worst:
        m = c.conducted_worst["margin_db"]
        out.append(("conducted margin", f"{m:+.1f} dB", f"@ {c.conducted_worst['f'] / 1e6:.4g} MHz",
                    _margin_status(m, warn_db), "worst reading against the conducted limit (negative: over)"))
    out += _ce101_row(c, warn_db)
    if c.worst:
        m = c.worst["margin_db"]
        out.append(("radiated margin", f"{m:+.1f} dB", f"@ {c.worst['f'] / 1e6:.4g} MHz", _margin_status(m, warn_db),
                    "the hot loop's radiated estimate against the limit (negative: over)"))
    if c.cm:
        out.append(("common-mode budget", f"≤ {c.cm['budget_pf']:.2g} pF", "switch node to chassis", "",
                    "largest switch-node capacitance to the chassis that keeps conducted emission under the limit"))
    lp = getattr(c, "loop", None)
    if lp and lp.get("pm") is not None:
        from ..analysis.transfer import fmt_hz
        status = "error" if lp["pm"] < 30 else "warn" if lp["pm"] < 45 else "ok"
        out.append(("phase margin", f"{lp['pm']:.0f}°", f"crossover {fmt_hz(lp['fc'])}"
                    + (f", GM {lp['gm_db']:.0f} dB" if lp.get("gm_db") is not None else ""), status,
                    "the control loop's phase margin at its crossover (analysis/loop.py; aim for 45° or more): its "
                    "Bode view shows the loop gain"))
    ls = getattr(c, "load_step", None)
    if ls is not None and not ls.error and ls.worst is not None:
        out.append(_load_step_tile(ls))
    fr = getattr(c, "fb_ripple", None)
    if fr is not None and not fr.error:
        out.append(_fb_ripple_tile(fr))
    return out


def _load_step_tile(ls) -> Kpi:
    """The load step's tile: the worst node's dip in mV and per cent, its recovery; red over the step's max_dev,
    amber over half of it (analysis/load_step.py)."""
    from ..analysis.transfer import fmt_s
    w = ls.worst
    m = w.metrics
    share = m["peak"] / ls.v_out if ls.v_out else 0.0
    status = "error" if share > ls.step.max_dev else "warn" if share > 0.5 * ls.step.max_dev else "ok"
    rec = "not recovered" if m["recovery"] is None else f"back in {fmt_s(m['recovery'])}"
    what = "coil on" if ls.step.switched else f"{ls.step.i_from:g}→{ls.step.i_to:g} A"
    return ("load step", f"{m['dip'] * 1e3:+.3g} mV", f"{m['dip_pct']:+.1f} % at the {w.node}, {rec} ({what})", status,
            "the output's dip when the load steps (the stage's load_step, else half to full load), from the closed "
            "loop and the output capacitors: its view shows the impedances and the voltages over time")


def _dc(c, rules) -> list[Kpi]:
    """One DC path of a power stage (the one viewed): current, resistance with drop and loss, current density and
    its busiest via."""
    p = next(x for x in c.dc if x["name"] == c.view_of)
    w, e = getattr(rules, "current_density_warning", 50.0), getattr(rules, "current_density_error", 100.0)
    if p.get("combined"):       # several paths at once (power.combine_dc): no one resistance or drop, its loss
        middle = ("copper loss", f"{p['loss_w'] * 1e3:.0f} mW" if p["loss_w"] < 1 else f"{p['loss_w']:.2f} W",
                  "all paths together", "", "the copper's and the vias' I²R loss of every path's current at once")
    else:
        middle = ("resistance", f"{p['r_mohm']:.2f} mΩ", f"{p['drop_mv']:.1f} mV, {p['loss_w'] * 1e3:.0f} mW", "",
                  "path resistance (copper, vias and the series parts on it), drop and loss")
    out = [("DC " + p["name"], f"{p['current_a']:.3g} A", "", "", "the DC path and its current"), middle,
           ("current density", f"{p['sustained_a_mm2']:.0f} A/mm²",
            f"sustained, on {p['sustained_layer']} (peak {p['peak_a_mm2']:.0f})",
            _level(p["sustained_a_mm2"], w, e),
            "averaged over 1 mm of copper; the peak is one grid cell; click: zoom the maps to the spot (the cyan ×), "
            "and from KiCad show its copper there")]
    if p["vias"]:
        v = p["vias"][0]
        load = v.get("load_pct")
        out.append(("busiest via", f"{v['current_a']:.2f} A",
                    f"{v['name']}" + (f", {load:.0f} % of IPC-2221" if load is not None else ""),
                    _level(load, 80.0, 100.0) if load is not None else "",
                    "IPC-2221 capacity for a 10 K rise from the drill and plating; click: zoom the maps to it (the "
                    "white ring), and from KiCad select it there"))
    if c.kind == "dcload" and getattr(c, "loads", None):     # a DC rail: the drop its worst-off load sees
        worst = max(c.loads, key=lambda r: r["drop_mv"])
        limit = c.max_drop * 1e3 if c.max_drop else None
        out.insert(1, ("worst drop", f"{worst['drop_mv']:.1f} mV",
                       f"at {worst['pin']} ({worst['supply_mv']:.1f} supply + {worst['return_mv']:.1f} return"
                       + (f"; {worst['pins_mv']:.1f} at the pins" if worst.get("pins_mv") else "") + ")",
                       _level(worst["drop_mv"], 0.8 * limit, limit) if limit else "",
                       "the voltage drop from the source to the load that sees the most"
                       + (f"; the rail's limit is {limit:.0f} mV" if limit else "")))
    return out


def _sweep(b, rules) -> list[Kpi]:
    """A motor bridge's sweep: the worst of its operating points."""
    warn_db = getattr(rules, "emi_margin_db", 6.0)
    rows = [r for r in b.sweep if not r.get("error")]
    out = [("operating points", f"{len(b.sweep)}", f"{sum(1 for r in rows if not r['reached'])} not reached",
            "warn" if any(not r["reached"] for r in rows) else "",
            "every phase current at every speed of the bridge's sweep, from the operating point's solves")]
    if not rows:
        return out

    def at(r):
        """An operating point as text."""
        return f"{r['i_phase']:g} A, {r['speed_rpm']:g} rpm"
    top = max(rows, key=lambda r: r["loss_w"])
    out.append(("losses", f"{top['loss_w']:.1f} W", f"parts, at {at(top)}", "", "the largest parts' loss of the sweep"))
    hot = max(rows, key=lambda r: r["sustained_a_mm2"])
    w, e = getattr(rules, "current_density_warning", 50.0), getattr(rules, "current_density_error", 100.0)
    out.append(("RMS current density", f"{hot['sustained_a_mm2']:.0f} A/mm²", f"at {at(hot)}",
                _level(hot["sustained_a_mm2"], w, e), "the largest sustained RMS current density of the sweep"))
    for key, title, tip in (("conducted_margin_db", "conducted margin", "all legs at the input, simulated receiver"),
                            ("radiated_margin_db", "radiated margin", "the worst leg, scaled with its edge current")):
        got = [r for r in rows if r.get(key) is not None]
        if got:
            r = min(got, key=lambda x: x[key])
            out.append((title, f"{r[key]:+.1f} dB", f"at {at(r)}", _margin_status(r[key], warn_db),
                        f"the smallest of the sweep: {tip}"))
    return out


def _rms(b, rules) -> list[Kpi]:
    """A motor bridge's RMS currents from the battery to the motor (its RMS view)."""
    r = b.rms
    w, e = getattr(rules, "current_density_warning", 50.0), getattr(rules, "current_density_error", 100.0)
    out = [("RMS current density", f"{r['sustained_a_mm2']:.0f} A/mm²",
            f"sustained, on {r['sustained_layer']} (peak {r['peak_a_mm2']:.0f})", _level(r["sustained_a_mm2"], w, e),
            "the six-step drive's currents, battery to motor and the switching currents, as RMS: what heats the "
            "copper; averaged over 1 mm, the peak is one grid cell; click: zoom the maps to the spot (the cyan "
            "×), and from KiCad show its copper there"),
           ("copper loss", f"{r['copper_w']:.2f} W", f"phase {max(b.drive['phase_rms']):.3g} A RMS", "",
            "Joule heat in the copper of the modelled region (vias and parts not included)")]
    if r["vias"]:
        v = r["vias"][0]
        load = v.get("load_pct")
        out.append(("busiest via", f"{v['current_a']:.2f} A RMS",
                    f"{v['name']}" + (f", {load:.0f} % of IPC-2221" if load is not None else ""),
                    _level(load, 80.0, 100.0) if load is not None else "",
                    "IPC-2221 capacity for a 10 K rise from the drill and plating; click: zoom the maps to it (the "
                    "white ring), and from KiCad select it there"))
    return out


def _capacity(t) -> list[Kpi]:
    """A thermal capacity search: the current (or load factor) at which the hottest copper or part reaches the
    limit, what limits it, and the losses there. Below 1× (the operating point already too hot) is an error,
    under 1.2× a warning."""
    from ..analysis.thermal import capacity_text, zero_text
    c = t.capacity
    s = c["scale"] if c.get("bound") != "zero" else 0.0
    status = "ok" if c.get("bound") == "above" else "error" if s < 1 else "warn" if s < 1.2 else "ok"
    if c.get("currents") is not None:
        head = ("load capacity", capacity_text(c), ", ".join(f"{n} {i:.3g} A" for n, i in c["currents"].items())
                if s > 0 else zero_text(c), status,
                f"every power stage's load scaled by one factor: where the hottest copper or part junction reaches "
                f"{c['limit_c']:g} °C (thermal.capacity_c)")
    else:
        head = ("current capacity", capacity_text(c), f"{c['stage']}; operating point {c['i_nominal']:g} A "
                f"({100 / s:.0f} % of it)" if s > 0 else
                zero_text(c), status,
                f"the load current at which the hottest copper or part junction reaches {c['limit_c']:g} °C, the "
                f"other power stages at their operating points (thermal.capacity_c)")
    return [head,
            ("limited by", c["limited_by"], f"{c['t_hottest']:.1f} °C, limit {c['limit_c']:g} °C", "",
             "where the limit is reached first"),
            ("total loss", f"{t.power_w:.2f} W", f"copper {t.copper_w:.2f} W, parts {t.parts_w:.2f} W", "",
             "Joule heat of the DC paths plus the parts' losses at this current")]


def _thermal(t, rules) -> list[Kpi]:
    """A thermal result: the hottest copper, the losses and the hottest part (or the capacity tiles)."""
    if getattr(t, "capacity", None):
        return _capacity(t)
    out = [("hottest copper", f"{t.t_max:.1f} °C", f"{t.t_max - t.ambient_c:+.1f} K over {t.ambient_c:g} °C, "
            f"{t.hotspot_layer}", _level(t.t_max, t.warn_c, t.max_c), "the hot spot of the copper"),
           ("total loss", f"{t.power_w:.2f} W", f"copper {t.copper_w:.2f} W, parts {t.parts_w:.2f} W", "",
            "Joule heat of the DC paths plus the parts' losses")]
    hottest = sorted(t.parts, key=lambda p: -p["t_c"])[:1]
    for p in hottest:
        out.append(("hottest part", f"{p['t_c']:.1f} °C", f"{p['ref']}, {p['power_w']:.2f} W",
                    _level(p["t_c"], t.warn_c, t.max_c), "board temperature under the part's pads"))
    et = getattr(t, "electrothermal", None) or {}
    if et:              # the electro-thermal coupling (analysis/electrothermal.py)
        top = (et.get("vias") or [None])[0]
        sub = (f"busiest via {top['current20_a']:.3g} → {top['current_a']:.3g} A" if top and
               top.get("current20_a") is not None else (et.get("stopped") or ""))
        # stopped before its first round (no DC model to solve again, another model than Simulate's): it did not
        # run, which "not settled" (rounds ran out) would hide; the reason under it
        state = "settled" if et.get("settled") else "not run" if not et.get("rounds") and et.get("stopped") \
            else "not settled"
        out.append(("electro-thermal", state,
                    f"{et.get('rounds', 0)} of at most {et.get('max_rounds', 0)} rounds; {sub}",
                    "" if et.get("settled") else "warn",
                    "the DC paths solved again with the copper at its temperature, then Thermal again, until no "
                    f"path's loss or via's current moved more than {et.get('tolerance', 0) * 100:g} %; the busiest via's "
                    "current at 20 °C and at temperature (the notes and the report list the vias)"))
    return out


def notes(rr) -> str:
    """The result's notes on one line (shown under the tiles)."""
    return "; ".join(getattr(rr, "notes", []) or [])
