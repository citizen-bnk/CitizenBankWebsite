import {auth} from 'app/auth';

export async function licensingRequest<T>(path:string,method='GET',body?:unknown):Promise<T>{
  const response=await fetch('/api/licensing-candidates'+path,{
    method,
    headers:{Authorization:await auth.getAuthHeaderValue(),...(body?{'Content-Type':'application/json'}:{})},
    body:body?JSON.stringify(body):undefined,
    signal:AbortSignal.timeout(45000),
  });
  const data=await response.json().catch(()=>null);
  if(!response.ok)throw Error(typeof data?.detail==='string'?data.detail:'This action could not be completed. Retry.');
  return data as T;
}

export async function uploadLicensingDocument(candidateId:string,documentType:string,file:File){
  const form=new FormData();form.set('file',file);
  const response=await fetch('/api/licensing-candidates/'+encodeURIComponent(candidateId)+'/documents/'+encodeURIComponent(documentType),{
    method:'POST',headers:{Authorization:await auth.getAuthHeaderValue()},body:form,signal:AbortSignal.timeout(60000),
  });
  const data=await response.json().catch(()=>null);
  if(!response.ok)throw Error(typeof data?.detail==='string'?data.detail:'Upload failed. Retry.');
  return data as {id:string;status:string};
}

export async function previewLicensingDocument(candidateId:string,documentId:string){
  const response=await fetch('/api/licensing-candidates/'+encodeURIComponent(candidateId)+'/documents/'+encodeURIComponent(documentId),{
    headers:{Authorization:await auth.getAuthHeaderValue()},signal:AbortSignal.timeout(45000),
  });
  if(!response.ok){const data=await response.json().catch(()=>null);throw Error(typeof data?.detail==='string'?data.detail:'Document could not be opened. Retry.');}
  const url=URL.createObjectURL(await response.blob());
  window.open(url,'_blank','noopener,noreferrer');
  setTimeout(()=>URL.revokeObjectURL(url),60000);
}
