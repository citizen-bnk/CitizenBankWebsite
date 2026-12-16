import {auth} from 'app/auth';
export async function investorTransport(operation:string,data:Record<string,unknown>={}){
 const response=await fetch('/api/platform/investor-administration',{method:'POST',headers:{'Content-Type':'application/json',Authorization:await auth.getAuthHeaderValue()},body:JSON.stringify({operation,data}),signal:AbortSignal.timeout(45000)});
 if(!response.ok){const issue=await response.json().catch(()=>null);throw Error((typeof issue?.detail==='string'?issue.detail:'The request could not be completed. Retry.')+(issue?.code?' (Issue: '+issue.code+')':''));}
 return response;
}
export async function investorRequest(operation:string,data:Record<string,unknown>={}){return (await investorTransport(operation,data)).json();}

export async function uploadInvestorDossierDocument(personId:string,documentKind:string,file:File){
 const form=new FormData();form.set('person_id',personId);form.set('document_kind',documentKind);form.set('file',file);
 const response=await fetch('/api/platform/investor-dossier-documents',{method:'POST',headers:{Authorization:await auth.getAuthHeaderValue()},body:form,signal:AbortSignal.timeout(60000)});
 if(!response.ok){const issue=await response.json().catch(()=>null);throw Error((typeof issue?.detail==='string'?issue.detail:'Document upload could not be completed. Retry.')+(issue?.code?' (Issue: '+issue.code+')':''));}
 return response.json();
}

export async function openInvestorDossierDocument(documentId:string){
 const tab=window.open('about:blank','_blank');
 if(!tab)throw Error('Your browser blocked the document window. Allow pop-ups for this site, then try again.');
 tab.opener=null;
 const response=await fetch('/api/platform/investor-dossier-documents/'+encodeURIComponent(documentId),{headers:{Authorization:await auth.getAuthHeaderValue()},signal:AbortSignal.timeout(45000)});
 if(!response.ok){tab.close();const issue=await response.json().catch(()=>null);throw Error(typeof issue?.detail==='string'?issue.detail:'Private document could not be opened.');}
 const blob=await response.blob();const url=URL.createObjectURL(blob);tab.location.href=url;window.setTimeout(()=>URL.revokeObjectURL(url),60000);
}
