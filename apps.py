"""Match processes to installed applications (.desktop files) for friendly names and icons."""
import glob
import os
import re
import shlex

# Wine's own service processes; anything else ending in .exe that draws is an app.
WINE_SERVICES = {
    "explorer.exe", "services.exe", "winedevice.exe", "plugplay.exe", "svchost.exe",
    "rpcss.exe", "lsass.exe", "mscorsvw.exe", "conhost.exe", "start.exe", "tabtip.exe",
    "winedbg.exe", "wineboot.exe", "rundll32.exe", "steam.exe", "steamwebhelper.exe",
}


def _data_dirs():
    home = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    dirs = [home] + (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    dirs += [os.path.join(home, "flatpak/exports/share"), "/var/lib/flatpak/exports/share"]
    seen, out = set(), []
    for d in dirs:
        if d and d not in seen:
            seen.add(d)
            out.append(d)
    return out


def _parse(path):
    entry, in_main = {}, False
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if line.startswith("["):
                    in_main = line == "[Desktop Entry]"
                    continue
                if in_main and "=" in line:
                    k, _, v = line.partition("=")
                    entry.setdefault(k.strip(), v.strip())
    except OSError:
        return None
    return entry


def _exec_key(exec_line):
    try:
        args = shlex.split(exec_line)
    except ValueError:
        args = exec_line.split()
    args = [a for a in args if not a.startswith("%")]
    while args and (args[0] == "env" or ("=" in args[0] and not args[0].startswith("/"))):
        args.pop(0)
    if not args:
        return None
    if os.path.basename(args[0]) == "flatpak" and "run" in args:
        rest = [a for a in args[args.index("run") + 1:] if not a.startswith("-")]
        return rest[0].lower() if rest else None
    return os.path.basename(args[0]).lower()


class AppDirectory:
    def __init__(self):
        self.entries = {}   # key -> {"name", "icon", "visible"}
        self.steam = {}     # Steam app id -> entry, from "steam steam://rungameid/<id>" shortcuts
        for d in _data_dirs():
            for path in sorted(glob.glob(os.path.join(d, "applications", "**", "*.desktop"),
                                         recursive=True)):
                e = _parse(path)
                if not e or e.get("Type", "Application") != "Application" or not e.get("Name"):
                    continue
                visible = e.get("NoDisplay", "false") != "true" and e.get("Hidden") != "true"
                info = {"name": e["Name"], "icon": e.get("Icon"), "visible": visible}
                desktop_id = os.path.basename(path)[:-len(".desktop")].lower()
                exec_line = e.get("Exec", "")
                # Launchers like "steam steam://rungameid/..." say nothing about
                # which process is which, so they don't get the launcher's name.
                exec_key = None if "://" in exec_line else _exec_key(exec_line)
                m = re.search(r"steam://rungameid/(\d+)", exec_line)
                if m and visible:
                    self.steam.setdefault(m.group(1), dict(info, rank=0))
                # Lower rank = stronger evidence.
                keys = [(desktop_id, 0), (desktop_id.rsplit(".", 1)[-1], 0),
                        (e.get("StartupWMClass", "").lower(), 1),
                        (os.path.basename(e.get("TryExec", "")).lower(), 2), (exec_key, 3)]
                for k, rank in keys:
                    if not k:
                        continue
                    cur = self.entries.get(k)
                    # Earlier dirs (the user's own) win ties; a visible entry beats a hidden one.
                    if cur is None or (rank, not visible) < (cur["rank"], not cur["visible"]):
                        self.entries[k] = dict(info, rank=rank)

    def lookup(self, proc):
        """Return {"name", "icon", "visible"} for a process dict, or None."""
        for k in (proc.get("argv0", ""), proc.get("name", "")):
            k = k.lower()
            if k and k in self.entries:
                return self.entries[k]
        return None

    def lookup_steam(self, pid):
        """Steam tags game processes with SteamAppId; map that to the game's shortcut."""
        if not self.steam:
            return None
        try:
            with open(f"/proc/{pid}/environ", "rb") as f:
                env = f.read().split(b"\0")
        except OSError:
            return None
        for var in env:
            key, _, val = var.partition(b"=")
            if key in (b"SteamAppId", b"SteamGameId"):
                hit = self.steam.get(val.decode(errors="replace"))
                if hit:
                    return hit
        return None

    @staticmethod
    def is_wine_app(proc):
        n = (proc.get("argv0") or proc.get("name") or "").lower()
        return n.endswith(".exe") and n not in WINE_SERVICES
