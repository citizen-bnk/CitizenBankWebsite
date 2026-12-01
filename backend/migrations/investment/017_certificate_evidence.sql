-- Document classification is separate from payment confirmation and SAFE conversion.
-- Original bytes live in private object storage, never in this table.
CREATE TABLE IF NOT EXISTS investor_certificate_evidence (
    evidence_key text PRIMARY KEY,
    person_id uuid NOT NULL REFERENCES platform.person(id),
    reference text NOT NULL,
    filename text NOT NULL,
    source_kind text NOT NULL CHECK(source_kind IN ('dossier','email')),
    source_url text NOT NULL,
    source_sha256 text NOT NULL CHECK(source_sha256 ~ '^[a-f0-9]{64}$'),
    storage_key text NOT NULL,
    stamp_status text NOT NULL CHECK(stamp_status IN ('stamped','unstamped')),
    sample_required boolean NOT NULL,
    match_status text NOT NULL CHECK(match_status IN ('matched','historical_version','review')),
    email_evidence jsonb NOT NULL DEFAULT '[]'::jsonb,
    review_note text NOT NULL,
    evidence jsonb NOT NULL,
    reviewed_at timestamptz NOT NULL DEFAULT now(),
    CHECK(sample_required=(stamp_status='unstamped'))
);
CREATE INDEX IF NOT EXISTS investor_certificate_person_reference_idx
    ON investor_certificate_evidence(person_id,reference);
