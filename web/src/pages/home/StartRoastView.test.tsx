/**
 * Start-roast route (#324, updated #403, #513): renders the reused Start
 * form, and a successful start POSTs then navigates to `/live` (the stable
 * reload-safe live-roast route, #403) UNCONDITIONALLY on the proven 201 —
 * never gated on a health refetch, which can itself fail silently (#513;
 * `LivePage`'s idle state owns confirming the new run with retries). No local
 * run state is fabricated — the active run is discovered from the server.
 *
 * Also covers the defensive states that replace the bare form: pending
 * health / a stale-cache read still revalidating (loading hold, mirroring
 * `LivePage`'s — post-#514/#515 review, `useFreshHealthGate`), an
 * already-active run (banner + link to `/live`), and a persistent health
 * error (status-unknown state) — active-run status genuinely unknown, or not
 * yet known FRESH, must never be treated as "no run".
 */

import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { StartRoastView } from "./StartRoastView";
import type { StrandedFaultRetirementResult } from "@/lib/types";
import { ApiError } from "@/lib/api";

// #516: instance_id defaults present (matching a real 201 response) so the
// existing pre-#516 tests below stay representative of real server
// behaviour; the dedicated #516 describe block below overrides it per test.
const startRoastMock = vi.hoisted(() =>
  vi.fn(async () => ({ id: "run-new", instance_id: "server-a" })),
);
// #525: the clear-stale-session mutation, mirroring startRoastMock's pattern.
const clearStaleSessionMock = vi.hoisted(() =>
  vi.fn(async () => ({ run_id: "run-stranded", outcome: "aborted", completed_at_utc: "now" })),
);
const acknowledgeHardwareClearMock = vi.hoisted(() =>
  vi.fn(async (request: { teardown_incident_id: string }) => ({
    result: "accepted",
    hardware_clear: true,
    teardown_incident_id: request.teardown_incident_id,
    fresh_spawn_permitted: true,
  })),
);
const acknowledgeRestartClearanceMock = vi.hoisted(() =>
  vi.fn(async () => ({ cleared: true, restart_clearance_required: false })),
);
const initializeSafetyRecordMock = vi.hoisted(() =>
  vi.fn(async () => ({
    outcome: "confirmed" as const,
    restart_clearance: {
      state: "required" as const,
      eligible: false,
      enabled_actions: [],
      closure_only_available: false,
    },
    fault_controls: { status: "closed" as const, generation: 1, enabled_actions: [] },
  })),
);
const faultControlsActionMock = vi.hoisted(() =>
  vi.fn(async (request: { action: string }) => ({
    action: request.action,
    result: "accepted",
    reason: "queued for server confirmation",
    queued: true,
  })),
);
const retireStrandedFaultMock = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return {
    ...actual,
    api: {
      ...actual.api,
      startRoast: startRoastMock,
      clearStaleSession: clearStaleSessionMock,
      acknowledgeHardwareClear: acknowledgeHardwareClearMock,
      acknowledgeRestartClearance: acknowledgeRestartClearanceMock,
      initializeSafetyRecord: initializeSafetyRecordMock,
      faultControlsAction: faultControlsActionMock,
      retireStrandedFault: retireStrandedFaultMock,
    },
  };
});

