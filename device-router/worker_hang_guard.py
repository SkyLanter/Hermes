"""Pure stall policy. All times are seconds and CPU is a percentage."""


def has_model_reply(text):
    return isinstance(text, str) and bool(text and text.strip() and "your request was not processed" not in text.lower())


def decide(*, now, last_activity, flag_s, kill_s, alive, cpu_percent, reply,
           replied=False, child_writing=False, hold_cycles=0, max_retries=2):
    """Count completed hang recoveries on the logical job, including adopted jobs.

    A hold cycle ends at the kill threshold, never on a warning or a poll.
    """
    if child_writing or not alive or replied or has_model_reply(reply):
        return "continue"
    if not isinstance(cpu_percent, (int, float)) or not 0 <= cpu_percent <= 1.0:
        return "continue"
    return stall_action(now - last_activity, flag_s, kill_s, hold_cycles, max_retries)


def stall_action(idle, flag_s, kill_s, hold_cycles, max_retries):
    """Shared thresholds for guarded jobs and activity-only worker reports."""
    if idle > kill_s:
        return "park" if hold_cycles >= max_retries else "kill_and_requeue"
    return "flag" if idle > flag_s else "continue"
