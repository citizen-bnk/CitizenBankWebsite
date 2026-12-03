import {auth} from 'app/auth';

export async function investorDocumentRequest(path:string, options:RequestInit={}) {
  const response=await fetch('/api/platform/'+path,{
    ...options,
    headers:{...(options.body?{'Content-Type':'application/json'}:{}),
      Authorization:await auth.getAuthHeaderValue(),...options.headers},
    signal:AbortSignal.timeout(45000),
  });
  if(!response.ok){
    const issue=await response.json().catch(()=>null);
    throw new Error(typeof issue?.detail==='string'?issue.detail:'The document could not be opened. Retry or contact support.');
  }
  return response;
}
