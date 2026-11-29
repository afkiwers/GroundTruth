"""Where a signal route's emission comes from: its loop moment split along the route [A135].

The radiating moment of a solved loop is m = ½ Σ r × I·dl over every piece of the closed loop: the trace's segments
(cut to grid cells here), the plane strips' currents, the plane pairs' displacement currents and the vias and parts
(peec.PlaneStack.moment [Jackson 1999, §5.6]). Its parts are placed by identities exact for a closed current:
m_x = −∫ z·J_y and m_y = ∫ z·J_x (a vertical loop's area with its horizontal currents, where they are) and m_z about
each piece's own nearest point on the route (an in-plane detour's legs land where it is); m_z's small remainder is
spread in proportion. Each stretch's share is its part projected on the total, Re(m_k · m*) / |m|², and they add up
to 1. A stretch can have a negative share: its current loops the other way and cancels part of the rest (the
second half of a route that changes to the board's other side, whose loop is turned over). It says where the
radiating loop is, not a law of nature: a return that spreads far from the route is given to its nearest point.

Also here: what a slower edge gains at the worst harmonic (the trapezoid's envelope [Paul 2006, §3.1]).
"""
from __future__ import annotations

import math
from typing import Optional

import numpy as np

BINS = 40                      # stretches along the route
TOP = 3                        # the largest shares named


def moment_pieces(stack, trace: list, sol) -> tuple[np.ndarray, np.ndarray]:
    """Every piece of a solved loop as (midpoints r (N, 3) m, I·dl (N, 3) complex A·m per A): the trace's segments,
    the plane strips (I_x, I_y at their sheets' heights), the displacement currents between plane pairs, and the
    branches (vias, parts). Σ ½ r × I·dl is the solver's own moment (PlaneStack.moment)."""
    d = stack.d
    rs, idl = [], []
    for s in trace:
        a, b = np.asarray(s.a, float), np.asarray(s.b, float)
        # a long segment in pieces of a cell each: whole, a 15 mm track sat in the one stretch of its midpoint
        n = max(int(math.ceil(float(np.linalg.norm(b - a)) / d)), 1)
        for t in range(n):
            pa, pb = a + (b - a) * t / n, a + (b - a) * (t + 1) / n
            rs.append(0.5 * (pa + pb))
            idl.append(s.i * (pb - pa))
    n_layers = sol.I_x.shape[0]
    # a screened plane's lower-face sheets (index ≥ the layers', PlaneStack._faces) are left out: I_x / I_y hold each
    # layer's whole current, both faces added, taken here at the layer's height (the faces are ±t/2 from it: a
    # moment arm off by microns)
    if stack.nxb:
        k, i, j = stack.xa[stack.xa[:, 0] < n_layers].T
        Ix = sol.I_x[k, i, j]
        r = np.stack([(i + 0.5) * d, j * d, stack.zs[k]], axis=1)
        rs.extend(r)
        idl.extend(np.stack([Ix * d, 0 * Ix, 0 * Ix], axis=1))
    if stack.nyb:
        k, i, j = stack.ya[stack.ya[:, 0] < n_layers].T
        Iy = sol.I_y[k, i, j]
        r = np.stack([i * d, (j + 0.5) * d, stack.zs[k]], axis=1)
        rs.extend(r)
        idl.extend(np.stack([0 * Iy, Iy * d, 0 * Iy], axis=1))
    if stack.ncap and len(sol.I_cap):
        cu = stack.cap[:, :4].astype(int)
        za, zb = stack.zs[cu[:, 0]], stack.zs[cu[:, 1]]
        r = np.stack([cu[:, 2] * d, cu[:, 3] * d, 0.5 * (za + zb)], axis=1)
        rs.extend(r)
        idl.extend(np.stack([0 * sol.I_cap, 0 * sol.I_cap, (zb - za) * sol.I_cap], axis=1))
    for b, cur in zip(stack.branches, sol.I_branch):
        pa, pb = stack.pos(b.a), stack.pos(b.b)
        rs.append(0.5 * (pa + pb))
        idl.append(cur * (pb - pa))
    return np.asarray(rs, float).reshape(-1, 3), np.asarray(idl, complex).reshape(-1, 3)


