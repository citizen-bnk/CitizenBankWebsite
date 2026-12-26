"""Idempotent investor invitation/payment follow-ups.

Emails are queued, never sent directly from a request. Communication stops for
accepted invitations, paid/cancelled subscriptions and paused workflows. The
automation can prepare an overdue case for review but does not revoke shares or
restrict an investor's full platform account without an authorised decision.
"""

from __future__ import annotations

import html
import hashlib
import json
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from app.libs.email_queue import enqueue_email
from app.libs.email_templates import create_investor_invitation_email
from app.libs.url_helpers import get_frontend_path

LOCAL_TZ = ZoneInfo("Africa/Maseru")


def add_business_days(start: date, days: int) -> date:
    current = start
    remaining = days
    while remaining:
        current += timedelta(days=1)
        if current.weekday() < 5:
            remaining -= 1
    return current


def _local_reminder_time() -> datetime:
    now = datetime.now(LOCAL_TZ)
    return datetime.combine(now.date(), time(7, 0), tzinfo=LOCAL_TZ)


async def _queue_email(
    email: str,
    name: str,
    subject: str,
    html_body: str,
    created_by: str = "system",
    body_text: str | None = None,
) -> dict[str, Any]:
    return await enqueue_email(
        recipient_email=email,
        recipient_name=name,
        subject=subject,
        body_html=html_body,
        body_text=body_text or "Please open Citizen Bank to review your invitation or subscription.",
        created_by=created_by,
        priority="normal",
    )


async def _get_active_bank_account(conn, currency: str):
    """Return the configured active account for a payment currency, if any."""
    return await conn.fetchrow(
        """
        SELECT account_name, bank_name, account_number, branch_code, branch_name, swift_code
        FROM bank_accounts
        WHERE UPPER(currency)=UPPER($1) AND is_active=TRUE
        ORDER BY is_default DESC, id
        LIMIT 1
        """,
        currency,
    )


def _bank_details_html(account, currency: str, amount: Decimal, reference: str) -> str:
    """Build escaped bank instructions from the active database record."""
    fields = [
        ("Bank", account["bank_name"]),
        ("Account name", account["account_name"]),
        ("Account number", account["account_number"]),
        ("Branch code", account["branch_code"]),
    ]
    if account["branch_name"]:
        fields.append(("Branch", account["branch_name"]))
    if account["swift_code"]:
        fields.append(("SWIFT", account["swift_code"]))
    rows = "".join(
        f"<tr><td style=\"padding:6px 12px 6px 0;color:#5b6477\">{html.escape(label)}</td>"
        f"<td style=\"padding:6px 0;font-weight:600\">{html.escape(str(value))}</td></tr>"
        for label, value in fields
        if value
    )
    return f"""
      <div style=\"padding:18px;background:#eef5ff;border:1px solid #c9d9f1;border-radius:10px;margin:20px 0\">
        <h3 style=\"margin:0 0 10px;color:#163a73\">Bank transfer details</h3>
        <p style=\"margin:0 0 8px\">Amount to pay: <strong>{html.escape(currency)} {amount:,.2f}</strong></p>
        <table style=\"width:100%;border-collapse:collapse\">{rows}</table>
        <p style=\"margin:10px 0 0\">Payment reference: <strong>{html.escape(reference)}</strong></p>
        <p style=\"margin:8px 0 0;font-size:13px;color:#5b6477\">Please use this reference so your payment can be matched to your subscription.</p>
      </div>
    """


def _bank_details_text(account, currency: str, amount: Decimal, reference: str) -> str:
    lines = [
        f"Amount to pay: {currency} {amount:,.2f}",
        f"Bank: {account['bank_name']}",
        f"Account name: {account['account_name']}",
        f"Account number: {account['account_number']}",
        f"Branch code: {account['branch_code']}",
    ]
    if account["branch_name"]:
        lines.append(f"Branch: {account['branch_name']}")
    if account["swift_code"]:
        lines.append(f"SWIFT: {account['swift_code']}")
    lines.append(f"Payment reference: {reference}")
    return "\n".join(lines)


