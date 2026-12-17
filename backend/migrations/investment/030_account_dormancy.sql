-- Restrictions require an individually documented legal review. No records are seeded.
CREATE TABLE IF NOT EXISTS investment_account_restrictions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    arrangement_id uuid NOT NULL REFERENCES investment_payment_arrangements(id),
    user_id text NOT NULL REFERENCES user_profiles(user_id),
    beneficiary_id uuid REFERENCES investor_beneficiaries(id),
    legal_review_reference text NOT NULL,
    approved_by text NOT NULL,
    status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','requested','released')),
    request_reason text, requested_at timestamptz, review_note text, reviewed_by text, reviewed_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE(arrangement_id,user_id)
);
-- migrate:step
CREATE INDEX IF NOT EXISTS investment_account_restrictions_active
    ON investment_account_restrictions(user_id) WHERE status IN ('active','requested');
