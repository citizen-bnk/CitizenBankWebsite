-- migrate:step
CREATE TABLE IF NOT EXISTS platform.person_merge (
    source_id uuid PRIMARY KEY REFERENCES platform.person(id),
    target_id uuid NOT NULL REFERENCES platform.person(id),
    actor text NOT NULL, reason text NOT NULL, merged_at timestamptz NOT NULL DEFAULT now(),
    CHECK(source_id<>target_id)
);
