#!/usr/bin/env python3
"""Task Monitor: a dark, Task Manager-style GUI over btop-style system data."""
import getpass
import json
import math
import os
import signal
import subprocess
import sys
from collections import deque

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from apps import AppDirectory  # noqa: E402
from sampler import Sampler  # noqa: E402

HIST = 60
APP_ID = "io.github.Kim2091.taskmon"


class Settings:
    """Small JSON settings file in $XDG_CONFIG_HOME/taskmon/."""

    def __init__(self):
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
        self.path = os.path.join(base, "taskmon", "settings.json")
        try:
            with open(self.path) as f:
                self.data = json.load(f)
        except (OSError, ValueError):
            self.data = {}

    def get(self, key, default):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path, "w") as f:
                json.dump(self.data, f, indent=2)
        except OSError:
            pass


settings = Settings()

C_CPU = (0.20, 0.62, 0.96)
C_MEM = (0.74, 0.40, 0.96)
C_DISK = (0.45, 0.80, 0.22)
C_NET = (0.96, 0.58, 0.18)
C_GPU = (0.18, 0.80, 0.78)
C_SENS = (0.96, 0.38, 0.36)


# ---------------------------------------------------------------- formatting

def fmt_bytes(n, digits=1):
    if n is None:
        return "—"
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.{digits}f} {unit}"
        n /= 1024


def fmt_rate(n):
    return "—" if n is None else fmt_bytes(n) + "/s"


def fmt_bits(bps_bytes):
    bits = (bps_bytes or 0) * 8
    for unit in ("bps", "Kbps", "Mbps", "Gbps"):
        if bits < 1000 or unit == "Gbps":
            return f"{bits:.0f} {unit}" if (unit == "bps" or bits >= 100) else f"{bits:.1f} {unit}"
        bits /= 1000


def fmt_temp(t):
    return "—" if t is None else f"{t:.0f} °C"


def fmt_ghz(mhz):
    return "—" if not mhz else f"{mhz / 1000:.2f} GHz"


def fmt_uptime(s):
    s = int(s)
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    return f"{d}:{h:02}:{m:02}:{s:02}"


def fmt_num(v, unit="", digits=0):
    return "—" if v is None else f"{v:.{digits}f}{unit}"


def nice_ceil(v):
    if v <= 0:
        return 1
    exp = 10 ** math.floor(math.log10(v))
    for m in (1, 2, 5, 10):
        if v <= m * exp:
            return m * exp
    return 10 * exp


# ---------------------------------------------------------------- drawing

class Graph(Gtk.DrawingArea):
    """Scrolling history graph in the style of Task Manager."""

    def __init__(self, color, maxval=100.0, mini=False, floor=1.0):
        super().__init__()
        self.color = color
        self.maxval = maxval
        self.mini = mini
        self.floor = floor
        self.series = []
        self.tick = 0
        self.text = None
        self.show_text = True
        self.hover = False
        self.set_hexpand(True)
        self.set_draw_func(self._draw)

    def add(self, style="line", color=None):
        self.series.append((deque(maxlen=HIST), style, color))
        return self

    def push(self, *vals):
        for (d, _s, _c), v in zip(self.series, vals):
            d.append(float(v or 0))
        self.tick += 1
        self.queue_draw()

    def top(self):
        if self.maxval is not None:
            return self.maxval
        m = max((max(d, default=0) for d, _s, _c in self.series), default=0)
        return nice_ceil(max(m, self.floor))

    def _draw(self, _area, cr, w, h):
        r, g, b = self.color
        cr.set_source_rgb(0.071, 0.075, 0.086)
        cr.paint()
        cr.set_line_width(1)
        cr.set_source_rgba(r, g, b, 0.13)
        rows = 4 if self.mini else 10
        for i in range(1, rows):
            y = int(h * i / rows) + 0.5
            cr.move_to(0, y)
            cr.line_to(w, y)
        step = w / (HIST - 1)
        if not self.mini:
            for j in range(HIST):
                if (j + self.tick) % 5 == 0:
                    x = int(j * step) + 0.5
                    cr.move_to(x, 0)
                    cr.line_to(x, h)
        cr.stroke()

        top = self.top() or 1
        for d, style, col in self.series:
            if len(d) < 2:
                continue
            r, g, b = col or self.color
            off = HIST - len(d)  # fill in from the right edge
            pts = [((off + i) * step, h - min(v / top, 1.0) * (h - 1))
                   for i, v in enumerate(d)]
            x0 = pts[0][0]

            def path():
                cr.move_to(*pts[0])
                for p in pts[1:]:
                    cr.line_to(*p)

            if style in ("line", "shade"):
                path()
                cr.line_to(w, h)
                cr.line_to(x0, h)
                cr.close_path()
                cr.set_source_rgba(r, g, b, 0.20 if style == "line" else 0.28)
                cr.fill()
            path()
            if style == "dash":
                cr.set_dash([5, 3])
            cr.set_source_rgba(r, g, b, 0.55 if style == "shade" else 1.0)
            cr.set_line_width(1 if (self.mini or style == "shade") else 1.6)
            cr.stroke()
            cr.set_dash([])

        cr.set_line_width(1)
        cr.set_source_rgba(*self.color, 0.85)
        cr.rectangle(0.5, 0.5, w - 1, h - 1)
        cr.stroke()

        if self.text and (self.show_text or self.hover):
            cr.select_font_face("Sans")
            cr.set_font_size(10.5)
            y = 14
            for i, line in enumerate(self.text.split("\n")):
                cr.set_source_rgba(1, 1, 1, 0.92 if i == 0 else 0.70)
                cr.move_to(5, y)
                cr.show_text(line)
                y += 13


class CompositionBar(Gtk.DrawingArea):
    """Horizontal stacked bar (memory composition)."""

    def __init__(self, color):
        super().__init__()
        self.color = color
        self.segments = []  # (fraction, alpha)
        self.set_size_request(-1, 34)
        self.set_hexpand(True)
        self.set_draw_func(self._draw)

    def set(self, segments):
        self.segments = segments
        self.queue_draw()

    def _draw(self, _a, cr, w, h):
        r, g, b = self.color
        cr.set_source_rgb(0.071, 0.075, 0.086)
        cr.paint()
        x = 0.0
        for frac, alpha in self.segments:
            sw = frac * w
            if alpha > 0:
                cr.set_source_rgba(r, g, b, alpha)
                cr.rectangle(x, 0, sw, h)
                cr.fill()
            x += sw
            cr.set_source_rgba(r, g, b, 0.9)
            cr.move_to(int(x) + 0.5, 0)
            cr.line_to(int(x) + 0.5, h)
            cr.stroke()
        cr.set_source_rgba(r, g, b, 0.9)
        cr.rectangle(0.5, 0.5, w - 1, h - 1)
        cr.stroke()


class TempBar(Gtk.DrawingArea):
    def __init__(self):
        super().__init__()
        self.frac = 0.0
        self.set_size_request(160, 10)
        self.set_valign(Gtk.Align.CENTER)
        self.set_draw_func(self._draw)

    def set(self, frac):
        self.frac = max(0.0, min(1.0, frac))
        self.queue_draw()

    def _draw(self, _a, cr, w, h):
        cr.set_source_rgba(1, 1, 1, 0.08)
        cr.rectangle(0, 0, w, h)
        cr.fill()
        f = self.frac
        if f < 0.6:
            col = (0.35, 0.80, 0.35)
        elif f < 0.8:
            col = (0.98, 0.72, 0.20)
        else:
            col = (0.96, 0.32, 0.30)
        cr.set_source_rgb(*col)
        cr.rectangle(0, 0, w * f, h)
        cr.fill()


def label(text="", css=(), xalign=0.0, **kw):
    lab = Gtk.Label(label=text, xalign=xalign, **kw)
    for c in css:
        lab.add_css_class(c)
    return lab


# ---------------------------------------------------------------- performance pages

