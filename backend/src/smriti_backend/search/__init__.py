"""Search over meetings: retrieval chunks built by the worker's `index` stage,
found by keyword (Postgres full-text + trigrams, across Devanagari and Roman
spellings) and by meaning (bge-m3 embeddings in pgvector), fused with
reciprocal rank fusion. Permissions are part of every query (rule 4)."""
