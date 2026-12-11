import {useCallback,useEffect,useState} from 'react';
import {Header} from '@/components/Header';
import {Button} from '@/components/ui/button';
import {Input} from '@/components/ui/input';
import {licensingRequest,uploadLicensingDocument,previewLicensingDocument} from '@/utils/licensingCandidates';

type Candidate={id:string;position_title:string;status:string;consented_at:string|null};
type Detail={candidate:Candidate;answers:Record<string,string>;suggested_answers:Record<string,string>;documents:{id:string;document_type:string;filename:string;status:string}[]};
const questions:[string,string,string][]=[
  ['legal_name','What is your full legal name?','e.g. Matumahole Clementina Phafane'],
  ['nationality','What is your nationality?','e.g. Lesotho'],
  ['date_of_birth','What is your date of birth?','e.g. 20 May 1980'],
  ['residential_address','What is your residential address?','e.g. House number, street, town and country'],
  ['identity_number','What is your national ID or passport number?','e.g. Your current official identification number'],
  ['professional_qualifications','Which qualifications are relevant to this role?','e.g. Degree, professional membership, institution and year'],
  ['employment_history','Describe your employment history.','e.g. Employer, position, dates and reason for leaving'],
  ['other_directorships','List current and recent directorships.','e.g. Organisation, role and dates; or None'],
  ['financial_institution_interests','Do you hold interests in other financial institutions?','e.g. Institution, nature and size of interest; or None'],
  ['conflicts_of_interest','Are there relationships or conflicts to disclose?','e.g. Related party, relationship and how the conflict will be managed; or None'],
  ['regulatory_disclosures','Are there relevant regulatory or legal matters to disclose?','e.g. Matter, authority, date and outcome; or None'],
  ['references','Who can provide professional references?','e.g. Name, organisation, relationship and contact details'],
  ['declaration','Confirm that your answers are accurate and complete.','e.g. I confirm that the information is accurate and will notify Citizen Digital of changes.'],
];
const evidence:[string,string][]=[['identity','Identity document'],['address','Proof of address'],['cv','Curriculum vitae'],['qualifications','Qualifications'],['interests','Declaration of interests'],['assets_liabilities','Assets and liabilities'],['tax_clearance','Tax clearance'],['police_clearance','Police clearance'],['character_reference','Character reference'],['bank_reference','Bank reference']];

