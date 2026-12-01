"""Watermarked previews from the approved Citizen Bank fillable certificate."""
from io import BytesIO
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from reportlab.pdfgen import canvas
from reportlab.lib.colors import HexColor

TEMPLATE_SOURCE = 'https://drive.google.com/file/d/1K0ICAxD2MeuKqQ_f0INBbIWHj0pekMsQ/view'
TEMPLATE = Path(__file__).resolve().parents[1] / 'assets' / 'share-certificate-template.pdf'


def preview_certificate(holder: str, quantity: int, reference: str, source_date: str, pending_safe: bool, sample: bool=False) -> bytes:
    from app.libs.subscriber_certificate import subscriber_certificate
    return subscriber_certificate(holder,quantity,reference,'Pending',pending_safe=pending_safe,preview=True,sample=sample)
