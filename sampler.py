"""Collects system data once per second on a background thread.

Uses the same sources btop++ reads: /proc and psutil for CPU, memory,
disks, network and processes; hwmon for sensors; nvidia-smi and amdgpu
sysfs for GPUs.
"""
import glob
import os
import re
import socket
import subprocess
import threading
import time

import psutil


def _read(path, default=None):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return default


def _num(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- static info

def cpu_static():
    model = "CPU"
    for line in (_read("/proc/cpuinfo", "") or "").splitlines():
        if line.startswith("model name"):
            model = line.split(":", 1)[1].strip()
            break
    # Cache sizes, summed over unique caches (e.g. two L3s on dual-CCD chips).
    seen = {}
    for idx in glob.glob("/sys/devices/system/cpu/cpu[0-9]*/cache/index[0-9]*"):
        level = _read(idx + "/level")
        shared = _read(idx + "/shared_cpu_list")
        ctype = _read(idx + "/type")
        size = _read(idx + "/size", "0K")
        mult = {"K": 1024, "M": 1024 ** 2}.get(size[-1:], 1)
        try:
            b = int(size.rstrip("KM")) * mult
        except ValueError:
            continue
        seen[(level, ctype, shared)] = b
    caches = {}
    for (level, _t, _s), b in seen.items():
        caches[level] = caches.get(level, 0) + b
    sockets = len({_read(p) for p in glob.glob(
        "/sys/devices/system/cpu/cpu[0-9]*/topology/physical_package_id")}) or 1
    freq = psutil.cpu_freq()
    return {
        "model": model,
        "cores": psutil.cpu_count(logical=False),
        "threads": psutil.cpu_count(),
        "sockets": sockets,
        "max_mhz": freq.max if freq else None,
        "min_mhz": freq.min if freq else None,
        "caches": caches,
    }


def _parent_disks(devname):
    real = os.path.realpath(f"/sys/class/block/{devname}")
    if os.path.exists(real + "/partition"):
        return [os.path.basename(os.path.dirname(real))]
    slaves = glob.glob(real + "/slaves/*")
    if slaves:
        out = []
        for s in slaves:
            out += _parent_disks(os.path.basename(s))
        return out
    return [devname]


def list_disks():
    out = []
    for name in sorted(os.listdir("/sys/block")):
        if name.startswith(("loop", "ram", "zram", "sr", "dm-", "md", "fd")):
            continue
        base = f"/sys/block/{name}"
        rot = _read(base + "/queue/rotational") == "1"
        kind = "HDD" if rot else ("NVMe SSD" if name.startswith("nvme") else "SSD")
        if "/usb" in os.path.realpath(base) or _read(base + "/removable") == "1":
            kind = "USB drive"
        model = _read(base + "/device/model") or name
        size = int(_read(base + "/size", "0")) * 512
        if size == 0:
            continue
        temp = (glob.glob(base + "/device/hwmon*/temp1_input")
                + glob.glob(base + "/device/device/hwmon/hwmon*/temp1_input")
                + glob.glob(base + "/device/hwmon/hwmon*/temp1_input"))
        out.append({"name": name, "model": model.strip(), "kind": kind,
                    "size": size, "temp_path": temp[0] if temp else None})
    return out


# ---------------------------------------------------------------- GPUs

class NvidiaReader:
    FIELDS = ["index", "name", "utilization.gpu", "utilization.memory",
              "memory.used", "memory.total", "temperature.gpu", "power.draw",
              "power.limit", "clocks.gr", "clocks.mem", "clocks.max.gr",
              "fan.speed", "utilization.encoder", "utilization.decoder",
              "pstate", "driver_version", "pcie.link.gen.current",
              "pcie.link.width.current"]

    def __init__(self):
        self.latest = {}
        self.lock = threading.Lock()
        self.proc = None
        try:
            self.proc = subprocess.Popen(
                ["nvidia-smi", "--query-gpu=" + ",".join(self.FIELDS),
                 "--format=csv,noheader,nounits", "-lms", "1000"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                bufsize=1)
        except OSError:
            return
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        for line in self.proc.stdout:
            parts = [p.strip() for p in line.split(",")]
            if len(parts) != len(self.FIELDS):
                continue
            d = dict(zip(self.FIELDS, parts))
            with self.lock:
                self.latest[d["index"]] = d

    def read(self):
        with self.lock:
            rows = [self.latest[k] for k in sorted(self.latest)]
        out = []
        for d in rows:
            n = lambda k: _num(d[k])
            out.append({
                "id": "nvidia" + d["index"], "vendor": "NVIDIA", "name": d["name"],
                "util": n("utilization.gpu"), "mem_ctrl": n("utilization.memory"),
                "vram_used": (n("memory.used") or 0) * 1024 ** 2,
                "vram_total": (n("memory.total") or 0) * 1024 ** 2,
                "temp": n("temperature.gpu"), "power": n("power.draw"),
                "power_limit": n("power.limit"), "clock": n("clocks.gr"),
                "mem_clock": n("clocks.mem"), "max_clock": n("clocks.max.gr"),
                "fan": n("fan.speed"), "enc": n("utilization.encoder"),
                "dec": n("utilization.decoder"), "pstate": d["pstate"],
                "driver": d["driver_version"],
                "pcie": f"Gen {d['pcie.link.gen.current']} x{d['pcie.link.width.current']}",
            })
        return out

    def stop(self):
        if self.proc:
            self.proc.terminate()


def _lspci_name(slot):
    try:
        out = subprocess.run(["lspci", "-s", slot], capture_output=True,
                             text=True, timeout=2).stdout.strip()
        name = out.split(": ", 1)[1] if ": " in out else ""
        brackets = re.findall(r"\[([^\]]+)\]", name)
        if brackets and brackets[-1] != "AMD/ATI":
            return "AMD " + brackets[-1]
        return name.replace("Advanced Micro Devices, Inc. ", "").strip() or "AMD GPU"
    except (OSError, subprocess.SubprocessError):
        return "AMD GPU"


class AmdReader:
    def __init__(self):
        self.cards = []
        for card in sorted(glob.glob("/sys/class/drm/card[0-9]*")):
            if "-" in os.path.basename(card):
                continue
            dev = card + "/device"
            if _read(dev + "/vendor") != "0x1002" or not os.path.exists(dev + "/gpu_busy_percent"):
                continue
            hw = glob.glob(dev + "/hwmon/hwmon*")
            slot = os.path.basename(os.path.realpath(dev))
            self.cards.append({"dev": dev, "hwmon": hw[0] if hw else None,
                               "name": _lspci_name(slot),
                               "id": "amd" + os.path.basename(card)})

    def read(self):
        out = []
        for c in self.cards:
            dev, hw = c["dev"], c["hwmon"]
            g = lambda p: _num(_read(p))
            power = None
            if hw:
                power = g(hw + "/power1_average") or g(hw + "/power1_input")
            out.append({
                "id": c["id"], "vendor": "AMD", "name": c["name"],
                "util": g(dev + "/gpu_busy_percent"),
                "vcn": g(dev + "/vcn_busy_percent"),
                "vram_used": g(dev + "/mem_info_vram_used") or 0,
                "vram_total": g(dev + "/mem_info_vram_total") or 0,
                "gtt_used": g(dev + "/mem_info_gtt_used") or 0,
                "gtt_total": g(dev + "/mem_info_gtt_total") or 0,
                "temp": (g(hw + "/temp1_input") or 0) / 1000 if hw else None,
                "power": power / 1e6 if power else None,
                "clock": (g(hw + "/freq1_input") or 0) / 1e6 if hw else None,
            })
        return out


# ---------------------------------------------------------------- sampler

class Sampler:
    def __init__(self, callback, interval=1.0):
        self.callback = callback
        self.interval = interval
        self.cpu = cpu_static()
        self.disks = list_disks()
        self.nvidia = NvidiaReader()
        self.amd = AmdReader()
        self._stop = threading.Event()
        self._prev = None
        self._proc_prev = {}
        self._proc_static = {}
        self._mounts = {}
        self._mounts_age = 0
        self.ncpu = psutil.cpu_count() or 1
        psutil.cpu_percent(percpu=True)
        psutil.cpu_times_percent()

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()

    def stop(self):
        self._stop.set()
        self.nvidia.stop()

    def _loop(self):
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                data = self.sample()
            except Exception as e:  # keep the UI alive if one source breaks
                import traceback
                traceback.print_exc()
                data = None
            if data is not None:
                self.callback(data)
            self._stop.wait(max(0.05, self.interval - (time.monotonic() - t0)))

    # ------------------------------------------------------------ pieces

    def _mount_map(self):
        if self._mounts_age > 0:
            self._mounts_age -= 1
            return self._mounts
        self._mounts_age = 5
        m = {}
        seen_dev = set()
        for p in sorted(psutil.disk_partitions(all=False), key=lambda p: len(p.mountpoint)):
            dev = os.path.basename(os.path.realpath(p.device))
            if dev in seen_dev or not p.device.startswith("/dev/"):
                continue
            seen_dev.add(dev)
            try:
                u = psutil.disk_usage(p.mountpoint)
            except OSError:
                continue
            for disk in _parent_disks(dev):
                m.setdefault(disk, []).append({
                    "mount": p.mountpoint, "fs": p.fstype,
                    "used": u.used, "total": u.total})
        self._mounts = m
        return m

    def _meminfo(self):
        d = {}
        for line in (_read("/proc/meminfo", "") or "").splitlines():
            k, _, v = line.partition(":")
            parts = v.split()
            if parts:
                d[k] = int(parts[0]) * (1024 if len(parts) > 1 else 1)
        return d

    def _temps(self):
        try:
            return psutil.sensors_temperatures()
        except Exception:
            return {}

    def _processes(self, dt, now):
        procs = []
        seen = set()
        threads_total = 0
        for p in psutil.process_iter():
            pid = p.pid
            try:
                with p.oneshot():
                    ctime = p.create_time()
                    st = self._proc_static.get(pid)
                    if st is None or st["ctime"] != ctime:
                        try:
                            cmd = " ".join(" ".join(p.cmdline()).split())
                        except psutil.AccessDenied:
                            cmd = ""
                        try:
                            user = p.username()
                        except (psutil.AccessDenied, KeyError):
                            user = "?"
                        st = {"ctime": ctime, "name": p.name(), "cmd": cmd,
                              "user": user, "ppid": p.ppid()}
                        self._proc_static[pid] = st
                    ct = p.cpu_times()
                    cpu_t = ct.user + ct.system
                    rss = p.memory_info().rss
                    status = p.status()
                    nthreads = p.num_threads()
                    nice = p.nice()
                    try:
                        io = p.io_counters()
                        io_rw = (io.read_bytes, io.write_bytes)
                    except (psutil.AccessDenied, AttributeError):
                        io_rw = None
            except (psutil.NoSuchProcess, psutil.ZombieProcess):
                continue
            except psutil.AccessDenied:
                continue
            seen.add(pid)
            threads_total += nthreads
            prev = self._proc_prev.get(pid)
            cpu = 0.0
            disk = None
            if prev and prev[0] == ctime and dt > 0:
                cpu = max(0.0, (cpu_t - prev[1]) / dt * 100 / self.ncpu)
                if io_rw and prev[2]:
                    disk = max(0, (io_rw[0] - prev[2][0]) + (io_rw[1] - prev[2][1])) / dt
            elif io_rw:
                disk = 0.0
            self._proc_prev[pid] = (ctime, cpu_t, io_rw)
            procs.append({
                "pid": pid, "ppid": st["ppid"], "name": st["name"],
                "cmd": st["cmd"], "user": st["user"], "status": status,
                "threads": nthreads, "nice": nice, "cpu": cpu, "mem": rss,
                "disk": disk, "start": ctime,
            })
        for pid in list(self._proc_prev):
            if pid not in seen:
                del self._proc_prev[pid]
                self._proc_static.pop(pid, None)
        return procs, threads_total

    def sample(self):
        now = time.monotonic()
        prev = self._prev
        dt = (now - prev["t"]) if prev else 0

        # CPU
        per = psutil.cpu_percent(percpu=True)
        ctp = psutil.cpu_times_percent()
        freqs = psutil.cpu_freq(percpu=True) or []
        stats = psutil.cpu_stats()
        temps = self._temps()
        cpu_temp, ccd_temps = None, {}
        for chip in ("k10temp", "coretemp", "zenpower", "cpu_thermal"):
            for s in temps.get(chip, []):
                if s.label in ("Tctl", "Tdie", "Package id 0", "") and cpu_temp is None:
                    cpu_temp = s.current
                elif s.label.startswith("Tccd"):
                    ccd_temps[s.label] = s.current
        if cpu_temp is None and temps.get("k10temp"):
            cpu_temp = temps["k10temp"][0].current
        procs, threads_total = self._processes(dt, now)
        cpu = {
            "total": sum(per) / len(per) if per else 0,
            "per": per,
            "freq_per": [f.current for f in freqs],
            "freq": (sum(f.current for f in freqs) / len(freqs)) if freqs else None,
            "times": {k: getattr(ctp, k, 0.0) for k in
                      ("user", "nice", "system", "idle", "iowait", "irq",
                       "softirq", "steal", "guest")},
            "load": os.getloadavg(),
            "temp": cpu_temp, "ccd_temps": ccd_temps,
            "procs": len(procs), "threads": threads_total,
            "uptime": time.time() - psutil.boot_time(),
            "ctx": stats.ctx_switches, "irq": stats.interrupts,
        }
        cpu["kernel"] = cpu["times"]["system"] + cpu["times"]["irq"] + cpu["times"]["softirq"]
        if prev and dt > 0:
            cpu["ctx_rate"] = (stats.ctx_switches - prev["cpu"]["ctx"]) / dt
            cpu["irq_rate"] = (stats.interrupts - prev["cpu"]["irq"]) / dt
        else:
            cpu["ctx_rate"] = cpu["irq_rate"] = 0

        # Memory
        mi = self._meminfo()
        total = mi.get("MemTotal", 1)
        avail = mi.get("MemAvailable", 0)
        mem = {
            "total": total, "available": avail, "free": mi.get("MemFree", 0),
            "used": total - avail,
            "cached": mi.get("Cached", 0) + mi.get("SReclaimable", 0),
            "buffers": mi.get("Buffers", 0), "shared": mi.get("Shmem", 0),
            "slab": mi.get("Slab", 0), "dirty": mi.get("Dirty", 0),
            "writeback": mi.get("Writeback", 0),
            "committed": mi.get("Committed_AS", 0),
            "commit_limit": mi.get("CommitLimit", 0),
            "swap_total": mi.get("SwapTotal", 0),
            "swap_used": mi.get("SwapTotal", 0) - mi.get("SwapFree", 0),
            "swap_cached": mi.get("SwapCached", 0),
            "page_tables": mi.get("PageTables", 0),
            "kernel_stack": mi.get("KernelStack", 0),
            "hugepages": mi.get("HugePages_Total", 0),
        }

        # Disks
        io = psutil.disk_io_counters(perdisk=True) or {}
        mounts = self._mount_map()
        disks = {}
        for d in self.disks:
            name = d["name"]
            c = io.get(name)
            if c is None:
                continue
            entry = dict(d)
            entry.update({"read_total": c.read_bytes, "write_total": c.write_bytes,
                          "raw": c, "mounts": mounts.get(name, []),
                          "busy": 0.0, "read": 0.0, "write": 0.0, "resp": 0.0})
            if d["temp_path"]:
                t = _num(_read(d["temp_path"]))
                entry["temp"] = t / 1000 if t is not None else None
            pc = prev["disks"].get(name, {}).get("raw") if prev else None
            if pc and dt > 0:
                busy_ms = getattr(c, "busy_time", 0) - getattr(pc, "busy_time", 0)
                entry["busy"] = min(100.0, busy_ms / (dt * 1000) * 100)
                entry["read"] = (c.read_bytes - pc.read_bytes) / dt
                entry["write"] = (c.write_bytes - pc.write_bytes) / dt
                ops = (c.read_count - pc.read_count) + (c.write_count - pc.write_count)
                tm = (c.read_time - pc.read_time) + (c.write_time - pc.write_time)
                entry["resp"] = tm / ops if ops else 0.0
            disks[name] = entry

        # Network
        nio = psutil.net_io_counters(pernic=True)
        nstats = psutil.net_if_stats()
        naddrs = psutil.net_if_addrs()
        nets = {}
        for name, c in nio.items():
            st = nstats.get(name)
            physical = os.path.exists(f"/sys/class/net/{name}/device")
            if name == "lo" or not st:
                continue
            if not physical and (not st.isup or name.startswith(
                    ("veth", "docker", "br-", "virbr", "vnet"))):
                continue
            wireless = os.path.exists(f"/sys/class/net/{name}/wireless")
            addrs = naddrs.get(name, [])
            entry = {
                "name": name, "up": 0.0, "down": 0.0,
                "sent": c.bytes_sent, "recv": c.bytes_recv,
                "isup": st.isup, "speed": st.speed, "mtu": st.mtu,
                "kind": "Wi-Fi" if wireless else ("Ethernet" if physical else "Virtual"),
                "ipv4": [a.address for a in addrs if a.family == socket.AF_INET],
                "ipv6": [a.address.split("%")[0] for a in addrs if a.family == socket.AF_INET6],
                "mac": next((a.address for a in addrs if a.family == psutil.AF_LINK), ""),
                "errin": c.errin, "errout": c.errout,
                "dropin": c.dropin, "dropout": c.dropout,
            }
            p = prev["nets"].get(name) if prev else None
            if p and dt > 0:
                entry["up"] = max(0, c.bytes_sent - p["sent"]) / dt
                entry["down"] = max(0, c.bytes_recv - p["recv"]) / dt
            nets[name] = entry

        gpus = self.nvidia.read() + self.amd.read()

        fans = {}
        try:
            fans = psutil.sensors_fans()
        except Exception:
            pass

        data = {"t": now, "cpu": cpu, "mem": mem, "disks": disks, "nets": nets,
                "gpus": gpus, "procs": procs, "temps": temps, "fans": fans,
                "cpu_static": self.cpu}
        self._prev = data
        return data