class Page(Gtk.ScrolledWindow):
    def __init__(self, title, device=""):
        super().__init__()
        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4,
                           margin_top=18, margin_bottom=18, margin_start=24, margin_end=24)
        self.set_child(self.box)
        hdr = Gtk.Box(spacing=12, margin_bottom=8)
        self.title = label(title, ["page-title"], hexpand=True)
        self.device = label(device, ["page-device"], xalign=1.0,
                            ellipsize=Pango.EllipsizeMode.END)
        self.device.set_valign(Gtk.Align.END)
        hdr.append(self.title)
        hdr.append(self.device)
        self.box.append(hdr)
        self.header = hdr
        self._graphs = []
        self._bigs = 0
        self._kvs = 0
        self.big_grid = None

    def graph_block(self, caption, graph, height, fmt=None, footer=True, append=True):
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, margin_bottom=8)
        top = Gtk.Box()
        top.append(label(caption, ["caption"], hexpand=True))
        maxlab = label("", ["caption"], xalign=1.0)
        top.append(maxlab)
        v.append(top)
        graph.set_size_request(-1, height)
        v.append(graph)
        if footer:
            bot = Gtk.Box()
            bot.append(label(f"{HIST} seconds", ["caption"], hexpand=True))
            bot.append(label("0", ["caption"], xalign=1.0))
            v.append(bot)
        graph._maxlabel = maxlab
        graph._fmt = fmt or (lambda t: f"{t:.0f}%")
        self._graphs.append(graph)
        if append:
            self.box.append(v)
        return v

    def refresh_scales(self):
        for g in self._graphs:
            g._maxlabel.set_text(g._fmt(g.top()))

    def stats_area(self, cols=3):
        h = Gtk.Box(spacing=48, margin_top=10)
        self.big_grid = Gtk.Grid(column_spacing=32, row_spacing=12)
        self.big_grid.set_valign(Gtk.Align.START)
        self.kv_grid = Gtk.Grid(column_spacing=18, row_spacing=4)
        self.kv_grid.set_valign(Gtk.Align.START)
        h.append(self.big_grid)
        h.append(self.kv_grid)
        self.box.append(h)
        self._cols = cols

    def big(self, caption):
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        v.append(label(caption, ["caption"]))
        val = label("—", ["big-value", "num"])
        v.append(val)
        self.big_grid.attach(v, self._bigs % self._cols, self._bigs // self._cols, 1, 1)
        self._bigs += 1
        return val

    def kv(self, key):
        k = label(key, ["kv-key"])
        k.set_valign(Gtk.Align.START)
        v = label("—", ["num"])
        self.kv_grid.attach(k, 0, self._kvs, 1, 1)
        self.kv_grid.attach(v, 1, self._kvs, 1, 1)
        self._kvs += 1
        return v

    def kv_section(self, title):
        lab = label(title, ["kv-section"])
        self.kv_grid.attach(lab, 0, self._kvs, 2, 1)
        self._kvs += 1


class CpuPage(Page):
    def __init__(self, st):
        super().__init__("CPU", st["model"])
        n = st["threads"]
        self.toggle = Gtk.ToggleButton(label="Show logical processors")
        self.toggle.add_css_class("flat")
        self.labels_btn = Gtk.ToggleButton(label="Labels",
                                           active=settings.get("core_labels", True))
        self.labels_btn.add_css_class("flat")
        self.labels_btn.set_tooltip_text("Show each processor's number, usage and clock. "
                                         "When hidden, hover a graph to see them.")
        row = Gtk.Box(margin_bottom=4, spacing=6)
        row.append(label("", hexpand=True))
        row.append(self.labels_btn)
        row.append(self.toggle)
        self.box.append(row)

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.overall = Graph(C_CPU).add("line").add("shade")
        self.stack.add_named(self.graph_block(
            "% Utilization  ·  shaded area is kernel time", self.overall, 300, append=False),
            "overall")
        cols = 8 if n > 16 else (4 if n > 4 else max(n, 1))
        grid = Gtk.Grid(row_spacing=4, column_spacing=4, row_homogeneous=True,
                        column_homogeneous=True)
        self.cores = []
        for i in range(n):
            g = Graph(C_CPU, mini=True).add("line")
            g.set_size_request(-1, 66)
            g.show_text = self.labels_btn.get_active()
            motion = Gtk.EventControllerMotion()
            motion.connect("enter", lambda *_a, g=g: (setattr(g, "hover", True), g.queue_draw()))
            motion.connect("leave", lambda *_a, g=g: (setattr(g, "hover", False), g.queue_draw()))
            g.add_controller(motion)
            grid.attach(g, i % cols, i // cols, 1, 1)
            self.cores.append(g)
        wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, margin_bottom=8)
        wrap.append(label("% Utilization and clock per logical processor", ["caption"]))
        wrap.append(grid)
        self.stack.add_named(wrap, "cores")
        self.box.append(self.stack)
        def toggled(b):
            on = b.get_active()
            self.stack.set_visible_child_name("cores" if on else "overall")
            b.set_label("Show overall utilization" if on else "Show logical processors")
            self.labels_btn.set_visible(on)
            settings.set("logical_processors", on)
        self.toggle.connect("toggled", toggled)

        def labels_toggled(b):
            for g in self.cores:
                g.show_text = b.get_active()
                g.queue_draw()
            settings.set("core_labels", b.get_active())
        self.labels_btn.connect("toggled", labels_toggled)
        self.toggle.set_active(settings.get("logical_processors", False))
        toggled(self.toggle)

        self.stats_area()
        self.b_util = self.big("Utilization")
        self.b_speed = self.big("Speed")
        self.b_temp = self.big("Temperature")
        self.b_procs = self.big("Processes")
        self.b_threads = self.big("Threads")
        self.b_up = self.big("Up time")
        self.b_load = self.big("Load average (1 · 5 · 15 min)")
        self.b_ctx = self.big("Context switches / s")
        self.b_irq = self.big("Interrupts / s")

        caches = st["caches"]
        for key, val in (("Max speed", fmt_ghz(st["max_mhz"])),
                         ("Min speed", fmt_ghz(st["min_mhz"])),
                         ("Sockets", str(st["sockets"])),
                         ("Cores", str(st["cores"])),
                         ("Logical processors", str(n)),
                         ("L1 cache", fmt_bytes(caches.get("1"), 0)),
                         ("L2 cache", fmt_bytes(caches.get("2"), 0)),
                         ("L3 cache", fmt_bytes(caches.get("3"), 0))):
            self.kv(key).set_text(val)
        self.kv_section("Time breakdown")
        self.k_times = {k: self.kv(lbl) for k, lbl in (
            ("user", "User"), ("nice", "Nice"), ("system", "System"),
            ("iowait", "I/O wait"), ("irq", "Hardware IRQ"),
            ("softirq", "Software IRQ"), ("steal", "Steal"), ("idle", "Idle"))}
        self.k_ccd = {}

    def update(self, d):
        c = d["cpu"]
        self.overall.push(c["total"], c["kernel"])
        freqs = c["freq_per"]
        for i, (g, pct) in enumerate(zip(self.cores, c["per"])):
            g.push(pct)
            f = freqs[i] if i < len(freqs) else None
            g.text = f"CPU {i}\n{pct:.0f}%  {fmt_ghz(f)}"
        self.b_util.set_text(f"{c['total']:.0f}%")
        self.b_speed.set_text(fmt_ghz(c["freq"]))
        self.b_temp.set_text(fmt_temp(c["temp"]))
        self.b_procs.set_text(str(c["procs"]))
        self.b_threads.set_text(str(c["threads"]))
        self.b_up.set_text(fmt_uptime(c["uptime"]))
        self.b_load.set_text("  ".join(f"{x:.2f}" for x in c["load"]))
        self.b_ctx.set_text(f"{c['ctx_rate']:,.0f}")
        self.b_irq.set_text(f"{c['irq_rate']:,.0f}")
        for k, lab in self.k_times.items():
            lab.set_text(f"{c['times'].get(k, 0):.1f}%")
        for name, t in sorted(c["ccd_temps"].items()):
            if name not in self.k_ccd:
                if not self.k_ccd:
                    self.kv_section("Die temperatures")
                self.k_ccd[name] = self.kv(name.replace("Tccd", "CCD "))
            self.k_ccd[name].set_text(fmt_temp(t))
        self.refresh_scales()


class MemPage(Page):
    def __init__(self, total):
        super().__init__("Memory", f"{fmt_bytes(total)} total")
        self.graph = Graph(C_MEM, maxval=total).add("line")
        self.graph_block("Memory usage", self.graph, 230, fmt=fmt_bytes)
        cap = Gtk.Box()
        cap.append(label("Memory composition  ·  in use | cache & reclaimable | free",
                         ["caption"], hexpand=True))
        self.box.append(cap)
        self.comp = CompositionBar(C_MEM)
        self.box.append(self.comp)
        self.swap = Graph(C_MEM, maxval=1).add("line")
        self.swap_block = self.graph_block("Swap usage", self.swap, 70, fmt=fmt_bytes,
                                           footer=False)
        self.swap_block.set_margin_top(10)

        self.stats_area()
        self.b_used = self.big("In use")
        self.b_avail = self.big("Available")
        self.b_commit = self.big("Committed")
        self.b_cached = self.big("Cached")
        self.b_swap = self.big("Swap")
        self.b_dirty = self.big("Dirty (waiting to write)")
        self.k = {k: self.kv(lbl) for k, lbl in (
            ("total", "Total"), ("free", "Free"), ("buffers", "Buffers"),
            ("shared", "Shared / tmpfs"), ("slab", "Kernel slab"),
            ("page_tables", "Page tables"), ("kernel_stack", "Kernel stacks"),
            ("writeback", "Writeback"), ("swap_cached", "Swap cached"),
            ("commit_limit", "Commit limit"))}

    def update(self, d):
        m = d["mem"]
        total = m["total"] or 1
        self.graph.push(m["used"])
        self.comp.set([(m["used"] / total, 0.55),
                       (max(0, m["available"] - m["free"]) / total, 0.22),
                       (m["free"] / total, 0.0)])
        self.swap.maxval = m["swap_total"] or 1
        self.swap.push(m["swap_used"])
        self.swap_block.set_visible(m["swap_total"] > 0)
        self.b_used.set_text(f"{fmt_bytes(m['used'])}  ({m['used'] / total * 100:.0f}%)")
        self.b_avail.set_text(fmt_bytes(m["available"]))
        self.b_commit.set_text(f"{fmt_bytes(m['committed'])} / {fmt_bytes(m['commit_limit'])}")
        self.b_cached.set_text(fmt_bytes(m["cached"]))
        self.b_swap.set_text(f"{fmt_bytes(m['swap_used'])} / {fmt_bytes(m['swap_total'])}")
        self.b_dirty.set_text(fmt_bytes(m["dirty"]))
        for k, lab in self.k.items():
            lab.set_text(fmt_bytes(m[k]))
        self.refresh_scales()


class DiskPage(Page):
    def __init__(self, idx, disk):
        super().__init__(f"Disk {idx}", disk["model"])
        self.name = disk["name"]
        self.busy = Graph(C_DISK).add("line")
        self.graph_block("Active time", self.busy, 170)
        self.xfer = Graph(C_DISK, maxval=None, floor=1024 * 1024).add("line").add("dash")
        self.graph_block("Transfer rate  ·  read solid, write dashed", self.xfer, 120,
                         fmt=fmt_rate)
        self.stats_area()
        self.b_busy = self.big("Active time")
        self.b_resp = self.big("Average response time")
        self.b_temp = self.big("Temperature")
        self.b_read = self.big("Read speed")
        self.b_write = self.big("Write speed")
        self.kv("Device").set_text(f"/dev/{disk['name']}")
        self.kv("Type").set_text(disk["kind"])
        self.kv("Capacity").set_text(fmt_bytes(disk["size"]))
        self.k_rt = self.kv("Read since boot")
        self.k_wt = self.kv("Written since boot")
        self.k_mounts = self.kv("Mounted")

    def update(self, e):
        self.busy.push(e["busy"])
        self.xfer.push(e["read"], e["write"])
        self.b_busy.set_text(f"{e['busy']:.0f}%")
        self.b_resp.set_text(f"{e['resp']:.1f} ms")
        self.b_temp.set_text(fmt_temp(e.get("temp")))
        self.b_read.set_text(fmt_rate(e["read"]))
        self.b_write.set_text(fmt_rate(e["write"]))
        self.k_rt.set_text(fmt_bytes(e["read_total"]))
        self.k_wt.set_text(fmt_bytes(e["write_total"]))
        if e["mounts"]:
            self.k_mounts.set_text("\n".join(
                f"{m['mount']}  ({m['fs']})  {fmt_bytes(m['used'])} of {fmt_bytes(m['total'])}"
                for m in e["mounts"]))
        else:
            self.k_mounts.set_text("Not mounted")
        self.refresh_scales()


class NetPage(Page):
    def __init__(self, e):
        super().__init__(e["kind"], e["name"])
        self.graph = Graph(C_NET, maxval=None, floor=12500).add("line").add("dash")
        self.graph_block("Throughput  ·  receive solid, send dashed", self.graph, 280,
                         fmt=fmt_bits)
        self.stats_area(cols=2)
        self.b_up = self.big("Send")
        self.b_down = self.big("Receive")
        self.b_sent = self.big("Sent since boot")
        self.b_recv = self.big("Received since boot")
        self.k = {k: self.kv(lbl) for k, lbl in (
            ("status", "Status"), ("speed", "Link speed"), ("ipv4", "IPv4 address"),
            ("ipv6", "IPv6 address"), ("mac", "MAC address"), ("mtu", "MTU"),
            ("err", "Errors (in / out)"), ("drop", "Dropped (in / out)"))}

    def update(self, e):
        self.graph.push(e["down"], e["up"])
        self.b_up.set_text(fmt_bits(e["up"]))
        self.b_down.set_text(fmt_bits(e["down"]))
        self.b_sent.set_text(fmt_bytes(e["sent"]))
        self.b_recv.set_text(fmt_bytes(e["recv"]))
        self.k["status"].set_text("Connected" if e["isup"] else "Not connected")
        self.k["speed"].set_text(f"{e['speed']} Mbps" if e["speed"] else "—")
        self.k["ipv4"].set_text("\n".join(e["ipv4"]) or "—")
        self.k["ipv6"].set_text("\n".join(e["ipv6"]) or "—")
        self.k["mac"].set_text(e["mac"] or "—")
        self.k["mtu"].set_text(str(e["mtu"]))
        self.k["err"].set_text(f"{e['errin']:,} / {e['errout']:,}")
        self.k["drop"].set_text(f"{e['dropin']:,} / {e['dropout']:,}")
        self.refresh_scales()


PALETTE = [(0.18, 0.80, 0.78), (0.33, 0.58, 0.98), (0.74, 0.42, 0.96), (0.96, 0.58, 0.18),
           (0.96, 0.42, 0.64), (0.95, 0.82, 0.28), (0.48, 0.82, 0.26), (0.96, 0.38, 0.36)]
C_OTHER = (0.52, 0.54, 0.60)


class StackBar(Gtk.DrawingArea):
    """Horizontal bar split into coloured segments (GPU memory by process)."""

    def __init__(self, border, height=26):
        super().__init__()
        self.border = border
        self.segments = []  # (fraction, rgb, alpha)
        self.set_size_request(-1, height)
        self.set_hexpand(True)
        self.set_draw_func(self._draw)

    def set(self, segments):
        self.segments = segments
        self.queue_draw()

    def _draw(self, _a, cr, w, h):
        cr.set_source_rgb(0.071, 0.075, 0.086)
        cr.paint()
        x = 0.0
        for frac, rgb, alpha in self.segments:
            sw = max(0.0, frac) * w
            if sw <= 0:
                continue
            cr.set_source_rgba(*rgb, alpha)
            cr.rectangle(x, 0, sw, h)
            cr.fill()
            x += sw
            cr.set_source_rgba(0.071, 0.075, 0.086, 1)
            cr.rectangle(int(x), 0, 1, h)
            cr.fill()
        cr.set_source_rgba(*self.border, 0.9)
        cr.set_line_width(1)
        cr.rectangle(0.5, 0.5, w - 1, h - 1)
        cr.stroke()


class Swatch(Gtk.DrawingArea):
    def __init__(self, rgb):
        super().__init__()
        self.rgb = rgb
        self.set_size_request(12, 12)
        self.set_valign(Gtk.Align.CENTER)
        self.set_draw_func(lambda _a, cr, w, h: (cr.set_source_rgb(*self.rgb),
                                                 cr.rectangle(0, 0, w, h), cr.fill()))


class GpuPage(Page):
    TOP = 10

    def __init__(self, idx, g, signal_cb):
        super().__init__(f"GPU {idx}", g["name"])
        self.gid = g["id"]
        self.signal_cb = signal_cb
        self.nv = g["vendor"] == "NVIDIA"
        self.util = Graph(C_GPU).add("line")
        self.graph_block("Utilization", self.util, 150)
        self.vram = Graph(C_GPU, maxval=g["vram_total"] or 1).add("line")
        self.graph_block("Dedicated memory usage", self.vram, 80, fmt=fmt_bytes, footer=False)

        # ---- GPU memory by process
        head = Gtk.Box(margin_top=6)
        head.append(label("Memory by process", ["kv-section"], hexpand=True))
        self.vsum = label("", ["caption", "num"], xalign=1.0)
        self.vsum.set_valign(Gtk.Align.END)
        head.append(self.vsum)
        self.box.append(head)
        self.vbar = StackBar(C_GPU)
        self.box.append(self.vbar)
        note = "Ending a process frees the GPU memory it holds."
        if not self.nv:
            note += "  Only your own processes are listed (amdgpu fdinfo, refreshed every 3 s)."
        self.box.append(label(note, ["caption"], margin_top=4))
        self.pgrid = Gtk.Grid(column_spacing=18, row_spacing=3, margin_top=6)
        self.box.append(self.pgrid)
        self.more = Gtk.Button(halign=Gtk.Align.START, margin_top=2)
        self.more.add_css_class("flat")
        self.more.connect("clicked", self._toggle_all)
        self.box.append(self.more)
        self.show_all = False
        self._key = None
        self._rows = {}
        self._bypid = {}

        row = Gtk.Box(spacing=12, homogeneous=True, margin_top=12)
        self.box.append(row)
        if self.nv:
            self.enc = Graph(C_GPU).add("line")
            self.dec = Graph(C_GPU).add("line")
            row.append(self.graph_block("Video encode", self.enc, 60, footer=False, append=False))
            row.append(self.graph_block("Video decode", self.dec, 60, footer=False, append=False))
        else:
            self.vcn = Graph(C_GPU).add("line")
            row.append(self.graph_block("Video codec (VCN)", self.vcn, 60, footer=False,
                                        append=False))
        self.stats_area()
        self.b_util = self.big("Utilization")
        self.b_vram = self.big("Dedicated memory")
        self.b_temp = self.big("Temperature")
        self.b_power = self.big("Power")
        self.b_clock = self.big("Core clock")
        if self.nv:
            self.b_mclock = self.big("Memory clock")
            self.b_fan = self.big("Fan")
            self.k = {k: self.kv(lbl) for k, lbl in (
                ("driver", "Driver version"), ("power_limit", "Power limit"),
                ("max_clock", "Max core clock"), ("pstate", "Performance state"),
                ("pcie", "PCIe link"), ("mem_ctrl", "Memory controller load"))}
        else:
            self.k = {"gtt": self.kv("Shared memory (GTT)")}
        self.kv("Vendor").set_text(g["vendor"])

    def _toggle_all(self, *_):
        self.show_all = not self.show_all
        self._key = None

    def _clear(self):
        child = self.pgrid.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            self.pgrid.remove(child)
            child = nxt

    def _send(self, pid, sig):
        proc = self._bypid.get(pid) or {"pid": pid, "name": f"PID {pid}", "user": "?"}
        self.signal_cb(proc, sig)

    def _build(self, shown):
        self._clear()
        self._rows = {}
        for col, text in enumerate(("", "Process", "PID", "Type", "GPU", "Memory", "Share")):
            self.pgrid.attach(label(text, ["caption"], xalign=1.0 if col >= 4 else 0.0),
                              col, 0, 1, 1)
        for r, (pid, e, rgb) in enumerate(shown, start=1):
            proc = self._bypid.get(pid)
            name = ProcItem.name_for(proc) if proc else f"PID {pid}"
            namebox = Gtk.Box(spacing=6)
            icon = Gtk.Image(pixel_size=16)
            gicon = app_gicon(ProcItem.app_for(proc)) if proc else None
            if gicon:
                icon.set_from_gicon(gicon)
            else:
                icon.set_from_icon_name("application-x-executable-symbolic")
                icon.add_css_class("dim-icon")
            namebox.append(icon)
            namebox.append(label(name, ellipsize=Pango.EllipsizeMode.END, max_width_chars=34))
            if proc:
                namebox.set_tooltip_text(proc["cmd"] or proc["name"])
            gpu = label("", ["num"], xalign=1.0)
            mem = label("", ["num"], xalign=1.0)
            share = label("", ["num", "caption"], xalign=1.0)
            end = Gtk.Button(label="End task")
            end.add_css_class("flat")
            end.connect("clicked", lambda *_a, p=pid: self._send(p, signal.SIGTERM))
            kill = Gtk.Button(label="Kill")
            kill.add_css_class("flat")
            kill.add_css_class("error")
            kill.connect("clicked", lambda *_a, p=pid: self._send(p, signal.SIGKILL))
            btns = Gtk.Box(spacing=2)
            btns.append(end)
            btns.append(kill)
            cells = (Swatch(rgb), namebox, label(str(pid), ["num"], xalign=1.0),
                     label(e["kind"], ["caption"]), gpu, mem, share, btns)
            for col, w in enumerate(cells):
                w.set_valign(Gtk.Align.CENTER)
                self.pgrid.attach(w, col, r, 1, 1)
            self._rows[pid] = (gpu, mem, share)

    def update(self, g, d):
        self.util.push(g["util"])
        self.vram.maxval = g["vram_total"] or 1
        self.vram.push(g["vram_used"])

        # ---- memory by process
        self._bypid = d["_bypid"]
        procs = sorted(d["gpu_procs"].get(self.gid, {}).items(),
                       key=lambda kv: (-kv[1]["vram"], kv[0]))
        total = g["vram_total"] or 1
        listed = sum(e["vram"] for _, e in procs)
        unattributed = max(0, g["vram_used"] - listed)
        colored = [(pid, e, PALETTE[i] if i < len(PALETTE) else C_OTHER)
                   for i, (pid, e) in enumerate(procs)]
        segs = [(e["vram"] / total, rgb, 0.85) for _pid, e, rgb in colored]
        segs.append((unattributed / total, C_OTHER, 0.35))
        self.vbar.set(segs)
        self.vsum.set_text(f"{fmt_bytes(g['vram_used'])} of {fmt_bytes(g['vram_total'])} used  ·  "
                           f"{fmt_bytes(unattributed)} held by the driver or unlisted processes")
        shown = colored if self.show_all else colored[:self.TOP]
        key = tuple(pid for pid, _e, _c in shown)
        if key != self._key:
            self._key = key
            self._build(shown)
        for pid, e, _rgb in shown:
            gpu, mem, share = self._rows[pid]
            gpu.set_text(fmt_pct(e["util"]) if self.nv else "")
            mem.set_text(fmt_bytes(e["vram"]))
            share.set_text(f"{e['vram'] / total * 100:.1f}%")
        self.more.set_visible(len(colored) > self.TOP)
        self.more.set_label("Show fewer" if self.show_all else f"Show all {len(colored)} processes")
        if not procs:
            self._clear()
            self._key = ()
            self.pgrid.attach(label("No processes are using this GPU's memory.", ["caption"]),
                              0, 0, 1, 1)

        self.b_util.set_text(fmt_num(g["util"], "%"))
        self.b_vram.set_text(f"{fmt_bytes(g['vram_used'])} / {fmt_bytes(g['vram_total'])}")
        self.b_temp.set_text(fmt_temp(g["temp"]))
        self.b_power.set_text("In CPU package" if g.get("integrated")
                              else fmt_num(g["power"], " W", 1))
        self.b_clock.set_text(fmt_num(g["clock"], " MHz"))
        if self.nv:
            self.enc.push(g["enc"])
            self.dec.push(g["dec"])
            self.b_mclock.set_text(fmt_num(g["mem_clock"], " MHz"))
            self.b_fan.set_text(fmt_num(g["fan"], "%"))
            self.k["driver"].set_text(g["driver"])
            self.k["power_limit"].set_text(fmt_num(g["power_limit"], " W"))
            self.k["max_clock"].set_text(fmt_num(g["max_clock"], " MHz"))
            self.k["pstate"].set_text(g["pstate"])
            self.k["pcie"].set_text(g["pcie"])
            self.k["mem_ctrl"].set_text(fmt_num(g["mem_ctrl"], "%"))
        else:
            self.vcn.push(g.get("vcn"))
            self.k["gtt"].set_text(f"{fmt_bytes(g['gtt_used'])} / {fmt_bytes(g['gtt_total'])}")
        self.refresh_scales()


CHIP_NAMES = {
    "k10temp": "CPU (k10temp)", "coretemp": "CPU (coretemp)", "zenpower": "CPU (zenpower)",
    "nvme": "NVMe drives", "amdgpu": "AMD GPU", "acpitz": "ACPI thermal zone",
    "gigabyte_wmi": "Motherboard (gigabyte_wmi)", "nct6775": "Motherboard (nct6775)",
    "nct6798": "Motherboard (nct6798)", "it87": "Motherboard (it87)",
    "prom21_xhci": "USB controller", "iwlwifi_1": "Wi-Fi adapter",
}


class SensorsPage(Page):
    def __init__(self):
        super().__init__("Sensors", "hwmon temperatures and fans")
        self.graph = Graph(C_SENS).add("line").add("dash")
        self.graph_block("Hottest sensor (solid) and CPU (dashed), °C", self.graph, 150,
                         fmt=lambda t: f"{t:.0f} °C")
        self.grid = Gtk.Grid(column_spacing=20, row_spacing=4, margin_top=10)
        self.box.append(self.grid)
        self.keys = None
        self.rows = {}

    def collect(self, d):
        entries = []
        for chip, lst in d["temps"].items():
            name = CHIP_NAMES.get(chip, "Ethernet NIC" if chip.startswith("r8169") else chip)
            for i, s in enumerate(lst):
                entries.append((name, s.label or f"Sensor {i + 1}", s.current,
                                s.high, s.critical, "°C"))
        for g in d["gpus"]:
            if g["vendor"] == "NVIDIA" and g["temp"] is not None:
                entries.append((g["name"], "GPU core", g["temp"], None, 90, "°C"))
        for chip, lst in d["fans"].items():
            for i, s in enumerate(lst):
                entries.append((CHIP_NAMES.get(chip, chip) + " fans",
                                s.label or f"Fan {i + 1}", s.current, None, 3000, "RPM"))
        return entries

    def update(self, d):
        entries = self.collect(d)
        keys = [(e[0], e[1]) for e in entries]
        if keys != self.keys:
            self.keys = keys
            child = self.grid.get_first_child()
            while child:
                nxt = child.get_next_sibling()
                self.grid.remove(child)
                child = nxt
            self.rows = {}
            row, last_chip = 0, None
            for idx, (chip, lbl, *_) in enumerate(entries):
                if chip != last_chip:
                    h = label(chip, ["kv-section"])
                    self.grid.attach(h, 0, row, 4, 1)
                    row += 1
                    last_chip = chip
                val = label("", ["num"], xalign=1.0)
                lim = label("", ["caption"])
                bar = TempBar()
                self.grid.attach(label(lbl, ["kv-key"]), 0, row, 1, 1)
                self.grid.attach(val, 1, row, 1, 1)
                self.grid.attach(bar, 2, row, 1, 1)
                self.grid.attach(lim, 3, row, 1, 1)
                self.rows[idx] = (val, bar, lim)
                row += 1
        for idx, (chip, lbl, cur, high, crit, unit) in enumerate(entries):
            val, bar, lim = self.rows[idx]
            # Some chips report placeholder limits (e.g. 65262 °C); ignore those.
            if unit == "°C":
                high = high if high and 0 < high < 200 else None
                crit = crit if crit and 0 < crit < 200 else None
            val.set_text(f"{cur:.0f} {unit}")
            limit = crit or high or 100
            bar.set(cur / limit if limit else 0)
            parts = []
            if high:
                parts.append(f"high {high:.0f}")
            if crit and unit == "°C":
                parts.append(f"critical {crit:.0f}")
            lim.set_text("  ·  ".join(parts))
        temps = [e[2] for e in entries if e[5] == "°C"]
        self.hottest = max(temps) if temps else 0
        self.graph.push(self.hottest, d["cpu"]["temp"])
        self.refresh_scales()


C_POWER = (0.98, 0.80, 0.26)
GPU_COLORS = [C_GPU, (0.48, 0.82, 0.26), (0.96, 0.42, 0.64), (0.96, 0.58, 0.18)]


def fmt_watts(w):
    if w is None:
        return "—"
    return f"{w:.1f} W" if w < 10 else f"{w:.0f} W"


TOTAL_NOTES = {
    "psu": "Total is measured by the power supply: everything inside the PC, "
           "before the supply's own losses.",
    "battery": "Total is the battery's discharge rate: the whole laptop, screen included.",
    "sum": "Total adds up the CPU and graphics cards. Nothing on this PC measures the rest "
           "(motherboard, memory, drives, fans) or the power supply's own losses, so the "
           "draw at the wall is higher. A power supply with monitoring (Corsair HXi/RMi, "
           "NZXT) is picked up automatically.",
}


class PowerPage(Page):
    def __init__(self):
        super().__init__("Power", "")
        self.graph = Graph(C_POWER, maxval=None, floor=50)
        self.graph_block("Power draw  ·  filled line is the total", self.graph, 230,
                         fmt=lambda t: f"{t:.0f} W")
        self.bar = StackBar(C_POWER)
        self.bar.set_margin_top(4)
        self.box.append(self.bar)
        self.grid = Gtk.Grid(column_spacing=18, row_spacing=4, margin_top=8)
        self.box.append(self.grid)
        self.note = label("", ["caption"], wrap=True, margin_top=6)
        self.note.set_max_width_chars(110)
        self.box.append(self.note)
        self.rapl_note = label(
            "Finer CPU detail (cores alone, memory) comes from the kernel's RAPL counters, "
            "which only root can read here. Run as root, or give your user read access to "
            "/sys/class/powercap/intel-rapl:*/energy_uj, to see it.",
            ["caption"], wrap=True, margin_top=2)
        self.rapl_note.set_max_width_chars(110)
        self.box.append(self.rapl_note)

        self.stats_area(cols=4)
        self.b_total = self.big("Total")
        self.b_avg = self.big("Average")
        self.b_peak = self.big("Peak")
        self.b_energy = self.big("Energy used")
        self.keys = None
        self.rows = {}
        self.colors = {}
        self.last_t = None
        self.energy = 0.0  # Wh since the app started
        self.peak = 0.0
        self.sum_w = 0.0
        self.n = 0

    def _build(self, p):
        child = self.grid.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            self.grid.remove(child)
            child = nxt
        self.rows, self.colors = {}, {}
        self.graph.series = []
        self.graph.add("line")  # total, in the page colour
        for col, text in enumerate(("", "Component", "Now", "Share", "Limit", "Measured by")):
            self.grid.attach(label(text, ["caption"], xalign=1.0 if 2 <= col <= 4 else 0.0),
                             col, 0, 1, 1)
        ngpu = 0
        rows = [(x, True) for x in p["parts"]] + [(x, False) for x in p["details"]]
        for r, (part, summed) in enumerate(rows, start=1):
            if part.get("kind") == "cpu":
                rgb = C_CPU
            elif part.get("kind") == "gpu":
                rgb = GPU_COLORS[ngpu % len(GPU_COLORS)]
                ngpu += 1
            else:
                rgb = C_OTHER
            name = part["name"] if summed else "    " + part["name"]
            cells = [Swatch(rgb) if summed else label(""),
                     label(name, ["kv-key"] if not summed else []),
                     label("", ["num"], xalign=1.0), label("", ["num", "caption"], xalign=1.0),
                     label("", ["num", "caption"], xalign=1.0),
                     label(part["source"], ["caption"], ellipsize=Pango.EllipsizeMode.END)]
            for c, w in enumerate(cells):
                w.set_valign(Gtk.Align.CENTER)
                self.grid.attach(w, c, r, 1, 1)
            key = part.get("key") or "detail:" + part["name"]
            self.rows[key] = cells
            if summed:
                self.colors[key] = rgb
                self.graph.add("plain", rgb)

    def update(self, d):
        p = d["power"]
        keys = tuple(x["key"] for x in p["parts"]) + tuple(x["name"] for x in p["details"])
        if keys != self.keys:
            self.keys = keys
            self._build(p)
        total = p["total"]
        self.graph.push(total, *(x["watts"] for x in p["parts"]))
        base = total or 1
        segs = [(x["watts"] / base, self.colors[x["key"]], 0.85) for x in p["parts"]]
        if p["total_kind"] != "sum" and total:
            segs.append((max(0.0, total - p["measured"]) / base, C_OTHER, 0.35))
        self.bar.set(segs)
        for x in p["parts"]:
            cells = self.rows[x["key"]]
            cells[2].set_text(fmt_watts(x["watts"]))
            cells[3].set_text(f"{x['watts'] / base * 100:.0f}%" if total else "")
            cells[4].set_text(fmt_watts(x["limit"]) if x["limit"] else "")
        for x in p["details"]:
            self.rows["detail:" + x["name"]][2].set_text(fmt_watts(x["watts"]))

        self.device.set_text({"psu": "Measured at the power supply",
                              "battery": "Measured at the battery",
                              "sum": "CPU + graphics cards"}[p["total_kind"]])
        self.note.set_text(TOTAL_NOTES[p["total_kind"]])
        self.rapl_note.set_visible(p["rapl_locked"])
        if total is not None:
            if self.last_t is not None:
                self.energy += total * (d["t"] - self.last_t) / 3600
            self.last_t = d["t"]
            self.peak = max(self.peak, total)
            self.sum_w += total
            self.n += 1
        self.b_total.set_text(fmt_watts(total))
        self.b_avg.set_text(fmt_watts(self.sum_w / self.n) if self.n else "—")
        self.b_peak.set_text(fmt_watts(self.peak) if self.n else "—")
        self.b_energy.set_text(f"{self.energy:.1f} Wh" if self.energy < 1000
                               else f"{self.energy / 1000:.2f} kWh")
        self.refresh_scales()


class SideRow(Gtk.ListBoxRow):
    def __init__(self, key, order, title, color, maxval=100.0, floor=1.0, nseries=1):
        super().__init__()
        self.key = key
        self.order = order
        box = Gtk.Box(spacing=12, margin_top=6, margin_bottom=6, margin_start=4, margin_end=4)
        self.graph = Graph(color, maxval=maxval, mini=True, floor=floor)
        for i in range(nseries):
            self.graph.add("line" if i == 0 else "dash")
        self.graph.set_size_request(78, 52)
        self.graph.set_hexpand(False)
        box.append(self.graph)
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER)
        self.title = label(title, ["side-title"], ellipsize=Pango.EllipsizeMode.END)
        self.sub = label("", ["side-sub"], ellipsize=Pango.EllipsizeMode.END)
        self.sub2 = label("", ["side-sub", "num"], ellipsize=Pango.EllipsizeMode.END)
        for w in (self.title, self.sub, self.sub2):
            v.append(w)
        box.append(v)
        self.set_child(box)

    def set(self, sub, sub2, *vals):
        self.sub.set_text(sub)
        self.sub2.set_text(sub2)
        self.sub2.set_visible(bool(sub2))
        self.graph.push(*vals)


