"""Build a private, offline review gallery. Never send example emails."""
import ast,csv,html,json,sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'backend'))
from app.libs.email_brand import render_email,button

# Event families have individual content layouts; document-request subtypes share a layout.
EVENTS='''Access|Investor invitation|Accept invitation|Your invitation opens the investment journey. Accept it before setting up your password.|existing
Access|Board invitation|Review invitation|Review the proposed position and respond. This message does not make an appointment final.|existing
Access|Invitation reminder|Review invitation|Your invitation is awaiting a response. Review the expiry and next step.|existing
Access|Account setup and password creation|Set up password|Your invitation has been accepted. Create your password through the secure account setup page.|existing
Access|Password reset|Reset password|You requested a password reset. Open the secure link; ignore this email if you did not request it.|identity-provider
Access|Email verification code|Verify email|Enter the one-time code on the Citizen screen you opened. Never send this code to anyone.|existing
Access|Administrator invitation and access grant|Open administration|Your administrator access has been granted. The platform checks your assigned roles when you sign in.|existing
Access|Profile completion reminder|Update profile|A small profile update is needed for your next activity. Complete only the information currently required.|existing
Investments|New investor subscription created by admin|Review subscription|A subscription has been recorded on your behalf. Review your name, share class, agreed price and payment balance.|existing
Investments|Existing investor top-up recorded|View portfolio|Your additional subscription appears alongside your previous investments. Its payment status is shown separately.|existing
Investments|Subscription payment instructions and invoice|View payment details|Your subscription is unpaid. Review the recorded receiving bank details and use your subscription reference.|existing
Investments|Outstanding payment reminder|View outstanding balance|A balance remains on this subscription. Check the latest amount before paying or submitting proof.|existing
Investments|Partial payment recorded|View payment history|A payment has been recorded. Your portfolio shows the amount received and the outstanding balance.|existing
Investments|Full payment confirmed and receipt|View receipt|The authorised administrator has confirmed the payment. Open the recorded receipt and subscription status.|existing
Investments|Share certificate available|View certificate|A certificate or controlled preview is available. Its status and any SAFE conversion-pending stamp remain visible.|existing
Investments|Investor welcome letter|View investment portfolio|Your investor workspace brings together subscriptions, payments and the documents you are authorised to view.|existing
Investments|Investment pledge or debit-order confirmation|Review arrangement|Your payment arrangement has been recorded. This is not confirmation that all instalments have been received.|existing
Investments|SAFE or top-up document pack ready|Review document pack|Your controlled document pack is ready for review. Check document versions and the subscription record.|hub-workflow
Documents|Signature requested|Review and authorise|A document is awaiting your authorised signature. Review the full document before signing.|hub-workflow
Documents|Signing reminder and completion|View signing status|Open the latest signing status. A completed signature does not, by itself, prove payment or SAFE conversion.|hub-workflow
Board|Welcome and document checklist|Open checklist|Your Board preparation checklist is ready. View the private document requirements that apply to your role.|existing
Board|Document requested|Upload document|A document is required for your role. Open the private checklist to upload it and see the reason.|existing
Board|Document approved|View document status|Your document review is complete. View the reviewer decision in the private portal.|existing
Board|Document resubmission required|Replace document|The reviewer needs a corrected document. Read the specific reason before replacing the file.|existing
Board|Missing-document reminder|Complete checklist|Some requested documents are still outstanding. Open the filtered list and complete the remaining items.|existing
Board|Document expiry warning|Review expiring documents|One or more documents need renewal. Review the expiry dates and upload replacements securely.|existing
Board|Compliance escalation|Review escalation|A restricted compliance item needs administrator attention. Sensitive details remain in the authorised workspace.|existing
Board|Consolidated daily document digest|Review outstanding items|A single summary brings together missing, rejected and expiring documents to reduce repeated messages.|existing
Board|Board engagement and low-engagement alert|Open Board workspace|A Board activity needs attention. Open the relevant workspace to see your permitted records.|existing
Board|Meeting invitation|View meeting|Review the agenda, meeting time and attendance response in the Board portal.|existing
Board|Meeting reminder|Open meeting agenda|Your meeting is approaching. Open the current agenda and documents through the authorised portal.|existing
Board|Governance session notification|Open governance session|A governance session or agenda update is available to the relevant participants.|existing
Data room|New document available|Open data room|A document has been added to the data room you can access. Sign in to review it securely.|existing
Data room|Confidentiality agreement reminder|Review agreement|Your data-room agreement needs a response before the related document access can be granted.|existing
Data room|Document access alert|Review access activity|A restricted document-access event has been recorded. Only authorised administrators can see the activity.|existing
Careers|Application acknowledgement|Track application|Your application has been saved. Review your application reference and any evidence still required.|workflow-design
Careers|Application status and interview invitation|View application update|There is an update to your application. Open the private record for the next action and confirmed interview details.|workflow-design
Careers|Offer or appointment documents|Review appointment documents|Documents are ready for your review. Any conditions, required approvals and execution status are shown on the record.|workflow-design
Business updates|Newsletter and quarterly review|Read progress update|A concise update groups verified progress under Governance, Strategy, Progress and Investment. Restricted items stay behind sign-in.|existing
Business updates|Project and milestone update|View progress|A verified milestone is available to your audience. Drafts and future targets are clearly distinguished from completed work.|workflow-design
Business updates|Share promotion announcement|View invitation-only offer|A promotion is available to eligible invited investors. Open the current approved terms, price, allocation and dates.|workflow-design
Business updates|Media release notification|Read publication|A reviewed corporate publication is available. Open the approved release and its supporting context.|existing
Banking|Accounts and virtual cards ready|Open accounts|Your cheque, savings and crypto sandbox accounts are ready for fictional-fund testing. No real banking operation is enabled.|existing-core-event
Banking|Card created or simulated physical order|Manage cards|A virtual card has been created, or a simulated physical-card order recorded. The message states which action occurred.|existing-core-event
Banking|Banking test access updated|Review banking access|An administrator changed your permitted pre-licensing activities. The message lists what was enabled or withdrawn.|existing-core-event
Banking|Cheque account energised|View cheque account|M5,000 in fictional funds has been added once to your cheque account for testing. It is not a deposit or investment refund.|existing-core-event'''

