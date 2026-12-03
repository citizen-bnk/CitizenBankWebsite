import {useState} from 'react';
import {auth} from 'app/auth';
import {Button} from '@/components/ui/button';

export function InvestorReminderSettings(){
  const [busy,setBusy]=useState(false);
  const [message,setMessage]=useState('');
  const [error,setError]=useState('');
  async function pause(days:number){
    setBusy(true);setError('');
    try{
      const response=await fetch('/api/users/investor-reminders/pause',{
        method:'POST',headers:{Authorization:await auth.getAuthHeaderValue(),'Content-Type':'application/json'},
        body:JSON.stringify({days}),signal:AbortSignal.timeout(20000),
      });
      if(!response.ok){const data=await response.json().catch(()=>null);throw new Error(data?.detail||'Could not change reminders. Retry.');}
      setMessage(days===30?'Investor email reminders paused for 30 days.':'Investor email reminders turned off.');
    }catch(cause){setError(cause instanceof Error?cause.message:'Could not change reminders. Retry.');}
    finally{setBusy(false);}
  }
  return <div className="mt-5 rounded-xl border bg-white p-4 space-y-3 text-sm">
    <p className="font-medium">Investor email reminders</p>
    <div className="flex flex-wrap gap-3"><Button variant="outline" size="sm" disabled={busy} onClick={()=>void pause(30)}>Pause 30 days</Button><Button variant="ghost" size="sm" disabled={busy} onClick={()=>void pause(36500)}>Stop reminders</Button></div>
    {message&&<p role="status">{message}</p>}{error&&<p role="alert" className="text-red-700">{error}</p>}
  </div>;
}