class PerfView(Gtk.Box):
    def __init__(self, signal_cb):
        super().__init__()
        self.signal_cb = signal_cb
        self.listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.BROWSE)
        self.listbox.add_css_class("navigation-sidebar")
        self.listbox.set_sort_func(lambda a, b: a.order - b.order)
        self.listbox.connect("row-selected", self._selected)
        sc = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        sc.set_child(self.listbox)
        sc.set_size_request(290, -1)
        self.append(sc)
        self.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        self.stack = Gtk.Stack(hexpand=True)
        self.append(self.stack)
        self.entries = {}

    def _selected(self, _lb, row):
        if row:
            self.stack.set_visible_child_name(row.key)

    def ensure(self, key, order, title, color, make_page, **kw):
        if key not in self.entries:
            row = SideRow(key, order, title, color, **kw)
            page = make_page()
            self.stack.add_named(page, key)
            self.listbox.append(row)
            self.entries[key] = (row, page)
            if len(self.entries) == 1:
                self.listbox.select_row(row)
        return self.entries[key]

    def update(self, d):
        c, m = d["cpu"], d["mem"]
        d["_bypid"] = {p["pid"]: p for p in d["procs"]}
        row, page = self.ensure("cpu", 0, "CPU", C_CPU, lambda: CpuPage(d["cpu_static"]))
        row.set(f"{c['total']:.0f}%  {fmt_ghz(c['freq'])}",
                fmt_temp(c["temp"]) if c["temp"] else "", c["total"])
        page.update(d)

        row, page = self.ensure("mem", 1, "Memory", C_MEM, lambda: MemPage(m["total"]),
                                maxval=m["total"])
        row.set(f"{fmt_bytes(m['used'])} / {fmt_bytes(m['total'])} "
                f"({m['used'] / m['total'] * 100:.0f}%)", "", m["used"])
        page.update(d)

        for i, (name, e) in enumerate(d["disks"].items()):
            mounts = " ".join(x["mount"] for x in e["mounts"][:2])
            row, page = self.ensure("disk:" + name, 10 + i, f"Disk {i} ({name})", C_DISK,
                                    lambda i=i, e=e: DiskPage(i, e))
            row.set(f"{e['kind']}  ·  {mounts}" if mounts else e["kind"],
                    f"{e['busy']:.0f}%", e["busy"])
            page.update(e)

        for i, (name, e) in enumerate(d["nets"].items()):
            row, page = self.ensure("net:" + name, 100 + i, e["kind"], C_NET,
                                    lambda e=e: NetPage(e), maxval=None, floor=12500,
                                    nseries=2)
            if e["isup"]:
                row.set(name, f"S: {fmt_bits(e['up'])}  R: {fmt_bits(e['down'])}",
                        e["down"], e["up"])
            else:
                row.set(name, "Not connected", 0, 0)
            page.update(e)

        for i, g in enumerate(d["gpus"]):
            row, page = self.ensure("gpu:" + g["id"], 200 + i, f"GPU {i}", C_GPU,
                                    lambda i=i, g=g: GpuPage(i, g, self.signal_cb))
            gib = 1024 ** 3
            row.set(g["name"], f"{fmt_num(g['util'], '%')}  ·  "
                    f"{g['vram_used'] / gib:.1f}/{g['vram_total'] / gib:.1f} GB  ·  "
                    f"{fmt_temp(g['temp'])}", g["util"])
            page.update(g, d)

        pw = d["power"]
        if pw["total"] is not None:
            row, page = self.ensure("power", 250, "Power", C_POWER, PowerPage,
                                    maxval=None, floor=50)
            page.update(d)
            row.set(f"{fmt_watts(pw['total'])}"
                    + ("" if pw["total_kind"] != "sum" else "  (CPU + GPU)"),
                    "  ·  ".join(f"{'CPU' if x['kind'] == 'cpu' else 'GPU'} "
                                 f"{fmt_watts(x['watts'])}" for x in pw["parts"]),
                    pw["total"])

        row, page = self.ensure("sensors", 300, "Sensors", C_SENS, SensorsPage)
        page.update(d)
        row.set(f"Hottest {fmt_temp(page.hottest)}",
                f"CPU {fmt_temp(c['temp'])}", page.hottest)