def _polyline(route_xy: list) -> np.ndarray:
    """The route's points in order (mm), its per-layer polylines joined end to end."""
    pts = [p for _, line in route_xy for p in line]
    out = [pts[0]] if pts else []
    for p in pts[1:]:
        if p != out[-1]:
            out.append(p)
    return np.asarray(out, float)


def stations(xy: np.ndarray, poly: np.ndarray) -> np.ndarray:
    """Each point's position along the polyline (mm from its start): the nearest point on any of its segments."""
    a, b = poly[:-1], poly[1:]
    ab = b - a
    seg_len = np.hypot(ab[:, 0], ab[:, 1])
    start = np.concatenate([[0.0], np.cumsum(seg_len)[:-1]])
    best_d = np.full(len(xy), np.inf)
    best_s = np.zeros(len(xy))
    for k in range(len(a)):
        if seg_len[k] == 0:
            continue
        t = np.clip(((xy - a[k]) @ ab[k]) / seg_len[k] ** 2, 0.0, 1.0)
        near = a[k] + t[:, None] * ab[k]
        dist = np.hypot(*(xy - near).T)
        closer = dist < best_d
        best_d[closer] = dist[closer]
        best_s[closer] = start[k] + t[closer] * seg_len[k]
    return best_s


def _points_at(poly: np.ndarray, s: np.ndarray) -> np.ndarray:
    """The polyline's points (mm) at positions s along it."""
    seg = np.hypot(*np.diff(poly, axis=0).T)
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    return np.column_stack([np.interp(s, cum, poly[:, 0]), np.interp(s, cum, poly[:, 1])])


def split_moment(stack, trace: list, sol, origin_mm: tuple, route_xy: list, bins: int = BINS) -> Optional[dict]:
    """The loop moment split into `bins` stretches along the route [A135]: {"edges_mm", "share" (sums to 1),
    "m_abs" (|m| per A), "check" (the pieces' sum against the solver's moment, relative), "local" (the share the
    local loops carry before the remainder is spread)}. origin_mm: the stack's
    grid origin (x0, y0) in board mm, to place the pieces on the board."""
    poly = _polyline(route_xy)
    if len(poly) < 2:
        return None
    r, idl = moment_pieces(stack, trace, sol)
    if not len(r):
        return None
    m_pieces0 = 0.5 * np.cross(r, idl)                     # about the stack's origin: must add up to sol.m
    total0 = m_pieces0.sum(axis=0)
    check = float(np.linalg.norm(total0 - sol.m) / max(np.linalg.norm(sol.m), 1e-30))
    xy_mm = r[:, :2] * 1e3 + np.asarray(origin_mm, float)
    m = m_pieces0.sum(axis=0)
    norm2 = float(np.real(np.vdot(m, m)))
    if norm2 <= 0:
        return None
    s = stations(xy_mm, poly)
    length = float(np.sum(np.hypot(*np.diff(poly, axis=0).T)))
    # Each piece's part of m, by a decomposition that is exact for a closed current and needs no single origin
    # [A135]: m_x = −∫ z·J_y and m_y = ∫ z·J_x (from ½∫(r × J) with ∫ x·J_z = −∫ z·J_x for a closed loop): a
    # vertical loop's area sits with its horizontal currents, a trace at height h over its return giving h·I·dl
    # right there and the vertical pieces nothing (one origin for all put half of an even loop in its end risers:
    # 26 % at each end of a plain trace). m_z = ½∫((x − p_x)·J_y − (y − p_y)·J_x) about each piece's own point p on
    # the route: a detour's two legs land at the same place along it (with one origin they cancelled across
    # stretches, and with r − p for every component the legs, parallel to r − p, carried nothing). Only m_z leaves
    # a remainder, ½ Σ (p_x·I_y − p_y·I_x), small where the return stays near the route; it is spread in proportion.
    p_xy = _points_at(poly, s)
    p = np.column_stack([(p_xy[:, 0] - origin_mm[0]) * 1e-3, (p_xy[:, 1] - origin_mm[1]) * 1e-3])
    z = r[:, 2]
    dm = np.zeros_like(idl)
    dm[:, 0] = -z * idl[:, 1]
    dm[:, 1] = z * idl[:, 0]
    dm[:, 2] = 0.5 * ((r[:, 0] - p[:, 0]) * idl[:, 1] - (r[:, 1] - p[:, 1]) * idl[:, 0])
    edges = np.linspace(0.0, length, bins + 1)
    k = np.clip(np.searchsorted(edges, s, side="right") - 1, 0, bins - 1)
    share = np.zeros(bins)
    proj = np.real(dm @ np.conj(m)) / norm2                # each piece's part projected on the total
    np.add.at(share, k, proj)
    local = float(share.sum())
    if local <= 0.5:                                        # most of it unplaced: no split rather than a guess
        return None
    share = share / local
    return {"edges_mm": edges.tolist(), "share": share.tolist(), "m_abs": float(math.sqrt(norm2)),
            "check": check, "length_mm": length, "local": local}


