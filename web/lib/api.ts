export const ACTIVE_RUN_KEY = "scout.active-run";
const ACTIVE_RUN_EVENT = "scout:active-run";
const DEMO_CODE_KEY = "scout.demo-code";
const DEMO_CODE_EVENT = "scout:demo-code";
const PROFILE_KEY = "scout.currency-profile";
const PROFILE_EVENT = "scout:currency-profile";

const STATUSES = ["running", "paused", "complete", "partial", "needs_input", "insufficient", "failed"] as const;
export type RunStatus = (typeof STATUSES)[number];

export type MarketRequest = { text: string; review?: boolean; target?: number; remember?: boolean };
export type RunAccess = { run_id: string; token: string };
export type StartedRun = RunAccess & { status: "running" };
export type Country = "us" | "in";
export type Confidence = "High" | "Medium" | "Low";
export type Plan = { titles: string[]; location: string; country: Country; days: number; target: number };
export type Scope = {
  role: string | null;
  location: string | null;
  country: Country | null;
  seniority: string | null;
  mode: "remote" | "onsite" | "hybrid" | null;
  currency: string | null;
};
export type Attempt = {
  query: Omit<Plan, "titles" | "target"> & { title: string; page: number };
  received: number;
  added: number;
  error: string | null;
};
export type Metric = { key: string; value: string | null; ids: string[]; denominator: number; confidence: Confidence };
export type Observation = {
  id: string;
  url: string | null;
  employer: string | null;
  age_days: number | null;
  annual_mid: string | null;
  pay_exclusion: string | null;
  skills: string[] | null;
  has_text: boolean;
};
export type Brief = {
  summary: string;
  insights: { text: string; metric_key: string; count: number; confidence: Confidence }[];
  recommendations: { title: string; annual_band: [string, string] | null; skills: string[]; caveat: string | null };
  outlook: { label: "Favourable" | "Competitive" | "Hard to fill"; reason: string };
  notes: {
    as_of: string; scope: Scope; qa: { question: string; answer: string }[]; plans: Plan[];
    attempts: Attempt[]; fetched: number; matched: number; analysed: number;
    warnings: string[]; assumptions: string[]; source_url: string;
  };
  stats: {
    matched: number; analysed: number; disclosure_count: number; comparable_count: number;
    currency: string; metrics: Metric[]; evidence: Observation[];
  };
};
export type Pause = { pause_id: string; kind: "clarify"; questions: string[] } | {
  pause_id: string; kind: "approve"; plan: Plan;
};
export type PlanEdits = Partial<Pick<Plan, "titles" | "days" | "target">>;
export type ResumeContent = { answers: string[] } | { approved: true; edits?: PlanEdits };

export type Snapshot = {
  run_id: string; status: RunStatus; stage: string; pause?: Pause;
  brief?: Brief; markdown?: string; error?: { code: string; message: string };
};

export class ApiError extends Error {
  constructor(readonly status: number, message: string, readonly retryAfter = 0) {
    super(message);
    this.name = "ApiError";
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

async function jsonRequest(path: string, init: RequestInit): Promise<unknown> {
  let response: Response;
  try {
    response = await fetch(path, { ...init, cache: "no-store" });
  } catch (cause) {
    if (init.signal?.aborted) throw cause;
    throw new ApiError(0, "Could not reach the run service. Check the connection and try again.");
  }
  const body: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = isRecord(body) && typeof body.detail === "string" ? body.detail : "The run service could not complete the request.";
    const retryAfter = Number(response.headers.get("Retry-After"));
    throw new ApiError(response.status, detail, Number.isFinite(retryAfter) && retryAfter > 0 ? retryAfter : 0);
  }
  return body;
}

export async function startRun(input: MarketRequest, demoCode: string, signal?: AbortSignal, profileToken?: string): Promise<StartedRun> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (demoCode) headers["X-Demo-Code"] = demoCode;
  if (input.remember && profileToken) headers["X-Profile-Token"] = profileToken;
  const body = await jsonRequest("/api/runs", { method: "POST", headers, body: JSON.stringify(input), signal });
  if (!isRecord(body) || typeof body.run_id !== "string" || !body.run_id
    || typeof body.token !== "string" || !body.token || body.status !== "running") {
    throw new ApiError(502, "The run service returned an unexpected response.");
  }
  return { run_id: body.run_id, token: body.token, status: body.status };
}

