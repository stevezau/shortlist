#!/usr/bin/env python3
"""Fetch the small model that turns a title's description into numbers (`shortlist/engine/library/embedder.py`).

    python scripts/fetch_model.py [dest]     # default: .model/

Standard library only, so the image can run it before anything is installed. The files are pinned to one revision
and checked by size and sha256; files already right are left alone.
"""

from __future__ import annotations

import hashlib
import sys
import time
import urllib.request
from pathlib import Path

_REVISION = "4262131b32c3182bd06e67e92ae69d7bd66e0c5c"
_BASE = f"https://huggingface.co/MongoDB/mdbr-leaf-ir/resolve/{_REVISION}/"
# path in the repository -> (size, sha256)
_FILES = {
    "onnx/model_quantized.onnx": (220597, "8c08cb4ecc00bad721b117a85738c537ceb9b85b3eedc52d9c6906fddaa55718"),
    "onnx/model_quantized.onnx_data": (22954752, "e77ea96a124230e23e5bac8e26c3ffe5410154973d8635673fa0220b06c13f8b"),
    "tokenizer.json": (711661, "da0e79933b9ed51798a3ae27893d3c5fa4a201126cef75586296df9b4d2c62a0"),
}
_ATTEMPTS = 5
_NOTICE = f"""This folder holds mdbr-leaf-ir by MongoDB, built on snowflake-arctic-embed-m-v1.5 by Snowflake.
https://huggingface.co/MongoDB/mdbr-leaf-ir (revision {_REVISION})
Licensed under the Apache License, Version 2.0: https://www.apache.org/licenses/LICENSE-2.0
"""


def _is_right(path: Path, size: int, sha256: str) -> bool:
    if not path.is_file() or path.stat().st_size != size:
        return False
    return hashlib.sha256(path.read_bytes()).hexdigest() == sha256


def _fetch(source: str, path: Path, size: int, sha256: str) -> None:
    part = path.with_name(path.name + ".part")
    for attempt in range(1, _ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(_BASE + source, timeout=60) as response, part.open("wb") as out:
                while chunk := response.read(1 << 20):
                    out.write(chunk)
            if not _is_right(part, size, sha256):
                raise ValueError("the download does not match its size and sha256")
            part.replace(path)
            return
        except (OSError, ValueError) as e:
            part.unlink(missing_ok=True)
            if attempt == _ATTEMPTS:
                raise
            print(f"{source}: {e}; trying again ({attempt} of {_ATTEMPTS})", file=sys.stderr)
            time.sleep(2**attempt)


def main(argv: list[str]) -> int:
    dest = Path(argv[0] if argv else ".model")
    dest.mkdir(parents=True, exist_ok=True)
    for source, (size, sha256) in _FILES.items():
        path = dest / Path(source).name
        if not _is_right(path, size, sha256):
            _fetch(source, path, size, sha256)
            print(f"fetched {path}")
    (dest / "NOTICE").write_text(_NOTICE)
    print(f"the model is in {dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
