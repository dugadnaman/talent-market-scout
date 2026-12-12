"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { ApiError, getRun, resumeRun, type Pause, type RunAccess, type Snapshot } from "../lib/api";
import Report from "./Report";

const POLL_INTERVAL = 1_500;
const STAGES: Record<string, string> = {
  intake: "Reading the hiring request",
  clarify: "Checking the clarified scope",
  plan: "Planning the search",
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

function ClarifyForm({ pause, onAnswer }: { pause: Clarification; onAnswer: (answers: string[], signal: AbortSignal) => Promise<void> }) {
  const [answers, setAnswers] = useState(() => pause.questions.map(() => ""));
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  const [waiting, setWaiting] = useState(false);
  const firstInput = useRef<HTMLTextAreaElement>(null);
  const request = useRef<AbortController | null>(null);
  const cooldown = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    firstInput.current?.focus();
    return () => {
      request.current?.abort();
      if (cooldown.current !== null) clearTimeout(cooldown.current);
    };
  }, []);

  async function submit(event: FormEvent) {
    event.preventDefault();
    const trimmed = answers.map((answer) => answer.trim());
    if (request.current || waiting || trimmed.some((answer) => !answer)) return;
    const controller = new AbortController();
    request.current = controller;
    setSending(true);
    setError("");
    try {
      await onAnswer(trimmed, controller.signal);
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
        setError(cause instanceof Error ? cause.message : "The answers could not be sent. Try again.");
      }
    } finally {
      if (!controller.signal.aborted) setSending(false);
      request.current = null;
    }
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
        if (currentStatus === "running") {
          const wait = cause instanceof ApiError && cause.status === 429 ? cause.retryAfter * 1_000 : 0;
          timer = setTimeout(poll, Math.max(wait, POLL_INTERVAL));
        }
      }
    };
    timer = setTimeout(poll, currentStatus === "running" ? POLL_INTERVAL : 0);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [run_id, token, currentStatus, refresh, onExpired]);

  async function answer(pause: Clarification, answers: string[], signal: AbortSignal) {
    try {
      const next = await resumeRun(access, pause.pause_id, answers, signal);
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
            throw new Error("The run still needs these answers. Try again.");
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
        <ClarifyForm key={pause.pause_id} pause={pause} onAnswer={(answers, signal) => answer(pause, answers, signal)} />
      ) : stopped ? (
        <>
          <h1>Scan ended</h1>
          <p role="alert">{snapshot.error?.message ?? "The run ended without a brief. Try a more specific request."}</p>
          <div className="panel-actions"><button className="submit" type="button" onClick={onRestart}>Start a new scan</button></div>
        </>
      ) : snapshot?.status === "paused" ? (
        <>
          <h1>Search plan awaiting approval</h1>
          <p>Plan approval controls are unavailable in this workspace.</p>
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
