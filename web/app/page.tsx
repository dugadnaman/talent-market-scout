"use client";

import { useRef, useState, type FormEvent } from "react";
import { ApiError, saveRunAccess, startRun, type StartedRun } from "../lib/api";

const EXAMPLES = ["Data Analyst, Chicago", "Engineer, Texas"];
const REQUEST_LIMIT = 600;

export default function Home() {
  const [request, setRequest] = useState("");
  const [demoCode, setDemoCode] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [run, setRun] = useState<StartedRun | null>(null);
  const [saved, setSaved] = useState(true);
  const inFlight = useRef(false);
  const input = useRef<HTMLTextAreaElement>(null);
  const text = request.trim();
  const length = Array.from(text).length;
  const locked = pending || run !== null;

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!length || length > REQUEST_LIMIT || run || inFlight.current) return;
    inFlight.current = true;
    setPending(true);
    setError("");
    try {
      const started = await startRun({ text }, demoCode);
      setSaved(saveRunAccess(started));
      setRun(started);
      setDemoCode("");
    } catch (cause) {
      setError(cause instanceof ApiError ? cause.message : "The run could not be started. Try again.");
    } finally {
      inFlight.current = false;
      setPending(false);
    }
  }

  function fillExample(example: string) {
    setRequest(example);
    setError("");
    input.current?.focus();
  }

  return (
    <div className="workspace">
      <header className="masthead">
        <div className="masthead-inner">
          <div className="brand">
            <span className="brand-mark" aria-hidden="true"><i /><i /><i /></span>
            Talent Market Scout
          </div>
          <span className="masthead-label">Recruiting research</span>
        </div>
      </header>

      <main className="main-content" id="main-content">
        <div className="intro">
          <h1>Scan a hiring market<span>.</span></h1>
          <p>Compare hiring demand, advertised pay, and skills from current job postings.</p>
        </div>

        <form className="request-form" onSubmit={submit} aria-busy={pending}>
          <div className="field-heading">
            <label htmlFor="market-request">Hiring request</label>
            <span id="request-count" className="counter">{length} / {REQUEST_LIMIT}</span>
          </div>
          <textarea
            id="market-request"
            ref={input}
            value={request}
            disabled={locked}
            maxLength={REQUEST_LIMIT}
            aria-describedby="request-hint request-count"
            placeholder="e.g. Senior Data Analyst in Bangalore, India"
            onChange={(event) => setRequest(event.target.value)}
          />
          <p id="request-hint" className="hint">Include the role and location. Add seniority or work mode if it matters.</p>

          <div className="examples" aria-label="Example requests">
            <span>Try an example</span>
            {EXAMPLES.map((example) => (
              <button key={example} type="button" disabled={locked} onClick={() => fillExample(example)}>
                {example}<span aria-hidden="true">↗</span>
              </button>
            ))}
          </div>

          <div className="form-actions">
            <details className="access">
              <summary>Demo access</summary>
              <label className="sr-only" htmlFor="demo-code">Demo code</label>
              <input
                id="demo-code"
                type="password"
                autoComplete="off"
                placeholder="Demo code, if required"
                value={demoCode}
                disabled={locked}
                onChange={(event) => setDemoCode(event.target.value)}
              />
            </details>
            <button className="submit" type="submit" disabled={!length || length > REQUEST_LIMIT || locked}>
              {pending ? "Starting…" : run ? "Scan started" : "Analyse market"}
              <span aria-hidden="true">{pending ? "·" : "→"}</span>
            </button>
          </div>

          {error && <p className="message error" role="alert">{error}</p>}
          {run && (
            <div className="message accepted" role="status">
              <strong>Run status</strong>
              <span>{run.status === "running" ? "Running" : run.status}</span>
              {!saved && <p>Browser storage is unavailable. Keep this tab open.</p>}
            </div>
          )}
        </form>

        <div className="workspace-meta">
          <span>Markets <strong>United States &amp; India</strong></span>
          <span>Source <strong>Adzuna</strong></span>
        </div>
      </main>
    </div>
  );
}
