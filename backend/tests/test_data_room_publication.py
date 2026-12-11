from contextlib import asynccontextmanager

import pytest

from app.apis import data_room_investor as api


@pytest.mark.asyncio
async def test_broken_current_link_falls_back_to_accessible_edition(monkeypatch):
    rows = [
        dict(id=3, category_id=3, category_name='Investment Documents', document_name='Pitch v3',
             file_size=100, version='3.0', description=None, is_required_for_license=False,
             document_group='pitch', file_url='https://example.sharepoint.com/broken'),
        dict(id=2, category_id=3, category_name='Investment Documents', document_name='Pitch v2',
             file_size=100, version='2.0', description=None, is_required_for_license=False,
             document_group='pitch', file_url='https://drive.google.com/file/d/older/view'),
    ]

    class Connection:
        async def fetch(self, *args):
            return rows

    @asynccontextmanager
    async def connection():
        yield Connection()

    async def access(*args):
        return {'has_access': True}

    async def link(url):
        return 'drive.google.com' in url

    monkeypatch.setattr(api, 'db_connection', connection)
    monkeypatch.setattr(api, 'check_user_has_access', access)
    monkeypatch.setattr(api, 'link_opens_for_investor', link)

    documents = await api.list_investor_documents(object())
    assert [document.id for document in documents] == [2]
