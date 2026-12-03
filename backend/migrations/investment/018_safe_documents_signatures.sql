-- Reusable approved SAFE version and individually authorised electronic signing.
-- PDF and signature bytes live only in private object storage.
CREATE TABLE IF NOT EXISTS investor_safe_templates (
    template_key text NOT NULL,
    version integer NOT NULL,
    source_url text NOT NULL,
    source_sha256 text NOT NULL CHECK (source_sha256 ~ '^[a-f0-9]{64}$'),
    active boolean NOT NULL DEFAULT false,
    activated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(template_key, version)
);
CREATE UNIQUE INDEX IF NOT EXISTS investor_safe_one_active
    ON investor_safe_templates(template_key) WHERE active;
INSERT INTO investor_safe_templates(template_key,version,source_url,source_sha256,active)
VALUES ('new_subscription',2,'https://drive.google.com/file/d/1G2qZ12AYHcAlFiA1ctZOl5h6JKug_tdW/view',
    '8d4e40587da58e5d3b13e4d93c610a9ae297060fa77021684ab67e5822299cf2',true)
ON CONFLICT(template_key,version) DO NOTHING;

CREATE TABLE IF NOT EXISTS investor_signature_profiles (
    user_id text PRIMARY KEY REFERENCES user_profiles(user_id),
    storage_key text NOT NULL,
    image_sha256 text NOT NULL CHECK (image_sha256 ~ '^[a-f0-9]{64}$'),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS investor_safe_documents (
    id uuid PRIMARY KEY,
    subscription_id text NOT NULL REFERENCES share_subscriptions(subscription_id),
    version integer NOT NULL CHECK(version>0),
    template_key text NOT NULL,
    template_version integer NOT NULL,
    template_sha256 text NOT NULL,
    investor_user_id text NOT NULL REFERENCES user_profiles(user_id),
    prepared_by text NOT NULL,
    prepared_at timestamptz NOT NULL DEFAULT now(),
    storage_key text NOT NULL,
    data_sha256 text NOT NULL CHECK(data_sha256 ~ '^[a-f0-9]{64}$'),
    pdf_sha256 text NOT NULL CHECK(pdf_sha256 ~ '^[a-f0-9]{64}$'),
    status text NOT NULL DEFAULT 'awaiting_investor_signature'
        CHECK(status IN ('awaiting_investor_signature','investor_signed','superseded')),
    investor_signed_at timestamptz,
    signature_sha256 text,
    signed_storage_key text,
    signed_pdf_sha256 text,
    UNIQUE(subscription_id,version),
    FOREIGN KEY(template_key,template_version)
        REFERENCES investor_safe_templates(template_key,version)
);
CREATE INDEX IF NOT EXISTS investor_safe_documents_user_idx
    ON investor_safe_documents(investor_user_id,prepared_at DESC);
