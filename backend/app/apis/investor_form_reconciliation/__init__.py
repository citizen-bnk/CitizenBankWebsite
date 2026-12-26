"""Idempotent import and reconciliation for Google Form share subscriptions."""

from __future__ import annotations

import csv
import io
import json
import os
from datetime import datetime, time, timedelta
from decimal import Decimal
from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.auth import AuthorizedUser
from app.libs.database import db_connection
from app.libs.google_drive_helpers import get_valid_credentials
from app.libs.investor_form_reconciliation import (
    ParsedFormSubmission,
    amount_to_lsl,
    normalise_email,
    parse_form_rows,
    serialise_raw_cells,
    source_key,
)
from app.libs.rbac import check_user_has_any_role

router = APIRouter(prefix="/investor-form-reconciliation")

DEFAULT_SPREADSHEET_ID = "1DMoI8qZ6472Z6E4xXu-oxbcwv5GWcpHMZc1dFf8Zx24"
DEFAULT_SHEET_NAME = "Form Responses 1"


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS investor_form_submissions (
    id BIGSERIAL PRIMARY KEY,
    source_key TEXT NOT NULL UNIQUE,
    spreadsheet_id TEXT NOT NULL,
    sheet_name TEXT NOT NULL,
    row_number INTEGER NOT NULL,
    source_fingerprint TEXT NOT NULL,
    submitted_at TIMESTAMPTZ,
    submitter_email TEXT,
    investor_email TEXT,
    full_name TEXT,
    id_number TEXT,
    phone TEXT,
    physical_address TEXT,
    investor_type TEXT,
    company_name TEXT,
    company_registration TEXT,
    share_class TEXT,
    price_per_share NUMERIC(14, 2),
    num_shares NUMERIC(14, 4),
    declared_total NUMERIC(14, 2),
    calculated_total NUMERIC(14, 2),
    payment_method_notice TEXT,
    detected_currency TEXT,
    payment_proof_url TEXT,
    raw_cells JSONB NOT NULL DEFAULT '[]'::jsonb,
    issue_codes TEXT[] NOT NULL DEFAULT ARRAY[]::TEXT[],
    status TEXT NOT NULL DEFAULT 'needs_review',
    linked_user_id TEXT,
    linked_invitation_id BIGINT,
    linked_lead_id BIGINT,
    linked_subscription_id TEXT,
    resolved_total NUMERIC(14, 2),
    resolved_share_class TEXT,
    resolved_currency TEXT,
    resolution_note TEXT,
    resolved_by TEXT,
    resolved_at TIMESTAMPTZ,
    imported_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (spreadsheet_id, row_number)
);
CREATE INDEX IF NOT EXISTS idx_investor_form_submissions_email
    ON investor_form_submissions (lower(trim(COALESCE(investor_email, submitter_email, ''))));
CREATE INDEX IF NOT EXISTS idx_investor_form_submissions_status
    ON investor_form_submissions (status, submitted_at DESC);

