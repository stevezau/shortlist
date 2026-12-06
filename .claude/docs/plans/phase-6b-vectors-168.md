# Phase 6b: #168, vector search over the library

Spec: issue #168 and the "Phase 6" section of `ai-modernisation-plan.md`. Status: draft. Starts only after
Phase 3's long-running harness is on `dev`.

Owner decision (2026-12-06): core only (sqlite-vec, FTS5, RRF, pluggable embedder). Qdrant, the cross-encoder
reranker and ALS/EASE stay on #168 as follow-ups.

Owner decision (2026-12-06): the binary LLM judge moves here from 6a. It grades the judged query set
("is this result relevant to this query / this person?"), Claude labels and the owner audits 30, and it must
reach TPR and TNR of at least 80% on a held-out half with at least 15 failures. This is part of 6b's "Done
when". Haiku on the owner's key; ask before each paid batch.

## Shape

An experiment on its own branch. Nothing ships unless the scoreboard says so, and then only behind a setting
that defaults off.

- **Data, off-repo.** Library metadata and per-person watch history exported from a DB copy to a folder
  outside the repo. Frozen split: each person's most recent discoveries held out. Gap counts (no summary,
  no TMDB id, duplicates).
- **Embedder, pluggable.** One small protocol in the engine (`embed(texts) -> vectors`), with 2–3 open CPU
  models behind it. Embeddings cached by content hash. Nothing about a person leaves the machine.
- **Index.** Exact search as the reference, then sqlite-vec. FTS5 (BM25) for keywords. Hybrid by
  reciprocal rank fusion (RRF: add up 1/(60+rank) from each list).
- **Scoring.** `shortlist/engine/eval/replay.py` with a vector candidate source as a new arm, run by Phase 3's
  harness (one arm per session, a progress file, a JSON feature list). Metrics: hit rate on held-out
  discoveries, nDCG@10 and recall@100 on a judged query set, CPU time, disk size, image size.
- **Arms.** Today's TMDB-similar baseline, BM25, vector, hybrid. All without the AI pick step, so they cost $0.
  An AI-pick arm is optional and asked for separately.
- **Decision.** A ship / don't-ship summary in chat, with the scoreboard kept outside the repo. If it ships: an Alembic migration for the
  vector table, a setting defaulting off, and the image size measured.

## Tests

- Embedder protocol and cache: same text, same hash, no re-embed.
- RRF: a hand-checked fusion of two short ranked lists.
- sqlite-vec and exact search agree on a small synthetic library.
- The vector source never reads another person's history (privacy lens).

## Cost

- Embeddings and the no-AI arms: $0, CPU time only.
- An AI-pick arm: ~5.3k tokens per case; 138 cases ≈ 0.75M tokens, about $3–10 per arm. Asked for first.
