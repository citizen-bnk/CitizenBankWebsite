from io import BytesIO
from pypdf import PdfReader
import pytest
from app.libs.subscriber_certificate import subscriber_certificate

def test_safe_preview_uses_supplied_artwork_and_pending_stamp():
    data=subscriber_certificate('Example Member',1000,'CB36-01','Pending',pending_safe=True)
    pdf=PdfReader(BytesIO(data));text=pdf.pages[0].extract_text()
    assert 'Example Member' in text and '1,000' in text and 'CB36-01' in text
    assert 'FULLY PAID ORDINARY' not in text
    assert 'SAFE REFERENCE UNITS' in text and 'UNSIGNED PREVIEW' in text
    assert pdf.metadata.subject=='SAFE conversion pending'
    assert len(pdf.pages[0].images)>0
    assert not pdf.get_fields()

def test_unpaid_ordinary_preview_does_not_claim_paid_shares():
    pdf=PdfReader(BytesIO(subscriber_certificate('Example Member',200,'PREVIEW-SUB','Pending',unpaid=True)))
    assert 'SUBSCRIBED SHARES - PAYMENT PENDING' in pdf.pages[0].extract_text()
    with pytest.raises(ValueError):subscriber_certificate('Example',0,'CB1','Pending')
