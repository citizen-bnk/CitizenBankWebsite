import {useEffect,useRef,useState} from 'react';
import SignatureCanvas from 'react-signature-canvas';
import {Button} from '@/components/ui/button';
import {investorDocumentRequest} from '@/utils/investorDocuments';

export function InvestorSignatureSection(){
  const pad=useRef<SignatureCanvas>(null);
  const [saved,setSaved]=useState(false);
  const [preview,setPreview]=useState<string>();
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState('');
  useEffect(()=>{
    let active=true;
    investorDocumentRequest('investor-signature').then(r=>r.json()).then(data=>{
      if(active)setSaved(Boolean(data.saved));
    }).catch(cause=>{if(active)setError(cause instanceof Error?cause.message:'Signature status unavailable.');});
    return()=>{active=false;};
  },[]);
  useEffect(()=>()=>{if(preview)URL.revokeObjectURL(preview);},[preview]);
  async function show(){
    setError('');
    try{
      const response=await investorDocumentRequest('investor-signature/image');
      const blob=await response.blob();
      if(preview)URL.revokeObjectURL(preview);
      setPreview(URL.createObjectURL(blob));
    }catch(cause){setError(cause instanceof Error?cause.message:'Signature preview unavailable.');}
  }
  async function save(){
    if(!pad.current||pad.current.isEmpty()){setError('Draw your signature before saving it.');return;}
    setBusy(true);setError('');
    try{
      const image=pad.current.getTrimmedCanvas().toDataURL('image/png');
      await investorDocumentRequest('investor-signature',{method:'PUT',body:JSON.stringify({image})});
      setSaved(true);pad.current.clear();
      if(preview){URL.revokeObjectURL(preview);setPreview(undefined);}
    }catch(cause){setError(cause instanceof Error?cause.message:'Signature could not be saved.');}
    finally{setBusy(false);}
  }
  return <section className="space-y-4" aria-label="Document signature">
    <p className="text-sm text-gray-600">{saved?'Your signature is saved privately.':'Draw your signature to save it privately.'} You approve each document separately before it is applied.</p>
    {saved&&<Button type="button" variant="outline" onClick={()=>void show()}>Preview saved signature</Button>}
    {preview&&<img alt="Your saved signature" src={preview} className="max-h-24 rounded border bg-white p-2"/>}
    <div className="rounded border bg-white overflow-hidden"><SignatureCanvas ref={pad} canvasProps={{className:'w-full h-36'}}/></div>
    <div className="flex flex-wrap gap-3">
      <Button type="button" disabled={busy} variant="outline" onClick={()=>pad.current?.clear()}>Clear</Button>
      <Button type="button" disabled={busy} onClick={()=>void save()}>{busy?'Saving…':saved?'Replace signature':'Save signature'}</Button>
    </div>
    {error&&<p role="alert" className="text-red-700">{error}</p>}
  </section>;
}
