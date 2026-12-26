---
paths:
  - "**/*.py"
---

# Python Conventions

- Log with `from loguru import logger`, never stdlib `logging`.
- Imports are absolute (`from shortlist...`).
- Public APIs get Google-style docstrings (Args, Returns, Raises).
- No silent failures or drops: log what is discarded.
- A new module goes in the folder for its area (`engine/rows/`, `services/runs/`), named without repeating the
  folder: `rows/pools.py`, not `row_pools.py`. Its tests go in the same folder under `tests/unit/`.
