"""Private, reviewed certificate copies. A stamp never converts a SAFE into shares."""
from io import BytesIO
from pypdf import PdfReader, PdfWriter
from reportlab.pdfgen import canvas
from fastapi import HTTPException
from fastapi.concurrency import run_in_threadpool
from app import runtime


def sample_copy(original: bytes) -> bytes:
    """Label a viewing copy; do not modify the archived original or its signatures."""
    reader=PdfReader(BytesIO(original));writer=PdfWriter()
    writer.clone_document_from_reader(reader)
    for page in writer.pages:
        width,height=float(page.mediabox.width),float(page.mediabox.height)
        overlay=BytesIO();c=canvas.Canvas(overlay,pagesize=(width,height))
        c.saveState();c.translate(width/2,height/2);c.rotate(25)
        c.setFillColorRGB(.65,.08,.12);c.setFillAlpha(.24)
        c.setFont('Helvetica-Bold',min(width,height)*.18)
        c.drawCentredString(0,0,'SAMPLE');c.restoreState()
        c.setFillColorRGB(.45,.04,.08);c.setFont('Helvetica-Bold',10)
        c.drawCentredString(width/2,18,'SAMPLE COPY - SOURCE CERTIFICATE HAS NO REVIEWED STAMP')
        c.save();overlay.seek(0);page.merge_page(PdfReader(overlay).pages[0])
    writer.add_metadata({'/Title':'Citizen Bank sample certificate copy','/Subject':'SAMPLE - unstamped source; original preserved'})
    result=BytesIO();writer.write(result);return result.getvalue()


async def reviewed_certificate(conn,person_id,evidence_key):
    if not isinstance(evidence_key,str) or len(evidence_key)>180:
        raise HTTPException(422,'Select a certificate record.')
    row=await conn.fetchrow('''SELECT storage_key,sample_required FROM investor_certificate_evidence
        WHERE person_id=$1 AND evidence_key=$2''',person_id,evidence_key)
    if not row:raise HTTPException(404,'Certificate record unavailable. Reload this portfolio.')
    try:
        original=await run_in_threadpool(runtime.storage.binary.get,row['storage_key'])
    except FileNotFoundError:
        raise HTTPException(404,'This certificate file is unavailable. Ask an administrator to restore the source file.') from None
    return await run_in_threadpool(sample_copy,original) if row['sample_required'] else original


async def requires_sample(conn,person_id,reference,unpaid=False):
    row=await conn.fetchrow('''SELECT sample_required FROM investor_certificate_evidence
        WHERE person_id=$1 AND reference=$2 AND match_status!='review'
        ORDER BY (source_kind='dossier') DESC,reviewed_at DESC,evidence_key LIMIT 1''',person_id,reference)
    return row['sample_required'] if row else unpaid
