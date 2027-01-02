"""Cross-adapter content index; visibility always comes from the source document."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS knowledge_chunks (
 id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,source_id TEXT NOT NULL,ordinal INTEGER NOT NULL,
 text TEXT NOT NULL,page INTEGER,label TEXT NOT NULL,sha256 TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS knowledge_chunk_source ON knowledge_chunks(tenant_id,source_id,ordinal);
CREATE TABLE IF NOT EXISTS knowledge_terms (
 tenant_id TEXT NOT NULL,term TEXT NOT NULL,chunk_id TEXT NOT NULL REFERENCES knowledge_chunks(id) ON DELETE CASCADE,
 PRIMARY KEY(tenant_id,term,chunk_id));
CREATE INDEX IF NOT EXISTS knowledge_terms_lookup ON knowledge_terms(tenant_id,term,chunk_id);
"""
