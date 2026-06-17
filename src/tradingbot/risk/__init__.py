"""Risk package — T13+ (Section 2.5).

`position_sizer.py` and `limits.py` (T13) are pure (Section 2.2): no
network, clock reads, or env vars. `risk_manager.py` (validate(Signal) ->
ApprovedOrder|Veto, plus the watchdog) composes them with live
portfolio/broker state and is built alongside the execution layer
(T16-T21) — not yet present.
"""
from __future__ import annotations
