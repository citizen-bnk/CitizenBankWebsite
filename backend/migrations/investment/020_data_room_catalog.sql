-- Drive links only. File bytes remain in Drive; each document version has its own record.
CREATE TABLE IF NOT EXISTS data_room_documents (
    id bigserial PRIMARY KEY,
    category_id integer REFERENCES data_room_categories(id),
    document_name text NOT NULL,
    document_group text NOT NULL,
    file_url text NOT NULL CHECK (file_url ~ '^https://(drive|docs)[.]google[.]com/'),
    source_file_id text UNIQUE,
    file_size bigint,
    uploaded_by text NOT NULL DEFAULT 'drive_inventory',
    uploaded_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    version text NOT NULL,
    is_current boolean NOT NULL DEFAULT false,
    status text NOT NULL DEFAULT 'review' CHECK (status IN ('review','active','archived','deleted')),
    visibility text NOT NULL DEFAULT 'investor' CHECK (visibility IN ('investor','admin')),
    description text,
    is_required_for_license boolean NOT NULL DEFAULT false
);
CREATE UNIQUE INDEX IF NOT EXISTS data_room_one_current_idx
    ON data_room_documents(document_group) WHERE is_current AND status='active';
CREATE INDEX IF NOT EXISTS data_room_catalog_idx ON data_room_documents(status,visibility,document_group);
CREATE TABLE IF NOT EXISTS data_room_access_logs (
    id bigserial PRIMARY KEY,
    user_id text NOT NULL,
    document_id bigint NOT NULL REFERENCES data_room_documents(id),
    access_reason text,
    ip_address text,
    user_agent text,
    accessed_at timestamptz NOT NULL DEFAULT now()
);
