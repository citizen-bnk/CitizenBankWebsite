"""Fill the approved original certificate PDF and SAFE Word template without rebuilding their layouts."""
import re
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile
from lxml import etree
from pypdf import PdfReader, PdfWriter
from reportlab.pdfgen import canvas
from reportlab.lib.utils import ImageReader
from fastapi import HTTPException
from fastapi.concurrency import run_in_threadpool
from app.libs.investor_safe_documents import SHA
from app.libs.google_drive_helpers import get_valid_credentials
from app.libs.google_drive_service import GoogleDriveService

ASSETS = Path(__file__).resolve().parents[1] / 'assets'
SAFE_DOCX = ASSETS / 'safe-new-subscription-original.docx'
CERT_PDF = ASSETS / 'cb-certificate-original.pdf'
TOPUP_DOCX = ASSETS / 'safe-topup-original.docx'
TOPUP_SHA = '409d2859d2d0f442f8601a4aecdce546fe459acfa608a53940b81a1ec0862650'
SAFE_DOCX_SHA = '9ebafd7296e75cc34aac2b6c932617565ac241e35d3bccfcb26e478ef2449393'
CERT_PDF_SHA = 'e2d893dd116fca21b0d29f3a53ddffd36627cbb53f78f32a94655fa851a0e090'
W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'

def fill_word(values, topup=False):
    raw = (TOPUP_DOCX if topup else SAFE_DOCX).read_bytes()
    if SHA(raw) != (TOPUP_SHA if topup else SAFE_DOCX_SHA):
        raise HTTPException(503, 'The approved SAFE Word template needs review.')
    out = BytesIO()
    with ZipFile(BytesIO(raw)) as src, ZipFile(out, 'w') as dst:
        for item in src.infolist():
            data = src.read(item.filename)
            if re.fullmatch(r'word/(document|header\d+|footer\d+|footnotes|endnotes)\.xml',item.filename):
                root = etree.fromstring(data)
                for paragraph in root.iter(W+'p'):
                    nodes = list(paragraph.iter(W+'t'))
                    text = ''.join(n.text or '' for n in nodes)
                    matches = list(re.finditer(r'\{\{([A-Z_]+)\}\}', text))
                    for match in reversed(matches):
                        field = match.group(1)
                        if field not in values:
                            raise HTTPException(503, 'Unsupported field in the approved SAFE template.')
                        offset = 0
                        spans = []
                        for n in nodes:
                            end = offset + len(n.text or '')
                            if end > match.start() and offset < match.end():
                                spans.append((n,offset,end))
                            offset = end
                        if not spans:
                            continue
                        first, start, end = spans[0]
                        last, last_start, _ = spans[-1]
                        if first is last:
                            old = first.text or ''
                            first.text = old[:match.start()-start] + str(values[field]) + old[match.end()-start:]
                        else:
                            first.text = (first.text or '')[:match.start()-start] + str(values[field])
                            for node, _, _ in spans[1:-1]:
                                node.text = ''
                            last.text = (last.text or '')[match.end()-last_start:]
                    # Replacements may span runs; preserve all other run properties.
                data = etree.tostring(root,xml_declaration=True,encoding='UTF-8',standalone=True)
            dst.writestr(item,data)
    return out.getvalue()

async def word_to_pdf(docx, label):
    """Use the connected Drive account to render the filled Word layout. Keep conversion private."""
    credentials = await get_valid_credentials()
    if not credentials:
        raise HTTPException(503, 'Connect Google Drive before preparing the SAFE PDF.')
    def convert():
        from googleapiclient.http import MediaIoBaseUpload
        service = GoogleDriveService().build_service(credentials)
        media = MediaIoBaseUpload(BytesIO(docx),mimetype='application/vnd.openxmlformats-officedocument.wordprocessingml.document')
        item = service.files().create(body={'name':label,'mimeType':'application/vnd.google-apps.document'},
                                      media_body=media,fields='id').execute()
        try:
            return service.files().export(fileId=item['id'],mimeType='application/pdf').execute()
        finally:
            # The converted working copy is not the signed document.
            try:
                service.files().update(fileId=item['id'],body={'trashed':True}).execute()
            except Exception:
                pass
    try:
        return await run_in_threadpool(convert)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, 'Google Drive could not render the SAFE template. Retry or check the Drive connection.') from None