RUN_OVER = 1.1                 # a stretch (smoothed over 3) over this many times an even share: in a run
RUN_EXCESS = 0.04              # ... named when the run carries this much more than an even spread would


def top_stretches(split: dict, features: list, n: int = TOP) -> list[dict]:
    """The runs of neighbouring stretches that stand out: each over RUN_OVER times an even share, together carrying
    RUN_EXCESS more of the moment than an even spread would (a defect shows as a hump over several stretches: the
    return spreading round it), largest first: [{"s0", "s1", "share", "what"}], what naming a feature within the run
    (features: [(s_mm, text)], a layer change, the driver's or receiver's end) or "the track"."""
    e, sh = np.asarray(split["edges_mm"]), np.asarray(split["share"])
    even = 1.0 / len(sh)
    # the runs on the shares smoothed over 3 stretches (a hump's single stretches dip below the line and broke it)
    smooth = np.convolve(np.pad(sh, 1, mode="edge"), np.ones(3) / 3, mode="valid")
    runs, cur = [], []
    for k, v in enumerate(smooth):
        if v > RUN_OVER * even:
            cur.append(k)
        elif cur:
            runs.append(cur)
            cur = []
    if cur:
        runs.append(cur)
    out = []
    for run in runs:
        total = float(sum(sh[k] for k in run))
        if total - even * len(run) < RUN_EXCESS:
            continue
        s0, s1 = float(e[run[0]]), float(e[run[-1] + 1])
        near = [t for s, t in features if s0 - 1.0 <= s <= s1 + 1.0]
        out.append({"s0": s0, "s1": s1, "share": total, "even": even * len(run),
                    "what": near[0] if near else "the track"})
    return sorted(out, key=lambda o: -o["share"])[:n]


def edge_gain_db(rows: list, t_r: float, factor: float = 2.0) -> Optional[dict]:
    """What an edge `factor` times slower gains [A135]: each harmonic's level scaled by the trapezoid's envelope
    min(1, 1/(π f t_r)) (its second corner 1/(π t_r) [Paul 2006, §3.1]), the new worst margin against the same limit.
    {"factor", "worst_db" (the new worst margin), "gain_db" (its change), "f"}; None without judged rows."""
    judged = [r for r in rows if r.get("margin_db") is not None]
    if not judged or not t_r:
        return None

    def env(f, tr):
        """The trapezoid's envelope above its first corner, relative (1 below the edge's corner)."""
        return min(1.0, 1.0 / (math.pi * f * tr))
    new = [(r["margin_db"] - 20 * math.log10(env(r["f"], factor * t_r) / env(r["f"], t_r)), r["f"]) for r in judged]
    worst_now = min(r["margin_db"] for r in judged)
    worst_new, f = min(new)
    return {"factor": factor, "worst_db": worst_new, "gain_db": worst_new - worst_now, "f": f}
