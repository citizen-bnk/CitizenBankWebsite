-- Controlled investor contact, reminder, delegation and beneficiary records.
-- migrate:step
ALTER TABLE investor_profiles
    ADD COLUMN IF NOT EXISTS communications_suspended_at timestamptz,
    ADD COLUMN IF NOT EXISTS communications_suspension_reason text,
    ADD COLUMN IF NOT EXISTS communications_suspended_by text;

ALTER TABLE email_queue
    ADD COLUMN IF NOT EXISTS communication_scope text NOT NULL DEFAULT 'general';

UPDATE email_queue SET communication_scope='investor'
WHERE communication_scope='general' AND (
    dedupe_key LIKE 'unpaid-subscription-reminder:%'
    OR dedupe_key LIKE 'share-payment-reminder:%'
    OR dedupe_key LIKE 'subscription:%'
    OR dedupe_key LIKE 'investor-invitation:%'
    OR dedupe_key LIKE 'investor-engagement:%'
    OR dedupe_key LIKE 'ceo-pack-delivery:%'
    OR dedupe_key LIKE 'invitation-setup:%'
    OR dedupe_key LIKE 'invite-recovery:%'
    OR created_by IN ('subscription_reminders','investor_engagement','investment_documents')
);

CREATE TABLE IF NOT EXISTS subscription_payment_reminder_controls (
    subscription_id text PRIMARY KEY REFERENCES share_subscriptions(subscription_id) ON DELETE CASCADE,
    enabled boolean NOT NULL DEFAULT false,
    sent_count integer NOT NULL DEFAULT 0 CHECK (sent_count BETWEEN 0 AND 2),
    cycle integer NOT NULL DEFAULT 1 CHECK (cycle > 0),
    last_sent_at timestamptz,
    enabled_by text,
    enabled_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS investor_beneficiaries (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    person_id uuid NOT NULL REFERENCES investor_profiles(person_id) ON DELETE CASCADE,
    full_name text NOT NULL,
    identity_type text CHECK (identity_type IN ('national_id','passport','unknown')),
    identity_number text,
    nationality text,
    relationship text,
    is_self boolean NOT NULL DEFAULT false,
    profile_status text NOT NULL DEFAULT 'needs_information'
        CHECK (profile_status IN ('ready','needs_information','inactive')),
    created_by text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK (identity_number IS NULL OR length(identity_number) <= 100),
    CHECK (nationality IS NULL OR length(nationality) <= 100)
);
CREATE UNIQUE INDEX IF NOT EXISTS investor_beneficiaries_one_self_idx
    ON investor_beneficiaries(person_id) WHERE is_self;
CREATE INDEX IF NOT EXISTS investor_beneficiaries_person_idx
    ON investor_beneficiaries(person_id, created_at);

CREATE TABLE IF NOT EXISTS investor_dossier_documents (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    person_id uuid NOT NULL REFERENCES investor_profiles(person_id) ON DELETE CASCADE,
    document_kind text NOT NULL CHECK (document_kind IN
        ('cessation_evidence','share_admin_mandate','beneficiary_identity','other')),
    beneficiary_id uuid REFERENCES investor_beneficiaries(id) ON DELETE SET NULL,
    filename text NOT NULL,
    content_type text NOT NULL,
    file_size_bytes integer NOT NULL CHECK(file_size_bytes BETWEEN 1 AND 10485760),
    storage_key text NOT NULL UNIQUE,
    uploaded_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS shareholder_admin_mandates (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    person_id uuid NOT NULL REFERENCES investor_profiles(person_id) ON DELETE CASCADE,
    delegated_user_id text NOT NULL,
    reason text NOT NULL,
    status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','revoked','expired')),
    evidence_document_id uuid REFERENCES investor_dossier_documents(id) ON DELETE SET NULL,
    appointed_by text NOT NULL,
    appointed_at timestamptz NOT NULL DEFAULT now(),
    revoked_by text,
    revoked_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS shareholder_admin_mandate_one_active_idx
    ON shareholder_admin_mandates(person_id) WHERE status='active';
CREATE INDEX IF NOT EXISTS investor_dossier_documents_person_idx
    ON investor_dossier_documents(person_id, created_at DESC);

-- Self is the initial default beneficiary record. Unknown identity fields remain blank for confirmation.
INSERT INTO investor_beneficiaries(person_id,full_name,identity_type,identity_number,nationality,
    relationship,is_self,profile_status,created_by)
SELECT DISTINCT i.person_id,
    coalesce(nullif(trim(u.full_name),''),nullif(trim(p.display_name),''),'Shareholder'),
    CASE WHEN nullif(trim(u.id_number),'') IS NULL THEN 'unknown' ELSE 'national_id' END,
    nullif(trim(u.id_number),''), nullif(trim(u.nationality),''), 'Self — initial record', true,
    CASE WHEN nullif(trim(u.id_number),'') IS NOT NULL AND nullif(trim(u.nationality),'') IS NOT NULL
        THEN 'ready' ELSE 'needs_information' END, 'system:shareholder-self-beneficiary-seed'
FROM cap_table_working_records c
JOIN investor_profiles i ON i.person_id=c.person_id AND i.entity_type='person'
JOIN platform.person p ON p.id=i.person_id
LEFT JOIN user_profiles u ON u.user_id=i.provider_subject
WHERE c.kind='member_register' AND c.person_id IS NOT NULL
  AND coalesce(c.reconciliation_status,'') NOT IN ('excluded','withdrawn')
ON CONFLICT (person_id) WHERE is_self DO UPDATE SET
    full_name=CASE WHEN investor_beneficiaries.full_name='Shareholder' THEN EXCLUDED.full_name ELSE investor_beneficiaries.full_name END,
    identity_type=CASE WHEN investor_beneficiaries.identity_number IS NULL THEN EXCLUDED.identity_type ELSE investor_beneficiaries.identity_type END,
    identity_number=coalesce(investor_beneficiaries.identity_number,EXCLUDED.identity_number),
    nationality=coalesce(investor_beneficiaries.nationality,EXCLUDED.nationality),
    profile_status=CASE WHEN investor_beneficiaries.profile_status='needs_information'
        AND EXCLUDED.profile_status='ready' THEN 'ready' ELSE investor_beneficiaries.profile_status END,
    updated_at=now();

-- Shareholder accounts can be authoritative even when a legacy register row has not yet
-- been linked to the canonical person_id. Add their self record without replacing any
-- existing beneficiary information.
INSERT INTO investor_beneficiaries(person_id,full_name,identity_type,identity_number,nationality,
    relationship,is_self,profile_status,created_by)
SELECT DISTINCT i.person_id,
    coalesce(nullif(trim(u.full_name),''),nullif(trim(p.display_name),''),'Shareholder'),
    CASE WHEN nullif(trim(u.id_number),'') IS NULL THEN 'unknown' ELSE 'national_id' END,
    nullif(trim(u.id_number),''),nullif(trim(u.nationality),''),'Self — initial record',true,
    CASE WHEN nullif(trim(u.id_number),'') IS NOT NULL AND nullif(trim(u.nationality),'') IS NOT NULL
        THEN 'ready' ELSE 'needs_information' END,'system:shareholder-self-beneficiary-role-seed'
FROM investor_profiles i
JOIN platform.person p ON p.id=i.person_id
LEFT JOIN user_profiles u ON u.user_id=i.provider_subject
WHERE i.entity_type='person' AND i.provider_subject IS NOT NULL
  AND EXISTS(SELECT 1 FROM user_roles ur JOIN roles r ON r.id=ur.role_id
      WHERE ur.user_id=i.provider_subject AND r.role_name='shareholder')
ON CONFLICT (person_id) WHERE is_self DO NOTHING;