async def _run_invitation_followups(conn, now: datetime) -> dict[str, int]:
    await conn.execute(
        """
        INSERT INTO investor_followup_state (
            workflow_key, invitation_id, investor_email, stage, next_action_at
        )
        SELECT 'invitation:' || i.id::text, i.id, lower(trim(i.email)), 'invited',
               GREATEST(i.created_at + INTERVAL '3 days', NOW())
        FROM invitations i
        WHERE i.invitation_type='investor' AND i.role='investor'
          AND i.status IN ('sent','pending') AND i.expires_at > NOW()
          AND NOT EXISTS (
              SELECT 1 FROM user_profiles p
              WHERE lower(trim(p.email))=lower(trim(i.email)) AND p.status='suspended'
          )
        ON CONFLICT (workflow_key) DO NOTHING
        """
    )
    await conn.execute(
        """
        UPDATE investor_followup_state s
        SET stage='accepted', next_action_at=NULL, updated_at=NOW()
        FROM invitations i
        WHERE s.invitation_id=i.id AND i.status='accepted' AND s.stage='invited'
        """
    )
    due = await conn.fetch(
        """
        SELECT s.workflow_key, s.invitation_id, s.invitation_reminders_sent,
               i.email, i.full_name, i.share_class_offered, i.minimum_investment,
               i.special_terms, i.token, i.expires_at
        FROM investor_followup_state s
        JOIN invitations i ON i.id=s.invitation_id
        WHERE s.stage='invited' AND s.communication_paused=FALSE
          AND s.invitation_reminders_sent < 2 AND s.next_action_at <= $1
          AND i.status IN ('sent','pending') AND i.expires_at > $1
          AND NOT EXISTS (
              SELECT 1 FROM user_profiles p
              WHERE lower(trim(p.email))=lower(trim(i.email)) AND p.status='suspended'
          )
        ORDER BY s.next_action_at
        LIMIT 100
        """,
        now,
    )
    sent = 0
    errors = 0
    for item in due:
        count = item["invitation_reminders_sent"] + 1
        event_key = f"{item['workflow_key']}:invite-reminder:{count}"
        async with conn.transaction():
            created = await conn.fetchrow(
                """
                INSERT INTO investor_followup_events (workflow_key,event_key,event_type,delivery_status)
                VALUES ($1,$2,'invitation_reminder','queued')
                ON CONFLICT (event_key) DO NOTHING RETURNING id
                """,
                item["workflow_key"], event_key,
            )
            if not created:
                continue
            try:
                link = f"{get_frontend_path()}/invite-acceptance?token={item['token']}"
                body = create_investor_invitation_email(
                    recipient_name=item["full_name"] or "Investor",
                    share_class=item["share_class_offered"] or "Share opportunity",
                    minimum_investment=float(item["minimum_investment"] or 0),
                    subscription_link=link,
                    special_terms=item["special_terms"],
                    contact_person="Citizen Bank Investor Relations",
                    contact_email="invest@citizenbank.co.ls",
                    contact_phone="+266 2231 2345",
                )
                await _queue_email(item["email"], item["full_name"] or "Investor", "Your Citizen Bank invitation is waiting", body)
                next_action = now + timedelta(days=7) if count < 2 else None
                await conn.execute(
                    """
                    UPDATE investor_followup_state SET invitation_reminders_sent=$2,
                        last_sent_at=$3, next_action_at=$4, updated_at=NOW(), last_error=NULL
                    WHERE workflow_key=$1
                    """,
                    item["workflow_key"], count, now, next_action,
                )
                await conn.execute(
                    "UPDATE investor_followup_events SET delivery_status='queued' WHERE event_key=$1",
                    event_key,
                )
                sent += 1
            except Exception as error:
                await conn.execute(
                    "UPDATE investor_followup_state SET last_error=$2, next_action_at=$3, updated_at=NOW() WHERE workflow_key=$1",
                    item["workflow_key"], type(error).__name__, now + timedelta(days=1),
                )
                await conn.execute(
                    "UPDATE investor_followup_events SET delivery_status='failed', details=$2::jsonb WHERE event_key=$1",
                    event_key,
                    '{"reason":"email_enqueue_failed"}',
                )
                errors += 1
    return {"invitation_reminders_queued": sent, "invitation_reminder_errors": errors}


