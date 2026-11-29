"""Where a signal route's emission comes from: its loop moment split along the route [A135].

The radiating moment of a solved loop is m = ½ Σ r × I·dl over every piece of the closed loop: the trace's segments,
the plane strips' currents, the plane pairs' displacement currents and the vias and parts (peec.PlaneStack.moment
[Jackson 1999, §5.6]). For a straight piece from a to b, ½ a × b = ½ r_mid × (b − a), so each piece contributes
½ (r_mid − r0) × I·dl about an origin r0. The pieces' sum does not depend on r0 (the loop is closed); a part of it
does, so the split takes r0 at the route's centroid and gives each stretch of the route the pieces nearest to it,
each stretch's share being its moment projected on the total, Re(m_k · m*) / |m|², which add up to 1. A stretch can
have a negative share (its current partly cancels the rest). It says where the radiating loop is, not a law of
nature: a return current that spreads far from the route is given to the route's nearest point.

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
        rs.append(0.5 * (a + b))
        idl.append(s.i * (b - a))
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
    # each piece about its own nearest point p on the route (at the board's surface, z = 0): the local loop there.
    # With one origin for all, half of an even loop's moment sat in its end risers (½ ∮ r × dl splits a closed
    # loop's area between its two directions about any one point), so a plain trace read 26 % at each end. The
    # local parts add up to the moment less Σ ½ p × I·dl (the remainder, half of an even loop's), which is spread
    # in proportion to them [A135].
    p_xy = _points_at(poly, s)
    p = np.column_stack([(p_xy[:, 0] - origin_mm[0]) * 1e-3, (p_xy[:, 1] - origin_mm[1]) * 1e-3, np.zeros(len(s))])
    dm = 0.5 * np.cross(r - p, idl)
    edges = np.linspace(0.0, length, bins + 1)
    k = np.clip(np.searchsorted(edges, s, side="right") - 1, 0, bins - 1)
    share = np.zeros(bins)
    proj = np.real(dm @ np.conj(m)) / norm2                # each piece's local moment projected on the total
    np.add.at(share, k, proj)
    local = float(share.sum())
    if local <= 0.05:                                       # no local loop to speak of: no split
        return None
    share = share / local
    return {"edges_mm": edges.tolist(), "share": share.tolist(), "m_abs": float(math.sqrt(norm2)),
            "check": check, "length_mm": length, "local": local}


def top_stretches(split: dict, features: list, n: int = TOP) -> list[dict]:
    """The stretches whose shares stand out (over twice an even share), largest first, neighbouring ones merged:
    [{"s0", "s1", "share", "what"}], what naming
    a feature within the stretch (features: [(s_mm, text)], e.g. a layer change) or "the track"."""
    e, sh = np.asarray(split["edges_mm"]), np.asarray(split["share"])
    order = np.argsort(-sh)
    out: list[dict] = []
    stand_out = 2.0 / len(sh)                          # twice an even share: an even loop names nothing
    for k in order:
        if sh[k] <= stand_out or len(out) >= n:
            break
        s0, s1 = float(e[k]), float(e[k + 1])
        prev = next((o for o in out if abs(o["s1"] - s0) < 1e-9 or abs(o["s0"] - s1) < 1e-9), None)
        if prev is not None:                               # merge with a neighbour already named
            prev["s0"], prev["s1"] = min(prev["s0"], s0), max(prev["s1"], s1)
            prev["share"] += float(sh[k])
            continue
        out.append({"s0": s0, "s1": s1, "share": float(sh[k])})
    for o in out:
        near = [t for s, t in features if o["s0"] - 1.0 <= s <= o["s1"] + 1.0]
        o["what"] = near[0] if near else "the track"
    return sorted(out, key=lambda o: -o["share"])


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