function parseSnapshot(body: unknown, runId: string): Snapshot {
  if (!isRecord(body) || body.run_id !== runId || typeof body.stage !== "string"
    || !STATUSES.some((status) => status === body.status)) {
    throw new ApiError(502, "The run service returned an unexpected status.");
  }
  if (body.status === "paused" && (!isRecord(body.pause) || typeof body.pause.pause_id !== "string"
    || (body.pause.kind === "clarify" && (!Array.isArray(body.pause.questions)
      || !body.pause.questions.length || !body.pause.questions.every((question: unknown) => typeof question === "string")))
    || (body.pause.kind === "approve" && !isRecord(body.pause.plan))
    || (body.pause.kind !== "clarify" && body.pause.kind !== "approve"))) {
    throw new ApiError(502, "The run service returned an invalid pause.");
  }
  if ((body.status === "complete" || body.status === "partial")
    && (!isRecord(body.brief) || typeof body.markdown !== "string")) {
    throw new ApiError(502, "The run finished without a downloadable brief.");
  }
  return body as Snapshot;
}

async function requestSnapshot(access: RunAccess, signal: AbortSignal, reply?: ResumeContent & { pause_id: string }) {
  const headers: Record<string, string> = { Authorization: `Bearer ${access.token}` };
  if (reply) headers["Content-Type"] = "application/json";
  const path = `/api/runs/${encodeURIComponent(access.run_id)}`;
  const body = await jsonRequest(reply ? `${path}/resume` : path, {
    method: reply ? "POST" : "GET", headers, body: reply ? JSON.stringify(reply) : undefined, signal,
  });
  return parseSnapshot(body, access.run_id);
}

export function getRun(access: RunAccess, signal: AbortSignal) {
  return requestSnapshot(access, signal);
}

export function resumeRun(access: RunAccess, pauseId: string, reply: ResumeContent, signal: AbortSignal) {
  return requestSnapshot(access, signal, { pause_id: pauseId, ...reply });
}

export function storedRun(): string | null {
  try { return sessionStorage.getItem(ACTIVE_RUN_KEY); } catch { return null; }
}

export function parseRunAccess(raw: string | null): RunAccess | null {
  if (!raw) return null;
  try {
    const data: unknown = JSON.parse(raw);
    if (isRecord(data) && typeof data.run_id === "string" && data.run_id
      && typeof data.token === "string" && data.token) {
      return { run_id: data.run_id, token: data.token };
    }
  } catch { /* An invalid storage entry is equivalent to no saved run. */ }
  return null;
}

export function subscribeRunAccess(notify: () => void) {
  window.addEventListener(ACTIVE_RUN_EVENT, notify);
  return () => window.removeEventListener(ACTIVE_RUN_EVENT, notify);
}

export function saveRunAccess({ run_id, token }: RunAccess): boolean {
  try {
    sessionStorage.setItem(ACTIVE_RUN_KEY, JSON.stringify({ run_id, token }));
    window.dispatchEvent(new Event(ACTIVE_RUN_EVENT));
    return true;
  } catch { return false; }
}

export function clearRunAccess() {
  try { sessionStorage.removeItem(ACTIVE_RUN_KEY); } catch { /* Storage is unavailable. */ }
  window.dispatchEvent(new Event(ACTIVE_RUN_EVENT));
}

export function storedDemoCode(): string | null {
  try { return sessionStorage.getItem(DEMO_CODE_KEY); } catch { return null; }
}

export function subscribeDemoCode(notify: () => void) {
  window.addEventListener(DEMO_CODE_EVENT, notify);
  return () => window.removeEventListener(DEMO_CODE_EVENT, notify);
}

export function saveDemoCode(code: string) {
  try {
    if (code) sessionStorage.setItem(DEMO_CODE_KEY, code);
    else sessionStorage.removeItem(DEMO_CODE_KEY);
    window.dispatchEvent(new Event(DEMO_CODE_EVENT));
  } catch { /* Storage is unavailable. */ }
}


export function storedProfile(): string | null {
  try {
    const token = localStorage.getItem(PROFILE_KEY);
    return token && /^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/.test(token)
      ? token : null;
  } catch { return null; }
}

export function subscribeProfile(notify: () => void) {
  window.addEventListener(PROFILE_EVENT, notify);
  window.addEventListener("storage", notify);
  return () => {
    window.removeEventListener(PROFILE_EVENT, notify);
    window.removeEventListener("storage", notify);
  };
}

export function profileForOptIn(): string {
  const existing = storedProfile();
  if (existing) return existing;
  try {
    const token = crypto.randomUUID();
    localStorage.setItem(PROFILE_KEY, token);
    window.dispatchEvent(new Event(PROFILE_EVENT));
    return token;
  } catch {
    throw new ApiError(0, "This browser could not save a currency profile. Turn off currency memory to continue.");
  }
}

export async function clearCurrencyPreference(token: string) {
  await jsonRequest("/api/preferences", {
    method: "DELETE", headers: { "X-Profile-Token": token },
  });
  if (storedProfile() === token) localStorage.removeItem(PROFILE_KEY);
  window.dispatchEvent(new Event(PROFILE_EVENT));
}