describe("StartRoastView stranded-fault retirement (#1071, D225)", () => {
  function eligibleHealth() {
    healthState.data = {
      active_run_id: null,
      instance_id: "process-1",
      restart_clearance: { state: "required", eligible: false, enabled_actions: ["retire_stranded_fault"], closure_only_available: false },
      fault_controls: { status: "open", generation: 3, enabled_actions: ["emergency_stop"], physical_stop_operative: true },
    } as never;
  }
  function tickAll(): void {
    fireEvent.click(screen.getByTestId("stranded-fault-open"));
    for (const id of ["stranded-fault-stopped-empty", "stranded-fault-heat-off", "stranded-fault-fan-cooling-off", "stranded-fault-independent-stop"]) fireEvent.click(screen.getByTestId(id));
  }

  it("TS1/TS10/TS11: renders the eligible card with the e-stop and fails closed on incoherent data", () => {
    eligibleHealth();
    const { rerender } = renderView();
    expect(screen.getByTestId("terminal-fault-controls")).toBeInTheDocument();
    expect(screen.getByTestId("stranded-fault-retirement-card")).toBeInTheDocument();
    expect(screen.getByTestId("stranded-fault-physical-stop-operative")).toBeInTheDocument();
    expect(screen.queryByTestId("restart-clearance-required")).toBeNull();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
    healthState.data = { ...healthState.data!, fault_controls: { status: "open", generation: 3, enabled_actions: ["emergency_stop"], physical_stop_operative: "true" } } as never;
    rerender();
    expect(screen.getAllByTestId("fault-controls-status-unknown").length).toBeGreaterThan(0);
  });

  it("TS2/TS7/TS9/TS13/TS-O5a: keeps the e-stop and pending precedence, then resets a new key", async () => {
    let resolve!: (value: StrandedFaultRetirementResult) => void;
    retireStrandedFaultMock.mockImplementationOnce(() => new Promise<StrandedFaultRetirementResult>((done) => { resolve = done; }));
    eligibleHealth();
    const { rerender, client } = renderView();
    const invalidate = vi.spyOn(client, "invalidateQueries");
    tickAll();
    fireEvent.click(screen.getByTestId("stranded-fault-submit"));
    expect(screen.getByTestId("stranded-fault-retirement-pending")).toBeInTheDocument();
    expect(screen.queryByTestId("stranded-fault-retirement-card")).toBeNull();
    expect(screen.getByTestId("terminal-fault-action-emergency_stop")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("terminal-fault-action-emergency_stop"));
    fireEvent.click(screen.getByTestId("terminal-fault-action-emergency_stop"));
    await waitFor(() =>
      expect(faultControlsActionMock).toHaveBeenCalledWith({ action: "emergency_stop" }),
    );
    healthState.data = { ...healthState.data!, instance_id: "process-2" } as never;
    rerender();
    expect(screen.getByTestId("stranded-fault-retirement-pending")).toBeInTheDocument();
    expect(retireStrandedFaultMock).toHaveBeenCalledTimes(1);
    resolve({ outcome: "confirmed", attempted_generation: 3, restart_clearance: { state: "required", eligible: false, enabled_actions: [], closure_only_available: false }, fault_controls: { status: "closed", generation: 3, enabled_actions: ["emergency_stop"] } });
    await waitFor(() => expect(screen.getByTestId("stranded-fault-retirement-card")).toBeInTheDocument());
    expect(screen.queryByTestId("stranded-fault-retirement-outcome")).toBeNull();
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["health"] });
  });

  it("TS5/TS8/TS12/TS14: retains pending precedence and displays retirement provenance without unlocking start", () => {
    eligibleHealth();
    const { rerender } = renderView();
    healthState.data = {
      active_run_id: null,
      instance_id: "process-1",
      restart_clearance: { state: "required", eligible: false, enabled_actions: [], closure_only_available: false },
      fault_controls: { status: "closed", generation: 3, enabled_actions: ["emergency_stop"], closure_provenance: "operator_attested_retirement" },
    } as never;
    rerender();
    expect(screen.getByTestId("retirement-provenance-note")).toBeInTheDocument();
    expect(screen.getByTestId("start-restart-clearance-emergency-stop")).toBeInTheDocument();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
  });

  it("TS3–TS7: preserves the pending notice across withdrawn, UNKNOWN and CLOSED projections and never starts or acknowledges", () => {
    let resolve!: (value: StrandedFaultRetirementResult) => void;
    retireStrandedFaultMock.mockImplementationOnce(() => new Promise<StrandedFaultRetirementResult>((done) => { resolve = done; }));
    eligibleHealth();
    const { rerender } = renderView();
    tickAll();
    fireEvent.click(screen.getByTestId("stranded-fault-submit"));
    healthState.data = { ...(healthState.data as object), restart_clearance: { state: "required", eligible: false, enabled_actions: [], closure_only_available: false } } as never;
    rerender();
    expect(screen.getByTestId("stranded-fault-retirement-pending")).toBeInTheDocument();
    expect(screen.queryByTestId("restart-clearance-required")).toBeNull();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
    expect(screen.getByTestId("terminal-fault-action-emergency_stop")).toBeInTheDocument();
    healthState.data = { ...(healthState.data as object), fault_controls: { status: "unknown", generation: 3, enabled_actions: ["emergency_stop"], physical_stop_operative: true } } as never;
    rerender();
    expect(screen.getByTestId("stranded-fault-retirement-pending")).toBeInTheDocument();
    expect(screen.getByTestId("terminal-fault-action-emergency_stop")).toBeInTheDocument();
    expect(screen.queryByTestId("restart-clearance-required")).toBeNull();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
    healthState.data = { ...(healthState.data as object), fault_controls: { status: "closed", generation: 3, enabled_actions: ["emergency_stop"], closure_provenance: "operator_attested_retirement" } } as never;
    rerender();
    expect(screen.getByTestId("stranded-fault-retirement-pending")).toBeInTheDocument();
    expect(screen.getByTestId("retirement-provenance-note")).toBeInTheDocument();
    expect(screen.getByTestId("start-restart-clearance-emergency-stop")).toBeInTheDocument();
    expect(screen.queryByTestId("restart-clearance-required")).toBeNull();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
    expect(acknowledgeRestartClearanceMock).not.toHaveBeenCalled();
    expect(startRoastMock).not.toHaveBeenCalled();
    resolve({ outcome: "confirmed", attempted_generation: 3, restart_clearance: { state: "required", eligible: false, enabled_actions: [], closure_only_available: false }, fault_controls: { status: "closed", generation: 3, enabled_actions: ["emergency_stop"] } });
  });

  it("keeps the unknown-view emergency stop while a pending request sees a contradictory closed retirement projection", () => {
    retireStrandedFaultMock.mockImplementationOnce(() => new Promise<StrandedFaultRetirementResult>(() => undefined));
    eligibleHealth();
    const { rerender } = renderView();
    tickAll();
    fireEvent.click(screen.getByTestId("stranded-fault-submit"));
    healthState.data = {
      ...(healthState.data as object),
      restart_clearance: { state: "required", eligible: false, enabled_actions: ["retire_stranded_fault"], closure_only_available: false },
      fault_controls: { status: "closed", generation: 3, enabled_actions: [] },
    } as never;
    rerender();

    expect(screen.getByTestId("restart-clearance-status-unknown")).toBeInTheDocument();
    expect(screen.getByTestId("start-restart-clearance-emergency-stop")).toBeInTheDocument();
    expect(screen.queryByTestId("stranded-fault-retirement-card")).toBeNull();
    expect(screen.queryByTestId("restart-clearance-required")).toBeNull();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
  });

  it("TS6/TS7: a pending request survives malformed projections, then recovers on the same key without a second POST", async () => {
    let resolve!: (value: StrandedFaultRetirementResult) => void;
    retireStrandedFaultMock.mockImplementationOnce(() => new Promise<StrandedFaultRetirementResult>((done) => { resolve = done; }));
    eligibleHealth();
    const { rerender } = renderView();
    tickAll();
    fireEvent.click(screen.getByTestId("stranded-fault-submit"));
    healthState.data = { ...(healthState.data as object), fault_controls: { status: "open", generation: 3, enabled_actions: "emergency_stop" } } as never;
    rerender();
    expect(screen.getByTestId("fault-controls-status-unknown")).toBeInTheDocument();
    expect(screen.getByTestId("start-fault-controls-emergency-stop")).toBeInTheDocument();
    expect(screen.queryByTestId("stranded-fault-retirement-card")).toBeNull();
    expect(screen.queryByTestId("restart-clearance-required")).toBeNull();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
    healthState.data = { ...(healthState.data as object), fault_controls: { status: "open", generation: 3, enabled_actions: ["emergency_stop"], physical_stop_operative: true }, restart_clearance: { state: "required", eligible: false, enabled_actions: "retire_stranded_fault", closure_only_available: false } } as never;
    rerender();
    expect(screen.getByTestId("restart-clearance-status-unknown")).toBeInTheDocument();
    expect(screen.getByTestId("start-restart-clearance-emergency-stop")).toBeInTheDocument();
    expect(screen.queryByTestId("stranded-fault-retirement-card")).toBeNull();
    expect(screen.queryByTestId("restart-clearance-required")).toBeNull();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
    healthState.data = undefined;
    healthState.isSuccess = false;
    healthState.isError = true;
    healthState.isFresh = true;
    rerender();
    expect(screen.getByTestId("start-roast-status-unknown")).toBeInTheDocument();
    expect(screen.getByTestId("start-health-error-emergency-stop-submit")).toBeInTheDocument();
    expect(screen.queryByTestId("stranded-fault-retirement-card")).toBeNull();
    expect(screen.queryByTestId("restart-clearance-required")).toBeNull();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
    eligibleHealth();
    healthState.isSuccess = true;
    healthState.isError = false;
    rerender();
    expect(screen.getByTestId("stranded-fault-retirement-pending")).toBeInTheDocument();
    expect(screen.queryByTestId("stranded-fault-retirement-card")).toBeNull();
    expect(retireStrandedFaultMock).toHaveBeenCalledTimes(1);
    resolve({ outcome: "confirmed", attempted_generation: 3, restart_clearance: { state: "required", eligible: false, enabled_actions: [], closure_only_available: false }, fault_controls: { status: "closed", generation: 3, enabled_actions: ["emergency_stop"] } });
    await waitFor(() => expect(screen.getByTestId("stranded-fault-retirement-outcome")).toBeInTheDocument());
    expect(screen.queryByTestId("stranded-fault-retirement-pending")).toBeNull();
    expect(screen.getByTestId("stranded-fault-retirement-card")).toBeInTheDocument();
    expect(retireStrandedFaultMock).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByTestId("stranded-fault-open"));
    for (const id of ["stranded-fault-stopped-empty", "stranded-fault-heat-off", "stranded-fault-fan-cooling-off", "stranded-fault-independent-stop"]) expect(screen.getByTestId(id)).not.toBeChecked();
  });

  it.each([
    ["confirmed", { outcome: "confirmed", attempted_generation: 3 }],
    ["unconfirmed", { outcome: "unconfirmed", attempted_generation: 3 }],
    ["rejected", { outcome: "rejected", attempted_generation: null }],
    ["error", null],
  ] as const)("TS9: %s retires once and invalidates health exactly once", async (_name, response) => {
    eligibleHealth();
    if (response === null) retireStrandedFaultMock.mockRejectedValueOnce(new ApiError(409, "run-abc /var/db private-id"));
    else retireStrandedFaultMock.mockResolvedValueOnce({
      ...response,
      restart_clearance: { state: "required", eligible: false, enabled_actions: [], closure_only_available: false },
      fault_controls: { status: "closed", generation: 3, enabled_actions: ["emergency_stop"] },
    });
    const { client } = renderView();
    const invalidate = vi.spyOn(client, "invalidateQueries");
    tickAll();
    fireEvent.click(screen.getByTestId("stranded-fault-submit"));
    await waitFor(() => expect(screen.getByTestId("stranded-fault-retirement-outcome")).toBeInTheDocument());
    expect(retireStrandedFaultMock).toHaveBeenCalledTimes(1);
    expect(invalidate).toHaveBeenCalledTimes(1);
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["health"] });
    expect(acknowledgeRestartClearanceMock).not.toHaveBeenCalled();
    expect(startRoastMock).not.toHaveBeenCalled();
    if (_name === "error") expect(document.body.textContent).not.toMatch(/run-abc|\/var\/db|private-id/);
    if (_name === "confirmed") {
      fireEvent.click(screen.getByTestId("stranded-fault-refresh-status"));
      expect(invalidate).toHaveBeenCalledTimes(2);
      expect(retireStrandedFaultMock).toHaveBeenCalledTimes(1);
    }
  });

  it("TS13/TS-O5b/c: generation changes reset ticks, identical polls preserve them, and action loss remounts empty", () => {
    eligibleHealth();
    const { rerender } = renderView();
    fireEvent.click(screen.getByTestId("stranded-fault-open"));
    fireEvent.click(screen.getByTestId("stranded-fault-stopped-empty"));
    rerender();
    expect(screen.getByTestId("stranded-fault-stopped-empty")).toBeChecked();
    healthState.data = { ...(healthState.data as object), instance_id: "process-2" } as never;
    rerender();
    expect(screen.queryByTestId("stranded-fault-stopped-empty")).toBeNull();
    expect(screen.getByTestId("stranded-fault-retirement-card")).toBeInTheDocument();
    expect(retireStrandedFaultMock).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("stranded-fault-open"));
    expect(screen.getByTestId("stranded-fault-stopped-empty")).not.toBeChecked();
    fireEvent.click(screen.getByTestId("stranded-fault-stopped-empty"));
    expect(screen.getByTestId("stranded-fault-stopped-empty")).toBeChecked();
    healthState.data = { ...(healthState.data as object), fault_controls: { status: "open", generation: 4, enabled_actions: ["emergency_stop"], physical_stop_operative: true } } as never;
    rerender();
    expect(screen.queryByTestId("stranded-fault-stopped-empty")).toBeNull();
    expect(screen.getByTestId("stranded-fault-retirement-card")).toBeInTheDocument();
    expect(retireStrandedFaultMock).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("stranded-fault-open"));
    expect(screen.getByTestId("stranded-fault-stopped-empty")).not.toBeChecked();
    fireEvent.click(screen.getByTestId("stranded-fault-stopped-empty"));
    expect(screen.getByTestId("stranded-fault-stopped-empty")).toBeChecked();
    healthState.data = { ...(healthState.data as object), restart_clearance: { state: "required", eligible: false, enabled_actions: [], closure_only_available: false } } as never;
    rerender();
    healthState.data = { ...(healthState.data as object), restart_clearance: { state: "required", eligible: false, enabled_actions: ["retire_stranded_fault"], closure_only_available: false } } as never;
    rerender();
    expect(screen.queryByTestId("stranded-fault-stopped-empty")).toBeNull();
    expect(screen.getByTestId("stranded-fault-retirement-card")).toBeInTheDocument();
    expect(retireStrandedFaultMock).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("stranded-fault-open"));
    expect(screen.getByTestId("stranded-fault-stopped-empty")).not.toBeChecked();
  });

  it("TS11/MC3: every invalid non-null provenance on an otherwise coherent CLOSED projection fails closed", () => {
    eligibleHealth();
    const { rerender } = renderView();
    for (const closure_provenance of ["safe_zero", "Baseline", 1]) {
      healthState.data = {
        active_run_id: null,
        instance_id: "process-1",
        restart_clearance: { state: "required", eligible: false, enabled_actions: [], closure_only_available: false },
        fault_controls: { status: "closed", generation: 3, enabled_actions: ["emergency_stop"], closure_provenance },
      } as never;
      rerender();
      expect(screen.getByTestId("fault-controls-status-unknown")).toBeInTheDocument();
      expect(screen.getByTestId("start-fault-controls-emergency-stop")).toBeInTheDocument();
      expect(screen.queryByTestId("stranded-fault-retirement-card")).toBeNull();
      expect(screen.queryByTestId("start-roast-form")).toBeNull();
    }
  });

  it("TS10: every advertised incoherent retirement projection stays in the e-stop unknown view", () => {
    const { rerender } = renderView();
    const variants = [
      { fault_controls: { status: "open", generation: 3, enabled_actions: ["emergency_stop"], physical_stop_operative: false } },
      { fault_controls: { status: "open", generation: 3, enabled_actions: ["emergency_stop"] } },
      { fault_controls: { status: "open", generation: 0, enabled_actions: ["emergency_stop"], physical_stop_operative: true } },
      { fault_controls: { status: "unknown", generation: 3, enabled_actions: ["emergency_stop"], physical_stop_operative: true } },
    ];
    for (const instance_id of [undefined, "", 42, null]) variants.push({ instance_id, fault_controls: { status: "open", generation: 3, enabled_actions: ["emergency_stop"], physical_stop_operative: true } } as never);
    for (const variant of variants) {
      healthState.data = {
        active_run_id: null,
        instance_id: "process-1",
        restart_clearance: { state: "required", eligible: false, enabled_actions: ["retire_stranded_fault"], closure_only_available: false },
        ...variant,
      } as never;
      rerender();
      expect(screen.getByTestId("restart-clearance-status-unknown")).toBeInTheDocument();
      expect(screen.getByTestId("start-restart-clearance-emergency-stop")).toBeInTheDocument();
      expect(screen.queryByTestId("stranded-fault-retirement-card")).toBeNull();
    }
  });

  it("TS12/MC28: renders the provenance note only for operator-attested CLOSED REQUIRED health", () => {
    const { rerender } = renderView();
    const closed = (closure_provenance?: unknown) => {
      healthState.data = {
        active_run_id: null,
        instance_id: "process-1",
        restart_clearance: { state: "required", eligible: false, enabled_actions: [], closure_only_available: false },
        fault_controls: { status: "closed", generation: 3, enabled_actions: ["emergency_stop"], ...(closure_provenance === undefined ? {} : { closure_provenance }) },
      } as never;
      rerender();
    };
    closed("operator_attested_retirement");
    expect(screen.getByTestId("retirement-provenance-note")).toBeInTheDocument();
    for (const provenance of ["exact_session_safe_zero", "baseline", null, undefined]) {
      closed(provenance);
      expect(screen.queryByTestId("retirement-provenance-note")).toBeNull();
    }
  });

  it("TS8/TS14/TS-O5d/MC36: a confirmed POST remains blocked, hides stale outcome beside a new card, and never leaks its process id", async () => {
    const syntheticId = "process-identifier-not-for-dom";
    eligibleHealth();
    healthState.data = { ...healthState.data!, instance_id: syntheticId } as never;
    retireStrandedFaultMock.mockRejectedValueOnce(new ApiError(409, "run-abc /var/db " + syntheticId));
    const logSpy = vi.spyOn(console, "log");
    const warnSpy = vi.spyOn(console, "warn");
    const errorSpy = vi.spyOn(console, "error");
    const { rerender } = renderView();
    tickAll();
    fireEvent.click(screen.getByTestId("stranded-fault-submit"));
    await waitFor(() => expect(screen.getByTestId("stranded-fault-retirement-outcome")).toBeInTheDocument());
    expect(retireStrandedFaultMock).toHaveBeenCalledWith();
    expect(document.body.innerHTML).not.toContain(syntheticId);
    for (const spy of [logSpy, warnSpy, errorSpy]) {
      expect(spy.mock.calls.flat().join(" ")).not.toContain(syntheticId);
      spy.mockRestore();
    }
    healthState.data = {
      active_run_id: null,
      instance_id: syntheticId,
      restart_clearance: { state: "required", eligible: false, enabled_actions: [], closure_only_available: false },
      fault_controls: { status: "closed", generation: 3, enabled_actions: ["emergency_stop"], closure_provenance: "operator_attested_retirement" },
    } as never;
    rerender();
    expect(screen.getByTestId("restart-clearance-required")).toBeInTheDocument();
    expect(screen.getByTestId("retirement-provenance-note")).toBeInTheDocument();
    expect(screen.getByTestId("stranded-fault-retirement-outcome")).toBeInTheDocument();
    expect(acknowledgeRestartClearanceMock).not.toHaveBeenCalled();
    expect(startRoastMock).not.toHaveBeenCalled();
    healthState.data = {
      ...(healthState.data as object),
      restart_clearance: { state: "required", eligible: false, enabled_actions: ["retire_stranded_fault"], closure_only_available: false },
      fault_controls: { status: "open", generation: 4, enabled_actions: ["emergency_stop"], physical_stop_operative: true },
    } as never;
    rerender();
    expect(screen.getByTestId("stranded-fault-retirement-card")).toBeInTheDocument();
    expect(screen.queryByTestId("stranded-fault-retirement-outcome")).toBeNull();
    healthState.data = {
      ...(healthState.data as object),
      restart_clearance: { state: "cleared", eligible: true, enabled_actions: [], closure_only_available: false },
      fault_controls: { status: "closed", generation: 4, enabled_actions: [] },
    } as never;
    rerender();
    expect(screen.getByTestId("start-roast-form")).toBeInTheDocument();
  });

  it("TS8: a true confirmed retirement requires fresh CLOSED/REQUIRED health for D213 and never auto-unlocks Start", async () => {
    eligibleHealth();
    retireStrandedFaultMock.mockResolvedValueOnce({
      outcome: "confirmed", attempted_generation: 3,
      restart_clearance: { state: "required", eligible: false, enabled_actions: [], closure_only_available: false },
      fault_controls: { status: "closed", generation: 3, enabled_actions: ["emergency_stop"] },
    });
    const { rerender } = renderView();
    tickAll();
    fireEvent.click(screen.getByTestId("stranded-fault-submit"));
    await waitFor(() => expect(screen.getByTestId("stranded-fault-retirement-outcome")).toBeInTheDocument());
    healthState.data = {
      active_run_id: null,
      instance_id: "process-1",
      restart_clearance: { state: "required", eligible: false, enabled_actions: [], closure_only_available: false },
      fault_controls: { status: "closed", generation: 3, enabled_actions: ["emergency_stop"], closure_provenance: "operator_attested_retirement" },
    } as never;
    rerender();
    expect(screen.getByTestId("restart-clearance-required")).toBeInTheDocument();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
    expect(acknowledgeRestartClearanceMock).not.toHaveBeenCalled();
    expect(startRoastMock).not.toHaveBeenCalled();
  });
});

