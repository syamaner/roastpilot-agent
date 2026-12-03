/**
 * TanStack Query hooks for the REST surface (api.py).
 *
 * Snapshots and post-roast reads — live telemetry/phase flow over SSE
 * (`useRoastStream`), never polling, for every hook here EXCEPT `useRoast`
 * (#533 Codex follow-up): it self-polls at a slow 5s cadence, but ONLY while
 * the fetched run is still live, specifically so a passive REST snapshot
 * consumer (DetailView) has a freshness path for its own gate logic without
 * needing an SSE subscription of its own. Pages consume these read-only.
 */

import { useRef } from "react";
import {
  skipToken,
  useMutation,
  useQuery,
  useQueryClient,
  type UseQueryResult,
} from "@tanstack/react-query";

import { hasHumanProtection, readHumanProtection } from "@/lib/humanProtection";
import { api } from "@/lib/api";
import type {
  BeanProfileInput,
  RoastDetail,
  TastingEntryRequest,
} from "@/lib/types";

export const roastKeys = {
  health: ["health"] as const,
  history: ["roasts"] as const,
  detail: (runId: string) => ["roasts", runId] as const,
  timeline: (runId: string) => ["roasts", runId, "timeline"] as const,
  telemetry: (runId: string, downsample: number) =>
    ["roasts", runId, "telemetry", downsample] as const,
  tastings: (runId: string) => ["roasts", runId, "tastings"] as const,
};

/** Query keys for the config surface (#419, D78). */
export const configKeys = {
  snapshot: ["config"] as const,
  devices: ["config", "devices"] as const,
};

/** Query keys for the bean-profile library (#303). */
export const beanProfileKeys = {
  all: ["bean-profiles"] as const,
};

export function useHealth() {
  return useQuery({ queryKey: roastKeys.health, queryFn: api.health });
}

/**
 * Shared "genuinely fresh since THIS hook instance mounted" derivation for any
 * TanStack Query result whose caller GATES a render decision on it (never
 * shows a form / never asserts an authoritative absence from a CACHED value
 * that might be up to `staleTime` stale). Factored out of `useFreshHealthGate`
 * once `useFreshHistoryGate` needed the identical pattern (#523 Codex
 * follow-up on #532) — see that hook's doc for the full empirically-verified
 * rationale of why `refetchOnMount: "always"` alone is insufficient and why
 * the snapshot must be taken once, not re-read every render.
 *
 * The initial `dataUpdatedAt` seen on mount (possibly `0` with no cache
 * entry, or a past timestamp if cached) is snapshotted once and never
 * reused; `isFresh` flips true the moment the live `dataUpdatedAt` advances
 * past that snapshot (confirmed empirically: `dataUpdatedAt` advances on
 * every settled fetch, even one that resolves with byte-identical data) OR
 * the query settles into an error state. Callers must pass a query created
 * with `refetchOnMount: "always"` — this helper does not create the query
 * itself, since each caller's `queryKey`/`queryFn` differ.
 */
function useFreshGate<T>(
  query: UseQueryResult<T>,
): UseQueryResult<T> & { isFresh: boolean } {
  const initialUpdatedAtRef = useRef<number | null>(null);
  if (initialUpdatedAtRef.current === null) {
    initialUpdatedAtRef.current = query.dataUpdatedAt;
  }
  const isFresh =
    query.dataUpdatedAt > initialUpdatedAtRef.current || query.isError;
  return { ...query, isFresh };
}

/**
 * Health, but for the two views that GATE a start form on active-run status
 * (`/live`'s `LiveStartView` and `/start`'s `StartRoastView` — #513 Codex
 * follow-up). `useHealth()`'s shared `staleTime: 30_000` is correct for
 * every OTHER consumer (the header/nav render stale-then-update, which is
 * fine — they don't gate a form on it) but wrong here: within that window a
 * remount renders a CACHED `active_run_id` with `isSuccess: true` and never
 * even issues a network request (confirmed empirically — TanStack Query
 * does not refetch on mount while data is still fresh by its own
 * accounting), so a start form could render from up-to-30s-stale data. A
 * second roastpilot process (or another tab) could have started a run in
 * that window; the 409 the real start attempt would hit bounds the damage
 * but does not prevent the same #513 flash-then-strand risk this whole
 * story exists to close.
 *
 * `refetchOnMount: "always"` alone is NOT enough either: it does force a
 * fresh network call (confirmed empirically), but `isSuccess` and the
 * cached (stale) `data` stay true/present for the ENTIRE in-flight window —
 * a naive `!isSuccess` hold would still let the bare form render from stale
 * data while the fresh fetch is still in the air. Gating views hold their
 * loading state while `!isFresh`.
 */