CREATE TABLE IF NOT EXISTS investor_followup_state (
    workflow_key TEXT PRIMARY KEY,
    invitation_id BIGINT,
    subscription_id TEXT,
    investor_email TEXT NOT NULL,
    stage TEXT NOT NULL,
    invitation_reminders_sent INTEGER NOT NULL DEFAULT 0,
    payment_reminders_sent INTEGER NOT NULL DEFAULT 0,
    next_action_at TIMESTAMPTZ,
    last_sent_at TIMESTAMPTZ,
    arranged_payment_date DATE,
    communication_paused BOOLEAN NOT NULL DEFAULT FALSE,
    pause_reason TEXT,
    paused_stage TEXT,
    withdrawal_notice_started_at TIMESTAMPTZ,
    withdrawal_review_due_at TIMESTAMPTZ,
    last_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_investor_followup_due
    ON investor_followup_state (stage, next_action_at)
    WHERE communication_paused = FALSE;

CREATE TABLE IF NOT EXISTS investor_followup_events (
    id BIGSERIAL PRIMARY KEY,
    workflow_key TEXT NOT NULL REFERENCES investor_followup_state(workflow_key) ON DELETE CASCADE,
    event_key TEXT NOT NULL UNIQUE,
    event_type TEXT NOT NULL,
    delivery_status TEXT NOT NULL DEFAULT 'queued',
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE investor_form_submissions
    ADD COLUMN IF NOT EXISTS resolved_share_class TEXT;
ALTER TABLE investor_form_submissions
    ADD COLUMN IF NOT EXISTS detected_currency TEXT;
ALTER TABLE investor_form_submissions
    ADD COLUMN IF NOT EXISTS resolved_currency TEXT;
ALTER TABLE share_subscriptions
    ADD COLUMN IF NOT EXISTS payment_proof_external_url TEXT;
ALTER TABLE investor_followup_state
    ADD COLUMN IF NOT EXISTS paused_stage TEXT;
"""


class SubmissionResponse(BaseModel):
    id: int
    row_number: int
    submitted_at: Optional[str] = None
    email: Optional[str] = None
    full_name: Optional[str] = None
    id_number: Optional[str] = None
    share_class: Optional[str] = None
    price_per_share: Optional[float] = None
    num_shares: Optional[float] = None
    declared_total: Optional[float] = None
    calculated_total: Optional[float] = None
    status: str
    issue_codes: list[str] = Field(default_factory=list)
    linked_user_id: Optional[str] = None
    linked_invitation_id: Optional[int] = None
    linked_subscription_id: Optional[str] = None
    payment_proof_url: Optional[str] = None
    detected_currency: Optional[str] = None
    resolved_currency: Optional[str] = None


class ResolveAmountRequest(BaseModel):
    confirmed_total: Optional[Decimal] = Field(default=None, gt=0)
    confirmed_share_class: Optional[str] = Field(default=None, min_length=2, max_length=100)
    confirmed_currency: Optional[str] = Field(default=None, pattern="^(LSL|ZAR)$")
    note: str = Field(min_length=8, max_length=1000)


class ArrangementRequest(BaseModel):
    payment_date: str
    note: str = Field(min_length=4, max_length=1000)


class PaymentEvidenceRejectionRequest(BaseModel):
    reason: str = Field(min_length=8, max_length=1000)


async def _require_admin(user: AuthorizedUser) -> None:
    if not await check_user_has_any_role(user.sub, ["super_admin", "admin", "back_office"]):
        raise HTTPException(status_code=403, detail="Administrator access is required.")


async def ensure_schema(conn) -> None:
    await conn.execute(SCHEMA_SQL)


def _parse_csv_export(raw: bytes | str) -> list[list[str]]:
    text = raw.decode("utf-8-sig") if isinstance(raw, bytes) else raw
    return list(csv.reader(io.StringIO(text)))


def _fingerprint(submission: ParsedFormSubmission) -> str:
    import hashlib

    value = serialise_raw_cells(submission.raw_cells)
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


async def _link_identity(conn, email: str) -> tuple[Optional[str], Optional[int], Optional[int], list[str]]:
    issues: list[str] = []
    users = await conn.fetch(
        "SELECT user_id FROM user_profiles WHERE lower(trim(email)) = $1 ORDER BY updated_at DESC NULLS LAST",
        email,
    )
    if len(users) > 1:
        issues.append("MULTIPLE_USER_PROFILES_FOR_EMAIL")
    user_id = users[0]["user_id"] if len(users) == 1 else None

    invitations = await conn.fetch(
        """
        SELECT id, status, lead_id
        FROM invitations
        WHERE lower(trim(email)) = $1 AND role = 'investor'
          AND status IN ('sent', 'pending', 'accepted')
        ORDER BY CASE WHEN status = 'accepted' THEN 0 ELSE 1 END, created_at DESC
        """,
        email,
    )
    active_invitations = [row for row in invitations if row["status"] in ("sent", "pending")]
    if len(active_invitations) > 1:
        issues.append("MULTIPLE_ACTIVE_INVITATIONS_FOR_EMAIL")
    if active_invitations:
        invitation = active_invitations[0]
    else:
        invitation = invitations[0] if invitations else None
    invitation_id = invitation["id"] if invitation else None
    lead_id = invitation["lead_id"] if invitation and invitation["lead_id"] else None

    if lead_id is None:
        leads = await conn.fetch(
            "SELECT id FROM investor_leads WHERE lower(trim(email)) = $1 ORDER BY created_at DESC",
            email,
        )
        if len(leads) == 1:
            lead_id = leads[0]["id"]
        elif len(leads) > 1:
            issues.append("MULTIPLE_INVESTOR_LEADS_FOR_EMAIL")
    return user_id, invitation_id, lead_id, issues


async def _resolve_share_class(conn, label: Optional[str], price: Optional[Decimal]) -> tuple[Optional[str], list[str]]:
    if not label:
        return None, ["MISSING_SHARE_CLASS"]
    matches = await conn.fetch(
        "SELECT class_name, price_per_share FROM share_classes WHERE is_active = TRUE AND lower(trim(class_name)) = $1",
        label.strip().casefold(),
    )
    if not matches and re_normalize(label) == "ordinaryshares":
        matches = await conn.fetch(
            "SELECT class_name, price_per_share FROM share_classes WHERE is_active = TRUE AND class_name ILIKE '%ordinary%' ORDER BY class_name"
        )
    if len(matches) != 1:
        return None, ["SHARE_CLASS_MAPPING_REQUIRED"]
    actual = matches[0]["class_name"]
    issues = []
    if price is not None and Decimal(str(matches[0]["price_per_share"])) != price:
        issues.append("OFFER_PRICE_DIFFERS_FROM_CURRENT_SHARE_CLASS")
    return actual, issues


async def _attach_external_form_proof(conn, subscription_id: str, proof_url: Optional[str]) -> None:
    """Attach a Google Form file link without treating it as payment confirmation."""
    if not proof_url or not proof_url.startswith("https://"):
        return
    result = await conn.fetchrow(
        """
        UPDATE share_subscriptions
        SET payment_proof_external_url=COALESCE(payment_proof_external_url,$2),
            payment_proof_uploaded_at=CASE WHEN payment_proof_external_url IS NULL AND payment_proof_path IS NULL THEN NOW() ELSE payment_proof_uploaded_at END,
            payment_status=CASE WHEN payment_proof_external_url IS NULL AND payment_proof_path IS NULL AND COALESCE(payment_status,'pending') NOT IN ('paid','completed') THEN 'proof_submitted' ELSE payment_status END,
            updated_at=NOW()
        WHERE subscription_id=$1 AND payment_proof_external_url IS NULL AND payment_proof_path IS NULL
        RETURNING payment_status
        """,
        subscription_id,
        proof_url,
    )
    if result:
        await conn.execute(
            "UPDATE investor_followup_state SET stage='proof_review', next_action_at=NULL, updated_at=NOW() WHERE subscription_id=$1 AND stage NOT IN ('paid','withdrawn','paused')",
            subscription_id,
        )


def re_normalize(value: str) -> str:
    return "".join(character for character in value.casefold() if character.isalnum())


async def _materialize_submission(conn, submission_id: int, actor: Optional[str] = None) -> str:
    """Link a clean row to one subscription; never books payment or shares issued."""
    row = await conn.fetchrow("SELECT * FROM investor_form_submissions WHERE id = $1 FOR UPDATE", submission_id)
    if not row:
        return "not_found"
    if row["linked_subscription_id"]:
        await _attach_external_form_proof(conn, row["linked_subscription_id"], row["payment_proof_url"])
        return "already_linked"

    email = normalise_email(row["investor_email"] or row["submitter_email"])
    if not email:
        await conn.execute(
            "UPDATE investor_form_submissions SET status='needs_review', issue_codes=ARRAY['MISSING_INVESTOR_EMAIL'], updated_at=NOW() WHERE id=$1",
            submission_id,
        )
        return "needs_review"

    currency = (row["resolved_currency"] or row["detected_currency"] or "").upper()
    if currency not in ("LSL", "ZAR"):
        await conn.execute(
            "UPDATE investor_form_submissions SET status='needs_review', issue_codes=ARRAY['PAYMENT_CURRENCY_NOT_CONFIRMED'], updated_at=NOW() WHERE id=$1",
            submission_id,
        )
        return "needs_review"
    exchange_rate = Decimal("1")
    if currency == "ZAR":
        rate_value = await conn.fetchval(
            "SELECT rate FROM exchange_rates WHERE base_currency='LSL' AND target_currency='ZAR' ORDER BY date DESC LIMIT 1"
        )
        if not rate_value or Decimal(str(rate_value)) <= 0:
            await conn.execute(
                "UPDATE investor_form_submissions SET status='needs_review', issue_codes=ARRAY['CURRENCY_RATE_UNAVAILABLE'], updated_at=NOW() WHERE id=$1",
                submission_id,
            )
            return "needs_review"
        exchange_rate = Decimal(str(rate_value))

    selected_class = row["resolved_share_class"] or row["share_class"]
    raw_price = Decimal(str(row["price_per_share"])) if row["price_per_share"] is not None else None
    comparison_price = None if row["resolved_share_class"] or raw_price is None else amount_to_lsl(raw_price, currency, exchange_rate)
    class_name, class_issues = await _resolve_share_class(conn, selected_class, comparison_price)
    if class_name is None:
        await conn.execute(
            "UPDATE investor_form_submissions SET status='needs_review', issue_codes=$2, updated_at=NOW() WHERE id=$1",
            submission_id,
            class_issues,
        )
        return "needs_review"

    # Recompute amount from immutable source fields; a resolved amount is used
    # only after an administrator has explicitly documented the correction.
    amount_in_purchase_currency = Decimal(str(row["resolved_total"] or row["declared_total"]))
    calculated = Decimal(str(row["calculated_total"]))
    if row["resolved_total"] is None and amount_in_purchase_currency != calculated:
        await conn.execute(
            "UPDATE investor_form_submissions SET status='needs_review', issue_codes=ARRAY['AMOUNT_MISMATCH'], updated_at=NOW() WHERE id=$1",
            submission_id,
        )
        return "needs_review"
    amount = amount_to_lsl(amount_in_purchase_currency, currency, exchange_rate)
    if amount is None:
        await conn.execute(
            "UPDATE investor_form_submissions SET status='needs_review', issue_codes=ARRAY['CURRENCY_RATE_UNAVAILABLE'], updated_at=NOW() WHERE id=$1",
            submission_id,
        )
        return "needs_review"
    if row["num_shares"] != Decimal(str(row["num_shares"])).to_integral_value():
        await conn.execute(
            "UPDATE investor_form_submissions SET status='needs_review', issue_codes=ARRAY['FRACTIONAL_SHARE_QUANTITY'], updated_at=NOW() WHERE id=$1",
            submission_id,
        )
        return "needs_review"

    user_id, invitation_id, lead_id, identity_issues = await _link_identity(conn, email)
    if identity_issues:
        await conn.execute(
            "UPDATE investor_form_submissions SET status='needs_review', issue_codes=$2, updated_at=NOW() WHERE id=$1",
            submission_id,
            identity_issues,
        )
        return "needs_review"

    if user_id:
        # Bring source details into the single user profile only where fields
        # are empty. Existing values are never overwritten by a form response.
        profile_columns = await conn.fetch(
            """
            SELECT column_name FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = 'user_profiles'
            """
        )
        available_columns = {column["column_name"] for column in profile_columns}
        candidates = {
            "full_name": row["full_name"],
            "phone": row["phone"],
            "phone_number": row["phone"],
            "mobile_number": row["phone"],
            "physical_address": row["physical_address"],
            "address": row["physical_address"],
            "id_number": row["id_number"],
            "passport_number": row["id_number"],
        }
        for column_name, value in candidates.items():
            if value and column_name in available_columns:
                await conn.execute(
                    f"UPDATE user_profiles SET {column_name}=$1 WHERE user_id=$2 AND ({column_name} IS NULL OR trim({column_name}::text)='')",
                    value,
                    user_id,
                )
        await conn.execute(
            """
            INSERT INTO user_roles (user_id, role_id, assigned_by)
            SELECT $1, r.id, NULL FROM roles r
            WHERE r.role_name='investor'
              AND NOT EXISTS (SELECT 1 FROM user_roles ur WHERE ur.user_id=$1 AND ur.role_id=r.id)
            ON CONFLICT DO NOTHING
            """,
            user_id,
        )

    created_new_subscription = False

    # A prior manually-created subscription may already represent this form.
    # Link only an exact, near-date match. Ambiguous matches remain for review.
    existing = await conn.fetch(
        """
        SELECT subscription_id, user_id, invitation_id, lead_id
        FROM share_subscriptions
        WHERE lower(trim(email)) = $1
          AND COALESCE(id_number, '') = COALESCE($2, '')
          AND share_class = $3
          AND num_shares = $4
          AND ABS(total_amount - $5) < 0.01
          AND ($6::timestamptz IS NULL OR created_at BETWEEN $6::timestamptz - INTERVAL '14 days' AND $6::timestamptz + INTERVAL '14 days')
        ORDER BY created_at DESC
        LIMIT 3
        """,
        email,
        row["id_number"],
        class_name,
        int(row["num_shares"]),
        amount,
        row["submitted_at"],
    )
    if len(existing) > 1:
        await conn.execute(
            "UPDATE investor_form_submissions SET status='needs_review', issue_codes=ARRAY['MULTIPLE_POSSIBLE_EXISTING_SUBSCRIPTIONS'], updated_at=NOW() WHERE id=$1",
            submission_id,
        )
        return "needs_review"

    if existing:
        subscription_id = existing[0]["subscription_id"]
        await conn.execute(
            """
            UPDATE share_subscriptions
            SET user_id=COALESCE(user_id, $2),
                invitation_id=COALESCE(invitation_id, $3),
                lead_id=COALESCE(lead_id, $4),
                payment_proof_path=COALESCE(payment_proof_path, $5),
                payment_proof_external_url=COALESCE(payment_proof_external_url, $6),
                payment_proof_uploaded_at=CASE WHEN payment_proof_path IS NULL AND payment_proof_external_url IS NULL AND ($5::text IS NOT NULL OR $6::text IS NOT NULL) THEN NOW() ELSE payment_proof_uploaded_at END,
                payment_status=CASE WHEN payment_proof_path IS NULL AND payment_proof_external_url IS NULL AND ($5::text IS NOT NULL OR $6::text IS NOT NULL) AND COALESCE(payment_status,'pending') NOT IN ('paid','completed') THEN 'proof_submitted' ELSE payment_status END,
                updated_at=NOW()
            WHERE subscription_id=$1
            """,
            subscription_id,
            user_id,
            invitation_id,
            lead_id,
            None,
            row["payment_proof_url"],
        )
        await _attach_external_form_proof(conn, subscription_id, row["payment_proof_url"])
    else:
        if class_issues:
            await conn.execute(
                "UPDATE investor_form_submissions SET status='needs_review', issue_codes=$2, updated_at=NOW() WHERE id=$1",
                submission_id,
                class_issues,
            )
            return "needs_review"
        subscription_id = f"FORM-{row['row_number']:05d}-{str(row['source_fingerprint'])[:8].upper()}"
        await conn.execute(
            """
            INSERT INTO share_subscriptions (
                subscription_id, user_id, full_name, email, phone, id_number,
                num_shares, total_amount, amount_paid, payment_method,
                share_class, status, subscriber_type, payment_status,
                purchase_currency, purchase_exchange_rate, amount_in_purchase_currency,
                invitation_id, lead_id, admin_notes, payment_proof_external_url, payment_proof_uploaded_at
            ) VALUES (
                $1, $2, $3, $4, $5, $6,
                $7, $8, 0, 'one-time',
                $9, 'active', 'public', CASE WHEN $16::text IS NULL THEN 'pending' ELSE 'proof_submitted' END,
                $10, $11, $12, $13, $14, $15, $16, CASE WHEN $16::text IS NULL THEN NULL ELSE NOW() END
            )
            """,
            subscription_id,
            user_id,
            row["full_name"],
            email,
            row["phone"],
            row["id_number"],
            int(row["num_shares"]),
            amount,
            class_name,
            currency,
            exchange_rate,
            amount_in_purchase_currency,
            invitation_id,
            lead_id,
            f"Imported from Citizen Bank Subscription Form row {row['row_number']}. Payment remains unconfirmed.",
            row["payment_proof_url"],
        )
        created_new_subscription = True

    await conn.execute(
        """
        UPDATE investor_form_submissions
        SET status='linked', issue_codes=ARRAY[]::TEXT[], linked_user_id=$2,
            linked_invitation_id=$3, linked_lead_id=$4, linked_subscription_id=$5,
            updated_at=NOW()
        WHERE id=$1
        """,
        submission_id,
        user_id,
        invitation_id,
        lead_id,
        subscription_id,
    )
    await conn.execute(
        """
        INSERT INTO investor_followup_state (
            workflow_key, invitation_id, subscription_id, investor_email,
            stage, next_action_at
        ) VALUES ($1, $2, $3, $4,
                  CASE WHEN $5 THEN 'proof_review' ELSE 'payment_pending' END,
                  CASE WHEN $5 THEN NULL ELSE NOW() + INTERVAL '1 day' END)
        ON CONFLICT (workflow_key) DO UPDATE
        SET invitation_id=COALESCE(investor_followup_state.invitation_id, EXCLUDED.invitation_id),
            subscription_id=COALESCE(investor_followup_state.subscription_id, EXCLUDED.subscription_id),
            investor_email=EXCLUDED.investor_email,
            stage=CASE WHEN investor_followup_state.stage IN ('paid','withdrawn','paused') THEN investor_followup_state.stage WHEN $5 THEN 'proof_review' ELSE 'payment_pending' END,
            next_action_at=CASE WHEN investor_followup_state.stage IN ('paid','withdrawn','paused') THEN investor_followup_state.next_action_at WHEN $5 THEN NULL ELSE COALESCE(investor_followup_state.next_action_at, NOW() + INTERVAL '1 day') END,
            updated_at=NOW()
        """,
        f"subscription:{subscription_id}",
        invitation_id,
        subscription_id,
        email,
        bool(row["payment_proof_url"]),
    )
    if created_new_subscription:
        await conn.execute(
            """
            INSERT INTO investor_followup_events (workflow_key,event_key,event_type,delivery_status,details)
            VALUES ($1,$2,'subscription_created','pending',$3::jsonb)
            ON CONFLICT (event_key) DO NOTHING
            """,
            f"subscription:{subscription_id}",
            f"subscription:{subscription_id}:created-notifications",
            json.dumps({"source_row": row["row_number"]}),
        )
    return "created" if created_new_subscription else "linked"


async def import_csv_rows(conn, spreadsheet_id: str, sheet_name: str, rows: list[list[Any]]) -> dict[str, int]:
    await ensure_schema(conn)
    submissions = parse_form_rows(rows)
    imported = 0
    unchanged = 0
    linked = 0
    needs_review = 0
    changed_after_link = 0

    async with conn.transaction():
        for submission in submissions:
            key = source_key(spreadsheet_id, submission.row_number)
            fingerprint = _fingerprint(submission)
            prior = await conn.fetchrow("SELECT id, source_fingerprint, linked_subscription_id FROM investor_form_submissions WHERE source_key=$1 FOR UPDATE", key)
            if prior and prior["source_fingerprint"] == fingerprint:
                unchanged += 1
                if prior["linked_subscription_id"]:
                    await _attach_external_form_proof(conn, prior["linked_subscription_id"], submission.payment_proof_url)
                    linked += 1
                else:
                    state = await _materialize_submission(conn, prior["id"])
                    linked += int(state in ("linked", "created", "already_linked"))
                    needs_review += int(state == "needs_review")
                continue

            base_issues = list(submission.issues)
            if prior and prior["linked_subscription_id"]:
                base_issues.append("SOURCE_CHANGED_AFTER_LINK")
                changed_after_link += 1
            record = {
                "source_key": key,
                "spreadsheet_id": spreadsheet_id,
                "sheet_name": sheet_name,
                "row_number": submission.row_number,
                "source_fingerprint": fingerprint,
                "submitted_at": submission.submitted_at,
                "submitter_email": submission.submitter_email,
                "investor_email": submission.investor_email,
                "full_name": submission.full_name,
                "id_number": submission.id_number,
                "phone": submission.phone,
                "physical_address": submission.physical_address,
                "investor_type": submission.investor_type,
                "company_name": submission.company_name,
                "company_registration": submission.company_registration,
                "share_class": submission.share_class,
                "price_per_share": submission.price_per_share,
                "num_shares": submission.num_shares,
                "declared_total": submission.declared_total,
                "calculated_total": submission.calculated_total,
                "payment_method_notice": submission.payment_method_notice,
                "detected_currency": submission.detected_currency,
                "payment_proof_url": submission.payment_proof_url,
                "raw_cells": serialise_raw_cells(submission.raw_cells),
                "issue_codes": base_issues,
                "status": "needs_review" if base_issues else "imported",
            }
            if prior:
                await conn.execute(
                    """
                    UPDATE investor_form_submissions SET
                        source_fingerprint=$2, sheet_name=$3, submitted_at=$4,
                        submitter_email=$5, investor_email=$6, full_name=$7, id_number=$8,
                        phone=$9, physical_address=$10, investor_type=$11, company_name=$12,
                        company_registration=$13, share_class=$14, price_per_share=$15,
                        num_shares=$16, declared_total=$17, calculated_total=$18,
                        payment_method_notice=$19, payment_proof_url=$20, raw_cells=$21::jsonb,
                        detected_currency=$22, issue_codes=$23, status=$24,
                        resolved_total=CASE WHEN $25 THEN NULL ELSE resolved_total END,
                        resolved_share_class=CASE WHEN $25 THEN NULL ELSE resolved_share_class END,
                        resolved_currency=CASE WHEN $25 THEN NULL ELSE resolved_currency END,
                        resolution_note=CASE WHEN $25 THEN NULL ELSE resolution_note END,
                        resolved_by=CASE WHEN $25 THEN NULL ELSE resolved_by END,
                        resolved_at=CASE WHEN $25 THEN NULL ELSE resolved_at END,
                        updated_at=NOW()
                    WHERE id=$1
                    """,
                    prior["id"], record["source_fingerprint"], record["sheet_name"], record["submitted_at"],
                    record["submitter_email"], record["investor_email"], record["full_name"], record["id_number"],
                    record["phone"], record["physical_address"], record["investor_type"], record["company_name"],
                    record["company_registration"], record["share_class"], record["price_per_share"],
                    record["num_shares"], record["declared_total"], record["calculated_total"],
                    record["payment_method_notice"], record["payment_proof_url"], record["raw_cells"],
                    record["detected_currency"], record["issue_codes"], record["status"], bool(prior["linked_subscription_id"]),
                )
                if prior["linked_subscription_id"] or base_issues:
                    if prior["linked_subscription_id"]:
                        await _attach_external_form_proof(conn, prior["linked_subscription_id"], submission.payment_proof_url)
                    needs_review += 1
                    continue
                state = await _materialize_submission(conn, prior["id"])
                linked += int(state in ("linked", "created", "already_linked"))
                needs_review += int(state == "needs_review")
                continue

            submission_row = await conn.fetchrow(
                """
                INSERT INTO investor_form_submissions (
                    source_key, spreadsheet_id, sheet_name, row_number, source_fingerprint,
                    submitted_at, submitter_email, investor_email, full_name, id_number,
                    phone, physical_address, investor_type, company_name, company_registration,
                    share_class, price_per_share, num_shares, declared_total, calculated_total,
                    payment_method_notice, payment_proof_url, detected_currency, raw_cells, issue_codes, status
                ) VALUES (
                    $1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,
                    $16,$17,$18,$19,$20,$21,$22,$23,$24::jsonb,$25,$26
                ) RETURNING id
                """,
                record["source_key"], record["spreadsheet_id"], record["sheet_name"], record["row_number"], record["source_fingerprint"],
                record["submitted_at"], record["submitter_email"], record["investor_email"], record["full_name"], record["id_number"],
                record["phone"], record["physical_address"], record["investor_type"], record["company_name"], record["company_registration"],
                record["share_class"], record["price_per_share"], record["num_shares"], record["declared_total"], record["calculated_total"],
                record["payment_method_notice"], record["payment_proof_url"], record["detected_currency"], record["raw_cells"], record["issue_codes"], record["status"],
            )
            imported += 1
            if base_issues:
                needs_review += 1
                continue
            state = await _materialize_submission(conn, submission_row["id"])
            linked += int(state in ("linked", "created", "already_linked"))
            needs_review += int(state == "needs_review")

    return {
        "source_rows": len(submissions),
        "imported": imported,
        "unchanged": unchanged,
        "linked": linked,
        "needs_review": needs_review,
        "changed_after_link": changed_after_link,
    }


@router.post("/sync")
async def sync_form(user: AuthorizedUser) -> dict[str, Any]:
    """Read the configured Google Form response Sheet and idempotently reconcile it."""
    await _require_admin(user)
    result = await sync_google_form_data()
    from app.libs.investor_followups import process_subscription_created_notifications
    async with db_connection(use_admin=True) as conn:
        result["notifications"] = await process_subscription_created_notifications(conn)
    return result


async def sync_google_form_data() -> dict[str, Any]:
    """Shared sync entry for the admin button and once-daily automation."""
    spreadsheet_id = os.environ.get("INVESTOR_FORM_SPREADSHEET_ID", DEFAULT_SPREADSHEET_ID).strip()
    sheet_name = os.environ.get("INVESTOR_FORM_SHEET_NAME", DEFAULT_SHEET_NAME).strip()
    credentials = await get_valid_credentials()
    if not credentials:
        raise HTTPException(status_code=503, detail="Google Drive is not connected. Reconnect the approved Google account, then retry.")
    try:
        from app.libs.google_drive_service import GoogleDriveService

        service = GoogleDriveService().build_service(credentials)
        export = service.files().export(fileId=spreadsheet_id, mimeType="text/csv").execute()
        rows = _parse_csv_export(export)
    except Exception as error:
        raise HTTPException(status_code=502, detail=f"Google Form responses could not be read: {type(error).__name__}") from error

    try:
        async with db_connection(use_admin=True) as conn:
            result = await import_csv_rows(conn, spreadsheet_id, sheet_name, rows)
    except Exception as error:
        raise HTTPException(status_code=503, detail=f"Form data was read but could not be reconciled to the database: {type(error).__name__}") from error
    return {"success": True, "spreadsheet_id": spreadsheet_id, "sheet_name": sheet_name, **result}


@router.get("/submissions", response_model=list[SubmissionResponse])
async def list_submissions(user: AuthorizedUser, status: Optional[str] = None, limit: int = 200) -> list[SubmissionResponse]:
    await _require_admin(user)
    async with db_connection(use_admin=True) as conn:
        await ensure_schema(conn)
        if status:
            rows = await conn.fetch(
                "SELECT * FROM investor_form_submissions WHERE status=$1 ORDER BY submitted_at DESC NULLS LAST, row_number DESC LIMIT $2",
                status,
                min(max(limit, 1), 500),
            )
        else:
            rows = await conn.fetch(
                "SELECT * FROM investor_form_submissions ORDER BY submitted_at DESC NULLS LAST, row_number DESC LIMIT $1",
                min(max(limit, 1), 500),
            )
    return [
        SubmissionResponse(
            id=row["id"], row_number=row["row_number"],
            submitted_at=row["submitted_at"].isoformat() if row["submitted_at"] else None,
            email=normalise_email(row["investor_email"] or row["submitter_email"]),
            full_name=row["full_name"], id_number=row["id_number"], share_class=row["share_class"],
            price_per_share=float(row["price_per_share"]) if row["price_per_share"] is not None else None,
            num_shares=float(row["num_shares"]) if row["num_shares"] is not None else None,
            declared_total=float(row["declared_total"]) if row["declared_total"] is not None else None,
            calculated_total=float(row["calculated_total"]) if row["calculated_total"] is not None else None,
            status=row["status"], issue_codes=list(row["issue_codes"] or []),
            linked_user_id=row["linked_user_id"], linked_invitation_id=row["linked_invitation_id"],
            linked_subscription_id=row["linked_subscription_id"], payment_proof_url=row["payment_proof_url"],
            detected_currency=row["detected_currency"], resolved_currency=row["resolved_currency"],
        ) for row in rows
    ]


@router.post("/submissions/{submission_id}/resolve-total")
async def resolve_total(submission_id: int, body: ResolveAmountRequest, user: AuthorizedUser) -> dict[str, Any]:
    """Resolve a form amount discrepancy with an auditable admin decision."""
    await _require_admin(user)
    async with db_connection(use_admin=True) as conn:
        await ensure_schema(conn)
        async with conn.transaction():
            row = await conn.fetchrow("SELECT * FROM investor_form_submissions WHERE id=$1 FOR UPDATE", submission_id)
            if not row:
                raise HTTPException(status_code=404, detail="Form submission not found")
            active_share_class = body.confirmed_share_class or row["resolved_share_class"] or row["share_class"]
            confirmed_currency = (body.confirmed_currency or row["resolved_currency"] or row["detected_currency"] or "").upper()
            if confirmed_currency not in ("LSL", "ZAR"):
                raise HTTPException(status_code=422, detail="Choose whether the form amount was paid in Lesotho (LSL) or South Africa (ZAR).")
            exchange_rate = Decimal("1")
            if confirmed_currency == "ZAR":
                rate_value = await conn.fetchval(
                    "SELECT rate FROM exchange_rates WHERE base_currency='LSL' AND target_currency='ZAR' ORDER BY date DESC LIMIT 1"
                )
                if not rate_value or Decimal(str(rate_value)) <= 0:
                    raise HTTPException(status_code=409, detail="A current LSL-to-ZAR rate is required before this subscription can be linked. Update the exchange-rate settings, then retry.")
                exchange_rate = Decimal(str(rate_value))
            price_lsl = amount_to_lsl(Decimal(str(row["price_per_share"])), confirmed_currency, exchange_rate) if row["price_per_share"] is not None else None
            class_name, class_issues = await _resolve_share_class(
                conn,
                active_share_class,
                None if body.confirmed_share_class else price_lsl,
            )
            unresolved = set(row["issue_codes"] or []) - {"AMOUNT_MISMATCH", "SHARE_CLASS_MAPPING_REQUIRED", "OFFER_PRICE_DIFFERS_FROM_CURRENT_SHARE_CLASS", "PAYMENT_CURRENCY_NOT_CONFIRMED", "CURRENCY_RATE_UNAVAILABLE", "INVALID_PAYMENT_PROOF_LINK"}
            if unresolved:
                raise HTTPException(status_code=409, detail=f"Resolve these issues first: {', '.join(sorted(unresolved))}")
            if class_name is None:
                raise HTTPException(status_code=409, detail="Choose an active share class to continue.")
            if class_issues and body.confirmed_share_class is None:
                raise HTTPException(status_code=409, detail="The historical offer price differs from the current share class. Confirm the class and amount in your note before continuing.")
            if body.confirmed_total is None and "AMOUNT_MISMATCH" in set(row["issue_codes"] or []):
                raise HTTPException(status_code=422, detail="Enter the total amount confirmed by the administrator.")
            confirmed_total = body.confirmed_total or row["declared_total"]
            if confirmed_total is None:
                raise HTTPException(status_code=422, detail="A confirmed total is required.")
            await conn.execute(
                """
                UPDATE investor_form_submissions
                SET resolved_total=$2, resolved_share_class=$3, resolved_currency=$4,
                    resolution_note=$5, resolved_by=$6, resolved_at=NOW(),
                    issue_codes=ARRAY[]::TEXT[], status='imported', updated_at=NOW()
                WHERE id=$1
                """,
                submission_id, confirmed_total, class_name, confirmed_currency, body.note.strip(), user.sub,
            )
            result = await _materialize_submission(conn, submission_id, user.sub)
            if result not in ("linked", "created", "already_linked"):
                raise HTTPException(status_code=409, detail="The submission still requires identity, share-class or existing-record reconciliation.")
        from app.libs.investor_followups import process_subscription_created_notifications
        notifications = await process_subscription_created_notifications(conn)
        return {"success": True, "status": result, "submission_id": submission_id, "notifications": notifications}


@router.get("/workflows")
async def list_workflows(user: AuthorizedUser, limit: int = 200) -> list[dict[str, Any]]:
    await _require_admin(user)
    async with db_connection(use_admin=True) as conn:
        await ensure_schema(conn)
        rows = await conn.fetch(
            """
            SELECT f.workflow_key, f.invitation_id, f.subscription_id, f.investor_email,
                   f.stage, f.invitation_reminders_sent, f.payment_reminders_sent,
                   f.next_action_at, f.arranged_payment_date, f.communication_paused,
                   f.withdrawal_notice_started_at, f.withdrawal_review_due_at, f.last_error,
                   COALESCE(s.full_name, i.full_name) AS full_name,
                   s.total_amount, s.amount_paid, s.payment_status,
                   s.payment_proof_verified, i.status AS invitation_status
            FROM investor_followup_state f
            LEFT JOIN share_subscriptions s ON s.subscription_id=f.subscription_id
            LEFT JOIN invitations i ON i.id=f.invitation_id
            ORDER BY f.updated_at DESC LIMIT $1
            """,
            min(max(limit, 1), 500),
        )
    return [dict(row) for row in rows]


@router.post("/workflows/{workflow_key}/pause")
async def pause_workflow(workflow_key: str, note: str, user: AuthorizedUser) -> dict[str, Any]:
    await _require_admin(user)
    async with db_connection(use_admin=True) as conn:
        await ensure_schema(conn)
        result = await conn.execute(
            """
            UPDATE investor_followup_state
            SET communication_paused=TRUE, pause_reason=$2,
                paused_stage=CASE WHEN stage='paused' THEN paused_stage ELSE stage END,
                stage='paused',
                next_action_at=NULL, updated_at=NOW()
            WHERE workflow_key=$1
            """,
            workflow_key,
            note.strip()[:1000],
        )
    if result.split()[-1] == "0":
        raise HTTPException(status_code=404, detail="Investor follow-up workflow not found")
    return {"success": True, "workflow_key": workflow_key, "communication_paused": True}


@router.post("/workflows/{workflow_key}/resume")
async def resume_workflow(workflow_key: str, user: AuthorizedUser) -> dict[str, Any]:
    await _require_admin(user)
    async with db_connection(use_admin=True) as conn:
        await ensure_schema(conn)
        row = await conn.fetchrow("SELECT * FROM investor_followup_state WHERE workflow_key=$1", workflow_key)
        if not row:
            raise HTTPException(status_code=404, detail="Investor follow-up workflow not found")
        if not row["communication_paused"]:
            raise HTTPException(status_code=409, detail="This follow-up is not paused.")
        stage = row["paused_stage"] or ("payment_pending" if row["subscription_id"] else "invited")
        next_action_at = datetime.now().astimezone()
        if row["subscription_id"]:
            subscription = await conn.fetchrow(
                "SELECT status, payment_status, payment_proof_verified, amount_paid, total_amount FROM share_subscriptions WHERE subscription_id=$1",
                row["subscription_id"],
            )
            if subscription and (subscription["status"] in ("completed", "cancelled", "withdrawn")
                                 or subscription["payment_status"] in ("paid", "completed")
                                 or Decimal(str(subscription["amount_paid"] or 0)) >= Decimal(str(subscription["total_amount"] or 0))):
                stage = "withdrawn" if subscription["status"] in ("cancelled", "withdrawn") else "paid"
                next_action_at = None
            elif subscription and subscription["payment_status"] in ("proof_submitted", "payment_reported") and subscription["payment_proof_verified"] is not True:
                stage = "proof_review"
                next_action_at = None
            elif stage not in ("payment_pending", "withdrawal_notice", "withdrawal_review"):
                stage = "payment_pending"
        else:
            invitation_status = await conn.fetchval(
                "SELECT status FROM invitations WHERE id=$1", row["invitation_id"]
            ) if row["invitation_id"] else None
            if invitation_status == "accepted":
                stage = "accepted"
                next_action_at = None
            elif stage not in ("invited",):
                stage = "invited"
        await conn.execute(
            """
            UPDATE investor_followup_state
            SET communication_paused=FALSE, pause_reason=NULL, stage=$2,
                paused_stage=NULL, next_action_at=$3, updated_at=NOW()
            WHERE workflow_key=$1
            """,
            workflow_key,
            stage,
            next_action_at,
        )
    return {"success": True, "workflow_key": workflow_key, "communication_paused": False}


@router.post("/workflows/{workflow_key}/enable-payment-reminders")
async def enable_payment_reminders(workflow_key: str, user: AuthorizedUser) -> dict[str, Any]:
    """Enable reminders for a verified partial payment with a balance remaining."""
    await _require_admin(user)
    async with db_connection(use_admin=True) as conn:
        await ensure_schema(conn)
        row = await conn.fetchrow(
            """
            SELECT f.workflow_key, s.total_amount, s.amount_paid,
                   s.status, s.payment_proof_verified
            FROM investor_followup_state f
            JOIN share_subscriptions s ON s.subscription_id=f.subscription_id
            WHERE f.workflow_key=$1
            FOR UPDATE
            """,
            workflow_key,
        )
        if not row:
            raise HTTPException(status_code=404, detail="Investor follow-up workflow not found")
        total = Decimal(str(row["total_amount"] or 0))
        paid = Decimal(str(row["amount_paid"] or 0))
        if row["status"] in ("completed", "cancelled", "withdrawn") or paid >= total:
            raise HTTPException(status_code=409, detail="This subscription has no outstanding balance to remind about.")
        if row["payment_proof_verified"] is not True:
            raise HTTPException(status_code=409, detail="Payment evidence must be verified before enabling reminders for this workflow.")
        await conn.execute(
            """
            UPDATE investor_followup_state
            SET communication_paused=FALSE, pause_reason=NULL, paused_stage=NULL,
                stage='payment_pending', next_action_at=NOW(), last_error=NULL, updated_at=NOW()
            WHERE workflow_key=$1
            """,
            workflow_key,
        )
    return {"success": True, "workflow_key": workflow_key, "communication_paused": False, "stage": "payment_pending"}


@router.post("/workflows/{workflow_key}/reject-payment-evidence")
async def reject_payment_evidence(
    workflow_key: str,
    body: PaymentEvidenceRejectionRequest,
    user: AuthorizedUser,
) -> dict[str, Any]:
    """Reject an incorrect payment proof without deleting the subscription record."""
    await _require_admin(user)
    reason = body.reason.strip()
    async with db_connection(use_admin=True) as conn:
        await ensure_schema(conn)
        row = await conn.fetchrow(
            """
            SELECT f.workflow_key, f.subscription_id, f.stage,
                   s.payment_status, s.payment_proof_verified
            FROM investor_followup_state f
            JOIN share_subscriptions s ON s.subscription_id=f.subscription_id
            WHERE f.workflow_key=$1
            FOR UPDATE
            """,
            workflow_key,
        )
        if not row:
            raise HTTPException(status_code=404, detail="Investor follow-up workflow not found")
        if row["stage"] not in ("proof_review", "payment_pending") and row["payment_status"] not in ("proof_submitted", "payment_reported", "proof_rejected"):
            raise HTTPException(status_code=409, detail="This workflow is not awaiting payment evidence review.")
        await conn.execute(
            """
            UPDATE share_subscriptions
            SET payment_status='proof_rejected', payment_proof_verified=FALSE,
                admin_notes=LEFT(CONCAT(COALESCE(admin_notes, ''),
                    CASE WHEN COALESCE(admin_notes, '') = '' THEN '' ELSE E'\\n' END,
                    'Payment evidence rejected by ', $2, ': ', $3), 5000),
                updated_at=NOW()
            WHERE subscription_id=$1
            """,
            row["subscription_id"], user.sub, reason,
        )
        await conn.execute(
            """
            UPDATE investor_followup_state
            SET communication_paused=FALSE, pause_reason=NULL, paused_stage=NULL,
                stage='payment_pending', next_action_at=NOW(), last_error=$2, updated_at=NOW()
            WHERE workflow_key=$1
            """,
            workflow_key, f"payment_evidence_rejected: {reason}",
        )
    return {
        "success": True,
        "workflow_key": workflow_key,
        "payment_status": "proof_rejected",
        "stage": "payment_pending",
        "reason": reason,
    }


@router.post("/workflows/{workflow_key}/arrangement")
async def set_payment_arrangement(workflow_key: str, body: ArrangementRequest, user: AuthorizedUser) -> dict[str, Any]:
    await _require_admin(user)
    from datetime import date
    try:
        payment_date = date.fromisoformat(body.payment_date)
    except ValueError as error:
        raise HTTPException(status_code=422, detail="Payment date must use YYYY-MM-DD format") from error
    async with db_connection(use_admin=True) as conn:
        await ensure_schema(conn)
        workflow = await conn.fetchrow("SELECT * FROM investor_followup_state WHERE workflow_key=$1 FOR UPDATE", workflow_key)
        if not workflow or not workflow["subscription_id"]:
            raise HTTPException(status_code=404, detail="Subscription follow-up workflow not found")
        from app.libs.investor_followups import LOCAL_TZ
        if payment_date < datetime.now(LOCAL_TZ).date():
            raise HTTPException(status_code=422, detail="Payment arrangement date cannot be in the past")
        remind_at = datetime.combine(payment_date - timedelta(days=1), time(7, 0), tzinfo=LOCAL_TZ)
        await conn.execute(
            """
            UPDATE investor_followup_state
            SET arranged_payment_date=$2, stage='payment_pending',
                payment_reminders_sent=0, communication_paused=FALSE,
                pause_reason=NULL, paused_stage=NULL,
                withdrawal_notice_started_at=NULL, withdrawal_review_due_at=NULL,
                next_action_at=$3,
                last_error=NULL, updated_at=NOW()
            WHERE workflow_key=$1
            """,
            workflow_key,
            payment_date,
            remind_at,
        )
        await conn.execute(
            """
            INSERT INTO investor_followup_events (workflow_key,event_key,event_type,delivery_status,details)
            VALUES ($1,$2,'payment_arrangement_recorded','logged',$3::jsonb)
            ON CONFLICT (event_key) DO NOTHING
            """,
            workflow_key,
            f"{workflow_key}:arrangement:{payment_date.isoformat()}:{user.sub}",
            json.dumps({"payment_date": payment_date.isoformat(), "note": body.note.strip(), "recorded_by": user.sub}),
        )
    return {"success": True, "workflow_key": workflow_key, "payment_date": payment_date.isoformat()}