// Mutable health stub — mirrors LivePage.test.tsx's pattern (#513): the active-
// run banner + status-unknown + loading-hold tests need a controllable
// `useFreshHealthGate()` without a real fetch. `isFresh` models the Codex
// follow-up: false while pending OR while `isSuccess` is true only from a
// stale cache entry with the genuinely fresh refetch still in flight.
const healthState: {
  data:
    | {
        active_run_id: string | null;
        mcp_hardware_clear_required?: boolean;
        mcp_teardown_incident_id?: string | null;
        restart_clearance?: {
          state: "required" | "closure_only" | "cleared" | "unknown";
          eligible: boolean;
          enabled_actions: string[];
          closure_only_available: boolean;
        };
        fault_controls?: {
          status: "closed" | "open" | "unknown";
          generation: number | null;
          enabled_actions: string[];
        };
      }
    | undefined;
  isSuccess: boolean;
  isError: boolean;
  isFresh: boolean;
} = { data: undefined, isSuccess: false, isError: false, isFresh: false };

// Mutable history stub (#523; #535 Codex follow-up: now `useFreshHistoryGate`
// shaped, mirroring `healthState` above — `isFresh` models the same Codex
// pattern: false while pending OR while `isSuccess` is true only from a
// stale cache entry with the genuinely fresh refetch still in flight).
const historyState: {
  data: { runs: { id: string; outcome: string | null }[] } | undefined;
  isError: boolean;
  isFresh: boolean;
} = { data: { runs: [] }, isError: false, isFresh: true };

// Bean-profile library hooks stubbed so the form's dropdown wires real fixture data
// without firing a (failing) jsdom fetch — mirrors the dashboard idle spec (#303).
vi.mock("@/hooks/queries", async () => {
  const actual = await vi.importActual<typeof import("@/hooks/queries")>("@/hooks/queries");
  const { FIXTURE_BEAN_PROFILES } = await vi.importActual<
    typeof import("@/pages/dashboard/beanProfileFixture")
  >("@/pages/dashboard/beanProfileFixture");
  const noopMutation = () => ({ mutateAsync: vi.fn(async () => undefined) });
  return {
    ...actual,
    useFreshHealthGate: () => ({
      ...healthState,
      data:
        healthState.data === undefined
          ? undefined
          : {
              mcp_hardware_clear_required: false,
              mcp_teardown_incident_id: null,
              restart_clearance: { state: "cleared", eligible: true, enabled_actions: [], closure_only_available: false },
              fault_controls: { status: "closed", generation: null, enabled_actions: [] },
              ...healthState.data,
            },
    }),
    useFreshHistoryGate: () => historyState,
    useBeanProfiles: () => ({ data: { profiles: FIXTURE_BEAN_PROFILES }, isLoading: false }),
    useCreateBeanProfile: noopMutation,
    useUpdateBeanProfile: noopMutation,
    useDeleteBeanProfile: noopMutation,
  };
});

/** #516: reads the arriving location.state so tests can assert what
 *  StartRoastView actually handed `navigate("/live", { state })` — a real
 *  `LivePage` reads this same `useLocation().state` to compare instance ids. */
function LiveLandingWithState(): React.JSX.Element {
  const location = useLocation();
  return (
    <div data-testid="live-page" data-state={JSON.stringify(location.state ?? null)} />
  );
}

function renderView() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = (children: ReactNode) => (
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/start"]}>
        <Routes>
          <Route path="/start" element={children} />
          {/* #403: StartRoastView now routes to /live, not /. */}
          <Route path="/live" element={<LiveLandingWithState />} />
          <Route path="/" element={<div data-testid="home-landing" />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>
  );
  const result = render(wrapper(<StartRoastView />));
  /** Force a re-render of StartRoastView (e.g. after mutating historyState —
   *  #525 P2's staleRun-identity-change test). */
  function rerender() {
    result.rerender(wrapper(<StartRoastView />));
  }
  return { client, rerender };
}

