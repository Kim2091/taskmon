# Task Monitor

A dark, Windows Task Manager–style system monitor for Linux, built with
GTK 4 and libadwaita. It shows the same data as [btop++](https://github.com/aristocratos/btop),
laid out so it's easy to read.

## Features

**Processes**
- Sortable table: name, PID, user, status, CPU, memory, disk I/O, threads, nice, command line
- CPU, memory and disk cells are shaded by load, like Task Manager
- Tree view: processes nest under their parent; collapsed groups show totals for the whole group
- Filter by name, command, user or PID (Ctrl+F)
- End task (Delete), Kill (Shift+Delete), and other signals (STOP, CONT, HUP, INT, USR1, USR2).
  Processes owned by other users go through `pkexec`.

**Performance**
- **CPU**: overall graph with kernel time shaded, or one graph per logical processor (labels
  optional, shown on hover), clock speed, temperature and per-CCD temperatures, load average,
  context switches and interrupts per second, time breakdown, cache sizes
- **Memory**: usage graph, composition bar, swap, committed memory against the commit limit, cache, dirty, slab and more
- **Disks**: active time, read/write throughput, response time, temperature, mounts and free space
- **Network**: send/receive throughput, totals, addresses, link speed, errors and drops
- **GPUs**: NVIDIA (via `nvidia-smi`): usage, VRAM, video encode/decode, power, clocks, fan,
  P-state, PCIe link. AMD (via amdgpu sysfs): usage, VRAM, GTT, video codec, temperature, power, clock
- **Sensors**: every hwmon temperature and fan, with warning and critical limits

Settings (tree view, per-core view, core labels) are saved in `~/.config/taskmon/settings.json`.

## Requirements

- Python 3
- GTK 4 and libadwaita (1.4 or newer), with PyGObject and pycairo
- psutil

Optional:
- `nvidia-utils` (`nvidia-smi`) for NVIDIA GPU stats
- `pciutils` (`lspci`) for AMD GPU names
- `polkit` (`pkexec`) to signal other users' processes

On Arch:

```sh
sudo pacman -S python-gobject python-cairo python-psutil gtk4 libadwaita
```

## Running

```sh
python3 taskmon.py
```

## Installing

```sh
sudo make install             # installs to /usr
sudo make uninstall
make install PREFIX=~/.local  # per-user install
```
