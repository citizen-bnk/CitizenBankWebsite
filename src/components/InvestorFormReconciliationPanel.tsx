import { useCallback, useEffect, useState } from "react";
import { AlertTriangle, CheckCircle2, ExternalLink, RefreshCw } from "lucide-react";
import { apiClient } from "app";
import { auth } from "app/auth";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Badge } from "@/components/ui/badge";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Card, CardContent } from "@/components/ui/card";
import { toast } from "sonner";

type Submission = {
  id: number;
  row_number: number;
  submitted_at: string | null;
  email: string | null;
  full_name: string | null;
  id_number: string | null;
  share_class: string | null;
  price_per_share: number | null;
  num_shares: number | null;
  declared_total: number | null;
  calculated_total: number | null;
  status: string;
  issue_codes: string[];
  linked_user_id: string | null;
  linked_invitation_id: number | null;
  linked_subscription_id: string | null;
  payment_proof_url: string | null;
  detected_currency: "LSL" | "ZAR" | null;
  resolved_currency: "LSL" | "ZAR" | null;
};

type ShareClass = { class_name: string; display_name: string; price_per_share: number; is_active: boolean };
type Workflow = {
  workflow_key: string;
  investor_email: string;
  full_name: string | null;
  stage: string;
  invitation_reminders_sent: number;
  payment_reminders_sent: number;
  next_action_at: string | null;
  arranged_payment_date: string | null;
  communication_paused: boolean;
  payment_proof_verified: boolean | null;
  total_amount: number | null;
  amount_paid: number | null;
  subscription_id: string | null;
  withdrawal_review_due_at: string | null;
};

const endpoint = "/api/routes/investor-form-reconciliation";

async function request(path: string, init?: RequestInit) {
  const authorization = await auth.getAuthHeaderValue();
  return fetch(`${window.location.origin}${endpoint}${path}`, {
    ...init,
    credentials: "include",
    headers: {
      ...(init?.headers || {}),
      Authorization: authorization,
      ...(init?.body ? { "Content-Type": "application/json" } : {}),
    },
  });
}