afterEach(cleanup);
beforeEach(() => {
  startRoastMock.mockClear();
  clearStaleSessionMock.mockClear();
  acknowledgeHardwareClearMock.mockClear();
  acknowledgeRestartClearanceMock.mockClear();
  initializeSafetyRecordMock.mockClear();
  faultControlsActionMock.mockClear();
  retireStrandedFaultMock.mockClear();
  retireStrandedFaultMock.mockResolvedValue({
    outcome: "confirmed", attempted_generation: 3,
    restart_clearance: { state: "required", eligible: false, enabled_actions: [], closure_only_available: false },
    fault_controls: { status: "closed", generation: 3, enabled_actions: ["emergency_stop"] },
  });
  clearStaleSessionMock.mockResolvedValue({
    run_id: "run-stranded",
    outcome: "aborted",
    completed_at_utc: "now",
  } as never);
  healthState.data = {
    active_run_id: null,
    mcp_hardware_clear_required: false,
    mcp_teardown_incident_id: null,
  };
  healthState.isSuccess = true;
  healthState.isError = false;
  healthState.isFresh = true;
  historyState.data = { runs: [] };
  historyState.isError = false;
  historyState.isFresh = true;
});

/** Fill the required bean fields + weight; the draft defaults cover the rest. */
function fillMinimum() {
  fireEvent.change(screen.getByTestId("start-roast-name"), {
    target: { value: "Morning batch" },
  });
  fireEvent.change(screen.getByTestId("start-roast-bean_origin"), {
    target: { value: "Ethiopia Guji" },
  });
  fireEvent.change(screen.getByTestId("start-roast-bean_weight_grams"), {
    target: { value: "250" },
  });
}

describe("StartRoastView — loading hold (#513 follow-up)", () => {
  it("renders the loading placeholder until health resolves — NEVER the bare form (mirrors LivePage)", () => {
    // Pending: neither isSuccess nor isError yet (the initial fetch in
    // flight). Previously fell through both existing guards straight to the
    // bare form — a reload of this still-URL-reachable route mid-roast would
    // show an untouched-looking form for one /health round-trip.
    healthState.isSuccess = false;
    healthState.isError = false;
    healthState.isFresh = false;
    healthState.data = undefined;
    renderView();
    expect(screen.getByTestId("start-roast-loading")).toBeInTheDocument();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
    expect(screen.queryByTestId("start-roast-active-run-banner")).toBeNull();
    expect(screen.queryByTestId("start-roast-status-unknown")).toBeNull();
  });

  it("#513 Codex follow-up: holds through a stale-cache remount even though isSuccess is already true", () => {
    // The exact scenario Codex found: useHealth's shared 30s staleTime lets a
    // remount render a CACHED idle snapshot with isSuccess:true while the
    // genuinely fresh forced refetch (useFreshHealthGate) is still in
    // flight. A naive `!isSuccess` check would render the bare form here —
    // isFresh:false is the only signal that catches it.
    healthState.isSuccess = true;
    healthState.isError = false;
    healthState.isFresh = false;
    healthState.data = { active_run_id: null }; // stale cached "idle" value
    renderView();
    expect(screen.getByTestId("start-roast-loading")).toBeInTheDocument();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
    expect(screen.queryByTestId("start-roast-active-run-banner")).toBeNull();
  });
});

describe("StartRoastView (#324)", () => {
  it("renders the reused Start-Roast form with the bean-profile library", () => {
    renderView();
    expect(screen.getByTestId("start-roast-view")).toBeInTheDocument();
    expect(screen.getByTestId("start-roast-form")).toBeInTheDocument();
    expect(screen.getByTestId("bean-profile-picker")).toBeInTheDocument();
  });

  it("POSTs, then navigates to `/live` unconditionally on the proven 201 (#403/#513)", async () => {
    renderView();
    fillMinimum();
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    await waitFor(() => expect(startRoastMock).toHaveBeenCalledTimes(1));
    // #513: navigation must NOT be gated on a health refetch (which can itself
    // fail silently) — it fires as soon as the POST is proven (201). #403: we
    // route to `/live` (the stable reload-safe live-roast URL), not `/`.
    // LivePage then owns confirming the new run against `/health`.
    await waitFor(() =>
      expect(screen.getByTestId("live-page")).toBeInTheDocument(),
    );
    // We must NOT land on the home hub.
    expect(screen.queryByTestId("home-landing")).toBeNull();
  });

  it("#516: passes the 201 response's instance_id forward as router navigation state", async () => {
    renderView();
    fillMinimum();
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    await waitFor(() => expect(screen.getByTestId("live-page")).toBeInTheDocument());
    expect(screen.getByTestId("live-page")).toHaveAttribute(
      "data-state",
      JSON.stringify({ expectedInstanceId: "server-a" }),
    );
  });

  it("#516: navigates with NO state when the 201 response carries no instance_id (a pre-#516 server, or the field genuinely absent)", async () => {
    startRoastMock.mockResolvedValueOnce({ id: "run-new" } as never);
    renderView();
    fillMinimum();
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    await waitFor(() => expect(screen.getByTestId("live-page")).toBeInTheDocument());
    expect(screen.getByTestId("live-page")).toHaveAttribute("data-state", "null");
  });

  it("#513: shows the active-run banner instead of a bare form when a run is already active", () => {
    healthState.data = { active_run_id: "run-42" };
    healthState.isSuccess = true;
    renderView();
    expect(screen.getByTestId("start-roast-active-run-banner")).toBeInTheDocument();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
    expect(screen.getByTestId("start-roast-active-run-link")).toHaveAttribute("href", "/live");
  });

  it("#513: navigating the active-run banner link reaches the live dashboard", () => {
    healthState.data = { active_run_id: "run-42" };
    healthState.isSuccess = true;
    renderView();
    fireEvent.click(screen.getByTestId("start-roast-active-run-link"));
    expect(screen.getByTestId("live-page")).toBeInTheDocument();
  });

  it("#513 medium: shows a neutral status-unknown state (NEVER the bare form) when health persistently errors", () => {
    // This route (still URL-reachable) is almost certainly what the incident
    // screenshot was taken on — active-run status unknown must never fall
    // through to the bare form, the same hazard as the active-run-banner case.
    healthState.isSuccess = false;
    healthState.isError = true;
    healthState.isFresh = true; // isError implies isFresh (see useFreshHealthGate)
    healthState.data = undefined;
    renderView();
    expect(screen.getByTestId("start-roast-status-unknown")).toBeInTheDocument();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
    expect(screen.queryByTestId("start-roast-active-run-banner")).toBeNull();
  });
});

