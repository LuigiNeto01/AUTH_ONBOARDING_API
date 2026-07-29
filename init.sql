CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE IF NOT EXISTS users (
    email TEXT PRIMARY KEY,
    password_hash TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS clients (
    cnpj TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    address TEXT NOT NULL,
    color TEXT NOT NULL DEFAULT '#ffaa00',
    template_id TEXT NOT NULL DEFAULT 'default-onboarding'
);

CREATE TABLE IF NOT EXISTS templates (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    items TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS checklists (
    id TEXT PRIMARY KEY,
    client_cnpj TEXT NOT NULL REFERENCES clients(cnpj) ON DELETE CASCADE,
    title TEXT NOT NULL,
    items TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS checklist_files (
    id TEXT PRIMARY KEY,
    checklist_id TEXT NOT NULL REFERENCES checklists(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    object_key TEXT NOT NULL,
    content_type TEXT,
    field_key TEXT
);

INSERT INTO users (email, password_hash)
VALUES ('demo@onboarding.local', crypt('onboarding123', gen_salt('bf')))
ON CONFLICT (email) DO NOTHING;
