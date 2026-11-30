"""Issues and Results tabs."""
from __future__ import annotations

import os
import sys
import webbrowser
from pathlib import Path
from typing import Optional

import wx
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.backends.backend_wxagg import FigureCanvasWxAgg, NavigationToolbar2WxAgg
from matplotlib.figure import Figure

from ..report.plots import MARKS, draw_heatmap, draw_section, draw_spectrum
from . import theme
from .background import LatestOnly

# RGB tuples, not wx.Colour: modules are imported in the start-up worker thread (wx objects belong to the GUI thread)
SEV_STATUS = {"error": "error", "warning": "warn", "info": "accent"}     # theme palette entries
ISSUE_COLS = ("#", "Severity", "Check", "Net", "Location", "Layer", "Message")   # the Issues tab's columns


class IssuesPanel(wx.Panel):
    """The Issues tab: the last run's issues, numbered as their markers on the board, coloured by severity (waived
    ones muted). Clicking one shows it (in KiCad, live); the buttons draw the markers and waive an issue. The
    "Show checks" list beside it hides the checks the user does not want to see (the list and the markers drawn),
    a header click sorts by that column; both remembered on this computer (ui.json `issues_hidden`,
    `issues_sort`). Every issue keeps its number, so the rows shown and the markers still match."""

    def __init__(self, parent, on_show, on_draw, on_waive, live: bool = False):
        """on_show(issue): show the clicked issue on the board (live: in KiCad); live adds the KiCad options."""
        super().__init__(parent)
        self.issues = []
        self.rows: list[tuple[int, object]] = []      # (number, issue) of each row shown, in list order
        self.hidden: set[str] = set(theme.prefs().get("issues_hidden") or [])
        self.on_show = on_show
        self.list = wx.ListCtrl(self, style=wx.LC_REPORT | wx.LC_SINGLE_SEL)
        for i, (c, w) in enumerate(zip(ISSUE_COLS, (36, 70, 140, 150, 110, 70, 600))):
            self.list.InsertColumn(i, c, width=self.FromDIP(w))
        # a header click sorts by that column, again the other way (the user: "add sorting when clicking on Check,
        # severity etc."); the rows keep their issue's number, so a row and its marker still match
        sort = theme.prefs().get("issues_sort") or [0, False]
        self.sort_col, self.sort_desc = (int(sort[0]), bool(sort[1])) if len(sort) == 2 else (0, False)
        if not 0 <= self.sort_col < len(ISSUE_COLS):
            self.sort_col, self.sort_desc = 0, False
        self.list.Bind(wx.EVT_LIST_COL_CLICK, lambda e: self.sort_by(e.GetColumn()))
        # the checks to show, ticked on the tab itself (the user: "add a filter where the user can select one or
        # more of the issues to be displayed. Non selected ones should not be listed"; the Checks… dialog before
        # was not found): one entry per check in the list, with its count
        self.check_names: list[str] = []
        self.checks = wx.CheckListBox(self, size=(self.FromDIP(220), -1))
        self.checks.SetToolTip("Tick the checks to list (and to draw with Draw markers on board); the others are "
                               "hidden, not waived. Kept on this computer.")
        self.checks.Bind(wx.EVT_CHECKLISTBOX, lambda e: self.set_hidden(
            {c for k, c in enumerate(self.check_names) if not self.checks.IsChecked(k)} |
            {c for c in self.hidden if c not in self.check_names}))
        every, none = (theme.Button(self, "All"), theme.Button(self, "None"))
        every.SetToolTip("List every check")
        none.SetToolTip("Hide every check (then tick the ones to see)")
        every.Bind(wx.EVT_BUTTON, lambda e: self.set_hidden(self.hidden - set(self.check_names)))
        none.Bind(wx.EVT_BUTTON, lambda e: self.set_hidden(self.hidden | set(self.check_names)))
        side = wx.BoxSizer(wx.VERTICAL)
        side.Add(wx.StaticText(self, label="Show checks"), 0, wx.BOTTOM, 3)
        side.Add(self.checks, 1, wx.EXPAND)
        pick = wx.BoxSizer(wx.HORIZONTAL)
        pick.Add(every, 0, wx.RIGHT, 4)
        pick.Add(none, 0)
        side.Add(pick, 0, wx.TOP, 4)
        self.list.Bind(wx.EVT_LIST_ITEM_SELECTED, self.on_select)
        self.list.Bind(wx.EVT_LIST_ITEM_ACTIVATED, lambda e: self.show_selected())   # double-click, Enter
        btns = wx.BoxSizer(wx.HORIZONTAL)
        b = theme.Button(self, "Draw markers on board")
        b.Bind(wx.EVT_BUTTON, lambda e: on_draw())
        btns.Add(b, 0, wx.RIGHT, 6)
        self.draw_button = b
        b.block("Please run the checks or the simulation first")
        w = theme.Button(self, "Waive selected…")
        w.Bind(wx.EVT_BUTTON, lambda e: self._waive(on_waive))
        btns.Add(w, 0, wx.RIGHT, 6)
        self.shown_label = wx.StaticText(self, label="")
        btns.Add(self.shown_label, 0, wx.RIGHT | wx.ALIGN_CENTER_VERTICAL, 18)
        show = theme.Button(self, "Show in KiCad")
        show.SetToolTip("Show the selected issue in KiCad again (after you moved the view or changed the selection "
                        "there). Clicking an issue shows it too.")
        show.Bind(wx.EVT_BUTTON, lambda e: self.show_selected())
        self.zoom = wx.CheckBox(self, label="Zoom to it")
        self.zoom.SetToolTip("Zoom KiCad's view to the issue's copper when you click it")
        self.nets = wx.CheckBox(self, label="Highlight its net")
        self.nets.SetToolTip("Highlight the issue's net in KiCad (everything else dimmed); ~ in KiCad clears it")
        from .prefs_dialog import remember
        for c, key in ((self.zoom, "issue_zoom"), (self.nets, "issue_highlight")):
            c.SetValue(True)
            remember(c, key)
        for c in (show, self.zoom, self.nets):
            btns.Add(c, 0, wx.RIGHT | wx.ALIGN_CENTER_VERTICAL, 8)
            c.Show(live)
        self.detail = wx.StaticText(self, label=(
            "Click an issue to show it in KiCad: its copper selected, its net highlighted, the view zoomed to it."
            if live else "Click an issue to see what it is about. (Open GroundTruth from KiCad's toolbar to show "
                         "issues on the board.)"))
        s = wx.BoxSizer(wx.VERTICAL)
        s.Add(btns, 0, wx.ALL, 6)
        body = wx.BoxSizer(wx.HORIZONTAL)
        body.Add(side, 0, wx.EXPAND | wx.RIGHT, 6)
        body.Add(self.list, 1, wx.EXPAND)
        s.Add(body, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 6)
        s.Add(self.detail, 0, wx.ALL, 6)
        self.SetSizer(s)
        self._headers()

    def show(self, issues):
        """List these issues (in the order the markers are numbered), the hidden checks left out."""
        self.issues = issues
        self.draw_button.block("" if issues else "no issues to draw: Run checks or Simulate found none")
        self._fill()

    def sort_by(self, col: int):
        """Sort the list by column `col` (a header click); the same column again turns the order round. Kept on
        this computer (ui.json `issues_sort`)."""
        self.sort_desc = not self.sort_desc if col == self.sort_col else False
        self.sort_col = col
        theme.save_prefs(issues_sort=[self.sort_col, self.sort_desc])
        self._headers()
        self._fill()

    def _headers(self):
        """The column titles, the sorted one with ▲ (ascending) or ▼."""
        for k, name in enumerate(ISSUE_COLS):
            item = self.list.GetColumn(k)
            item.SetText(name + ((" ▼" if self.sort_desc else " ▲") if k == self.sort_col else ""))
            self.list.SetColumn(k, item)

    def _sort_key(self, row: tuple[int, object]):
        """A row's place in the sorted column: # by number, Severity by rank (errors first, the first click; waived
        after the others of their severity), Location by x then y, the text columns in natural order (N9 before
        N10). Equal rows keep marker order either way (the sort is stable, also reversed)."""
        from ..core.issues import SEVERITY_RANK
        from .parts_panel import sort_key
        k, i = row
        col = self.sort_col
        if col == 0:
            return k
        if col == 1:
            return -SEVERITY_RANK.get(i.severity, 0), i.waived
        if col == 4:
            return tuple(i.location)
        return sort_key(str((None, None, i.check, i.net, None, i.layer, i.message)[col] or ""))

    def _fill(self):
        """The rows: every issue whose check is not hidden, under its own number (its place in the whole list, as
        its marker on the board is numbered), in the order of the sorted column; the checks' tick list; the count
        of what is shown."""
        rows = [(k, i) for k, i in enumerate(self.issues, 1) if i.check not in self.hidden]
        self.rows = sorted(rows, key=self._sort_key, reverse=self.sort_desc)
        present = self.checks_present()
        labels = [f"{c} ({n})" for c, n in present]
        self.check_names = [c for c, _ in present]
        # the entries are set again only when they changed: a tick is handled inside the list's own event
        if [self.checks.GetString(k) for k in range(self.checks.GetCount())] != labels:
            self.checks.Set(labels)
        for k, c in enumerate(self.check_names):
            if self.checks.IsChecked(k) != (c not in self.hidden):
                self.checks.Check(k, c not in self.hidden)
        self.list.Freeze()
        try:
            self.list.DeleteAllItems()
            pal = theme.palette()
            for n, (k, i) in enumerate(self.rows):
                row = self.list.InsertItem(n, str(k))
                for col, v in enumerate([i.severity + (" (waived)" if i.waived else ""), i.check, i.net,
                                         f"{i.location[0]:.2f}, {i.location[1]:.2f}", i.layer, i.message], 1):
                    self.list.SetItem(row, col, v)
                self.list.SetItemTextColour(row, theme.colour(pal.muted if i.waived else
                                                              getattr(pal, SEV_STATUS.get(i.severity, "text"))))
        finally:
            self.list.Thaw()
        gone = len(self.issues) - len(self.rows)
        self.shown_label.SetLabel(f"{len(self.rows)} of {len(self.issues)} shown ({gone} hidden)" if gone else "")
        self.Layout()

    def checks_present(self) -> list[tuple[str, int]]:
        """(check, how many issues have it) for the checks in the list, in the list's order."""
        counts: dict[str, int] = {}
        for i in self.issues:
            counts[i.check] = counts.get(i.check, 0) + 1
        return list(counts.items())

    def set_hidden(self, hidden):
        """Hide these checks (and show the others), remember the choice on this computer, and list again."""
        self.hidden = set(hidden)
        theme.save_prefs(issues_hidden=sorted(self.hidden))
        self._fill()

    def enable_drawing(self, on: bool):
        """Drawing markers needs KiCad and no job running."""
        self.draw_button.Enable(on)

    def on_select(self, evt):
        """An issue was clicked: its title and fingerprint below the list, and it is shown on the board."""
        i = self.rows[evt.GetIndex()][1]
        self.detail.SetLabel(f"{i.title} — fingerprint {i.fingerprint}")
        self.on_show(i)

    def show_selected(self):
        """Show the selected issue again (Show in KiCad, a double click or Enter)."""
        k = self.list.GetFirstSelected()
        if 0 <= k < len(self.rows):
            self.on_show(self.rows[k][1])

    def _waive(self, on_waive):
        """Ask for a reason and waive the selected issue with it (on_waive stores it in the settings by the
        issue's fingerprint, so it stays waived in later runs)."""
        k = self.list.GetFirstSelected()
        if not 0 <= k < len(self.rows):
            return
        with wx.TextEntryDialog(self, "Reason for accepting this issue:", "Waive issue") as dlg:
            if dlg.ShowModal() == wx.ID_OK and dlg.GetValue().strip():
                on_waive(self.rows[k][1], dlg.GetValue().strip())