export function useFreshHealthGate() {
  const query = useQuery({
    queryKey: roastKeys.health,
    queryFn: api.health,
    refetchOnMount: "always",
    // D212/D213: a terminal lease can open after this surface receives a
    // closed/cleared snapshot (another browser's e-stop or a controller fault).
    // Keep the mounted gate on a bounded server-health refresh so Start does
    // not stay stale and hide that server-enumerated terminal-control path.
    // This is a read-only projection, never a physical-state proof.
    refetchInterval: 3_000,
    refetchOnWindowFocus: true,
    refetchOnReconnect: true,
  });
  return useFreshGate(query);
}

export function useHistory() {
  return useQuery({ queryKey: roastKeys.history, queryFn: api.history });
}

/**
 * History, but for `/live`'s idle state (#523 Codex follow-up on #532):
 * `useHistory()`'s shared `staleTime: 30_000` is correct for `/roasts` (the
 * history page renders stale-then-update, which is fine there) but wrong
 * here — `/live` now treats history as an AUTHORITATIVE source (the
 * persistent last-completed-run fallback), so the same #513-class hazard
 * `useFreshHealthGate` closes for health applies: a remount within the
 * staleTime window could render a CACHED (possibly EMPTY) history list with
 * `isSuccess: true` and no network request at all, rendering
 * `LiveNoRoastsView` — a false "this roaster has never completed a roast"
 * claim — or an OLD summary, when a genuinely fresh read would show the
 * true latest completed run. Same `useFreshGate` derivation as health;
 * `/live` holds its loading state while `!history.isFresh` (unless a
 * session-sticky id is already known, which doesn't depend on history at all).
 */
export function useFreshHistoryGate() {
  const query = useQuery({
    queryKey: roastKeys.history,
    queryFn: api.history,
    refetchOnMount: "always",
  });
  return useFreshGate(query);
}

// `skipToken` as the queryFn disables the query when there is no run id — the
// idiomatic TanStack form. It also narrows `runId` to a non-null string inside
// the fn (no `as string` cast) and avoids registering a dangling empty-key entry.
//
// #533 Codex follow-up (PR #543): polls every 5s while the run is LIVE
// (`completed_at_utc === null`), stops once it completes. Without this,
// DetailView's completed-run-only widget gate (RoastRating / RoastedWeight /
// ChargeWeight / RoastTastings — #533) reads a `completed_at_utc` that never
// refreshes on its own: this hook has no interval, the app QueryClient sets
// `refetchOnWindowFocus: false` + `staleTime: 30_000`, and no SSE event
// invalidates a roast-detail query. An operator who opens /roasts/:id while
// the roast is still live would watch it finish and stay locked out of the
// four widgets until an unrelated remount — turning the PRE-fix 409-on-save
// hazard into a POST-completion dead end, an instance of the batch's
// "a server-state source rendered authoritatively needs a freshness path"
// class. The TanStack v5 callback form reads the CURRENT cached data (not a
// stale closure), so polling stops after completion unless a current HUMAN
// disclosure remains. A completed run's projection can outlive its command
// authority until the server assigns a replacement runner.
// #1150 (Codex P2 on PR #1153): a faulted run's roast-log export is attached
// shortly AFTER the run closes (the runner exports once its loop has ended),
// and no event announces it. A detail read in that gap sees completion with a
// null manifest; without a bounded refresh the downloads would stay disabled
// until a reload. Keep polling a just-closed faulted run with no manifest for
// this window after its completion, then stop either way.
export const FAULTED_EXPORT_POLL_WINDOW_MS = 60_000;

export function awaitingFaultedRunExport(
  detail: RoastDetail,
  nowMs: number,
): boolean {
  if (
    detail.outcome !== "faulted" ||
    detail.export_manifest !== null ||
    detail.completed_at_utc === null
  ) {
    return false;
  }
  const completedMs = Date.parse(detail.completed_at_utc);
  return (
    Number.isFinite(completedMs) &&
    nowMs - completedMs < FAULTED_EXPORT_POLL_WINDOW_MS
  );
}

export function useRoast(runId: string | null) {
  return useQuery({
    queryKey: roastKeys.detail(runId ?? ""),
    queryFn: runId === null ? skipToken : () => api.roast(runId),
    refetchInterval: (query) => {
      const detail = query.state.data;
      if (detail === undefined) return false;
      // A completed run can retain a current disclosure until its runner is replaced.
      return detail.completed_at_utc === null ||
        hasHumanProtection(readHumanProtection(detail)) ||
        awaitingFaultedRunExport(detail, Date.now())
        ? 5000
        : false;
    },
  });
}

