-- Additive: immutable document versions and private filing status.
CREATE TABLE IF NOT EXISTS investor_subscription_references (
    subscription_id text PRIMARY KEY REFERENCES share_subscriptions(subscription_id),
    reference text NOT NULL UNIQUE CHECK (reference ~ '^CB[0-9]+(-[0-9]{2,})?$'),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS investor_signing_packs (
    id uuid PRIMARY KEY,
    subscription_id text NOT NULL REFERENCES share_subscriptions(subscription_id),
    version integer NOT NULL CHECK (version > 0),
    document_reference text NOT NULL,
    terms jsonb NOT NULL DEFAULT '{}'::jsonb,
    signer_subject text NOT NULL,
    requested_by text NOT NULL,
    source_hash text NOT NULL,
    status text NOT NULL CHECK (status IN ('awaiting_ceo','signed','filing','published','needs_review','superseded')),
    safe_key text NOT NULL, safe_hash text NOT NULL,
    certificate_key text NOT NULL, certificate_hash text NOT NULL,
    signed_safe_key text, signed_safe_hash text,
    signed_certificate_key text, signed_certificate_hash text,
    signature_hash text, signed_at timestamptz,
    drive_folder_id text, drive_safe_id text, drive_certificate_id text,
    drive_url text, last_issue text, created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE(subscription_id,version)
);
CREATE UNIQUE INDEX IF NOT EXISTS investor_signing_pack_active
    ON investor_signing_packs(subscription_id) WHERE status <> 'superseded';
