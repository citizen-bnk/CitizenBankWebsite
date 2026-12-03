from datetime import datetime, timezone
from io import BytesIO
import base64

from fastapi import HTTPException
from PIL import Image
from pypdf import PdfReader
import pytest

from app.libs import investor_safe_documents as safe


def subscription():
    return {
        'full_name':'Example Investor','email':'example@citizen.test','phone':'27000000000',
        'id_number':'TEST-IDENTITY','street_address':'1 Test Road','city':'Maseru',
        'state_province':None,'postal_code':'100','country':'Lesotho','total_amount':10000,
        'num_shares':1000,'price_per_share':10,'source_reference':'CBTEST',
        'currency':'ZAR','amount_paid':0,'certificate_number':None,'subscription_id':'SUB-TEST',
    }


def test_approved_safe_fills_investor_terms_and_preserves_conversion_language():
    source=safe.TEMPLATE_FILE.read_text(encoding='utf-8')
    filled=safe._fill(source,subscription())
    assert '{{' not in filled
    assert 'Example Investor' in filled and 'CBTEST' in filled
    assert '10,000.00' in filled and '1,000' in filled
    assert 'Until a Conversion Event occurs' in filled
    pdf=safe._pdf(filled,2)
    text=' '.join(page.extract_text() or '' for page in PdfReader(BytesIO(pdf)).pages)
    assert 'Example Investor' in text and 'CBTEST' in text


def test_missing_identity_cannot_produce_signable_safe():
    row=subscription();row['id_number']=None
    with pytest.raises(HTTPException) as error:
        safe._fill(safe.TEMPLATE_FILE.read_text(encoding='utf-8'),row)
    assert error.value.status_code==409
    assert 'id' in error.value.detail


def test_signature_authorization_is_appended_without_rewriting_source_pdf():
    original=safe._pdf('SIMPLE AGREEMENT FOR FUTURE EQUITY\nInvestor: Example Investor\nSIGNATURES',2)
    image=Image.new('RGB',(250,90),'white');buffer=BytesIO();image.save(buffer,format='PNG')
    encoded=base64.b64encode(buffer.getvalue()).decode()
    signature=safe._signature_png(encoded)
    fingerprint=safe.SHA(original)
    signed=safe._signed_pdf(original,signature,'Example Investor',datetime.now(timezone.utc),fingerprint)
    pages=PdfReader(BytesIO(signed)).pages
    assert len(pages)==len(PdfReader(BytesIO(original)).pages)+1
    assert fingerprint in pages[-1].extract_text()
    assert b'Investor signing authorization' in pages[-1].extract_text().encode()
    assert safe.SHA(original)==fingerprint