describe("StartRoastView — restart clearance and terminal lease (#954)", () => {
  it("renders only the server-projected D220 action beside the independent e-stop", async () => {
    healthState.data = {
      active_run_id: null,
      restart_clearance: {
        state: "required",
        eligible: false,
        enabled_actions: ["initialize_safety_record"],
        closure_only_available: false,
      },
      fault_controls: {
        status: "unknown",
        generation: null,
        enabled_actions: ["emergency_stop"],
      },
    };
    renderView();

    expect(screen.getByTestId("initialize-safety-record")).toBeInTheDocument();
    expect(screen.queryByTestId("restart-clearance-required")).toBeNull();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
    expect(screen.getByTestId("terminal-fault-action-emergency_stop")).toBeEnabled();

    fireEvent.click(screen.getByTestId("initialize-safety-record-open"));
    fireEvent.click(screen.getByTestId("initialize-safety-record-stopped"));
    fireEvent.click(screen.getByTestId("initialize-safety-record-empty"));
    fireEvent.click(screen.getByTestId("initialize-safety-record-independent-stop"));
    fireEvent.click(screen.getByTestId("initialize-safety-record-submit"));
    await waitFor(() => expect(initializeSafetyRecordMock).toHaveBeenCalledTimes(1));
    expect(screen.getByTestId("initialize-safety-record-reported")).toHaveTextContent(
      /new ordinary restart clearance/i,
    );
  });

  it("replaces D220 with fresh ordinary clearance after the server records its CLOSED baseline", () => {
    healthState.data = {
      active_run_id: null,
      restart_clearance: {
        state: "required",
        eligible: false,
        enabled_actions: ["initialize_safety_record"],
        closure_only_available: false,
      },
      fault_controls: { status: "unknown", generation: null, enabled_actions: ["emergency_stop"] },
    };
    const page = renderView();
    fireEvent.click(screen.getByTestId("initialize-safety-record-open"));
    fireEvent.click(screen.getByTestId("initialize-safety-record-stopped"));
    fireEvent.click(screen.getByTestId("initialize-safety-record-empty"));
    fireEvent.click(screen.getByTestId("initialize-safety-record-independent-stop"));

    healthState.data = {
      active_run_id: null,
      restart_clearance: {
        state: "required",
        eligible: false,
        enabled_actions: [],
        closure_only_available: false,
      },
      fault_controls: { status: "closed", generation: 1, enabled_actions: [] },
    };
    page.rerender();

    expect(screen.queryByTestId("initialize-safety-record")).toBeNull();
    expect(screen.getByTestId("restart-clearance-required")).toBeInTheDocument();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
    fireEvent.click(screen.getByTestId("restart-clearance-open"));
    expect(screen.getByTestId("restart-clearance-stopped")).not.toBeChecked();
    expect(screen.getByTestId("restart-clearance-empty")).not.toBeChecked();
    expect(screen.getByTestId("restart-clearance-independent-stop")).not.toBeChecked();
  });

  it("withdraws checked D220 confirmation on parent projection change and returns fresh", () => {
    healthState.data = {
      active_run_id: null,
      restart_clearance: {
        state: "required",
        eligible: false,
        enabled_actions: ["initialize_safety_record"],
        closure_only_available: false,
      },
      fault_controls: { status: "unknown", generation: null, enabled_actions: ["emergency_stop"] },
    };
    const page = renderView();
    fireEvent.click(screen.getByTestId("initialize-safety-record-open"));
    fireEvent.click(screen.getByTestId("initialize-safety-record-stopped"));
    expect(screen.getByTestId("initialize-safety-record-stopped")).toBeChecked();

    healthState.data = {
      active_run_id: null,
      restart_clearance: {
        state: "required",
        eligible: false,
        enabled_actions: [],
        closure_only_available: false,
      },
      fault_controls: { status: "unknown", generation: null, enabled_actions: ["emergency_stop"] },
    };
    page.rerender();
    expect(screen.queryByTestId("initialize-safety-record")).toBeNull();
    expect(screen.getByTestId("restart-clearance-required")).toBeInTheDocument();
    expect(screen.getByTestId("terminal-fault-action-emergency_stop")).toBeEnabled();

    healthState.data = {
      active_run_id: null,
      restart_clearance: {
        state: "required",
        eligible: false,
        enabled_actions: ["initialize_safety_record"],
        closure_only_available: false,
      },
      fault_controls: { status: "unknown", generation: null, enabled_actions: ["emergency_stop"] },
    };
    page.rerender();
    fireEvent.click(screen.getByTestId("initialize-safety-record-open"));
    expect(screen.getByTestId("initialize-safety-record-stopped")).not.toBeChecked();
  });

  it("fails closed when the fresh health projection omits restart clearance", () => {
    healthState.data = { active_run_id: null, restart_clearance: undefined };
    renderView();

    expect(screen.getByTestId("restart-clearance-status-unknown")).toBeInTheDocument();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
    expect(screen.getByTestId("start-restart-clearance-emergency-stop")).toBeInTheDocument();
  });

  it("fails closed when restart clearance has an unrecognised state or nonboolean eligibility", () => {
    healthState.data = {
      active_run_id: null,
      restart_clearance: { state: "invented", eligible: "yes" } as never,
      fault_controls: { status: "closed", generation: null, enabled_actions: [] },
    };
    renderView();

    expect(screen.getByTestId("restart-clearance-status-unknown")).toBeInTheDocument();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
  });

  it("keeps a coherent cleared-but-ineligible process gate blocked", () => {
    healthState.data = {
      active_run_id: null,
      restart_clearance: { state: "cleared", eligible: false, enabled_actions: [], closure_only_available: false },
      fault_controls: { status: "closed", generation: null, enabled_actions: [] },
    };
    renderView();

    expect(screen.getByTestId("restart-clearance-status-unknown")).toBeInTheDocument();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
  });

  it("treats closure-only clearance as non-startable without showing ordinary clearance", () => {
    healthState.data = {
      active_run_id: null,
      restart_clearance: {
        state: "closure_only",
        eligible: false,
        enabled_actions: ["end_recovered_run"],
        closure_only_available: false,
      },
      fault_controls: { status: "closed", generation: null, enabled_actions: [] },
    };
    renderView();

    expect(screen.getByTestId("restart-clearance-status-unknown")).toBeInTheDocument();
    expect(screen.queryByTestId("restart-clearance-required")).toBeNull();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
  });

  it("fails closed when a required restart clearance claims eligibility", () => {
    healthState.data = {
      active_run_id: null,
      restart_clearance: { state: "required", eligible: true } as never,
      fault_controls: { status: "closed", generation: null, enabled_actions: [] },
    };
    renderView();

    expect(screen.getByTestId("restart-clearance-status-unknown")).toBeInTheDocument();
    expect(screen.queryByTestId("restart-clearance-required")).toBeNull();
  });

  it("fails closed when the fresh health projection omits fault controls", () => {
    healthState.data = {
      active_run_id: null,
      restart_clearance: { state: "cleared", eligible: true, enabled_actions: [], closure_only_available: false },
      fault_controls: undefined,
    };
    renderView();

    expect(screen.getByTestId("fault-controls-status-unknown")).toBeInTheDocument();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
  });

  it.each([
    ["a routine action", ["start_cooling"]],
    ["mixed routine and emergency actions", ["emergency_stop", "start_cooling"]],
    ["duplicate emergency actions", ["emergency_stop", "emergency_stop"]],
  ])("fails closed when CLOSED fault controls carry %s", (_description, enabledActions) => {
    healthState.data = {
      active_run_id: null,
      restart_clearance: { state: "cleared", eligible: true, enabled_actions: [], closure_only_available: false },
      fault_controls: {
        status: "closed",
        generation: null,
        enabled_actions: enabledActions,
      },
    };
    renderView();

    expect(screen.getByTestId("fault-controls-status-unknown")).toBeInTheDocument();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
  });

  it("fails closed when an OPEN fault lease omits its generation", () => {
    healthState.data = {
      active_run_id: null,
      restart_clearance: { state: "cleared", eligible: true, enabled_actions: [], closure_only_available: false },
      fault_controls: {
        status: "open",
        generation: null,
        enabled_actions: ["emergency_stop"],
      },
    };
    renderView();

    expect(screen.getByTestId("fault-controls-status-unknown")).toBeInTheDocument();
    expect(screen.queryByTestId("terminal-fault-controls")).toBeNull();
  });

  it("retains only a two-press server-resolved e-stop for incoherent fault controls", async () => {
    healthState.data = {
      active_run_id: null,
      restart_clearance: { state: "cleared", eligible: true, enabled_actions: [], closure_only_available: false },
      fault_controls: {
        status: "open",
        generation: null,
        enabled_actions: ["emergency_stop"],
      },
    };
    renderView();

    expect(screen.getByTestId("fault-controls-status-unknown")).toBeInTheDocument();
    expect(screen.queryByTestId("terminal-fault-controls")).toBeNull();
    const emergencyStop = screen.getByTestId("start-fault-controls-emergency-stop-submit");
    fireEvent.click(emergencyStop);
    expect(faultControlsActionMock).not.toHaveBeenCalled();
    fireEvent.click(emergencyStop);
    await waitFor(() =>
      expect(faultControlsActionMock).toHaveBeenCalledWith({ action: "emergency_stop" }),
    );
  });

  it("renders a CLOSED server e-stop alongside required physical clearance, then admits the refreshed cleared projection", async () => {
    healthState.data = {
      active_run_id: null,
      restart_clearance: { state: "required", eligible: false, enabled_actions: [], closure_only_available: false },
      fault_controls: {
        status: "closed",
        generation: null,
        enabled_actions: ["emergency_stop"],
      },
    };
    const { rerender } = renderView();

    expect(screen.getByTestId("restart-clearance-required")).toBeInTheDocument();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
    const emergencyStop = screen.getByTestId("start-restart-clearance-emergency-stop-submit");
    expect(emergencyStop).toBeEnabled();
    expect(screen.getByText(/software request cannot confirm physical state here/i)).toBeInTheDocument();

    fireEvent.click(emergencyStop);
    expect(faultControlsActionMock).not.toHaveBeenCalled();
    fireEvent.click(emergencyStop);
    await waitFor(() =>
      expect(faultControlsActionMock).toHaveBeenCalledWith({ action: "emergency_stop" }),
    );

    healthState.data = {
      active_run_id: null,
      restart_clearance: { state: "cleared", eligible: true, enabled_actions: [], closure_only_available: false },
      fault_controls: { status: "closed", generation: null, enabled_actions: [] },
    };
    rerender();

    expect(screen.queryByTestId("restart-clearance-required")).toBeNull();
    expect(screen.queryByTestId("start-restart-clearance-emergency-stop")).toBeNull();
    expect(screen.getByTestId("start-roast-form")).toBeInTheDocument();
  });

  it("shows restart clearance beside an OPEN terminal lease and keeps routine controls disarmed", () => {
    healthState.data = {
      active_run_id: "run-awaiting-clearance",
      restart_clearance: { state: "required", eligible: false, enabled_actions: [], closure_only_available: false },
      fault_controls: {
        status: "open",
        generation: 7,
        enabled_actions: ["emergency_stop", "start_cooling"],
      },
    };
    renderView();

    expect(screen.getByTestId("terminal-fault-controls")).toHaveAttribute("data-status", "open");
    expect(screen.getByTestId("restart-clearance-required")).toBeInTheDocument();
    expect(screen.getByTestId("terminal-fault-action-emergency_stop")).toBeEnabled();
    expect(screen.getByTestId("terminal-fault-action-start_cooling")).toBeDisabled();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
    expect(screen.queryByTestId("start-roast-active-run-banner")).toBeNull();
  });

  it("keeps Start blocked while a cleared-but-ineligible gate leaves server-enumerated OPEN controls available", () => {
    healthState.data = {
      active_run_id: null,
      restart_clearance: { state: "cleared", eligible: false, enabled_actions: [], closure_only_available: false },
      fault_controls: {
        status: "open",
        generation: 7,
        enabled_actions: [
          "emergency_stop",
          "start_cooling",
          "stop_cooling",
          "drop_beans",
          "stop_cooling_and_acknowledge",
        ],
      },
    };
    renderView();

    expect(screen.queryByTestId("start-roast-form")).toBeNull();
    expect(screen.getByTestId("terminal-fault-action-emergency_stop")).toBeEnabled();
    expect(screen.getByTestId("terminal-fault-action-start_cooling")).toBeEnabled();
    expect(screen.getByTestId("terminal-fault-action-stop_cooling")).toBeEnabled();
    expect(screen.getByTestId("terminal-fault-action-drop_beans")).toBeEnabled();
    expect(
      screen.getByTestId("terminal-fault-action-stop_cooling_and_acknowledge"),
    ).toBeEnabled();
    expect(
      screen.queryByTestId("terminal-fault-controls-restart-clearance-required"),
    ).toBeNull();
  });

  it("routes terminal actions globally and does not send a run identity", async () => {
    healthState.data = {
      active_run_id: null,
      restart_clearance: { state: "cleared", eligible: true, enabled_actions: [], closure_only_available: false },
      fault_controls: {
        status: "open",
        generation: 7,
        enabled_actions: ["emergency_stop"],
      },
    };
    renderView();
    const emergencyStop = screen.getByTestId("terminal-fault-action-emergency_stop");
    fireEvent.click(emergencyStop);
    fireEvent.click(emergencyStop);
    await waitFor(() =>
      expect(faultControlsActionMock).toHaveBeenCalledWith({ action: "emergency_stop" }),
    );
  });
});