CB_SETDROPPEDWIDTH = 0x0160            # Win32: the drop-down list's width, independent of the box's


def _set_items(choice: wx.Choice, items: list[str]):
    """Fill a native list without a redraw per item (inserting costs ~2 ms per item on Windows otherwise); its
    drop-down opens as wide as its longest entry (the user: the Route list's long view names were cut off at the
    box's width, "text is truncated")."""
    choice.Freeze()
    try:
        choice.Set(items)
    finally:
        choice.Thaw()
    _drop_width(choice, items)


def _drop_width(choice: wx.Choice, items: list[str]):
    """Windows: open the drop-down list wide enough for its longest entry (at most the screen's width); the box
    itself keeps its size. Elsewhere nothing (GTK and macOS size their pop-ups to the entries already)."""
    if not items or not sys.platform.startswith("win"):
        return
    try:
        import ctypes
        widest = max(choice.GetTextExtent(s)[0] for s in items) + choice.FromDIP(28)   # + scroll bar, margins
        screen = wx.Display(max(wx.Display.GetFromWindow(choice), 0)).GetClientArea().width
        user32 = ctypes.windll.user32
        user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
        user32.SendMessageW(choice.GetHandle(), CB_SETDROPPEDWIDTH, max(min(widest, screen - 40),
                                                                         choice.GetSize().width), 0)
    except Exception:                   # noqa: BLE001 - only the list's width: never worth failing the tab over
        pass


