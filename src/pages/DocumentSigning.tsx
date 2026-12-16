import {useEffect,useRef,useState} from 'react';
import {Link,useSearchParams} from 'react-router-dom';
import {Button} from '@/components/ui/button';
import {Header} from '@/components/Header';
import {investorDocumentRequest} from '@/utils/investorDocuments';

type Pack={id:string;subscription_id:string;document_reference:string;version:number;status:string;
  safe_hash:string;certificate_hash:string;can_sign:boolean;drive_url?:string;last_issue?:string};
type Kind='safe'|'certificate';

export default function DocumentSigning(){
  const [params]=useSearchParams();
  const id=params.get('pack')||'';
  const [pack,setPack]=useState<Pack>();
  const [urls,setUrls]=useState<Partial<Record<Kind,string>>>({});
  const [reviewed,setReviewed]=useState<Kind[]>([]);
  const [consent,setConsent]=useState(false);
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState('');
  const [message,setMessage]=useState('');
  useEffect(()=>{
    let live=true;
    if(!id){setError('No signing pack was selected.');return;}
    investorDocumentRequest('signing-packs/'+encodeURIComponent(id)).then(r=>r.json()).then(p=>{
      if(live)setPack(p);
    }).catch(e=>{if(live)setError(e.message||'Unable to open this signing pack.');});
    return ()=>{live=false;};
  },[id]);
  const createdUrls=useRef<string[]>([]);
  useEffect(()=>()=>{createdUrls.current.forEach(url=>URL.revokeObjectURL(url));},[]);
  async function open(kind:Kind){
    setBusy(true);setError('');
    try{
      const r=await investorDocumentRequest('signing-packs/'+encodeURIComponent(id)+'/'+kind);
      const blob=await r.blob();
      if(!blob.type.startsWith('application/pdf'))throw Error('The document response was invalid.');
      // Keep both previews available until the signing decision is made.
      const url=URL.createObjectURL(blob);createdUrls.current.push(url);
      setUrls(previous=>({...previous,[kind]:url}));
      setReviewed(previous=>previous.includes(kind)?previous:[...previous,kind]);
    }catch(e){setError(e instanceof Error?e.message:'Could not open the PDF.');}
    finally{setBusy(false);}
  }
  async function sign(){
    if(!pack||!consent||reviewed.length!==2)return;
    setBusy(true);setError('');
    try{
      await investorDocumentRequest('signing-packs/'+encodeURIComponent(id)+'/sign',{method:'POST',
        body:JSON.stringify({safe_sha256:pack.safe_hash,certificate_sha256:pack.certificate_hash,authorize:true})});
      setPack({...pack,status:'signed',can_sign:false});setConsent(false);
      setMessage('Both signatures were authorized. Private Drive filing and investor email are queued.');
    }catch(e){setError(e instanceof Error?e.message:'Signing was not completed.');}
    finally{setBusy(false);}
  }
  return <><Header/><main className="mx-auto max-w-4xl space-y-5 p-4 sm:p-8">
    <Button variant="outline" asChild><Link to="/profile">Back to profile</Link></Button>
    <h1 className="text-2xl font-semibold">Review signing pack</h1>
    {pack&&<><p>{pack.document_reference} Â· Version {pack.version} Â· {pack.status.replaceAll('_',' ')}</p>
      <p className="text-sm text-gray-600">The certificate records a conditional SAFE subscription. It does not confirm payment or share conversion.</p>
      <div className="flex flex-wrap gap-3">{(['safe','certificate'] as Kind[]).map(kind=>
        <Button key={kind} variant="outline" disabled={busy} onClick={()=>void open(kind)}>
          {urls[kind]?'Reopen':'Review'} {kind==='safe'?'SAFE':'certificate'}</Button>)}</div>
      {(['safe','certificate'] as Kind[]).map(kind=>urls[kind]&&<section key={kind}>
        <h2 className="font-semibold">{kind==='safe'?'SAFE agreement':'Conditional certificate'}</h2>
        <iframe title={kind+' PDF'} src={urls[kind]} className="h-[60vh] w-full border"/>
      </section>)}
      {pack.can_sign&&<div className="space-y-3 rounded-xl border p-4">
        <label className="flex items-start gap-3"><input type="checkbox" checked={consent}
          disabled={reviewed.length!==2||busy} onChange={e=>setConsent(e.target.checked)}/>
          I reviewed both PDFs and authorize my saved signature on these exact versions.</label>
        <Button disabled={!consent||busy} onClick={()=>void sign()}>Authorize both signatures</Button>
        <Button variant="outline" asChild><Link to="/profile">Set up saved signature</Link></Button>
      </div>}
      {pack.drive_url&&<a className="underline" href={pack.drive_url} target="_blank" rel="noreferrer">Open private Drive folder</a>}
      {pack.last_issue&&<p role="alert">Filing needs attention: {pack.last_issue.replaceAll('_',' ')}</p>}
    </>}
    {error&&<p role="alert" className="text-red-700">{error} <Button variant="outline" onClick={()=>window.location.reload()}>Retry</Button></p>}
    {message&&<p role="status">{message}</p>}
  </main></>;
}