describe("StartRoastView — hardware-clear acknowledgement (#668)", () => {
  function renderHardwareClear(incidentId = "a".repeat(32)) {
    healthState.data = {
      active_run_id: null,
      mcp_hardware_clear_required: true,
      mcp_teardown_incident_id: incidentId,
    };
    healthState.isSuccess = true;
    healthState.isFresh = true;
    return renderView();
  }

  function openAndConfirm(reason = "roaster cold and child resources released") {
    fireEvent.click(screen.getByTestId("hardware-clear-open"));
    fireEvent.click(screen.getByTestId("hardware-clear-physical-check"));
    fireEvent.change(screen.getByTestId("hardware-clear-reason"), {
      target: { value: reason },
    });
  }

  it("replaces the start form with an explicit physical-verification warning", () => {
    renderHardwareClear();
    expect(screen.getByTestId("hardware-clear-required")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent(
      /could not confirm that the previous MCP child stopped/i,
    );
    expect(screen.getByText(/physically verified the roaster is inactive/i)).toBeInTheDocument();
    expect(screen.getByText(/never turns heat, fan, or cooling on/i)).toBeInTheDocument();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
  });

  it("fails closed when verification is required without an incident identity", () => {
    healthState.data = {
      active_run_id: null,
      mcp_hardware_clear_required: true,
      mcp_teardown_incident_id: null,
    };
    renderView();
    expect(screen.getByTestId("hardware-clear-incident-unknown")).toBeInTheDocument();
    expect(screen.queryByTestId("hardware-clear-required")).toBeNull();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
  });

  it("fails closed when an incident identity exists without the required flag", () => {
    healthState.data = {
      active_run_id: null,
      mcp_hardware_clear_required: false,
      mcp_teardown_incident_id: "a".repeat(32),
    };
    renderView();
    expect(screen.getByTestId("hardware-clear-incident-unknown")).toBeInTheDocument();
    expect(screen.queryByTestId("hardware-clear-required")).toBeNull();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
  });

  it("requires both the physical-verification checkbox and a nonblank reason", () => {
    renderHardwareClear();
    fireEvent.click(screen.getByTestId("hardware-clear-open"));
    expect(screen.getByTestId("hardware-clear-physical-check")).toHaveFocus();
    const submit = screen.getByTestId("hardware-clear-submit");
    expect(submit).toBeDisabled();
    fireEvent.click(screen.getByTestId("hardware-clear-physical-check"));
    fireEvent.change(screen.getByTestId("hardware-clear-reason"), {
      target: { value: "   " },
    });
    expect(submit).toBeDisabled();
    fireEvent.change(screen.getByTestId("hardware-clear-reason"), {
      target: { value: "verified physical controls" },
    });
    expect(submit).not.toBeDisabled();
  });

  it("submits the exact incident and trimmed reason once, then latches success", async () => {
    renderHardwareClear();
    openAndConfirm("  roaster cold and ports released  ");
    fireEvent.click(screen.getByTestId("hardware-clear-submit"));
    fireEvent.click(screen.getByTestId("hardware-clear-submit"));

    await waitFor(() => expect(acknowledgeHardwareClearMock).toHaveBeenCalledTimes(1));
    expect(acknowledgeHardwareClearMock).toHaveBeenCalledWith({
      hardware_clear: true,
      teardown_incident_id: "a".repeat(32),
      reason: "roaster cold and ports released",
    });
    await waitFor(() =>
      expect(screen.getByTestId("hardware-clear-acknowledged")).toBeInTheDocument(),
    );
    expect(screen.getByRole("status")).toHaveFocus();
    expect(screen.queryByTestId("hardware-clear-submit")).toBeNull();
  });

  it("announces a stale-token rejection and refreshes to the current incident", async () => {
    acknowledgeHardwareClearMock.mockRejectedValueOnce(new Error("incident no longer matches"));
    const view = renderHardwareClear();
    const invalidate = vi.spyOn(view.client, "invalidateQueries").mockImplementation(async () => {
      healthState.data = {
        active_run_id: null,
        mcp_hardware_clear_required: true,
        mcp_teardown_incident_id: "b".repeat(32),
      };
      view.rerender();
      return undefined;
    });
    openAndConfirm();
    fireEvent.click(screen.getByTestId("hardware-clear-submit"));

    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ["health"] }));
    expect(screen.getByTestId("hardware-clear-open")).toBeInTheDocument();
    expect(screen.queryByTestId("hardware-clear-error")).toBeNull();
    expect(screen.queryByTestId("hardware-clear-confirm")).toBeNull();
  });

  it("announces a rejection when refreshed health still reports the same incident", async () => {
    acknowledgeHardwareClearMock.mockRejectedValueOnce(new Error("check current status"));
    renderHardwareClear();
    openAndConfirm();
    fireEvent.click(screen.getByTestId("hardware-clear-submit"));

    const alert = await screen.findByTestId("hardware-clear-error");
    expect(alert).toHaveAttribute("role", "alert");
    expect(alert).toHaveTextContent(/check current status/i);
    expect(screen.getByTestId("hardware-clear-submit")).not.toBeDisabled();
  });

  it("discards confirmation state when health reports a different incident", () => {
    const { rerender } = renderHardwareClear("a".repeat(32));
    openAndConfirm("reason bound to incident A");
    expect(screen.getByTestId("hardware-clear-confirm")).toBeInTheDocument();

    healthState.data = {
      active_run_id: null,
      mcp_hardware_clear_required: true,
      mcp_teardown_incident_id: "b".repeat(32),
    };
    rerender();

    expect(screen.getByTestId("hardware-clear-open")).toBeInTheDocument();
    expect(screen.queryByTestId("hardware-clear-confirm")).toBeNull();
  });

  it("never offers acknowledgement over an active run", () => {
    healthState.data = {
      active_run_id: "run-recovery",
      mcp_hardware_clear_required: true,
      mcp_teardown_incident_id: "a".repeat(32),
    };
    renderView();
    expect(screen.getByTestId("start-roast-active-run-banner")).toBeInTheDocument();
    expect(screen.queryByTestId("hardware-clear-required")).toBeNull();
  });

  it("refreshes health after a rejected start and reveals its new teardown incident", async () => {
    startRoastMock.mockRejectedValueOnce(new Error("hardware-clear acknowledgement required"));
    const view = renderView();
    const invalidate = vi.spyOn(view.client, "invalidateQueries").mockImplementation(async () => {
      healthState.data = {
        active_run_id: null,
        mcp_hardware_clear_required: true,
        mcp_teardown_incident_id: "c".repeat(32),
      };
      view.rerender();
      return undefined;
    });
    fillMinimum();
    fireEvent.submit(screen.getByTestId("start-roast-form"));

    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ["health"] }));
    expect(screen.getByTestId("hardware-clear-required")).toBeInTheDocument();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
  });
});

