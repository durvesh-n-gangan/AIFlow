# ADR-002: Vector search behind a store seam, numpy by default

- **Status:** Accepted
- **Date:** 2026-11-18

## Context

Knowledge-base search embeds the query, then ranks every chunk of the knowledge
base by cosine similarity. Vectors are stored as `float32` BLOBs on `Chunk`, and
ranking is a numpy matrix product. AIFlow targets single-user and small-team
instances where a knowledge base holds thousands of chunks, not millions, and
it must run with zero extra infrastructure (SQLite, no separate vector database).

Re-reading and stacking every chunk on each search was the main cost, and there
was no clean way to swap in a real vector index for larger deployments.

## Decision

- Search goes through `knowledge_base.vector_store.get_store()`, which returns an
  object with `search(kb, query_vec, top_k, min_score) -> list[hit]`.
- The default is `NumpyStore`: an in-process LRU cache (16 knowledge bases) of
  the chunk matrix, keyed by `(kb.id, kb.created_at, index_version, dim)`.
  `index_version` is bumped on every ingest and document delete, so a stale
  matrix is never served; `created_at` guards against SQLite reusing the id of
  a deleted knowledge base.
- `AIFLOW["VECTOR_STORE"]` may name another backend by dotted path.
- Chunks and vectors stay in the relational database as the source of truth, so
  any backend can be rebuilt from them.

## Alternatives considered

- **Chroma / FAISS sidecar.** Faster at scale, but adds a process, a second
  data store to back up, and a consistency problem between the two stores.
- **pgvector only.** Excellent on Postgres, but it would make Postgres mandatory
  and break the zero-infra SQLite default.
- **No cache.** Simplest, but every search re-reads and re-stacks every chunk.

## Consequences

- Search stays O(chunks) per query; acceptable to roughly 100k chunks per
  knowledge base on one machine. Beyond that, write a pgvector backend.
- The cache is per process, so each gunicorn worker and the task worker warm
  their own copy; memory is bounded by the 16-entry LRU.
- A `PgVectorStore` is deliberately not shipped yet: it needs a Postgres test
  run with the `vector` extension, which CI does not provide today.
