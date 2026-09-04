# Dashboard

Served as a single self-contained page — no build step, no Node toolchain.

`scripts/dev.py` serves this directory on `WEB_PORT` (default 3000) with
Python's `http.server`; the page talks to the API on port 8000.

It is intentionally dependency-free: Node/npm are not required to run the
system. A Next.js variant can be added later without changing the API.

## Rules this page follows

- **Never invent a number.** Any metric the API returns as `null` renders as an
  em dash with the reason, never as `0`. There is no `Math.random()` anywhere.
- **Degraded looks degraded.** The banner appears when the LLM is in offline
  mock mode, when the router has failed over, when alerts have been dropped, or
  when events were dropped past the lateness budget.
- **Empty states are instructions.** "No drift events yet" prints the detector's
  actual progress (`AAPL: 118/160 residuals buffered`) and the command to
  inject one.
