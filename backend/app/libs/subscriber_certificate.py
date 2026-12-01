"""Render the supplied CB certificate artwork without issuing shares or signing documents."""
from io import BytesIO
from pathlib import Path
from pypdf import PdfReader,PdfWriter
from reportlab.pdfgen import canvas
from reportlab.pdfbase.pdfmetrics import stringWidth
ASSETS=Path(__file__).resolve().parents[1]/'assets'

def subscriber_certificate(holder,quantity,reference,date_label,pending_safe=False,unpaid=False,share_class='B',preview=True,sample=False):
    if not isinstance(quantity,int) or quantity<=0:raise ValueError('A confirmed positive quantity is required.')
    if not holder or not reference:raise ValueError('Subscriber and reference are required.')
    writer=PdfWriter();writer.add_blank_page(width=842,height=596)
    page=writer.pages[0];overlay=BytesIO();c=canvas.Canvas(overlay,pagesize=(842,596))
    c.drawImage(str(ASSETS/'subscriber-certificate-artwork.png'),0,0,width=842,height=596)
    def text(value,x,y,width,size=16):
        value=str(value).replace('\n',' ').replace('\r',' ')
        while stringWidth(value,'Helvetica-Bold',size)>width and size>7:size-=.5
        if stringWidth(value,'Helvetica-Bold',size)>width:raise ValueError('Certificate detail is too long. Review the subscriber record.')
        c.setFillColorRGB(.07,.1,.22);c.setFont('Helvetica-Bold',size);c.drawString(x,y,value)
    text(holder,270,390,300,18);text(f'{quantity:,}',215,307,355,20)
    text(reference,173,217,96,12)
    c.setFillColorRGB(1,1,1);c.rect(342,178,152,24,fill=1,stroke=0)
    text(date_label or 'Pending',345,187,148,11)
    if pending_safe or unpaid or preview:
        c.setFillColorRGB(1,1,1);c.rect(285,350,300,22,fill=1,stroke=0);c.rect(200,267,400,25,fill=1,stroke=0)
        text('SUBSCRIPTION RECORDED FOR',299,357,270,12)
        label='SAFE REFERENCE UNITS - CONVERSION PENDING' if pending_safe else ('SUBSCRIBED SHARES - PAYMENT PENDING' if unpaid else 'SUBSCRIBED SHARES - PREVIEW ONLY')
        text(label,218,276,370,12)
    elif share_class not in ('B','Class B'):
        c.setFillColorRGB(1,1,1);c.rect(200,267,400,25,fill=1,stroke=0)
        text('FULLY PAID ORDINARY CLASS '+str(share_class).replace('Class ','')+' SHARES',220,276,370,13)
    if pending_safe and not sample:
        c.drawImage(str(ASSETS/'safe-conversion-pending.png'),610,150,width=145,height=145,preserveAspectRatio=True,mask='auto')
    if pending_safe or share_class not in ('B','Class B'):
        c.setFillColorRGB(1,1,1);c.rect(79,188,110,16,fill=1,stroke=0)
        text('SAFE reference units' if pending_safe else 'Class '+str(share_class).replace('Class ','' )+' Shares',80,192,108,10)
    if preview:
        text('UNSIGNED PREVIEW - NOT ISSUED',275,91,310,11)
    if sample:
        c.saveState();c.translate(421,298);c.rotate(25);c.setFillColorRGB(.65,.08,.12)
        c.setFillAlpha(.24);c.setFont('Helvetica-Bold',100);c.drawCentredString(0,0,'SAMPLE');c.restoreState()
    status='Sample certificate' if sample else 'SAFE conversion pending' if pending_safe else 'Payment pending' if unpaid else 'Subscription preview' if preview else 'Certificate'
    c.save();overlay.seek(0);page.merge_page(PdfReader(overlay).pages[0]);writer.add_metadata({'/Title':'Citizen Bank '+status,'/Subject':status,'/Producer':'Citizen Bank controlled certificate renderer'})
    output=BytesIO();writer.write(output);return output.getvalue()
