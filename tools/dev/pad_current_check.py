"""How the DC current enters the pads on a real board: per power stage's DC path, every pad of the path's nets that
carries current, its copper's current density (mean, peak, how much of the pad conducts) beside the copper just
outside it, and its terminal's share (the part's metal beside the copper, a terminal sheet [A70] [A141]). A pad
under a perfect plate reads dark with a sharp rim: its copper carries next to nothing past the transfer length
(~0.1 mm) [Berger 1972]; under a resistive terminal the copper and the terminal share the lateral current.

    .venv/Scripts/python tools/dev/pad_current_check.py BOARD SETTINGS [--generic on|off|file] [--resolution 1]
        [--only STAGE ...] [--path TEXT] [--json OUT.json]

Reads the board and the settings only (the generic terminal sheet is set on a copy of the settings in memory).
"""
import argparse
import dataclasses
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

RIM_MM = 0.3          # the band round a pad whose copper is "just outside" it
LIVE = 0.1            # a pad cell "conducts" when its density is at least this share of the pad's own peak


def pad_cells(grid, shape, net_mask):
    """The (i, j) cells of `grid` whose node lies inside `shape` (a shapely polygon, board mm) and on the net."""
    from shapely import contains_xy
    ii, jj = np.nonzero(net_mask)
    x, y = grid.xy(ii, jj)
    inside = contains_xy(shape, np.asarray(x, float), np.asarray(y, float))
    return ii[inside], jj[inside]


def pad_rows(board, cmap, grids, terminal, nets) -> list[dict]:
    """Per pad of `nets` on a mapped layer: its copper's density figures, the rim's, and the terminal's share."""
    from groundtruth.geometry.shapes import pad_shape
    rows = []
    for fp in board.footprints:
        for p in fp.pads:
            if p.net not in nets:
                continue
            shape = pad_shape(p)
            if shape is None:
                continue
            for layer in p.layers:
                m, g = cmap.get(layer), grids.get(layer)
                if m is None or g is None or g.label is None:
                    continue
                if p.net not in g.nets:
                    continue
                on_net = g.label == g.nets.index(p.net)
                ii, jj = pad_cells(g, shape, on_net)
                if len(ii) == 0:
                    continue
                j_pad = np.asarray(m)[ii, jj]
                ri, rj = pad_cells(g, shape.buffer(RIM_MM).difference(shape), on_net)
                j_rim = np.asarray(m)[ri, rj] if len(ri) else np.zeros(1)
                if j_pad.max() <= 0 and j_rim.max() <= 0:
                    continue
                t_map = (terminal or {}).get(layer)
                if t_map is not None:
                    # sparse (i, j, Jx, Jy) at the terminal nodes (simulate.terminal_vectors, A/mm²)
                    ti, tj, tx, ty = (np.asarray(v) for v in t_map)
                    full = np.zeros(np.asarray(m).shape)
                    full[ti, tj] = np.hypot(tx, ty)
                    t_pad = full[ii, jj]
                else:
                    t_pad = np.zeros_like(j_pad)
                peak = float(j_pad.max())
                rows.append({"pad": p.pin, "net": p.net, "layer": layer, "cells": int(len(ii)),
                             "mean": float(j_pad.mean()), "peak": peak,
                             "live": float(np.mean(j_pad >= LIVE * peak)) if peak > 0 else 0.0,
                             "rim_mean": float(j_rim.mean()), "rim_peak": float(j_rim.max()),
                             "terminal_mean": float(t_pad.mean()),
                             "copper_share": float(j_pad.mean() / (j_pad.mean() + t_pad.mean()))
                             if j_pad.mean() + t_pad.mean() > 0 else None})
    return rows


def shown_terminals(c, name):
    """The terminals' current of a stage's DC path as its view shows it (power.dc_view: the hot loop's own)."""
    from groundtruth.analysis.power import dc_view
    return getattr(dc_view(c, name), "terminal_vectors", None) or {}


