-- Enable pgvector and trigram extensions on PostgreSQL container startup.
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
