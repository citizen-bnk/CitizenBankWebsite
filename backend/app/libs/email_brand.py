"""Citizen email presentation, derived from Citizen Bank Brand Development v0.2.
Email-safe fonts and solid-colour fallbacks preserve readability without web fonts/CSS.
"""
from html import escape
from html.parser import HTMLParser
from urllib.parse import urlparse
import re

NAVY='#1B2855'
PURPLE='#3D236C'
PINK='#CD266F'
CORAL='#EE664D'
GOLD='#FAC022'
MARKER='data-citizen-email="v1"'
LOGO='https://citizenbank.co.ls/brand/logo.png'

def button(label,url):
    if urlparse(url).scheme not in ('https','mailto'):raise ValueError('Use a secure email action URL.')
    return f'<a href="{escape(url,quote=True)}" style="display:inline-block;background:{PURPLE};color:#ffffff;padding:14px 24px;border-radius:8px;text-decoration:none;font-weight:bold;margin:8px 8px 8px 0">{escape(label)}</a>'

def render_email(title,content,preheader='',label='CITIZEN BANK',footer_extra=''):
    parser=BrandContent();parser.feed(content);parser.close();content=''.join(parser.parts)
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{escape(title)}</title></head>
<body {MARKER} style="margin:0;background:#F5F2FA;color:{NAVY};font-family:Arial,Helvetica,sans-serif">
<div style="display:none;max-height:0;overflow:hidden;mso-hide:all">{escape(preheader or title)}</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#F5F2FA"><tr><td align="center" style="padding:24px 12px">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" style="width:100%;max-width:600px;background:#ffffff;border-collapse:collapse">
<tr><td style="padding:28px 28px 22px;background:{NAVY};color:#ffffff"><img src="{LOGO}" width="56" height="56" alt="Citizen Bank" style="display:block;border:0;margin-bottom:16px"><span style="font-size:12px;letter-spacing:2px;color:#ffffff">{escape(label)}</span><h1 style="font-family:Arial,Helvetica,sans-serif;font-size:28px;line-height:1.25;margin:14px 0 0;font-weight:700;color:#ffffff">{escape(title)}</h1></td></tr>
<tr><td><table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td height="5" bgcolor="{PINK}"></td><td bgcolor="{CORAL}"></td><td bgcolor="{GOLD}"></td></tr></table></td></tr>
<tr><td style="padding:28px;font-size:16px;line-height:1.65;overflow-wrap:anywhere;color:{NAVY}">{content}</td></tr>
<tr><td style="padding:22px 28px;border-top:1px solid #E5DDEF;font-size:12px;line-height:1.7;color:#554D68"><strong>Citizen Digital Ltd · Proposed Citizen Bank</strong><br>Pre-licensing. No banking licence or real-money banking service is implied by this message.<br>We never ask for your password, PIN or verification code by email.<br><a href="mailto:admin@citizenbank.co.ls" style="color:{PURPLE}">Contact Citizen</a> · <a href="https://citizenbank.co.ls" style="color:{PURPLE}">Citizen website</a>{footer_extra}<br><span style="color:{PURPLE}">as long as you’re a citizen!</span></td></tr>
</table></td></tr></table></body></html>'''

class BrandContent(HTMLParser):
    """Preserve message text, tables and action destinations; discard obsolete presentation."""
    def __init__(self):
        super().__init__(convert_charrefs=True);self.parts=[];self.skip=0;self.stack=[]
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if tag in ('head','style','script','title'):
            self.skip+=1;return
        if self.skip:return
        if tag in ('html','body','meta','link'):return
        if tag=='a':
            url=a.get('href','')
            if urlparse(url).scheme not in ('https','http','mailto','tel'):self.stack.append(('a',''));return
            cta='button' in a.get('class','').lower() or 'cta' in a.get('class','').lower() or 'background' in a.get('style','').lower()
            style=f'color:{PURPLE};text-decoration:underline;overflow-wrap:anywhere' if not cta else f'display:inline-block;background:{PURPLE};color:#fff;padding:14px 24px;border-radius:8px;text-decoration:none;font-weight:bold;margin:8px 8px 8px 0'
            self.parts.append(f'<a href="{escape(url,quote=True)}" style="{style}">');self.stack.append(('a','</a>'));return
        if tag=='img':
            src=a.get('src','')
            if not src.startswith('https://') or 'logo' in src.lower() or a.get('width') in ('1','0'):return
            self.parts.append(f'<img src="{escape(src,quote=True)}" alt="{escape(a.get("alt",""),quote=True)}" style="max-width:100%;height:auto;border:0">');return
        styles={'h1':'font-size:24px;line-height:1.3','h2':'font-size:21px;line-height:1.3','h3':'font-size:18px;line-height:1.4','table':'border-collapse:collapse;width:100%;max-width:100%','td':'padding:8px;vertical-align:top','th':'padding:8px;text-align:left;border-bottom:1px solid #E5DDEF','p':'margin:0 0 16px','div':'margin:0 0 12px','li':'margin-bottom:8px','blockquote':'border-left:4px solid '+GOLD+';margin:16px 0;padding:0 16px'}
        allowed={'p','div','span','h1','h2','h3','h4','strong','b','em','i','u','ul','ol','li','table','thead','tbody','tr','th','td','br','hr','blockquote','small'}
        if tag in allowed:
            style=f' style="{styles[tag]}"' if tag in styles else ''
            self.parts.append(f'<{tag}{style}>')
    def handle_endtag(self,tag):
        if tag in ('head','style','script','title'):
            self.skip=max(0,self.skip-1);return
        if self.skip:return
        if tag=='a':
            if self.stack:self.parts.append(self.stack.pop()[1])
        elif tag in {'p','div','span','h1','h2','h3','h4','strong','b','em','i','u','ul','ol','li','table','thead','tbody','tr','th','td','blockquote','small'}:self.parts.append(f'</{tag}>')
    def handle_data(self,data):
        if not self.skip:self.parts.append(escape(data.replace('123 Financial Ave, Maseru, Lesotho','')))

def brand_outgoing(subject,content):
    if MARKER in content:return content
    parser=BrandContent();parser.feed(content);parser.close()
    return render_email(subject,''.join(parser.parts))

class TextContent(HTMLParser):
    def __init__(self):super().__init__();self.parts=[];self.skip=0
    def handle_starttag(self,tag,attrs):
        if tag in ('head','style','script'):self.skip+=1
        if not self.skip and tag=='a':self.parts.append(' '+dict(attrs).get('href','')+' ')
        if not self.skip and tag in ('p','div','br','tr','h1','h2','h3','li'):self.parts.append('\n')
    def handle_endtag(self,tag):
        if tag in ('head','style','script'):self.skip=max(0,self.skip-1)
    def handle_data(self,data):
        if not self.skip:self.parts.append(data)
def plain_email(content):
    parser=TextContent();parser.feed(content)
    return re.sub(r'\n\s*\n\s*\n','\n\n',''.join(parser.parts)).strip()
