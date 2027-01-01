-- Canonical CB number for shareholder and cap-table records.
-- Values are copied only from the documented CB reference; no numbers are invented.
ALTER TABLE cap_table_working_records
    ADD COLUMN IF NOT EXISTS cb_number text;
ALTER TABLE investor_profiles
    ADD COLUMN IF NOT EXISTS cb_number text;

UPDATE cap_table_working_records
SET cb_number = NULLIF(upper(trim(reference)), '')
WHERE cb_number IS NULL
  AND reference IS NOT NULL
  AND upper(trim(reference)) ~ '^CB[0-9]+(-[0-9]{2,})?$';

UPDATE investor_profiles i
SET cb_number = source.cb_number
FROM (
    SELECT person_id, min(cb_number) AS cb_number
    FROM cap_table_working_records
    WHERE person_id IS NOT NULL AND cb_number IS NOT NULL
    GROUP BY person_id
) source
WHERE i.person_id = source.person_id
  AND i.cb_number IS NULL;

CREATE INDEX IF NOT EXISTS cap_table_working_cb_number_idx
    ON cap_table_working_records(cb_number);
CREATE INDEX IF NOT EXISTS investor_profiles_cb_number_idx
    ON investor_profiles(cb_number);