def fill_certificate(name, quantity, reference):
    raw = CERT_PDF.read_bytes()
    if SHA(raw) != CERT_PDF_SHA:
        raise HTTPException(503, 'The approved certificate PDF needs review.')
    if not name or not reference or not isinstance(quantity,int) or quantity <= 0:
        raise HTTPException(409, 'A name, CB reference and positive reference unit count are required.')
    reader = PdfReader(BytesIO(raw))
    writer = PdfWriter()
    writer.clone_document_from_reader(reader)
    fields = {'NUMBER':f'{quantity:,}', 'CERTIFICATE No':reference,
              'INVESTOR NAME_es_:fullname':name.upper(), 'AQUISITION DATE_es_:date':'Pending conversion',
              'SECRETARY SIGNATURE_es_:signatureblock':''}
    if not set(fields).issubset(writer.get_fields() or {}):
        raise HTTPException(503, 'The approved certificate fields need review.')
    writer.update_page_form_field_values(None,fields,auto_regenerate=False,flatten=True)
    writer.remove_annotations(subtypes='/Widget')
    from pypdf.generic import NameObject
    writer.root_object.pop(NameObject('/AcroForm'),None)
    # Preserve the original artwork while replacing its ownership claims for an unconverted SAFE.
    overlay = BytesIO()
    c = canvas.Canvas(overlay,pagesize=(842,596))
    c.setFillColorRGB(1,1,1)
    c.rect(287,352,295,24,fill=1,stroke=0)
    c.rect(250,268,360,23,fill=1,stroke=0)
    c.rect(324,98,191,22,fill=1,stroke=0)
    c.setFillColorRGB(.05,.10,.28)
    c.setFont('Helvetica-Bold',12)
    c.drawCentredString(435,359,'IS THE SUBSCRIBER OF')
    c.drawCentredString(430,276,'SAFE REFERENCE UNITS - CONVERSION PENDING')
    c.setFont('Helvetica',9)
    c.drawCentredString(420,105,'CEO authorisation recorded on attached page')
    c.drawImage(str(ASSETS/'safe-conversion-pending.png'),650,130,width=125,height=125,preserveAspectRatio=True,mask='auto')
    c.save()
    overlay.seek(0)
    writer.pages[0].merge_page(PdfReader(overlay).pages[0])
    output=BytesIO(); writer.write(output)
    return output.getvalue()

def safe_values(sub, reference, date_label):
    address=', '.join(str(sub.get(k) or '').strip() for k in
                     ('street_address','city','state_province','postal_code','country') if sub.get(k))
    required={'INVESTOR_NAME':sub.get('full_name'),'INVESTOR_EMAIL':sub.get('email'),
              'INVESTOR_PHONE':sub.get('phone'),'INVESTOR_ID':sub.get('id_number'),
              'INVESTOR_ADDRESS':address,'PURCHASED_UNITS':sub.get('num_shares'),
              'AMOUNT':sub.get('total_amount')}
    missing=[k for k,v in required.items() if v is None or not str(v).strip()]
    if missing:
        raise HTTPException(409,'Complete the investor profile first: '+', '.join(missing))
    units=int(sub['num_shares'])
    if units<=0:
        raise HTTPException(409,'A positive SAFE reference unit count is required.')
    amount=float(sub['total_amount'])
    price=float(sub.get('price_per_share') or amount/units)
    paid=float(sub.get('amount_paid') or 0)
    return {**required,'REFERENCE':reference,'CURRENCY':'ZAR','UNIT_PRICE':f'{price:,.2f}',
            'PURCHASED_UNITS':f'{units:,}','AMOUNT':f'{amount:,.2f}','PREPARED_DATE':date_label,
            'PAYMENT_SUMMARY':f'Received: ZAR {paid:,.2f}. Outstanding: ZAR {max(0,amount-paid):,.2f}.'}
