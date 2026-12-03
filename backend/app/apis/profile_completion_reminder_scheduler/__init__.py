"""Compatibility route for the single investor follow-up scheduler."""
import hmac
import os

from fastapi import APIRouter, Header, HTTPException

router = APIRouter()


def _require_scheduler(authorization: str | None):
    secret = os.environ.get('CRON_SECRET', '')
    if not secret or not authorization or not hmac.compare_digest(authorization, f'Bearer {secret}'):
        raise HTTPException(401, 'Unauthorized')


@router.post('/process-reminders')
async def process_profile_completion_reminders(authorization: str | None = Header(default=None)):
    _require_scheduler(authorization)
    from app.libs.investor_engagement import process_engagement
    return await process_engagement()


@router.get('/reminder-stats')
async def get_reminder_stats(authorization: str | None = Header(default=None)):
    _require_scheduler(authorization)
    from app.libs.database import db_connection
    async with db_connection() as conn:
        row = await conn.fetchrow('''SELECT count(*) FILTER(WHERE stopped_at IS NULL) AS active,
            count(*) FILTER(WHERE stopped_at IS NULL AND next_due_at<=now()) AS due,
            count(*) FILTER(WHERE stop_reason='sequence_complete') AS completed
            FROM investor_engagement_state''')
    return dict(row)