# ---------------------------------------------------------------- processes

APPS = AppDirectory()
ME = getpass.getuser()
MB = 1024 * 1024

# Only states worth noticing get a word; sleeping/idle processes are normal.
STATUS_TEXT = {"running": "Running", "stopped": "Suspended", "tracing-stop": "Paused (debugger)",
               "disk-sleep": "Waiting for disk", "zombie": "Exited (zombie)", "dead": "Exited"}

SECTIONS = ("Apps", "Background processes", "System processes")


def fmt_pct(v):
    if not v or v < 0.05:
        return "0%"
    return f"{v:.1f}%" if v < 10 else f"{v:.0f}%"


def fmt_mbps(v):
    if v is None:
        return ""
    if v < 0.05 * MB:
        return "0 MB/s"
    return f"{v / MB:.1f} MB/s"


_icon_cache = {}


def app_gicon(app):
    """Gio.Icon for a desktop entry's Icon= value, or None if it can't be shown."""
    name = app.get("icon") if app else None
    if not name:
        return None
    if name not in _icon_cache:
        icon = None
        if os.path.isabs(name):
            if os.path.exists(name):
                icon = Gio.FileIcon.new(Gio.File.new_for_path(name))
        elif Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).has_icon(name):
            icon = Gio.ThemedIcon.new(name)
        _icon_cache[name] = icon
    return _icon_cache[name]


