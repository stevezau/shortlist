"""The process that runs the model: `python -m shortlist.engine.library.embed_worker <model_dir>`.

Reads one JSON line, ``{"texts": [...]}``, from stdin and writes one JSON line per batch to stdout, a list of
base64 vectors, so the caller saves as it goes and notices at once when this process dies.
"""

from __future__ import annotations

import base64
import json
import os
import sys

_BATCH = 16
_DIMENSIONS = 256


def main(model_dir: str) -> None:
    os.nice(10)
    import numpy as np
    import onnxruntime
    from tokenizers import Tokenizer

    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = 2 if (os.cpu_count() or 1) > 2 else 1
    options.inter_op_num_threads = 1
    session = onnxruntime.InferenceSession(
        os.path.join(model_dir, "model_quantized.onnx"), options, providers=["CPUExecutionProvider"]
    )
    # tokenizer.json already truncates at 128 tokens.
    tokenizer = Tokenizer.from_file(os.path.join(model_dir, "tokenizer.json")).compile()
    texts = json.loads(sys.stdin.readline())["texts"]
    for start in range(0, len(texts), _BATCH):
        encodings = tokenizer.encode_batch(texts[start : start + _BATCH], padding=None)
        width = max(len(encoding.ids) for encoding in encodings)
        feed = {
            name: np.array(
                [values + [0] * (width - len(values)) for values in (getattr(e, field) for e in encodings)], np.int64
            )
            for name, field in (
                ("input_ids", "ids"),
                ("attention_mask", "attention_mask"),
                ("token_type_ids", "type_ids"),
            )
        }
        vectors = np.asarray(session.run(["sentence_embedding"], feed)[0])[:, :_DIMENSIONS]
        vectors = vectors / np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-12)
        line = [base64.b64encode(vector.astype("<f2").tobytes()).decode("ascii") for vector in vectors]
        print(json.dumps(line), flush=True)


if __name__ == "__main__":
    main(sys.argv[1])