describe("StartRoastView — stale-session detection (#523)", () => {
  it("holds while history is still pending, even once health is fresh and idle", () => {
    healthState.data = { active_run_id: null };
    healthState.isSuccess = true;
    healthState.isFresh = true;
    historyState.data = undefined;
    historyState.isFresh = false;
    renderView();
    expect(screen.getByTestId("start-roast-loading")).toBeInTheDocument();
    expect(screen.queryByTestId("start-roast-view")).toBeNull();
    expect(screen.queryByTestId("start-roast-stale-session")).toBeNull();
  });

  it("#535 Codex follow-up: holds through a stale-cache history remount even though data is already present", () => {
    // Mirrors the health equivalent above (line ~131) and /live's own
    // history-freshness hold (#532): useHistory's shared 30s staleTime lets a
    // remount render CACHED (possibly stale) history data with data already
    // present while the genuinely fresh forced refetch (useFreshHistoryGate)
    // is still in flight. isFresh:false is the only signal that catches it —
    // a naive "data is defined" check would fall through to the stale-session
    // evaluation on a cached snapshot that might already be out of date.
    healthState.data = { active_run_id: null };
    healthState.isSuccess = true;
    healthState.isFresh = true;
    historyState.data = { runs: [] }; // cached, present — but NOT fresh yet
    historyState.isFresh = false;
    renderView();
    expect(screen.getByTestId("start-roast-loading")).toBeInTheDocument();
    expect(screen.queryByTestId("start-roast-view")).toBeNull();
    expect(screen.queryByTestId("start-roast-stale-session")).toBeNull();
  });

  it("#535 Codex follow-up: shows a neutral history-unknown state (NEVER the bare form) when history persistently errors", () => {
    // A persistent /api/roasts failure leaves history.data undefined, so
    // staleRun would resolve to null — that must NEVER be read as "no stale
    // session", since the source itself is unknown. Mirrors /live's own
    // history.isError -> LiveHistoryUnknownView handling (#532) and this
    // route's existing health.isError -> status-unknown state.
    healthState.data = { active_run_id: null };
    healthState.isSuccess = true;
    healthState.isFresh = true;
    historyState.data = undefined;
    historyState.isError = true;
    historyState.isFresh = true; // isError implies isFresh (see useFreshGate)
    renderView();
    expect(screen.getByTestId("start-roast-history-unknown")).toBeInTheDocument();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
    expect(screen.queryByTestId("start-roast-stale-session")).toBeNull();
    expect(screen.queryByTestId("start-roast-loading")).toBeNull();
  });

  it("#535 Codex follow-up: a history error takes priority over an otherwise-idle health snapshot, never falling through to the form", () => {
    // Explicit composition check: health is fresh/idle/success (would render
    // the form on its own), but history — the second, independent
    // stale-session source on this route — is the one that's unknown here.
    healthState.data = { active_run_id: null };
    healthState.isSuccess = true;
    healthState.isError = false;
    healthState.isFresh = true;
    historyState.data = undefined;
    historyState.isError = true;
    historyState.isFresh = true;
    renderView();
    expect(screen.getByTestId("start-roast-history-unknown")).toBeInTheDocument();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
  });

  it("shows the stale-session state when a history run is open (outcome: null) and health doesn't recognise it as active — the 12 Jul incident signature", () => {
    healthState.data = { active_run_id: null };
    healthState.isSuccess = true;
    healthState.isFresh = true;
    historyState.data = { runs: [{ id: "run-stranded", outcome: null }] };
    historyState.isFresh = true;
    renderView();
    expect(screen.getByTestId("start-roast-stale-session")).toBeInTheDocument();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
    expect(screen.getByTestId("start-roast-stale-session-link")).toHaveAttribute("href", "/live");
  });

  it("does NOT flag a stale session when the open run IS the one health recognises as active (handled by the active-run banner instead)", () => {
    // A genuinely active run (including operator_recovery_required, whose
    // health snapshot still carries a non-null active_run_id) has an open
    // history row too — but health.active_run_id matches it, so this is the
    // correct, safer active-run-banner path, not the stale-session dead end.
    healthState.data = { active_run_id: "run-active" };
    healthState.isSuccess = true;
    healthState.isFresh = true;
    historyState.data = { runs: [{ id: "run-active", outcome: null }] };
    historyState.isFresh = true;
    renderView();
    expect(screen.getByTestId("start-roast-active-run-banner")).toBeInTheDocument();
    expect(screen.queryByTestId("start-roast-stale-session")).toBeNull();
  });

  it("does NOT flag a stale session for a just-started roast — a fresh run has outcome: null too, but health already reports its id as active", () => {
    // Distinct from the recovery case above: this is the EVERYDAY path every
    // roast takes on start (StartRoastForm POSTs, LivePage's health cache
    // picks up the new active_run_id — see LiveStartFlow.integration.test.tsx
    // for that real handoff). A run this fresh has NOT been finalised yet
    // (outcome: null is correct and expected, not a sign of anything wrong),
    // so the id-match check must clear it exactly like the recovery case —
    // guarded separately because "just started" and "restarted mid-roast"
    // are different real-world triggers worth distinct regression coverage.
    healthState.data = { active_run_id: "run-just-started" };
    healthState.isSuccess = true;
    healthState.isFresh = true;
    historyState.data = { runs: [{ id: "run-just-started", outcome: null }] };
    historyState.isFresh = true;
    renderView();
    expect(screen.getByTestId("start-roast-active-run-banner")).toBeInTheDocument();
    expect(screen.queryByTestId("start-roast-stale-session")).toBeNull();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
  });

  it("does NOT flag a stale session when every history run has a real outcome", () => {
    healthState.data = { active_run_id: null };
    healthState.isSuccess = true;
    healthState.isFresh = true;
    historyState.data = {
      runs: [
        { id: "run-1", outcome: "completed" },
        { id: "run-2", outcome: "faulted" },
      ],
    };
    historyState.isFresh = true;
    renderView();
    expect(screen.getByTestId("start-roast-view")).toBeInTheDocument();
    expect(screen.queryByTestId("start-roast-stale-session")).toBeNull();
  });

  it("navigating the stale-session link reaches the live view", () => {
    healthState.data = { active_run_id: null };
    healthState.isSuccess = true;
    healthState.isFresh = true;
    historyState.data = { runs: [{ id: "run-stranded", outcome: null }] };
    historyState.isFresh = true;
    renderView();
    fireEvent.click(screen.getByTestId("start-roast-stale-session-link"));
    expect(screen.getByTestId("live-page")).toBeInTheDocument();
  });
});

describe("StartRoastView — #557: staleRun must never be derived from UNRESOLVED health", () => {
  it("REGRESSION (fails pre-fix): an unfinalized history run + health that has not yet resolved (data undefined) shows NO stale card — this is the process's own booting-server incident, not a stale session", () => {
    // The 15 Jul field incident: the SPA's first /health fetch failed against
    // a still-booting server, so health.data stayed undefined. The old
    // derivation (`run.id !== (health.data?.active_run_id ?? null)`)
    // coalesced that to "no active run", classifying the process's OWN
    // active/recovering run (an unfinalized history row) as stale. This
    // combination (isFresh true, data undefined, isError false) shouldn't
    // arise from the real hook today (isFresh implies success-with-data OR
    // isError) — proven directly against the mocked hook so the guard is
    // enforced at the derivation site itself, not only by gate ordering
    // upstream that could silently change later.
    healthState.data = undefined;
    healthState.isSuccess = false;
    healthState.isError = false;
    healthState.isFresh = true;
    historyState.data = { runs: [{ id: "run-recovering", outcome: null }] };
    historyState.isFresh = true;
    renderView();
    expect(screen.queryByTestId("start-roast-stale-session")).toBeNull();
  });

  it("no stale card when health resolves with active_run_id EQUAL to the unfinalized run — the correct active-run-banner path, not a stale claim", () => {
    healthState.data = { active_run_id: "run-recovering" };
    healthState.isSuccess = true;
    healthState.isError = false;
    healthState.isFresh = true;
    historyState.data = { runs: [{ id: "run-recovering", outcome: null }] };
    historyState.isFresh = true;
    renderView();
    expect(screen.getByTestId("start-roast-active-run-banner")).toBeInTheDocument();
    expect(screen.queryByTestId("start-roast-stale-session")).toBeNull();
  });

  it("stale card SHOWS when health resolves with active_run_id null/different from the unfinalized run — existing behaviour preserved", () => {
    healthState.data = { active_run_id: null };
    healthState.isSuccess = true;
    healthState.isError = false;
    healthState.isFresh = true;
    historyState.data = { runs: [{ id: "run-stranded", outcome: null }] };
    historyState.isFresh = true;
    renderView();
    expect(screen.getByTestId("start-roast-stale-session")).toBeInTheDocument();
  });

  it("the health-error leg keeps a two-press global e-stop without rendering stale state", async () => {
    healthState.data = undefined;
    healthState.isSuccess = false;
    healthState.isError = true;
    healthState.isFresh = true; // isError implies isFresh (see useFreshGate)
    historyState.data = { runs: [{ id: "run-recovering", outcome: null }] };
    historyState.isFresh = true;
    renderView();
    expect(screen.getByTestId("start-roast-status-unknown")).toBeInTheDocument();
    expect(screen.queryByTestId("start-roast-stale-session")).toBeNull();
    expect(screen.queryByTestId("start-roast-form")).toBeNull();
    const emergencyStop = screen.getByTestId("start-health-error-emergency-stop-submit");
    expect(emergencyStop).toHaveAttribute("data-armed", "false");
    fireEvent.click(emergencyStop);
    expect(emergencyStop).toHaveAttribute("data-armed", "true");
    fireEvent.blur(emergencyStop);
    expect(emergencyStop).toHaveAttribute("data-armed", "false");
    expect(faultControlsActionMock).not.toHaveBeenCalled();
    fireEvent.click(emergencyStop);
    fireEvent.click(emergencyStop);
    await waitFor(() =>
      expect(faultControlsActionMock).toHaveBeenCalledWith({ action: "emergency_stop" }),
    );
  });

  it("staleRun's own derivation is closed against a resolved-but-NOT-fresh health read too (defense-in-depth, second incident hypothesis) — NO stale card when health.isFresh is false", () => {
    // Second hypothesis for the 15 Jul incident, alongside the unresolved-
    // health case above: a tab left open across a start-roast action and a
    // restart (one long-lived StartRoastView mount) could have `isFresh`
    // pinned `true` from an EARLIER settle (useFreshGate never re-arms it
    // for the rest of that mount's lifetime, see hooks/queries.ts) while
    // `health.data` reflects a STALE cached pre-start snapshot re-served
    // from the query cache — i.e. `isFresh` alone is not proof this
    // render's OWN data is current. staleRun is now derived as `null`
    // whenever `!health.isFresh`, not only when `data === undefined` — the
    // same defense-in-depth posture as the first guard above, closing the
    // derivation itself rather than relying on gate ordering upstream.
    //
    // NOTE: with THIS component's current gate order, the top-level
    // `!health.isFresh` hold (rendering `start-roast-loading`) already
    // intercepts this exact combination before `staleRun` is ever rendered
    // on — so this assertion doesn't fail against the pre-strengthening
    // code through the full render tree. It documents and locks the
    // derivation's own invariant regardless: if that gate order ever
    // changes, `staleRun` itself still can never resolve non-null from a
    // not-fresh read.
    healthState.data = { active_run_id: null }; // stale cached "idle" snapshot
    healthState.isSuccess = true;
    healthState.isError = false;
    healthState.isFresh = false; // NOT this mount's own fresh read
    historyState.data = { runs: [{ id: "run-recovering", outcome: null }] };
    historyState.isFresh = true;
    renderView();
    expect(screen.queryByTestId("start-roast-stale-session")).toBeNull();
  });
});

