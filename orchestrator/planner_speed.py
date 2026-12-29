#!/usr/bin/env python3
"""Planner speed-up helpers for orchestrator.py (stdlib only, sibling import).

Three things make a planner tick faster:
- TickCache: every file read in one tick goes through a stat-keyed cache, and the
  results directory is scanned ONCE per tick to resolve every brief stem (the old
  job_folder() rescanned it for every brief).
- TickTimer / finish_tick: measure each phase of a tick, log one TICK line and
  write orchestrator/tick-timing.json (last tick, 20-tick average, cache stats).
- inbox_backoff_seconds: short capped wait after a manager failure (2s base, 30s
  cap) instead of the old 60s doubling up to 16 minutes.
"""
import datetime, json, os, time
from pathlib import Path

TICK_HISTORY = 20
INBOX_BACKOFF_BASE_S = 2
INBOX_BACKOFF_MAX_S = 30
# Total window a failing handoff keeps retrying with the short waits before it is failed.
INBOX_RETRY_WINDOW_S = 1800


def inbox_backoff_seconds(tries):
    """Seconds before retrying a failed inbox instruction. Short and capped, never long."""
    tries = max(1, int(tries or 1))
    return min(INBOX_BACKOFF_MAX_S, INBOX_BACKOFF_BASE_S * 2 ** (tries - 1))


class TickCache:
    """Per-tick cache: each file is read and each directory scanned at most once per tick.

    Reads are keyed by (mtime_ns, size): a file whose mtime or size changed (and any file
    replaced by atomic_write, which changes mtime_ns) is re-read, and a deleted file reads as
    the default. A same-size rewrite within one filesystem timestamp quantum could still be
    served from the cache; a tick is short, and known writes call forget() to evict. stats
    counts scans, reads and hits so tests can prove the batching.
    """

    def __init__(self):
        self._json = {}
        self._text = {}
        self._settings = {}
        self._entries = {}
        self.stats = {"dir_scans": 0, "dir_hits": 0,
                      "json_reads": 0, "json_hits": 0,
                      "text_reads": 0, "text_hits": 0,
                      "settings_loads": 0, "settings_hits": 0}

    @staticmethod
    def _key(path):
        try:
            st = os.stat(path)
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def forget(self, path):
        """Drop every cached entry for one path (call after a known write)."""
        slot = str(Path(path))
        removed = False
        for table in (self._json, self._text, self._settings, self._entries):
            if table.pop(slot, None) is not None:
                removed = True
        return removed

    def read_json(self, path, default=None):
        path = Path(path)
        key = self._key(path)
        slot = str(path)
        mem = self._json.get(slot)
        if key is not None and mem is not None and mem[0] == key:
            self.stats["json_hits"] += 1
            return mem[1]
        if key is None:
            self._json.pop(slot, None)
            return default
        self.stats["json_reads"] += 1
        try:
            val = json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception:
            # Never cache a failed read or parse: a caller default is not the file's value.
            self._json.pop(slot, None)
            return default
        self._json[slot] = (key, val)
        return val

    def text(self, path):
        """Read UTF-8 text (errors replaced), cached by file identity."""
        path = Path(path)
        key = self._key(path)
        slot = str(path)
        mem = self._text.get(slot)
        if key is not None and mem is not None and mem[0] == key:
            self.stats["text_hits"] += 1
            return mem[1]
        if key is None:
            self._text.pop(slot, None)
            return ""
        self.stats["text_reads"] += 1
        val = path.read_text(encoding="utf-8", errors="replace")
        self._text[slot] = (key, val)
        return val

    def load_settings(self, path, loader):
        """Call review_gate.load_settings once per tick (reloads if the file changed)."""
        path = Path(path)
        key = self._key(path)
        slot = str(path)
        mem = self._settings.get(slot)
        if mem is not None and mem[0] == key:
            self.stats["settings_hits"] += 1
            return mem[1]
        self.stats["settings_loads"] += 1
        val = loader(path)
        self._settings[slot] = (key, val)
        return val

    def dir_entries(self, path):
        """Sorted (name, is_dir) entries of one directory, scanned once per tick."""
        path = Path(path)
        key = self._key(path)
        slot = str(path)
        mem = self._entries.get(slot)
        if mem is not None and mem[0] == key:
            self.stats["dir_hits"] += 1
            return mem[1]
        self.stats["dir_scans"] += 1
        try:
            entries = sorted((p.name, p.is_dir()) for p in path.iterdir())
        except OSError:
            entries = []
        self._entries[slot] = (key, entries)
        return entries

    def results_index(self, results_root, stems):
        """stem -> newest matching job folder (or None), from ONE scan of results_root.

        Same rule as job_folder(): folders whose name ends with '-' + stem, newest name wins.
        """
        results_root = Path(results_root)
        dirs = [name for name, is_dir in self.dir_entries(results_root) if is_dir]
        index = {}
        for stem in stems:
            suffix = "-" + str(stem)
            hits = [name for name in dirs if name.endswith(suffix)]
            index[stem] = (results_root / hits[-1]) if hits else None
        return index