async def _run_subscription_followups(conn, now: datetime) -> dict[str, int]:
    # A form subscription can predate an account. Link it as soon as one
    # unambiguous profile or investor invitation exists for that email.
    await conn.execute(
        """
        WITH unique_profiles AS (
            SELECT lower(trim(email)) AS email, MIN(user_id) AS user_id
            FROM user_profiles
            WHERE email IS NOT NULL AND trim(email)<>''
            GROUP BY lower(trim(email))
            HAVING COUNT(DISTINCT user_id)=1
        )
        UPDATE share_subscriptions s
        SET user_id=p.user_id, updated_at=NOW()
        FROM unique_profiles p
        WHERE s.user_id IS NULL AND lower(trim(s.email))=p.email
        """
    )
    await conn.execute(
        """
        WITH unique_invites AS (
            SELECT lower(trim(email)) AS email, MIN(id) AS invitation_id
            FROM invitations
            WHERE role='investor' AND status IN ('sent','pending','accepted')
            GROUP BY lower(trim(email))
            HAVING COUNT(DISTINCT id)=1
        )
        UPDATE share_subscriptions s
        SET invitation_id=i.invitation_id, updated_at=NOW()
        FROM unique_invites i
        WHERE s.invitation_id IS NULL AND lower(trim(s.email))=i.email
        """
    )
    await conn.execute(
        """
        INSERT INTO user_roles (user_id, role_id, assigned_by)
        SELECT DISTINCT s.user_id, r.id, NULL
        FROM share_subscriptions s
        JOIN roles r ON r.role_name='investor'
        WHERE s.user_id IS NOT NULL AND s.status NOT IN ('cancelled','withdrawn')
          AND NOT EXISTS (SELECT 1 FROM user_roles ur WHERE ur.user_id=s.user_id AND ur.role_id=r.id)
        ON CONFLICT DO NOTHING
        """
    )
    # Any source-file proof is a review item, never proof of receipt.
    await conn.execute(
        """
        UPDATE share_subscriptions
        SET payment_status='proof_submitted', updated_at=NOW()
        WHERE (payment_proof_path IS NOT NULL OR payment_proof_external_url IS NOT NULL)
          AND payment_proof_verified IS NULL
          AND COALESCE(payment_status,'pending') NOT IN ('paid','completed')
          AND status NOT IN ('cancelled','withdrawn')
        """
    )
    await conn.execute(
        """
        INSERT INTO investor_followup_state (
            workflow_key, subscription_id, investor_email, stage, next_action_at
        )
        SELECT 'subscription:' || s.subscription_id, s.subscription_id, lower(trim(s.email)),
               CASE
                   WHEN s.payment_status IN ('proof_submitted','payment_reported')
                        AND COALESCE(s.payment_proof_verified,FALSE)=FALSE THEN 'proof_review'
                   WHEN s.user_id IS NULL THEN 'awaiting_account'
                   ELSE 'payment_pending'
               END,
               CASE WHEN (s.payment_status IN ('proof_submitted','payment_reported') AND COALESCE(s.payment_proof_verified,FALSE)=FALSE)
                          OR s.user_id IS NULL THEN NULL ELSE COALESCE(s.created_at, NOW()) + INTERVAL '1 day' END
        FROM share_subscriptions s
        WHERE s.status NOT IN ('completed','cancelled','withdrawn')
          AND COALESCE(s.payment_status,'pending') NOT IN ('paid','completed')
          AND COALESCE(s.total_amount,0) > COALESCE(s.amount_paid,0)
          AND NOT EXISTS (
              SELECT 1 FROM user_profiles p
              WHERE lower(trim(p.email))=lower(trim(s.email)) AND p.status='suspended'
          )
        ON CONFLICT (workflow_key) DO NOTHING
        """
    )
    await conn.execute(
        """
        UPDATE investor_followup_state f
        SET invitation_id=COALESCE(f.invitation_id,s.invitation_id),
            stage=CASE
                WHEN f.stage IN ('paid','withdrawn','paused') THEN f.stage
                WHEN s.payment_status IN ('proof_submitted','payment_reported')
                     AND COALESCE(s.payment_proof_verified,FALSE)=FALSE THEN 'proof_review'
                WHEN s.user_id IS NULL THEN 'awaiting_account'
                WHEN f.stage='awaiting_account' THEN 'payment_pending'
                ELSE f.stage
            END,
            next_action_at=CASE
                WHEN f.stage IN ('paid','withdrawn','paused')
                     OR (s.payment_status IN ('proof_submitted','payment_reported') AND COALESCE(s.payment_proof_verified,FALSE)=FALSE)
                     OR s.user_id IS NULL THEN NULL
                WHEN f.stage='awaiting_account' THEN NOW() + INTERVAL '1 day'
                ELSE f.next_action_at
            END,
            updated_at=NOW()
        FROM share_subscriptions s
        WHERE f.subscription_id=s.subscription_id
        """
    )
    # Proof under review pauses reminders. Rejection or a later resubmission
    # returns the workflow to payment follow-up without treating it as paid.
    await conn.execute(
        """
        UPDATE investor_followup_state f
        SET stage='proof_review', next_action_at=NULL, updated_at=NOW()
        FROM share_subscriptions s
        WHERE f.subscription_id=s.subscription_id
          AND s.payment_status IN ('proof_submitted','payment_reported')
          AND COALESCE(s.payment_proof_verified,FALSE)=FALSE
          AND f.stage NOT IN ('paid','withdrawn','paused')
        """
    )
    await conn.execute(
        """
        UPDATE investor_followup_state f
        SET stage='payment_pending', next_action_at=$1 + INTERVAL '1 day', updated_at=NOW()
        FROM share_subscriptions s
        WHERE f.subscription_id=s.subscription_id
          AND f.stage='proof_review'
          AND COALESCE(s.payment_status,'pending') NOT IN ('proof_submitted','payment_reported')
          AND s.status NOT IN ('completed','cancelled','withdrawn')
          AND COALESCE(s.total_amount,0) > COALESCE(s.amount_paid,0)
        """,
        now,
    )
    await conn.execute(
        """
        UPDATE investor_followup_state f
        SET stage=CASE WHEN s.status IN ('cancelled','withdrawn') THEN 'withdrawn' ELSE 'paid' END,
            next_action_at=NULL, updated_at=NOW()
        FROM share_subscriptions s
        WHERE f.subscription_id=s.subscription_id
          AND f.stage IN ('payment_pending','proof_review','withdrawal_notice','withdrawal_review')
          AND (s.status IN ('completed','cancelled','withdrawn')
               OR COALESCE(s.payment_status,'pending') IN ('paid','completed')
               OR COALESCE(s.amount_paid,0) >= COALESCE(s.total_amount,0))
        """
    )
    # A verified receipt can still represent a partial payment. Once the
    # evidence is verified, continue reminders for the remaining balance.
    await conn.execute(
        """
        UPDATE investor_followup_state f
        SET stage='payment_pending',
            next_action_at=COALESCE(f.next_action_at, $1 + INTERVAL '1 day'),
            last_error=NULL,
            updated_at=NOW()
        FROM share_subscriptions s
        WHERE f.subscription_id=s.subscription_id
          AND s.payment_proof_verified=TRUE
          AND s.status NOT IN ('completed','cancelled','withdrawn')
          AND COALESCE(s.total_amount,0) > COALESCE(s.amount_paid,0)
          AND f.stage='proof_review'
        """,
        now,
    )
    due = await conn.fetch(
        """
        SELECT f.workflow_key, f.subscription_id, f.payment_reminders_sent,
               f.arranged_payment_date, f.withdrawal_notice_started_at,
               f.withdrawal_review_due_at, s.email, s.full_name, s.total_amount,
               s.amount_paid, s.created_at, s.purchase_currency, s.certificate_number,
               s.purchase_exchange_rate
        FROM investor_followup_state f
        JOIN share_subscriptions s ON s.subscription_id=f.subscription_id
        WHERE f.stage='payment_pending'
          AND f.communication_paused=FALSE AND f.next_action_at <= $1
          AND s.status NOT IN ('completed','cancelled','withdrawn')
          AND COALESCE(s.payment_status,'pending') NOT IN ('paid','completed')
          AND NOT (
              COALESCE(s.payment_status,'pending') IN ('proof_submitted','payment_reported')
              AND COALESCE(s.payment_proof_verified,FALSE)=FALSE
          )
          AND COALESCE(s.total_amount,0) > COALESCE(s.amount_paid,0)
          AND NOT EXISTS (
              SELECT 1 FROM user_profiles p
              WHERE lower(trim(p.email))=lower(trim(s.email)) AND p.status='suspended'
          )
        ORDER BY f.next_action_at
        LIMIT 100
        """,
        now,
    )
    sent = 0
    errors = 0
    for item in due:
        key = item["workflow_key"]
        arrangement_date = item["arranged_payment_date"]
        arrangement_is_future = bool(arrangement_date and arrangement_date > now.date())
        arrangement_is_today = bool(arrangement_date and arrangement_date == now.date())
        arrangement_was_missed = bool(arrangement_date and arrangement_date < now.date())
        if arrangement_is_future:
            due_date = item["arranged_payment_date"]
            planned = datetime.combine(due_date - timedelta(days=1), time(7, 0), tzinfo=LOCAL_TZ)
            if planned > now:
                await conn.execute("UPDATE investor_followup_state SET next_action_at=$2 WHERE workflow_key=$1", key, planned)
                continue
            next_count = item["payment_reminders_sent"]
            reminder_label = f"arrangement-eve:{due_date.isoformat()}"
        elif arrangement_is_today:
            due_date = arrangement_date
            next_count = item["payment_reminders_sent"]
            reminder_label = f"arrangement-due:{due_date.isoformat()}"
        elif arrangement_was_missed:
            due_date = arrangement_date
            next_count = item["payment_reminders_sent"]
            reminder_label = f"arrangement-missed:{due_date.isoformat()}"
        else:
            next_count = item["payment_reminders_sent"] + 1
            reminder_label = f"payment-reminder:{next_count}"

        currency = (item["purchase_currency"] or "LSL").upper()
        bank_account = await _get_active_bank_account(conn, currency)
        required_bank_fields = ("bank_name", "account_name", "account_number", "branch_code")
        if not bank_account or any(not bank_account[field] for field in required_bank_fields):
            # Do not send payment instructions that are missing or stale. Keep
            # the reminder eligible so it can retry after bank settings are fixed.
            await conn.execute(
                "UPDATE investor_followup_state SET last_error='active_bank_account_unavailable', next_action_at=$2, updated_at=NOW() WHERE workflow_key=$1",
                item["workflow_key"],
                now + timedelta(days=1),
            )
            errors += 1
            continue

        event_key = f"{key}:{reminder_label}"
        final_notice_due = add_business_days(now.date(), 14) if next_count >= 5 and not (arrangement_is_future or arrangement_is_today or arrangement_was_missed) else None
        async with conn.transaction():
            created = await conn.fetchrow(
                """
                INSERT INTO investor_followup_events (workflow_key,event_key,event_type,delivery_status)
                VALUES ($1,$2,'payment_reminder','queued')
                ON CONFLICT (event_key) DO NOTHING RETURNING id
                """,
                key,
                event_key,
            )
            if not created:
                continue
            remaining = max(Decimal(str(item["total_amount"])) - Decimal(str(item["amount_paid"] or 0)), Decimal("0"))
            display_rate = Decimal(str(item["purchase_exchange_rate"] or 1)) if currency == "ZAR" else Decimal("1")
            remaining_display = (remaining * display_rate).quantize(Decimal("0.01"))
            reference = item["certificate_number"] or item["subscription_id"]
            name = html.escape(item["full_name"] or "Investor")
            link = f"{get_frontend_path()}/my-subscriptions?subscription={item['subscription_id']}"
            if arrangement_is_future:
                subject = "A friendly reminder about your payment arrangement"
                copy = f"Your agreed payment date is {arrangement_date.strftime('%d %B %Y')}, tomorrow. If you have already paid, please confirm in your portfolio."
            elif arrangement_is_today:
                subject = "Your share payment arrangement is due today"
                copy = f"Today is the payment date you arranged ({arrangement_date.strftime('%d %B %Y')}). Please pay or report any payment in your portfolio. If you need to update the arrangement, contact Investor Relations."
            elif arrangement_was_missed:
                subject = "We could not match the payment on your arranged date"
                copy = f"We have not yet matched payment for your agreed date of {arrangement_date.strftime('%d %B %Y')}. If you have already paid, confirm it in your portfolio or upload your receipt. We will continue the regular follow-up from tomorrow."
            elif item["withdrawal_notice_started_at"]:
                subject = "Action needed: please update your share subscription"
                review_due = item["withdrawal_review_due_at"]
                date_text = review_due.strftime('%d %B %Y') if review_due else "the stated review date"
                copy = f"We have not yet matched payment for this subscription. Please confirm a payment or upload proof by {date_text}. If the amount has already been paid, select “I have already paid” in your portfolio. If payment is not completed by the review date, the matter will be sent to an administrator for the withdrawal process."
            elif final_notice_due:
                subject = "Final payment follow-up: 14 business days to update your subscription"
                copy = (
                    "We have not yet matched payment for this subscription. Please confirm payment, "
                    "upload proof, or contact Investor Relations within 14 business days. If you have "
                    "already paid, select “I have already paid” in your portfolio. After the review "
                    "window, an administrator will review the subscription and any applicable withdrawal documents."
                )
            else:
                subject = "A friendly reminder about your share subscription"
                copy = "If you have already paid, please confirm it in your portfolio. Otherwise, you can view the banking details for your country or upload proof of payment."
            body = f"""
            <div style="font-family:Arial,sans-serif;max-width:600px;margin:auto;color:#15244b;line-height:1.6">
              <h2 style="color:#163a73">Hello {name},</h2>
              <p>{copy}</p>
              <div style="padding:18px;background:#f4f7fb;border-radius:10px;margin:20px 0">
                <p style="margin:4px 0"><strong>Subscription:</strong> {html.escape(item['subscription_id'])}</p>
                <p style="margin:4px 0"><strong>Outstanding:</strong> {html.escape(currency)} {remaining_display:,.2f}</p>
              </div>
              {_bank_details_html(bank_account, currency, remaining_display, reference)}
              <p><a href="{html.escape(link, quote=True)}" style="display:inline-block;background:#163a73;color:#fff;padding:13px 20px;border-radius:8px;text-decoration:none;font-weight:700">Review subscription</a></p>
              <p style="font-size:13px;color:#5b6477">Please choose “I have already paid” if payment has been made, or upload your proof so the team can match it.</p>
              <p>Citizen Bank Investor Relations</p>
            </div>
            """
            try:
                await _queue_email(
                    item["email"],
                    item["full_name"] or "Investor",
                    subject,
                    body,
                    body_text=(
                        f"{copy}\n\nSubscription: {item['subscription_id']}\n"
                        f"Outstanding: {currency} {remaining_display:,.2f}\n\n"
                        f"{_bank_details_text(bank_account, currency, remaining_display, reference)}\n\n"
                        f"Review subscription: {link}\n"
                        "If you have already paid, confirm it in your portfolio or upload your proof."
                    ),
                )
                if arrangement_is_future:
                    next_action = datetime.combine(item["arranged_payment_date"], time(7, 0), tzinfo=LOCAL_TZ)
                    new_stage = "payment_pending"
                    updated_count = item["payment_reminders_sent"]
                    clear_arrangement = False
                elif arrangement_is_today:
                    next_action = now + timedelta(days=1)
                    new_stage = "payment_pending"
                    updated_count = item["payment_reminders_sent"]
                    # The arrangement remains valid through the agreed date.
                    # If payment is still missing tomorrow, the missed-date
                    # follow-up below will clear it and resume the standard path.
                    clear_arrangement = False
                elif arrangement_was_missed:
                    next_action = now + timedelta(days=1)
                    new_stage = "payment_pending"
                    updated_count = item["payment_reminders_sent"]
                    clear_arrangement = True
                elif next_count < 5:
                    next_action = now + timedelta(days=1)
                    new_stage = "payment_pending"
                    updated_count = next_count
                    clear_arrangement = False
                else:
                    notice_date = now.date()
                    review_date = final_notice_due or add_business_days(notice_date, 14)
                    next_action = datetime.combine(review_date, time(7, 0), tzinfo=LOCAL_TZ)
                    new_stage = "withdrawal_notice"
                    updated_count = next_count
                    clear_arrangement = False
                await conn.execute(
                    """
                    UPDATE investor_followup_state SET stage=$2, payment_reminders_sent=$3,
                        last_sent_at=$4, next_action_at=$5,
                        arranged_payment_date=CASE WHEN $6 THEN NULL ELSE arranged_payment_date END,
                        withdrawal_notice_started_at=CASE WHEN $2='withdrawal_notice' THEN COALESCE(withdrawal_notice_started_at,$4) ELSE withdrawal_notice_started_at END,
                        withdrawal_review_due_at=CASE WHEN $2='withdrawal_notice' THEN $5 ELSE withdrawal_review_due_at END,
                        updated_at=NOW(), last_error=NULL WHERE workflow_key=$1
                    """,
                    key,
                    new_stage,
                    updated_count,
                    now,
                    next_action,
                    clear_arrangement,
                )
                sent += 1
            except Exception as error:
                await conn.execute(
                    "UPDATE investor_followup_state SET last_error=$2, next_action_at=$3, updated_at=NOW() WHERE workflow_key=$1",
                    key,
                    type(error).__name__,
                    now + timedelta(days=1),
                )
                await conn.execute(
                    "UPDATE investor_followup_events SET delivery_status='failed', details=$2::jsonb WHERE event_key=$1",
                    event_key,
                    '{"reason":"email_enqueue_failed"}',
                )
                errors += 1

    # On day 14, turn the case into a visible admin review item. Do not revoke
    # shares or restrict the investor account automatically.
    review_cases = await conn.fetch(
        """
        UPDATE investor_followup_state
        SET stage='withdrawal_review', next_action_at=NULL, updated_at=NOW()
        WHERE stage='withdrawal_notice' AND withdrawal_review_due_at <= $1
          AND communication_paused=FALSE
        RETURNING workflow_key, subscription_id, investor_email
        """,
        now,
    )
    admin_profiles = await conn.fetch(
        """
        SELECT DISTINCT up.email, up.full_name
        FROM user_profiles up
        JOIN user_roles ur ON ur.user_id=up.user_id
        JOIN roles r ON r.id=ur.role_id
        WHERE r.role_name IN ('super_admin','admin','back_office')
          AND up.email IS NOT NULL AND trim(up.email) <> ''
        """
    )
    for case in review_cases:
        event_key = f"{case['workflow_key']}:withdrawal-review-ready"
        created = await conn.fetchrow(
            """
            INSERT INTO investor_followup_events (workflow_key,event_key,event_type,delivery_status,details)
            VALUES ($1,$2,'withdrawal_review_ready','queued',$3::jsonb)
            ON CONFLICT (event_key) DO NOTHING RETURNING id
            """,
            case["workflow_key"],
            event_key,
            json.dumps({"subscription_id": case["subscription_id"]}),
        )
        if not created:
            continue
        for admin in admin_profiles:
            try:
                await _queue_email(
                    admin["email"],
                    admin["full_name"] or "Administrator",
                    "Investor subscription requires withdrawal review",
                    f"<p>Subscription <strong>{html.escape(case['subscription_id'] or '')}</strong> has reached the end of its 14-business-day payment review window.</p><p>No shares have been revoked automatically. Please review the records and any required legal documents in the back office.</p>",
                )
            except Exception:
                pass
    return {
        "payment_reminders_queued": sent,
        "payment_reminder_errors": errors,
        "withdrawal_cases_for_admin_review": len(review_cases),
    }


