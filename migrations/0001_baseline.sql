-- 0001 baseline: the schema as created by db_setup.py / ensure_runtime_schema() before migrations existed.
-- Fully idempotent so it can be recorded against existing databases without changing them.

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS crawl_sites (
    id SERIAL PRIMARY KEY,
    name VARCHAR(255) NOT NULL,
    url TEXT NOT NULL,
    description TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS crawl_pages (
        id SERIAL PRIMARY KEY,
        site_id INTEGER REFERENCES crawl_sites(id) ON DELETE CASCADE,
        url TEXT NOT NULL,
        title TEXT,
        content TEXT,
            summary TEXT,
            embedding vector({{EMBEDDING_DIM}}),
            metadata JSONB,
            content_hash TEXT,
            is_chunk BOOLEAN DEFAULT FALSE,
        chunk_index INTEGER,
        parent_id INTEGER REFERENCES crawl_pages(id) ON DELETE CASCADE,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );

-- Databases created by older versions may predate these columns; add them before any
-- index below refers to them.
ALTER TABLE crawl_pages ADD COLUMN IF NOT EXISTS metadata JSONB;
ALTER TABLE crawl_pages ADD COLUMN IF NOT EXISTS content_hash TEXT;
ALTER TABLE crawl_pages ADD COLUMN IF NOT EXISTS is_chunk BOOLEAN DEFAULT FALSE;
ALTER TABLE crawl_pages ADD COLUMN IF NOT EXISTS chunk_index INTEGER;
ALTER TABLE crawl_pages ADD COLUMN IF NOT EXISTS parent_id INTEGER REFERENCES crawl_pages(id) ON DELETE CASCADE;

CREATE TABLE IF NOT EXISTS user_preferences (
    id SERIAL PRIMARY KEY,
    user_id TEXT NOT NULL,
    preference_type TEXT NOT NULL,
    preference_value TEXT NOT NULL,
    context TEXT,
    confidence FLOAT CHECK (confidence >= 0 AND confidence <= 1),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    last_used TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    source_session TEXT,
    is_active BOOLEAN DEFAULT TRUE,
    metadata JSONB
);

CREATE INDEX IF NOT EXISTS idx_user_preferences_user_id ON user_preferences(user_id);
CREATE INDEX IF NOT EXISTS idx_user_preferences_type ON user_preferences(preference_type);
CREATE INDEX IF NOT EXISTS idx_user_preferences_last_used ON user_preferences(last_used);
CREATE INDEX IF NOT EXISTS idx_user_preferences_confidence ON user_preferences(confidence);

-- Created only when missing: existing deployments may carry an older signature,
-- and CREATE OR REPLACE cannot change a function's return type.
DO $guard$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = current_schema() AND p.proname = 'merge_preference_contexts'
    ) THEN
        EXECUTE $fn$
CREATE OR REPLACE FUNCTION merge_preference_contexts(old_context TEXT, new_context TEXT)
RETURNS TEXT
LANGUAGE plpgsql
AS $$
BEGIN
    IF old_context IS NULL THEN
        RETURN new_context;
    ELSIF new_context IS NULL THEN
        RETURN old_context;
    ELSE
        RETURN old_context || ' | ' || new_context;
    END IF;
END;
$$
$fn$;
    END IF;
END
$guard$;

-- Created only when missing: existing deployments may carry an older signature,
-- and CREATE OR REPLACE cannot change a function's return type.
DO $guard$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = current_schema() AND p.proname = 'update_user_preference'
    ) THEN
        EXECUTE $fn$
CREATE OR REPLACE FUNCTION update_user_preference(
    p_user_id TEXT,
    p_preference_type TEXT,
    p_preference_value TEXT,
    p_context TEXT,
    p_confidence FLOAT,
    p_source_session TEXT,
    p_metadata JSONB
)
RETURNS user_preferences
LANGUAGE plpgsql
AS $$
DECLARE
    v_preference user_preferences;
