"""Test-only stand-in for the live `review_gate` sibling module (not shipped in this repo).

Tests put tests/planner_stubs on sys.path so orchestrator.py imports this instead.
Counts load_settings calls so tests can prove settings are loaded once per tick.
"""
CALLS = {"load_settings": 0, "collect": 0, "tick": 0, "filter_reports": 0}


def reset():
    for k in CALLS:
        CALLS[k] = 0


def load_settings(path):
    CALLS["load_settings"] += 1
    return {"enabled": False, "reviewers": []}


def collect(plan, reviews_dir, stem_for, cfg):
    CALLS["collect"] += 1
    return None


def sticky(plan):
    return False


def reason(plan):
    return ""


def tick(plan, cfg, slot_busy=False, refuse=None, start_review=None):
    CALLS["tick"] += 1
    return "running"


def status_line(plan):
    return ""


def result_tag(plan, cfg):
    return "result"


def filter_reports(plan, reports, cfg, name=None):
    CALLS["filter_reports"] += 1
    return reports