class ProcItem(GObject.Object):
    __gsignals__ = {"updated": (GObject.SignalFlags.RUN_FIRST, None, ())}

    def __init__(self, d, section=None):
        super().__init__()
        self.d = d
        self.agg = d          # own values, or subtree totals in tree view
        self.nkids = 0        # direct children (tree view)
        self.ndesc = 0        # all descendants (tree view)
        self.children = Gio.ListStore(item_type=ProcItem)
        self.container = None  # the ListStore this item currently sits in
        self.section = section  # set for the Apps / Background / System header rows
        self.synthetic = section is not None  # header and app-group rows aren't processes
        self.parent = None
        self.group = None      # app group row this top-level process is folded into
        self.top = self
        self.sec = 1
        self._gicon = False
        if section is None:
            self.app = self.app_for(d)
            self.display = self.app["name"] if self.app else d["name"]
            self.kernel = not d["cmd"] and (d["ppid"] == 2 or d["pid"] == 2)
        else:
            self.app = None
            self.display = SECTIONS[section]
            self.kernel = False
        self.title = self.display  # may become "Fallout 4 · gamescope-wl" for wrappers

    @staticmethod
    def app_for(proc):
        if AppDirectory.is_wine_app(proc):
            hit = APPS.lookup_steam(proc["pid"])
            if hit:
                return hit
        return APPS.lookup(proc)

    @staticmethod
    def name_for(proc):
        app = ProcItem.app_for(proc)
        return app["name"] if app else proc["name"]

    @classmethod
    def make_group(cls, sec, title, members):
        first = members[0]
        g = cls(dict(first.d, pid=-100 - id(first) % 10**9, ppid=-1, cmd="", status="",
                     name=title))
        g.synthetic = True
        g.app = first.app
        g.display = g.title = title
        g.kernel = first.kernel
        g.sec = sec
        g._gicon = first.gicon()
        return g

    def is_app(self):
        d = self.d
        if self.synthetic or d["user"] != ME:
            return False
        if self.app and self.app["visible"]:
            return True
        return AppDirectory.is_wine_app(d) and d.get("vram", 0) > 0

    def gicon(self):
        if self._gicon is False:
            self._gicon = app_gicon(self.app)
        return self._gicon


