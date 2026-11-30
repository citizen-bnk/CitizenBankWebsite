-- Additive content controls. Existing published records retain their public audience.
-- migrate:step
CREATE TABLE IF NOT EXISTS achievements (
 id serial PRIMARY KEY,title text NOT NULL,description text NOT NULL,achievement_date date NOT NULL,
 category text NOT NULL DEFAULT 'milestone',image_url text,display_order integer NOT NULL DEFAULT 0,
 is_published boolean NOT NULL DEFAULT false,created_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now(),created_by text
);
-- migrate:step
ALTER TABLE achievements ADD COLUMN IF NOT EXISTS visibility text NOT NULL DEFAULT 'public'
 CHECK(visibility IN ('public','authenticated','investors','board','staff'));
ALTER TABLE achievements ADD COLUMN IF NOT EXISTS date_precision text NOT NULL DEFAULT 'day' CHECK(date_precision IN ('day','month','year'));
ALTER TABLE achievements ADD COLUMN IF NOT EXISTS source_reference text UNIQUE;
ALTER TABLE achievements ADD COLUMN IF NOT EXISTS source_notes text;
CREATE INDEX IF NOT EXISTS achievements_audience_idx ON achievements(is_published,visibility,achievement_date DESC);
