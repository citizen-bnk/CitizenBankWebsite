import {useCallback,useEffect,useState} from 'react';
import {investorDocumentRequest} from '@/utils/investorDocuments';
import {InvestorSignatureSection} from './InvestorSignatureSection';

type Instalment={sequence:number;due_on:string;amount:number|string;state?:string;remaining?:number|string};
export type Arrangement={id:string;subscription_id:string;status:string;served_on:string|null;
 rectify_by:string|null;agreement_sha256:string|null; signed_at:string|null;dormant:boolean;
 request_status:string|null;request_reason?:string|null;review_note?:string|null;instalments:Instalment[]};

export async function loadArrangements():Promise<Arrangement[]>{
 return (await (await investorDocumentRequest('investment-arrangements')).json()).cases||[];
}
const label=(value:string)=>value.replaceAll('_',' ');

export function InvestmentArrangements(){
 const [cases,setCases]=useState<Arrangement[]>([]);const [error,setError]=useState('');
 const [busy,setBusy]=useState(false);const [pdf,setPdf]=useState('');
 const [selected,setSelected]=useState<Arrangement>();const [approved,setApproved]=useState(false);
 const load=useCallback(async()=>{try{setCases(await loadArrangements());setError('');}catch(e){setError(e instanceof Error?e.message:'Payment arrangements unavailable.');}},[]);
 useEffect(()=>{void load();},[load]);
 useEffect(()=>()=>{if(pdf)URL.revokeObjectURL(pdf);},[pdf]);
 async function open(c:Arrangement,kind:'notice'|'agreement'|'signed'){
  setBusy(true);setError('');setApproved(false);try{
   const response=await investorDocumentRequest('investment-arrangements/'+c.id+'/documents/'+kind);
   setPdf(URL.createObjectURL(await response.blob()));setSelected(kind==='agreement'?c:undefined);
  }catch(e){setError(e instanceof Error?e.message:'Document unavailable.');}finally{setBusy(false);}
 }
 async function sign(){if(!selected||!approved)return;setBusy(true);setError('');try{
  await investorDocumentRequest('investment-arrangements/sign',{method:'POST',
   body:JSON.stringify({id:selected.id,sha256:selected.agreement_sha256,authorize:true})});
  setSelected(undefined);setPdf('');setApproved(false);await load();
 }catch(e){setError(e instanceof Error?e.message:'Signature could not be recorded.');}finally{setBusy(false);}}
 if(!cases.length&&!error)return null;
 return <section className="space-y-4 rounded-xl border bg-white p-5">
  <h2 className="text-xl font-semibold">Payment arrangements</h2>
  {error&&<p role="alert">{error} <button className="underline" onClick={()=>void load()}>Retry</button></p>}
  {cases.map(c=><article key={c.id} className="space-y-3 rounded border p-4">
   <strong>{c.subscription_id} · {label(c.status)}</strong>
   {c.instalments.map(i=><p key={i.sequence}>Instalment {i.sequence} · {Number(i.amount).toLocaleString('en-ZA',{minimumFractionDigits:2})} · {i.due_on}{i.state?' · '+i.state:''}</p>)}
   {c.rectify_by&&<p>Rectification deadline {c.rectify_by}</p>}
   <div className="flex flex-wrap gap-3">
    {c.status!=='active'&&c.status!=='cancelled'&&<button className="rounded border px-3 py-2" disabled={busy} onClick={()=>void open(c,'notice')}>View notice</button>}
    {c.status==='agreement_pending'&&<button className="rounded border px-3 py-2" disabled={busy} onClick={()=>void open(c,'agreement')}>Review agreement</button>}
    {['signed','withdrawn'].includes(c.status)&&<button className="rounded border px-3 py-2" disabled={busy} onClick={()=>void open(c,'signed')}>View signed agreement</button>}
   </div>
  </article>)}
  {pdf&&<div className="space-y-3 rounded border p-3">
   <iframe title="Withdrawal document" src={pdf} className="h-[55vh] w-full border"/>
   {selected&&<><InvestorSignatureSection/><label className="flex gap-2"><input type="checkbox" checked={approved} onChange={e=>setApproved(e.target.checked)}/>
    I have reviewed this agreement and authorise my saved signature on this version.</label>
    <button className="rounded bg-[#563d83] px-4 py-2 text-white" disabled={!approved||busy} onClick={()=>void sign()}>Sign agreement</button></>}
   <button className="ml-3 rounded border px-3 py-2" onClick={()=>{setPdf('');setSelected(undefined);setApproved(false);}}>Close</button>
  </div>}
  <p className="text-sm text-gray-600">Save a signature in your profile before signing. Contact Citizen if you dispute the notice.</p>
 </section>;
}
