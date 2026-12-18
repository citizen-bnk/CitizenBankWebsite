import {useCallback,useEffect,useState,type FormEvent} from 'react';
import {investorTransport} from '@/utils/investorAdministration';

type Instalment={due_on:string;amount:string|number;state?:string};
type Case={id:string;subscription_id:string;full_name:string;status:string;rectify_by:string|null;agreement_reference?:string;
 instalments:Instalment[];
 account_reviews:{id:string;full_name:string;request_reason:string}[];overdue_amount:string|number};
type Candidate={beneficiary_id:string;user_id:string;full_name:string};
type Policy={jurisdiction:string;calendar_from:string;calendar_through:string;holidays:string[];
 notice_template:string;agreement_template:string;version:number};
type Result={policy:Policy|null;arrangements:Case[]};
type Props={personId:string;subscriptions:{subscription_id:string}[];
 request:(operation:string,data?:Record<string,unknown>)=>Promise<unknown>};
const blankPolicy:Policy={jurisdiction:'',calendar_from:'',calendar_through:'',holidays:[],
 notice_template:'',agreement_template:'',version:0};

export function ArrangementControls({personId,subscriptions,request}:Props){
 const [data,setData]=useState<Result>();const [error,setError]=useState('');const [message,setMessage]=useState('');
 const [busy,setBusy]=useState(false);const [panel,setPanel]=useState<'plans'|'policy'|'create'|'action'>('plans');
 const [policy,setPolicy]=useState<Policy>(blankPolicy);const [holidays,setHolidays]=useState('');
 const [approved,setApproved]=useState(false);const [subscription,setSubscription]=useState('');
 const [agreed,setAgreed]=useState('');const [rows,setRows]=useState([{due_on:'',amount:''}]);
 const [reference,setReference]=useState('');
 const [selected,setSelected]=useState<Case>();const [action,setAction]=useState('');
 const [day,setDay]=useState('');const [note,setNote]=useState('');const [confirmed,setConfirmed]=useState(false);
 const [pdf,setPdf]=useState('');
 const [candidates,setCandidates]=useState<Candidate[]>([]);const [beneficiaries,setBeneficiaries]=useState<string[]>([]);
 const [legal,setLegal]=useState('');const [reviewId,setReviewId]=useState('');
 useEffect(()=>()=>{if(pdf)URL.revokeObjectURL(pdf);},[pdf]);
 async function preview(c:Case,kind:'notice'|'agreement'|'signed'){
  setBusy(true);setError('');try{const response=await investorTransport('investment.arrangements.preview',{id:c.id,kind});
   const blob=await response.blob();if(!blob.type.startsWith('application/pdf'))throw Error('Document response was invalid.');
   setPdf(URL.createObjectURL(blob));}catch(e){setError(e instanceof Error?e.message:'Document unavailable.');}finally{setBusy(false);}
 }
 const load=useCallback(async()=>{const result=await request('investment.arrangements.list') as Result;
  setData(result);setPolicy(result.policy||blankPolicy);setHolidays((result.policy?.holidays||[]).join(', '));},[request]);
 useEffect(()=>{void load().catch(e=>setError(e.message||'Unable to load arrangements.'));},[]);
 async function save(operation:string,payload:Record<string,unknown>){
  setBusy(true);setError('');setMessage('');try{
   const result=await request('investment.arrangements.'+operation,payload) as {message?:string};
   setMessage(result.message||'Saved successfully.');setPanel('plans');setConfirmed(false);setApproved(false);await load();
  }catch(e){setError(e instanceof Error?e.message:'The action could not be completed.');}finally{setBusy(false);}
 }
 function choose(c:Case,operation:string,id=''){setSelected(c);setAction(operation);setDay('');setNote('');setConfirmed(false);setPanel('action');
  setLegal('');setBeneficiaries([]);setCandidates([]);setReviewId(id);
  if(operation==='finalize'){setBusy(true);void request('investment.arrangements.candidates',{id:c.id})
   .then(result=>setCandidates((result as {candidates:Candidate[]}).candidates||[]))
   .catch(e=>setError(e.message||'Beneficiary matching failed.')).finally(()=>setBusy(false));}}
 const relevant=(data?.arrangements||[]).filter(c=>subscriptions.some(s=>s.subscription_id===c.subscription_id));
 function submitPolicy(e:FormEvent){e.preventDefault();void save('policy',{...policy,approved,
  holidays:holidays.split(',').map(s=>s.trim()).filter(Boolean)});}
 function submitAction(e:FormEvent){e.preventDefault();if(!selected)return;
  const payload:Record<string,unknown>={id:selected.id};
  if(action==='service')Object.assign(payload,{served_on:day,evidence:note});
  if(action==='notice')Object.assign(payload,{service_on:day});
  if(action==='cancel')Object.assign(payload,{reason:note});
  if(action==='finalize')Object.assign(payload,{resolution_reference:note,register_reconciled:confirmed,
   legal_review_reference:legal,legal_review_confirmed:true,beneficiary_ids:beneficiaries});
  if(action==='account-review')Object.assign(payload,{id:reviewId,approve:confirmed,note});
  void save(action,payload);
 }
 return <section className="space-y-4">
  {error&&<p role="alert" className="text-red-700">{error}</p>}{message&&<p role="status">{message}</p>}
  <div className="flex flex-wrap gap-2">
   <button className="rounded border px-3 py-2" onClick={()=>setPanel('plans')}>Arrangements</button>
   <button className="rounded border px-3 py-2" onClick={()=>setPanel('create')}>Add arrangement</button>
   <button className="rounded border px-3 py-2" onClick={()=>setPanel('policy')}>Withdrawal settings</button>
  </div>
  {panel==='plans'&&<>{!relevant.length&&<p>No payment arrangement is linked to this investor.</p>}
   {relevant.map(c=><article key={c.id} className="space-y-2 rounded border p-3">
    <strong>{c.subscription_id} · {c.status.replaceAll('_',' ')}</strong>
    {c.agreement_reference?.startsWith('Investor self-service')&&<p className="text-sm text-muted-foreground">Investor payment commitment · {c.agreement_reference}</p>}
    {c.instalments.map((i,n)=><p key={n}>{i.due_on} · {i.amount}{i.state?' · '+i.state:''}</p>)}
    {c.rectify_by&&<p>Rectify by {c.rectify_by}</p>}
    <div className="flex flex-wrap gap-2">
     {c.status==='active'&&Number(c.overdue_amount)>0&&<button className="rounded border px-3 py-2" onClick={()=>choose(c,'notice')}>Issue withdrawal notice</button>}
     {c.status==='notice_queued'&&<button className="rounded border px-3 py-2" onClick={()=>choose(c,'notice')}>Reissue missed notice</button>}
     {c.status==='notice_queued'&&<button className="rounded border px-3 py-2" onClick={()=>choose(c,'service')}>Record service</button>}
     {c.status==='notice_served'&&<button className="rounded border px-3 py-2" onClick={()=>choose(c,'agreement')}>Prepare agreement</button>}
     {c.status==='signed'&&<button className="rounded border px-3 py-2" onClick={()=>choose(c,'finalize')}>Record withdrawal</button>}
     {(c.account_reviews||[]).map(r=><button key={r.id} className="rounded border px-3 py-2" onClick={()=>choose(c,'account-review',r.id)}>Review {r.full_name}’s reactivation</button>)}
     {['notice_queued','notice_served','agreement_pending','signed','withdrawn'].includes(c.status)&&<button className="rounded border px-3 py-2" onClick={()=>void preview(c,'notice')}>View notice</button>}
     {['agreement_pending','signed','withdrawn'].includes(c.status)&&<button className="rounded border px-3 py-2" onClick={()=>void preview(c,c.status==='agreement_pending'?'agreement':'signed')}>View agreement</button>}
     {!['withdrawn','cancelled'].includes(c.status)&&<button className="rounded border px-3 py-2" onClick={()=>choose(c,'cancel')}>Cancel process</button>}
    </div>
   </article>)}</>}
  {pdf&&<div className="space-y-2"><iframe title="Withdrawal document preview" src={pdf} className="h-[55vh] w-full border"/>
   <button className="rounded border px-3 py-2" onClick={()=>setPdf('')}>Close preview</button></div>}
  {panel==='create'&&<form className="space-y-3" onSubmit={e=>{e.preventDefault();void save('create',{person_id:personId,subscription_id:subscription,agreed_at:agreed,agreement_reference:reference,instalments:rows});}}>
   <label className="block">Subscription<select required value={subscription} onChange={e=>setSubscription(e.target.value)}><option value="">Choose subscription</option>
    {subscriptions.map(s=><option key={s.subscription_id}>{s.subscription_id}</option>)}</select></label>
   <label className="block">Agreement date<input type="date" required value={agreed} onChange={e=>setAgreed(e.target.value)}/></label>
   <label className="block">Agreed terms or evidence reference<input className="w-full border p-2" required minLength={10} maxLength={1000}
    value={reference} onChange={e=>setReference(e.target.value)} placeholder="For example, signed arrangement reference"/></label>
   {rows.map((r,n)=><div key={n} className="flex flex-wrap gap-2">
    <label>Due date<input type="date" required value={r.due_on} onChange={e=>setRows(rows.map((v,i)=>i===n?{...v,due_on:e.target.value}:v))}/></label>
    <label>Amount<input type="number" min=".01" step=".01" required value={r.amount} onChange={e=>setRows(rows.map((v,i)=>i===n?{...v,amount:e.target.value}:v))}/></label>
    {rows.length>1&&<button type="button" onClick={()=>setRows(rows.filter((_,i)=>i!==n))}>Remove</button>}
   </div>)}
   <button type="button" onClick={()=>setRows([...rows,{due_on:'',amount:''}])}>Add instalment</button>
   <button className="rounded bg-[#563d83] px-4 py-2 text-white" disabled={busy}>Save arrangement</button>
  </form>}
  {panel==='policy'&&<form className="space-y-3" onSubmit={submitPolicy}>
   <p>Enter the legally approved wording and the complete gazetted holiday calendar. Changes apply to future notices.</p>
   <label className="block">Jurisdiction<select required value={policy.jurisdiction} onChange={e=>setPolicy({...policy,jurisdiction:e.target.value})}>
    <option value="">Select jurisdiction</option><option value="LS">Lesotho</option><option value="ZA">South Africa</option></select></label>
   <label className="block">Calendar from<input type="date" required value={policy.calendar_from} onChange={e=>setPolicy({...policy,calendar_from:e.target.value})}/></label>
   <label className="block">Calendar through<input type="date" required value={policy.calendar_through} onChange={e=>setPolicy({...policy,calendar_through:e.target.value})}/></label>
   <label className="block">Public holidays<input className="w-full border p-2" value={holidays} onChange={e=>setHolidays(e.target.value)} placeholder="YYYY-MM-DD, YYYY-MM-DD"/></label>
   {(['notice_template','agreement_template'] as const).map(k=><label key={k} className="block">{k==='notice_template'?'Approved notice text':'Approved agreement text'}
    <textarea className="mt-1 w-full border p-2" rows={5} required value={policy[k]} onChange={e=>setPolicy({...policy,[k]:e.target.value})}
     placeholder="Use {{name}}, {{subscription}}, {{amount}}, {{deadline}}, {{reference}} and {{jurisdiction}}"/></label>)}
   <label className="flex gap-2"><input type="checkbox" required checked={approved} onChange={e=>setApproved(e.target.checked)}/>I confirm these templates and the holiday calendar have been approved.</label>
   <button className="rounded bg-[#563d83] px-4 py-2 text-white" disabled={busy}>Save approved settings</button>
  </form>}
  {panel==='action'&&selected&&<form className="space-y-3" onSubmit={submitAction}>
   <strong>{action.replaceAll('_',' ')} · {selected.subscription_id}</strong>
   {action==='notice'&&<label className="block">Planned service date<input type="date" required value={day} onChange={e=>setDay(e.target.value)}/></label>}
   {action==='service'&&<label className="block">Actual service date<input type="date" required value={day} onChange={e=>setDay(e.target.value)}/></label>}
   {['service','finalize','account-review','cancel'].includes(action)&&<label className="block">{action==='service'?'Evidence of service':action==='finalize'?'Authorised resolution and register reconciliation reference':action==='cancel'?'Reason for cancellation':'Review note and legal decision reference'}
    <textarea className="w-full border p-2" required minLength={10} maxLength={1000} value={note} onChange={e=>setNote(e.target.value)}/></label>}
   {action==='finalize'&&<><label className="block">Legal review reference<input className="w-full border p-2" required minLength={10} value={legal} onChange={e=>setLegal(e.target.value)}/></label>
    <p>Select only beneficiaries individually identified and covered by the legal review. The investor’s account is included.</p>
    {candidates.map(b=><label key={b.beneficiary_id} className="flex gap-2"><input type="checkbox" checked={beneficiaries.includes(b.beneficiary_id)}
     onChange={e=>setBeneficiaries(e.target.checked?[...beneficiaries,b.beneficiary_id]:beneficiaries.filter(x=>x!==b.beneficiary_id))}/>{b.full_name}</label>)}
    <label className="flex gap-2"><input type="checkbox" required checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/>Legal review authorises the selected account restrictions, the resolution is recorded and the share register is reconciled.</label></>}
   {action==='account-review'&&<label className="block">Decision<select value={confirmed?'approve':'decline'} onChange={e=>setConfirmed(e.target.value==='approve')}>
    <option value="decline">Decline</option><option value="approve">Approve</option></select></label>}
   <p>{action==='notice'?'Queue the approved notice for the overdue instalment. Record actual service separately.':
    action==='agreement'?'Prepare and send the approved agreement after the rectification period.':
    action==='finalize'?'Record the withdrawal after legal authorisation and register reconciliation.':''}</p>
   <button className="rounded bg-[#563d83] px-4 py-2 text-white" disabled={busy}>Confirm action</button>
   <button type="button" className="ml-2 rounded border px-4 py-2" onClick={()=>setPanel('plans')}>Cancel</button>
  </form>}
 </section>;
}
