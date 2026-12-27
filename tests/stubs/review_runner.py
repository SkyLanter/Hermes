"""Test-only stand-in for the review_runner API orchestrator.py expects (busy/unsupported/launch).

The shipped review_runner.py on main does not export these yet, so the planner tests load this
module as `review_runner` only while importing orchestrator, then restore sys.modules.
"""


def busy(reviews_dir):
    return False


def unsupported(cfg, reviewer):
    return None


def launch(od, plan, folders):
    return None
