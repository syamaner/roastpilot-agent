/**
 * Typed REST client for the agent API (src/roastpilot_agent/api.py).
 *
 * One backend authority: the SPA renders only from these routes, the SSE
 * stream, and snapshots — it never calls MCP. Every method maps 1:1 to a route
 * in `api.py` and returns the typed model from `./types`.
 */

import type {
  AppConfigSnapshot,
  BeanProfile,
  BeanProfileDeleteResult,
  BeanProfileDraftResponse,
  BeanProfileInput,
  BeanProfileList,
  CatalogueRecommendationList,
  CatalogueRecommendationRequest,
  ChargeWeightRequest,
  ClearStaleSessionRequest,
  ClearStaleSessionResult,
  ClosureOnlyClearanceResult,
  DevicesSnapshot,
  EndRecoveredRunResult,
  FaultControlsActionRequest,
  FaultControlsActionResult,
  HealthResponse,
  HumanHistoryRefusal,
  HardwareClearAcknowledgementRequest,
  HardwareClearAcknowledgementResult,
  InitializeSafetyRecordResult,
  OperatorActionRequest,
  OperatorActionResult,
  OperatorRatingRequest,
  RoastDetail,
  RoastHistory,
  RoastedWeightRequest,
  StartRoastRequest,
  RoastTimeline,
  RestartClearanceResult,
  StrandedFaultRetirementResult,
  TastingEntryRequest,
  TastingList,
  TelemetrySeries,
} from "./types";
import { parseCatalogueRecommendationList } from "./types";
import { parseStrandedFaultRetirementResult } from "./faultControls";
import { readHumanHistoryDurability } from "./humanProtection";

/** API base. Empty string in the browser: requests are same-origin and Vite
 *  proxies `/api` to the agent in dev. Overridable for tests/SSR. */
export const API_BASE = "";

/** Health gates cannot wait forever on a hung browser fetch. */
const HEALTH_REQUEST_TIMEOUT_MS = 5_000;

/** A failed API response, carrying the HTTP status and the server's detail. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly detail: string,
    readonly code?: string,
  ) {
    super(`API ${status}: ${detail}`);
    this.name = "ApiError";
  }
}

/** A verified history refusal for the requested roast detail only. */
export class RoastHistoryRefusalError extends ApiError {
  constructor(
    detail: string,
    code: string | undefined,
    readonly runId: string,
    readonly historyDurability: HumanHistoryRefusal,
  ) {
    super(503, detail, code);
  }
}

async function request<T>(path: string, init?: RequestInit, roastDetailRunId?: string): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", ...init?.headers },
  });
  if (!response.ok) {
    throw await readError(response, roastDetailRunId);
  }
  // 204/empty bodies never occur on these routes, but guard anyway.
  const text = await response.text();
  return (text ? JSON.parse(text) : undefined) as T;
}

/** Bound the safety-gating health read so stale success cannot persist indefinitely. */
async function healthRequest(): Promise<HealthResponse> {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), HEALTH_REQUEST_TIMEOUT_MS);
  try {
    return await request<HealthResponse>("/api/health", { signal: controller.signal });
  } catch (error) {
    if (controller.signal.aborted) {
      throw new Error("Health request timed out.");
    }
    throw error;
  } finally {
    clearTimeout(timeout);
  }
}

async function readError(response: Response, roastDetailRunId?: string): Promise<ApiError> {
  const code = response.headers.get("X-RoastPilot-Conflict-Code") ?? undefined;
  try {
    const body = (await response.json()) as {
      detail?: unknown;
      run_id?: unknown;
      human_history_durability?: unknown;
    };
    const detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail ?? body);
    if (
      response.status === 503 && roastDetailRunId !== undefined &&
      (!Object.hasOwn(body, "run_id") || body.run_id === roastDetailRunId)
    ) {
      const durability = readHumanHistoryDurability(body.human_history_durability);
      if (durability === "unknown" || durability === "unavailable") {
        return new RoastHistoryRefusalError(detail, code, roastDetailRunId, durability);
      }
    }
    return new ApiError(response.status, detail, code);
  } catch {
    return new ApiError(response.status, response.statusText, code);
  }
}

