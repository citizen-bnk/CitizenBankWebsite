-- One bounded, opt-out capable reminder sequence per email address.
CREATE TABLE IF NOT EXISTS investor_engagement_state (
    email text PRIMARY KEY,
    user_id text,
    invitation_id bigint,
    phase text NOT NULL CHECK(phase IN ('invitation','setup','profile')),
    message_count integer NOT NULL DEFAULT 0 CHECK(message_count BETWEEN 0 AND 3),
    next_due_at timestamptz NOT NULL,
    last_queued_at timestamptz,
    paused_until timestamptz,
    stopped_at timestamptz,
    stop_reason text,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS investor_engagement_due_idx
    ON investor_engagement_state(next_due_at) WHERE stopped_at IS NULL;

CREATE TABLE IF NOT EXISTS investor_profile_questions (
    user_id text PRIMARY KEY REFERENCES user_profiles(user_id),
    shown_date date,
    shown_count integer NOT NULL DEFAULT 0,
    snoozed_until timestamptz,
    suppressed_fields text[] NOT NULL DEFAULT '{}',
    updated_at timestamptz NOT NULL DEFAULT now()
);
