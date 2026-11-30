"""A board's power stages against their scope captures (analysis/measured.py), without the window.

    .venv/Scripts/python tools/dev/measured_check.py BOARD SETTINGS [--only STAGE] [--cache R.pickle]
        [--rise 2.5ns,10ns] [--resolution 2] [--capture F.csv --scope-bw 200MHz --adc-rate 2G]

Simulates the stages (or loads a --cache made by an earlier run) and prints every `measured:` capture of the
settings against the model: the capture's events, edge and ring, the predicted event at the input pins, the rise
time and edge current that match. --rise: the predicted event's figures at other rise times too (no new solve: the
pins' response is linear in the current). --capture: a file not in the settings, against the first stage.
"""
from __future__ import annotations

import argparse
import pickle
import sys
import time
from dataclasses import replace
from pathlib import Path


def main() -> int:
    """The command line (see the module)."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("board")
    ap.add_argument("settings")
    ap.add_argument("--only", help="part of a stage name")
    ap.add_argument("--cache", help="pickle of the result: made when missing, read when there")
    ap.add_argument("--rise", help="other rise times to predict at, comma-separated")
    ap.add_argument("--capture", help="a capture not in the settings")
    ap.add_argument("--scope-bw")
    ap.add_argument("--adc-rate")
    ap.add_argument("--resolution", type=float, help="every model's node budget times this (grid convergence)")
    ap.add_argument("--png", help="folder: each view's plots as PNGs (report/plots.draw_measured, the spectrum)")
    args = ap.parse_args()
    from groundtruth.adapters.file_source import load_board
    from groundtruth.analysis import measured as M
    from groundtruth.components.fields import apply_fields
    from groundtruth.components.values import parse_value
    from groundtruth.config.settings import MeasuredCapture, SettingsFile
    board = load_board(args.board)
    cfg = SettingsFile.load(Path(args.settings)).config
    apply_fields(cfg, board)
    cfg = replace(cfg, nets=[], bridges=[],
                  converters=[c for c in cfg.converters if not args.only or args.only in c.name])
    if args.resolution:
        cfg = replace(cfg, analysis=replace(cfg.analysis, resolution=args.resolution))
    cache = Path(args.cache) if args.cache else None
    if cache is not None and cache.is_file():
        res = pickle.loads(cache.read_bytes())
    else:
        from groundtruth.analysis.simulate import simulate
        t = time.time()
        res = simulate(board, cfg)
        print(f"simulated in {time.time() - t:.0f} s")
        if cache is not None:
            try:
                cache.write_bytes(pickle.dumps(res))
            except (AttributeError, pickle.PicklingError, TypeError) as e:
                print(f"not cached: {e}")
    if args.capture:
        spec = cfg.converters[0]
        entry = MeasuredCapture(args.capture, scope_bw=parse_value(args.scope_bw) if args.scope_bw else None,
                                adc_rate=parse_value(args.adc_rate) if args.adc_rate else None)
        cfg = replace(cfg, converters=[replace(spec, measured=[entry])])
    for cr in res.converters:
        for f, re_, im in cr.pin_transfer:
            print(f"    pins {f:10.4g} Hz: |V/I| {abs(complex(re_, im)) * 1e3:9.4f} mOhm")
        print(f"{cr.net}: loop {cr.loop_nh} nH, pulse {cr.pulse_a:.3g} A, {len(cr.pin_transfer)} solves at the pins"
              + (f" ({cr.pin_transfer[0][0]:.3g} - {cr.pin_transfer[-1][0]:.3g} Hz)" if cr.pin_transfer else ""))
    for v in M.measured_views(res, cfg):
        print("\n".join(M.view_text(v)))
        if args.png:
            from matplotlib.figure import Figure
            from groundtruth.report.plots import draw_measured, draw_measured_spectrum, draw_measured_table
            Path(args.png).mkdir(parents=True, exist_ok=True)
            for what, draw in (("event", draw_measured), ("spectrum", draw_measured_spectrum),
                               ("both", lambda fig, v_: draw_measured(fig, v_, spectrum=True)),
                               ("table", draw_measured_table)):
                fig = Figure(figsize=(9.5, 5.0), dpi=110)
                draw(fig, v)
                out = Path(args.png) / f"{Path(v.file).stem}_{what}.png"
                fig.savefig(out)
                print(f"    {out}")
        for n in v.notes:
            print(f"    note: {n}")
        if args.rise and v.predicted is not None:
            cr = next(c for c in res.converters if c.net == v.net)
            spec = next(c for c in cfg.converters if c.name == v.net)
            for tr in (parse_value(x.strip()) for x in args.rise.split(",")):
                p = M.predict_event(cr.pin_transfer, tr, v.predicted["i_edge"], M._ringing_of(cr, spec),
                                    next(e for e in spec.measured if Path(e.file).name == v.file).scope_bw)
                e = M.read_event(p)
                sw = e["swing"]
                print(f"    at rise {tr * 1e9:g} ns: p-p {e['pp'] * 1e3:.1f} mV, first swing "
                      + (f"{sw['peak'] * 1e3:.1f} mV in {sw['t_meas'] * 1e9:.2f} ns" if sw else "none"))
        fit = (v.predicted or {}).get("fit")
        if fit is not None:
            print(f"    best fit: rise {fit['rise'] * 1e9:.3g} ns, width "
                  f"{'step' if fit['width'] is None else '%.3g ns' % (fit['width'] * 1e9)}, "
                  f"{fit['i_edge'] * 1e3:.0f} mA, {fit['explained'] * 100:.1f} % explained; near: "
                  + ", ".join(f"{k} {lo:.3g}..{hi:.3g}" for k, (lo, hi) in fit["near"].items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