def zoom_png(board, cmap, grids, terminal, pin, path, out_dir, margin=1.5):
    """A PNG of the copper's density (A/mm², linear) round pin `pin` on its layer, the terminal's beside it, the
    pad's outline drawn: what the user sees in the Results map, cropped to the pad."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from groundtruth.geometry.shapes import pad_shape
    pad = board.find_pin(pin)
    if pad is None or pad.layers[0] not in cmap:
        return
    layer = pad.layers[0]
    g, m = grids[layer], np.asarray(cmap[layer])
    x0, y0, x1, y1 = pad_shape(pad).buffer(margin).bounds
    i0, i1 = max(int((x0 - g.x0) / g.d), 0), min(int((x1 - g.x0) / g.d) + 1, m.shape[0])
    j0, j1 = max(int((y0 - g.y0) / g.d), 0), min(int((y1 - g.y0) / g.d) + 1, m.shape[1])
    t = np.zeros(m.shape)
    if terminal and layer in terminal:
        ti, tj, tx, ty = (np.asarray(v) for v in terminal[layer])
        t[ti, tj] = np.hypot(tx, ty)
    ext = (g.x0 + i0 * g.d, g.x0 + (i1 - 1) * g.d, g.y0 + (j1 - 1) * g.d, g.y0 + j0 * g.d)
    fig, axs = plt.subplots(1, 2, figsize=(10, 4.5))
    vmax = max(float(m[i0:i1, j0:j1].max()), 1e-9)
    for ax, data, title in ((axs[0], m, "copper"), (axs[1], t, "terminal sheet")):
        im = ax.imshow(data[i0:i1, j0:j1].T, extent=ext, cmap="inferno", vmin=0, vmax=vmax, interpolation="nearest")
        ox, oy = pad_shape(pad).exterior.xy
        ax.plot(ox, oy, "c-", lw=1)
        ax.set_title(f"{pin} {title}, A/mm²")
        fig.colorbar(im, ax=ax, shrink=0.8)
    fig.suptitle(path)
    safe = "".join(ch if ch.isalnum() else "_" for ch in f"{pin}_{path}")[:80]
    fig.savefig(Path(out_dir) / f"{safe}.png", dpi=90)
    plt.close(fig)


def main() -> int:
    """The command line (see the module)."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("board")
    ap.add_argument("settings")
    ap.add_argument("--generic", choices=("on", "off", "file"), default="file")
    ap.add_argument("--resolution", type=float, default=1.0)
    ap.add_argument("--only", nargs="*", default=None, help="power stages to simulate (default: all enabled)")
    ap.add_argument("--path", default="", help="only the DC paths whose name has this text")
    ap.add_argument("--json", default="")
    ap.add_argument("--png", nargs="*", default=None, help="pins (L1.1 ...) to draw: the copper's and the terminal's "
                                                           "density round each, per path, as PNGs in --png-dir")
    ap.add_argument("--png-dir", default=".")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    from groundtruth.adapters.file_source import load_board
    from groundtruth.analysis.simulate import simulate
    from groundtruth.config.settings import SettingsFile
    board = load_board(Path(args.board))
    cfg = SettingsFile.load(Path(args.settings)).config
    a = dataclasses.replace(cfg.analysis, resolution=args.resolution)
    if args.generic != "file":
        a = dataclasses.replace(a, generic_terminal_sheet=args.generic == "on")
    cfg = dataclasses.replace(cfg, analysis=a)
    res = simulate(board, cfg, nets=args.only)
    out = {"generic": args.generic, "resolution": args.resolution, "notes": list(res.notes), "paths": []}
    for n in res.notes:
        print(f"note: {n}")
    for c in res.converters:
        for path in c.dc or []:
            name = path["name"]
            if args.path and args.path not in name:
                continue
            cmap, grids = c.dc_maps.get(name) or {}, c.dc_grids.get(name) or {}
            nets = set()
            for layer, g in grids.items():
                m = cmap.get(layer)
                if m is not None and g.label is not None:
                    nets |= {g.nets[k] for k in np.unique(g.label[np.asarray(m) > 0]) if k >= 0}
            rows = pad_rows(board, cmap, grids, shown_terminals(c, name), nets)
            cell = next(iter(grids.values())).d if grids else 0.0
            print(f"\n== {c.net} / {name}: {path['current_a']:.4g} A, {path['r_mohm']:.2f} mΩ "
                  f"({path['r_copper_mohm']:.2f} copper, {path['r_joints_mohm']:.3f} joints), "
                  f"sustained {path['sustained_a_mm2']:.2f} A/mm², cell {cell:.3f} mm")
            for jn in path.get("joints") or []:
                print(f"  joint {jn['name']}: {jn['r_mohm']:.3f} mΩ")
            for pt in path.get("parts") or []:
                print(f"  part {pt['name']}: {pt['r_mohm']:.3f} mΩ at {pt['current_a']:.4g} A")
            print(f"  {'pad':8s} {'layer':6s} {'cells':>5s} {'mean':>7s} {'peak':>7s} {'live':>5s} "
                  f"{'rim mean':>8s} {'rim peak':>8s} {'term':>7s} {'Cu share':>8s}")
            for r in sorted(rows, key=lambda r: -r["rim_mean"]):
                share = f"{r['copper_share']:.2f}" if r["copper_share"] is not None else "-"
                print(f"  {r['pad']:8s} {r['layer']:6s} {r['cells']:5d} {r['mean']:7.3f} {r['peak']:7.3f} "
                      f"{r['live']:5.2f} {r['rim_mean']:8.3f} {r['rim_peak']:8.3f} {r['terminal_mean']:7.3f} "
                      f"{share:>8s}")
            for pin in args.png or []:
                zoom_png(board, cmap, grids, shown_terminals(c, name), pin, name, args.png_dir)
            out["paths"].append({"stage": c.net, "path": name, "current_a": path["current_a"],
                                 "r_mohm": path["r_mohm"], "r_copper_mohm": path["r_copper_mohm"],
                                 "joints": path.get("joints"), "parts": path.get("parts"),
                                 "cell_mm": cell, "pads": rows})
    if args.json:
        Path(args.json).write_text(json.dumps(out, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
