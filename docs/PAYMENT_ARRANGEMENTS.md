# Payment arrangements and withdrawal review

The workflow is for Citizen Digital’s Lesotho operations. The Super Admin must enter approved wording and a complete gazetted holiday calendar in Investor management → Payment arrangements → Withdrawal settings. The system counts 14 clear working days after confirmed service, excluding weekends and calendar holidays. Confirm the governing articles, service rules and wording with Citizen Digital’s legal adviser before enabling the process. No legal templates or live arrangements are seeded automatically.

1. Open the investor’s payment arrangements and record the agreed terms, evidence reference and dated instalments. The schedule must equal the outstanding subscription balance.
2. The scheduler queues up to two reminders per unpaid instalment, beginning up to three days before it falls due. The second is at least seven days after the first was sent and after the due date. Payment evidence, a reconciled balance or suspended communications stop reminders.
3. For an overdue instalment, a Super Admin queues the approved notice and records actual service with an evidence reference. If the planned date is missed, reissue the notice with a new date. The deadline is based on the recorded service date and the frozen calendar version.
4. After the deadline, prepare the withdrawal agreement. The investor reviews the exact PDF and explicitly authorises their saved signature. The signed PDF, hash and audit record are retained privately.
5. A Super Admin records the authorised resolution, confirms the share register has been reconciled and records a legal review reference. Only individually reviewed, identity-matched beneficiaries may be selected for account dormancy. Privileged accounts require a separate review. The system does not automatically cancel holdings or infer conversion of a SAFE.
6. Each restricted person can sign in to the website’s account-reactivation screen and request review. A Super Admin records the decision and evidence reference. Access resumes only when all applicable restrictions are released.

Do not infer beneficiary identity from a name alone. Review identity evidence and the legal basis for each person before selecting them. The system cannot restrict unregistered or unmatched beneficiaries. Public website pages remain available. Review the register and actual payment evidence before each action. No timer withdraws shares automatically.

Apply migrations 029 and 030 before deploying the website, Core, Hub and banking clients. Verify the communication scheduler, private document storage and email provider are configured. Test with fictional records in an isolated environment. The signed document is a platform signature record, and its legal sufficiency must be confirmed by counsel.
