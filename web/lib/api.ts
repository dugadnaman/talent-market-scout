export const ACTIVE_RUN_KEY = "scout.active-run";

export type RunStatus =
  | "running" | "paused" | "complete" | "partial" | "needs_input" | "insufficient" | "failed";

export type MarketRequest = {
  text: string;
  review?: boolean;
  target?: number;
  remember?: boolean;
};

export type RunAccess = { run_id: string; token: string };
export type StartedRun = RunAccess & { status: "running" };

export class ApiError extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
    this.name = "ApiError";
  }
}

export async function startRun(input: MarketRequest, demoCode: string): Promise<StartedRun> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (demoCode) headers["X-Demo-Code"] = demoCode;

  let response: Response;
  try {
    response = await fetch("/api/runs", { method: "POST", headers, body: JSON.stringify(input) });
  } catch {
    throw new ApiError(0, "Could not reach the run service. Check the connection and try again.");
  }

  const body: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = typeof body === "object" && body !== null && "detail" in body && typeof body.detail === "string"
      ? body.detail
      : "The request could not be started. Try again shortly.";
    throw new ApiError(response.status, detail);
  }

  if (typeof body !== "object" || body === null
    || !("run_id" in body) || typeof body.run_id !== "string" || !body.run_id
    || !("token" in body) || typeof body.token !== "string" || !body.token
    || !("status" in body) || body.status !== "running") {
    throw new ApiError(response.status, "The run service returned an unexpected response.");
  }
  return { run_id: body.run_id, token: body.token, status: body.status };
}

export function saveRunAccess({ run_id, token }: RunAccess): boolean {
  try {
    sessionStorage.setItem(ACTIVE_RUN_KEY, JSON.stringify({ run_id, token }));
    return true;
  } catch {
    return false;
  }
}
