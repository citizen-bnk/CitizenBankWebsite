-- Reviewed structure from CD-COR-02.4 (working draft, September 2026).
-- This is a catalogue of proposed slots, never an appointment or CBL approval.
CREATE TABLE IF NOT EXISTS licensing_positions (
  code text PRIMARY KEY,
  title text NOT NULL,
  position_group text NOT NULL CHECK (position_group IN ('board','committee','executive','control','support')),
  reports_to text REFERENCES licensing_positions(code),
  functional_reports_to text REFERENCES licensing_positions(code),
  slots smallint NOT NULL DEFAULT 1 CHECK (slots > 0),
  phase text NOT NULL,
  independent_required boolean NOT NULL DEFAULT false,
  cbl_review_required boolean NOT NULL DEFAULT false,
  source_reference text NOT NULL,
  status text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','approved','retired')),
  updated_at timestamptz NOT NULL DEFAULT now()
);

INSERT INTO licensing_positions(code,title,position_group,reports_to,slots,phase,independent_required,cbl_review_required,source_reference) VALUES
 ('board_chair','Chair of the Board','board',NULL,1,'existing',false,true,'CD-COR-02.4'),
 ('board_director','Director','board',NULL,1,'existing',false,true,'CD-COR-02.4'),
 ('independent_ned','Independent non-executive director','board',NULL,3,'before_submission',true,true,'CD-COR-02.4'),
 ('company_secretary','Company Secretary','support','board_chair',1,'before_submission',false,true,'CD-COR-02.4'),
 ('ceo','Chief Executive Officer','executive','board_chair',1,'existing',false,true,'CD-COR-02.4'),
 ('deputy_ceo','Deputy Chief Executive Officer','executive','ceo',1,'before_commencement',false,true,'CD-COR-02.4'),
 ('cfo','Chief Financial Officer','executive','ceo',1,'before_submission',false,true,'CD-COR-02.4'),
 ('coo','Chief Operating Officer','executive','ceo',1,'before_submission',false,true,'CD-COR-02.4'),
 ('cio','Chief Information Officer','executive','ceo',1,'before_commencement',false,true,'CD-COR-02.4'),
 ('chief_credit_officer','Chief Credit Officer','executive','ceo',1,'before_commencement',false,true,'CD-COR-02.4'),
 ('cro','Chief Risk Officer','control','ceo',1,'before_submission',false,true,'CD-COR-02.4'),
 ('compliance_mlro','Chief Compliance Officer / MLRO','control','ceo',1,'before_submission',false,true,'CD-COR-02.4'),
 ('chief_internal_auditor','Chief Internal Auditor','control','ceo',1,'before_submission',false,true,'CD-COR-02.4'),
 ('audit_committee_chair','Audit Committee Chair','committee','board_chair',1,'before_submission',true,true,'CD-COR-02.4'),
 ('risk_committee_chair','Risk Committee Chair','committee','board_chair',1,'before_submission',true,true,'CD-COR-02.4'),
 ('credit_committee_chair','Credit Committee Chair','committee','board_chair',1,'before_submission',false,true,'CD-COR-02.4'),
 ('governance_committee_chair','Governance, Nominations and Remuneration Committee Chair','committee','board_chair',1,'before_submission',true,true,'CD-COR-02.4'),
 ('finance_manager','Finance Manager','support','cfo',1,'before_commencement',false,false,'CD-COR-02.4'),
 ('treasury_manager','Treasury Manager','support','cfo',1,'before_commencement',false,false,'CD-COR-02.4'),
 ('operations_manager','Operations Manager','support','coo',1,'before_commencement',false,false,'CD-COR-02.4'),
 ('customer_service_lead','Customer Service Lead','support','coo',1,'before_commencement',false,false,'CD-COR-02.4'),
 ('agent_network_manager','Agent and Kiosk Network Manager','support','coo',1,'before_commencement',false,false,'CD-COR-02.4'),
 ('it_systems_manager','IT Systems Manager','support','cio',1,'before_commencement',false,false,'CD-COR-02.4'),
 ('information_security_officer','Information Security Officer','control','cio',1,'before_commencement',false,false,'CD-COR-02.4'),
 ('credit_analysts','Credit Analysts','support','chief_credit_officer',1,'first_year',false,false,'CD-COR-02.4'),
 ('collections_recoveries','Collections and Recoveries','support','chief_credit_officer',1,'first_year',false,false,'CD-COR-02.4'),
 ('hr_manager','Human Resources Manager','support','ceo',1,'before_commencement',false,false,'CD-COR-02.4'),
 ('legal_counsel','Legal Counsel','support','ceo',1,'before_commencement',false,false,'CD-COR-02.4')
ON CONFLICT (code) DO NOTHING;

UPDATE licensing_positions SET functional_reports_to='risk_committee_chair'
WHERE code IN ('cro','compliance_mlro') AND functional_reports_to IS NULL;
UPDATE licensing_positions SET functional_reports_to='audit_committee_chair'
WHERE code='chief_internal_auditor' AND functional_reports_to IS NULL;

CREATE TABLE IF NOT EXISTS licensing_candidates (
  id uuid PRIMARY KEY,
  person_id uuid NOT NULL REFERENCES platform.person(id),
  position_code text NOT NULL REFERENCES licensing_positions(code),
  status text NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed','collecting','under_review','ready_for_decision','withdrawn','approved_for_appointment')),
  rationale text,
  nominated_by text NOT NULL,
  nominated_at timestamptz NOT NULL DEFAULT now(),
  consented_at timestamptz,
  reviewed_by text,
  reviewed_at timestamptz,
  review_note text,
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(person_id,position_code)
);
CREATE INDEX IF NOT EXISTS licensing_candidates_person_idx ON licensing_candidates(person_id);

CREATE TABLE IF NOT EXISTS licensing_candidate_answers (
  candidate_id uuid NOT NULL REFERENCES licensing_candidates(id),
  field_code text NOT NULL,
  value jsonb NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY(candidate_id,field_code)
);

CREATE TABLE IF NOT EXISTS licensing_candidate_documents (
  id uuid PRIMARY KEY,
  candidate_id uuid NOT NULL REFERENCES licensing_candidates(id),
  document_type text NOT NULL,
  storage_key text NOT NULL,
  filename text NOT NULL,
  media_type text NOT NULL,
  status text NOT NULL DEFAULT 'submitted' CHECK (status IN ('submitted','accepted','needs_correction')),
  uploaded_by text NOT NULL,
  uploaded_at timestamptz NOT NULL DEFAULT now(),
  reviewed_by text,
  reviewed_at timestamptz,
  review_note text
);
CREATE INDEX IF NOT EXISTS licensing_candidate_documents_candidate_idx ON licensing_candidate_documents(candidate_id);