BEGIN
    -- Try to update existing preference
    UPDATE user_preferences
    SET
        confidence = GREATEST(confidence, p_confidence),
        context = merge_preference_contexts(context, p_context),
        last_used = CURRENT_TIMESTAMP,
        updated_at = CURRENT_TIMESTAMP,
        metadata = COALESCE(metadata, '{}'::jsonb) || COALESCE(p_metadata, '{}'::jsonb)
    WHERE
        user_id = p_user_id
        AND preference_type = p_preference_type
        AND preference_value = p_preference_value
    RETURNING * INTO v_preference;

    -- If no row was updated, insert new preference
    IF v_preference IS NULL THEN
        INSERT INTO user_preferences (
            user_id,
            preference_type,
            preference_value,
            context,
            confidence,
            source_session,
            metadata
        )
        VALUES (
            p_user_id,
            p_preference_type,
            p_preference_value,
            p_context,
            p_confidence,
            p_source_session,
            p_metadata
        )
        RETURNING * INTO v_preference;
    END IF;

    RETURN v_preference;
END;
$$
$fn$;
    END IF;
END
$guard$;

-- Created only when missing: existing deployments may carry an older signature,
-- and CREATE OR REPLACE cannot change a function's return type.
DO $guard$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = current_schema() AND p.proname = 'get_user_preferences'
    ) THEN
        EXECUTE $fn$
CREATE OR REPLACE FUNCTION get_user_preferences(
    p_user_id TEXT,
    p_min_confidence FLOAT DEFAULT 0.0,
    p_active_only BOOLEAN DEFAULT TRUE
)
RETURNS TABLE (
    id INTEGER,
    user_id TEXT,
    preference_type TEXT,
    preference_value TEXT,
    context TEXT,
    confidence FLOAT,
    created_at TIMESTAMP WITH TIME ZONE,
    updated_at TIMESTAMP WITH TIME ZONE,
    last_used TIMESTAMP WITH TIME ZONE,
    source_session TEXT,
    is_active BOOLEAN,
    metadata JSONB
)
LANGUAGE plpgsql
AS $$
BEGIN
    RETURN QUERY
    SELECT
        up.id,
        up.user_id,
        up.preference_type,
        up.preference_value,
        up.context,
        up.confidence,
        up.created_at,
        up.updated_at,
        up.last_used,
        up.source_session,
        up.is_active,
        up.metadata
    FROM user_preferences up
    WHERE
        up.user_id = p_user_id
        AND up.confidence >= p_min_confidence
        AND (NOT p_active_only OR up.is_active = TRUE)
    ORDER BY up.confidence DESC, up.last_used DESC;
END;
$$
$fn$;
    END IF;
END
$guard$;

-- Created only when missing: existing deployments may carry an older signature,
-- and CREATE OR REPLACE cannot change a function's return type.
DO $guard$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = current_schema() AND p.proname = 'match_page_embeddings'
    ) THEN
        EXECUTE $fn$
CREATE OR REPLACE FUNCTION match_page_embeddings(
    query_embedding VECTOR({{EMBEDDING_DIM}}),
    match_threshold FLOAT,
    match_count INT
)
RETURNS TABLE (
    id INTEGER,
    site_id INTEGER,
    url TEXT,
    title TEXT,
    content TEXT,
    summary TEXT,
    similarity FLOAT
)
LANGUAGE plpgsql
AS $$
BEGIN
    RETURN QUERY
    SELECT
        crawl_pages.id,
        crawl_pages.site_id,
        crawl_pages.url,
        crawl_pages.title,
        crawl_pages.content,
        crawl_pages.summary,
        1 - (crawl_pages.embedding <=> query_embedding) AS similarity
    FROM crawl_pages
    WHERE 1 - (crawl_pages.embedding <=> query_embedding) > match_threshold
    ORDER BY crawl_pages.embedding <=> query_embedding
    LIMIT match_count;
END;
$$
$fn$;
    END IF;
END
$guard$;

CREATE INDEX IF NOT EXISTS crawl_pages_embedding_idx ON crawl_pages
USING ivfflat (embedding vector_cosine_ops)
WITH (lists = 100);