class RenderVeil(wx.Panel):
    """A small card in the middle of a canvas, "Drawing the map…" over a moving bar, for the time a figure is being
    rendered in the background: a big map takes seconds, and a blank or stale canvas looks like a hang. The bar is
    the system's own marquee (wx.Gauge.Pulse), animated by the OS: no timer and no Python code runs while it
    moves, so it costs the GUI thread nothing beside a busy solver."""

    def __init__(self, canvas: "PrerenderedCanvas"):
        """The veil of `canvas`, hidden; it keeps itself centred on it."""
        # made far off the canvas: a window's border paints the moment it is created, and at the canvas' corner
        # it left that rectangle behind
        super().__init__(canvas, pos=wx.Point(-5000, -5000), style=wx.BORDER_SIMPLE)
        pal = theme.palette()
        self.SetBackgroundColour(theme.colour(pal.card))
        self.text = wx.StaticText(self, label="Drawing…")
        self.text.SetForegroundColour(theme.colour(pal.text))
        self.text.SetFont(self.text.GetFont().Bold())
        self.gauge = wx.Gauge(self, range=100, size=self.FromDIP(wx.Size(220, 8)))
        box = wx.BoxSizer(wx.VERTICAL)
        box.Add(self.text, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.BOTTOM, 8)
        box.Add(self.gauge, 0, wx.EXPAND)
        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(box, 1, wx.EXPAND | wx.ALL, 16)
        self.SetSizer(outer)
        self.Fit()
        canvas.Bind(wx.EVT_SIZE, self._canvas_resized)
        self.Hide()

    def _canvas_resized(self, evt):
        """(the canvas' EVT_SIZE) Stay in the middle; matplotlib's own handler still runs."""
        evt.Skip()
        self.centre()

    def centre(self):
        """In the middle of the canvas."""
        w, h = self.GetParent().GetClientSize()
        sw, sh = self.GetSize()
        self.SetPosition(wx.Point(max((w - sw) // 2, 0), max((h - sh) // 2, 0)))

    def show(self, text: str):
        """Appear (or change the text) with the bar moving."""
        if self.text.GetLabel() != text:
            self.text.SetLabel(text)
            self.Fit()
            self.Layout()
        self.centre()                       # in place before it shows: it would leave its first spot's pixels behind
        if not self.IsShown():
            self.Show()
            self.Raise()
            self.gauge.Pulse()
            self.Refresh()
            self.Update()                   # painted now, label included (a window shown into a busy loop may not be)


class PrerenderedCanvas(FigureCanvasWxAgg):
    """A matplotlib wx canvas that can show a figure rendered in another thread without rendering it again on
    the GUI thread. matplotlib's own redraws (toolbar zoom and pan, resizing) still render here, unless its owner
    set `defer` and `undrawn`: then a paint that finds the canvas not drawn shows the background and asks for a
    background render (a figure's draw was 394 ms on the GUI thread in gui_probe)."""

    defer = None                # callable: True while a figure rendered in the background is on its way
    undrawn = None              # callable: a paint found the canvas not drawn and nothing on its way (ask for it)
    page = None                 # the scrolled window it sits on (the Results tab): the wheel scrolls that
    ASKS = 3                    # undrawn paints answered with a request before matplotlib draws it here after all
    _asks = 0
    _veil = None

    def prepare_veil(self):
        """Make the (hidden) card now. Its windows cost a GIL wait per wx call, ~185 ms in the middle of a Simulate
        (gui_probe), so the owner makes it where nothing runs, when the canvas is built."""
        if self._veil is None:
            self._veil = RenderVeil(self)
            self.Refresh(eraseBackground=False)

    def veil(self, text: Optional[str]):
        """Show the "drawing" card over the canvas with `text` (None: take it away)."""
        if text is None:
            if self._veil is not None and self._veil.IsShown():
                self._veil.Hide()
                self.Refresh(eraseBackground=False)         # the canvas paints over where the card was
        else:
            self.prepare_veil()
            self._veil.show(text)

    def _on_mouse_wheel(self, event):
        """On the Results tab's scrolling page the wheel scrolls the page: the maps fill its first screen, so a
        wheel that zoomed them left no way down to the plots under them. Ctrl + wheel zooms the map under the mouse
        (matplotlib's scroll_event, as the wheel alone does in the enlarged window) and leaves the page where it
        is. matplotlib binds this method by name (backend_wx, 3.11)."""
        if self.page is None:
            super()._on_mouse_wheel(event)
        elif event.ControlDown():
            super()._on_mouse_wheel(event)
            event.Skip(False)               # handled: Windows would pass it on to the page, which would scroll
        else:
            scroll_page(self.page, event)

    def _on_paint(self, event):
        """A paint after a resize renders the figure here, on the GUI thread, and every figure's draw holds
        matplotlib's one class-wide lock (Figure._render_lock): while the background thread rendered a view, the
        window waited for it (0.68 s in test_jobs_run_off_the_gui_thread once the cross-section's canvas came and
        went). With a rendered figure on its way, only the background is painted; it arrives with its pixels."""
        if not self._isDrawn and self.defer is not None:
            if self.defer():
                self._asks = 0
            elif self.undrawn is not None and self._asks < self.ASKS:
                # nothing on its way: ask the owner for a background render (a few times: if it cannot give one,
                # e.g. there is no view yet, the next paint draws the figure here as before)
                self._asks += 1
                wx.CallAfter(self._ask_for_render)
            else:
                super()._on_paint(event)
                return
            dc = wx.PaintDC(self)
            dc.SetBackground(wx.Brush(self.GetBackgroundColour()))
            dc.Clear()
            return
        super()._on_paint(event)

    def _ask_for_render(self):
        """(after a paint) The owner renders the view in the background, if it has one."""
        if self and self.undrawn is not None:
            self.undrawn()

    def show_rendered(self, fig: Figure, agg: FigureCanvasAgg) -> bool:
        """Swap in `fig`, rendered by the offscreen `agg` at this canvas's pixel size, reusing its pixels. Uses
        matplotlib internals (checked with 3.11: _canvas_callbacks, _original_dpi, _lastKey, _isDrawn,
        _create_bitmap); if they change or the size no longer matches, the figure is rendered here instead
        (correct, only slower). True when the pixels were reused."""
        old = self.figure
        fig._original_dpi = old._original_dpi
        fig._canvas_callbacks = old._canvas_callbacks       # keeps the toolbar's mouse connections
        fig.set_canvas(self)
        self.figure = fig
        try:
            if agg.get_width_height(physical=True) != self.get_width_height(physical=True):
                raise ValueError("the canvas was resized meanwhile")
            self.renderer, self._lastKey = agg.renderer, agg._lastKey
            self.bitmap = self._create_bitmap()
            self._isDrawn = True
            self._asks = 0
            self.Refresh(eraseBackground=False)
            self.reused = getattr(self, "reused", 0) + 1
            return True
        except Exception:
            self.draw_idle()
            return False


def views_dir() -> Path:
    """Where "Open 3D view" writes its pages: %LOCALAPPDATA%\\GroundTruth\\views (~/.cache/groundtruth/views
    elsewhere), the user's own folder."""
    if sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "GroundTruth" / "views"
    return Path.home() / ".cache" / "groundtruth" / "views"


VEIL_DELAY_MS = 250         # a render this slow shows the "Drawing…" card over its canvas (RenderVeil)
ZOOM_STEP = 1.25            # one wheel notch zooms in or out this much, about the point under the mouse
FOCUS_MM = 6.0              # the busiest via's tile zooms the maps to a square this wide around it
DENSITY_TILES = ("current density", "RMS current density")   # tiles a click zooms to their hot spot (focus_hot)
SPECTRUM_IN = 2.8           # the spectrum's height on the Results tab's page (full width), inches of its figure
MAPS_MIN_PX = 300           # the maps fill the page's visible height, but never less than this
SCROLL_PX = 40              # the page's scroll unit: one wheel notch (3 lines) scrolls 120 px
ZOOM_HINT = "Ctrl + wheel over a map zooms it, double-click goes back; the wheel scrolls the page"
READOUT_CHARS = 140         # a marker's text in the readout next to the toolbar (the tooltip has all of it)


def scroll_page(page: wx.ScrolledWindow, event: wx.MouseEvent) -> None:
    """Scroll `page` as its own wheel handling would, for a wheel event over one of its children (a canvas, which
    otherwise takes the wheel for itself)."""
    if event.GetWheelAxis() != wx.MOUSE_WHEEL_VERTICAL or not event.GetWheelRotation():
        return
    lines = -event.GetWheelRotation() / (event.GetWheelDelta() or 120) * (event.GetLinesPerAction() or 3)
    page.Scroll(-1, max(page.GetViewStart()[1] + int(round(lines)), 0))


class ZoomToolbar(NavigationToolbar2WxAgg):
    """matplotlib's toolbar whose Home button also undoes the wheel zoom (the zoomed view is a figure rendered
    for it, so matplotlib's own home would only go back to that)."""

    def __init__(self, canvas, on_home=None):
        """The toolbar of `canvas`; on_home() undoes a wheel zoom (True when there was one)."""
        super().__init__(canvas)
        self.on_home = on_home

    def home(self, *args):
        """Home: undo the wheel zoom if there is one, else matplotlib's own home (undo zoom and pan)."""
        if self.on_home is not None and self.on_home():
            return
        super().home(*args)

    def release_zoom(self, event):
        """A zoom rectangle: matplotlib's zoom, then the maps' limits fitted to their boxes (plots.fit_box), so the
        maps keep their size and stay clear of the colour bar."""
        super().release_zoom(event)
        from ..report.plots import fit_box
        fit_box(self.canvas.figure)
        self.canvas.draw_idle()


def zoomed(view: tuple, full: tuple, x: float, y: float, step: float) -> Optional[tuple]:
    """The view (x0, x1, y0, y1) after zooming by `step` (< 1: in) about (x, y), kept inside `full` (shifted,
    never squeezed, so the maps keep their shape); None once it covers all of `full` again."""
    x0, x1, y0, y1 = view
    nx0, nx1 = x - (x - x0) * step, x + (x1 - x) * step
    ny0, ny1 = y - (y - y0) * step, y + (y1 - y) * step
    fx0, fx1, fy0, fy1 = full
    if nx1 - nx0 >= (fx1 - fx0) * 0.999 or ny1 - ny0 >= (fy1 - fy0) * 0.999:
        return None
    dx = max(fx0 - nx0, 0.0) - max(nx1 - fx1, 0.0)
    dy = max(fy0 - ny0, 0.0) - max(ny1 - fy1, 0.0)
    return (nx0 + dx, nx1 + dx, ny0 + dy, ny1 + dy)


class HeatmapWindow(wx.Frame):
    """The heatmap on its own, in a window that can be enlarged or maximised (the tab's maps are small): the
    tab's view (route, layer, arrows) with matplotlib's toolbar (zoom, pan, save). Rendered in the tab's
    background thread like the tab itself; matplotlib's own redraws (zoom, pan, resize) render here.

    With a `layer` it shows that one copper layer alone (a layer button over the tab's maps), opened maximised: the
    user, of the side-by-side maps: "add a button for each heatmap layer that when clicked opens the associated layer
    in a new window and shows it in full size"."""

    def __init__(self, parent, on_closed, layer: Optional[str] = None):
        """A window at least as large as the main one, with the toolbar and a readout above the canvas (maximised
        for one `layer`); on_closed() is called when it closes."""
        top = wx.GetTopLevelParent(parent)
        size = top.GetSize() if top else wx.Size(1200, 800)
        self.layer = layer
        what = f"{layer} heatmap" if layer else "heatmap"
        super().__init__(top, title=f"{top.GetTitle() if top else 'GroundTruth'}: {what}",
                         size=(max(size.width, 1000), max(size.height, 750)))
        theme.set_icon(self)
        if layer:
            self.Maximize()
        self.fig = Figure(figsize=(12, 8))
        self.canvas = PrerenderedCanvas(self, -1, self.fig)
        self.toolbar = ZoomToolbar(self.canvas)
        self.readout = wx.StaticText(self, label="")
        s = wx.BoxSizer(wx.VERTICAL)
        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(self.toolbar, 0, wx.EXPAND)
        row.Add(self.readout, 1, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 12)
        s.Add(row, 0, wx.EXPAND)
        s.Add(self.canvas, 1, wx.EXPAND)
        self.SetSizer(s)
        self.Bind(wx.EVT_CLOSE, lambda e: (on_closed(), e.Skip()))
        self._resized = None
        self.Bind(wx.EVT_SIZE, self._on_size)
        self.on_resized = None

    def _on_size(self, evt):
        """After a resize settles, the tab renders the view again at the new size (in the background)."""
        evt.Skip()
        if self.on_resized is not None:
            if self._resized is not None:
                self._resized.Stop()
            self._resized = wx.CallLater(300, lambda: self and self.on_resized and self.on_resized())


CURVE_KINDS = ("pdn", "bode", "efficiency", "fb_ripple", "converter_sweep", "measured")   # views drawn as curves, not maps (no layers, arrows or board drawing)


# the tooltip of an action that needs a Simulate first, greyed out until there is one (theme.Button.block; the user:
# "disabled until the first simulation. when disabled, add a hoverover text that says Please run the simulation
# first. The same behaviour yields for any other button/feature that needs a sim run beforehand")
NEEDS_SIMULATE = "Please run the simulation first"


class MenuAction:
    """One entry of a DropDown, with the part of theme.Button's interface the window uses: Enable / IsEnabled (a
    job runs, a view without maps), block / blocked (why it can't run yet: shown in the menu and on the drop-down's
    hover), usable, click, GetLabel, SetToolTip / GetToolTipText. Its drop-down follows every change (sync)."""

    def __init__(self, label: str, run, tip: str = ""):
        """An entry `label` that calls run() when chosen; `tip`: what it does (the menu's help string)."""
        self.label, self.run, self.tip = label, run, tip
        self._on, self._why = True, ""
        self.menu: Optional["DropDown"] = None      # set by the DropDown it is in

    def _changed(self):
        """Tell the drop-down (its own look and tooltip follow its entries)."""
        if self.menu:
            self.menu.sync()

    def Enable(self, on: bool = True) -> bool:
        """Enable or grey it out (a job runs, nothing to work on in this view)."""
        self._on = bool(on)
        self._changed()
        return True

    def IsEnabled(self) -> bool:
        """Not greyed out by Enable."""
        return self._on

    def block(self, why: str = ""):
        """Can't run yet, and why (theme.Button.block); "" lifts it."""
        self._why = why
        self._changed()

    def blocked(self) -> str:
        """Why it can't run, or ""."""
        return self._why

    def usable(self) -> bool:
        """Enabled and not blocked: choosing it does something."""
        return self._on and not self._why

    def click(self):
        """Run it, as choosing it in the menu does (not while greyed out)."""
        if self.usable():
            self.run()

    def GetLabel(self) -> str:
        """Its text in the menu."""
        return self.label

    def SetToolTip(self, tip: str):
        """What it does."""
        self.tip = tip

    def GetToolTipText(self) -> str:
        """Why it can't run, else what it does."""
        return self._why or self.tip


class DropDown(theme.Button):
    """A "label ▾" button whose click opens a menu of MenuActions: an entry that can't run is greyed with its
    reason after it. The button itself is greyed out while none of its entries is enabled, and blocked with their
    shared reason while all are blocked for the same one ("Please run the simulation first")."""

    def __init__(self, parent, label: str, actions: list):
        """The button and its entries, in menu order."""
        super().__init__(parent, f"{label} ▾")
        self.actions = actions
        for a in actions:
            a.menu = self
        self.Bind(wx.EVT_BUTTON, lambda e: self.popup())
        self.sync()

    def sync(self):
        """The button's state from its entries'; its tooltip lists them."""
        whys = {a.blocked() for a in self.actions}
        self.block(whys.pop() if len(whys) == 1 else "")
        theme.Button.Enable(self, any(a.IsEnabled() for a in self.actions))
        self.SetToolTip("\n".join(f"{a.label}: {a.GetToolTipText()}" for a in self.actions))

    def popup(self):
        """The menu under the button; the entry chosen runs."""
        menu = wx.Menu()
        ids = {}
        for a in self.actions:
            why = a.blocked() if a.IsEnabled() else ""
            item = menu.Append(wx.ID_ANY, a.label + (f"   ({why})" if why else ""), a.tip)
            item.Enable(a.usable())
            ids[item.GetId()] = a
        menu.Bind(wx.EVT_MENU, lambda e: ids[e.GetId()].click() if e.GetId() in ids else None)
        self.PopupMenu(menu, wx.Point(0, self.GetSize().height))
        menu.Destroy()


class ResultsPanel(wx.Panel):
    """The Results tab: the views of the last run (a signal route, a power stage, its DC paths, a bridge, a thermal
    solve) chosen in the Route list, with the view's KPI tiles and a summary line, and below them on a scrolling
    page the current-density maps, a route's cross-section and the spectrum. Figures are built and rendered in a
    background thread (redraw) and swapped into the canvases when ready, so the window never waits for them."""

    def __init__(self, parent, on_draw_contours, on_draw_arrows=None, on_sharper=None, on_capacity=None,
                 in_steps: bool = False, on_mark=None, on_draw_hot_loop=None, on_thermal=None):
        """in_steps: the plots' page is built later, in two `build_steps` (MainFrame._build_pages runs them one per
        event-loop step: the three matplotlib canvases in one step blocked the window ~110 ms); otherwise here.
        on_mark(kind, what, text, layer): a marker on a map was clicked (plots.mark_ref_at; layer: the map's)."""
        super().__init__(parent)
        self.on_mark = on_mark
        self.board = None
        self.routes = []
        self.issues = []
        self._asked = self._shown = 0          # generations of the requested and the displayed view
        self._renderer = LatestOnly("groundtruth-render",
                                    on_error=lambda e: wx.CallAfter(self._render_failed, e))
        # the page's heights measure text on the GUI thread (plots._width_in): matplotlib's first font lookup there
        # stalled the first view after a Simulate by ~300 ms (gui_probe on refboard); done here instead
        from ..report.plots import warm_text
        self._renderer.submit(warm_text)
        # The row wraps onto a second line in a narrow window (a laptop screen; the Route list grows with the
        # longest view name after a run): a plain row pushed the last buttons out of sight. Each label stays with
        # its list.
        top = wx.WrapSizer(wx.HORIZONTAL, wx.REMOVE_LEADING_SPACES)     # no stretched last item
        route = wx.BoxSizer(wx.HORIZONTAL)
        route.Add(wx.StaticText(self, label="View:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.choice = wx.Choice(self)
        self.choice.SetMinSize((self.FromDIP(220), -1))
        self.choice.Bind(wx.EVT_CHOICE, lambda e: self._route_changed())
        route.Add(self.choice, 0, wx.ALIGN_CENTER_VERTICAL)
        top.Add(route, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT | wx.BOTTOM, 8)
        layer = wx.BoxSizer(wx.HORIZONTAL)
        layer.Add(wx.StaticText(self, label="Layer:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.layer = wx.Choice(self)
        self.layer.Bind(wx.EVT_CHOICE, lambda e: self.redraw())
        layer.Add(self.layer, 0, wx.ALIGN_CENTER_VERTICAL)
        top.Add(layer, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT | wx.BOTTOM, 8)
        self.arrows = wx.CheckBox(self, label="Current arrows")
        self.arrows.SetValue(True)
        self.arrows.SetToolTip("arrows on the map, all the same size: each points the way the current flows, and "
                               "how many there are shows how much flows (they crowd where it concentrates; idle "
                               "copper has none). The colour is the current density.")
        self.arrows.Bind(wx.EVT_CHECKBOX, lambda e: self.redraw())
        top.Add(self.arrows, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT | wx.BOTTOM, 8)
        # the markers over the maps (plots.MARKS), each on its own in the ▾ menu, and a master box: ticked all of
        # them, unticked none, mixed some (a click on a mixed box hides them all, the next shows them all)
        self.marks = self._load_marks()
        marks = wx.BoxSizer(wx.HORIZONTAL)
        self.marks_box = wx.CheckBox(self, label="Markers", style=wx.CHK_3STATE)
        self.marks_box.SetToolTip("everything drawn over the heatmap but the arrows: via and part markers, their "
                                  "shares, switch pins and names, issue rings, the hot spot, the route, part outlines "
                                  "and names. Ticked: all of them, unticked: none (only the heatmap); ▾ picks each "
                                  "one. The exported report shows the same.")
        self.marks_box.Bind(wx.EVT_CHECKBOX, self._on_marks_box)
        marks.Add(self.marks_box, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 2)
        self.marks_button = theme.Button(self, "▾")
        self.marks_button.SetToolTip("which markers the maps show, one by one")
        self.marks_button.Bind(wx.EVT_BUTTON, lambda e: self._marks_menu())
        marks.Add(self.marks_button, 0, wx.ALIGN_CENTER_VERTICAL)
        top.Add(marks, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT | wx.BOTTOM, 8)
        self._sync_marks_box()
        self.log_scale = wx.CheckBox(self, label="Log scale")
        self.log_scale.SetValue(True)
        self.log_scale.SetToolTip("colours over three decades below the peak, so that even weak current spread over "
                                  "a whole plane shows; untick for a linear scale from 0 to the peak, which shows "
                                  "where most of the current flows (temperature views are always linear)")
        self.log_scale.Bind(wx.EVT_CHECKBOX, lambda e: self.redraw())
        top.Add(self.log_scale, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT | wx.BOTTOM, 8)
        self.section_box = wx.CheckBox(self, label="Cross-section")
        self.section_box.SetValue(True)
        self.section_box.SetToolTip("below the maps (scroll down), for a signal route: how much of the return each "
                                    "layer carries along the route (driver on the left) and where it changes layer; "
                                    "untick to leave it out")
        self.section_box.Bind(wx.EVT_CHECKBOX, lambda e: self.redraw())
        from .prefs_dialog import remember
        for c, key in ((self.arrows, "arrows"), (self.log_scale, "log_scale"), (self.section_box, "cross_section")):
            remember(c, key)
        top.Add(self.section_box, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT | wx.BOTTOM, 8)
        from .prefs_dialog import defaults
        p = defaults(theme.prefs())         # the Preferences dialog sets them (set_display)
        self.vias_limit = p["max_vias"]     # via markers on or off, outlines and names: self.marks
        self.terminals = p["terminals"]                 # maps with the parts' terminal current (results/terminals.py)
        self.return_colour = p["return_arrow_colour"]   # the return current's arrows on the maps
        self.config = None                              # the settings: which nets carry the return (set_rules)
        # two drop-down menus instead of six buttons (the user: "make two dropdown menus. one for drawing including
        # contours, arrows and hot loop; and one for sharper map, thermal and current capacity"); each entry is a
        # MenuAction with the buttons' interface (Enable, block, click), so the rest of the window is unchanged
        self.draw_button = MenuAction(
            "Contours", lambda: on_draw_contours(self.current(), self.selected_layer()),
            "a contour map of the selected layer's current density (or a temperature map's isotherms) on the "
            "current-drawing User layer, like a map's height lines with their values")
        self.arrow_button = MenuAction(
            "Arrows", lambda: on_draw_arrows and on_draw_arrows(self.current(), self.arrow_layers()),
            "the current arrows of the selected layer, on the current-drawing User layer (the return current's on "
            "their own layer)")
        self.hotloop_tip = ("every power stage's hot loop of the last Simulate, on the hot-loop drawing layer "
                            "(User.1; settings: drawing.hotloop_layer): an outline around the switches, vias and "
                            "capacitors carrying at least 5 % of the loop current, one line per capacitor through "
                            "the switches with its share, and the loop inductance; replaces the hot loops drawn "
                            "before")
        self.hotloop_button = MenuAction("Hot loop", lambda: on_draw_hot_loop and on_draw_hot_loop(self.routes),
                                         self.hotloop_tip)
        self.draw_menu = DropDown(self, "Draw on board", [self.draw_button, self.arrow_button, self.hotloop_button])
        top.Add(self.draw_menu, 0, wx.RIGHT | wx.BOTTOM, 4)
        # no "Open in window" button any more (the user, 2026-11-01: "remove the open in window button"): each map's
        # own ⤢ button opens that layer in a window (_layer_buttons)
        b6 = theme.Button(self, "Open 3D view")
        b6.SetToolTip("the layers stacked in 3D in your web browser: the current maps, the signal, the vias and parts "
                      "carrying the current between layers, and with plane capacitance the board-wide model's "
                      "displacement current between the planes. Drag to turn it. The page is written to "
                      f"{views_dir()} (it holds this board's maps and names) and overwritten for the same view.")
        b6.Bind(wx.EVT_BUTTON, lambda e: self.open_3d())
        top.Add(b6, 0, wx.RIGHT | wx.BOTTOM, 4)
        self.view3d_button = b6
        self._view3d = LatestOnly("groundtruth-3d")
        # Sharper map, Thermal and Current capacity: solves of their own from the last Simulate's results, adding or
        # replacing views here (Thermal was on the top bar)
        self.sharper_button = MenuAction(
            "Sharper map", lambda: on_sharper and on_sharper(self.choice.GetSelection()),
            "solve the shown view again on a grid with 4x the nodes (about half the cell size), in the background: "
            "about 20 s for a route, up to a minute for a power stage. The numbers above stay as analysed (the "
            "default grid is converged for them); only the map gets sharper.")
        self.thermal_button = MenuAction(
            "Thermal", lambda: on_thermal and on_thermal(),
            "copper and part temperatures of the power stages, DC loads and bridges of the last Simulate (their DC "
            "paths and losses heat the board; settings: thermal); a temperature view here")
        self.capacity_button = MenuAction(
            "Current capacity", lambda: on_capacity and on_capacity(),
            "per power stage of the last Simulate: the load current that brings the hottest copper or part junction "
            "to thermal.capacity_c (default max_c), the other stages at their operating points. A few thermal solves "
            "in the background; one view per stage at its capacity.")
        self.solve_menu = DropDown(self, "Further analysis",
                                   [self.sharper_button, self.thermal_button, self.capacity_button])
        top.Add(self.solve_menu, 0, wx.BOTTOM, 4)
        self.window: Optional[HeatmapWindow] = None
        self.layer_windows: dict[str, HeatmapWindow] = {}     # one copper layer each, opened by its layer button
        self.rules = None                      # the settings' rules: the tiles' colours (set_rules)
        self.tiles = wx.Panel(self)             # KPI tiles (ui/kpi.py), rebuilt per view
        self.tiles.SetSizer(wx.WrapSizer(wx.HORIZONTAL))
        self.tiles.Bind(wx.EVT_SIZE, self._tiles_resized)
        self.metrics = wx.StaticText(self, label="Run the simulation to see the return current.")
        self.stale = ""             # why the views shown are out of date (MainFrame._stale_reason), or ""
        self.metrics.SetName("muted")
        self._top = top
        self._block_run_actions(None)              # no Simulate yet
        self.build_steps = [self._build_maps, self._build_plots]
        while self.build_steps and not in_steps:
            self.build_steps.pop(0)()

    def _build_maps(self):
        """The scrolling page and the maps' canvas with its toolbar (the first build step)."""
        # The plots on a page that scrolls, each as wide as the tab: the maps fill the first screen, the
        # cross-section and the spectrum follow below at heights of their own. The user: "instead of having
        # everything on one screen, make it scrollable and have every graph occupy the entire width of the
        # application". (On one screen the lower plots were too low for readable text on a laptop.) The wheel
        # scrolls the page; Ctrl + wheel zooms a map (PrerenderedCanvas._on_mouse_wheel).
        self.page = wx.ScrolledWindow(self, style=wx.VSCROLL | wx.ALWAYS_SHOW_SB)
        self.page.SetScrollRate(0, SCROLL_PX)
        self.fig = Figure(figsize=(8, 5))
        self.canvas = PrerenderedCanvas(self.page, -1, self.fig)
        self.toolbar = ZoomToolbar(self.canvas, on_home=self.reset_zoom)
        self.toolbar.Reparent(self)                     # made on the canvas's parent: it stays above the page
        self.readout = wx.StaticText(self, label=ZOOM_HINT)    # the value under the mouse
        self.readout.SetName("muted")
        self.canvas.mpl_connect("motion_notify_event", self._hover)
        # Ctrl + wheel zoom (all layers), double-click back to the whole map: rendered again in the background
        self._view: Optional[tuple] = None
        self._connect_zoom(self.canvas)

    def _build_plots(self):
        """The cross-section's and the spectrum's canvases and the tab's layout (the last build step)."""
        top = self._top
        del self._top
        self.fig3 = Figure(figsize=(8, 2.6))           # the cross-section along the route (routes only)
        self.canvas3 = PrerenderedCanvas(self.page, -1, self.fig3)
        self.canvas3.mpl_connect("motion_notify_event", self._hover)
        # a click on a via bar of the cross-section's side view shows that via in KiCad (_press); it was connected
        # for the hover only, so the tooltip offered a click that did nothing
        self.canvas3.mpl_connect("button_press_event", self._press)
        self.fig4 = Figure(figsize=(8, 2.4))           # a route's receivers: the driver's edge there (M1)
        self.canvas4 = PrerenderedCanvas(self.page, -1, self.fig4)
        self.fig2 = Figure(figsize=(8, 2.4))
        self.canvas2 = PrerenderedCanvas(self.page, -1, self.fig2)
        self.canvas2.mpl_connect("motion_notify_event", self._hover)     # the pole-zero map's markers (draw_pz)
        s = wx.BoxSizer(wx.VERTICAL)
        s.Add(top, 0, wx.EXPAND | wx.ALL, 6)
        s.Add(self.tiles, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 4)
        s.Add(self.metrics, 0, wx.LEFT | wx.BOTTOM | wx.TOP, 6)
        tool_row = wx.BoxSizer(wx.HORIZONTAL)
        tool_row.Add(self.toolbar, 0, wx.EXPAND)
        # a button per map shown ("⤢ F.Cu"): that layer alone in a maximised window (open_window; _layer_buttons)
        self.layer_row = wx.BoxSizer(wx.HORIZONTAL)
        self._button_layers: list = []
        tool_row.Add(self.layer_row, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 8)
        tool_row.Add(self.readout, 1, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 12)
        # a Bode view's H(s) to the clipboard, plain text and LaTeX (shown for Bode views only, _fit_page)
        self.copy_tf = theme.Button(self, "Copy H(s)")
        self.copy_tf.SetToolTip("Copies the transfer functions shown above the Bode plot: as plain text with the "
                                "poles' and zeros' values, and as LaTeX")
        self.copy_tf.Bind(wx.EVT_BUTTON, self.on_copy_tf)
        self.copy_tf.Hide()
        tool_row.Add(self.copy_tf, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        s.Add(tool_row, 0, wx.EXPAND)
        s.Add(self.page, 1, wx.EXPAND)
        plots = wx.BoxSizer(wx.VERTICAL)
        for c, h in ((self.canvas, MAPS_MIN_PX), (self.canvas3, 120), (self.canvas4, 120), (self.canvas2, 120)):
            plots.Add(c, 0, wx.EXPAND | wx.BOTTOM, 6)
            c.SetMinSize((self.FromDIP(150), h))        # heights set per view (_fit_page); widths follow the page
            c.defer = self.rendering
            c.undrawn = self._canvas_undrawn
            c.page = self.page
            c.prepare_veil()
        self.page.SetSizer(plots)
        self.canvas3.Hide()                             # until a route's view is shown
        self.canvas4.Hide()                             # until a route with receiver edges is shown
        self.SetSizer(s)
        self._page_size = (0, 0)
        self._resize_pending = False
        self._veil_call = None              # the pending wx.CallLater of _arm_veils
        self.page.Bind(wx.EVT_SIZE, self._page_resized)
        self.Bind(wx.EVT_SIZE, lambda e: (e.Skip(), self.Refresh()))   # drawn buttons repaint after a re-wrap

    def set_rules(self, rules, config=None):
        """The settings' rules, which judge the tiles' figures (ok / warn / error), and the settings themselves (the
        maps' return current: its stages' and loads' ground nets, results.vectors.return_rule)."""
        self.rules, self.config = rules, config

    def on_copy_tf(self, _=None):
        """Copy H(s): the shown Bode view's transfer functions to the clipboard (plots.transfer_clipboard)."""
        from ..report.plots import transfer_clipboard
        text = transfer_clipboard(self._tf_view) if getattr(self, "_tf_view", None) is not None else ""
        if not text:
            self.readout.SetLabel("this view has no transfer function to copy")
            return
        from .widgets import copy_text
        self.readout.SetLabel("H(s) copied: plain text and LaTeX" if copy_text(text) else
                              "the clipboard is busy: try again")

    def _fit_tiles(self) -> bool:
        """The tiles panel as tall as its rows: a WrapSizer reports one row's height until it knows its width, so the
        tiles past the first row were cut off (a signal path's last tiles, on a route with ten of them). True when
        the height changed."""
        width = self.tiles.GetSize().width
        tiles = [t for t in self.tiles.GetChildren() if isinstance(t, theme.Tile)]
        if width <= 0 or not tiles:
            return False
        # the rows the WrapSizer will make: the tiles' widths (with their 3 px borders) laid out at this width
        # (its CalcMin does not take the width into account in wxPython, InformFirstDirection or not)
        rows, used, row_h, h = 1, 0, 0, 0
        for t in tiles:
            w_t, h_t = t.GetBestSize()
            w_t, h_t = w_t + 6, h_t + 6
            if used and used + w_t > width:
                rows += 1
                h += row_h
                used, row_h = 0, 0
            used += w_t
            row_h = max(row_h, h_t)
        h += row_h
        if h != self.tiles.GetMinSize().height:
            self.tiles.SetMinSize((-1, h))
            return True
        return False

    def _tiles_resized(self, event):
        """The window's width changed: the tiles may wrap into more or fewer rows."""
        event.Skip()
        if self._fit_tiles():
            wx.CallAfter(lambda: self and self.Layout())

    def _show_tiles(self, rr):
        """The view's KPI tiles. The tiles already there show the new figures (Tile.update); only missing ones are
        made and extra ones destroyed: making them all again for every view blocked the window 210-360 ms after
        a Simulate on refboard (window creation on the GUI thread, beside the render worker)."""
        from .kpi import kpis
        want = list(kpis(rr, self.rules))
        have = [t for t in self.tiles.GetChildren() if isinstance(t, theme.Tile)]
        self.tiles.Freeze()
        try:
            sizer = self.tiles.GetSizer()
            resized = len(want) != len(have)
            for tile, figures in zip(have, want):
                resized = tile.update(*figures) or resized
            for tile in have[len(want):]:
                sizer.Detach(tile)
                tile.Destroy()
            for figures in want[len(have):]:
                sizer.Add(theme.Tile(self.tiles, *figures), 0, wx.ALL, 3)
            # the busiest via's tile zooms to it (focus_busiest), a current-density tile to its hot spot (focus_hot)
            from ..report.plots import hot_spot
            hot = hot_spot(rr) is not None
            for tile in self.tiles.GetChildren():
                if isinstance(tile, theme.Tile):
                    tile.set_click(self.focus_busiest if tile.title == "busiest via" else
                                   self.focus_hot if hot and tile.title in DENSITY_TILES else None)
            self.tiles.SetToolTip(self._metrics(rr))
            if self._fit_tiles() or resized:
                self.Layout()
        finally:
            self.tiles.Thaw()

    def focus_busiest(self):
        """The "busiest via" tile was clicked: zoom the maps to that via (FOCUS_MM around it; its white ring marks
        it, plots._carriers) and, opened from KiCad, select it there as a click on its marker does (on_mark). The
        user: "how can I see which via is the busiest" (the tile named it only by its coordinates)."""
        from ..report.plots import busiest_via
        rr = self.current()
        v = busiest_via(rr) if rr is not None else None
        if v is None or rr.grid is None:
            return
        self._focus(rr, v["x"], v["y"])
        if self.on_mark is not None:
            rms = " RMS" if getattr(rr, "rms_of", None) is not None else ""
            self.on_mark("via", {**v, "kind": "via"}, f"{v['name']}: {v['current_a']:.3g} A{rms} (the busiest)",
                         self.selected_layer() or "")

    def focus_hot(self):
        """A current-density tile was clicked ("current density", "RMS current density"): zoom the maps to its
        sustained hot spot (FOCUS_MM around it; the cyan × marks it on its layer) and, opened from KiCad, show the
        copper there on that layer, as a click on the map does (on_mark). The user: "I would like the same [as the
        busiest via] for when clicking on RMS current density that it zooms into the area of interest"."""
        from ..report.plots import hot_spot
        rr = self.current()
        h = hot_spot(rr) if rr is not None else None
        if h is None:
            return
        self._focus(rr, h["x"], h["y"])
        if self.on_mark is not None:
            rms = " RMS" if getattr(rr, "rms_of", None) is not None else ""
            self.on_mark("point", {"x": h["x"], "y": h["y"]},
                         f"the highest sustained{rms} current density, {h['a_mm2']:.0f} A/mm² on {h['layer']}",
                         h["layer"])

    def _focus(self, rr, x: float, y: float):
        """Zoom the maps to a FOCUS_MM square around (x, y) mm, kept inside the view's grid."""
        x0, x1, y0, y1 = rr.grid.extent
        half = FOCUS_MM / 2
        cx, cy = min(max(x, x0 + half), x1 - half), min(max(y, y0 + half), y1 - half)
        self._view = (cx - half, cx + half, cy - half, cy + half)
        self.redraw(maps_only=True)

    def tile_text(self) -> str:
        """The tiles' text (title value sub), for tests and the status line."""
        return " · ".join(f"{t.title} {t.value} {t.sub}".strip() for t in self.tiles.GetChildren()
                          if isinstance(t, theme.Tile))

    def _hover(self, event):
        """The value under the mouse (draw_heatmap records each map's grid and values on its figure); over an
        issue's circle or a via's or part's marker, what it is (also as the map's tooltip, in full); over a Bode or
        pole-zero plot's × or ○, which pole or zero it is (draw_bode / draw_pz record them, plots.pz_tip)."""
        text, mark = "", ""
        maps = getattr(event.canvas.figure, "_gt_maps", None) or {}
        hit = maps.get(event.inaxes) if event.inaxes is not None else None
        if event.inaxes is not None and event.xdata is not None:
            from ..report.plots import map_value, mark_at
            mark = mark_at(event.canvas.figure, event.inaxes, event.x, event.y)
            text = mark if len(mark) <= READOUT_CHARS else mark[:READOUT_CHARS - 1] + "…"
            if hit is not None:
                text = text or map_value(hit, event.xdata, event.ydata)
        # a map's marker and a cross-section bar are shown in KiCad by a click (_press); a pole's or zero's
        # tooltip has no such line
        refs = (getattr(event.canvas.figure, "_gt_mark_refs", None) or {}).get(event.inaxes)
        tip = mark + ("\n(click: show it in KiCad)" if mark and (hit is not None or refs) and self.on_mark is not None
                      else "")
        if event.canvas.GetToolTipText() != tip:
            event.canvas.SetToolTip(tip)
        sec = (getattr(event.canvas.figure, "_gt_section", None) or {}).get(event.inaxes) \
            if event.inaxes is not None else None
        if sec is not None and event.xdata is not None:
            from ..report.plots import section_value
            text = section_value(sec, event.xdata)
        target = self.readout
        win = next((w for w in self._windows() if event.canvas is w.canvas), None)
        if win is not None:
            target = win.readout
        elif not text:
            text = ZOOM_HINT                    # nothing under the mouse: how the wheel works on this page
        if target and target.GetLabel() != text:
            target.SetLabel(text)

    def _connect_zoom(self, canvas):
        """Wheel zoom and double-click reset on a canvas showing the maps."""
        canvas.mpl_connect("scroll_event", self._scroll)
        canvas.mpl_connect("button_press_event", self._press)

    def _scroll(self, event):
        """Wheel over a map: zoom about the point under the mouse; the maps are rendered again for that view in
        the background (with arrows laid out for it), so the window never waits for the drawing."""
        hit = (getattr(event.canvas.figure, "_gt_maps", None) or {}).get(event.inaxes)
        if hit is None or event.xdata is None or event.ydata is None:
            return
        full = hit[1].extent
        if self.rendering():                    # notches come faster than renders: build on the view asked for
            start = self._view or full
        else:                                   # what is shown (the toolbar may have panned it)
            ax = event.inaxes
            (x0, x1), (y0, y1) = sorted(ax.get_xlim()), sorted(ax.get_ylim())
            start = (x0, x1, y0, y1)
        step = 1 / ZOOM_STEP if event.button == "up" else ZOOM_STEP
        view = zoomed(start, full, event.xdata, event.ydata, step ** abs(getattr(event, "step", 1) or 1))
        if view != self._view:
            self._view = view
            self.redraw(maps_only=True)

    def _press(self, event):
        """A double click on a map (with no toolbar tool active) shows the whole map again; a single left click on
        a marker (an issue's circle, a via's or part's marker) shows what it marks in KiCad (on_mark)."""
        toolbar = getattr(event.canvas, "toolbar", None)
        if event.inaxes is None or (toolbar is not None and toolbar.mode):
            return
        if event.dblclick:
            if toolbar is not None:
                self.reset_zoom()
            return
        if event.button != 1 or self.on_mark is None:
            return
        from ..report.plots import mark_ref_at
        hit = mark_ref_at(event.canvas.figure, event.inaxes, event.x, event.y)
        maps = getattr(event.canvas.figure, "_gt_maps", None) or {}
        if hit is not None and event.inaxes in maps:
            kind, what, text = hit
            self.on_mark(kind, what, text, maps[event.inaxes][0])     # [0]: the map's layer
        elif hit is not None:
            # the cross-section's side view: a signal via (grey) or a via / part carrying the return (green); any
            # layer (the user: "click on the grey or green vias ... zoom into the pcb and highlight that specific via")
            kind, what, text = hit
            self.on_mark(kind, what, text, "")

    def reset_zoom(self) -> bool:
        """Back to the whole map; True when there was a zoom to undo."""
        if self._view is None:
            return False
        self._view = None
        self.redraw(maps_only=True)
        return True

    def open_window(self, layer: Optional[str] = None):
        """The heatmap in a window of its own (raised if already open); it follows this tab's choices and is
        rendered by the same background thread. With a `layer` (its button over the maps): that layer alone,
        maximised, one window per layer; it keeps its layer when the tab's Layer list changes."""
        win = self.layer_windows.get(layer) if layer else self.window
        if win:
            win.Raise()
            return
        win = HeatmapWindow(self, lambda: self._window_closed(layer), layer=layer)
        if layer:
            self.layer_windows[layer] = win
        else:
            self.window = win
        win.canvas.defer = self.rendering
        win.canvas.undrawn = self._canvas_undrawn
        win.canvas.prepare_veil()
        win.toolbar.on_home = self.reset_zoom
        win.on_resized = self.redraw
        win.canvas.mpl_connect("motion_notify_event", self._hover)
        self._connect_zoom(win.canvas)
        win.Show()
        wx.CallAfter(self.redraw)               # once the window has its size

    def _window_closed(self, layer: Optional[str] = None):
        """An enlarged window closed (the tab's, or one layer's): stop rendering for it."""
        if layer:
            self.layer_windows.pop(layer, None)
        else:
            self.window = None

    def _windows(self) -> list:
        """The enlarged windows open now: the tab's ("Open in window") first, then the layers' ones."""
        return [w for w in [self.window, *self.layer_windows.values()] if w]

    def _layer_buttons(self, rr, layer) -> None:
        """One button per map the tab shows ("⤢ F.Cu"), in the order of the maps; none for a view without maps (curves,
        a bridge's drive). Made again only when the maps' layers change (window creation on the GUI thread)."""
        from ..report.plots import heatmap_layers
        maps = (rr is not None and rr.kind not in CURVE_KINDS and rr.kind != "bridge"
                and getattr(rr, "grid", None) is not None and bool(getattr(rr, "sheet_current", None)))
        layers = heatmap_layers(rr, layer) if maps else []
        if layers == self._button_layers:
            return
        self._button_layers = layers
        self.Freeze()
        try:
            self.layer_row.Clear(delete_windows=True)
            for l in layers:
                b = theme.Button(self, f"⤢ {l}")
                b.SetToolTip(f"{l} alone in a window of its own, maximised: the view, arrows, scale and markers "
                             "chosen here; the wheel zooms (every map together), the toolbar zooms, pans and "
                             "saves it")
                b.Bind(wx.EVT_BUTTON, lambda e, l=l: self.open_window(l))
                self.layer_row.Add(b, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
            self.Layout()
        finally:
            self.Thaw()

    def open_3d(self):
        """Write the selected view's 3D page (report/view3d.py) and open it in the browser, in the background: the
        layer images take a second or two on a big board."""
        from ..report.view3d import has_view
        rr, board = self.current(), self.board
        if rr is None or board is None or not has_view(rr):
            self._status("this view has no current maps for a 3D view")
            return
        scale = "log" if self.log_scale.GetValue() else "linear"
        self.view3d_button.Disable()
        self._status(f"building the 3D view of {rr.net}…")

        def build():                            # worker thread: no wx except CallAfter
            """Write the page and open it in the default browser, then report back on the GUI thread."""
            try:
                from ..report.view3d import write_view3d
                path = write_view3d(board, rr, views_dir(), scale)
                opened = webbrowser.open(path.as_uri())
                wx.CallAfter(self._3d_done, None, path, opened)
            except Exception as e:              # noqa: BLE001 - shown to the user
                wx.CallAfter(self._3d_done, e, None, False)
        self._view3d.submit(build)

    def _3d_done(self, error, path, opened: bool):
        """(GUI thread) The 3D page is written (or failed): say so and enable the button again."""
        if not self:
            return
        from ..report.view3d import has_view
        rr = self.current()
        self.view3d_button.Enable(rr is not None and has_view(rr))
        if error is not None:
            self._status(f"could not build the 3D view: {error}")
        elif opened:
            self._status(f"3D view opened in the browser ({path})")
        else:
            self._status(f"3D view written to {path}: open it in a browser")

    def _status(self, text: str):
        """A message in the main window's status bar."""
        top = wx.GetTopLevelParent(self)
        if hasattr(top, "SetStatusText"):
            top.SetStatusText(text)

    def enable_drawing(self, on: bool):
        """Drawing on the board needs KiCad and no job running."""
        self.draw_button.Enable(on)
        self.arrow_button.Enable(on)
        self.hotloop_button.Enable(on)

    def show(self, board, routes, issues):
        """A run's views (routes: every view the run made) and its issues (circled on the maps); the first view is
        shown."""
        self.board, self.routes, self.issues = board, routes, issues
        # a power stage's (or bridge leg's) main view says what it is beside its DC and Bode views (the user: "should
        # Q41->Q42 have some comment behind it like (EMI results)?"): the hot loop's current and its emission
        _set_items(self.choice, [r.label() if r.kind in ("thermal", "bridge", "pdn", "bode", "efficiency", "fb_ripple", "converter_sweep", "measured")
                                 else f"{r.net}  RMS currents" if getattr(r, "rms_of", None)
                                 else f"{r.net}  DC {r.view_of}" if getattr(r, "view_of", None)
                                 else f"{r.net}  hot loop {r.driver}→{r.receiver} (EMI)" if r.kind == "converter"
                                 else f"{r.net}  {r.driver}→{r.receiver}" for r in routes])
        if routes:
            self.choice.SetSelection(0)
        self._route_changed()

    def _summary(self, rr) -> str:
        """The summary line of view rr, led by a warning while the views are out of date (set_stale)."""
        from ..analysis.sharper import describe
        from .kpi import notes
        text = "   ·   ".join(t for t in (describe(rr), notes(rr)) if t)
        if self.stale:
            text = f"OUT OF DATE ({self.stale} since this Simulate: Simulate again)   ·   " + text
        return text

    def _set_summary(self, text: str):
        """The summary line under the tiles: set as text (an "&" in a note, "Navy mobile & Army", is shown, not
        taken as a mnemonic), and whole in its tooltip, one note per line, since the line is cut at the window's
        edge (a long note, such as the radiated estimate's below 30 MHz, would not be readable otherwise)."""
        import textwrap
        self.metrics.SetLabelText(text)
        # one line per part: the line's leading parts (the stale warning, the view's description) and then each of
        # the view's notes as given (not split at its own semicolons)
        rr = self.current()
        notes = [n for n in (getattr(rr, "notes", None) or []) if n] if rr is not None else []
        joined = "; ".join(notes)
        head = text[:-len(joined)] if notes and text.endswith(joined) else text
        parts = [p for p in head.split("   ·   ") if p.strip()] + (notes if head != text else [])
        tip = "\n".join(textwrap.fill(p.strip(), 110) for p in parts)
        if tip:
            self.metrics.SetToolTip(tip)
        else:
            self.metrics.UnsetToolTip()

    def set_stale(self, why: str):
        """Mark the views as out of date (why: "the board changed", ...) or current (""): the summary line says
        so at once, without drawing the maps again."""
        if why == self.stale:
            return
        self.stale = why
        rr = self.current()
        if rr is not None:
            self._set_summary(self._summary(rr))

    def replace_view(self, k: int, view):
        """Put a recomputed view (a sharper map) in place of view k, and show it if it is the one selected."""
        if 0 <= k < len(self.routes):
            self.routes[k] = view
            if k == self.choice.GetSelection():
                self.redraw()

    def _route_changed(self):
        """Another view was chosen: its layers in the Layer list (by their share of the current), the options it
        allows, the whole map, and draw it."""
        rr = self.current()
        self.choice.SetToolTip(self.choice.GetStringSelection() or "the views of the last run")   # the full name
        share = getattr(rr, "layer_share", None) or {}      # a PDN rail has no maps (its curves instead)
        layers = sorted(share, key=lambda l: -share[l]) if rr else []
        # "main layers": the (at most four) carrying most; "all layers": every copper layer, in stack order
        # (plots.ALL_LAYERS); then each layer by its share
        _set_items(self.layer, ["main layers", "all layers"] + [f"{l} ({share[l] * 100:.0f} %)" for l in layers])
        self._layers = layers
        self.layer.SetSelection(0)
        curves = rr is not None and rr.kind in CURVE_KINDS
        self.log_scale.Enable(rr is not None and not curves and getattr(rr, "heat_scale", "log") != "linear")
        # nothing to draw on the board, sharpen or load with current from curves
        for b in (self.draw_button, self.arrow_button, self.layer, self.sharper_button, self.capacity_button,
                  self.arrows, self.section_box):
            b.Enable(not curves)
        from ..report.view3d import has_view
        self.view3d_button.Enable(rr is not None and has_view(rr))
        self._block_run_actions(rr)
        self._view = None                           # another view: its whole map
        self.redraw()

    def _block_run_actions(self, rr):
        """The actions on a view are blocked until a Simulate made one (rr None: NEEDS_SIMULATE on hover); Draw hot
        loop also until a run has a power stage's hot loop to draw (results.hotloop.can_draw says why not)."""
        why = NEEDS_SIMULATE if rr is None else ""
        for b in (self.draw_button, self.arrow_button, self.view3d_button,
                  self.sharper_button, self.thermal_button, self.capacity_button):
            b.block(why)
        from ..results.hotloop import can_draw
        stages = [r for r in self.routes if r.kind == "converter" and not getattr(r, "view_of", None)]
        reasons = [can_draw(r) for r in stages]
        self.hotloop_button.block(NEEDS_SIMULATE if rr is None else
                                  "" if "" in reasons else
                                  reasons[0] if reasons else
                                  "this run has no power stage (Converters tab): no hot loop to draw")

    def current(self):
        """The view chosen in the Route list (None before a run)."""
        k = self.choice.GetSelection()
        return self.routes[k] if 0 <= k < len(self.routes) else None

    def selected_layer(self):
        """The chosen plane layer, or the one carrying most return current for 'main layers' and 'all layers'."""
        k = self.layer.GetSelection()
        layers = getattr(self, "_layers", [])
        if k > 1:
            return layers[k - 2]
        return layers[0] if layers else None

    def arrow_layers(self):
        """What Draw arrows on board draws: the chosen layer, or for "main layers" / "all layers" every layer the
        maps show (plots.heatmap_layers), drawn together."""
        from ..report.plots import heatmap_layers
        rr = self.current()
        chosen = self._map_layer()
        if rr is None or not getattr(rr, "sheet_current", None) or not hasattr(rr, "main_layers"):
            return self.selected_layer()        # no maps (a Bode view, ...): on_draw_arrows says why
        if chosen is not None and chosen in rr.sheet_current:
            return chosen
        return heatmap_layers(rr, chosen) or self.selected_layer()

    def _map_layer(self):
        """What the maps show: None ('main layers'), plots.ALL_LAYERS ('all layers') or the chosen layer."""
        from ..report.plots import ALL_LAYERS
        k = self.layer.GetSelection()
        layers = getattr(self, "_layers", [])
        return ALL_LAYERS if k == 1 else (layers[k - 2] if k > 1 else None)

    def redraw(self, maps_only: bool = False):
        """Show the selected view. The summary line changes at once; both figures are built and rendered in a
        background thread (~0.4 s for a 4-layer board, which would freeze the window) and swapped in when ready.
        Only the newest request is rendered when several come quickly. maps_only (a wheel zoom): only the maps,
        the tiles and the spectrum stay."""
        rr = self.current()
        if rr is None:
            return
        layer, vectors, board, issues = self._map_layer(), self.arrows.GetValue(), \
            self.board, self.issues
        scale = "log" if self.log_scale.GetValue() else "linear"
        view, max_vias, outlines, names = self._view, self.max_vias(), self.outlines, self.names
        terminals, marks = self.terminals, self.marks_shown()
        from ..results.vectors import return_rule
        returns, return_colour = return_rule(rr, self.config, board), self.return_colour
        if not maps_only:
            self._show_tiles(rr)
            text = self._summary(rr)
            if text != self.metrics.GetLabelText():
                self._set_summary(text)
            self._tf_view = rr if rr.kind == "bode" else None
            if self.copy_tf.IsShown() != (self._tf_view is not None):
                self.copy_tf.Show(self._tf_view is not None)
                self.Layout()
            want = self.section_shown(rr)
            edges = self.edges_shown(rr)
            if want != self.canvas3.IsShown() or edges != self.canvas4.IsShown():
                self._blank_canvases()
                self.canvas3.Show(want)
                self.canvas4.Show(edges)
            self._fit_page(rr, layer, vectors, scale)       # the canvases get their final size before it is read
            self._layer_buttons(rr, layer)

        def heat(fig, layer=layer, alone=False):
            """The maps of this view, with every choice copied above (the render thread must not read the GUI);
            alone: one layer's window, which says so when this view has no map of its layer."""
            if alone and layer not in (getattr(rr, "sheet_current", None) or {}):
                fig.clear()
                ax = fig.add_subplot(111)
                ax.text(0.5, 0.5, f"this view has no current map on {layer}", ha="center", va="center",
                        transform=ax.transAxes)
                ax.set_axis_off()
                return
            if rr.kind == "pdn":              # a rail's PDN: its impedance curves instead of maps
                from ..report.plots import draw_pdn
                draw_pdn(fig, rr)
                return
            if rr.kind == "bode":               # responses (analysis/transfer.py): the Bode plot
                from ..report.plots import draw_bode
                draw_bode(fig, rr)
                return
            if rr.kind == "efficiency":         # a stage's efficiency and losses over load current
                from ..report.plots import draw_efficiency
                draw_efficiency(fig, rr)
                return
            if rr.kind == "fb_ripple":          # the ripple at a controller's FB pin over two periods
                from ..report.plots import draw_fb_ripple
                draw_fb_ripple(fig, rr)
                return
            if rr.kind == "converter_sweep":    # a stage's operating-point sweep: its outputs over V in and I out
                from ..report.plots import draw_converter_sweep
                draw_converter_sweep(fig, rr)
                return
            if rr.kind == "measured":           # a stage's scope capture against the model's event, its spectrum
                from ..report.plots import draw_measured
                draw_measured(fig, rr, spectrum=True)
                return
            # the Preferences' Terminal current: the maps with the parts' terminals' current added (a copy, made
            # here in the render thread); the tiles and issues keep the copper's own
            from ..results.terminals import with_terminals
            draw_heatmap(fig, board, with_terminals(rr) if terminals else rr, issues, layer=layer, vectors=vectors,
                         scale=scale, view=view, max_vias=max_vias, outlines=outlines, names=names, marks=marks,
                         returns=returns, return_colour=return_colour)
        views = [(self.canvas, heat)]
        if not maps_only:
            if self.canvas3.IsShown() and rr.kind == "bode":     # a Bode view's step responses
                from ..report.plots import draw_step
                views.append((self.canvas3, lambda fig: draw_step(fig, rr)))
            elif self.canvas3.IsShown() and rr.kind == "pdn":    # a rail's decaps: their share of the worst IC's current
                from ..report.plots import draw_pdn_decaps
                views.append((self.canvas3, lambda fig: draw_pdn_decaps(fig, rr)))
            elif self.canvas3.IsShown():
                views.append((self.canvas3, lambda fig: draw_section(fig, board, rr)))
            if self.canvas4.IsShown():          # a route's receivers: the driver's real edge there
                from ..report.plots import draw_edges
                views.append((self.canvas4, lambda fig: draw_edges(fig, rr)))
            if rr.kind == "pdn":
                # the load step at each IC when there is one (the step's figures up front), else what holds the
                # rail at each frequency (the decaps' shares under it say more of that)
                from ..report.plots import draw_pdn_holds, draw_pdn_step, pdn_has_step
                views.append((self.canvas2, (lambda fig: draw_pdn_step(fig, rr)) if pdn_has_step(rr)
                              else (lambda fig: draw_pdn_holds(fig, rr))))
            elif rr.kind == "bode":             # and their poles and zeros in the s-plane
                from ..report.plots import draw_pz
                views.append((self.canvas2, lambda fig: draw_pz(fig, rr)))
            elif rr.kind == "efficiency":       # and the loss at its own current by cause
                from ..report.plots import draw_efficiency_breakdown
                views.append((self.canvas2, lambda fig: draw_efficiency_breakdown(fig, rr)))
            elif rr.kind == "fb_ripple":        # and what drives it: the output at the tap, the inductor's ripple
                from ..report.plots import draw_fb_ripple_sources
                views.append((self.canvas2, lambda fig: draw_fb_ripple_sources(fig, rr)))
            elif rr.kind == "converter_sweep":  # and the points as a table
                from ..report.plots import draw_sweep_table
                views.append((self.canvas2, lambda fig: draw_sweep_table(fig, rr)))
            elif rr.kind == "measured":         # and the comparison as text: measured vs modelled, suggestions
                from ..report.plots import draw_measured_table
                views.append((self.canvas2, lambda fig: draw_measured_table(fig, rr)))
            else:
                views.append((self.canvas2, lambda fig: draw_spectrum(fig, rr)))
        if self.window:                         # the enlarged window shows the same view
            views.append((self.window.canvas, heat))
        for l, w in self.layer_windows.items():     # and each layer's window its layer alone
            views.append((w.canvas, lambda fig, l=l: heat(fig, l, alone=True)))
        sizes = [(c.figure.dpi, c.get_width_height(physical=True)) for c, _ in views]
        self._asked += 1
        asked = self._asked
        self._arm_veils()

        pal = theme.palette()                   # plain data: safe to use in the render thread

        def render():                           # worker thread: new figures only, nothing the GUI uses
            """Build each figure at its canvas's pixel size, render it offscreen (Agg), and hand them over."""
            done = []
            for (canvas, build), (dpi, (w, h)) in zip(views, sizes):
                fig = Figure(figsize=(max(w, 1) / dpi, max(h, 1) / dpi), dpi=dpi)
                agg = FigureCanvasAgg(fig)
                build(fig)
                theme.style_figure(fig, pal)
                agg.draw()
                done.append((canvas, fig, agg))
            wx.CallAfter(self._rendered, asked, done)
        self._renderer.submit(render)

    def _canvas_undrawn(self):
        """(a canvas painted undrawn with no render on its way) Render the view in the background if there is one."""
        if self and self.current() is not None and not self.rendering():
            self.redraw()

    def _arm_veils(self):
        """A render was asked for: if it is still not on screen 0.25 s later, a "Drawing…" card with a moving bar
        appears on each canvas that waits for it (a quick render never shows one: no flicker). The card goes in
        `_rendered`. wx.CallLater like HeatmapWindow's resize wait: its callback checks the panel is still alive."""
        if self._veil_call is None or not self._veil_call.IsRunning():
            self._veil_call = wx.CallLater(VEIL_DELAY_MS, self._show_veils)

    def _show_veils(self):
        """(after VEIL_DELAY_MS) The cards, if the view is still being drawn."""
        if not self or not self.rendering():
            return
        for c, text in ((self.canvas, "Drawing the map…"), (self.canvas3, "Drawing the plot…"),
                        (self.canvas4, "Drawing the plot…"), (self.canvas2, "Drawing the plot…")):
            if c.IsShownOnScreen():
                c.veil(text)
        for w in self._windows():
            w.canvas.veil("Drawing the map…")

    def _hide_veils(self):
        """The view is on screen (or could not be drawn): no cards."""
        for c in (self.canvas, self.canvas3, self.canvas4, self.canvas2, *(w.canvas for w in self._windows())):
            c.veil(None)

    def _rendered(self, asked: int, done):
        """(GUI thread) Rendered figures arrived: swap them into their canvases, unless a newer request was made
        meanwhile (the generation counter `asked`), whose figures will follow."""
        if not self or asked < self._asked:     # the panel is gone, or a newer view is on its way
            return
        for canvas, fig, agg in done:
            if canvas:                          # the enlarged window may have been closed meanwhile
                canvas.show_rendered(fig, agg)
        self.fig = done[0][1]
        self.fig2 = next((fig for canvas, fig, _ in done if canvas is self.canvas2), self.fig2)
        self.fig3 = next((fig for canvas, fig, _ in done if canvas is self.canvas3), self.fig3)
        self.fig4 = next((fig for canvas, fig, _ in done if canvas is self.canvas4), self.fig4)
        self.toolbar.update()                   # the zoom history belonged to the previous figure
        for w in self._windows():
            fig = next((fig for canvas, fig, _ in done if canvas is w.canvas), None)
            if fig is not None:
                w.fig = fig
                w.toolbar.update()
        self._shown = asked
        if not self.rendering():
            self._hide_veils()

    def _render_failed(self, e: Exception):
        """A view could not be drawn: say so in the summary line (and stop waiting for it)."""
        if self:
            self._shown = self._asked
            self._hide_veils()
            self._set_summary(f"could not draw this view: {e}")

    def _blank_canvases(self):
        """Before the cross-section appears or goes: the canvases may change size, and matplotlib's resize handler
        renders whatever figure a canvas holds on the GUI thread (the old maps with arrows: 0.75 s in
        test_jobs_run_off_the_gui_thread). They are all rendered again in the background right after, so they
        show nothing until then."""
        for c in (self.canvas, self.canvas3, self.canvas4, self.canvas2):
            c.figure.clear()

    def _px(self, inches: float) -> int:
        """Inches of a figure on these canvases in window pixels (matplotlib's _on_size, the other way round)."""
        dpi = self.canvas.figure.dpi
        if wx.Platform != "__WXMSW__":
            dpi /= self.GetDPIScaleFactor()
        return max(int(round(inches * dpi)), 1)

    def _fit_page(self, rr, layer, vectors: bool, scale: str):
        """The plots' heights on the page: the maps fill what the page shows, or less when they are limited by its
        width (plots.heatmap_height_in: no empty bands above and below them); the cross-section (a route's, when
        ticked) and the spectrum have heights of their own (plots.section_height_in, SPECTRUM_IN); all as wide as
        the page. The page then scrolls over all of them."""
        from ..report.plots import STEP_IN, heatmap_height_in, section_height_in, spectrum_height_in
        w, h = self.page.GetClientSize()
        inch = self._px(1.0)
        if rr.kind in CURVE_KINDS:              # the curves: the page's height, as a map would get at most
            maps = max(h - 6, MAPS_MIN_PX)
            if rr.kind == "bode":             # and room for long H(s) formulas above a Bode plot
                from ..report.plots import bode_height_in
                maps = max(maps, self._px(bode_height_in(rr, w / inch, 0.0)))
        else:
            maps = self._px(heatmap_height_in(rr, w / inch, max(h - 6, MAPS_MIN_PX) / inch, layer, vectors, scale))
        heights = ((self.canvas, max(maps, MAPS_MIN_PX)),
                   # a Bode view's steps and a PDN rail's decap shares are plots of STEP_IN (the cross-section's
                   # height was 0 for a PDN view: the decap plot was laid out with no height, never seen)
                   (self.canvas3, (self._px(STEP_IN) if rr.kind in ("bode", "pdn") else
                                   self._px(section_height_in(self.board, rr, w / inch))) if self.canvas3.IsShown() else 120),
                   (self.canvas4, self._px(STEP_IN) if self.canvas4.IsShown() else 120),
                   (self.canvas2, self._px(spectrum_height_in(rr, SPECTRUM_IN))))
        for c, h in heights:
            if c.GetMinSize().height != h:
                c.SetMinSize((self.FromDIP(150), h))
        # one layout, without the canvases repainting at each step on the way (162 ms after a Simulate)
        self.page.Freeze()
        try:
            self.page.FitInside()
            self.page.Layout()
        finally:
            self.page.Thaw()

    def _page_resized(self, event):
        """The page changed size (the window was resized, or the tiles above it wrapped): the maps follow its
        height and every plot its width, so the view is rendered again in the background, once per burst of size
        events (the renderer keeps only the newest request). Until it arrives the canvases paint only their
        background (rendering() is True: see PrerenderedCanvas.defer), instead of matplotlib rendering the old
        figures at every new size on the GUI thread. No timer: wx's timers do not fire while the GUI tests wait
        with wx.Yield."""
        event.Skip()
        size = tuple(self.page.GetClientSize())
        if size == self._page_size:
            return
        self._page_size = size
        if self.current() is None or self._resize_pending:
            return
        self._resize_pending = True
        self._arm_veils()
        wx.CallAfter(self._after_resize)

    def _after_resize(self):
        """The burst of size events is over: render the view for the new size."""
        if not self:
            return
        self._resize_pending = False
        self.redraw()

    def max_vias(self) -> Optional[int]:
        """How many via markers a map gets at most: 0 without via markers, else Vias shown (None: all)."""
        return self.vias_limit if self.via_markers else 0

    def set_display(self, via_markers: bool, vias_limit: Optional[int], outlines: bool, names: bool = False,
                    terminals: bool = False, return_colour: Optional[str] = None):
        """The Preferences' heatmap settings; the view shown is drawn again with them."""
        self.marks.update(vias=bool(via_markers), outlines=bool(outlines), names=bool(names))
        self.vias_limit, self.terminals = vias_limit, terminals
        self.return_colour = return_colour or self.return_colour
        self._sync_marks_box()
        if self.current() is not None:
            self.redraw()

    # the markers whose switch is also in Preferences keep its ui.json key; the others are "mark_<name>"
    MARK_PREFS = {"vias": "via_markers", "outlines": "outlines", "names": "names"}

    @property
    def via_markers(self) -> bool:
        """The carrying vias' ▲ are drawn (Markers menu, Preferences' Via markers)."""
        return self.marks["vias"]

    @property
    def outlines(self) -> bool:
        """Every part's outline is drawn (Markers menu, Preferences' Part outlines)."""
        return self.marks["outlines"]

    @property
    def names(self) -> bool:
        """Every part's reference is written (Markers menu, Preferences' Part names)."""
        return self.marks["names"]

    def _load_marks(self) -> dict:
        """Each marker on or off as this computer keeps it (ui.json): the Preferences' three with their defaults
        (outlines and names off), every other one on until unticked."""
        from .prefs_dialog import defaults
        saved = theme.prefs()
        p = defaults(saved)
        return {k: p[self.MARK_PREFS[k]] if k in self.MARK_PREFS else saved.get(f"mark_{k}", True) is not False
                for k in MARKS}

    def marks_shown(self) -> set:
        """The markers the maps show now (draw_heatmap's and the report's `marks`)."""
        return {k for k, on in self.marks.items() if on}

    def set_marks(self, **values: bool) -> None:
        """Turn markers on or off (by their MARKS name), keep the choice (ui.json) and draw the view again."""
        self.marks.update({k: bool(v) for k, v in values.items() if k in self.marks})
        theme.save_prefs(**{self.MARK_PREFS.get(k, f"mark_{k}"): self.marks[k] for k in values if k in self.marks})
        self._sync_marks_box()
        if self.current() is not None:
            self.redraw()

    def _sync_marks_box(self) -> None:
        """The master box shows whether all, none or some of the markers are on."""
        n = sum(self.marks.values())
        self.marks_box.Set3StateValue(wx.CHK_CHECKED if n == len(self.marks) else
                                      wx.CHK_UNCHECKED if n == 0 else wx.CHK_UNDETERMINED)

    def _on_marks_box(self, evt) -> None:
        """The master box clicked: every marker on (ticked) or off (unticked)."""
        on = self.marks_box.Get3StateValue() == wx.CHK_CHECKED
        self.set_marks(**{k: on for k in MARKS})

    def _marks_menu(self) -> None:
        """The ▾ menu under its button: Show all, Hide all, then each marker as a check item."""
        menu = wx.Menu()
        picks = {menu.Append(wx.ID_ANY, "Show all").GetId(): True, menu.Append(wx.ID_ANY, "Hide all").GetId(): False}
        menu.AppendSeparator()
        items = {}
        for k, label in MARKS.items():
            item = menu.AppendCheckItem(wx.ID_ANY, label)
            item.Check(self.marks[k])
            items[item.GetId()] = k

        def pick(evt):
            """A menu entry chosen: all on, all off, or that one marker flipped."""
            if evt.GetId() in picks:
                self.set_marks(**{k: picks[evt.GetId()] for k in MARKS})
            elif evt.GetId() in items:
                k = items[evt.GetId()]
                self.set_marks(**{k: not self.marks[k]})
        menu.Bind(wx.EVT_MENU, pick)
        b = self.marks_button
        self.PopupMenu(menu, b.GetPosition() + wx.Point(0, b.GetSize().height))
        menu.Destroy()

    @staticmethod
    def edges_shown(rr) -> bool:
        """A signal route's view with its receivers' answer to the driver's edge (RouteResult.edges)."""
        return rr is not None and rr.kind == "route" and bool(getattr(rr, "edges", None))

    def section_shown(self, rr=None) -> bool:
        """The cross-section is wanted (its box ticked) and the view has one (a signal route)."""
        rr = rr if rr is not None else self.current()
        if rr is not None and rr.kind == "bode":        # a Bode view: its step responses there (plots.draw_step)
            from ..report.plots import has_step
            return has_step(rr)
        if rr is not None and rr.kind == "pdn":         # its decaps' shares of the worst IC's current
            from ..report.plots import pdn_share_port
            return pdn_share_port(rr) is not None
        if rr is not None and rr.kind == "bridge":      # its capacitors' ripple bars (not on the sweep)
            return bool(self.section_box.GetValue() and getattr(rr, "caps", None) and rr.view != "sweep")
        return bool(self.section_box.GetValue() and rr is not None and getattr(rr, "section", None)
                    and rr.kind not in ("converter", "thermal"))

    def rendering(self) -> bool:
        """A requested view is not on screen yet (or the page was resized and the view is about to be rendered
        again for its new size)."""
        return self._shown < self._asked or self._resize_pending

    @staticmethod
    def _metrics(rr) -> str:
        """The view's figures as text (the tiles' tooltip): return layers, main transfer, plane displacement, loop
        inductance, moment and margin for a route; a power stage's or a bridge's own summary."""
        if rr.error:
            return rr.error
        if rr.kind in ("converter", "dcload"):
            return ResultsPanel._converter_metrics(rr)
        if rr.kind == "pdn":
            from ..report.formats import pdn_text
            return "\n".join(pdn_text(rr))
        if rr.kind == "efficiency":
            from ..report.formats import efficiency_text
            return "\n".join(line.strip() for line in efficiency_text(rr) + rr.notes)
        if rr.kind == "fb_ripple":
            from ..report.formats import fb_ripple_text
            return "\n".join(line.strip() for line in fb_ripple_text(rr))
        if rr.kind == "converter_sweep":
            from ..analysis.converter_sweep import sweep_text
            return "\n".join(sweep_text(rr))
        if rr.kind == "measured":
            from ..analysis.measured import view_text
            return "\n".join([line.strip() for line in view_text(rr)] + list(rr.notes))
        if rr.kind == "bode":
            from ..report.formats import response_lines
            return "\n".join(line for r in rr.responses for line in response_lines(r))
        if rr.kind == "bridge":
            from ..report.formats import bridge_text, sweep_text
            return "\n".join(sweep_text(rr) if rr.view == "sweep" else bridge_text(rr))
        parts = ["return on " + ", ".join(f"{l} {s * 100:.0f} %" for l, s in
                                          sorted(rr.layer_share.items(), key=lambda kv: -kv[1]) if s >= 0.05)]
        from ..analysis.simulate import displacement, point_transfers
        from ..report.formats import share
        t = next(iter(point_transfers(rr.transfers)), None)
        if t is not None:
            parts.append(f"main transfer {t['name']} ({share(t['fraction'])}, {t['distance_mm']:.1f} mm away)")
        t = displacement(rr.transfers)
        if t is not None:
            parts.append(f"plane displacement {'–'.join(t['layers'])} {share(t['fraction'])} @ "
                         f"{t.get('f', 0) / 1e6:.4g} MHz")
        if rr.solves:
            parts.append(f"loop L {rr.solves[-1]['L_nH']:.2f} nH")
        if rr.l_ratio:
            parts.append(f"{rr.l_ratio:.2f}× ideal")
        if rr.m_excess_db is not None:
            parts.append(f"moment {rr.m_excess_db:+.1f} dB vs ideal")
        if rr.worst:
            parts.append(f"worst margin {rr.worst['margin_db']:+.1f} dB @ {rr.worst['f'] / 1e6:.4g} MHz")
        return "   ·   ".join(parts) + ("\n" + "; ".join(rr.notes) if rr.notes else "")

    @staticmethod
    def _converter_metrics(c) -> str:
        """A power stage's figures as text: its RMS view, a DC path, or the hot loop with ringing, input
        capacitors and margins."""
        if getattr(c, "rms_of", None):
            from ..report.formats import rms_text
            return "   ·   ".join(rms_text(c.rms_of))
        if getattr(c, "view_of", None):
            p = next(x for x in c.dc if x["name"] == c.view_of)
            via = p["vias"][0] if p["vias"] else None
            if p.get("combined"):            # every stage's DC paths at once (power.combine_dc)
                return "   ·   ".join([f"all power stages together: {p['loads']}", f"{p['current_a']:.3g} A in",
                                       f"copper loss {p['loss_w']:.2f} W",
                                       f"{p['sustained_a_mm2']:.0f} A/mm² sustained (peak {p['peak_a_mm2']:.0f}) on "
                                       f"{p['sustained_layer']}"] +
                                      ([f"{via['name']}: {via['current_a']:.2f} A, {via['a_mm2']:.0f} A/mm²"]
                                       if via else []))
            from ..report.formats import dc_r_drop
            if c.kind == "dcload":           # a DC rail with loads: the drop each load sees
                return "   ·   ".join([f"DC load {p['current_a']:.3g} A from {c.driver}",
                                       f"copper loss {p['loss_w'] * 1e3:.0f} mW",
                                       f"{p['sustained_a_mm2']:.0f} A/mm² sustained (peak {p['peak_a_mm2']:.0f}) on "
                                       f"{p['sustained_layer']}"] +
                                      [f"{r['pin']}: {r['current_a']:.3g} A, drop {r['drop_mv']:.1f} mV" for r in
                                       c.loads])
            return "   ·   ".join([f"DC {p['name']}: {p['current_a']:.3g} A", f"{dc_r_drop(p)}, "
                                   f"{p['loss_w'] * 1e3:.0f} mW",
                                   f"{p['sustained_a_mm2']:.0f} A/mm² sustained (peak {p['peak_a_mm2']:.0f}) on "
                                   f"{p['sustained_layer']}"] +
                                  ([f"{via['name']}: {via['current_a']:.2f} A, {via['a_mm2']:.0f} A/mm²"] if via else []))
        parts = [f"hot loop {c.loop_nh:.2f} nH ({c.loop_mohm:.0f} mΩ) at {c.loop_f / 1e6:g} MHz",
                 f"L·di/dt {c.overshoot_v:.1f} V" + (f" ({c.overshoot_v / c.v_in * 100:.0f} % of {c.v_in:g} V)"
                                                     if c.v_in else "")]
        if c.ringing:
            parts.append(f"rings at {c.ringing['f'] / 1e6:.0f} MHz, Q {c.ringing['q']:.1f}")
        if getattr(c, "input", None):          # output power plus losses (power.input_estimate)
            parts.append(f"input {c.input['i_in_a']:.3g} A, efficiency {c.input['efficiency'] * 100:.1f} %")
        caps = [x for x in c.caps if not x["lisn"]][:3]
        if caps:
            parts.append("caps " + ", ".join(f"{x['name']} {x['share_hf'] * 100:.0f} %" for x in caps))
        if c.conducted_worst:
            parts.append(f"conducted margin {c.conducted_worst['margin_db']:+.1f} dB @ "
                         f"{c.conducted_worst['f'] / 1e6:.4g} MHz")
        if getattr(c, "ce101_worst", None):
            parts.append(f"CE101 margin {c.ce101_worst['margin_db']:+.1f} dB @ {c.ce101_worst['f']:.4g} Hz")
        if c.worst:
            parts.append(f"radiated margin {c.worst['margin_db']:+.1f} dB @ {c.worst['f'] / 1e6:.4g} MHz")
        if getattr(c, "interleave", None):   # its interleave group, the stages together (analysis/interleave.py)
            from ..analysis.interleave import interleave_text
            parts += interleave_text(c.interleave)
        if c.cm:
            parts.append(f"common-mode budget ≤ {c.cm['budget_pf']:.2g} pF switch node to chassis")
        return "   ·   ".join(parts) + ("\n" + "; ".join(c.notes) if c.notes else "")
