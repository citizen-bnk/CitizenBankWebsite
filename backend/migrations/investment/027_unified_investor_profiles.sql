-- migrate:step
-- Keep role records attached to the verified Citizen identity. Preserve subscription snapshots.
CREATE OR REPLACE FUNCTION platform.sync_shared_profile() RETURNS trigger
LANGUAGE plpgsql SET search_path=public,platform,pg_temp AS $$
BEGIN
    IF NEW.full_name IS DISTINCT FROM OLD.full_name AND nullif(trim(NEW.full_name),'') IS NOT NULL THEN
        UPDATE platform.person p SET display_name=NEW.full_name,version=p.version+1,updated_at=now()
        FROM platform.identity_mapping m WHERE m.person_id=p.id AND m.provider='stack_auth'
          AND m.status='verified' AND m.subject=NEW.user_id AND p.display_name IS DISTINCT FROM NEW.full_name;
    END IF;
    UPDATE investor_profiles i SET contact_phone=nullif(trim(NEW.phone),''),
        investment_purpose=NEW.investment_purpose,version=i.version+1,updated_at=now()
    FROM platform.identity_mapping m WHERE m.person_id=i.person_id AND m.provider='stack_auth'
      AND m.status='verified' AND m.subject=NEW.user_id AND i.provider_subject=NEW.user_id
      AND (i.contact_phone IS DISTINCT FROM nullif(trim(NEW.phone),'')
        OR i.investment_purpose IS DISTINCT FROM NEW.investment_purpose);
    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS citizen_shared_profile_sync ON user_profiles;
-- migrate:step
-- Link only identities already verified by the identity provider.
UPDATE investor_profiles i SET provider_subject=m.subject,activation_status='linked',
    version=i.version+1,updated_at=now()
FROM platform.identity_mapping m JOIN user_profiles u ON u.user_id=m.subject
WHERE m.provider='stack_auth' AND m.status='verified' AND i.person_id=m.person_id
  AND i.entity_type='person' AND i.provider_subject IS NULL
  AND NOT EXISTS(SELECT 1 FROM platform.identity_mapping other WHERE other.person_id=m.person_id
    AND other.provider='stack_auth' AND other.status='verified' AND other.subject<>m.subject)
  AND NOT EXISTS(SELECT 1 FROM investor_profiles other WHERE other.provider_subject=m.subject);

INSERT INTO investor_profiles(person_id,source_key,entity_type,contact_email,contact_phone,
    contact_status,provider_subject,activation_status,relationship,source_date,investment_purpose)
SELECT DISTINCT m.person_id,'live:'||u.user_id,'person',u.email,nullif(trim(u.phone),''),
    CASE WHEN u.email_verified THEN 'unique_email' ELSE 'review' END,u.user_id,'linked',
    'Live investment account',CURRENT_DATE,u.investment_purpose
FROM user_profiles u JOIN platform.identity_mapping m ON m.subject=u.user_id
    AND m.provider='stack_auth' AND m.status='verified'
WHERE EXISTS(SELECT 1 FROM share_subscriptions s WHERE s.user_id=u.user_id AND s.status<>'cancelled')
  AND NOT EXISTS(SELECT 1 FROM platform.identity_mapping other WHERE other.person_id=m.person_id
    AND other.provider='stack_auth' AND other.status='verified' AND other.subject<>m.subject)
  AND NOT EXISTS(SELECT 1 FROM investor_profiles i WHERE i.person_id=m.person_id OR i.provider_subject=u.user_id)
ON CONFLICT DO NOTHING;

-- Fill missing shared answers only when subscription records agree.
WITH answers AS (
    SELECT user_id,
        CASE WHEN count(DISTINCT lower(nullif(trim(full_name),'')))=1 THEN min(nullif(trim(full_name),'')) END AS name,
        CASE WHEN count(DISTINCT nullif(trim(phone),''))=1 THEN min(nullif(trim(phone),'')) END AS phone,
        CASE WHEN count(DISTINCT nullif(trim(id_number),''))=1 THEN min(nullif(trim(id_number),'')) END AS id_number
    FROM share_subscriptions WHERE user_id IS NOT NULL AND status<>'cancelled' GROUP BY user_id
)
UPDATE user_profiles u SET
    full_name=CASE WHEN nullif(trim(u.full_name),'') IS NULL OR lower(trim(u.full_name))=lower(trim(u.email))
        THEN coalesce(a.name,u.full_name) ELSE u.full_name END,
    phone=coalesce(nullif(trim(u.phone),''),nullif(trim(i.contact_phone),''),a.phone,u.phone),
    id_number=coalesce(nullif(trim(u.id_number),''),a.id_number,u.id_number),
    investment_purpose=coalesce(nullif(trim(u.investment_purpose),''),i.investment_purpose),
    version=u.version+1,updated_at=now()
