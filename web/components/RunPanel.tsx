"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { ApiError, getRun, resumeRun, type Pause, type PlanEdits, type ResumeContent, type RunAccess, type Snapshot } from "../lib/api";
import Report from "./Report";

const POLL_INTERVAL = 1_500;
const STAGES: Record<string, string> = {
  intake: "Reading the hiring request",
  clarify: "Checking the clarified scope",
  plan: "Planning the search",
  approve: "Applying the approved search plan",
  select: "Selecting a jobs query",
  fetch: "Gathering job postings",
  assess: "Checking evidence coverage",
  broaden: "Widening the date window",
  dispatch: "Preparing evidence batches",
  extract: "Analysing posting snippets",
  merge: "Calculating market metrics",
  compose: "Preparing the brief",
  finish: "Finalizing the run",
};

type Clarification = Extract<Pause, { kind: "clarify" }>;
type Approval = Extract<Pause, { kind: "approve" }>;
type SubmitReply = (reply: ResumeContent, signal: AbortSignal) => Promise<void>;

function usePauseSubmission(onReply: SubmitReply) {
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  const [waiting, setWaiting] = useState(false);
  const request = useRef<AbortController | null>(null);
  const cooldown = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => () => {
    request.current?.abort();
    if (cooldown.current !== null) clearTimeout(cooldown.current);
  }, []);

  async function send(reply: ResumeContent) {
    if (request.current || waiting) return;
    const controller = new AbortController();
    request.current = controller;
    setSending(true);
    setError("");
    try {
      await onReply(reply, controller.signal);
    } catch (cause) {
      if (controller.signal.aborted) return;
      if (cause instanceof ApiError && cause.status === 429) {
        const seconds = cause.retryAfter || 2;
        setWaiting(true);
        setError(`The run service is busy. Try again in ${seconds} second${seconds === 1 ? "" : "s"}.`);
        cooldown.current = setTimeout(() => {
          setWaiting(false);
          setError("");
        }, seconds * 1_000);
      } else {
        setError(cause instanceof Error ? cause.message : "The reply could not be sent. Try again.");
      }
    } finally {
      if (!controller.signal.aborted) setSending(false);
      request.current = null;
    }
  }

  return { sending, waiting, error, setError, send };
}

function ClarifyForm({ pause, onReply }: { pause: Clarification; onReply: SubmitReply }) {
  const [answers, setAnswers] = useState(() => pause.questions.map(() => ""));
  const firstInput = useRef<HTMLTextAreaElement>(null);
  const { sending, waiting, error, send } = usePauseSubmission(onReply);

  useEffect(() => { firstInput.current?.focus(); }, []);

  function submit(event: FormEvent) {
    event.preventDefault();
    const trimmed = answers.map((answer) => answer.trim());
    if (trimmed.every(Boolean)) void send({ answers: trimmed });
  }

  return (
    <form className="clarification-form" onSubmit={submit} aria-busy={sending}>
      <h1>Clarify your request</h1>
      <p>Answer these questions to continue the same scan.</p>
      <ol>
        {pause.questions.map((question, index) => (
          <li key={index}>
            <label htmlFor={`answer-${index}`}><span aria-hidden="true">{index + 1}.</span> {question}</label>
            <textarea
              id={`answer-${index}`} ref={index === 0 ? firstInput : null}
              rows={2} maxLength={600} value={answers[index]}
              disabled={sending} required
              onChange={(event) => {
                const value = event.target.value;
                setAnswers((previous) => previous.map((answer, position) => position === index ? value : answer));
              }}
            />
          </li>
        ))}
      </ol>
      {error && <p className="message error" role="alert">{error}</p>}
      <div className="panel-actions">
        <button className="submit" disabled={sending || waiting || answers.some((answer) => !answer.trim())}>
          {sending ? "Sending answers…" : "Continue scan"}<span aria-hidden="true">→</span>
        </button>
      </div>
    </form>
  );
}

function ApproveForm({ pause, onReply }: { pause: Approval; onReply: SubmitReply }) {
  const { plan } = pause;
  const [titles, setTitles] = useState(() => plan.titles.join("\n"));
  const [days, setDays] = useState(String(plan.days));
  const [target, setTarget] = useState(String(plan.target));
  const firstInput = useRef<HTMLTextAreaElement>(null);
  const { sending, waiting, error, setError, send } = usePauseSubmission(onReply);

  useEffect(() => { firstInput.current?.focus(); }, []);

  function submit(event: FormEvent) {
    event.preventDefault();
    const editedTitles = titles.trim().split(/\r?\n/).map((title) => title.trim());
    const editedDays = Number(days);
    const editedTarget = Number(target);
    if (editedTitles.length > 3 || editedTitles.some((title) => !title || title.length > 120)
      || !Number.isInteger(editedDays) || editedDays < 1 || editedDays > 90
      || !Number.isInteger(editedTarget) || editedTarget < 1 || editedTarget > 240) {
      setError("Enter one to three nonblank titles, 1–90 days, and a target of 1–240.");
      return;
    }
    const edits: PlanEdits = {};
    if (JSON.stringify(editedTitles) !== JSON.stringify(plan.titles)) edits.titles = editedTitles;
    if (editedDays !== plan.days) edits.days = editedDays;
    if (editedTarget !== plan.target) edits.target = editedTarget;
    void send(Object.keys(edits).length ? { approved: true, edits } : { approved: true });
  }

  return (
    <form className="clarification-form" onSubmit={submit} aria-busy={sending}>
      <h1>Review the search plan</h1>
      <p>Review or adjust the search before job postings are fetched.</p>
      <dl className="mt-4 border-y border-[var(--line)] py-3 text-sm">
        <dt className="text-[var(--muted)]">Locked geography</dt>
        <dd className="font-semibold">{plan.location} · {plan.country === "us" ? "United States" : "India"}</dd>
      </dl>
      <div className="mt-4">
        <label htmlFor="plan-titles">Search titles</label>
        <textarea id="plan-titles" ref={firstInput} rows={3} value={titles} required
          disabled={sending} aria-describedby="plan-title-hint" onChange={(event) => setTitles(event.target.value)} />
        <p id="plan-title-hint" className="hint">Up to three titles, one per line. Keep the role terms from an original title.</p>
      </div>
      <div className="mt-4 grid grid-cols-1 gap-4 sm:grid-cols-2">
        <div>
          <label htmlFor="plan-days">Date window in days</label>
          <input id="plan-days" className="w-full rounded-sm border border-[#aebfb8] p-2" type="number"
            min={1} max={90} required value={days} disabled={sending} onChange={(event) => setDays(event.target.value)} />
        </div>
        <div>
          <label htmlFor="plan-target">Target unique postings</label>
          <input id="plan-target" className="w-full rounded-sm border border-[#aebfb8] p-2" type="number"
            min={1} max={240} required value={target} disabled={sending} onChange={(event) => setTarget(event.target.value)} />
        </div>
      </div>
      <p className="hint">If evidence is thin, search may broaden twice, up to 90 days, or try another approved title or page. Geography stays fixed.</p>
      {error && <p className="message error" role="alert">{error}</p>}
      <div className="panel-actions">
        <button className="submit" disabled={sending || waiting}>
          {sending ? "Approving…" : "Approve & search"} <span aria-hidden="true">→</span>
        </button>
      </div>
    </form>
  );
}

