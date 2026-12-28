"""Shared queue settle constant for the device-router and the orchestrator.

A queue file younger than QUEUE_SETTLE_S may still be syncing or waiting for the
dispatcher intake; anything older has been passed over by intake and is a stale
orphan. Both device-router/dispatcher.py and orchestrator/hyper_proactive.py import
this single value so their thresholds can never drift apart.
"""

QUEUE_SETTLE_S = 3.0
