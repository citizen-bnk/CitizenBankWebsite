import {useEffect,useState,type ReactNode} from 'react';
import {auth,stackClientApp} from 'app/auth';
import {useUser} from '@stackframe/react';

type Restriction={id:string;subscription_id:string;status:string;review_note:string|null};
export function SignedInAccountGate({children}:{children:ReactNode}){
 const user=useUser();
 return user?<AccountAccessGate key={user.id}>{children}</AccountAccessGate>:<>{children}</>;
}
export function AccountAccessGate({children}:{children:ReactNode}){
 const [rows,setRows]=useState<Restriction[]|null>(null);const [error,setError]=useState('');
 const [attempt,setAttempt]=useState(0);const [reason,setReason]=useState('');const [busy,setBusy]=useState(false);
 async function request(id:string){setBusy(true);setError('');try{
  const response=await fetch('/api/platform/account-dormancy',{method:'POST',headers:{'Content-Type':'application/json',
   Authorization:await auth.getAuthHeaderValue()},body:JSON.stringify({id,reason}),signal:AbortSignal.timeout(20000)});
  if(!response.ok)throw Error('Your request could not be saved. Please retry.');
  setReason('');setAttempt(n=>n+1);
 }catch(e){setError(e instanceof Error?e.message:'Please retry.');}finally{setBusy(false);}}
 useEffect(()=>{let current=true;setError('');(async()=>{
   // Use the current provider token for every check, including after a fresh sign-in.
   const response=await fetch('/api/platform/account-dormancy',{headers:{Authorization:await auth.getAuthHeaderValue()},cache:'no-store',signal:AbortSignal.timeout(20000)});
   if(!response.ok)throw Error();const result=await response.json();if(current)setRows(result.restrictions||[]);
  })().catch(()=>{if(current)setError('Account access could not be checked. Please retry.');});return()=>{current=false;};},[attempt]);
 const signOut=()=>void stackClientApp.signOut().finally(()=>window.location.replace('/'));
 if(error&&!rows)return <main className="p-6" role="alert">{error} <button className="underline" onClick={()=>setAttempt(n=>n+1)}>Retry</button> · <button className="underline" onClick={signOut}>Sign out</button></main>;
 if(!rows)return <p role="status" className="p-6">Checking account access…</p>;
 if(!rows.length)return <>{children}</>;
 return <main className="mx-auto max-w-xl space-y-5 p-6"><h1 className="text-2xl font-semibold">Your account is dormant</h1>
  <p>Request reactivation to restore access. Citizen will review your request.</p>{error&&<p role="alert">{error}</p>}
  {rows.map(r=><section key={r.id} className="space-y-3 rounded-xl border p-4"><strong>{r.subscription_id}</strong>
   {r.status==='requested'?<p role="status">Your request is awaiting review.</p>:<>
    <label className="block">Reason for reactivation<textarea className="mt-2 w-full rounded border p-2" value={reason}
     onChange={e=>setReason(e.target.value)} maxLength={1000} placeholder="Explain why you are requesting reactivation."/></label>
    <button className="rounded bg-[#563d83] px-4 py-2 text-white" disabled={busy||reason.trim().length<10} onClick={()=>void request(r.id)}>Request reactivation</button></>}
  </section>)}<div className="flex gap-4"><a className="underline" href="mailto:admin@citizenbank.co.ls">Contact Citizen support</a>
  <button className="underline" onClick={signOut}>Sign out</button></div></main>;
}