FROM platform.identity_mapping m JOIN investor_profiles i ON i.person_id=m.person_id
LEFT JOIN answers a ON a.user_id=m.subject
WHERE m.provider='stack_auth' AND m.status='verified' AND m.subject=u.user_id AND i.provider_subject=u.user_id
  AND ((nullif(trim(u.full_name),'') IS NULL OR lower(trim(u.full_name))=lower(trim(u.email))) AND a.name IS NOT NULL
    OR nullif(trim(u.phone),'') IS NULL AND coalesce(nullif(trim(i.contact_phone),''),a.phone) IS NOT NULL
    OR nullif(trim(u.id_number),'') IS NULL AND a.id_number IS NOT NULL
    OR nullif(trim(u.investment_purpose),'') IS NULL AND i.investment_purpose IS NOT NULL);

UPDATE investor_profiles i SET contact_phone=nullif(trim(u.phone),''),investment_purpose=u.investment_purpose,
    version=i.version+1,updated_at=now()
FROM user_profiles u JOIN platform.identity_mapping m ON m.subject=u.user_id AND m.provider='stack_auth' AND m.status='verified'
WHERE i.person_id=m.person_id AND i.provider_subject=u.user_id
  AND (i.contact_phone IS DISTINCT FROM nullif(trim(u.phone),'') OR i.investment_purpose IS DISTINCT FROM u.investment_purpose);

UPDATE platform.person p SET display_name=u.full_name,version=p.version+1,updated_at=now()
FROM platform.identity_mapping m JOIN user_profiles u ON u.user_id=m.subject
WHERE m.person_id=p.id AND m.provider='stack_auth' AND m.status='verified'
  AND EXISTS(SELECT 1 FROM investor_profiles i WHERE i.person_id=p.id AND i.provider_subject=u.user_id)
  AND nullif(trim(u.full_name),'') IS NOT NULL AND lower(trim(u.full_name))<>lower(trim(u.email))
  AND p.display_name IS DISTINCT FROM u.full_name;

UPDATE share_subscriptions s SET investor_person_id=i.person_id,updated_at=now()
FROM investor_profiles i JOIN platform.identity_mapping m ON m.person_id=i.person_id
WHERE m.provider='stack_auth' AND m.status='verified' AND m.subject=s.user_id
  AND i.provider_subject=s.user_id AND s.investor_person_id IS NULL;

-- An email match alone cannot establish that two financial identities are the same.
INSERT INTO platform.migration_review(kind,subject_key,detail)
SELECT 'investor_profile_identity',i.person_id::text,
    jsonb_build_object('investor_person_id',i.person_id,'candidate_accounts',
        jsonb_agg(jsonb_build_object('user_id',u.user_id,'person_id',m.person_id)),
        'reason','Matching contact requires identity review')
FROM investor_profiles i JOIN user_profiles u ON lower(trim(u.email))=lower(trim(i.contact_email))
LEFT JOIN platform.identity_mapping m ON m.provider='stack_auth' AND m.subject=u.user_id AND m.status='verified'
WHERE i.provider_subject IS NULL AND nullif(trim(i.contact_email),'') IS NOT NULL
  AND (m.person_id IS NULL OR m.person_id<>i.person_id)
GROUP BY i.person_id
ON CONFLICT(kind,subject_key) DO NOTHING;

-- migrate:step
CREATE TRIGGER citizen_shared_profile_sync AFTER UPDATE OF full_name,phone,investment_purpose ON user_profiles
FOR EACH ROW EXECUTE FUNCTION platform.sync_shared_profile();