def _heat(v, steps):
    if v is None:
        return 0
    lvl = 0
    for s in steps:
        if v >= s:
            lvl += 1
    return lvl


def _hdr(it, text):
    return "" if it.synthetic else text


GB = 1024 * MB
COLUMNS = [
    # key, title, text(item, d), sort key(item, d), xalign, width (None = fill),
    # heat(d), sums over a group when collapsed, shown by default
    ("name", "Name", lambda it, d: it.title, lambda it, d: it.title.lower(),
     0.0, 280, None, False, True),
    ("status", "Status", lambda it, d: STATUS_TEXT.get(d["status"], ""),
     lambda it, d: STATUS_TEXT.get(d["status"], ""), 0.0, 115, None, False, True),
    ("cpu", "CPU", lambda it, d: fmt_pct(d["cpu"]), lambda it, d: d["cpu"], 1.0, 75,
     lambda d: _heat(d["cpu"], (0.05, 2, 8, 20, 45)), True, True),
    ("mem", "Memory", lambda it, d: fmt_bytes(d["mem"]) if d["mem"] else "",
     lambda it, d: d["mem"], 1.0, 100,
     lambda d: _heat(d["mem"], (50 * MB, 300 * MB, GB, 3 * GB, 8 * GB)), True, True),
    ("disk", "Disk", lambda it, d: fmt_mbps(d["disk"]), lambda it, d: d["disk"] or 0, 1.0, 110,
     lambda d: _heat(d["disk"], (0.05 * MB, 0.5 * MB, 5 * MB, 30 * MB, 150 * MB)), True, True),
    ("gpu", "GPU", lambda it, d: fmt_pct(d["gpu"]) if (d["gpu"] or d["vram"]) else "",
     lambda it, d: d["gpu"], 1.0, 80,
     lambda d: _heat(d["gpu"], (0.5, 5, 20, 50, 80)), True, True),
    ("vram", "GPU memory", lambda it, d: fmt_bytes(d["vram"]) if d["vram"] else "",
     lambda it, d: d["vram"], 1.0, 135,
     lambda d: _heat(d["vram"], (50 * MB, 300 * MB, GB, 3 * GB, 8 * GB)), True, True),
    ("pid", "PID", lambda it, d: _hdr(it, str(d["pid"])), lambda it, d: d["pid"],
     1.0, 95, None, False, False),
    ("user", "User", lambda it, d: d["user"], lambda it, d: d["user"], 0.0, 110, None, False,
     False),
    ("threads", "Threads", lambda it, d: str(d["threads"]), lambda it, d: d["threads"],
     1.0, 75, None, True, False),
    ("nice", "Nice", lambda it, d: _hdr(it, str(d["nice"])), lambda it, d: d["nice"],
     1.0, 55, None, False, False),
    ("cmd", "Command", lambda it, d: _hdr(it, d["cmd"] or "[kernel thread]"),
     lambda it, d: d["cmd"], 0.0, None, None, False, False),
]
AGG_KEYS = ("cpu", "mem", "disk", "gpu", "vram", "threads")


def _ordering(a, b):
    if a < b:
        return Gtk.Ordering.SMALLER
    if a > b:
        return Gtk.Ordering.LARGER
    return Gtk.Ordering.EQUAL


def _row_item(obj):
    return obj.get_item() if isinstance(obj, Gtk.TreeListRow) else obj


