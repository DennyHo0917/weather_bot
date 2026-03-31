"""Compatibility wrapper for the legacy weather trading stack.

The active rewrite lives under `pm_path_arb.temperature.*`.
This module remains only to keep the old weather entrypoints runnable while
the new engine is built in parallel.
"""

from pm_path_arb.app.legacy_weather_stack import LivePolymarketStack, build_live_polymarket_stack

__all__ = [
    "LivePolymarketStack",
    "build_live_polymarket_stack",
]