CREATE INDEX IF NOT EXISTS idx_pages_site_id ON crawl_pages(site_id);
CREATE INDEX IF NOT EXISTS idx_pages_url ON crawl_pages(url);
CREATE INDEX IF NOT EXISTS idx_pages_parent_id ON crawl_pages(parent_id);
CREATE INDEX IF NOT EXISTS idx_pages_is_chunk ON crawl_pages(is_chunk);
CREATE INDEX IF NOT EXISTS idx_pages_content_hash ON crawl_pages(content_hash);

CREATE TABLE IF NOT EXISTS crawl_jobs (
    id SERIAL PRIMARY KEY,
    site_id INTEGER REFERENCES crawl_sites(id) ON DELETE CASCADE,
    url TEXT NOT NULL,
    status VARCHAR(32) NOT NULL DEFAULT 'queued',
    options JSONB,
    crawl4ai_task_id TEXT,
    pages_found INTEGER DEFAULT 0,
    pages_crawled INTEGER DEFAULT 0,
    chunks_created INTEGER DEFAULT 0,
    error TEXT,
    started_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    finished_at TIMESTAMP WITH TIME ZONE,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_crawl_jobs_site_id ON crawl_jobs(site_id);
CREATE INDEX IF NOT EXISTS idx_crawl_jobs_status ON crawl_jobs(status);
CREATE INDEX IF NOT EXISTS idx_crawl_jobs_updated_at ON crawl_jobs(updated_at DESC);

CREATE OR REPLACE FUNCTION update_updated_at_column()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = CURRENT_TIMESTAMP;
    RETURN NEW;
END;
$$ language 'plpgsql';

DROP TRIGGER IF EXISTS update_sites_updated_at ON crawl_sites;
CREATE TRIGGER update_sites_updated_at
BEFORE UPDATE ON crawl_sites
FOR EACH ROW
EXECUTE FUNCTION update_updated_at_column();

DROP TRIGGER IF EXISTS update_pages_updated_at ON crawl_pages;
CREATE TRIGGER update_pages_updated_at
BEFORE UPDATE ON crawl_pages
FOR EACH ROW
EXECUTE FUNCTION update_updated_at_column();

DROP TRIGGER IF EXISTS update_preferences_updated_at ON user_preferences;
CREATE TRIGGER update_preferences_updated_at
BEFORE UPDATE ON user_preferences
FOR EACH ROW
EXECUTE FUNCTION update_updated_at_column();

-- Formerly applied ad hoc in setup_database() / ensure_runtime_schema()
CREATE INDEX IF NOT EXISTS idx_crawl_pages_content_hash ON crawl_pages(content_hash);
-- Older setups ignored errors per statement, so databases with duplicate URLs may never have
-- received this index. Build it unique when possible; otherwise fall back to a plain index so
-- the rest of the migration chain (search_tsv, HNSW) still applies.
DO $uniq$
BEGIN
    IF to_regclass('idx_crawl_pages_url') IS NULL THEN
        IF EXISTS (SELECT 1 FROM crawl_pages GROUP BY url HAVING count(*) > 1) THEN
            RAISE WARNING 'crawl_pages has duplicate urls; creating non-unique idx_crawl_pages_url';
            CREATE INDEX idx_crawl_pages_url ON crawl_pages(url);
        ELSE
            CREATE UNIQUE INDEX idx_crawl_pages_url ON crawl_pages(url);
        END IF;
    END IF;
END
$uniq$;

CREATE TABLE IF NOT EXISTS chat_conversations (
    id SERIAL PRIMARY KEY,
    session_id VARCHAR(255) NOT NULL,
    user_id VARCHAR(255),
    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    role VARCHAR(50) NOT NULL,
    content TEXT NOT NULL,
    metadata JSONB
);
CREATE INDEX IF NOT EXISTS idx_chat_conversations_session_id ON chat_conversations(session_id);
CREATE INDEX IF NOT EXISTS idx_chat_conversations_user_id ON chat_conversations(user_id);