describe("StartRoastView — clear-stale-session action (#525)", () => {
  function renderStaleSession() {
    healthState.data = { active_run_id: null };
    healthState.isSuccess = true;
    healthState.isFresh = true;
    historyState.data = { runs: [{ id: "run-stranded", outcome: null }] };
    historyState.isFresh = true;
    return renderView();
  }

  it("the stale-session card renders the clear affordance alongside the existing live-view link", () => {
    renderStaleSession();
    expect(screen.getByTestId("start-roast-stale-session-clear-open")).toBeInTheDocument();
    // The existing #523 link stays — the clear action is additive, not a replacement.
    expect(screen.getByTestId("start-roast-stale-session-link")).toHaveAttribute("href", "/live");
  });

  it("opens a confirm step requiring a reason before the clear can be submitted", () => {
    renderStaleSession();
    fireEvent.click(screen.getByTestId("start-roast-stale-session-clear-open"));
    expect(screen.getByTestId("start-roast-stale-session-confirm")).toBeInTheDocument();
    // Empty reason: the confirm button is disabled — no accidental no-reason clears.
    expect(screen.getByTestId("start-roast-stale-session-clear-confirm")).toBeDisabled();
  });

  it("blocks submission on a whitespace-only reason (client-side mirror of the server's required, non-empty reason)", () => {
    renderStaleSession();
    fireEvent.click(screen.getByTestId("start-roast-stale-session-clear-open"));
    fireEvent.change(screen.getByTestId("start-roast-stale-session-reason"), {
      target: { value: "   " },
    });
    expect(screen.getByTestId("start-roast-stale-session-clear-confirm")).toBeDisabled();
  });

  it("submits the typed reason via api.clearStaleSession and shows the cleared state on success", async () => {
    renderStaleSession();
    fireEvent.click(screen.getByTestId("start-roast-stale-session-clear-open"));
    fireEvent.change(screen.getByTestId("start-roast-stale-session-reason"), {
      target: { value: "confirmed orphaned via SQL inspection" },
    });
    expect(screen.getByTestId("start-roast-stale-session-clear-confirm")).not.toBeDisabled();
    fireEvent.click(screen.getByTestId("start-roast-stale-session-clear-confirm"));

    await waitFor(() => expect(clearStaleSessionMock).toHaveBeenCalledTimes(1));
    expect(clearStaleSessionMock).toHaveBeenCalledWith("run-stranded", {
      reason: "confirmed orphaned via SQL inspection",
    });
    await waitFor(() =>
      expect(screen.getByTestId("start-roast-stale-session-cleared")).toBeInTheDocument(),
    );
  });

  it("sends the TRIMMED reason — the persisted audit value matches what actually gated the confirm button", async () => {
    renderStaleSession();
    fireEvent.click(screen.getByTestId("start-roast-stale-session-clear-open"));
    fireEvent.change(screen.getByTestId("start-roast-stale-session-reason"), {
      target: { value: "  padded with whitespace  " },
    });
    fireEvent.click(screen.getByTestId("start-roast-stale-session-clear-confirm"));

    await waitFor(() => expect(clearStaleSessionMock).toHaveBeenCalledTimes(1));
    expect(clearStaleSessionMock).toHaveBeenCalledWith("run-stranded", {
      reason: "padded with whitespace",
    });
  });

  it("cancelling the confirm step discards the typed reason and returns to the plain affordance", () => {
    renderStaleSession();
    fireEvent.click(screen.getByTestId("start-roast-stale-session-clear-open"));
    fireEvent.change(screen.getByTestId("start-roast-stale-session-reason"), {
      target: { value: "changed my mind" },
    });
    fireEvent.click(screen.getByTestId("start-roast-stale-session-clear-cancel"));
    expect(screen.getByTestId("start-roast-stale-session-clear-open")).toBeInTheDocument();
    expect(screen.queryByTestId("start-roast-stale-session-confirm")).toBeNull();
    expect(clearStaleSessionMock).not.toHaveBeenCalled();

    // Reopening starts from a blank reason again (discarded, not just hidden).
    fireEvent.click(screen.getByTestId("start-roast-stale-session-clear-open"));
    expect(screen.getByTestId("start-roast-stale-session-reason")).toHaveValue("");
  });

  it("shows an error state and lets the operator retry when the clear request fails (e.g. the server's guard (a)/(c) 409)", async () => {
    clearStaleSessionMock.mockRejectedValueOnce(new Error("actively driven — do not clear"));
    renderStaleSession();
    fireEvent.click(screen.getByTestId("start-roast-stale-session-clear-open"));
    fireEvent.change(screen.getByTestId("start-roast-stale-session-reason"), {
      target: { value: "thought this was mine" },
    });
    fireEvent.click(screen.getByTestId("start-roast-stale-session-clear-confirm"));

    await waitFor(() =>
      expect(screen.getByTestId("start-roast-stale-session-clear-error")).toBeInTheDocument(),
    );
    // The confirm step stays open (not silently reset) so the operator can retry.
    expect(screen.getByTestId("start-roast-stale-session-clear-confirm")).toBeInTheDocument();
    expect(screen.queryByTestId("start-roast-stale-session-cleared")).toBeNull();
  });

  it("#525 P2 (PR #548 round-1 Codex): resets confirm/reason state when staleRun's IDENTITY changes (e.g. clearing the newest of two stranded rows exposes the older one)", () => {
    healthState.data = { active_run_id: null };
    healthState.isSuccess = true;
    healthState.isFresh = true;
    historyState.data = { runs: [{ id: "run-newer-stranded", outcome: null }] };
    historyState.isFresh = true;
    const { rerender } = renderView();

    // Open the confirm step and type a reason against the FIRST staleRun.
    fireEvent.click(screen.getByTestId("start-roast-stale-session-clear-open"));
    fireEvent.change(screen.getByTestId("start-roast-stale-session-reason"), {
      target: { value: "this reason belongs to run-newer-stranded" },
    });
    expect(screen.getByTestId("start-roast-stale-session-confirm")).toBeInTheDocument();

    // Simulate the newer run having just been cleared server-side: history
    // now exposes a DIFFERENT stranded run as staleRun (without `key`, the
    // component instance would persist across this — same runId prop
    // identity concern, different underlying run).
    historyState.data = { runs: [{ id: "run-older-stranded", outcome: null }] };
    rerender();

    // A remounted component starts from the closed, blank-reason state —
    // never carrying over the PREVIOUS run's typed reason or open confirm step.
    expect(screen.getByTestId("start-roast-stale-session-clear-open")).toBeInTheDocument();
    expect(screen.queryByTestId("start-roast-stale-session-confirm")).toBeNull();
  });
});


describe("E1m start-only provenance", () => {
  it.each([true, false])("retains %s across the hardware-clear form replacement", async (choice) => {
    startRoastMock.mockRejectedValueOnce(new Error("hardware-clear acknowledgement required"));
    const view = renderView();
    const invalidate = vi.spyOn(view.client, "invalidateQueries").mockImplementation(async () => {
      healthState.data = { active_run_id: null, mcp_hardware_clear_required: true, mcp_teardown_incident_id: "c".repeat(32) };
      view.rerender();
    });
    const checkbox = screen.getByTestId("start-roast-test-run");
    expect(checkbox).not.toBeChecked();
    if (choice) fireEvent.click(checkbox);
    fillMinimum();
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ["health"] }));
    expect(screen.getByTestId("hardware-clear-required")).toBeInTheDocument();
    expect(startRoastMock).toHaveBeenCalledTimes(1);
    for (const mutation of [acknowledgeHardwareClearMock, acknowledgeRestartClearanceMock, initializeSafetyRecordMock, clearStaleSessionMock, faultControlsActionMock, retireStrandedFaultMock]) {
      expect(mutation).not.toHaveBeenCalled();
    }
    invalidate.mockImplementation(async () => undefined);
    acknowledgeHardwareClearMock.mockResolvedValueOnce({ cleared: true } as never);
    fireEvent.click(screen.getByTestId("hardware-clear-open"));
    fireEvent.click(screen.getByTestId("hardware-clear-physical-check"));
    fireEvent.change(screen.getByTestId("hardware-clear-reason"), { target: { value: "operator verified inactive" } });
    fireEvent.click(screen.getByTestId("hardware-clear-submit"));
    await screen.findByTestId("hardware-clear-acknowledged");
    expect(acknowledgeHardwareClearMock).toHaveBeenCalledTimes(1);
    // The subsequent fresh health snapshot restores the form.
    healthState.data = { active_run_id: null, mcp_hardware_clear_required: false, mcp_teardown_incident_id: null };
    view.rerender();
    expect(screen.getByTestId("start-roast-test-run")).toHaveProperty("checked", choice);
    expect(startRoastMock).toHaveBeenCalledTimes(1);
    fillMinimum();
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    await waitFor(() => expect(startRoastMock).toHaveBeenCalledTimes(2));
    expect(startRoastMock.mock.calls[1]).toEqual([expect.objectContaining({ test_run: choice })]);
  });

  it("retains a rejected choice, permits a changed explicit retry and resets after success", async () => {
    startRoastMock.mockRejectedValueOnce(new ApiError(409, "rejected"));
    renderView();
    fireEvent.click(screen.getByTestId("start-roast-test-run"));
    fillMinimum();
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    await waitFor(() => expect(screen.getByTestId("start-roast-error")).toBeInTheDocument());
    expect(startRoastMock).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("start-roast-test-run")).toBeChecked();
    fireEvent.click(screen.getByTestId("start-roast-test-run"));
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    await waitFor(() => expect(screen.getByTestId("live-page")).toBeInTheDocument());
    expect(startRoastMock.mock.calls[1]).toEqual([expect.objectContaining({ test_run: false })]);
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
    cleanup();
    renderView();
    expect(screen.getByTestId("start-roast-test-run")).not.toBeChecked();
  });

  it("resets a successful true choice on a fresh mount", async () => {
    renderView();
    fireEvent.click(screen.getByTestId("start-roast-test-run"));
    fillMinimum();
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    await waitFor(() => expect(screen.getByTestId("live-page")).toBeInTheDocument());
    expect(startRoastMock).toHaveBeenCalledTimes(1);
    expect(startRoastMock.mock.calls[0]).toEqual([expect.objectContaining({ test_run: true })]);
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
    cleanup();
    renderView();
    expect(screen.getByTestId("start-roast-test-run")).not.toBeChecked();
  });

  it("does not retry a lost response and retains the choice until a fresh view", async () => {
    startRoastMock.mockRejectedValueOnce(new Error("network lost"));
    const view = renderView();
    const invalidate = vi.spyOn(view.client, "invalidateQueries");
    fireEvent.click(screen.getByTestId("start-roast-test-run"));
    fillMinimum();
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    await screen.findByText("network lost");
    expect(startRoastMock).toHaveBeenCalledTimes(1);
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["health"] });
    expect(screen.getByTestId("start-roast-test-run")).toBeChecked();
    view.rerender();
    expect(startRoastMock).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("start-roast-test-run")).toBeChecked();
    cleanup();
    renderView();
    expect(screen.getByTestId("start-roast-test-run")).not.toBeChecked();
  });
});
