"""Retry private dossier filing and delivery; never sign or change an investment automatically."""
import os
import re
from html import escape
from fastapi import HTTPException
from fastapi.concurrency import run_in_threadpool
from app import runtime
from app.libs.database import db_connection
from app.libs.google_drive_helpers import get_valid_credentials
from app.libs.google_drive_service import GoogleDriveService
from app.libs.email_brand import button, render_email
from app.libs.email_queue import enqueue_email
from app.libs.investor_safe_documents import SHA
from app.libs.investor_signing_packs import hydrate, source_hash, _template_row, parse_terms

def q(value):
    return str(value).replace('\\','\\\\').replace("'","\\'")

def children(service, parent):
    result=[]
    token=None
    while True:
        page=service.files().list(q="'"+q(parent)+"' in parents and trashed=false",
            fields='nextPageToken,files(id,name,mimeType,webViewLink)',pageSize=1000,
            pageToken=token, supportsAllDrives=True,includeItemsFromAllDrives=True).execute()
        result.extend(page.get('files',[]))
        token=page.get('nextPageToken')
        if not token: return result

def folder(service, parent, name):
    found=[f for f in children(service,parent) if f['name']==name and f['mimeType']=='application/vnd.google-apps.folder']
    if len(found)>1: raise ValueError('DRIVE_FOLDER_AMBIGUOUS')
    if found: return found[0]['id']
    return service.files().create(body={'name':name,'mimeType':'application/vnd.google-apps.folder','parents':[parent]},
        fields='id',supportsAllDrives=True).execute()['id']

def file_pdf(service,parent,name,data,digest):
    from googleapiclient.http import MediaIoBaseUpload
    from io import BytesIO
    found=[f for f in children(service,parent) if f['name']==name]
    if len(found)>1: raise ValueError('DRIVE_FILE_AMBIGUOUS')
    if found:
        file_id=found[0]['id']
        if SHA(service.files().get_media(fileId=file_id,supportsAllDrives=True).execute())!=digest:
            raise ValueError('DRIVE_FILE_MISMATCH')
        return file_id
    if SHA(data)!=digest: raise ValueError('DOCUMENT_INTEGRITY')
    return service.files().create(body={'name':name,'parents':[parent],'mimeType':'application/pdf'},
        media_body=MediaIoBaseUpload(BytesIO(data),mimetype='application/pdf',resumable=False),
        fields='id',supportsAllDrives=True).execute()['id']

def file_pack(credentials, root, pack, name, recipient, safe, cert):
    service=GoogleDriveService().build_service(credentials)
    base=re.match(r'CB[0-9]+',pack['document_reference']).group(0)
    candidates=[f for f in children(service,root) if f['mimeType']=='application/vnd.google-apps.folder'
        and re.search(r'(?<![A-Z0-9])'+re.escape(base)+r'(?![0-9])',f['name'],re.I)]
    if len(candidates)>1: raise ValueError('DRIVE_DOSSIER_AMBIGUOUS')
    dossier=candidates[0]['id'] if candidates else folder(service,root,
        re.sub(r'[\\/\r\n]',' ',name).strip()[:100]+'-'+base)
    pack_folder=folder(service,dossier,pack['document_reference']+' - v'+str(pack['version']))
    prefix=pack['document_reference']+'-v'+str(pack['version'])
    permissions=service.permissions().list(fileId=pack_folder,fields='permissions(id,type,role,emailAddress)',
        supportsAllDrives=True).execute().get('permissions',[])
    if any(p.get('type') in ('anyone','domain') for p in permissions):
        raise ValueError('DRIVE_FOLDER_NOT_PRIVATE')
    safe_id=file_pdf(service,pack_folder,'SAFE-'+prefix+'.pdf',safe,pack['signed_safe_hash'])
    cert_id=file_pdf(service,pack_folder,'Certificate-'+prefix+'.pdf',cert,pack['signed_certificate_hash'])
    if not any(p.get('type')=='user' and (p.get('emailAddress') or '').lower()==recipient.lower()
               for p in permissions):
        service.permissions().create(fileId=pack_folder,body={'type':'user','role':'reader','emailAddress':recipient},
            sendNotificationEmail=False,supportsAllDrives=True,fields='id').execute()
    return pack_folder,safe_id,cert_id,'https://drive.google.com/drive/folders/'+pack_folder

async def current_source(conn, pack):
    sub=await conn.fetchrow('SELECT * FROM share_subscriptions WHERE subscription_id=$1',pack['subscription_id'])
    if not sub or sub['status'] in ('cancelled','withdrawn','rejected'):
        return None,None
    data=await hydrate(conn,sub,pack['document_reference'])
    template=await _template_row(conn)
    return data,source_hash(data,template,parse_terms(pack['terms']))