async def _enqueue_once(
    conn,
    event_key: str,
    email: str,
    name: str,
    subject: str,
    body_html: str,
    body_text: str,
    recipient_id: str | None = None,
) -> bool:
    """Add one deterministic email-queue entry for a workflow event/recipient."""
    queue_id = "EQ-" + hashlib.sha256(f"{event_key}:{email.casefold()}".encode()).hexdigest()[:12].upper()
    result = await conn.fetchrow(
        """
        INSERT INTO email_queue (
            queue_id, recipient_email, recipient_name, recipient_id,
            subject, body_html, body_text, priority, scheduled_for,
            max_retries, created_by
        )
        SELECT $1,$2,$3,$4,$5,$6,$7,'high',NOW(),3,'system'
        WHERE NOT EXISTS (SELECT 1 FROM email_queue WHERE queue_id=$1)
        RETURNING queue_id
        """,
        queue_id, email, name, recipient_id, subject, body_html, body_text,
    )
    return bool(result)


async def process_subscription_created_notifications(conn) -> dict[str, int]:
    """Queue investor and administrator notifications for form-created subscriptions."""
    async with conn.transaction():
        events = await conn.fetch(
            """
            SELECT e.id, e.event_key, e.workflow_key, s.subscription_id,
                   s.user_id, s.full_name, s.email, s.num_shares, s.share_class,
                   s.total_amount, s.purchase_currency, s.purchase_exchange_rate,
                   s.amount_in_purchase_currency, s.amount_paid, s.certificate_number,
                   s.payment_status, s.payment_proof_path,
                   i.token AS invitation_token, i.status AS invitation_status,
                   EXISTS (
                       SELECT 1 FROM user_profiles p
                       WHERE lower(trim(p.email))=lower(trim(s.email)) AND p.status='suspended'
                   ) AS recipient_suspended
            FROM investor_followup_events e
            JOIN share_subscriptions s ON s.subscription_id=split_part(e.workflow_key,':',2)
            LEFT JOIN invitations i ON i.id=s.invitation_id
            WHERE e.event_type='subscription_created' AND e.delivery_status='pending'
            ORDER BY e.created_at
            LIMIT 100
            FOR UPDATE OF e SKIP LOCKED
            """
        )
        admins = await conn.fetch(
            """
            SELECT DISTINCT p.user_id, p.email, p.full_name
            FROM user_profiles p
            JOIN user_roles ur ON ur.user_id=p.user_id
            JOIN roles r ON r.id=ur.role_id
            WHERE r.role_name IN ('super_admin','admin','back_office')
              AND p.email IS NOT NULL AND trim(p.email)<>''
              AND COALESCE(p.status,'active')<>'suspended'
            """
        )
        queued = 0
        errors = 0
        for event in events:
            sub_id = event["subscription_id"]
            currency = (event["purchase_currency"] or "LSL").upper()
            name = event["full_name"] or "Investor"
            amount = Decimal(str(event["amount_in_purchase_currency"] or event["total_amount"] or 0))
            rate = Decimal(str(event["purchase_exchange_rate"] or 1)) if currency == "ZAR" else Decimal("1")
            if currency == "ZAR" and event["amount_in_purchase_currency"] is None:
                amount = (amount * rate).quantize(Decimal("0.01"))
            paid_display = (Decimal(str(event["amount_paid"] or 0)) * rate).quantize(Decimal("0.01"))
            amount_due = max(amount - paid_display, Decimal("0"))
            payment_status_copy = (
                "Payment evidence is on file and awaiting administrator review"
                if event["payment_proof_path"] or event["payment_status"] in ("proof_submitted", "payment_reported")
                else "Awaiting payment confirmation"
            )
            bank_account = None
            bank_configuration_missing = False
            payment_is_due = (
                amount_due > 0
                and not event["payment_proof_path"]
                and event["payment_status"] not in ("proof_submitted", "payment_reported", "paid", "completed")
            )
            if payment_is_due:
                bank_account = await _get_active_bank_account(conn, currency)
                required_bank_fields = ("bank_name", "account_name", "account_number", "branch_code")
                bank_configuration_missing = not bank_account or any(
                    not bank_account[field] for field in required_bank_fields
                )
            portfolio_link = f"{get_frontend_path()}/my-subscriptions?subscription={sub_id}"
            is_registered = bool(event["user_id"])
            invitation_token = event["invitation_token"]
            account_link = (
                f"{get_frontend_path()}/invite-acceptance?token={invitation_token}"
                if not is_registered and invitation_token
                else portfolio_link if is_registered else get_frontend_path()
            )
            account_copy = (
                "Open your invitation to activate your account and review this subscription."
                if not is_registered and invitation_token
                else "Your subscription is recorded. Investor Relations will send account setup instructions before you need to manage payment online."
                if not is_registered
                else "If you have already paid, confirm the payment or upload proof in your portfolio. Shares remain subject to payment reconciliation and the applicable company process."
            )
            action_label = "Accept invitation" if not is_registered and invitation_token else "Open portfolio" if is_registered else "Visit Citizen Bank"
            if event["email"] and not event["recipient_suspended"] and not bank_configuration_missing:
                try:
                    payment_reference = event["certificate_number"] or sub_id
                    bank_instructions = (
                        _bank_details_html(bank_account, currency, amount_due, payment_reference)
                        if payment_is_due and bank_account
                        else ""
                    )
                    body = f"""
                    <div style="font-family:Arial,sans-serif;max-width:600px;margin:auto;color:#15244b;line-height:1.6">
                      <h2 style="color:#163a73">Hello {html.escape(name)},</h2>
                      <p>We received your share subscription and added it to your Citizen Bank investor portfolio.</p>
                      <div style="padding:18px;background:#f4f7fb;border-radius:10px;margin:20px 0">
                        <p><strong>Reference:</strong> {html.escape(sub_id)}</p>
                        <p><strong>Shares:</strong> {int(event['num_shares'] or 0):,} · {html.escape(event['share_class'] or 'Share class under review')}</p>
                        <p><strong>Subscription amount:</strong> {html.escape(currency)} {amount:,.2f}</p>
                        <p><strong>Payment status:</strong> {html.escape(payment_status_copy)}</p>
                      </div>
                      {bank_instructions}
                      <p><a href="{html.escape(account_link, quote=True)}" style="display:inline-block;background:#163a73;color:white;padding:12px 18px;border-radius:8px;text-decoration:none">{html.escape(action_label)}</a></p>
                      <p>{html.escape(account_copy)}</p>
                      <p>Citizen Bank Investor Relations</p>
                    </div>
                    """
                    inserted = await _enqueue_once(
                        conn, event["event_key"] + ":investor", event["email"], name,
                        "Your Citizen Bank share subscription has been recorded", body,
                        (
                            f"We recorded subscription {sub_id} for {currency} {amount:.2f}. "
                            + (
                                f"Outstanding: {currency} {amount_due:.2f}.\n\n"
                                f"{_bank_details_text(bank_account, currency, amount_due, payment_reference)}\n\n"
                                if payment_is_due and bank_account
                                else ""
                            )
                            + f"{account_copy} {account_link}"
                        ),
                        event["user_id"],
                    )
                    queued += int(inserted)
                except Exception:
                    errors += 1
                    continue
            elif bank_configuration_missing:
                # Leave this event pending so the investor confirmation can be
                # retried after an administrator restores the bank settings.
                errors += 1

            admin_body = (
                f"<p>A Google Form response has created share subscription "
                f"<strong>{html.escape(sub_id)}</strong> for {html.escape(name)} "
                f"({html.escape(event['email'] or '')}).</p>"
                f"<p>Amount: {html.escape(currency)} {amount:,.2f}; payment remains unconfirmed."
                f"{' Evidence was included from the subscription form and needs review.' if event['payment_proof_path'] else ''}</p>"
                f"<p><a href=\"{html.escape(account_link, quote=True)}\">{'Open subscription record' if is_registered else 'Open investor invitation' if invitation_token else 'Open Citizen Bank'}</a></p>"
            )
            try:
                for admin in admins:
                    inserted = await _enqueue_once(
                        conn, event["event_key"] + f":admin:{admin['user_id']}",
                        admin["email"], admin["full_name"] or "Administrator",
                        "New investor subscription requires review", admin_body,
                        f"New subscription {sub_id} was imported from the Google Form. Payment is not confirmed.",
                        admin["user_id"],
                    )
                    queued += int(inserted)
                await conn.execute(
                    "UPDATE investor_followup_events SET delivery_status=$2, details=details || $3::jsonb WHERE id=$1",
                    event["id"],
                    "pending" if bank_configuration_missing else "queued",
                    json.dumps({
                        "queued_at": datetime.now(LOCAL_TZ).isoformat(),
                        "admin_recipients": len(admins),
                        "bank_configuration_missing": bank_configuration_missing,
                    }),
                )
            except Exception as error:
                errors += 1
                await conn.execute(
                    "UPDATE investor_followup_events SET delivery_status='failed', details=details || $2::jsonb WHERE id=$1",
                    event["id"], json.dumps({"error": type(error).__name__}),
                )
    return {"subscription_notifications_queued": queued, "subscription_notification_errors": errors}


async def process_investor_followups(conn=None) -> dict[str, Any]:
    from app.libs.database import db_connection
    from app.apis.investor_form_reconciliation import ensure_schema

    owns_connection = conn is None
    if owns_connection:
        async with db_connection(use_admin=True) as acquired:
            return await process_investor_followups(acquired)
    await ensure_schema(conn)
    now = datetime.now(LOCAL_TZ)
    invitation_results = await _run_invitation_followups(conn, now)
    subscription_results = await _run_subscription_followups(conn, now)
    notification_results = await process_subscription_created_notifications(conn)
    return {"success": True, **invitation_results, **subscription_results, **notification_results}


async def run_daily_investor_automation() -> dict[str, Any]:
    """Sync the response Sheet first, then queue due invitation/payment follow-ups."""
    sync_result: dict[str, Any]
    try:
        from app.apis.investor_form_reconciliation import sync_google_form_data
        sync_result = await sync_google_form_data()
    except Exception as error:
        sync_result = {"success": False, "error": type(error).__name__}
    followup_result = await process_investor_followups()
    return {"form_sync": sync_result, "followups": followup_result}
