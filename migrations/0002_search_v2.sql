-- 0002 search v2: HNSW vector index, stored full-text column with GIN, duplicate index cleanup.

-- Duplicate btree indexes (each column was indexed twice under two naming schemes).
DROP INDEX IF EXISTS idx_pages_site_id;
DROP INDEX IF EXISTS idx_pages_parent_id;
DROP INDEX IF EXISTS idx_pages_is_chunk;
DROP INDEX IF EXISTS idx_pages_url;            -- covered by UNIQUE idx_crawl_pages_url
DROP INDEX IF EXISTS idx_pages_content_hash;

CREATE INDEX IF NOT EXISTS idx_crawl_pages_site_id ON crawl_pages(site_id);
CREATE INDEX IF NOT EXISTS idx_crawl_pages_parent_id ON crawl_pages(parent_id);
CREATE INDEX IF NOT EXISTS idx_crawl_pages_is_chunk ON crawl_pages(is_chunk);

-- IVFFlat built on a small or empty table has poor recall and never re-clusters.
-- HNSW needs no training data and stays accurate as rows are added.
DROP INDEX IF EXISTS crawl_pages_embedding_idx;
CREATE INDEX IF NOT EXISTS crawl_pages_embedding_hnsw
    ON crawl_pages USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);

-- Keyword search used to run to_tsvector() over every row per query.
-- Title is weighted above body; body is capped to stay under the 1 MB tsvector limit.
ALTER TABLE crawl_pages
    ADD COLUMN IF NOT EXISTS search_tsv tsvector
    GENERATED ALWAYS AS (
        setweight(to_tsvector('english', coalesce(title, '')), 'A') ||
        setweight(to_tsvector('english', left(coalesce(content, ''), 200000)), 'B')
    ) STORED;
CREATE INDEX IF NOT EXISTS idx_crawl_pages_search_tsv ON crawl_pages USING gin (search_tsv);

-- Conversation history is always read per session in time order.
CREATE INDEX IF NOT EXISTS idx_chat_conversations_session_ts
    ON chat_conversations(session_id, timestamp);

ANALYZE crawl_pages;
