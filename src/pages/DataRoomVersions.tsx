import {useEffect,useState} from 'react';
import {Link,useParams} from 'react-router-dom';
import {auth} from 'app/auth';
import brain from 'brain';
import {Button} from '@/components/ui/button';
import {Card,CardContent,CardHeader,CardTitle} from '@/components/ui/card';
import {Dialog,DialogContent,DialogDescription,DialogFooter,DialogHeader,DialogTitle} from '@/components/ui/dialog';
import {Input} from '@/components/ui/input';

type Document = {id:number;document_name:string;version:string;description:string|null};

export default function DataRoomVersions(){
  const {documentId}=useParams();
  const [current,setCurrent]=useState<Document|null>(null);
  const [versions,setVersions]=useState<Document[]>([]);
  const [selected,setSelected]=useState<Document|null>(null);
  const [reason,setReason]=useState('');
  const [busy,setBusy]=useState(false);
  const [issue,setIssue]=useState('');
  const [loading,setLoading]=useState(true);

  async function load(){
    setLoading(true);setIssue('');
    try{
      const id=Number(documentId);
      if(!Number.isSafeInteger(id)||id<1)throw new Error('This document address is invalid. Return to the data room.');
      const [listResponse,historyResponse]=await Promise.all([
        brain.list_investor_documents(),
        fetch(`/api/data-room/investor/document/${id}/versions`,{
          headers:{Authorization:await auth.getAuthHeaderValue()},signal:AbortSignal.timeout(20000),
        }),
      ]);
      if(!listResponse.ok||!historyResponse.ok)throw new Error('Earlier versions could not be loaded. Retry or return to the data room.');
      const list=await listResponse.json() as Document[];
      const found=list.find(item=>item.id===id);
      if(!found)throw new Error('This document is no longer published. Return to the data room.');
      setCurrent(found);
      setVersions(await historyResponse.json() as Document[]);
    }catch(error){setIssue(error instanceof Error?error.message:'Earlier versions could not be loaded.');}
    finally{setLoading(false);}
  }

  useEffect(()=>{void load();},[documentId]);

  async function openVersion(){
    if(!selected||!reason.trim()||busy)return;
    setBusy(true);setIssue('');
    try{
      const response=await brain.access_document({document_id:selected.id},{access_reason:reason.trim()});
      if(!response.ok)throw new Error('The document could not be opened. Retry or return to the data room.');
      const result=await response.json() as {file_url:string};
      window.open(result.file_url,'_blank','noopener,noreferrer');
      setSelected(null);setReason('');
    }catch(error){setIssue(error instanceof Error?error.message:'The document could not be opened.');}
    finally{setBusy(false);}
  }

  return <main className="mx-auto max-w-4xl px-4 py-8 space-y-6">
    <Button asChild variant="outline"><Link to="/data-room">Back to data room</Link></Button>
    <div><h1 className="text-3xl font-bold">Earlier document versions</h1><p className="text-muted-foreground">{current?.document_name||'Investor publication'}</p></div>
    {issue&&<div role="alert" className="rounded border p-4">{issue} <Button variant="outline" className="ml-3" onClick={()=>void load()}>Retry</Button></div>}
    {loading&&<p role="status">Loading versions…</p>}
    {current&&<Card><CardHeader><CardTitle>Current version · {current.version}</CardTitle></CardHeader><CardContent><p>{current.description}</p><Button className="mt-3" onClick={()=>setSelected(current)}>Open current version</Button></CardContent></Card>}
    {!loading&&current&&<section aria-label="Earlier published versions" className="space-y-3"><h2 className="text-xl font-semibold">Earlier editions</h2>
      {versions.length?versions.map(item=><Card key={item.id}><CardContent className="flex flex-wrap items-center justify-between gap-3 pt-6"><div><strong>{item.document_name}</strong><p className="text-sm text-muted-foreground">Version {item.version}</p></div><Button variant="outline" onClick={()=>setSelected(item)}>Open version</Button></CardContent></Card>):<p>No earlier published editions are available yet.</p>}
    </section>}
    <Dialog open={!!selected} onOpenChange={open=>{if(!open){setSelected(null);setReason('');}}}>
      <DialogContent><DialogHeader><DialogTitle>Open {selected?.document_name}</DialogTitle><DialogDescription>Document access is recorded for the investor data room.</DialogDescription></DialogHeader>
        <label className="space-y-2">Reason for access<Input value={reason} onChange={event=>setReason(event.target.value)} placeholder="e.g. Reviewing an investment"/></label>
        <DialogFooter><Button variant="outline" onClick={()=>setSelected(null)}>Cancel</Button><Button disabled={!reason.trim()||busy} onClick={()=>void openVersion()}>{busy?'Opening…':'Open document'}</Button></DialogFooter>
      </DialogContent>
    </Dialog>
  </main>;
}
