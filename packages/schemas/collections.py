"""Collection names, shared without dragging in a storage implementation.

These live in ``packages/schemas`` rather than in the store module so a
consumer can name a collection without importing an adapter. That matters for
``services/agents/``: the CI boundary check forbids agents from importing
``services.db`` or ``services.bus``, and importing the store merely to read a
string constant would defeat the rule while looking harmless.
"""

from __future__ import annotations

UNIVERSES = "universes"
FEATURES = "features"
RESIDUALS = "residuals"
ALERTS = "alerts"
REPORTS = "reports"
SESSIONS = "sessions"
DOCUMENTS = "documents"
NEWS = "news"

__all__ = [
    "ALERTS", "DOCUMENTS", "FEATURES", "NEWS",
    "REPORTS", "RESIDUALS", "SESSIONS", "UNIVERSES",
]
