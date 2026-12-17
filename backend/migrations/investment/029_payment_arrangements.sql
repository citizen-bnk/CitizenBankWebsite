-- Payment arrangements and withdrawal cases. No existing holding is changed.
CREATE TABLE IF NOT EXISTS investment_withdrawal_policy (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    jurisdiction text NOT NULL,
    calendar_from date NOT NULL,
    calendar_through date NOT NULL CHECK (calendar_through >= calendar_from),
    holidays date[] NOT NULL DEFAULT '{}',
    notice_template text NOT NULL,
    agreement_template text NOT NULL,
    version integer NOT NULL CHECK (version > 0),
    approved_by text NOT NULL,
    approved_at timestamptz NOT NULL DEFAULT now()
);
-- migrate:step
CREATE TABLE IF NOT EXISTS investment_payment_arrangements (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    subscription_id text NOT NULL REFERENCES share_subscriptions(subscription_id),
    investor_user_id text NOT NULL,
    agreement_reference text NOT NULL,
    subscription_total numeric(18,2) NOT NULL,
    status text NOT NULL DEFAULT 'active' CHECK (status IN
      ('active','notice_queued','notice_served','agreement_pending','signed','withdrawn','cancelled')),
    agreed_at date NOT NULL,
    agreed_total numeric(18,2) NOT NULL CHECK (agreed_total > 0),
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    policy_snapshot jsonb,
    notice_storage_key text, notice_sha256 text,
    notice_queued_at timestamptz, planned_service_on date, served_on date, service_evidence text,
    rectify_by date, agreement_storage_key text, agreement_sha256 text,
    signed_storage_key text, signed_sha256 text, signed_at timestamptz,
    signature_sha256 text, resolution_reference text, withdrawn_at timestamptz,
    cancelled_reason text
);
-- migrate:step
CREATE UNIQUE INDEX IF NOT EXISTS investment_arrangement_current
    ON investment_payment_arrangements(subscription_id) WHERE status<>'cancelled';
-- migrate:step
CREATE TABLE IF NOT EXISTS investment_arrangement_instalments (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    arrangement_id uuid NOT NULL REFERENCES investment_payment_arrangements(id),
    sequence integer NOT NULL CHECK (sequence > 0),
    due_on date NOT NULL,
    amount numeric(18,2) NOT NULL CHECK (amount > 0),
    UNIQUE(arrangement_id, sequence)
);
