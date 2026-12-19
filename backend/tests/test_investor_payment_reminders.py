from app.libs.investor_payment_reminders import reminder_body
import pytest


def test_reminder_links_to_configured_country_payment_options(monkeypatch):
    from app.libs import investor_payment_reminders
    monkeypatch.setattr(investor_payment_reminders, 'get_frontend_path', lambda path: 'https://citizenbank.co.ls' + path)
    subject, body = reminder_body("Sample Investor", "SUB-TEST-001", "CB100", 500.0, 1, 'ZAR', daily=True)
    assert subject == "A gentle reminder about your share subscription"
    assert "choose South Africa or Lesotho" in body
    assert "https://citizenbank.co.ls/my-subscriptions?subscription=SUB-TEST-001&amp;action=pay" in body
    assert "CB100" in body
    assert "ZAR 500.00" in body
    assert "upload your proof of payment" in body
    assert "up to five days" in body
    assert "63187396221" not in body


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
