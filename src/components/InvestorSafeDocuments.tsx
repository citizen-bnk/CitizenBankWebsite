import {useCallback,useEffect,useRef,useState} from 'react';
import {Button} from '@/components/ui/button';
import {investorDocumentRequest} from '@/utils/investorDocuments';

type SafeDocument={id:string;subscription_id:string;version:number;status:string;pdf_sha256:string;prepared_at:string;investor_signed_at:string|null};
type Eligible={subscription_id:string;full_name:string;total_amount:number;currency:string};
type Records={documents:SafeDocument[];subscriptions:Eligible[];template_source:string};

export function InvestorSafeDocuments(){
  const openedFromLink=useRef(false);
  const [records,setRecords]=useState<Records>();
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState('');
  const [notice,setNotice]=useState('');
  const [selected,setSelected]=useState<SafeDocument>();
  const [pdf,setPdf]=useState<string>();
  const [approved,setApproved]=useState(false);
  const load=useCallback(async()=>{
    setError('');
    try{setRecords(await (await investorDocumentRequest('investor-safe-documents')).json());}
    catch(cause){setError(cause instanceof Error?cause.message:'SAFE documents unavailable.');}
  },[]);
  useEffect(()=>{void load();},[load]);
  useEffect(()=>{
    if(!records||openedFromLink.current)return;
    const id=new URLSearchParams(window.location.search).get('safe');
    const document=records.documents.find(item=>item.id===id);
    if(document){openedFromLink.current=true;void open(document);}
  },[records]);
  useEffect(()=>()=>{if(pdf)URL.revokeObjectURL(pdf);},[pdf]);
  async function open(document:SafeDocument){
    setBusy(true);setError('');setSelected(undefined);setApproved(false);
    try{
      const response=await investorDocumentRequest('investor-safe-documents/'+document.id);
      const blob=await response.blob();
      if(!blob.type.startsWith('application/pdf'))throw new Error('The document response was invalid.');
      if(pdf)URL.revokeObjectURL(pdf);
      setPdf(URL.createObjectURL(blob));setSelected(document);
    }catch(cause){setError(cause instanceof Error?cause.message:'SAFE document unavailable.');}
    finally{setBusy(false);}
  }
  async function prepare(subscriptionId:string){
    setBusy(true);setError('');
    try{
      await investorDocumentRequest('investor-safe-documents',{method:'POST',body:JSON.stringify({subscription_id:subscriptionId})});
      setNotice('Your SAFE draft is ready to review.');await load();
    }catch(cause){setError(cause instanceof Error?cause.message:'SAFE draft could not be prepared.');}
    finally{setBusy(false);}
  }
  async function sign(){
    if(!selected||!approved)return;
    setBusy(true);setError('');
    try{
      await investorDocumentRequest('investor-safe-documents/'+selected.id+'/sign',{
        method:'POST',body:JSON.stringify({document_sha256:selected.pdf_sha256,authorize:true})});
      setNotice('You authorized your saved signature for this SAFE version.');
      setSelected(undefined);setApproved(false);
      if(pdf)URL.revokeObjectURL(pdf);setPdf(undefined);
      await load();
    }catch(cause){setError(cause instanceof Error?cause.message:'Signing was not completed.');}
    finally{setBusy(false);}
  }
  if(!records&&!error)return null;
  return <section className="rounded-xl border bg-white p-5 space-y-4" aria-label="SAFE documents">
    <div className="flex flex-wrap items-center justify-between gap-3"><h2 className="font-semibold text-xl">SAFE documents</h2><Button variant="outline" onClick={()=>void load()} disabled={busy}>Refresh</Button></div>
    <p className="text-sm text-gray-600">Review your prepared SAFE before authorizing your saved signature. A SAFE stays pending conversion until its conversion conditions are met.</p>
    {records?.subscriptions.filter(s=>!records.documents.some(d=>d.subscription_id===s.subscription_id&&d.status!=='superseded')).map(s=>
      <div key={s.subscription_id} className="flex flex-wrap items-center justify-between gap-3 rounded-lg border p-3">
        <span>{s.subscription_id} · {s.currency} {Number(s.total_amount).toLocaleString('en-ZA')}</span>
        <Button disabled={busy} onClick={()=>void prepare(s.subscription_id)}>Prepare SAFE draft</Button>
      </div>)}
    {records?.documents.map(d=><div key={d.id} className="flex flex-wrap items-center justify-between gap-3 rounded-lg border p-3">
      <span>{d.subscription_id} · Version {d.version} · {d.status.replaceAll('_',' ')}</span>
      <Button variant="outline" disabled={busy} onClick={()=>void open(d)}>View PDF</Button>
    </div>)}
    {!records?.documents.length&&!records?.subscriptions.length&&<p className="text-sm text-gray-600">No SAFE subscription is linked to this account.</p>}
    {selected&&pdf&&<div className="space-y-4 rounded-lg border p-3">
      <div className="flex flex-wrap justify-between gap-3"><strong>{selected.subscription_id} · Version {selected.version}</strong><Button variant="outline" onClick={()=>{setSelected(undefined);setPdf(undefined);setApproved(false);}}>Close</Button></div>
      <iframe title="SAFE document" src={pdf} className="w-full h-[60vh] border"/>
      <a className="inline-flex rounded border px-4 py-2" href={pdf} download={selected.subscription_id+'-SAFE.pdf'}>Download PDF</a>
      {selected.status==='awaiting_investor_signature'&&<>
        <label className="flex items-start gap-3"><input type="checkbox" checked={approved} onChange={e=>setApproved(e.target.checked)}/><span>I reviewed this exact SAFE version and authorize my saved signature to be applied to it.</span></label>
        <Button disabled={busy||!approved} onClick={()=>void sign()}>Authorize signature for this SAFE</Button>
      </>}
    </div>}
    {notice&&<p role="status" className="text-green-700">{notice}</p>}
    {error&&<p role="alert" className="text-red-700">{error} <Button variant="outline" onClick={()=>void load()}>Retry</Button></p>}
  </section>;
}