export const api = {
  /** `GET /api/health`. */
  health: () => healthRequest(),

  /** `POST /api/roasts` — start a roast (409 if one is active). */
  startRoast: (requestBody: StartRoastRequest) =>
    request<RoastDetail>("/api/roasts", {
      method: "POST",
      body: JSON.stringify(requestBody),
    }),

  /** `GET /api/roasts` — history list, newest first. */
  history: () => request<RoastHistory>("/api/roasts"),

  /** `GET /api/roasts/{id}` — run detail (the SSE hydrate snapshot). */
  roast: (runId: string) => {
    // Only a single literal path segment can bind refusal evidence to this read.
    const exactRunSegment =
      runId.length > 0 && runId !== "." && runId !== ".." && !/[^A-Za-z0-9._~-]/.test(runId);
    return request<RoastDetail>(`/api/roasts/${runId}`, undefined, exactRunSegment ? runId : undefined);
  },

  /** `GET /api/roasts/{id}/telemetry` — downsampled snapshot series. */
  telemetry: (runId: string, downsample = 1) =>
    request<TelemetrySeries>(
      `/api/roasts/${runId}/telemetry?downsample=${downsample}`,
    ),

  /** `GET /api/roasts/{id}/timeline` — the decision trace. */
  timeline: (runId: string) =>
    request<RoastTimeline>(`/api/roasts/${runId}/timeline`),

  /** `POST /api/roasts/{id}/rating` — operator self-rating. */
  rate: (runId: string, rating: OperatorRatingRequest) =>
    request<RoastDetail>(`/api/roasts/${runId}/rating`, {
      method: "POST",
      body: JSON.stringify(rating),
    }),

  /** `POST /api/roasts/{id}/roasted-weight` — operator roasted-out weight (#388). */
  setRoastedWeight: (runId: string, body: RoastedWeightRequest) =>
    request<RoastDetail>(`/api/roasts/${runId}/roasted-weight`, {
      method: "POST",
      body: JSON.stringify(body),
    }),

  /** `POST /api/roasts/{id}/charge-weight` — operator charge-weight correction (#520). */
  setChargeWeight: (runId: string, body: ChargeWeightRequest) =>
    request<RoastDetail>(`/api/roasts/${runId}/charge-weight`, {
      method: "POST",
      body: JSON.stringify(body),
    }),

  /** `POST /api/roasts/{id}/discard` — soft-exclude a bad-data roast (#582).
   *  Reversible (see `restoreRoast`); 404 unknown run, 409 in-progress. */
  discardRoast: (runId: string) =>
    request<RoastDetail>(`/api/roasts/${runId}/discard`, { method: "POST" }),

  /** `POST /api/roasts/{id}/restore` — reverse a discard (#582). */
  restoreRoast: (runId: string) =>
    request<RoastDetail>(`/api/roasts/${runId}/restore`, { method: "POST" }),

  /** `POST /api/roasts/{id}/clear-stale-session` — finalise a stranded STALE
   *  run (#525). A pure store write: issues no MCP command, never touches
   *  heat/fan/cooling. 404 unknown run; 409 if it's the process's own
   *  tracked active/recovering run, already finalized, or shows recent
   *  telemetry (actively driven by some process). */
  clearStaleSession: (runId: string, body: ClearStaleSessionRequest) =>
    request<ClearStaleSessionResult>(`/api/roasts/${runId}/clear-stale-session`, {
      method: "POST",
      body: JSON.stringify(body),
    }),

  /** `POST /api/mcp/acknowledge-hardware-clear` — consume one exact
   * process-local teardown incident after explicit physical verification.
   * This never issues an MCP tool call or resumes heat/fan/cooling. */
  acknowledgeHardwareClear: (body: HardwareClearAcknowledgementRequest) =>
    request<HardwareClearAcknowledgementResult>(
      "/api/mcp/acknowledge-hardware-clear",
      {
        method: "POST",
        body: JSON.stringify(body),
      },
    ),

  /**
   * `POST /api/restart-clearance` — records one explicit physical
   * confirmation for this fresh Agent process. It never actuates hardware.
   */
  acknowledgeRestartClearance: () =>
    request<RestartClearanceResult>("/api/restart-clearance", {
      method: "POST",
      body: JSON.stringify({ physical_confirmation: true }),
    }),

  /**
   * `POST /api/restart-clearance/closure-only` — records an explicit physical
   * confirmation for the server's separately projected D216 End authority.
   * It never actuates hardware or grants Start authority.
   */
  requestClosureOnlyClearance: () =>
    request<ClosureOnlyClearanceResult>("/api/restart-clearance/closure-only", {
      method: "POST",
      body: JSON.stringify({ physical_confirmation: true }),
    }),

  /**
   * `POST /api/roasts/{id}/end-recovered-run` — invokes only the dedicated,
   * server-authorised D216 recovered-run closure path.
   */
  endRecoveredRun: (runId: string) =>
    request<EndRecoveredRunResult>(`/api/roasts/${runId}/end-recovered-run`, {
      method: "POST",
    }),

  /**
   * `POST /api/restart-clearance/initialize-safety-record` — records one
   * D220 physical confirmation for the server-projected missing-record path.
   * It neither actuates hardware nor grants Start authority.
   */
  initializeSafetyRecord: () =>
    request<InitializeSafetyRecordResult>("/api/restart-clearance/initialize-safety-record", {
      method: "POST",
      body: JSON.stringify({ physical_confirmation: true }),
    }),

  /** Retire only the server-projected stranded-fault bookkeeping record. */
  retireStrandedFault: () =>
    request<unknown>("/api/restart-clearance/retire-stranded-fault", {
      method: "POST",
      body: JSON.stringify({
        stranded_fault_confirmation:
          "roaster_stopped_empty_heat_fan_cooling_off_physical_stop_ready",
      }),
    }).then(parseStrandedFaultRetirementResult) as Promise<StrandedFaultRetirementResult>,

  /** `GET /api/roasts/{id}/tastings` — the run's tasting entries (#522, D91). */
  tastings: (runId: string) => request<TastingList>(`/api/roasts/${runId}/tastings`),

  /** `POST /api/roasts/{id}/tastings` — record a tasting entry (#522, D91).
   *  Always appends a NEW entry (a revisit tasting is never an overwrite);
   *  returns the full updated list. */
  addTasting: (runId: string, body: TastingEntryRequest) =>
    request<TastingList>(`/api/roasts/${runId}/tastings`, {
      method: "POST",
      body: JSON.stringify(body),
    }),

  /** `POST /api/roasts/{id}/operator-actions` — queue an operator action. */
  operatorAction: (runId: string, action: OperatorActionRequest) =>
    request<OperatorActionResult>(`/api/roasts/${runId}/operator-actions`, {
      method: "POST",
      body: JSON.stringify(action),
    }),

  /**
   * `POST /api/fault-controls/actions` — act on the server-resolved current
   * fault lease. D212 binds its explicit confirmation to the displayed lease
   * generation; the SPA supplies no run, session, or device identifier.
   */
  faultControlsAction: (action: FaultControlsActionRequest) => {
    if (
      action.action === "stop_cooling_and_acknowledge" &&
      (!Number.isSafeInteger(action.expected_generation) || action.expected_generation <= 0)
    ) {
      return Promise.reject(
        new Error("D212 requires a positive server fault-control lease generation."),
      );
    }
    return request<FaultControlsActionResult>("/api/fault-controls/actions", {
      method: "POST",
      body: JSON.stringify(action),
    });
  },

  /** Download URL for an export artifact (jsonl/csv/summary). */
  logArtifactUrl: (runId: string, artifact: "jsonl" | "csv" | "summary") =>
    `${API_BASE}/api/roasts/${runId}/log/${artifact}`,

  /** SSE stream URL for a run (consumed by the EventSource hook). */
  eventsUrl: (runId: string, lastEventId?: number | null) =>
    // `last_event_id` query param mirrors the SSE `Last-Event-ID` header for the
    // hook's EXPLICIT reconnect (#339): a freshly-constructed EventSource sends no
    // header, so on our own backoff path we carry the last applied id here and the
    // server replays the buffered gap. Native EventSource auto-reconnect still
    // uses the header; the server honors either.
    typeof lastEventId === "number"
      ? `${API_BASE}/api/roasts/${runId}/events?last_event_id=${lastEventId}`
      : `${API_BASE}/api/roasts/${runId}/events`,

  // --- Bean-profile library (#303, D45) — the Start-Roast dropdown's CRUD. ---

  /** `GET /api/bean-profiles` — the saved bean-profile library, name-ordered. */
  beanProfiles: () => request<BeanProfileList>("/api/bean-profiles"),

  /** `POST /api/bean-profiles` — create a saved profile (201; 422 invalid). */
  createBeanProfile: (input: BeanProfileInput, draftAttemptId?: string) =>
    request<BeanProfile>("/api/bean-profiles", {
      method: "POST",
      body: JSON.stringify(input),
      headers:
        draftAttemptId === undefined
          ? undefined
          : { "X-RoastPilot-Draft-Attempt-Id": draftAttemptId },
    }),

  /** `PUT /api/bean-profiles/{id}` — edit a saved profile (200; 404/422). Edits
   *  affect future roasts only — the backend never mutates a past roast's frozen
   *  snapshot. */
  updateBeanProfile: (id: string, input: BeanProfileInput) =>
    request<BeanProfile>(`/api/bean-profiles/${id}`, {
      method: "PUT",
      body: JSON.stringify(input),
    }),

  /** `DELETE /api/bean-profiles/{id}` — archive (soft-delete) a profile (200; 404). */
  deleteBeanProfile: (id: string) =>
    request<BeanProfileDeleteResult>(`/api/bean-profiles/${id}`, {
      method: "DELETE",
    }),

  /** `POST /api/beans/draft-from-url` — draft a bean profile from a vendor
   *  product page (#573 phase 1, #637). Creates no saved profile; a sanitized
   *  baseline supports bounded correction correlation until claim/cleanup.
   *  Saving stays the operator's explicit `createBeanProfile` action. 422: bad/unreachable
   *  URL, or the page yielded too little identity to draft from. 503: the
   *  extraction provider/transport failed — the page itself may be fine,
   *  retry. 409: a roast is active. 429: too many concurrent draft requests
   *  in flight, try again shortly. An optional `signal` lets a caller abort
   *  the fetch — currently UNUSED by any caller (#654 verdict round): the
   *  modal's own invalidation deliberately does NOT abort, since the backend
   *  has no disconnect check on this route and `AbortController.abort()`
   *  settles the fetch's promise immediately on the client regardless — a
   *  caller that aborted and then released its own in-flight guard on that
   *  abort-triggered settle would risk firing a fresh request into the
   *  backend's still-occupied one-at-a-time admission slot. Left threaded
   *  through as an available capability for a future caller with a genuine
   *  cancel need, not a signal this route's current caller relies on. */
  draftBeanFromUrl: (url: string, signal?: AbortSignal) =>
    request<BeanProfileDraftResponse>("/api/beans/draft-from-url", {
      method: "POST",
      body: JSON.stringify({ url }),
      signal,
    }),

  /** `POST /api/beans/recommend-from-catalogue` — fetch-fresh, read-only
   *  catalogue recommendations. The response is runtime-validated because
   *  names, explanations, and server-owned product URLs cross an untrusted
   *  vendor-content boundary. */
  recommendBeansFromCatalogue: async (
    url: string,
    signal?: AbortSignal,
  ): Promise<CatalogueRecommendationList> =>
    parseCatalogueRecommendationList(
      await request<unknown>("/api/beans/recommend-from-catalogue", {
        method: "POST",
        body: JSON.stringify({ url } satisfies CatalogueRecommendationRequest),
        signal,
      }),
    ),

  // --- Config (#419, D78) ---

  /** `GET /api/config` — full config snapshot with per-field metadata. */
  config: () => request<AppConfigSnapshot>("/api/config"),

  /**
   * `PUT /api/config` — partial update (controller + advisor only; safety is
   * read-only). The body is a partial nested object matching `AppConfigEdit`
   * on the server. Returns the updated `AppConfigSnapshot`.
   */
  saveConfig: (edit: Record<string, unknown>) =>
    request<AppConfigSnapshot>("/api/config", {
      method: "PUT",
      body: JSON.stringify(edit),
    }),

  /** `GET /api/config/devices` — enumerate connected serial + audio devices. */
  devices: () => request<DevicesSnapshot>("/api/config/devices"),
};
