import {useUserRoles} from 'utils/useUserRoles';
'use client';

import { useEffect, useRef, useState } from 'react';
import {SigningRequest} from './SigningRequest';
import {investorDocumentRequest} from '@/utils/investorDocuments';
import {openInvestorDossierDocument} from '@/utils/investorAdministration';

type Portfolio = {
  person_id:string; name:string; email:string|null; contact_status:string; activation_status:string;
  holdings:{source_sheet:string;source_row:number;kind:string;quantity:number;reference:string|null;cb_number:string|null;
    reconciliation_status:string;review_note:string|null;units_under_review:number|null}[];
  subscriptions:{subscription_id:string;num_shares:number|null;amount_paid:number;total_amount:number;status:string;instrument_type:string|null}[];
  signing_packs?:{subscription_id:string;document_reference:string;version:number;status:string;last_issue?:string;drive_url?:string}[];
  safe_documents?:{id:string;subscription_id:string;version:number;status:string;prepared_at:string}[];
  certificates:{certificate_number:string;shares_count:number;share_class:string;status:string;issue_date:string}[];
  source_evidence?:{source_sheet:string;source_row:number;source_date:string;source_url:string;source_data:Record<string,string>;review_status:string;review_note:string}[];
  source_documents:{title:string;source_url:string;review_note:string}[];
  beneficiaries?:{id:string;full_name:string;identity_type:string|null;identity_number:string|null;nationality:string|null;relationship:string|null;is_self:boolean;profile_status:string}[];
  dossier_documents?:{id:string;document_kind:string;filename:string;created_at:string}[];
  share_admin_mandates?:{id:string;delegate_name:string|null;delegate_email:string|null;reason:string;status:string;evidence_filename:string|null}[];
  template_source:string;
  certificate_evidence?:{evidence_key:string;reference:string;filename:string;source_kind:string;stamp_status:string;sample_required:boolean;match_status:string;review_note:string;email_evidence:{date:string;to:string[];subject:string}[]}[];
};

async function action(operation:string,data:Record<string,unknown>) {
  const response=await fetch('/api/institutional-operations',{
    method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({operation,data}),
    signal:AbortSignal.timeout(45000),
  });
  if(!response.ok) {
    const issue=await response.json().catch(()=>null);
    throw new Error(issue?.error||'The request could not be confirmed. Retry.');
  }
  return response;
}

