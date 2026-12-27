"""Real-RAM gate for device-router workers: 92% of real RAM plus a 1.2 GB free reserve.

Both workers (NUC 2 and NUC 3) use ONE gate: a worker may take a job only while its real
physical-memory reading is under 92.0% AND at least 1.2 GB of real free RAM is left.
The reading comes from the OS (GlobalMemoryStatusEx on Windows, /proc/meminfo on Linux),
never from an estimate, a pending projection or the old 76% figure.

Worker side: worker.py --report merges worker_report_fields() into its JSON report so the
dispatcher sees real mem_free_gb / ram_total_gb (and the exact byte counts).
Dispatcher side: gate_from_report(rep) applies gate_decision() to the live reading.
"""
import ctypes
import math
import sys

RAM_GATE_MAX = 92.0     # percent of real physical RAM: no launch at or above this
RAM_RESERVE_GB = 1.2    # free physical RAM that must stay available at the gate (GiB)
GIB = 1024 ** 3
BOUNDARY_EPS = 1e-9     # float tolerance so exact 1.2 GB / 92% boundaries do not flip


def _read_bytes_windows():
    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
    m = MEMORYSTATUSEX()
    m.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
        return None
    total, avail = int(m.ullTotalPhys), int(m.ullAvailPhys)
    if total <= 0:
        return None
    return total, avail


def _read_bytes_linux():
    try:
        vals = {}
        with open("/proc/meminfo", "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if ":" not in line:
                    continue
                k, v = line.split(":", 1)
                parts = v.split()
                if parts:
                    vals[k.strip()] = int(parts[0]) * 1024
        total = vals.get("MemTotal")
        avail = vals.get("MemAvailable")
        if not total:
            return None
        return int(total), int(max(0, avail or 0))
    except Exception:
        return None


def _read_real_bytes():
    """(total_bytes, avail_bytes) from the OS, or None. Never raises."""
    try:
        if sys.platform.startswith("win"):
            return _read_bytes_windows()
        if sys.platform.startswith("linux"):
            return _read_bytes_linux()
    except Exception:
        pass
    return None


def read_real_memory():
    """Real physical memory now as a dict, or None if the OS cannot be read.

    Keys: ram (used percent, 2 dp), ram_total_gb, mem_free_gb (3 dp), ram_total_bytes, mem_free_bytes.
    """
    got = _read_real_bytes()
    if not got:
        return None
    total, avail = got
    if total <= 0:
        return None
    avail = max(0, min(avail, total))
    used = total - avail
    return {
        "ram": round(100.0 * used / total, 2),
        "ram_total_gb": round(total / GIB, 3),
        "mem_free_gb": round(avail / GIB, 3),
        "ram_total_bytes": int(total),
        "mem_free_bytes": int(avail),
    }


def worker_report_fields():
    """Fields worker.py --report merges in so the dispatcher sees real free memory. {} if unreadable."""
    mem = read_real_memory()
    if not mem:
        return {}
    return {
        "ram": mem["ram"],
        "ram_total_gb": mem["ram_total_gb"],
        "mem_free_gb": mem["mem_free_gb"],
        "ram_total_bytes": mem["ram_total_bytes"],
        "mem_free_bytes": mem["mem_free_bytes"],
    }


def _num(x):
    """Finite non-negative float, or None."""
    if x is None or isinstance(x, bool):
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v) or v < 0:
        return None
    return v


def report_memory(rep):
    """(ram_pct, free_gb, total_gb) from a worker report dict; missing values are None."""
    if not isinstance(rep, dict):
        return None, None, None
    ram_pct = _num(rep.get("ram"))
    total_gb = _num(rep.get("ram_total_gb"))
    if total_gb is None:
        tb = _num(rep.get("ram_total_bytes"))
        if tb is not None:
            total_gb = tb / GIB
    free_gb = _num(rep.get("mem_free_gb"))
    if free_gb is None:
        fb = _num(rep.get("mem_free_bytes"))
        if fb is not None:
            free_gb = fb / GIB
    if free_gb is None and total_gb is not None and ram_pct is not None:
        free_gb = total_gb * max(0.0, 100.0 - ram_pct) / 100.0
    return ram_pct, free_gb, total_gb


def gate_decision(ram_pct, mem_free_gb=None, ram_total_gb=None,
                  gate_pct=RAM_GATE_MAX, reserve_gb=RAM_RESERVE_GB):
    """(ok, reason) for one worker reading: ok only while ram < 92% and free >= 1.2 GB.

    Boundaries: exactly 92.0% blocks (>= gate); exactly 1.2 GB free is allowed (>= floor).
    """
    ram = _num(ram_pct)
    if ram is None:
        return False, "invalid RAM reading"
    if ram >= gate_pct:
        return False, f"RAM {ram}% >= {gate_pct}%"
    free = _num(mem_free_gb)
    if free is None and mem_free_gb is not None and not isinstance(mem_free_gb, bool):
        try:
            raw = float(mem_free_gb)
            if math.isfinite(raw) and raw < 0:
                free = 0.0  # a corrupt negative free reading must never skip the reserve
        except (TypeError, ValueError):
            pass
    total = _num(ram_total_gb)
    if free is None and total is not None:
        free = total * max(0.0, 100.0 - ram) / 100.0
    if free is not None and free < reserve_gb - BOUNDARY_EPS:
        return False, f"free RAM {free:.2f} GB < {reserve_gb} GB reserve"
    return True, "ok"


def gate_from_report(rep):
    """Apply the gate to a worker report dict (real memory fields, or ram + ram_total_gb)."""
    if not isinstance(rep, dict):
        return False, "offline"
    ram_pct, free_gb, total_gb = report_memory(rep)
    return gate_decision(ram_pct, free_gb, total_gb)
