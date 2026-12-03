import {useEffect,useState} from 'react';
import {auth} from 'app/auth';
import {Button} from '@/components/ui/button';
import {Input} from '@/components/ui/input';

type Question={field:string;prompt:string;hint:string};

async function profileQuestionRequest(method:'GET'|'POST',body?:object){
  const response=await fetch('/api/users/profile-question',{
    method,headers:{Authorization:await auth.getAuthHeaderValue(),...(body?{'Content-Type':'application/json'}:{})},
    body:body?JSON.stringify(body):undefined,signal:AbortSignal.timeout(20000),
  });
  const data=await response.json().catch(()=>null);
  if(!response.ok)throw new Error(typeof data?.detail==='string'?data.detail:'Your answer could not be saved. Retry.');
  return data;
}

export function ProfileQuestionChat({onSaved}:{onSaved:()=>Promise<void>}){
  const [question,setQuestion]=useState<Question|null>(null);
  const [answer,setAnswer]=useState('');
  const [confirm,setConfirm]=useState(false);
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState('');
  useEffect(()=>{let active=true;profileQuestionRequest('GET').then(data=>{if(active)setQuestion(data.question||null);}).catch(()=>{});return()=>{active=false;};},[]);
  async function respond(action:'answer'|'later'|'never'){
    if(!question)return;
    setBusy(true);setError('');
    try{
      await profileQuestionRequest('POST',{field:question.field,action,answer:action==='answer'?answer:undefined});
      setQuestion(null);setConfirm(false);setAnswer('');
      if(action==='answer')await onSaved();
    }catch(cause){setError(cause instanceof Error?cause.message:'Your answer could not be saved. Retry.');}
    finally{setBusy(false);}
  }
  if(!question)return null;
  return <section className="mb-5 rounded-xl border border-purple-200 bg-white p-5 space-y-4" aria-label="Profile conversation">
    <div><p className="text-xs font-semibold uppercase tracking-wide text-purple-700">One quick question</p><h2 className="text-lg font-semibold mt-1">{question.prompt}</h2></div>
    <Input aria-label={question.prompt} placeholder={question.hint} value={answer} maxLength={240} onChange={event=>{setAnswer(event.target.value);setConfirm(false);}}/>
    {confirm&&<p className="text-sm">Save “{answer}” to your profile?</p>}
    {error&&<p role="alert" className="text-sm text-red-700">{error}</p>}
    <div className="flex flex-wrap gap-3">
      <Button disabled={busy||answer.trim().length<2} onClick={()=>confirm?void respond('answer'):setConfirm(true)}>{busy?'Saving…':confirm?'Confirm and save':'Continue'}</Button>
      <Button variant="outline" disabled={busy} onClick={()=>void respond('later')}>Ask me next week</Button>
      <Button variant="ghost" disabled={busy} onClick={()=>void respond('never')}>Don’t ask again</Button>
    </div>
  </section>;
}