function money(value: number | null, currency: string = "LSL") {
  return value == null ? "—" : `${currency} ${value.toLocaleString("en-ZA", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

export function InvestorFormReconciliationPanel() {
  const [rows, setRows] = useState<Submission[]>([]);
  const [workflows, setWorkflows] = useState<Workflow[]>([]);
  const [classes, setClasses] = useState<ShareClass[]>([]);
  const [loading, setLoading] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [selected, setSelected] = useState<Submission | null>(null);
  const [confirmedTotal, setConfirmedTotal] = useState("");
  const [confirmedClass, setConfirmedClass] = useState("");
  const [confirmedCurrency, setConfirmedCurrency] = useState<"" | "LSL" | "ZAR">("");
  const [note, setNote] = useState("");
  const [saving, setSaving] = useState(false);
  const [arranging, setArranging] = useState<Workflow | null>(null);
  const [arrangementDate, setArrangementDate] = useState("");
  const [arrangementNote, setArrangementNote] = useState("");
  const [rejecting, setRejecting] = useState<Workflow | null>(null);
  const [rejectionReason, setRejectionReason] = useState("");
  const [rejectingSaving, setRejectingSaving] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const response = await request("/submissions?limit=300");
      if (!response.ok) throw new Error((await response.json()).detail || "Unable to load form records");
      setRows(await response.json());
      const workflowResponse = await request("/workflows?limit=300");
      if (workflowResponse.ok) setWorkflows(await workflowResponse.json());
      const classResponse = await apiClient.get_share_classes_admin();
      if (classResponse.ok) {
        const data = (await classResponse.json()) as ShareClass[];
        setClasses(data.filter((item) => item.is_active));
      }
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Unable to load form records");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  const sync = async () => {
    setSyncing(true);
    try {
      const response = await request("/sync", { method: "POST" });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "Google Form sync failed");
      toast.success(`Synced ${result.source_rows} rows; linked ${result.linked}; review needed for ${result.needs_review}.`);
      await load();
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Google Form sync failed");
    } finally {
      setSyncing(false);
    }
  };

  const openResolution = (row: Submission) => {
    setSelected(row);
    setConfirmedTotal(String(row.declared_total ?? row.calculated_total ?? ""));
    setConfirmedClass(classes.find((item) => item.class_name.toLowerCase() === (row.share_class || "").toLowerCase())?.class_name || "");
    setConfirmedCurrency(row.resolved_currency || row.detected_currency || "");
    setNote("");
  };

  const resolve = async () => {
    if (!selected || !confirmedClass || !confirmedTotal || !confirmedCurrency || note.trim().length < 8) {
      toast.error("Choose the share class and payment country, confirm the total, and add a short review note.");
      return;
    }
    setSaving(true);
    try {
      const response = await request(`/submissions/${selected.id}/resolve-total`, {
        method: "POST",
        body: JSON.stringify({
          confirmed_total: Number(confirmedTotal),
          confirmed_share_class: confirmedClass,
          confirmed_currency: confirmedCurrency,
          note: note.trim(),
        }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "Unable to resolve submission");
      toast.success("Form record linked to the investor subscription.");
      setSelected(null);
      await load();
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Unable to resolve submission");
    } finally {
      setSaving(false);
    }
  };

  const reviewable = (row: Submission) => row.status === "needs_review" && row.issue_codes.every((code) =>
    ["AMOUNT_MISMATCH", "SHARE_CLASS_MAPPING_REQUIRED", "OFFER_PRICE_DIFFERS_FROM_CURRENT_SHARE_CLASS", "PAYMENT_CURRENCY_NOT_CONFIRMED", "CURRENCY_RATE_UNAVAILABLE", "INVALID_PAYMENT_PROOF_LINK"].includes(code),
  );

  const changeCommunication = async (workflow: Workflow, action: "pause" | "resume") => {
    try {
      const response = await request(`/workflows/${encodeURIComponent(workflow.workflow_key)}/${action}${action === "pause" ? `?note=${encodeURIComponent("Paused by administrator")}` : ""}`, { method: "POST" });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "Unable to update follow-up");
      toast.success(action === "pause" ? "Investor communication paused." : "Investor follow-up resumed.");
      await load();
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Unable to update follow-up");
    }
  };

  const enablePaymentReminders = async (workflow: Workflow) => {
    try {
      const response = await request(`/workflows/${encodeURIComponent(workflow.workflow_key)}/enable-payment-reminders`, { method: "POST" });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "Unable to enable payment reminders");
      toast.success("Payment reminders enabled. The next reminder is queued for the next email-queue run.");
      await load();
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Unable to enable payment reminders");
    }
  };

  const rejectPaymentEvidence = async () => {
    if (!rejecting || rejectionReason.trim().length < 8) {
      toast.error("Add a clear reason of at least 8 characters.");
      return;
    }
    setRejectingSaving(true);
    try {
      const response = await request(`/workflows/${encodeURIComponent(rejecting.workflow_key)}/reject-payment-evidence`, {
        method: "POST",
        body: JSON.stringify({ reason: rejectionReason.trim() }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "Unable to reject payment evidence");
      toast.success("Payment evidence rejected. The reason was recorded and the subscription returned to payment pending.");
      setRejecting(null);
      setRejectionReason("");
      await load();
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Unable to reject payment evidence");
    } finally {
      setRejectingSaving(false);
    }
  };

  const saveArrangement = async () => {
    if (!arranging || !arrangementDate || arrangementNote.trim().length < 4) {
      toast.error("Enter a payment date and short note.");
      return;
    }
    try {
      const response = await request(`/workflows/${encodeURIComponent(arranging.workflow_key)}/arrangement`, {
        method: "POST",
        body: JSON.stringify({ payment_date: arrangementDate, note: arrangementNote.trim() }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "Unable to save arrangement");
      toast.success("Payment arrangement recorded. Reminders are rescheduled around that date.");
      setArranging(null);
      await load();
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Unable to save arrangement");
    }
  };

  return (
    <div className="space-y-4">
      <Card>
        <CardContent className="flex flex-col gap-3 p-4 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <h2 className="font-semibold">Google Form subscriptions</h2>
            <p className="text-sm text-muted-foreground">Rows sync safely into investor subscriptions. Amounts and payments are never guessed.</p>
          </div>
          <Button onClick={sync} disabled={syncing || loading}>
            <RefreshCw className={`mr-2 h-4 w-4 ${syncing ? "animate-spin" : ""}`} />
            {syncing ? "Syncing…" : "Sync now"}
          </Button>
        </CardContent>
      </Card>

      {loading && rows.length === 0 ? (
        <div className="rounded-lg border p-8 text-center text-sm text-muted-foreground">Loading form submissions…</div>
      ) : rows.length === 0 ? (
        <div className="rounded-lg border p-8 text-center text-sm text-muted-foreground">No form responses have been synced yet.</div>
      ) : (
        <div className="space-y-3">
          {rows.map((row) => (
            <Card key={row.id}>
              <CardContent className="grid gap-4 p-4 lg:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)_minmax(0,1fr)_auto] lg:items-center">
                <div className="min-w-0">
                  <div className="truncate font-medium">{row.full_name || "Name missing"}</div>
                  <div className="truncate text-sm text-muted-foreground">{row.email || "Email missing"} · Form row {row.row_number}</div>
                  <div className="text-xs text-muted-foreground">{row.submitted_at ? new Date(row.submitted_at).toLocaleString() : "Date unavailable"}</div>
                </div>
                <div className="text-sm">
                  <div>{row.share_class || "Share class missing"}</div>
                  <div className="text-muted-foreground">{row.num_shares ?? "—"} shares × {money(row.price_per_share, row.detected_currency || row.resolved_currency || "currency unclear")}</div>
                </div>
                <div className="text-sm">
                  <div>Entered: {row.detected_currency || row.resolved_currency || "Currency to confirm"} {row.declared_total?.toLocaleString("en-ZA", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) ?? "—"}</div>
                  <div className="text-muted-foreground">Calculated: {row.detected_currency || row.resolved_currency || "Currency to confirm"} {row.calculated_total?.toLocaleString("en-ZA", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) ?? "—"}</div>
                </div>
                <div className="flex flex-wrap items-center gap-2 lg:justify-end">
                  <Badge variant={row.status === "linked" ? "default" : "secondary"}>{row.status.replaceAll("_", " ")}</Badge>
                  {row.payment_proof_url?.startsWith("https://") && (
                    <Button size="sm" variant="outline" asChild>
                      <a href={row.payment_proof_url} target="_blank" rel="noreferrer">Proof <ExternalLink className="ml-1 h-3 w-3" /></a>
                    </Button>
                  )}
                  {reviewable(row) && <Button size="sm" variant="outline" onClick={() => openResolution(row)}>Review</Button>}
                  {row.linked_subscription_id && <span className="text-xs text-muted-foreground">{row.linked_subscription_id}</span>}
                </div>
                {row.issue_codes.length > 0 && (
                  <div className="flex items-start gap-2 text-sm text-amber-700 lg:col-span-4">
                    <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
                    <span>{row.issue_codes.map((issue) => issue.replaceAll("_", " ").toLowerCase()).join(" · ")}</span>
                  </div>
                )}
              </CardContent>
            </Card>
          ))}
        </div>
      )}

      <div className="pt-3">
        <div className="mb-3 flex items-center justify-between gap-3">
          <div>
            <h2 className="font-semibold">Investor follow-up queue</h2>
            <p className="text-sm text-muted-foreground">Invitations stop after two reminders. Unpaid subscriptions get up to five daily reminders, then enter a 14-business-day review window.</p>
          </div>
          <Button variant="outline" size="sm" onClick={() => void load()} disabled={loading}><RefreshCw className={`mr-2 h-4 w-4 ${loading ? "animate-spin" : ""}`} />Refresh</Button>
        </div>
        {workflows.length === 0 ? (
          <div className="rounded-lg border p-6 text-center text-sm text-muted-foreground">No investor follow-ups have been scheduled.</div>
        ) : (
          <div className="space-y-3">
            {workflows.map((workflow) => (
              <Card key={workflow.workflow_key}>
                <CardContent className="flex flex-col gap-3 p-4 md:flex-row md:items-center md:justify-between">
                  <div className="min-w-0">
                    <div className="font-medium">{workflow.full_name || "Investor"}</div>
                    <div className="truncate text-sm text-muted-foreground">{workflow.investor_email}{workflow.subscription_id ? ` · ${workflow.subscription_id}` : " · Invitation"}</div>
                    <div className="mt-1 flex flex-wrap gap-2 text-xs text-muted-foreground">
                      <Badge variant="outline">{workflow.stage.replaceAll("_", " ")}</Badge>
                      <span>Invites: {workflow.invitation_reminders_sent}/2</span>
                      {workflow.subscription_id && <span>Payment reminders: {workflow.payment_reminders_sent}/5</span>}
                      {workflow.arranged_payment_date && <span>Arrangement: {workflow.arranged_payment_date}</span>}
                      {workflow.withdrawal_review_due_at && <span>Review due: {new Date(workflow.withdrawal_review_due_at).toLocaleDateString()}</span>}
                    </div>
                    {workflow.subscription_id && workflow.payment_proof_verified === true &&
                      Number(workflow.amount_paid || 0) < Number(workflow.total_amount || 0) && (
                        <p className="mt-2 text-xs text-amber-700">
                          Payment evidence is verified and a balance remains. Reminders can be enabled for the outstanding amount.
                        </p>
                    )}
                  </div>
                  <div className="flex flex-wrap gap-2">
                    {workflow.subscription_id && <Button size="sm" variant="outline" onClick={() => { setArranging(workflow); setArrangementDate(workflow.arranged_payment_date || ""); setArrangementNote(""); }}>Payment arrangement</Button>}
                    {workflow.subscription_id && workflow.payment_proof_verified === true &&
                      Number(workflow.amount_paid || 0) < Number(workflow.total_amount || 0) &&
                      (workflow.stage === "proof_review" || workflow.stage === "payment_pending") && (
                        <Button size="sm" variant="default" onClick={() => void enablePaymentReminders(workflow)}>
                          Turn on payment reminders
                        </Button>
                    )}
                    {workflow.subscription_id && workflow.stage === "proof_review" && (
                      <Button size="sm" variant="outline" onClick={() => { setRejecting(workflow); setRejectionReason(""); }}>
                        Reject payment evidence
                      </Button>
                    )}
                    <Button size="sm" variant={workflow.communication_paused ? "default" : "outline"} onClick={() => void changeCommunication(workflow, workflow.communication_paused ? "resume" : "pause")}>
                      {workflow.communication_paused ? "Resume reminders" : "Pause reminders"}
                    </Button>
                  </div>
                </CardContent>
              </Card>
            ))}
          </div>
        )}
      </div>

      <Dialog open={!!selected} onOpenChange={(open) => !open && setSelected(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Review subscription figures</DialogTitle>
            <DialogDescription>
              Source values stay recorded. Confirm the amount and share class that should be linked before reminders begin.
            </DialogDescription>
          </DialogHeader>
          {selected && (
            <div className="space-y-4">
              <div className="rounded-md bg-muted p-3 text-sm">
                <div><strong>{selected.full_name}</strong> · {selected.email}</div>
                <div className="mt-1">Entered {selected.detected_currency || selected.resolved_currency || "currency not identified"} {selected.declared_total?.toLocaleString("en-ZA", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) ?? "—"} · Calculated {selected.calculated_total?.toLocaleString("en-ZA", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) ?? "—"}</div>
              </div>
              <div className="space-y-2">
                <Label htmlFor="confirmed-class">Confirmed share class</Label>
                <select id="confirmed-class" className="h-10 w-full rounded-md border bg-background px-3 text-sm" value={confirmedClass} onChange={(event) => setConfirmedClass(event.target.value)}>
                  <option value="">Select a current class</option>
                  {classes.map((item) => <option key={item.class_name} value={item.class_name}>{item.display_name || item.class_name} · LSL {item.price_per_share.toFixed(2)}</option>)}
                </select>
              </div>
              <div className="space-y-2">
                <Label htmlFor="confirmed-currency">Payment country and currency</Label>
                <select id="confirmed-currency" className="h-10 w-full rounded-md border bg-background px-3 text-sm" value={confirmedCurrency} onChange={(event) => setConfirmedCurrency(event.target.value as "" | "LSL" | "ZAR")}>
                  <option value="">Select the currency used in the form</option>
                  <option value="LSL">Lesotho · LSL</option>
                  <option value="ZAR">South Africa · ZAR</option>
                </select>
                {confirmedCurrency === "ZAR" && <p className="text-xs text-muted-foreground">The system converts the confirmed amount to the LSL ledger using the current exchange-rate setting.</p>}
              </div>
              <div className="space-y-2">
                <Label htmlFor="confirmed-total">Confirmed subscription total ({confirmedCurrency || "select currency"})</Label>
                <Input id="confirmed-total" type="number" min="0.01" step="0.01" value={confirmedTotal} onChange={(event) => setConfirmedTotal(event.target.value)} />
              </div>
              <div className="space-y-2">
                <Label htmlFor="resolution-note">Administrator note</Label>
                <Textarea id="resolution-note" value={note} onChange={(event) => setNote(event.target.value)} placeholder="Example: Confirmed against the signed SAFE note and bank statement." />
              </div>
            </div>
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setSelected(null)}>Cancel</Button>
            <Button onClick={resolve} disabled={saving || !selected}>{saving ? "Saving…" : <><CheckCircle2 className="mr-2 h-4 w-4" />Confirm and link</>}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={!!arranging} onOpenChange={(open) => !open && setArranging(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Record payment arrangement</DialogTitle>
            <DialogDescription>The investor will get a reminder the day before the agreed payment date. If payment is not confirmed, the normal follow-up resumes.</DialogDescription>
          </DialogHeader>
          <div className="space-y-4">
            <div className="space-y-2"><Label htmlFor="arrangement-date">Agreed payment date</Label><Input id="arrangement-date" type="date" value={arrangementDate} onChange={(event) => setArrangementDate(event.target.value)} /></div>
            <div className="space-y-2"><Label htmlFor="arrangement-note">Note</Label><Textarea id="arrangement-note" value={arrangementNote} onChange={(event) => setArrangementNote(event.target.value)} placeholder="Example: Investor confirmed payment after salary clears." /></div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setArranging(null)}>Cancel</Button>
            <Button onClick={saveArrangement}>Save arrangement</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={!!rejecting} onOpenChange={(open) => !open && setRejecting(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Reject payment evidence</DialogTitle>
            <DialogDescription>
              This keeps the subscription and uploaded proof on record, marks the evidence as rejected, and returns the workflow to payment pending. Reminders can then be enabled again.
            </DialogDescription>
          </DialogHeader>
          {rejecting && (
            <div className="space-y-3">
              <div className="rounded-md bg-muted p-3 text-sm">
                <strong>{rejecting.full_name || "Investor"}</strong>
                <div className="text-muted-foreground">{rejecting.subscription_id}</div>
              </div>
              <div className="space-y-2">
                <Label htmlFor="payment-rejection-reason">Reason for rejection</Label>
                <Textarea
                  id="payment-rejection-reason"
                  value={rejectionReason}
                  onChange={(event) => setRejectionReason(event.target.value)}
                  placeholder="Example: The proof does not match the subscription reference or amount."
                />
              </div>
            </div>
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setRejecting(null)}>Cancel</Button>
            <Button variant="destructive" onClick={() => void rejectPaymentEvidence()} disabled={rejectingSaving || !rejecting}>
              {rejectingSaving ? "Saving…" : "Reject evidence"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