class TickTimer:
    """Phase timer for one planner tick. mark(name) closes the previous phase."""

    def __init__(self):
        self._t0 = time.perf_counter()
        self._last = self._t0
        self.phases = {}
        self.order = []

    def mark(self, name):
        now = time.perf_counter()
        ms = (now - self._last) * 1000.0
        self._last = now
        self.phases[name] = round(self.phases.get(name, 0.0) + ms, 3)
        if name not in self.order:
            self.order.append(name)
        return ms

    def elapsed_ms(self):
        return round((time.perf_counter() - self._t0) * 1000.0, 3)

    def summary(self):
        return {"total_ms": self.elapsed_ms(),
                "phases_ms": {name: self.phases[name] for name in self.order}}


def format_tick_line(summary):
    phases = " ".join(f"{k}={v:.1f}ms" for k, v in (summary.get("phases_ms") or {}).items())
    line = f"TICK {float(summary.get('total_ms', 0.0)):.1f}ms {phases}".rstrip()
    if summary.get("avg_ms") is not None:
        line += f" (avg {float(summary['avg_ms']):.1f}ms over {len(summary.get('recent_ms') or [])})"
    cache = summary.get("cache")
    if cache:
        line += (f" reads={cache.get('json_reads', 0)}/{cache.get('text_reads', 0)}"
                 f" hits={cache.get('json_hits', 0) + cache.get('text_hits', 0)}"
                 f" scans={cache.get('dir_scans', 0)} settings={cache.get('settings_loads', 0)}")
    return line


def finish_tick(od, timer, log=None, cache=None):
    """Record one tick: append its time to tick-timing.json (20-tick window) and log a TICK line."""
    summary = timer.summary()
    if cache is not None:
        summary["cache"] = dict(cache.stats)
    summary["at"] = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    path = Path(od) / "tick-timing.json"
    recent = []
    ticks = 0
    try:
        old = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(old, dict):
            recent = [float(x) for x in (old.get("recent_ms") or []) if isinstance(x, (int, float))][-TICK_HISTORY:]
            ticks = int(old.get("ticks") or 0)
    except Exception:
        pass
    recent = (recent + [summary["total_ms"]])[-TICK_HISTORY:]
    summary["ticks"] = ticks + 1
    summary["recent_ms"] = recent
    summary["avg_ms"] = round(sum(recent) / len(recent), 3)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        summary["write_error"] = f"{type(exc).__name__}: {exc}"
        if log:
            log(f"TICK WRITE FAILED {type(exc).__name__}: {exc}")
    if log:
        log(format_tick_line(summary))
    return summary


def timed_tick(od, phases, log=None, cache=None):
    """Run (name, callable) phases in order under one TickTimer, then record the tick."""
    timer = TickTimer()
    try:
        for name, fn in phases:
            fn()
            timer.mark(name)
    finally:
        finish_tick(od, timer, log=log, cache=cache)
    return timer.summary()
