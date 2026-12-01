from io import BytesIO
from unittest.mock import AsyncMock
import uuid
import pytest
from pypdf import PdfReader
from fastapi import HTTPException
from app.libs import certificate_evidence as api
from app.libs.subscriber_certificate import subscriber_certificate
from test_workflow_saves import workflow_db,user
from test_investor_administration import add_investor
from contextlib import asynccontextmanager


def test_sample_copy_labels_every_page_and_preserves_original():
    source=subscriber_certificate('Example Member',1000,'CBTEST','Pending')
    original=bytes(source)
    sample=api.sample_copy(source)
    assert source==original and b'SAMPLE' not in (PdfReader(BytesIO(source)).pages[0].extract_text() or '').encode()
    assert all('SAMPLE' in page.extract_text() for page in PdfReader(BytesIO(sample)).pages)
    assert PdfReader(BytesIO(sample)).metadata.subject.startswith('SAMPLE')


@pytest.mark.asyncio
async def test_evidence_lookup_is_scoped_to_the_selected_investor(monkeypatch):
    conn=AsyncMock();conn.fetchrow.return_value=None
    person=uuid.uuid4()
    with pytest.raises(HTTPException) as error:await api.reviewed_certificate(conn,person,'other-investor-certificate')
    assert error.value.status_code==404
    args=conn.fetchrow.call_args.args
    assert 'person_id=$1 AND evidence_key=$2' in args[0]
    assert args[1:]==(person,'other-investor-certificate')


@pytest.mark.asyncio
async def test_reviewed_unstamped_copy_is_sample_even_when_payment_is_confirmed():
    conn=AsyncMock();conn.fetchrow.return_value={'sample_required':True}
    assert await api.requires_sample(conn,uuid.uuid4(),'CBTEST',unpaid=False) is True
    conn.fetchrow.return_value=None
    assert await api.requires_sample(conn,uuid.uuid4(),'CBTEST',unpaid=True) is True


def test_sample_safe_preview_does_not_add_the_payment_confirmation_stamp():
    sample=PdfReader(BytesIO(subscriber_certificate('Example',1000,'CBTEST','Pending',pending_safe=True,sample=True)))
    stamped=PdfReader(BytesIO(subscriber_certificate('Example',1000,'CBTEST','Pending',pending_safe=True)))
    assert 'SAMPLE' in sample.pages[0].extract_text()
    assert len(sample.pages[0].images)<len(stamped.pages[0].images)


@pytest.mark.asyncio
async def test_portfolio_serves_private_sample_from_investor_scoped_record(workflow_db,monkeypatch):
    from app.libs import investor_portfolio
    conn=workflow_db;person=await add_investor(conn,user().sub,user().email)
    source=subscriber_certificate('Directory Investor',100,'CBTEST','Pending')
    await conn.execute('''INSERT INTO investor_certificate_evidence(evidence_key,person_id,reference,
        filename,source_kind,source_url,source_sha256,storage_key,stamp_status,sample_required,
        match_status,review_note,evidence)
        VALUES('test-evidence',$1,'CBTEST','source.pdf','dossier','https://example.test/source',
        $2,'private-test.pdf','unstamped',true,'matched','No reviewed stamp','{}')''',person,'a'*64)
    @asynccontextmanager
    async def connect():yield conn
    monkeypatch.setattr(investor_portfolio,'db_connection',connect)
    monkeypatch.setattr(api.runtime.storage.binary,'get',lambda key:source)
    response=await investor_portfolio.certificate_response({'person_id':str(person),'evidence_key':'test-evidence'},user())
    assert response.media_type=='application/pdf'
    assert 'SAMPLE' in PdfReader(BytesIO(response.body)).pages[0].extract_text()
    assert response.headers['cache-control']=='private, no-store'
    with pytest.raises(HTTPException) as error:
        await investor_portfolio.certificate_response({'person_id':str(person),'evidence_key':'another-person'},user())
    assert error.value.status_code==404