export function useTimeline(runId: string | null) {
  return useQuery({
    queryKey: roastKeys.timeline(runId ?? ""),
    queryFn: runId === null ? skipToken : () => api.timeline(runId),
    // The live dashboard uses the persisted timeline to recover one-shot
    // server events after remount. A still-"fresh" FC-free cache entry must
    // therefore never suppress the remount fetch (#592 / Codex P2).
    refetchOnMount: "always",
  });
}

export function useTelemetry(runId: string | null, downsample = 1) {
  return useQuery({
    queryKey: roastKeys.telemetry(runId ?? "", downsample),
    queryFn:
      runId === null ? skipToken : () => api.telemetry(runId, downsample),
  });
}

/** The run's tasting entries (#522, D91), oldest first. */
export function useTastings(runId: string | null) {
  return useQuery({
    queryKey: roastKeys.tastings(runId ?? ""),
    queryFn: runId === null ? skipToken : () => api.tastings(runId),
  });
}

/** Record a tasting entry (#522, D91); writes the POST's own returned list
 *  straight into the cache so a revisit entry appears without a manual
 *  refetch. Renders server truth, not local optimistic state — the same
 *  pattern as `RoastRating`/`RoastedWeight`.
 *
 *  Cancels any in-flight GET for this run's tasting list before writing
 *  (mirrors `useSaveConfig`'s #483 fix): the initial `useTastings` GET on
 *  mount can still be in flight when the operator saves quickly, and if that
 *  GET resolves AFTER this `setQueryData` it would silently replace the
 *  just-saved list with the pre-save (missing the new entry) snapshot — the
 *  same stale-write race #483 fixed for config, here landing on the tasting
 *  corpus instead. */
export function useAddTasting(runId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: TastingEntryRequest) => api.addTasting(runId, body),
    onSuccess: async (list) => {
      await queryClient.cancelQueries({ queryKey: roastKeys.tastings(runId) });
      queryClient.setQueryData(roastKeys.tastings(runId), list);
    },
  });
}

// --- Bean-profile library (#303, D45) — the Start-Roast dropdown's CRUD. ---

/** The saved bean-profile library for the Start-Roast dropdown (name-ordered
 *  server-side). The list the dropdown renders from. */
export function useBeanProfiles() {
  return useQuery({ queryKey: beanProfileKeys.all, queryFn: api.beanProfiles });
}

/** Create a saved bean profile; invalidates the list so the new row appears in
 *  the dropdown. The caller selects the returned profile (the mutation resolves
 *  to the created `BeanProfile`). */
export function useCreateBeanProfile() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      input,
      draftAttemptId,
    }: {
      input: BeanProfileInput;
      draftAttemptId?: string;
    }) => api.createBeanProfile(input, draftAttemptId),
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: beanProfileKeys.all }),
  });
}

/** Edit a saved bean profile (future roasts only); invalidates the list. */
export function useUpdateBeanProfile() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, input }: { id: string; input: BeanProfileInput }) =>
      api.updateBeanProfile(id, input),
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: beanProfileKeys.all }),
  });
}

/** Archive (soft-delete) a saved bean profile; invalidates the list. */
export function useDeleteBeanProfile() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api.deleteBeanProfile(id),
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: beanProfileKeys.all }),
  });
}

// --- Config (#419, D78) ---

/**
 * GET /api/config/devices — enumerate connected serial + audio devices.
 * staleTime: 0 (devices change on USB plug); refetchOnWindowFocus: false
 * (avoids a rescan burst when the operator alt-tabs; Rescan button is the
 * explicit trigger).
 */
export function useDevices() {
  return useQuery({
    queryKey: configKeys.devices,
    queryFn: api.devices,
    staleTime: 0,
    refetchOnWindowFocus: false,
  });
}

/**
 * GET /api/config — the full config snapshot with per-field metadata.
 * Stale time: 30 s (config changes only on PUT; no background polling needed).
 */
export function useConfig() {
  return useQuery({
    queryKey: configKeys.snapshot,
    queryFn: api.config,
    staleTime: 30_000,
  });
}

/**
 * PUT /api/config — persist a partial edit (controller + advisor only).
 * On success the cache is updated to the server's response (the authoritative
 * effective snapshot post-save), so the UI immediately reflects saved values
 * without a second GET.
 *
 * Cancels any in-flight GET /api/config before writing the response (#483 fix
 * round): a background refetch that started before the PUT can otherwise
 * resolve AFTER onSuccess and overwrite the cache with a pre-save snapshot,
 * silently reverting the just-cleared dirty state and displayed values.
 */
export function useSaveConfig() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (edit: Record<string, unknown>) => api.saveConfig(edit),
    onSuccess: async (snapshot) => {
      await queryClient.cancelQueries({ queryKey: configKeys.snapshot });
      queryClient.setQueryData(configKeys.snapshot, snapshot);
    },
  });
}
