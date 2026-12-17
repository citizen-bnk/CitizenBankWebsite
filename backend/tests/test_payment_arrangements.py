from datetime import date
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from pypdf import PdfReader

from app.libs import payment_arrangements as arrangements


def test_deadline_excludes_service_day_weekends_and_holidays():
    served = date(2026, 12, 18)  # Friday
    assert arrangements.working_deadline(served, {date(2026, 12, 25), date(2026, 12, 28)},
        date(2026, 1, 1), date(2027, 12, 31)) == date(2027, 1, 11)


def test_deadline_requires_complete_calendar():
    with pytest.raises(HTTPException) as exc:
        arrangements.working_deadline(date(2026, 12, 18), set(), date(2026, 1, 1), date(2026, 12, 31))
    assert exc.value.status_code == 409


def test_payment_allocation_is_oldest_first():
    schedule = [{'amount': Decimal('500'), 'due_on': date(2026, 12, 1)},
                {'amount': Decimal('500'), 'due_on': date(2026, 12, 15)},
                {'amount': Decimal('500'), 'due_on': date(2027, 1, 1)}]
    assert arrangements.overdue(schedule, Decimal('800'), Decimal('1500'), date(2026, 12, 17)) == Decimal('300')
    assert arrangements.overdue(schedule, Decimal('800'), Decimal('1500'), date(2026, 12, 15)) == 0
    progress=arrangements.schedule_progress(schedule,Decimal('800'),Decimal('1500'),date(2026,12,17))
    assert [row['state'] for row in progress]==['paid','overdue','upcoming']
    assert progress[1]['remaining']==Decimal('300')


@pytest.mark.parametrize('value', ['NaN', 'Infinity', '-1', '0', '1.001', 'not a number'])
def test_invalid_amounts_are_rejected(value):
    with pytest.raises(HTTPException):
        arrangements.money(value)


def test_templates_require_known_fields_and_render_pdf():
    template = 'Notice for {{name}} concerning {{subscription}}. Amount {{amount}}. Respond by {{deadline}}.'
    assert arrangements.check_template(template) == template
    with pytest.raises(HTTPException):
        arrangements.check_template(template + ' {{unknown}}')
    rendered = arrangements.render_template(template, {'name':'Test Investor','subscription':'CB1',
        'amount':'LSL 500.00','deadline':'2027-01-11'})
    pdf = arrangements.document_pdf('Withdrawal notice', rendered, 'TEST')
    assert 'Test Investor' in PdfReader(BytesIO(pdf)).pages[0].extract_text()


@pytest.mark.asyncio
async def test_signature_requires_explicit_authorization():
    with pytest.raises(HTTPException) as exc:
        await arrangements.sign_agreement('test-user', {'authorize': False})
    assert exc.value.status_code == 422


@pytest.mark.asyncio
async def test_finalization_requires_resolution_and_register_confirmation():
    with pytest.raises(HTTPException) as exc:
        await arrangements.finalize({'resolution_reference':'','register_reconciled':False}, 'admin')
    assert exc.value.status_code == 422


@pytest.mark.asyncio
async def test_admin_actions_record_the_authenticated_subject(monkeypatch):
    handler=AsyncMock(return_value={'saved':True})
    monkeypatch.setattr(arrangements,'save_policy',handler)
    assert await arrangements.admin_action('policy',{},SimpleNamespace(sub='admin-subject'))=={'saved':True}
    handler.assert_awaited_once_with({},'admin-subject')