class ProcessView(Gtk.Box):
    # Service managers whose children are shown as top-level groups instead
    # of all being nested under one row.
    TRANSPARENT = {"systemd", "init"}

    def __init__(self, win):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.win = win
        self.items = {}
        self.tree_mode = True
        self.search_mode = False
        self._scroll_top = True
        self.root = Gio.ListStore(item_type=ProcItem)
        self.sections = [ProcItem(self._section_dict(i), section=i) for i in range(len(SECTIONS))]
        self.groups = {}  # (section, title) -> app group row
        self._section_rows = []  # (row, handler id) watching section expand state
        self.section_open = list(settings.get("sections_expanded", [True, True, False]))

        top = Gtk.Box(spacing=8, margin_top=8, margin_bottom=8, margin_start=12,
                      margin_end=12)
        self.search = Gtk.SearchEntry(placeholder_text="Filter by name, command, user or PID")
        self.search.set_size_request(340, -1)
        top.append(self.search)
        self.tree_btn = Gtk.ToggleButton(label="Tree view",
                                         active=settings.get("tree_view", True))
        self.tree_btn.set_tooltip_text("Nest child processes under their parent. "
                                       "Collapsed parents show totals for the whole group.")
        top.append(self.tree_btn)
        self.expand_btn = Gtk.Button(label="Collapse all")
        self.expand_btn.add_css_class("flat")
        top.append(self.expand_btn)
        self.summary = label("", ["summary", "num"], hexpand=True, xalign=1.0)
        top.append(self.summary)
        self.cols_btn = Gtk.MenuButton(icon_name="view-more-symbolic",
                                       tooltip_text="Choose columns")
        self.cols_btn.add_css_class("flat")
        top.append(self.cols_btn)
        self.append(top)

        self.cv = Gtk.ColumnView(show_column_separators=True, reorderable=True)
        self.cv.add_css_class("proc-table")
        self.cv.add_css_class("data-table")
        self.filter = Gtk.CustomFilter.new(self._match, None)
        self.smodel = Gtk.SortListModel(sorter=Gtk.TreeListRowSorter(sorter=self.cv.get_sorter()))
        fmodel = Gtk.FilterListModel(model=self.smodel, filter=self.filter)
        self.selection = Gtk.SingleSelection(model=fmodel, autoselect=False, can_unselect=True)
        self.cv.set_model(self.selection)
        self.selection.connect("notify::selected-item", lambda *_: self._sel_changed())
        self.search.connect("search-changed", self._search_changed)
        self.tree_btn.connect("toggled", lambda b: (settings.set("tree_view", b.get_active()),
                                                    self._rebuild()))
        self.expand_btn.connect("clicked", lambda *_: self._collapse_all())

        shown = dict(settings.get("columns", {}))
        actions = Gio.SimpleActionGroup()
        menu = Gio.Menu()
        self.columns = {}
        for key, title, text_fn, key_fn, xalign, width, heat_fn, agg, default in COLUMNS:
            col = Gtk.ColumnViewColumn(
                title=title, factory=self._factory(key, text_fn, xalign, heat_fn, agg))
            col.set_resizable(True)
            if width:
                col.set_fixed_width(width)
            if key in ("name", "cmd"):
                col.set_expand(True)
            col.set_sorter(Gtk.CustomSorter.new(self._make_cmp(key_fn, agg), None))
            col.set_visible(key == "name" or shown.get(key, default))
            self.cv.append_column(col)
            self.columns[key] = col
            if key != "name":
                act = Gio.SimpleAction.new_stateful(
                    "col-" + key, None, GLib.Variant.new_boolean(col.get_visible()))
                act.connect("change-state", self._toggle_column, key)
                actions.add_action(act)
                menu.append(title, "proc.col-" + key)
        self.insert_action_group("proc", actions)
        self.cols_btn.set_menu_model(menu)
        self.cv.sort_by_column(self.columns["cpu"], Gtk.SortType.DESCENDING)

        sc = Gtk.ScrolledWindow(vexpand=True)
        sc.set_child(self.cv)
        self.append(sc)
        self.vadj = sc.get_vadjustment()

        bottom = Gtk.Box(spacing=8, margin_top=6, margin_bottom=8, margin_start=12,
                         margin_end=12)
        self.sel_label = label("No process selected", ["caption"], hexpand=True,
                               ellipsize=Pango.EllipsizeMode.MIDDLE)
        bottom.append(self.sel_label)
        menu = Gio.Menu()
        for name, sig in (("Suspend (STOP)", signal.SIGSTOP), ("Resume (CONT)", signal.SIGCONT),
                          ("Hang up (HUP)", signal.SIGHUP), ("Interrupt (INT)", signal.SIGINT),
                          ("User 1 (USR1)", signal.SIGUSR1), ("User 2 (USR2)", signal.SIGUSR2)):
            menu.append(name, f"win.signal({int(sig)})")
        self.sig_btn = Gtk.MenuButton(label="Send signal", menu_model=menu)
        self.sig_btn.set_direction(Gtk.ArrowType.UP)
        self.kill_btn = Gtk.Button(label="Kill")
        self.kill_btn.add_css_class("destructive-action")
        self.kill_btn.set_tooltip_text("Force quit immediately (SIGKILL) — Shift+Delete")
        self.end_btn = Gtk.Button(label="End task")
        self.end_btn.set_tooltip_text("Ask the process to quit (SIGTERM) — Delete key")
        self.kill_btn.connect("clicked", lambda *_: self.send(signal.SIGKILL))
        self.end_btn.connect("clicked", lambda *_: self.send(signal.SIGTERM))
        for w in (self.sig_btn, self.kill_btn, self.end_btn):
            bottom.append(w)
        self.append(bottom)
        self._rebuild()
        self._sel_changed()

    def _toggle_column(self, act, value, key):
        act.set_state(value)
        self.columns[key].set_visible(value.get_boolean())
        cols = dict(settings.get("columns", {}))
        cols[key] = value.get_boolean()
        settings.set("columns", cols)

    @staticmethod
    def _section_dict(i):
        return {"pid": -1 - i, "ppid": -1, "name": SECTIONS[i], "cmd": "", "argv0": "",
                "user": "", "status": "", "threads": 0, "nice": 0, "cpu": 0.0, "mem": 0,
                "disk": 0, "gpu": 0.0, "vram": 0, "start": 0}

    # ------------------------------------------------------------ models

    def _install_tree_model(self):
        # Searching shows a flat list of matches; a tree with hidden parents
        # would leave matches stranded under rows that are filtered out.
        self.search_mode = bool(self.search.get_text().strip())
        self.tree_mode = self.tree_btn.get_active() and not self.search_mode
        self.expand_btn.set_visible(self.tree_mode)

        def children(it):
            if self.search_mode:
                return None
            if it.section is not None or self.tree_mode:
                return it.children
            return None

        self.smodel.set_model(Gtk.TreeListModel.new(self.root, False, False, children))

    def _rebuild(self):
        """Re-place every item for the current mode (sections, tree, flat, search)."""
        # Discarded rows report themselves collapsed; that isn't the user's choice.
        for row, hid in self._section_rows:
            row.disconnect(hid)
        self._section_rows = []
        self.smodel.set_model(None)
        self.root.remove_all()
        for s in self.sections:
            s.children.remove_all()
        for it in self.items.values():
            it.children.remove_all()
            it.container = None
        for g in self.groups.values():
            g.children.remove_all()
        self.groups = {}
        self._install_tree_model()
        if not self.search_mode:
            self.root.splice(0, 0, self.sections)
        if self.items:
            self._structure()
            self._aggregate()
            self._place(list(self.groups.values()) + list(self.items.values()))
            self._resort()
        self._expand_sections()
        self._scroll_top = True

    def _expand_sections(self):
        if self.search_mode:
            return
        tlm = self.smodel.get_model()
        for i in range(self.root.get_n_items()):
            row = tlm.get_child_row(i)
            if row is None:
                continue
            sec = row.get_item().section
            row.set_expanded(self.section_open[sec])
            self._section_rows.append(
                (row, row.connect("notify::expanded", self._section_toggled, sec)))

    def _section_toggled(self, row, _pspec, sec):
        self.section_open[sec] = row.get_expanded()
        settings.set("sections_expanded", self.section_open)

    def _search_changed(self, *_):
        if bool(self.search.get_text().strip()) != self.search_mode:
            self._rebuild()
        self.filter.changed(Gtk.FilterChange.DIFFERENT)

    def _collapse_all(self):
        model = self.smodel.get_model()
        if model is None:
            return
        for i in range(model.get_n_items() - 1, -1, -1):
            row = model.get_item(i)
            if row and row.get_depth() >= 1 and row.get_expanded():
                row.set_expanded(False)

    def _structure(self):
        """Work out each process's tree parent, top-level group and section."""
        items = list(self.items.values())
        bypid = {it.d["pid"]: it for it in items}
        for it in items:
            p = bypid.get(it.d["ppid"])
            if p is None or p is it or p.d["name"] in self.TRANSPARENT:
                p = None
            it.parent = p
        app_groups = set()
        for it in items:
            top, n = it, 0
            while top.parent is not None and n < 64:
                top = top.parent
                n += 1
            it.top = top
            if it.is_app():
                app_groups.add(id(top))
        for it in items:
            t = it.top
            if id(t) in app_groups:
                it.sec = 0
            elif t.kernel or t.d["user"] != ME:
                it.sec = 2
            else:
                it.sec = 1

        # A launcher wrapper (gamescope, a shell script) that holds an app is
        # labelled by that app: "Fallout 4 · gamescope-wl".
        best = {}
        for it in items:
            if it.is_app() and it.top is not it:
                cur = best.get(id(it.top))
                if cur is None or (it.d["vram"], it.d["mem"]) > (cur.d["vram"], cur.d["mem"]):
                    best[id(it.top)] = it
        for it in items:
            app = best.get(id(it)) if it.parent is None and not it.is_app() else None
            it.title = f"{app.display}  ·  {it.display}" if app else it.display
            if app and it.app is None:
                it._gicon = app.gicon()

        # Several top-level processes of the same app fold into one row, like
        # Task Manager's "Dolphin (9)".
        wanted = {}
        if self.tree_mode:
            for it in items:
                if it.parent is None and it.sec != 2:
                    wanted.setdefault((it.sec, it.title), []).append(it)
        for it in items:
            it.group = None
        live = {}
        for key, members in wanted.items():
            if len(members) < 2:
                continue
            g = self.groups.get(key) or ProcItem.make_group(key[0], key[1], members)
            live[key] = g
            for m in members:
                m.group = g
            g.members = members
        for key, g in self.groups.items():
            if key not in live and g.container is not None:
                ok, pos = g.container.find(g)
                if ok:
                    g.container.remove(pos)
                g.container = None
        self.groups = live

    def _target(self, it):
        if self.search_mode:
            return self.root
        if self.tree_mode and it.parent is not None:
            return it.parent.children
        if self.tree_mode and it.group is not None:
            return it.group.children
        return self.sections[it.sec].children

    def _place(self, items):
        moves = {}
        for it in items:
            target = self._target(it)
            if it.container is not target:
                if it.container is not None:
                    ok, pos = it.container.find(it)
                    if ok:
                        it.container.remove(pos)
                moves.setdefault(id(target), (target, []))[1].append(it)
                it.container = target
        for target, lst in moves.values():
            target.splice(target.get_n_items(), 0, lst)

    def _aggregate(self):
        items = list(self.items.values())
        kids = {}
        for it in items:
            if it.parent is not None:
                kids.setdefault(id(it.parent), []).append(it)
        done = {}

        def walk(it, depth=0):
            if id(it) in done:
                return done[id(it)]
            d = it.d
            tot = {k: (d[k] or 0) for k in AGG_KEYS}
            n = 0
            direct = kids.get(id(it), []) if depth < 64 else []
            for c in direct:
                ctot, cn = walk(c, depth + 1)
                for k in AGG_KEYS:
                    tot[k] += ctot[k]
                n += cn + 1
            it.nkids = len(direct)
            it.ndesc = n
            done[id(it)] = (tot, n)
            return tot, n

        for it in items:
            if self.tree_mode:
                tot, _n = walk(it)
                it.agg = dict(it.d, **tot)
                if it.d["disk"] is None and not tot["disk"]:
                    it.agg["disk"] = None
            else:
                it.agg = it.d
                it.nkids = it.ndesc = 0
        for g in self.groups.values():
            tot = {k: 0 for k in AGG_KEYS}
            n = 0
            for m in g.members:
                for k in AGG_KEYS:
                    tot[k] += m.agg[k] or 0
                n += m.ndesc + 1
            g.d = dict(g.d, **tot)
            g.agg = g.d
            g.nkids = len(g.members)
            g.ndesc = n
        sums = [{k: 0 for k in AGG_KEYS} for _ in self.sections]
        counts = [0] * len(self.sections)
        for it in items:
            counts[it.sec] += 1
            for k in AGG_KEYS:
                sums[it.sec][k] += it.d[k] or 0
        for s, tot, n in zip(self.sections, sums, counts):
            s.d = dict(self._section_dict(s.section), **tot)
            s.agg = s.d
            s.ndesc = n

    def _make_cmp(self, key_fn, agg):
        def cmp(a, b, _u):
            a, b = _row_item(a), _row_item(b)
            if a.section is not None and b.section is not None:
                # Sections stay in a fixed order whichever way the column sorts.
                order = _ordering(a.section, b.section)
                desc = self.cv.get_sorter().get_primary_sort_order() == Gtk.SortType.DESCENDING
                if desc and order != Gtk.Ordering.EQUAL:
                    order = (Gtk.Ordering.LARGER if order == Gtk.Ordering.SMALLER
                             else Gtk.Ordering.SMALLER)
                return order
            da = a.agg if agg else a.d
            db = b.agg if agg else b.d
            return _ordering((key_fn(a, da), a.d["pid"]), (key_fn(b, db), b.d["pid"]))
        return cmp

    def _resort(self):
        col = self.cv.get_sorter().get_primary_sort_column()
        if col is not None:
            col.get_sorter().changed(Gtk.SorterChange.DIFFERENT)

    def _match(self, row, _u):
        it = _row_item(row)
        if it.synthetic:
            return True
        q = self.search.get_text().strip().lower()
        if not q:
            return True
        d = it.d
        return (q in it.display.lower() or q in d["name"].lower() or q in d["cmd"].lower()
                or q in d["user"].lower() or q == str(d["pid"]))

    # ------------------------------------------------------------ cells

    def _factory(self, key, text_fn, xalign, heat_fn, agg):
        f = Gtk.SignalListItemFactory()
        is_name = key == "name"

        def setup(_f, li):
            lab = Gtk.Label(xalign=xalign, ellipsize=Pango.EllipsizeMode.END,
                            single_line_mode=True, hexpand=True)
            lab.add_css_class("cell")
            if xalign == 1.0:
                lab.add_css_class("num")
            lab._heat = None
            lab._item = None
            lab._row = None
            if is_name:
                box = Gtk.Box(spacing=6)
                icon = Gtk.Image(pixel_size=16)
                icon.set_margin_start(4)
                box.append(icon)
                box.append(lab)
                lab._icon = icon
                lab._box = box
                li.set_child(Gtk.TreeExpander(child=box, indent_for_icon=True))
            else:
                li.set_child(lab)

        def parts(li):
            child = li.get_child()
            if is_name:
                box = child.get_child()
                return child, box.get_last_child()
            return None, child

        def bind(_f, li):
            row = li.get_item()
            item = _row_item(row)
            exp, lab = parts(li)
            tree_row = row if isinstance(row, Gtk.TreeListRow) else None
            if exp is not None:
                exp.set_list_row(tree_row)
            header = item.section is not None
            for w, cls in ((lab, "section-label" if is_name else "section-total"),):
                if header:
                    w.add_css_class(cls)
                else:
                    w.remove_css_class(cls)
            if is_name:
                icon = lab._icon
                icon.set_visible(not header)
                icon.remove_css_class("dim-icon")
                if not header:
                    gi = item.gicon()
                    if gi is not None:
                        icon.set_from_gicon(gi)
                    else:
                        icon.set_from_icon_name("applications-system-symbolic"
                                                if item.kernel or item.d["user"] != ME
                                                else "application-x-executable-symbolic")
                        icon.add_css_class("dim-icon")

            def upd(*_):
                collapsed = (tree_row is not None and not tree_row.get_expanded()
                             and (header or (self.tree_mode and item.nkids > 0)))
                d = item.agg if ((agg and collapsed) or item.synthetic) and not header else item.d
                text = text_fn(item, d)
                if is_name:
                    if header:
                        text = f"{text}  ({item.children.get_n_items()})"
                    elif collapsed:
                        text = f"{text}  ({item.ndesc})"
                    if exp is not None:
                        exp.set_hide_expander(not header and item.nkids == 0)
                    if not item.synthetic:
                        cmd = item.d["cmd"] or "kernel thread"
                        lab._box.set_tooltip_text(f"{item.d['name']} · PID {item.d['pid']}\n{cmd}")
                    else:
                        lab._box.set_tooltip_text(None)
                lab.set_text(text)
                if heat_fn:
                    cls = None if header else f"heat-{heat_fn(d)}"
                    if cls != lab._heat:
                        if lab._heat:
                            lab.remove_css_class(lab._heat)
                        if cls:
                            lab.add_css_class(cls)
                        lab._heat = cls
            upd()
            lab._item = item
            lab._hid = item.connect("updated", upd)
            lab._row = tree_row
            if tree_row is not None:
                lab._rhid = tree_row.connect("notify::expanded", upd)

        def unbind(_f, li):
            exp, lab = parts(li)
            if lab._item is not None:
                lab._item.disconnect(lab._hid)
                lab._item = None
            if lab._row is not None:
                lab._row.disconnect(lab._rhid)
                lab._row = None
            if exp is not None:
                exp.set_list_row(None)

        f.connect("setup", setup)
        f.connect("bind", bind)
        f.connect("unbind", unbind)
        return f

    # ------------------------------------------------------------ actions

    def selected_item(self):
        obj = self.selection.get_selected_item()
        it = _row_item(obj) if obj else None
        return None if it is None or it.synthetic else it

    def selected(self):
        it = self.selected_item()
        return it.d if it else None

    def _sel_changed(self):
        it = self.selected_item()
        for w in (self.sig_btn, self.kill_btn, self.end_btn):
            w.set_sensitive(it is not None)
        if it is not None:
            d = it.d
            self.sel_label.set_text(f"{it.display}  ·  PID {d['pid']}  ·  {d['user']}"
                                    f"  ·  {d['cmd'] or 'kernel thread'}")
        else:
            self.sel_label.set_text("No process selected")

    def send(self, sig):
        d = self.selected()
        if d:
            self.send_to(d, sig)

    def send_to(self, d, sig):
        name = signal.Signals(sig).name
        who = ProcItem.name_for(d) if "argv0" in d else d["name"]
        try:
            os.kill(d["pid"], sig)
            self.win.toast(f"Sent {name} to {who} ({d['pid']})")
        except ProcessLookupError:
            self.win.toast(f"{who} has already exited")
        except PermissionError:
            try:
                subprocess.Popen(["pkexec", "kill", f"-{int(sig)}", str(d["pid"])])
                self.win.toast(f"{who} belongs to {d['user']} — asking for "
                               "administrator permission")
            except OSError:
                self.win.toast(f"Permission denied for {who} ({d['pid']})")

    # ------------------------------------------------------------ data

    def update(self, d):
        procs = d["procs"]
        at_top = self.vadj.get_value() < 1
        newmap = {}
        added = []
        for p in procs:
            key = (p["pid"], p["start"])
            it = self.items.get(key)
            if it is None:
                it = ProcItem(p)
                added.append(it)
            else:
                it.d = p
            newmap[key] = it
        dead = [it for key, it in self.items.items() if key not in newmap]
        self.items = newmap
        self._structure()
        self._aggregate()
        # Re-sort on the fresh numbers before adding/moving rows; inserting
        # into a stale order trips GTK's sort-consistency check.
        self._resort()
        for it in dead:
            if it.container is not None:
                ok, pos = it.container.find(it)
                if ok:
                    it.container.remove(pos)
                it.container = None
        self._place(list(self.groups.values()) + list(newmap.values()))
        for g in self.groups.values():
            g.emit("updated")
        for it in newmap.values():
            it.emit("updated")
        for s in self.sections:
            s.emit("updated")
        # Rows re-sort every tick and GTK keeps the view on the same row; if
        # the user was at the top, keep them at the top.
        if (at_top or self._scroll_top) and self.selection.get_n_items():
            self._scroll_top = False
            self.cv.scroll_to(0, None, Gtk.ListScrollFlags.NONE, None)

        c, m = d["cpu"], d["mem"]
        disk = sum(p["disk"] or 0 for p in procs)
        vram = sum(g["vram_used"] for g in d["gpus"])
        self.columns["cpu"].set_title(f"CPU  {c['total']:.0f}%")
        self.columns["mem"].set_title(f"Memory  {m['used'] / m['total'] * 100:.0f}%")
        self.columns["disk"].set_title(f"Disk  {disk / MB:.1f} MB/s")
        gutil = [g["util"] for g in d["gpus"] if g["util"] is not None]
        self.columns["gpu"].set_title(f"GPU  {max(gutil):.0f}%" if gutil else "GPU")
        self.columns["vram"].set_title(f"GPU memory  {fmt_bytes(vram)}")
        self.summary.set_text(f"{len(procs)} processes  ·  {c['threads']} threads  ·  "
                              f"up {fmt_uptime(c['uptime'])}")
        self._sel_changed()


