"use client";

import { useCallback, useEffect, useRef, useState, useSyncExternalStore, type FormEvent } from "react";
import RunPanel from "../components/RunPanel";
import {
  ApiError, clearCurrencyPreference, clearRunAccess, parseRunAccess, profileForOptIn,
  saveRunAccess, startRun, storedProfile, storedRun, subscribeProfile, subscribeRunAccess,
  type RunAccess,
} from "../lib/api";

const EXAMPLES = ["Data Analyst, Chicago", "Engineer, Texas", "AI Engineer, Bangalore"];
const SENIORITIES = ["Any", "Junior", "Mid", "Senior"] as const;
const WORK_MODES = ["Any", "Remote", "Hybrid", "On-site"] as const;
const REQUEST_LIMIT = 600;
const EMPTY_STORAGE = () => null;

export default function Home() {
  const [request, setRequest] = useState("");
  const [seniority, setSeniority] = useState<(typeof SENIORITIES)[number]>("Any");
  const [workMode, setWorkMode] = useState<(typeof WORK_MODES)[number]>("Any");
  const [review, setReview] = useState(false);
  const [remember, setRemember] = useState(false);
  const [clearing, setClearing] = useState(false);
  const [preferenceMessage, setPreferenceMessage] = useState("");
  const profile = useSyncExternalStore(subscribeProfile, storedProfile, EMPTY_STORAGE);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [memoryRun, setMemoryRun] = useState<RunAccess | null>(null);
  const [saved, setSaved] = useState(true);
  const [cooling, setCooling] = useState(false);
  const [dismissed, setDismissed] = useState<string | null>(null);
  const startRequest = useRef<AbortController | null>(null);
  const startCooldown = useRef<ReturnType<typeof setTimeout> | null>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const stored = useSyncExternalStore(subscribeRunAccess, storedRun, EMPTY_STORAGE);
  const savedRun = parseRunAccess(stored);
  const access = memoryRun ?? (savedRun?.run_id === dismissed ? null : savedRun);
  const text = request.trim();
  const length = Array.from(text).length;
  const locked = pending || clearing;

  useEffect(() => () => {
    startRequest.current?.abort();
    if (startCooldown.current !== null) clearTimeout(startCooldown.current);
  }, []);

  const resetRun = useCallback((message: string) => {
    setDismissed(access?.run_id ?? null);
    clearRunAccess();
    setMemoryRun(null);
    setSaved(true);
    setError(message);
    setPreferenceMessage("");
  }, [access?.run_id]);

  const onExpired = useCallback(() => resetRun("This run has expired. Start a new scan."), [resetRun]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!length || length > REQUEST_LIMIT || access || cooling || clearing || startRequest.current) return;
    const controller = new AbortController();
    startRequest.current = controller;
    setPending(true);
    setError("");
    try {
      const extras = [
        seniority !== "Any" && !new RegExp(`\\b${seniority}\\b`, "i").test(text) ? seniority : "",
        workMode !== "Any" && !new RegExp(`\\b${workMode.replace("-", "[ -]?")}\\b`, "i").test(text)
          ? workMode.toLowerCase()
          : "",
      ].filter(Boolean);
      const suffix = extras.length ? ` (${extras.join(", ")})` : "";
      const submittedText = Array.from(`${text}${suffix}`).length <= REQUEST_LIMIT ? `${text}${suffix}` : text;
      const profileToken = remember ? profileForOptIn() : undefined;
      const started = await startRun({ text: submittedText, review, remember }, controller.signal, profileToken);
      if (controller.signal.aborted) return;
      setMemoryRun(started);
      setSaved(saveRunAccess(started));
    } catch (cause) {
      if (controller.signal.aborted) return;
      if (cause instanceof ApiError && cause.status === 429) {
        const seconds = cause.retryAfter || 2;
        setCooling(true);
        setError(`${cause.message} Retry in ${seconds} second${seconds === 1 ? "" : "s"}.`);
        startCooldown.current = setTimeout(() => {
          setCooling(false);
          setError("");
        }, seconds * 1_000);
      } else {
        setError(cause instanceof ApiError ? cause.message : "The run could not be started. Try again.");
      }
    } finally {
      startRequest.current = null;
      if (!controller.signal.aborted) setPending(false);
    }
  }

  async function clearPreference() {
    if (!profile || locked) return;
    setClearing(true);
    setError("");
    setPreferenceMessage("");
    try {
      await clearCurrencyPreference(profile);
      setRemember(false);
      setPreferenceMessage("Saved currency cleared.");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not clear the saved currency.");
    } finally {
      setClearing(false);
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
        {access ? (
          <RunPanel key={access.run_id} access={access} saved={saved}
            onRestart={() => resetRun("")} onExpired={onExpired} />
        ) : (
          <>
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
                onKeyDown={(event) => {
                  if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
                    event.preventDefault();
                    event.currentTarget.form?.requestSubmit();
                  }
                }}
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

              <div className="filters">
                <div className="filter-group" role="group" aria-label="Seniority (optional)">
                  <span>Seniority</span>
                  <div className="filter-pills">
                    {SENIORITIES.map((option) => (
                      <button
                        key={option}
                        type="button"
                        disabled={locked}
                        aria-pressed={seniority === option}
                        className={seniority === option ? "active" : undefined}
                        onClick={() => setSeniority(option)}
                      >
                        {option}
                      </button>
                    ))}
                  </div>
                </div>
                <div className="filter-group" role="group" aria-label="Work mode (optional)">
                  <span>Work mode</span>
                  <div className="filter-pills">
                    {WORK_MODES.map((option) => (
                      <button
                        key={option}
                        type="button"
                        disabled={locked}
                        aria-pressed={workMode === option}
                        className={workMode === option ? "active" : undefined}
                        onClick={() => setWorkMode(option)}
                      >
                        {option}
                      </button>
                    ))}
                  </div>
                </div>
              </div>

              <label className="mt-4 flex w-fit items-center gap-2 text-sm font-medium">
                <input className="size-4 accent-[var(--teal)]" type="checkbox" checked={review}
                  disabled={locked} onChange={(event) => setReview(event.target.checked)} />
                Review search plan before fetching
              </label>

              <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-2">
                <label className="flex w-fit items-center gap-2 text-sm font-medium">
                  <input className="size-4 accent-[var(--teal)]" type="checkbox" checked={remember}
                    disabled={locked} onChange={(event) => setRemember(event.target.checked)}
                    aria-describedby="remember-hint" />
                  Remember currency for future scans
                </label>
                {profile && <button className="quiet-button" type="button" disabled={locked} onClick={clearPreference}>
                  {clearing ? "Clearing…" : "Clear saved currency"}
                </button>}
              </div>
              <p id="remember-hint" className="hint">Opt in to reuse the last currency you specified in a completed scan. Server restarts clear it.</p>
              {preferenceMessage && <p className="message accepted" role="status">{preferenceMessage}</p>}

              <div className="form-actions">
                <button className="submit" type="submit" disabled={!length || length > REQUEST_LIMIT || locked || cooling}>
                  {pending ? "Starting…" : "Analyse market"}
                  <span aria-hidden="true">{pending ? "·" : "→"}</span>
                </button>
              </div>

              {error && <p className="message error" role="alert">{error}</p>}
            </form>

            <div className="workspace-meta">
              <span>Markets <strong>United States &amp; India</strong></span>
              <span>Source <strong>Adzuna</strong></span>
            </div>
          </>
        )}
      </main>
    </div>
  );
}
