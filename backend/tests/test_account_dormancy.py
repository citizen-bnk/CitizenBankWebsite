from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.libs import account_dormancy as dormancy


@pytest.mark.asyncio
async def test_restrictions_require_legal_review():
    with pytest.raises(HTTPException) as exc:
        await dormancy.restrict(AsyncMock(), {'id':'case','investor_user_id':'owner'}, {}, 'admin')
    assert exc.value.status_code == 422


@pytest.mark.asyncio
async def test_privileged_accounts_cannot_be_restricted(monkeypatch):
    monkeypatch.setattr(dormancy, 'is_privileged', AsyncMock(return_value=True))
    with pytest.raises(HTTPException) as exc:
        await dormancy.restrict(AsyncMock(), {'id':'case','investor_user_id':'owner'},
            {'legal_review_confirmed':True,'legal_review_reference':'Legal review 123'}, 'admin')
    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_unmatched_beneficiary_is_rejected(monkeypatch):
    monkeypatch.setattr(dormancy, 'is_privileged', AsyncMock(return_value=False))
    monkeypatch.setattr(dormancy, 'candidates', AsyncMock(return_value=[]))
    with pytest.raises(HTTPException) as exc:
        await dormancy.restrict(AsyncMock(), {'id':'case','investor_user_id':'owner'},
            {'legal_review_confirmed':True,'legal_review_reference':'Legal review 123','beneficiary_ids':['unknown']}, 'admin')
    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_recovery_requires_a_valid_reason():
    with pytest.raises(HTTPException) as exc:
        await dormancy.request_reactivation('owner', {'id':'00000000-0000-0000-0000-000000000001','reason':'short'})
    assert exc.value.status_code == 422


@pytest.mark.asyncio
async def test_account_gate_returns_recovery_code(monkeypatch):
    from app.auth.middleware import enforce_account_dormancy
    monkeypatch.setattr(dormancy, 'status', AsyncMock(return_value={'restricted':True}))
    with pytest.raises(HTTPException) as exc:
        await enforce_account_dormancy('owner')
    assert exc.value.status_code == 423
    assert exc.value.detail['code'] == 'ACCOUNT_DORMANT'