# ---------------------------------------------------------------- window

CSS = """
.page-title { font-size: 26pt; font-weight: 300; }
.page-device { font-size: 13pt; opacity: 0.85; }
.caption { font-size: 9.5pt; opacity: 0.62; }
.big-value { font-size: 15pt; }
.kv-key { opacity: 0.62; }
.kv-section { font-weight: 700; margin-top: 10px; opacity: 0.9; }
.side-title { font-size: 12.5pt; font-weight: 600; }
.side-sub { font-size: 9.5pt; opacity: 0.68; }
.summary { opacity: 0.75; }
.num { font-feature-settings: "tnum"; }
columnview.proc-table > listview > row > cell { padding: 0; }
columnview.proc-table .cell { padding: 4px 8px; }
.heat-1 { background-color: rgba(255, 200, 60, 0.07); }
.heat-2 { background-color: rgba(255, 190, 40, 0.16); }
.heat-3 { background-color: rgba(255, 165, 20, 0.28); }
.heat-4 { background-color: rgba(255, 130, 10, 0.42); }
.heat-5 { background-color: rgba(240, 80, 20, 0.58); }
.section-label { font-weight: 700; font-size: 11pt; }
.section-total { font-weight: 600; opacity: 0.8; }
.dim-icon { opacity: 0.45; }
"""


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Task Monitor",
                         default_width=1320, default_height=860)
        self.toasts = Adw.ToastOverlay()
        tv = Adw.ToolbarView()
        hb = Adw.HeaderBar()
        self.vstack = Adw.ViewStack()
        switcher = Adw.ViewSwitcher(stack=self.vstack, policy=Adw.ViewSwitcherPolicy.WIDE)
        hb.set_title_widget(switcher)
        tv.add_top_bar(hb)
        tv.set_content(self.vstack)
        self.toasts.set_child(tv)
        self.set_content(self.toasts)

        self.procs = ProcessView(self)
        self.perf = PerfView(self.procs.send_to)
        self.vstack.add_titled_with_icon(self.procs, "processes", "Processes",
                                         "view-list-symbolic")
        self.vstack.add_titled_with_icon(self.perf, "performance", "Performance",
                                         "utilities-system-monitor-symbolic")

        act = Gio.SimpleAction.new("signal", GLib.VariantType.new("i"))
        act.connect("activate", lambda _a, v: self.procs.send(v.get_int32()))
        self.add_action(act)

        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._key)
        self.add_controller(keys)

        self.sampler = Sampler(lambda d: GLib.idle_add(self._on_data, d))
        self.sampler.start()
        self.connect("close-request", self._close)
        GLib.idle_add(lambda: self.procs.cv.grab_focus() and False)

    def _key(self, _c, keyval, _code, state):
        if keyval == Gdk.KEY_Delete and self.vstack.get_visible_child_name() == "processes":
            if state & Gdk.ModifierType.SHIFT_MASK:
                self.procs.send(signal.SIGKILL)
            else:
                self.procs.send(signal.SIGTERM)
            return True
        if keyval == Gdk.KEY_f and state & Gdk.ModifierType.CONTROL_MASK:
            self.vstack.set_visible_child_name("processes")
            self.procs.search.grab_focus()
            return True
        return False

    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=text, timeout=3))

    def _on_data(self, d):
        self.procs.update(d)
        self.perf.update(d)
        return False

    def _close(self, *_):
        self.sampler.stop()
        return False


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)

    def do_startup(self):
        Adw.Application.do_startup(self)
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        css = Gtk.CssProvider()
        css.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def do_activate(self):
        win = self.props.active_window or Window(self)
        win.present()


if __name__ == "__main__":
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    sys.exit(App().run(sys.argv))
