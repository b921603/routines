# slots-state (orphan branch)

Dedicated runtime coordination state for `eudic_slots.py` v4 (`upload_slots` v2).
- Per-account state files live under `slots/{acct}.json` (`slots/main.json`, `slots/fleet6591.json`, ...).
- Supports both `slot` mode (single-segment claims for daily/external engines) and `lease` mode (coarse 20m shift leases for backfill).
- Compacted weekly back to 1 orphan commit by `slots-gc.yml` when all accounts have 0 active slots/leases.
- Never merge this branch into `main`.
