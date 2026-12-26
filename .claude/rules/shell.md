---
paths:
  - "**/*.sh"
---

# Shell Scripting Guidelines

- Start with `#!/bin/bash` and `set -euo pipefail`. The exception is `docker/entrypoint.sh`: POSIX `sh -eu`, for
  the slim image.
- `scripts/ci_already_green.sh` must fail closed: every doubt prints `green=false`, so keep its checks inside
  `if` conditions where `-e` cannot cut them short.