export default function RunPanel({ access, saved, onRestart, onExpired }: {
  access: RunAccess; saved: boolean; onRestart: () => void; onExpired: () => void;
}) {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [refresh, setRefresh] = useState(0);
  const [pollError, setPollError] = useState("");
  const { run_id, token } = access;
  const currentStatus = snapshot?.status;

  useEffect(() => {
    if (currentStatus && currentStatus !== "running") return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const next = await getRun({ run_id, token }, controller.signal);
        if (controller.signal.aborted) return;
        setPollError("");
        setSnapshot(next);
        if (next.status === "running") timer = setTimeout(poll, POLL_INTERVAL);
      } catch (cause) {
        if (controller.signal.aborted) return;
        if (cause instanceof ApiError && cause.status === 404) {
          onExpired();
          return;
        }
        setPollError(cause instanceof Error ? cause.message : "Could not read the run status.");
        if (!currentStatus || currentStatus === "running") {
          const wait = cause instanceof ApiError && cause.status === 429 ? cause.retryAfter * 1_000 : 0;
          timer = setTimeout(poll, Math.max(wait, POLL_INTERVAL));
        }
      }
    };
    timer = setTimeout(poll, currentStatus === "running" ? POLL_INTERVAL : 0);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [run_id, token, currentStatus, refresh, onExpired]);

  async function reply(pause: Pause, content: ResumeContent, signal: AbortSignal) {
    try {
      const next = await resumeRun(access, pause.pause_id, content, signal);
      if (!signal.aborted) setSnapshot(next);
    } catch (cause) {
      if (signal.aborted) return;
      if (cause instanceof ApiError && cause.status === 404) {
        onExpired();
        return;
      }
      if (cause instanceof ApiError && cause.status === 409) {
        try {
          const next = await getRun(access, signal);
          if (!signal.aborted) setSnapshot(next);
          if (!signal.aborted && next.pause?.pause_id === pause.pause_id) {
            throw new Error(pause.kind === "clarify" ? "The run still needs these answers. Try again." : "The plan still needs approval. Try again.");
          }
          return;
        } catch (refreshError) {
          if (signal.aborted) return;
          if (refreshError instanceof ApiError && refreshError.status === 404) {
            onExpired();
            return;
          }
          throw refreshError;
        }
      }
      throw cause;
    }
  }

  if ((snapshot?.status === "complete" || snapshot?.status === "partial") && snapshot.brief && snapshot.markdown !== undefined) {
    return <Report brief={snapshot.brief} markdown={snapshot.markdown} partial={snapshot.status === "partial"} onRestart={onRestart} />;
  }

  const pause = snapshot?.pause;
  const stopped = snapshot && !["running", "paused"].includes(snapshot.status);
  return (
    <section className="run-shell" aria-label="Market scan">
      {!saved && <p className="message accepted">Browser storage is unavailable. Keep this tab open.</p>}
      {snapshot?.status === "paused" && pause?.kind === "clarify" ? (
        <ClarifyForm key={pause.pause_id} pause={pause} onReply={(content, signal) => reply(pause, content, signal)} />
      ) : snapshot?.status === "paused" && pause?.kind === "approve" ? (
        <ApproveForm key={pause.pause_id} pause={pause} onReply={(content, signal) => reply(pause, content, signal)} />
      ) : stopped ? (
        <>
          <h1>Scan ended</h1>
          <p role="alert">{snapshot.error?.message ?? "The run ended without a brief. Try a more specific request."}</p>
          <div className="panel-actions"><button className="submit" type="button" onClick={onRestart}>Start a new scan</button></div>
        </>
      ) : (
        <>
          <h1>Market scan in progress</h1>
          <p role="status" className="run-stage">
            <span className="stage-dot" aria-hidden="true" />
            {snapshot ? (STAGES[snapshot.stage] ?? "Running the scan") : "Connecting to the run"}
          </p>
          {pollError && (
            <>
              <p role="alert" className="message error">{pollError}</p>
              {!snapshot && <div className="panel-actions"><button className="submit" type="button" onClick={() => setRefresh((value) => value + 1)}>Retry status</button></div>}
            </>
          )}
        </>
      )}
    </section>
  );
}
