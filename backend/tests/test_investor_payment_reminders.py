from app.libs.investor_payment_reminders import SAFE_SHA, reminder_body
from app.libs.investor_safe_documents import SHA, TEMPLATE_FILE
import pytest


def test_reminder_uses_the_current_approved_safe_bank_details(monkeypatch):
    template_hash = SHA(TEMPLATE_FILE.read_bytes().replace(b"\r\n", b"\n"))
    assert template_hash == SAFE_SHA

    from app.libs import investor_payment_reminders
    monkeypatch.setattr(investor_payment_reminders, 'get_frontend_path', lambda path: 'https://citizenbank.co.ls' + path)
    subject, body = reminder_body("Sample Investor", "SUB-TEST-001", "CB100", 500.0, 1)
    assert subject == "A gentle reminder about your share subscription"
    assert "First National Bank South Africa" in body
    assert "Citizen Pay (Pty) Ltd" in body
    assert "63187396221" in body
    assert "250655" in body
    assert "CB100" in body
    assert "ZAR 500.00" in body
    assert "upload your proof of payment" in body
    assert "no more than two reminders" in body


@pytest.mark.asyncio
async def test_legacy_payment_reminder_route_uses_only_the_selected_queue(monkeypatch):
    from app.apis import scheduler as legacy_scheduler
    from app.libs import investor_payment_reminders

    monkeypatch.setenv("SCHEDULER_WEBHOOK_TOKEN", "test-token")

    async def queue_selected():
        return {"queued": 2}

    monkeypatch.setattr(investor_payment_reminders, "process_unpaid_reminders", queue_selected)
    response = await legacy_scheduler.daily_payment_reminders("Bearer test-token")

    assert response.success is True
    assert response.results == {"queued": 2}
