import {useState, type FormEvent} from 'react';
import {Button} from '@/components/ui/button';

export function SigningRequest({subscriptionId,safe,transport,onClose,onSaved}:{
  subscriptionId:string;safe:boolean;
  transport:(operation:string,data:Record<string,unknown>)=>Promise<Response>;
  onClose:()=>void;onSaved:(message:string)=>Promise<void>;
}){
  const [basis,setBasis]=useState(false);
  const [bonus,setBonus]=useState('');
  const [allocation,setAllocation]=useState('');
  const [minimum,setMinimum]=useState('');
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState('');
  async function submit(e:FormEvent){
    e.preventDefault();setBusy(true);setError('');
    try{
      const terms=bonus!==''?{bonus_units:Number(bonus),allocation_terms:allocation,minimum_terms:minimum}:undefined;
      const r=await transport('investment.request_documents',{subscription_id:subscriptionId,
        confirm_safe_basis:basis,terms});
      const result=await r.json();
      await onSaved(result.existing?'Signing pack already exists: '+result.status:
        result.document_reference+' - Version '+result.version+' prepared; CEO email queued.');
      onClose();
    }catch(cause){setError(cause instanceof Error?cause.message:'Unable to prepare the signing pack.');}
    finally{setBusy(false);}
  }
  return <form onSubmit={submit} className="space-y-4 rounded-xl border bg-white p-4">
    <h3 className="font-semibold">Request CEO signatures</h3>
    <p className="text-sm">Prepare the approved SAFE and conditional certificate for {subscriptionId}. Payment can remain outstanding.</p>
    {!safe&&<label className="flex items-start gap-2"><input type="checkbox" required checked={basis}
      onChange={e=>setBasis(e.target.checked)}/>
      I confirm this subscription is governed by the approved SAFE. This records the SAFE basis without confirming payment or conversion.
    </label>}
    <details><summary className="cursor-pointer font-medium">Top-up terms, if applicable</summary>
      <div className="mt-3 space-y-3">
        <p className="text-sm">For a CB suffix, enter the agreed terms from the investor's offer. Enter 0 for no bonus.</p>
        <label className="block">Bonus reference units<input className="block w-full rounded border p-2" type="number"
          min="0" max="100000000" step="1" placeholder="e.g. 100" value={bonus} onChange={e=>setBonus(e.target.value)}/></label>
        <label className="block">Allocation terms<textarea className="block w-full rounded border p-2" maxLength={2000}
          placeholder="Describe the agreed bonus and its conditions" value={allocation} onChange={e=>setAllocation(e.target.value)}/></label>
        <label className="block">Minimum terms<textarea className="block w-full rounded border p-2" maxLength={2000}
          placeholder="Describe the agreed minimum terms" value={minimum} onChange={e=>setMinimum(e.target.value)}/></label>
      </div>
    </details>
    {error&&<p role="alert" className="text-red-700">{error}</p>}
    <div className="flex flex-wrap gap-3"><Button type="submit" disabled={busy||(!safe&&!basis)}>{busy?'Preparing...':'Prepare and email CEO'}</Button>
      <Button type="button" variant="outline" disabled={busy} onClick={onClose}>Cancel</Button></div>
  </form>;
}
