"""Stable CB document references; allocation never changes the underlying subscription or ownership."""
import re
from fastapi import HTTPException

PATTERN = re.compile(r'^CB(\d+)(?:-(\d{2,}))?$', re.I)

async def allocate_reference(conn, subscription_id):
    # Caller must be in a transaction. Serialize all allocations, including first subscriptions.
    await conn.execute("SELECT pg_advisory_xact_lock(hashtext('citizen:cb-document-reference'))")
    existing=await conn.fetchval('SELECT reference FROM investor_subscription_references WHERE subscription_id=$1',subscription_id)
    if existing:
        return existing
    sub=await conn.fetchrow('SELECT * FROM share_subscriptions WHERE subscription_id=$1 FOR UPDATE',subscription_id)
    if not sub:
        raise HTTPException(404,'Subscription not found.')
    records=await conn.fetch("""SELECT reference AS ref FROM investor_subscription_references
        UNION ALL SELECT certificate_number FROM share_certificates
        UNION ALL SELECT certificate_number FROM share_subscriptions
        UNION ALL SELECT source_reference FROM share_subscriptions
        UNION ALL SELECT reference FROM cap_table_working_records""")
    used={str(r['ref']).upper() for r in records if r['ref']}
    prior=await conn.fetch("""SELECT r.reference AS ref FROM investor_subscription_references r
        JOIN share_subscriptions s ON s.subscription_id=r.subscription_id
        WHERE s.subscription_id<>$1 AND (($2::text IS NOT NULL AND s.user_id=$2)
          OR ($3::uuid IS NOT NULL AND s.investor_person_id=$3))
        UNION ALL SELECT c.certificate_number FROM share_certificates c
        JOIN share_subscriptions s ON s.id=c.subscription_id
        WHERE s.subscription_id<>$1 AND (($2::text IS NOT NULL AND s.user_id=$2)
          OR ($3::uuid IS NOT NULL AND s.investor_person_id=$3))
        UNION ALL SELECT coalesce(s.certificate_number,s.source_reference) FROM share_subscriptions s
        WHERE s.subscription_id<>$1 AND (($2::text IS NOT NULL AND s.user_id=$2)
          OR ($3::uuid IS NOT NULL AND s.investor_person_id=$3))""",
        subscription_id,sub['user_id'],sub['investor_person_id'])
    # A pre-existing certificate already belongs to this subscription.
    current=str(sub['certificate_number'] or '').upper()
    if PATTERN.fullmatch(current):
        reference=current
        if any(str(r['ref'] or '').upper()==current for r in prior):
            raise HTTPException(409,'This CB reference is used by another subscription. Reconcile it first.')
    else:
        bases=[int(m.group(1)) for r in prior if (m:=PATTERN.fullmatch(str(r['ref'] or '')))]
        if len(set(bases))>1:
            raise HTTPException(409,'Multiple CB bases exist for this investor. Reconcile them before allocating a reference.')
        if bases:
            base=bases[0]
            suffixes=[int(m.group(2)) for ref in used if (m:=PATTERN.fullmatch(ref))
                      and int(m.group(1))==base and m.group(2)]
            reference=f'CB{base}-{max(suffixes,default=0)+1:02d}'
        else:
            base=max((int(m.group(1)) for ref in used if (m:=PATTERN.fullmatch(ref))),default=0)+1
            reference=f'CB{base}'
    await conn.execute('INSERT INTO investor_subscription_references(subscription_id,reference) VALUES($1,$2)',
                       subscription_id,reference)
    return reference