export function InvestorPortfolio({personId,onClose,transport=action}:{personId:string;onClose:()=>void;transport?:(operation:string,data:Record<string,unknown>)=>Promise<Response>}) {
  const {roles}=useUserRoles();
  const isSuperAdmin=roles.includes('super_admin');
  const dialog=useRef<HTMLDialogElement>(null);
  const [portfolio,setPortfolio]=useState<Portfolio>();
  const [error,setError]=useState('');
  const [busy,setBusy]=useState(false);
  const [pdf,setPdf]=useState<string>();
  const [notice,setNotice]=useState('');
  const [signing,setSigning]=useState<{id:string;safe:boolean}>();

  async function load() {
    setError('');
    try {
      const response=await transport('investment.portfolio',{person_id:personId});
      setPortfolio(await response.json());
    } catch(cause) {setError(cause instanceof Error?cause.message:'Portfolio unavailable.');}
  }

  useEffect(()=>{
    dialog.current?.showModal();
    void load();
  },[personId]);
  useEffect(()=>()=>{if(pdf)URL.revokeObjectURL(pdf);},[pdf]);

  async function certificate(record:Record<string,unknown>) {
    setBusy(true);setError('');
    try {
      const response=await transport('investment.certificate',{person_id:personId,...record});
      const blob=await response.blob();
      if(!blob.type.startsWith('application/pdf'))throw new Error('The certificate response was invalid.');
      setPdf(URL.createObjectURL(blob));
    } catch(cause) {setError(cause instanceof Error?cause.message:'Certificate unavailable.');}
    finally {setBusy(false);}
  }

  async function provision() {
    setBusy(true);setError('');
    try {
      const response=await transport('investment.provision',{person_id:personId});
      const result=await response.json();
      setNotice(result.message||'Account ready.');
      await load();
    } catch(cause) {setError(cause instanceof Error?cause.message:'Account setup unavailable.');}
    finally {setBusy(false);}
  }

  async function prepareSafe(subscriptionId:string) {
    setBusy(true);setError('');
    try {
      const signed=(portfolio?.safe_documents||[]).some(d=>d.subscription_id===subscriptionId&&d.status==='investor_signed');
      if(signed&&!window.confirm('The investor signed an earlier version. Prepare a new version using the latest subscription details?'))return;
      await investorDocumentRequest('investor-safe-documents',{method:'POST',body:JSON.stringify({subscription_id:subscriptionId,revise:signed})});
      setNotice('Reusable SAFE template populated for this investor.');await load();
    } catch(cause) {setError(cause instanceof Error?cause.message:'SAFE draft unavailable.');}
    finally {setBusy(false);}
  }

  async function viewSafe(id:string) {
    setBusy(true);setError('');
    try {
      const response=await investorDocumentRequest('investor-safe-documents/'+id);
      const blob=await response.blob();
      if(!blob.type.startsWith('application/pdf'))throw new Error('The SAFE response was invalid.');
      if(pdf)URL.revokeObjectURL(pdf);
      setPdf(URL.createObjectURL(blob));
    } catch(cause) {setError(cause instanceof Error?cause.message:'SAFE document unavailable.');}
    finally {setBusy(false);}
  }

  const number=(value:number)=>new Intl.NumberFormat('en-ZA').format(value);
  const labels:Record<string,string>={member_register:'Working register',early_subscription:'Early subscription',safe_schedule:'SAFE schedule',form_reconciliation:'Form reconciliation'};

  return <dialog ref={dialog} className="panel investor-portfolio-dialog" onCancel={e=>{e.preventDefault();if(!busy)onClose();}}>
    <div className="button-row"><h2>{portfolio?.name||'Investor portfolio'}</h2><button className="button" disabled={busy} onClick={onClose}>Close</button></div>
    {error&&<p role="alert">{error} <button className="button" disabled={busy} onClick={()=>void load()}>Reload portfolio</button></p>}
    {notice&&<p role="status">{notice}</p>}
    {!portfolio&&!error&&<p role="status">Loading portfolio…</p>}
    {portfolio&&<>
      <p>{portfolio.email||'Contact details needed'} · {portfolio.activation_status}</p>
      {portfolio.contact_status==='unique_email'&&portfolio.activation_status==='pending'&&<button className="button" disabled={busy} onClick={()=>void provision()}>Enable account recovery</button>}
      <p><strong>{number(portfolio.holdings.filter(h=>h.kind==='member_register').reduce((sum,h)=>sum+Number(h.quantity),0))}</strong> shares in the working register · Pending reconciliation</p>
      <h3>Certificate preview</h3>
      <p>Select a certificate below to view its PDF before downloading. Historical or unissued previews retain their status labels.</p>
      {portfolio.certificates.map(c=><article className="activity-row" key={c.certificate_number}><strong>{c.certificate_number}</strong><small>{number(c.shares_count)} shares · {c.status}</small><button className="button" disabled={busy} onClick={()=>void certificate({certificate_number:c.certificate_number})}>Preview PDF</button></article>)}
      {!portfolio.certificates.length&&<p>No issued certificates linked yet. Working previews are available with the holdings below.</p>}
      {pdf&&<section aria-label="Certificate preview"><div className="button-row"><a className="button" href={pdf} download="citizen-certificate.pdf">Download PDF</a><button className="button" onClick={()=>setPdf(undefined)}>Close preview</button></div><iframe title="Citizen Bank certificate preview" src={pdf} style={{width:'100%',height:'65vh',border:0}}/></section>}
      <h3>Holdings and subscriptions</h3>
      {portfolio.holdings.map(h=><article className="activity-row" key={h.source_sheet+':'+h.source_row}>
        <strong>{labels[h.kind]} · {number(h.quantity)} units</strong>
        <small className="block font-mono">CB Number: {h.cb_number || 'Pending source confirmation'}</small>
        <small>{h.reference||'Source reference pending'} · {h.reconciliation_status.replaceAll('_',' ')}</small>
        {h.review_note&&<p>{h.review_note}</p>}
        {h.quantity>0&&!['excluded','withdrawn'].includes(h.reconciliation_status)&&
          <button className="button" disabled={busy} onClick={()=>void certificate({source_sheet:h.source_sheet,source_row:h.source_row})}>Preview certificate</button>}
      </article>)}
      {!portfolio.holdings.length&&<p>No holdings recorded for this profile.</p>}
      {portfolio.subscriptions.map(s=><article className="activity-row" key={s.subscription_id}><strong>{s.subscription_id}</strong><small>{s.num_shares===null?'Quantity pending conversion':number(s.num_shares)+' reference units'} · {s.status} · {number(s.amount_paid)} of {number(s.total_amount)} paid</small><div className="button-row">
        {s.instrument_type?.toLowerCase().includes('safe')&&<button className="button" disabled={busy} onClick={()=>void prepareSafe(s.subscription_id)}>Prepare SAFE from approved template</button>}
        {isSuperAdmin&&<details className="investor-record-actions">
          <summary aria-label={'Actions for '+s.subscription_id}>⋯</summary>
          <div className="investor-record-menu"><button type="button" disabled={busy} onClick={()=>setSigning({id:s.subscription_id,safe:!!s.instrument_type?.toLowerCase().includes('safe')})}>Prepare &amp; request CEO signatures</button></div>
        </details>}
      </div>
      {(portfolio.signing_packs||[]).filter(p=>p.subscription_id===s.subscription_id).map(p=><small key={p.version}>
        {p.document_reference} · v{p.version} · {p.status.replaceAll('_',' ')} {p.last_issue?' · '+p.last_issue.replaceAll('_',' '):''}
        {p.drive_url&&<a className="button" href={p.drive_url} target="_blank" rel="noreferrer">Open dossier pack</a>}
      </small>)}</article>)}
      {signing&&<SigningRequest subscriptionId={signing.id} safe={signing.safe} transport={transport} onClose={()=>setSigning(undefined)} onSaved={async message=>{setNotice(message);await load();}}/>}
      <h3>SAFE documents</h3>
      {(portfolio.safe_documents||[]).map(d=><article className="activity-row" key={d.id}><strong>{d.subscription_id} · Version {d.version}</strong><small>{d.status.replaceAll('_',' ')}</small><div className="button-row"><button className="button" disabled={busy} onClick={()=>void viewSafe(d.id)}>View SAFE PDF</button><button className="button" disabled={busy} onClick={async()=>{try{await navigator.clipboard.writeText(window.location.origin+'/my-subscriptions?safe='+encodeURIComponent(d.id));setNotice('Investor access link copied. The investor must sign in to open it.');}catch{setError('Copying failed. Open the investor portfolio and share its address manually.');}}}>Copy investor link</button></div></article>)}
      <h3>Reconciliation evidence</h3>
      {(portfolio.source_evidence||[]).filter(e=>e.source_sheet!=='DOCUMENT_INDEX').map(e=><details className="activity-row" key={e.source_sheet+e.source_row}><summary>{e.source_sheet.replaceAll('_',' ')} · Row {e.source_row}</summary><p>{e.review_note}</p><dl>{Object.entries(e.source_data).filter(([,v])=>v).map(([key,value])=><div key={key} style={{marginBlock:'.65rem',overflowWrap:'anywhere'}}><dt><strong>{key}</strong></dt><dd>{String(value)}</dd></div>)}</dl><a className="button" href={e.source_url} target="_blank" rel="noreferrer">View source workbook</a></details>)}
      <h3>Source certificate documents</h3>
      {(portfolio.certificate_evidence||[]).map(record=><article className="activity-row" key={record.evidence_key}>
        <strong>{record.reference} · {record.match_status==='review'?'Historical copy · review':record.sample_required?'SAMPLE':'Stamped · payment confirmed'}</strong>
        <small>{record.source_kind==='dossier'?'Investor dossier':'Emailed copy'} · SAFE conversion remains pending</small>
        <p>{record.review_note}</p>
        {record.email_evidence.map((mail,index)=><small key={index}>Sent {new Date(mail.date).toLocaleDateString()} · {mail.to.join(', ')}</small>)}
        {!record.email_evidence.length&&<small>No matching outgoing certificate email found.</small>}
        <button className="button" disabled={busy} onClick={()=>void certificate({evidence_key:record.evidence_key})}>{record.sample_required?'View sample certificate':record.match_status==='review'?'View historical copy':'View stamped certificate'}</button>
      </article>)}
      {(portfolio.source_documents||[]).map(document=><article className="activity-row" key={document.source_url}><strong>{document.title}</strong><small>{document.review_note}</small><a className="button" href={document.source_url} target="_blank" rel="noreferrer">Open source document</a></article>)}
      <h3>Beneficiaries and legal dossier</h3>
      {(portfolio.beneficiaries||[]).map(b=><article className="activity-row" key={b.id}><strong>{b.full_name}{b.is_self?' · Initial self record':''}</strong><small>{b.identity_type||'Identity type pending'} · {b.identity_number||'ID/passport pending'} · {b.nationality||'Nationality pending'} · {b.profile_status.replaceAll('_',' ')}</small>{b.relationship&&<small>{b.relationship}</small>}</article>)}
      {!portfolio.beneficiaries?.length&&<p>No beneficiary records are on file yet.</p>}
      {(portfolio.dossier_documents||[]).map(d=><article className="activity-row" key={d.id}><strong>{d.filename}</strong><small>{d.document_kind.replaceAll('_',' ')} · {new Date(d.created_at).toLocaleDateString()}</small><button className="button" disabled={busy} onClick={()=>void openInvestorDossierDocument(d.id)}>Open private document</button></article>)}
      {(portfolio.share_admin_mandates||[]).map(m=><article className="activity-row" key={m.id}><strong>Share administration · {m.status}</strong><small>{m.delegate_name||m.delegate_email||'Administrator'} · {m.reason}</small>{m.evidence_filename&&<small>Evidence: {m.evidence_filename}</small>}</article>)}
      <p><a className="button" href={portfolio.template_source} target="_blank" rel="noreferrer">Certificate template in Drive</a></p>
    </>}
  </dialog>;
}
