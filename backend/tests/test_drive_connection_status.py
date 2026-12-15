import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.apis import google_drive_oauth as drive


@asynccontextmanager
async def empty_config():
    yield SimpleNamespace(fetchrow=AsyncMock(return_value=None))


@pytest.fixture
def admin(monkeypatch):
    monkeypatch.setattr(drive, 'require_drive_admin', AsyncMock())
    monkeypatch.setattr(drive, 'db_connection', empty_config)
    return SimpleNamespace(sub='test-admin')


def test_missing_client_is_reported_without_starting_oauth(monkeypatch, admin):
    monkeypatch.delenv('GOOGLE_DRIVE_CLIENT_ID', raising=False)
    monkeypatch.delenv('GOOGLE_DRIVE_CLIENT_SECRET', raising=False)
    result = asyncio.run(drive.get_config(admin))
    assert not result.is_connected
    assert result.connection_state == 'client_setup_required'
    with pytest.raises(HTTPException) as error:
        asyncio.run(drive.get_auth_url(admin))
    assert error.value.status_code == 503


def test_saved_authorization_is_reported(monkeypatch, admin):
    @asynccontextmanager
    async def saved_config():
        yield SimpleNamespace(fetchrow=AsyncMock(return_value={
            'dump_folder_id': None, 'dataroom_folder_id': None,
            'ai_model': 'gpt-4o-mini', 'confidence_threshold': 80,
            'auto_process_enabled': False, 'last_processed_at': None,
        }))
    monkeypatch.setattr(drive, 'db_connection', saved_config)
    monkeypatch.setattr(drive, 'drive_client_configured', lambda: True)
    monkeypatch.setattr(drive, 'get_valid_credentials', AsyncMock(return_value=object()))
    result = asyncio.run(drive.get_config(admin))
    assert result.is_connected
    assert result.connection_state == 'connected'


def test_refresh_failure_requires_reconnection(monkeypatch, admin):
    monkeypatch.setattr(drive, 'drive_client_configured', lambda: True)
    monkeypatch.setattr(drive, 'get_valid_credentials', AsyncMock(side_effect=RuntimeError('unavailable')))
    result = asyncio.run(drive.get_config(admin))
    assert not result.is_connected
    assert result.connection_state == 'reconnection_required'
    assert 'unavailable' not in result.connection_message
