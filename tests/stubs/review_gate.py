"""Test-only stand-in for the live `review_gate` module.

The shipped orchestrator.py imports a sibling `review_gate` that exists on the live host
but is not in this repo (see MANIFEST.txt: "sibling import, not present on this host").
These tests put this folder on PYTHONPATH so the real orchestrator.py can run end to end
with reviews disabled.
"""


def load_settings(path):
    return {"enabled": False, "reviewers": []}


def collect(plan, reviews_dir, stem_for, cfg):
    return None


def sticky(plan):
    return False


def reason(plan):
    return ""


def tick(plan, cfg, slot_busy=False, refuse=None, start_review=None):
    return "running"


def status_line(plan):
    return ""


def result_tag(plan, cfg):
    return "result"


def filter_reports(plan, reports, cfg, name=None):
    return reports
