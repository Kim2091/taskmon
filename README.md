> **Moved:** this project now lives in [Kim2091/cachyos-tools](https://github.com/Kim2091/cachyos-tools/tree/main/taskmon), together with GPU Launcher, Task Monitor and Boxkeeper. This repo is archived.

# Task Monitor

A dark, Windows Task Manager–style system monitor for Linux, built with
GTK 4 and libadwaita. It shows the same data as [btop++](https://github.com/aristocratos/btop),
laid out so it's easy to read.

## Features

**Processes**
- Grouped like Task Manager: **Apps** (anything in your app menu, plus Wine/Steam games),
  **Background processes** and **System processes** (root, other users, kernel threads)
- Real app names and icons from your installed `.desktop` files; Steam games are recognised
  by their Steam app ID, and launcher wrappers are labelled by the app they run
  ("Fallout 4 · gamescope-wl")
- Tree view: child processes nest under their parent, several windows of one app fold into
  one row ("Dolphin (9)"), and collapsed rows show totals for the whole group
- Columns: Name, Status, CPU, Memory, Disk, GPU, GPU memory by default; PID, User, Threads,
  Nice and Command from the ⋮ menu. Status only shows states worth noticing (running,
  suspended, waiting for disk, zombie)
- CPU, memory, disk and GPU cells are shaded by load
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
- **GPUs**: NVIDIA (via `nvidia-smi` and NVML): usage, VRAM, video encode/decode, power, clocks,
  fan, P-state, PCIe link. AMD (via amdgpu sysfs): usage, VRAM, GTT, video codec, temperature,
  power, clock
- **GPU memory by process**: a bar showing which processes hold VRAM, and a table with each
  process's GPU usage and memory and End task / Kill buttons to free it. NVIDIA lists every
  process; AMD lists your own processes (from DRM fdinfo)
- **Power**: draw of the CPU and each graphics card, a total, and average, peak and energy used
  since the app opened. The CPU figure comes from RAPL when readable (root-only on most
  distros), otherwise from the socket power an AMD integrated GPU's driver reports, or zenpower.
  The total is measured by a monitoring power supply (Corsair, NZXT) or, on a laptop, the
  battery; without one it adds up the CPU and GPUs, which leaves out the rest of the system
- **Sensors**: every hwmon temperature and fan, with warning and critical limits

Settings (tree view, visible columns, expanded sections, per-core view, core labels) are saved in `~/.config/taskmon/settings.json`.

## Requirements

- Python 3
- GTK 4 and libadwaita (1.4 or newer), with PyGObject and pycairo
- psutil

Optional:
- `nvidia-utils` (`nvidia-smi`, `libnvidia-ml`) for NVIDIA GPU stats and per-process VRAM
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
