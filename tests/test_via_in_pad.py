"""A via inside an SMD pad, off its centre, joins the pad on the pad's layer: the route goes on through the via to
an inner layer (a board's SPI paths were "unrouted" with their vias 10-20 µm off the 0402 pads' centres)."""

from types import SimpleNamespace

from groundtruth.analysis.route import copper_graph
from groundtruth.core.board import Pad, Track, Via

LAYERS = ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"]


def _connected(g, a, b) -> bool:
    """True when nodes a and b are joined by the graph's edges."""
    adj: dict[int, list[int]] = {}
    for x, y, _, _ in g.edges:
        adj.setdefault(x, []).append(y)
        adj.setdefault(y, []).append(x)
    seen, todo = {a}, [a]
    while todo:
        n = todo.pop()
        for m in adj.get(n, []):
            if m not in seen:
                seen.add(m)
                todo.append(m)
    return b in seen


def _board(offset: float):
    """A pad on F.Cu, a through via `offset` mm off its centre, a track from the via on In1.Cu."""
    pad = Pad("R1", "2", (10.0, 10.0), 0.0, (0.55, 0.6), "roundrect", ["F.Cu"], "SIG")
    via = Via((10.0 + offset, 10.0 + offset), 0.6, 0.3, list(LAYERS), "SIG")
    track = Track((10.0 + offset, 10.0 + offset), (20.0, 10.0), 0.2, "In1.Cu", "SIG")
    stack = SimpleNamespace(copper=[SimpleNamespace(name=n, z=i * 0.4) for i, n in enumerate(LAYERS)])
    return SimpleNamespace(tracks=[track], vias=[via], footprints=[SimpleNamespace(pads=[pad])], zones=[],
                           stackup=stack), pad


def test_an_off_centre_via_in_a_pad_carries_the_route_to_an_inner_layer():
    for offset in (0.0, 0.01, 0.15):
        board, pad = _board(offset)
        g = copper_graph(board, {"SIG"})
        assert _connected(g, g.node("F.Cu", pad.position), g.node("In1.Cu", (20.0, 10.0))), offset