function Profile(){
  const [candidates,setCandidates]=useState<Candidate[]>([]),[selected,setSelected]=useState<string>(),[detail,setDetail]=useState<Detail>(),[step,setStep]=useState(0),[answer,setAnswer]=useState(''),[busy,setBusy]=useState(false),[issue,setIssue]=useState(''),[message,setMessage]=useState('');
  const load=useCallback(async()=>{setIssue('');try{const d=await licensingRequest<{candidates:Candidate[]}>('/mine');setCandidates(d.candidates);if(d.candidates.length&&!selected)setSelected(d.candidates[0].id);}catch(e){setIssue(e instanceof Error?e.message:'Your licensing checklist could not be opened.');}},[selected]);
  useEffect(()=>{void load();},[load]);
  useEffect(()=>{if(!selected)return;void licensingRequest<Detail>('/'+selected).then(setDetail).catch(e=>setIssue(e instanceof Error?e.message:'Checklist unavailable.'));},[selected]);
  useEffect(()=>{setAnswer(detail?.answers[questions[step][0]]||detail?.suggested_answers?.[questions[step][0]]||'');},[detail,step]);
  async function consent(){if(!selected)return;setBusy(true);try{await licensingRequest('/'+selected+'/consent','POST');setDetail(await licensingRequest<Detail>('/'+selected));setMessage('You can now complete your information.');}catch(e){setIssue(e instanceof Error?e.message:'Consent could not be recorded.');}finally{setBusy(false);}}
  async function save(){if(!selected||!answer.trim())return;setBusy(true);setIssue('');try{await licensingRequest('/'+selected+'/answers','PUT',{field_code:questions[step][0],value:answer.trim()});setDetail(await licensingRequest<Detail>('/'+selected));setMessage('Answer saved.');if(step<questions.length-1)setStep(step+1);}catch(e){setIssue(e instanceof Error?e.message:'Answer could not be saved.');}finally{setBusy(false);}}
  async function upload(kind:string,file:File){if(!selected)return;setBusy(true);setIssue('');try{await uploadLicensingDocument(selected,kind,file);setDetail(await licensingRequest<Detail>('/'+selected));setMessage('Document uploaded for review.');}catch(e){setIssue(e instanceof Error?e.message:'Document upload failed.');}finally{setBusy(false);}}
  async function preview(id:string){if(!selected)return;try{await previewLicensingDocument(selected,id);}catch(e){setIssue(e instanceof Error?e.message:'Document unavailable.');}}
  const candidate=detail?.candidate;
  return <><Header/><main className="max-w-3xl mx-auto px-4 py-7 space-y-6 [&_button]:min-h-10"><div><h1 className="text-3xl font-bold">Your licensing information</h1><p className="text-muted-foreground mt-2">Your proposed role does not become an appointment until the formal decision is recorded.</p></div>
    {issue&&<p role="alert" className="rounded-lg border border-red-300 bg-red-50 p-4">{issue} <Button variant="outline" onClick={()=>void load()}>Retry</Button></p>}{message&&<p role="status" className="rounded-lg bg-green-50 p-3">{message}</p>}
    {!candidates.length&&!issue&&<p role="status">No board or licensing information has been requested from you yet.</p>}
    {candidates.length>1&&<label>Proposed role<select className="block w-full border rounded-md p-2 mt-1" value={selected} onChange={e=>{setSelected(e.target.value);setStep(0);}}>{candidates.map(c=><option key={c.id} value={c.id}>{c.position_title}</option>)}</select></label>}
    {candidate&&<><div className="border rounded-xl p-5"><h2 className="text-xl font-semibold">{candidate.position_title}</h2><p className="text-sm text-muted-foreground">Status: {candidate.status.replaceAll('_',' ')}</p></div>
      {!candidate.consented_at?<section className="border rounded-xl p-5 space-y-4"><h2 className="text-xl font-semibold">Before you begin</h2><p>Your answers and uploaded evidence will be used to assess your proposed role and prepare Citizen Digital’s licensing application. Authorised administrators can review them. You can correct your answers while collection is open.</p><Button disabled={busy} onClick={()=>void consent()}>I agree to provide this information</Button></section>:<>
        <section className="border rounded-xl p-5 space-y-4"><div className="flex justify-between text-sm"><span>Question {step+1} of {questions.length}</span><span>{Object.keys(detail?.answers||{}).length} saved</span></div><div className="h-2 rounded-full bg-gray-100"><div className="h-2 rounded-full bg-blue-700" style={{width:`${((step+1)/questions.length)*100}%`}}/></div><h2 className="text-xl font-semibold">{questions[step][1]}</h2><textarea className="w-full border rounded-lg p-3 min-h-28" value={answer} onChange={e=>setAnswer(e.target.value)} placeholder={questions[step][2]} maxLength={5000} disabled={candidate.status!=='collecting'}/><div className="flex flex-wrap gap-3"><Button variant="outline" disabled={step===0} onClick={()=>setStep(step-1)}>Back</Button><Button disabled={busy||!answer.trim()||candidate.status!=='collecting'} onClick={()=>void save()}>{step===questions.length-1?'Save answer':'Save & continue'}</Button>{step<questions.length-1&&<Button variant="ghost" onClick={()=>setStep(step+1)}>Skip for now</Button>}</div></section>
        <section className="border rounded-xl p-5 space-y-4"><h2 className="text-xl font-semibold">Supporting documents</h2><p className="text-sm text-muted-foreground">Upload PDF, PNG or JPEG files. Each is private and reviewed before use in an application.</p><div className="grid gap-3 sm:grid-cols-2">{evidence.map(([code,label])=><label key={code} className="border rounded-lg p-3 block"><strong>{label}</strong><input className="block mt-2 text-sm max-w-full" aria-label={'Upload '+label} type="file" accept=".pdf,.png,.jpg,.jpeg" disabled={busy||candidate.status!=='collecting'} onChange={e=>{const file=e.target.files?.[0];if(file)void upload(code,file);e.target.value='';}}/></label>)}</div>{detail?.documents?.length? <ul className="space-y-2">{detail.documents.map(d=><li key={d.id} className="flex justify-between gap-2 text-sm"><button className="underline text-blue-800" onClick={()=>void preview(d.id)}>{d.filename}</button><span>{d.status.replaceAll('_',' ')}</span></li>)}</ul>:null}</section>
      </>}
    </>}
  </main></>;
}
export default function LicensingProfile(){return <Profile/>}