def build(destination):
    destination.mkdir(parents=True,exist_ok=True);(destination/'emails').mkdir(exist_ok=True)
    rows=[]
    for i,line in enumerate(EVENTS.splitlines(),1):
        group,name,cta,body,status=line.split('|')
        path='/board-portal' if group=='Board' else '/careers' if group=='Careers' else '/data-room' if group=='Data room' else '/my-subscriptions' if group=='Investments' else '/'
        url=('https://banking.citizenbank.co.ls/accounts' if group=='Banking' else 'https://citizenbank.co.ls'+path)
        content='<p>Hello Example Citizen,</p><p>'+html.escape(body)+'</p>'
        if 'code' in name:content+='<p style="font-size:30px;font-weight:bold;letter-spacing:6px">123 456</p><p>Example code only; use the expiry displayed by the identity provider.</p>'
        elif 'payment' in name.lower() or 'subscription' in name.lower():content+='<table><tr><th>Example record</th><td>SUB-EXAMPLE</td></tr><tr><th>Status</th><td>See the current saved record</td></tr></table>'
        content+=button(cta,url)+'<p><small>Design example only. No message has been sent and no example data is a real transaction.</small></p>'
        rendered=render_email(name,content,label=group.upper())
        filename=f'{i:02d}-'+''.join(c.lower() if c.isalnum() else '-' for c in name)+'.html'
        (destination/'emails'/filename).write_text(rendered,encoding='utf-8')
        rows.append(dict(number=i,family=group,email=name,primary_action=cta,implementation=status,preview='emails/'+filename))
    (ROOT/'docs/EMAIL_DESIGN_CATALOG.json').write_text(json.dumps(rows,indent=2),encoding='utf-8')
    with (destination/'email-inventory.csv').open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=rows[0].keys());w.writeheader();w.writerows(rows)
    sources=json.loads((ROOT/'docs/EMAIL_SOURCE_INVENTORY.json').read_text(encoding='utf-8'))
    (destination/'source-inventory.json').write_text(json.dumps(sources,indent=2),encoding='utf-8')
    achievements=json.loads((ROOT/'backend/reference_data/achievements_20261130.json').read_text(encoding='utf-8'))
    (destination/'achievement-review.json').write_text(json.dumps(achievements,indent=2,ensure_ascii=False),encoding='utf-8')
    cards=''.join(f'<article data-search="{html.escape((r["family"]+" "+r["email"]).lower())}"><small>{html.escape(r["family"])} · {html.escape(r["implementation"])}</small><h2>{r["number"]:02d}. {html.escape(r["email"])}</h2><p>Primary button: {html.escape(r["primary_action"])}</p><a class="button" target="_blank" href="{r["preview"]}">Open email design</a></article>' for r in rows)
    achievement_rows=''.join('<tr><td>'+html.escape(a['title'])+'</td><td>'+a['visibility']+'</td><td>'+('Verified / publishable' if a['is_published'] else 'Hold for confirmation')+'</td><td>'+html.escape(a['source_notes'])+'</td></tr>' for a in achievements)
    index='''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Citizen email and achievement review</title><style>body{font:16px/1.6 Arial,sans-serif;color:#1b2855;background:#f7f3fa;margin:0}main{max-width:1200px;margin:auto;padding:32px 20px}header{background:#1b2855;color:white;padding:36px;border-bottom:6px solid #cd266f;border-radius:16px}h1{line-height:1.2}h2{font-size:20px}nav{display:flex;gap:12px;flex-wrap:wrap;margin:24px 0}.button{display:inline-block;background:#3d236c;color:#fff;padding:12px 18px;text-decoration:none;border-radius:8px}input{font:inherit;padding:14px;border:1px solid #cbbbdc;border-radius:8px;width:100%;box-sizing:border-box}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(270px,1fr));gap:16px;margin:24px 0}article,section{background:#fff;padding:24px;border:1px solid #e5ddef;border-radius:12px}small{color:#645376}.notice{border-left:5px solid #fac022;padding:12px 18px;background:#fff5d6}table{border-collapse:collapse;width:100%;font-size:14px}td,th{padding:12px;border-bottom:1px solid #ddd;text-align:left;vertical-align:top}.scroll{overflow:auto}a{color:#3d236c}#notes li{margin-bottom:12px}</style><main><header><small style="color:#fac022">PRIVATE REVIEW PACK · 30 NOVEMBER 2026</small><h1>One Citizen identity.<br>Clearer emails. Verifiable progress.</h1><p>Individual email designs, source inventory and achievement publication controls.</p></header><nav><a class="button" href="#designs">Email designs</a><a class="button" href="#achievements">Achievements</a><a class="button" href="email-inventory.csv">Download inventory</a></nav><section id="notes"><h2>What was reviewed</h2><p>365 Gmail search matches across the available Citizen-related correspondence; 134 messages from Citizen Bank sender domains. Eighteen observed subject variants were read, plus selected business evidence and the actual pre-licensing account-ready reply. Source-code audit: 63 email/notification entry points, including shared helpers. The production website has 110 queued-history records, all marked sent, and no saved email-template rows. “Sent” means accepted by the service, not proven inbox delivery.</p><ul><li>Brand source: Citizen Bnk Branding_V2.pdf, 19 pages, Brand Development v0.2. White reading space, navy headings, purple/pink and warm coral/gold accents; African citizen-focused tone. The email palette translates the visual reference; it is not a claim that the guide specifies these exact hex codes.</li><li>Use the existing Citizen logo, a 600px fluid single-column email, Arial/Helvetica fallback type, a prominent primary action, meaningful image alt text and a plain-text alternative.</li><li>Correct old citizenhub.co.za/original website links at their generating workflows; do not rewrite expired token links from archived emails. Remove the invented “123 Financial Ave” footer.</li><li>Keep investment payment confirmation separate from bank deposits. Preserve unpaid, partial, fully paid, preview and SAFE conversion-pending labels from the record.</li><li>Marketing/newsletters need consent and unsubscribe. Transactional messages should explain the specific event. Do not add confidential records or attachments to general broadcasts.</li><li>The shared Core email service currently identifies its sender as Citizen Bank Invitations &lt;invitations@citizenbank.co.ls&gt;, reply-to admin@citizenbank.co.ls. The Resend owner account is not established by that sender address; verify it in provider diagnostics/dashboard.</li><li>Labels below distinguish existing code, identity-provider controlled email, Hub workflows and designs that still require workflow verification. They are not claims that every shown workflow is already operational.</li></ul></section><h2 id="designs">Email design catalogue</h2><label for="search">Find a message</label><input id="search" placeholder="e.g. invitation, payment, Board, account"><div class="grid">'''+cards+'''</div><section id="achievements"><h2>Evidence-backed achievement package</h2><p>Each item has an audience, publication status, date accuracy and private source notes. Source notes and creator identifiers are excluded from all public and member responses. Dates known only to month are displayed as months.</p><div class="notice">Draft newsletter statements are not completed achievements. No banking licence, capital receipt, final appointment or executed partnership is inferred. The administrator confirmed all six advertised leadership positions officially open on 30 November.</div><div class="scroll"><table><tr><th>Achievement</th><th>Audience</th><th>Readiness</th><th>Private evidence</th></tr>'''+achievement_rows+'''</table></div><p>Audience choices: Public, Signed-in users, Investors/shareholders, Board members, Internal staff. Publication is a separate switch. Super Admin and authorised administration can maintain all records. Unpublished material stays in administration.</p><p><a href="achievement-review.json">Achievement data and source references</a> · <a href="source-inventory.json">Source entry-point inventory</a></p></section><p>Design previews use example data only. This private review pack must not be placed on a public web server because it includes restricted source notes.</p></main><script>document.getElementById('search').oninput=function(){const q=this.value.toLowerCase();document.querySelectorAll('article').forEach(a=>a.hidden=!a.dataset.search.includes(q));};</script></html>'''
    (destination/'index.html').write_text(index,encoding='utf-8')
    print(json.dumps({'designs':len(rows),'source_entry_points':len(sources),'achievement_candidates':len(achievements),'index':str(destination/'index.html')}))

if __name__=='__main__':build(Path(sys.argv[1]))