async def process_signing_packs():
    stats={'filed':0,'review':0,'retry':0}
    async with db_connection() as conn:
        locked=await conn.fetchval("SELECT pg_try_advisory_lock(hashtext('citizen:signing-pack-worker'))")
        if not locked: return stats
        try:
            packs=await conn.fetch("""SELECT * FROM investor_signing_packs
                WHERE status IN ('awaiting_ceo','signed','filing','published')
                ORDER BY updated_at LIMIT 100""")
            for pack in packs:
                try:
                    sub,fingerprint=await current_source(conn,pack)
                    if fingerprint!=pack['source_hash']:
                        await conn.execute("""UPDATE investor_signing_packs SET status='needs_review',
                            last_issue='SUBSCRIPTION_CHANGED',updated_at=now() WHERE id=$1 AND status=$2""",
                            pack['id'],pack['status'])
                        stats['review']+=1
                        continue
                    if pack['status'] in ('awaiting_ceo','published'):
                        await conn.execute('UPDATE investor_signing_packs SET updated_at=now() WHERE id=$1',pack['id'])
                        continue
                    root=os.environ.get('CITIZEN_INVESTOR_DOSSIER_FOLDER_ID','').strip()
                    if not root: raise ValueError('DRIVE_DOSSIER_ROOT_NOT_CONFIGURED')
                    recipient=await conn.fetchval("""SELECT p.email FROM user_profiles p
                        WHERE p.user_id=$1 AND p.status='active' AND p.email_verified=true
                        AND lower(trim(p.email))=lower(trim($2))""",sub['user_id'],sub['email'])
                    if not recipient and sub.get('investor_person_id'):
                        recipient=await conn.fetchval("""SELECT p.email FROM platform.identity_mapping m
                            JOIN user_profiles p ON p.user_id=m.subject
                            WHERE m.person_id=$1 AND m.provider='stack_auth' AND m.status='verified'
                            AND p.status='active' AND p.email_verified=true AND lower(trim(p.email))=lower(trim($2))""",
                            sub['investor_person_id'],sub['email'])
                    if not recipient: raise ValueError('INVESTOR_EMAIL_NOT_VERIFIED')
                    credentials=await get_valid_credentials()
                    if not credentials: raise ValueError('DRIVE_NOT_CONNECTED')
                    safe=await run_in_threadpool(runtime.storage.binary.get,pack['signed_safe_key'])
                    cert=await run_in_threadpool(runtime.storage.binary.get,pack['signed_certificate_key'])
                    if SHA(safe)!=pack['signed_safe_hash'] or SHA(cert)!=pack['signed_certificate_hash']:
                        raise ValueError('DOCUMENT_INTEGRITY')
                    await conn.execute("UPDATE investor_signing_packs SET status='filing',updated_at=now() WHERE id=$1 AND status IN ('signed','filing')",pack['id'])
                    folder_id,safe_id,cert_id,url=await run_in_threadpool(file_pack,credentials,root,pack,
                        sub['full_name'],recipient,safe,cert)
                    async with conn.transaction():
                        latest=await conn.fetchrow('SELECT * FROM investor_signing_packs WHERE id=$1 FOR UPDATE',pack['id'])
                        _,current=await current_source(conn,latest)
                        if latest['status']!='filing' or current!=latest['source_hash']:
                            raise ValueError('SUBSCRIPTION_CHANGED')
                        title='Your Citizen Digital investment documents'
                        body=render_email(title,'<p>Hi '+escape(sub['full_name'])+',</p><p>The CEO has signed your SAFE and conditional certificate for '+
                            escape(pack['document_reference'])+'. SAFE conversion remains pending. Sign in to Google with your verified email to open your private folder.</p>'+
                            '<p>'+button('Open my documents',url)+'</p>')
                        await enqueue_email(recipient,sub['full_name'],subject=title,body_html=body,
                            created_by='investment_documents',recipient_id=sub['user_id'],conn=conn,
                            dedupe_key='ceo-pack-delivery:'+str(pack['id']),communication_scope='investor')
                        await conn.execute("""UPDATE investor_signing_packs SET status='published',drive_folder_id=$1,
                            drive_safe_id=$2,drive_certificate_id=$3,drive_url=$4,last_issue=NULL,updated_at=now()
                            WHERE id=$5""",folder_id,safe_id,cert_id,url,pack['id'])
                    stats['filed']+=1
                except Exception as exc:
                    code=str(exc) if isinstance(exc,ValueError) and re.fullmatch(r'[A-Z_]+',str(exc)) else 'DRIVE_OR_STORAGE_UNAVAILABLE'
                    await conn.execute("""UPDATE investor_signing_packs SET last_issue=$1,updated_at=now()
                        WHERE id=$2 AND status<>'superseded'""",code,pack['id'])
                    stats['retry']+=1
        finally:
            await conn.execute("SELECT pg_advisory_unlock(hashtext('citizen:signing-pack-worker'))")
    return stats
