"""SQLite persistence (component plan §5; orchestration plan § Persistence).

E6-S1: schema v1 — the nine tables from plan §5 verbatim, the specified
indexes, WAL + ``synchronous=FULL`` durability PRAGMAs (active-roast
power-loss protection is the default bias), and a ``PRAGMA user_version``
migration mechanism. Write paths land in E6-S2, recovery reads in E6-S3.
"""

import asyncio
import contextlib
import hashlib
import json
import logging
import math
import re
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from enum import Enum
from functools import wraps
from inspect import signature
from pathlib import Path
from typing import Any, Concatenate, Literal, ParamSpec, TypeVar, cast

import aiosqlite
from pydantic import BaseModel, ConfigDict

from roastpilot_agent.advisor import AdvisorContext, RoastDecision
from roastpilot_agent.ambient_evidence import (
    RECOVERY_PAYLOAD_KEY,
    AmbientDoctrineEvidence,
    derive_ambient_doctrine_evidence,
)
from roastpilot_agent.cloud_sync.application import SavedRunFacts
from roastpilot_agent.cloud_sync.eligibility import EvidenceGap
from roastpilot_agent.cloud_sync.intent import ABSENT, Absent
from roastpilot_agent.config import AppConfig, ControllerConfig, SafetyLimits
from roastpilot_agent.fc_prediction import FcPredictionSnapshot
from roastpilot_agent.human_persistence import (
    CommandAuditOwner,
    HistoryUnavailable,
    Settlement,
    StorageDeadline,
    StorageReceipt,
    current_storage_caller,
)
from roastpilot_agent.models import (
    AdvisorTraceStatus,
    BeanProfile,
    BeanProfileDraft,
    BeanProfileInput,
    BrewMethod,
    CommandTraceSource,
    CommandTraceStatus,
    FaultLeaseClosureProvenance,
    FaultLeaseStatus,
    HumanHistoryDurability,
    LogManifest,
    OperatorAction,
    PostFcHeatAuthorityState,
    ProcessingMethod,
    ReferenceCurveSample,
    ReferenceLandmarks,
    ReferenceRoast,
    RestartClearanceState,
    RoastCommand,
    RoastDetail,
    RoastEventKind,
    RoastEventSource,
    RoastPhase,
    RoastProfile,
    RoastSummary,
    RoastTasting,
    RoastTelemetry,
    RoastTimeline,
    StartAttemptHold,
    StartAttemptHoldRead,
    StartAttemptHoldState,
    StartHoldDisposition,
    StartHoldInstallOutcome,
    StartHoldSettlementOutcome,
    TastingAttribute,
    TastingDefect,
    TelemetryPoint,
    TimelineAdvisorDecision,
    TimelineCommand,
    TimelineEvent,
    TimelineSafetyEvaluation,
    TimelineVerdict,
    recording_origin_slug,
    weight_loss_percent,
)
from roastpilot_agent.roast_landmarks import (
    DropReading,
    DropReadingRow,
    earliest_onset_within_event_window,
    interpolate_at,
    is_mcp_first_crack_source,
    select_drop_reading,
    utc_to_run_seconds,
)
from roastpilot_agent.roast_termination import (
    DropEventAnchor,
    RunTermination,
    TerminationEventRow,
    classify_termination,
    select_first_executed_drop_event,
)
from roastpilot_agent.safety import SafetyEvaluation, SafetyVerdict, enabled_operator_actions

_log = logging.getLogger(__name__)


class _PrivateParameters(tuple[object, ...]):
    """Preserve positional SQLite values while redacting driver diagnostics."""

    def __repr__(self) -> str:
        return "_PrivateParameters(<redacted>)"


def _private_parameters(*values: object) -> _PrivateParameters:
    return _PrivateParameters(values)


SCHEMA_V1 = """
CREATE TABLE roast_runs (
  id TEXT PRIMARY KEY,                      -- uuid4
  mcp_session_id TEXT,
  agent_phase TEXT NOT NULL CHECK (agent_phase IN (
    'idle', 'starting', 'preheating', 'roasting_pre_first_crack',
    'development', 'cooling', 'complete', 'faulted',
    'operator_recovery_required')),         -- models.RoastPhase.value
  profile_json TEXT NOT NULL,               -- frozen RoastProfile
  config_json TEXT NOT NULL,                -- frozen ControllerConfig + SafetyLimits
  started_at_utc TEXT NOT NULL,
  completed_at_utc TEXT,
  outcome TEXT CHECK (outcome IN ('completed', 'aborted', 'faulted')),
  fault_reason TEXT,
  log_dir TEXT,                             -- from ExportRoastLogResult
  export_manifest_json TEXT,                -- jsonl/csv/summary paths + ready
  operator_rating INTEGER CHECK (operator_rating BETWEEN 1 AND 5),
  operator_notes TEXT,
  cloud_sync_status TEXT NOT NULL DEFAULT 'local_only'
    CHECK (cloud_sync_status IN ('local_only', 'pending_sync', 'synced', 'sync_failed')),
  cloud_roast_id TEXT,
  public_slug TEXT,
  created_at_utc TEXT NOT NULL,
  updated_at_utc TEXT NOT NULL
);

CREATE TABLE roast_events (                 -- agent-level event log (superset of MCP events)
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT NOT NULL REFERENCES roast_runs(id),
  kind TEXT NOT NULL CHECK (kind IN (
    'run_started', 'phase_changed', 'charge_guidance', 't0_detected',
    'first_crack', 'advisory', 'command_executed', 'command_failed',
    'safety_alert', 'fault', 'recovery_required', 'recovery_acknowledged',
    'logs_exported', 'run_completed')),     -- models.RoastEventKind.value
  source TEXT NOT NULL CHECK (source IN (
    'controller', 'mcp', 'operator', 'advisor', 'safety')),
                                            -- models.RoastEventSource.value
  monotonic_seconds REAL,
  recorded_at_utc TEXT NOT NULL,
  payload_json TEXT
);

CREATE TABLE telemetry_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT NOT NULL REFERENCES roast_runs(id),
  tick INTEGER NOT NULL,
  recorded_at_utc TEXT NOT NULL,
  elapsed_seconds REAL,
  agent_phase TEXT NOT NULL CHECK (agent_phase IN (
    'idle', 'starting', 'preheating', 'roasting_pre_first_crack',
    'development', 'cooling', 'complete', 'faulted',
    'operator_recovery_required')),
  mcp_phase TEXT,
  bean_temp_c REAL, env_temp_c REAL,
  bean_ror_c_per_min REAL, env_ror_c_per_min REAL,
  heat_level_percent INTEGER, fan_level_percent INTEGER,
  cooling_on INTEGER,
  development_percent REAL,
  raw_state_json TEXT                       -- full RoastSessionState dump
);

CREATE TABLE safety_evaluations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT NOT NULL REFERENCES roast_runs(id),
  tick INTEGER NOT NULL,
  rule TEXT NOT NULL,                       -- which rule fired / 'all_clear'
  verdict TEXT NOT NULL CHECK (verdict IN (
    'allow', 'clamp', 'reject', 'recovery', 'fault', 'emergency_stop')),
                                            -- SafetyVerdict.value (lowercase wire form)
  input_heat INTEGER, input_fan INTEGER,
  adjusted_heat INTEGER, adjusted_fan INTEGER,
  reason TEXT NOT NULL,
  recorded_at_utc TEXT NOT NULL
);

CREATE TABLE advisor_decisions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT NOT NULL REFERENCES roast_runs(id),
  tick INTEGER NOT NULL,
  provider TEXT NOT NULL, model TEXT NOT NULL, prompt_version TEXT NOT NULL,
  context_hash TEXT NOT NULL,               -- hash, not raw payload (plan policy)
  latency_ms INTEGER,
  decision_json TEXT,                       -- RoastDecision or NULL on failure
  status TEXT NOT NULL CHECK (status IN ('ok', 'timeout', 'malformed', 'provider_error')),
  safety_evaluation_id INTEGER REFERENCES safety_evaluations(id),
  recorded_at_utc TEXT NOT NULL
);

CREATE TABLE command_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT NOT NULL REFERENCES roast_runs(id),
  tick INTEGER NOT NULL,
  tool TEXT NOT NULL,                       -- MCP tool name (models.RoastCommand values)
  args_json TEXT,
  source TEXT NOT NULL CHECK (source IN (
    'policy', 'advisor', 'operator', 'safety', 'recovery')),
  safety_evaluation_id INTEGER REFERENCES safety_evaluations(id),
  status TEXT NOT NULL CHECK (status IN ('ok', 'failed')),
  result_json TEXT,
  recorded_at_utc TEXT NOT NULL
);

CREATE TABLE operator_actions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT REFERENCES roast_runs(id),
  action TEXT NOT NULL,
  payload_json TEXT,
  result TEXT NOT NULL CHECK (result IN ('accepted', 'rejected', 'failed')),
  recorded_at_utc TEXT NOT NULL
);

CREATE TABLE sync_jobs (                    -- M2; table ships in v1 schema
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT NOT NULL REFERENCES roast_runs(id),
  idempotency_key TEXT NOT NULL UNIQUE,
  status TEXT NOT NULL CHECK (status IN ('pending', 'in_flight', 'done', 'failed')),
  attempts INTEGER NOT NULL DEFAULT 0,
  last_error TEXT,
  created_at_utc TEXT NOT NULL,
  updated_at_utc TEXT NOT NULL
);

CREATE TABLE reference_roasts (             -- M2 cache; table ships in v1 schema
  id TEXT PRIMARY KEY,                      -- cloud summary id
  bean_origin TEXT NOT NULL,
  roast_level TEXT NOT NULL,
  summary_json TEXT NOT NULL,               -- RoastReference payload
  fetched_at_utc TEXT NOT NULL
);

CREATE INDEX idx_roast_events_run_kind ON roast_events(run_id, kind);
CREATE INDEX idx_telemetry_run_tick ON telemetry_snapshots(run_id, tick);
CREATE INDEX idx_safety_run_tick ON safety_evaluations(run_id, tick);
CREATE INDEX idx_advisor_run_tick ON advisor_decisions(run_id, tick);
CREATE INDEX idx_command_run_tick ON command_log(run_id, tick);
CREATE INDEX idx_roast_runs_sync_status ON roast_runs(cloud_sync_status);
"""

SCHEMA_V2_IMMUTABILITY = """
-- Completed runs are immutable (plan §8) except the operator/cloud
-- fields: operator_rating, operator_notes, cloud_sync_status,
-- cloud_roast_id, public_slug (and updated_at_utc bookkeeping).
CREATE TRIGGER roast_runs_immutable_after_completion
BEFORE UPDATE ON roast_runs
FOR EACH ROW
WHEN OLD.completed_at_utc IS NOT NULL AND (
  NEW.agent_phase != OLD.agent_phase
  OR NEW.profile_json != OLD.profile_json
  OR NEW.config_json != OLD.config_json
  OR NEW.started_at_utc != OLD.started_at_utc
  OR NEW.created_at_utc != OLD.created_at_utc
  OR NEW.completed_at_utc IS NOT OLD.completed_at_utc
  OR NEW.outcome IS NOT OLD.outcome
  OR NEW.fault_reason IS NOT OLD.fault_reason
  OR NEW.log_dir IS NOT OLD.log_dir
  OR NEW.export_manifest_json IS NOT OLD.export_manifest_json
  OR NEW.mcp_session_id IS NOT OLD.mcp_session_id
)
BEGIN
  SELECT RAISE(ABORT, 'completed roast_runs are immutable (operator/cloud fields excepted)');
END;

CREATE TRIGGER roast_runs_undeletable_after_completion
BEFORE DELETE ON roast_runs
FOR EACH ROW
WHEN OLD.completed_at_utc IS NOT NULL
BEGIN
  SELECT RAISE(ABORT, 'completed roast_runs are immutable (operator/cloud fields excepted)');
END;
"""

SCHEMA_V3_T0_DETECTED_AT = """
-- #235: persist the absolute charge/T0 instant so the advisor's
-- charge-referenced DTR clock (#219) survives a restart→operator-resume.
-- Nullable and advisory/display-only — no safety gate reads it (the safety
-- box keys on temperature, never DTR). Pre-existing rows read back NULL,
-- which the recovery read treats as "charge clock unknown" (the prior
-- behaviour: a resumed run with no stored T0 keeps a None charge clock).
-- Intentionally OUTSIDE the v2 completed-run immutability set: it is written
-- exactly once on an ACTIVE run (the debounced T0 transition), never after
-- completion, so the immutability trigger never needs to guard it.
ALTER TABLE roast_runs ADD COLUMN t0_detected_at_utc TEXT;
"""

SCHEMA_V4_BEAN_PROFILES = """
-- #303 (D45): the saved bean-profile library behind the Start-Roast dropdown.
-- Additive — a NEW table only; no existing table or row is touched, so the
-- frozen roast_runs.profile_json snapshots and corpus integrity are unchanged
-- (a roast still instantiates a RoastProfile and freezes that, never a row here).
-- Stores the reusable BeanProfile template as one JSON column (the same
-- model_dump_json shape RoastProfile uses for profile_json) plus the columns the
-- list query filters/orders on. ``archived`` is a soft-delete flag, not a hard
-- DELETE: a profile may be referenced by a past roast's notes, so deleting only
-- hides it from the dropdown (archived = 1) and never dangles a reference.
CREATE TABLE bean_profiles (
  id TEXT PRIMARY KEY,                       -- uuid4 hex (BeanProfile.id)
  name TEXT NOT NULL,
  profile_json TEXT NOT NULL,                -- full BeanProfile model_dump_json
  archived INTEGER NOT NULL DEFAULT 0
    CHECK (archived IN (0, 1)),
  created_at_utc TEXT NOT NULL,
  updated_at_utc TEXT NOT NULL
);

CREATE INDEX idx_bean_profiles_archived ON bean_profiles(archived, name);
"""

SCHEMA_V5_CHARGE_ELAPSED = """
-- #308: persist the charge-referenced roast clock (seconds since charge/T0) on
-- each telemetry snapshot so the REST telemetry series re-origins the chart
-- x-axis at charge (Artisan 0:00) on a history/reload read, not only live over
-- SSE. Nullable and advisory/display-only — no safety gate reads it (the safety
-- box keys on temperature, never the clock). NULL before charge (and for
-- pre-existing rows), which the SPA renders as no roast-time / pre-charge
-- lead-in. Distinct from the existing serve-referenced elapsed_seconds column,
-- which is retained as the chart's raw x lead-in.
ALTER TABLE telemetry_snapshots ADD COLUMN charge_elapsed_seconds REAL;
"""

SCHEMA_V6_DRYING_END_EVENT = """
-- #351: add the pre-FC 'drying_end' event kind (the .alog-validated ~150 °C
-- drying→browning landmark) to the roast_events.kind CHECK. SQLite cannot ALTER a
-- CHECK constraint in place, so rebuild the table (create-with-new-CHECK → copy →
-- drop → rename → recreate the index). roast_events has no triggers and nothing
-- references it by FK, so the swap is safe; column order/types are preserved
-- exactly. Observability-only event (SSE marker + persisted timeline); it is never
-- fed to the advisor or any safety/control path.
CREATE TABLE roast_events_new (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT NOT NULL REFERENCES roast_runs(id),
  kind TEXT NOT NULL CHECK (kind IN (
    'run_started', 'phase_changed', 'charge_guidance', 't0_detected',
    'drying_end', 'first_crack', 'advisory', 'command_executed', 'command_failed',
    'safety_alert', 'fault', 'recovery_required', 'recovery_acknowledged',
    'logs_exported', 'run_completed')),     -- models.RoastEventKind.value
  source TEXT NOT NULL CHECK (source IN (
    'controller', 'mcp', 'operator', 'advisor', 'safety')),
                                            -- models.RoastEventSource.value
  monotonic_seconds REAL,
  recorded_at_utc TEXT NOT NULL,
  payload_json TEXT
);
INSERT INTO roast_events_new
  (id, run_id, kind, source, monotonic_seconds, recorded_at_utc, payload_json)
  SELECT id, run_id, kind, source, monotonic_seconds, recorded_at_utc, payload_json
  FROM roast_events;
DROP TABLE roast_events;
ALTER TABLE roast_events_new RENAME TO roast_events;
CREATE INDEX idx_roast_events_run_kind ON roast_events(run_id, kind);
"""

SCHEMA_V7_ROASTED_WEIGHT = """
-- #388 (D42): the operator-entered roasted-OUT weight (grams), captured
-- post-roast after weighing. The green/charge weight is the frozen
-- RoastProfile.bean_weight_grams (the "in" side); this is the "out" side, so the
-- pair yields weight-loss % = (charge - roasted) / charge * 100 (predominantly
-- moisture but also dry-matter loss — CO2, volatiles, chaff — so NOT pure water
-- loss; computed on read, never stored, single source of truth).
--
-- Operator-editable on a completed run, the SAME lifecycle as operator_rating:
-- it is set after cooling/weighing. The v2 completed-run immutability trigger
-- guards a fixed column allow-list (it ABORTs only on the enumerated frozen
-- columns), so a NEW column is permitted to change after completion without
-- editing the shipped trigger. Nullable; pre-existing rows + un-weighed roasts
-- read back NULL (no weight-loss %).
ALTER TABLE roast_runs ADD COLUMN roasted_weight_grams REAL
  CHECK (roasted_weight_grams IS NULL OR roasted_weight_grams > 0);
"""

SCHEMA_V8_TURNING_POINT_EVENT = """
-- #409: add the pre-FC 'turning_point' event kind (the post-charge bean-temp minimum,
-- the tick RoR first crosses zero after the charge dip) to the roast_events.kind
-- CHECK. Mirrors the drying_end landmark (V6). SQLite cannot ALTER a CHECK in place,
-- so rebuild with the same create-copy-drop-rename pattern. Observability-only event
-- (SSE marker + persisted timeline); never fed to the advisor or safety/control path.
CREATE TABLE roast_events_new (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT NOT NULL REFERENCES roast_runs(id),
  kind TEXT NOT NULL CHECK (kind IN (
    'run_started', 'phase_changed', 'charge_guidance', 't0_detected',
    'turning_point', 'drying_end', 'first_crack', 'advisory',
    'command_executed', 'command_failed', 'safety_alert', 'fault',
    'recovery_required', 'recovery_acknowledged',
    'logs_exported', 'run_completed')),       -- models.RoastEventKind.value
  source TEXT NOT NULL CHECK (source IN (
    'controller', 'mcp', 'operator', 'advisor', 'safety')),
                                              -- models.RoastEventSource.value
  monotonic_seconds REAL,
  recorded_at_utc TEXT NOT NULL,
  payload_json TEXT
);
INSERT INTO roast_events_new
  (id, run_id, kind, source, monotonic_seconds, recorded_at_utc, payload_json)
  SELECT id, run_id, kind, source, monotonic_seconds, recorded_at_utc, payload_json
  FROM roast_events;
DROP TABLE roast_events;
ALTER TABLE roast_events_new RENAME TO roast_events;
CREATE INDEX idx_roast_events_run_kind ON roast_events(run_id, kind);
"""

SCHEMA_V9_AMBIENT = """
-- #342 (D85): mirror + store the MCP-owned ambient reading (temperature/
-- humidity/pressure from an optional Yoctopuce probe) captured ONCE at charge
-- (api._persist_ambient_if_charged). Read-only corpus metadata — nullable,
-- advisory/display-only: no safety gate, transition, or advisor context reads
-- these columns. NULL for a pre-existing row, an ambient-disabled/unavailable
-- MCP config, or a run that never charged. Written on an ACTIVE (not-yet-
-- completed) run, exactly once — like t0_detected_at_utc (SCHEMA_V3) — so it is
-- intentionally OUTSIDE the v2 completed-run immutability set: the immutability
-- trigger never needs to guard it.
ALTER TABLE roast_runs ADD COLUMN ambient_temp_c REAL;
ALTER TABLE roast_runs ADD COLUMN ambient_humidity_pct REAL;
ALTER TABLE roast_runs ADD COLUMN ambient_pressure_hpa REAL;
"""

SCHEMA_V10_AMBIENT_CAPTURED_LATCH = """
-- #463: derive the ambient charge-time capture latch from an EXPLICIT flag
-- rather than inferring "already captured" from ``ambient_temp_c IS NOT
-- NULL`` (SCHEMA_V9). That derivation has a narrow edge: a ``status='ok'``
-- MCP reading with a NULL temperature (not constructible today per the MCP
-- contract, but not ruled out either) would read back as "never captured"
-- and could re-fire the once-only capture post-restart, clobbering a good
-- corpus row. The explicit flag records that the capture WRITE ran, wholly
-- independent of whether the reading itself was null.
--
-- Written in the SAME statement as the ambient triad (``set_ambient``, the
-- single charge-time capture write) — set to 1 whenever the capture runs,
-- regardless of the reading. Existing rows default to 0 (never captured;
-- back-compat, same as a pre-existing NULL ambient_temp_c). Like the V9
-- ambient columns, this is written on an ACTIVE (not-yet-completed) run
-- exactly once, so it stays OUTSIDE the v2 completed-run immutability set —
-- the immutability trigger never needs to guard it.
ALTER TABLE roast_runs ADD COLUMN ambient_captured INTEGER NOT NULL DEFAULT 0
  CHECK (ambient_captured IN (0, 1));
"""

SCHEMA_V11_TASTINGS = """
-- #522 (D91): structured tasting entries — the E14 corpus starts now. A NEW
-- table, like bean_profiles (V4): no existing table or row is touched, so the
-- frozen roast_runs.profile_json snapshots and corpus integrity are unchanged.
-- Multiple rows per run are the whole point (a revisit tasting, e.g. roast 13's
-- same-evening "flat" refined to "grassy" hours later, is an ADDITIONAL row,
-- never an overwrite) — this is why the field lives in its own table rather
-- than as two more roast_runs columns on the rating-lifecycle allow-list.
-- Entirely outside the v2 completed-run immutability trigger: that trigger
-- guards UPDATE/DELETE on roast_runs only, and a tasting is always a fresh
-- INSERT into this table, so completed-run immutability is preserved by
-- construction, not by a trigger exception.
-- attributes_json / defects_json store the small controlled-vocabulary tag
-- lists (models.TastingAttribute / TastingDefect) as JSON arrays rather than
-- a normalized join table — matching the roast_events.payload_json precedent
-- for small optional structured data that is never queried/filtered on.
CREATE TABLE roast_tastings (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT NOT NULL REFERENCES roast_runs(id),
  tasted_at_utc TEXT,                        -- operator-supplied; NULL if not given
  recorded_at_utc TEXT NOT NULL,              -- when this entry was saved
  stars INTEGER NOT NULL CHECK (stars BETWEEN 1 AND 5),
  notes TEXT,
  brew_method TEXT,
  grind_note TEXT,
  attributes_json TEXT,
  defects_json TEXT
);

CREATE INDEX idx_roast_tastings_run ON roast_tastings(run_id, id);
"""

SCHEMA_V12_CORRECTED_CHARGE = """
-- #520: the operator-entered CORRECTED charge/green weight, for the case
-- where the start-form default was left unedited but the operator actually
-- weighed a different amount (roast 13: charged 255 g, the form still had
-- the 250 g seed default). The frozen profile_json.bean_weight_grams stays
-- frozen — it is what the controller/advisor actually saw and ran with —
-- so the physical truth gets a NEW column rather than mutating the snapshot.
-- Same lifecycle as roasted_weight_grams (V7): the v2 completed-run
-- immutability trigger guards a fixed column allow-list (it ABORTs only on
-- the enumerated frozen columns), so a NEW column is permitted to change
-- after completion without editing the shipped trigger. Nullable; read
-- paths prefer this value over the frozen charge weight when present (see
-- read_run / list_runs), falling back to profile.bean_weight_grams when
-- NULL — an uncorrected run's derived weight-loss % is unaffected.
ALTER TABLE roast_runs ADD COLUMN corrected_charge_grams REAL
  CHECK (corrected_charge_grams IS NULL OR corrected_charge_grams > 0);
"""

SCHEMA_V13_EXCLUDED = """
-- #582: a reversible soft-exclude flag for a completed roast that produced BAD
-- DATA while the beans themselves were fine (e.g. a detector-missed first
-- crack the operator marked ~66 s / 7 degC late, so the derived DTR reads a
-- bogus value) -- the store is deliberately immutable (no delete-run feature;
-- a BEFORE DELETE trigger aborts; 10 child tables + FK enforcement), so this
-- is the clean way to get a bad-data roast out of history/stats/the learning
-- corpus WITHOUT deleting it -- the raw record, audio, FC-miss label, and BT
-- curve are all retained (a detector-miss is prime FC fine-tuning data).
--
-- Same lifecycle as roasted_weight_grams (V7) / corrected_charge_grams (V12):
-- the v2 completed-run immutability trigger guards a fixed column allow-list
-- (it ABORTs only on the enumerated frozen columns), so this NEW column is
-- permitted to change after completion -- including being TOGGLED BACK
-- (reversible by design) -- without editing the shipped trigger. Verified
-- empirically in test_store.py (test_excluded_flag_is_an_immutability_exception)
-- alongside a same-session proof that the trigger still ABORTS a real-field
-- update on a completed run (test_completed_runs_are_immutable) -- the new
-- column does not weaken immutability for any existing field.
--
-- Default 0 = every existing/new roast stays visible until explicitly
-- discarded (zero behavior change for the whole existing corpus on upgrade).
ALTER TABLE roast_runs ADD COLUMN excluded INTEGER NOT NULL DEFAULT 0
  CHECK (excluded IN (0, 1));
"""

SCHEMA_V14_BEAN_SOURCING_ATTEMPTS = """
-- #588 / D119: durable runtime monitoring for every admitted URL-draft
-- attempt. Sensitive normalized draft values exist only during the bounded
-- operator review window and are cleared on claim/expiry.
CREATE TABLE bean_sourcing_attempts (
  id TEXT PRIMARY KEY,
  provider TEXT NOT NULL,
  model_slug TEXT NOT NULL,
  prompt_version TEXT NOT NULL,
  owner_instance_id TEXT NOT NULL,
  started_at_utc TEXT NOT NULL,
  lease_expires_at_utc TEXT NOT NULL,
  lease_expired_observed_at_utc TEXT,
  completed_at_utc TEXT,
  latency_ms INTEGER CHECK (latency_ms IS NULL OR latency_ms >= 0),
  outcome TEXT NOT NULL CHECK (outcome IN (
    'in_progress', 'success', 'fetch_error', 'extraction_error',
    'provider_error', 'preempted', 'cancelled')),
  request_tokens INTEGER CHECK (request_tokens IS NULL OR request_tokens >= 0),
  response_tokens INTEGER CHECK (response_tokens IS NULL OR response_tokens >= 0),
  usage_evidence TEXT NOT NULL DEFAULT 'unknown'
    CHECK (usage_evidence IN ('exact', 'partial', 'unknown')),
  timed_out_runs INTEGER NOT NULL DEFAULT 0 CHECK (timed_out_runs >= 0),
  on_page_field_count INTEGER CHECK (
    on_page_field_count IS NULL OR on_page_field_count >= 0),
  origin_estimated_field_count INTEGER CHECK (
    origin_estimated_field_count IS NULL OR origin_estimated_field_count >= 0),
  draft_snapshot_json TEXT,
  claim_expires_at_utc TEXT,
  saved_profile_id TEXT REFERENCES bean_profiles(id),
  changed_fields_json TEXT,
  claimed_at_utc TEXT
);

CREATE INDEX idx_bean_sourcing_attempt_expiry
  ON bean_sourcing_attempts(claim_expires_at_utc)
  WHERE draft_snapshot_json IS NOT NULL AND saved_profile_id IS NULL;
"""

SCHEMA_V15_CATALOGUE_ATTEMPT_COUNTS = """
-- #573 / D121: successful catalogue attempts retain only bounded aggregate
-- discovery/extraction counts, never URLs, HTML, provider output, or result text.
ALTER TABLE bean_sourcing_attempts ADD COLUMN catalogue_discovered_count INTEGER
  CHECK (catalogue_discovered_count IS NULL OR
         catalogue_discovered_count BETWEEN 0 AND 24);
ALTER TABLE bean_sourcing_attempts ADD COLUMN catalogue_extracted_count INTEGER
  CHECK (catalogue_extracted_count IS NULL OR
         (catalogue_extracted_count BETWEEN 0 AND 12 AND
          catalogue_discovered_count IS NOT NULL AND
          catalogue_extracted_count <= catalogue_discovered_count));
"""

SCHEMA_V16_D96_VALIDATION_TRACE = """
-- #699 / D96: retain the controller-owned recovery-authority diagnostics used
-- to validate the dormant post-FC recovery law during supervised roasts.
ALTER TABLE telemetry_snapshots ADD COLUMN post_fc_recovery_enabled INTEGER
  CHECK (post_fc_recovery_enabled IS NULL OR post_fc_recovery_enabled IN (0, 1));
ALTER TABLE telemetry_snapshots ADD COLUMN post_fc_heat_authority_state TEXT
  CHECK (post_fc_heat_authority_state IS NULL OR
         post_fc_heat_authority_state IN ('holding', 'recovering', 'gliding'));
ALTER TABLE telemetry_snapshots ADD COLUMN post_fc_ror_setpoint_c_per_min REAL;
ALTER TABLE telemetry_snapshots ADD COLUMN post_fc_smoothed_ror_c_per_min REAL;
ALTER TABLE telemetry_snapshots ADD COLUMN post_fc_effective_heat_ceiling_percent INTEGER
  CHECK (post_fc_effective_heat_ceiling_percent IS NULL OR
         post_fc_effective_heat_ceiling_percent BETWEEN 0 AND 100);
"""

SCHEMA_V17_FAULT_ACKNOWLEDGEMENT_EVENT = """
-- #954: persist the bounded execution outcome for the explicit post-fault
-- cooling-stop acknowledgement. The event is a server-authoritative UI signal;
-- it contains only a closed outcome/reason code and never hardware identity or
-- exception text. SQLite requires a rebuild to extend the event-kind CHECK.
CREATE TABLE roast_events_new (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT NOT NULL REFERENCES roast_runs(id),
  kind TEXT NOT NULL CHECK (kind IN (
    'run_started', 'phase_changed', 'charge_guidance', 't0_detected',
    'turning_point', 'drying_end', 'first_crack', 'advisory',
    'command_executed', 'command_failed', 'safety_alert', 'fault',
    'recovery_required', 'recovery_acknowledged',
    'fault_acknowledgement_executed', 'logs_exported', 'run_completed')),
  source TEXT NOT NULL CHECK (source IN (
    'controller', 'mcp', 'operator', 'advisor', 'safety')),
  monotonic_seconds REAL,
  recorded_at_utc TEXT NOT NULL,
  payload_json TEXT
);
INSERT INTO roast_events_new
  (id, run_id, kind, source, monotonic_seconds, recorded_at_utc, payload_json)
  SELECT id, run_id, kind, source, monotonic_seconds, recorded_at_utc, payload_json
  FROM roast_events;
DROP TABLE roast_events;
ALTER TABLE roast_events_new RENAME TO roast_events;
CREATE INDEX idx_roast_events_run_kind ON roast_events(run_id, kind);
"""

SCHEMA_V18_FAULT_LEASE_AND_PROCESS_CLEARANCE = """
-- #954 / D213: process-local clearance is durable audit state, while the
-- single current fault-control lease retains private Agent/MCP identities.
CREATE TABLE process_restart_clearance (
  process_id TEXT PRIMARY KEY,
  state TEXT NOT NULL CHECK (state IN ('required', 'cleared', 'unknown')),
  created_at_utc TEXT NOT NULL,
  updated_at_utc TEXT NOT NULL
);
CREATE TABLE fault_control_lease (
  singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
  run_id TEXT REFERENCES roast_runs(id),
  mcp_session_id TEXT,
  generation INTEGER NOT NULL CHECK (generation >= 1),
  status TEXT NOT NULL CHECK (status IN ('closed', 'open', 'unknown')),
  updated_at_utc TEXT NOT NULL
);
"""

SCHEMA_V19_FAULT_CONTROL_EVENTS = """
-- #954 / D213: server-authoritative lease state changes reach persisted SSE.
CREATE TABLE roast_events_new (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT NOT NULL REFERENCES roast_runs(id),
  kind TEXT NOT NULL CHECK (kind IN (
    'run_started', 'phase_changed', 'charge_guidance', 't0_detected',
    'turning_point', 'drying_end', 'first_crack', 'advisory',
    'command_executed', 'command_failed', 'safety_alert', 'fault',
    'recovery_required', 'recovery_acknowledged',
    'fault_acknowledgement_executed', 'fault_controls_changed',
    'fault_controls_acknowledged', 'logs_exported', 'run_completed')),
  source TEXT NOT NULL CHECK (source IN (
    'controller', 'mcp', 'operator', 'advisor', 'safety')),
  monotonic_seconds REAL,
  recorded_at_utc TEXT NOT NULL,
  payload_json TEXT
);
INSERT INTO roast_events_new
  (id, run_id, kind, source, monotonic_seconds, recorded_at_utc, payload_json)
  SELECT id, run_id, kind, source, monotonic_seconds, recorded_at_utc, payload_json
  FROM roast_events;
DROP TABLE roast_events;
ALTER TABLE roast_events_new RENAME TO roast_events;
CREATE INDEX idx_roast_events_run_kind ON roast_events(run_id, kind);
"""

SCHEMA_V20_PROCESS_EPOCH = """
-- #954 / D213: distinguish a deliberately clean predecessor from a crash or
-- an upgrade that has no trustworthy fault-lease record.  The current process
-- changes this singleton to unclean before it accepts any live clearance.
CREATE TABLE process_epoch (
  singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
  process_id TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('clean', 'unclean')),
  updated_at_utc TEXT NOT NULL
);
"""

SCHEMA_V21_CLOSURE_ONLY_RESTART_CLEARANCE = """
-- #954 / D216: a recovered run can receive only separate closure authority.
-- SQLite cannot widen a CHECK constraint in place, so preserve every prior
-- process record while rebuilding this small process-local table.
CREATE TABLE process_restart_clearance_new (
  process_id TEXT PRIMARY KEY,
  state TEXT NOT NULL CHECK (state IN ('required', 'closure_only', 'cleared', 'unknown')),
  created_at_utc TEXT NOT NULL,
  updated_at_utc TEXT NOT NULL
);
INSERT INTO process_restart_clearance_new
  (process_id, state, created_at_utc, updated_at_utc)
  SELECT process_id, state, created_at_utc, updated_at_utc
  FROM process_restart_clearance;
DROP TABLE process_restart_clearance;
ALTER TABLE process_restart_clearance_new RENAME TO process_restart_clearance;
"""

SCHEMA_V22_START_ATTEMPT_HOLD = """
-- #1078: unresolved Start evidence is independent of all closure operations.
CREATE TABLE start_attempt_hold (
  singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
  attempt_key TEXT NOT NULL UNIQUE
    CHECK (length(attempt_key) = 32 AND attempt_key NOT GLOB '*[^0-9a-f]*'),
  run_id TEXT NOT NULL UNIQUE REFERENCES roast_runs(id)
    CHECK (length(run_id) = 32 AND run_id NOT GLOB '*[^0-9a-f]*'),
  process_id TEXT NOT NULL
    CHECK (length(process_id) = 32 AND process_id NOT GLOB '*[^0-9a-f]*'),
  child_epoch INTEGER NOT NULL CHECK (typeof(child_epoch) = 'integer' AND child_epoch >= 1),
  fault_lease_generation INTEGER NOT NULL
    CHECK (typeof(fault_lease_generation) = 'integer' AND fault_lease_generation >= 0),
  created_at_utc TEXT NOT NULL
);
"""

SCHEMA_V23_FC_ANCHOR_TRACE = """
-- #1118 / D239 slice 2: observe-only first-crack evidence per telemetry row.
-- The anchor estimator's ETA, the shadow two-node model's ETA, the anchor's
-- state and charge-clock time, and the planned finish F/(1-p). Logging only.
ALTER TABLE telemetry_snapshots ADD COLUMN fc_eta_slope_seconds REAL;
ALTER TABLE telemetry_snapshots ADD COLUMN fc_eta_model_seconds REAL;
ALTER TABLE telemetry_snapshots ADD COLUMN fc_anchor_state TEXT
  CHECK (fc_anchor_state IS NULL OR
         fc_anchor_state IN ('none', 'provisional', 'frozen', 'reanchored'));
ALTER TABLE telemetry_snapshots ADD COLUMN fc_anchor_charge_seconds REAL;
ALTER TABLE telemetry_snapshots ADD COLUMN fc_planned_finish_charge_seconds REAL;
"""

SCHEMA_V24_FAULTED_RUN_EXPORTS = """
-- #1150: a faulted run's roast-log export, attached after the run is durably
-- closed. Completed roast_runs rows stay immutable (plan §8), so the manifest
-- lives beside the row, at most one per run, and only for a faulted run whose
-- own export_manifest_json is empty. Diagnostic metadata only.
CREATE TABLE faulted_run_exports (
  run_id TEXT PRIMARY KEY REFERENCES roast_runs(id),
  log_dir TEXT NOT NULL,
  export_manifest_json TEXT NOT NULL,
  recorded_at_utc TEXT NOT NULL
);
"""

_BEAN_SOURCING_LEASE_DURATION = timedelta(minutes=2)
_BEAN_SOURCING_LEASE_CONFIRMATION = timedelta(seconds=60)

SCHEMA_V25_TEST_RUN_MARKER = """
ALTER TABLE roast_runs ADD COLUMN test_run INTEGER CHECK (test_run IN (0, 1));
CREATE TRIGGER roast_runs_test_run_immutable
BEFORE UPDATE ON roast_runs
FOR EACH ROW
WHEN NEW.test_run IS NOT OLD.test_run
BEGIN
  SELECT RAISE(ABORT, 'roast_runs.test_run is immutable after insert');
END;
"""


SCHEMA_V26_CLOUD_ENROLMENT = """
ALTER TABLE roast_runs ADD COLUMN cloud_enrolled INTEGER CHECK (cloud_enrolled = 1);
ALTER TABLE roast_runs ADD COLUMN learning_consent INTEGER
  CHECK (learning_consent IN (0, 1))
  CHECK ((learning_consent IS NULL) = (cloud_enrolled IS NULL));
CREATE TRIGGER roast_runs_cloud_enrolment_immutable
BEFORE UPDATE ON roast_runs
FOR EACH ROW
WHEN NEW.cloud_enrolled IS NOT OLD.cloud_enrolled
  OR NEW.learning_consent IS NOT OLD.learning_consent
BEGIN
  SELECT RAISE(ABORT, 'roast_runs cloud enrolment is immutable after insert');
END;
CREATE TRIGGER roast_runs_enrolled_insert_unbound
BEFORE INSERT ON roast_runs
FOR EACH ROW
WHEN NEW.cloud_enrolled IS 1 AND NEW.mcp_session_id IS NOT NULL
BEGIN
  SELECT RAISE(ABORT, 'enrolled roast_runs must be inserted unbound');
END;
CREATE TRIGGER roast_runs_enrolled_bind_at_completion
BEFORE UPDATE ON roast_runs
FOR EACH ROW
WHEN NEW.cloud_enrolled IS 1
  AND NEW.mcp_session_id IS NOT OLD.mcp_session_id
  AND NOT (OLD.mcp_session_id IS NULL
    AND OLD.completed_at_utc IS NULL
    AND NEW.completed_at_utc IS NOT NULL
    AND NEW.outcome IS 'completed'
    AND NEW.agent_phase IS 'complete')
BEGIN
  SELECT RAISE(ABORT, 'enrolled session binds only at normal completion');
END;
"""


SCHEMA_V27_LEARNING_DEFAULT = """
CREATE TABLE cloud_learning_default (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  contributes_to_learning INTEGER NOT NULL
    CHECK (contributes_to_learning IN (0, 1))
);
INSERT INTO cloud_learning_default (id, contributes_to_learning) VALUES (1, 1);
ALTER TABLE roast_runs ADD COLUMN learning_default_at_start INTEGER
  CHECK (learning_default_at_start IN (0, 1));
CREATE TRIGGER roast_runs_learning_default_immutable
BEFORE UPDATE ON roast_runs
FOR EACH ROW
WHEN NEW.learning_default_at_start IS NOT OLD.learning_default_at_start
BEGIN
  SELECT RAISE(ABORT, 'roast_runs.learning_default_at_start is immutable after insert');
END;
"""


#: Ordered migration scripts; index+1 is the resulting PRAGMA user_version.
#: Append-only — never edit a shipped migration (plan §8: schema migration
#: is test-covered).
MIGRATIONS: tuple[str, ...] = (
    SCHEMA_V1,
    SCHEMA_V2_IMMUTABILITY,
    SCHEMA_V3_T0_DETECTED_AT,
    SCHEMA_V4_BEAN_PROFILES,
    SCHEMA_V5_CHARGE_ELAPSED,
    SCHEMA_V6_DRYING_END_EVENT,
    SCHEMA_V7_ROASTED_WEIGHT,
    SCHEMA_V8_TURNING_POINT_EVENT,
    SCHEMA_V9_AMBIENT,
    SCHEMA_V10_AMBIENT_CAPTURED_LATCH,
    SCHEMA_V11_TASTINGS,
    SCHEMA_V12_CORRECTED_CHARGE,
    SCHEMA_V13_EXCLUDED,
    SCHEMA_V14_BEAN_SOURCING_ATTEMPTS,
    SCHEMA_V15_CATALOGUE_ATTEMPT_COUNTS,
    SCHEMA_V16_D96_VALIDATION_TRACE,
    SCHEMA_V17_FAULT_ACKNOWLEDGEMENT_EVENT,
    SCHEMA_V18_FAULT_LEASE_AND_PROCESS_CLEARANCE,
    SCHEMA_V19_FAULT_CONTROL_EVENTS,
    SCHEMA_V20_PROCESS_EPOCH,
    SCHEMA_V21_CLOSURE_ONLY_RESTART_CLEARANCE,
    SCHEMA_V22_START_ATTEMPT_HOLD,
    SCHEMA_V23_FC_ANCHOR_TRACE,
    SCHEMA_V24_FAULTED_RUN_EXPORTS,
    SCHEMA_V25_TEST_RUN_MARKER,
    SCHEMA_V26_CLOUD_ENROLMENT,
    SCHEMA_V27_LEARNING_DEFAULT,
)


class BeanProfileNotFoundError(Exception):
    """No active bean profile matches the id (#303).

    Raised by :meth:`RoastStore.update_bean_profile` /
    :meth:`RoastStore.delete_bean_profile` for an unknown or already-archived id;
    the API maps it to HTTP 404."""


class BeanDraftAttemptClaimError(Exception):
    """A draft attempt id cannot be attached to a new saved profile (#588)."""


class BeanDraftAttemptAlreadyClaimedError(BeanDraftAttemptClaimError):
    """A claimed draft was replayed with values unlike its saved profile."""


class PhysicallyImpossibleWeightError(Exception):
    """A weight/charge write would violate the roasted<=charge physical
    invariant (#520 round-2 P3), caught ATOMICALLY at the store layer.

    Raised by :meth:`RoastStore.set_roasted_weight` /
    :meth:`RoastStore.set_corrected_charge` when the UPDATE's own WHERE
    clause rejects the write against the CURRENT row (not a value read
    moments earlier by the caller) — closing the race where two concurrent
    corrections could each pass an API-layer pre-check against a stale
    snapshot. The API maps it to HTTP 409, the same status the API-layer
    pre-check already used."""


class RunActivelyDrivenError(Exception):
    """A :meth:`RoastStore.finalize_orphaned_run` target shows recent telemetry
    (#525 guard (c)) — some process is still ticking this run right now.

    This is the shared-durable-state liveness check that closes the
    multi-process gap a single process's own in-memory ``active_run_id``
    cannot see (a second process's live run can look stale from here, since
    ``health``/``active_run`` read the newest unfinalised row DB-wide, not any
    one process's pointer — see :meth:`RoastService.clear_stale_session`'s
    docstring for the full reasoning). The API maps it to HTTP 409 with a
    distinct "actively driven, do not clear" message — never the generic
    "already finalized" conflict, since the two failure modes call for
    opposite operator responses (already finalized: nothing to do; actively
    driven: verify the hardware / use emergency stop, do not clear)."""


class FrozenRunConfig(BaseModel):
    """Controller and safety configuration frozen when a roast starts."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    controller: ControllerConfig
    safety: SafetyLimits


class PersistedRun(BaseModel):
    """The recovery read (E6-S3): what restart classification needs —
    feeds controller.recover_from_restart and run resumption context.
    Frozen: a point-in-time snapshot, never mutated downstream."""

    model_config = ConfigDict(frozen=True)

    run_id: str
    agent_phase: RoastPhase
    outcome: Literal["completed", "aborted", "faulted"] | None
    started_at_utc: str
    completed_at_utc: str | None
    profile: RoastProfile
    #: The run-generation controller and safety configuration. Recovery must
    #: restore this pair rather than applying process-current next-roast edits
    #: to a roast that is already in progress.
    frozen_config: FrozenRunConfig | None = None
    #: Absolute UTC instant of the debounced charge/T0 transition (#235), or
    #: ``None`` when the run never charged or predates the v3 column. Recovery
    #: restores the advisory DTR clock from it; nothing safety-gating reads it.
    t0_detected_at_utc: str | None = None
    #: Whether the ambient triad was already persisted for this run pre-restart
    #: (#342, D85; explicit-flag fix #463) — ``True`` iff the ``ambient_captured``
    #: column is set, NOT derived from ``ambient_temp_c IS NOT NULL`` (a
    #: status='ok'-with-null-temperature capture must still latch). Recovery
    #: seeds the runner's once-only latch from this so a resumed
    #: already-charged run never re-captures (and potentially overwrites a good
    #: corpus reading with a transient post-restart probe hiccup). Corpus-only;
    #: nothing safety-gating reads it.
    ambient_captured: bool = False


class FaultControlLease(BaseModel):
    """Private durable lease binding the Agent run to an exact MCP session."""

    model_config = ConfigDict(frozen=True)

    generation: int
    status: FaultLeaseStatus
    run_id: str | None
    mcp_session_id: str | None


class FaultControlLeaseAbsence(Enum):
    """Durable fault-lease absence classification for D220 admission."""

    ABSENT_UNTRUSTED = "absent_untrusted"
    ABSENT_TRUSTED = "absent_trusted"
    PRESENT = "present"
    UNREADABLE = "unreadable"


class StrandedFaultRetirementCommit(Enum):
    """Durable outcome of one stranded-fault lease retirement (#1071/D225)."""

    COMMITTED_VERIFIED = "committed_verified"
    PRECONDITION_REJECTED = "precondition_rejected"
    INDETERMINATE = "indeterminate"


class FaultControlCloseResult(BaseModel):
    """The durable outcome of one atomic fault-control close.

    ``historically_committed`` proves the exact close audit and terminal run
    history, even if a later emergency-stop lease replaced the singleton
    before the independent read.  ``confirmed`` additionally proves that the
    exact generation is still the current closed lease and can therefore be
    acknowledged to an operator.  Keeping these facts separate prevents a
    historical live runner from surviving a successful close while also
    preventing a stale HTTP/SSE success acknowledgement.
    """

    model_config = ConfigDict(frozen=True)

    historically_committed: bool
    confirmed: bool
    run_completed: bool
    verification_unavailable: bool = False
    requires_faulted_history: bool = False


_P = ParamSpec("_P")
_T = TypeVar("_T")


class _StorageAccess(Enum):
    READ = "read"
    INDEPENDENT_READ = "independent_read"
    SHARED_WRITE = "shared_write"
    DEDICATED_WRITE = "dedicated_write"

    @property
    def writes(self) -> bool:
        return self in (_StorageAccess.SHARED_WRITE, _StorageAccess.DEDICATED_WRITE)


@dataclass
class _NativeStorage:
    receipt: StorageReceipt
    access: _StorageAccess
    shared: aiosqlite.Connection | None
    task: asyncio.Task[object] | None = None
    writer: aiosqlite.Connection | None = None
    opened: set[aiosqlite.Connection] = field(default_factory=set[aiosqlite.Connection])
    commit_ambiguous: bool = False
    settlement: Settlement = Settlement.UNRESOLVED
    tainted: bool = False
    failed: bool = False
    settled: bool = False
    published: bool = False


def _bounded(
    access: _StorageAccess,
) -> Callable[
    [Callable[Concatenate["RoastStore", _P], Coroutine[Any, Any, _T]]],
    Callable[Concatenate["RoastStore", _P], Coroutine[Any, Any, _T]],
]:
    def decorate(
        method: Callable[Concatenate["RoastStore", _P], Coroutine[Any, Any, _T]],
    ) -> Callable[Concatenate["RoastStore", _P], Coroutine[Any, Any, _T]]:
        names = tuple(signature(method).parameters)
        run_index = names.index("run_id") - 1 if "run_id" in names else None

        @wraps(method)
        async def call(store: "RoastStore", /, *args: _P.args, **kwargs: _P.kwargs) -> _T:
            run_id = kwargs.get("run_id")
            if not store.human_storage_enabled:
                return await method(store, *args, **kwargs)
            if run_id is None and run_index is not None and run_index < len(args):
                run_id = args[run_index]
            kind = kwargs.get("kind")
            tool = kwargs.get("tool")
            action = kwargs.get("action")
            detail = (
                kind.value
                if isinstance(kind, RoastEventKind)
                else tool.value
                if isinstance(tool, RoastCommand)
                else action
                if isinstance(action, str)
                else None
            )
            return await store._admit_history(  # pyright: ignore[reportPrivateUsage]
                access,
                method.__name__,
                lambda: method(store, *args, **kwargs),
                run_id=run_id if isinstance(run_id, str) else None,
                detail=detail,
            )

        return call

    return decorate


class RoastStore:
    """aiosqlite-backed persistence and recovery reads.

    Durability bias per the orchestration plan: WAL journal with
    ``synchronous=FULL`` — commit per tick during active roasts (E6-S2)
    without forcing WAL checkpoints; power loss never costs committed
    ticks.
    """

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._history_clock: Callable[[], float] | None = None
        self._history_interval = 0.0
        self._history_owner: _NativeStorage | None = None
        self._close_task: asyncio.Task[None] | None = None
        self._shared_closed_for_epoch = False
        self._storage_token = 0
        self._history_waiting = False
        self._history_receipts: deque[StorageReceipt] = deque(maxlen=128)
        self._unresolved_owner_audits: dict[CommandAuditOwner, dict[str, StorageReceipt]] = {}
        self._history_run_id: str | None = None
        self._history_gap = False
        self._history_prior_unknown = False
        self._history_delayed = False
        self._history_covered = False
        self._history_diagnostics_omitted = 0
        self._history_shutdown_clean = True
        self._connection: aiosqlite.Connection | None = None
        self._last_telemetry_elapsed: dict[str, float] = {}
        self._last_telemetry_d96_state: dict[
            str, tuple[bool | None, PostFcHeatAuthorityState | None, bool]
        ] = {}
        self._bean_profile_write_lock = asyncio.Lock()
        # Set only after a successful initial migration.  A pre-v20 database
        # with no epoch row is not a fresh install: it is ambiguous until a
        # clean process writes its first completion marker.
        self._new_database = False
        self._fault_lease_absence_trusted = False

    def enable_human_storage(self, clock: Callable[[], float], interval: float) -> None:
        """Enable bounded ownership for this HUMAN store composition."""
        if self._history_clock is None:
            self._history_clock = clock
            self._history_interval = interval

    def set_human_history_run(self, run_id: str, *, recovered: bool) -> None:
        """Start the aggregate for the exact run without rebinding native owners."""
        if self._history_run_id != run_id:
            for audit in self._unresolved_owner_audits.values():
                for receipt in audit.values():
                    self._append_history_diagnostic(receipt)
            self._unresolved_owner_audits.clear()
            self._history_run_id = run_id
            self._history_gap = False
            self._history_prior_unknown = recovered
            self._history_delayed = False
            self._history_covered = False

    def human_history_durability(self, run_id: str) -> HumanHistoryDurability:
        """Project committed evidence for the current run without awaiting SQLite."""
        if self._history_clock is None or self._connection is None:
            return HumanHistoryDurability.UNAVAILABLE
        owner = self._history_owner
        if owner is not None and owner.tainted:
            return HumanHistoryDurability.UNAVAILABLE
        if owner is not None and owner.access.writes:
            if owner.receipt.run_id == run_id:
                return HumanHistoryDurability.UNKNOWN
            return HumanHistoryDurability.UNAVAILABLE
        if run_id != self._history_run_id or self._history_prior_unknown:
            return HumanHistoryDurability.UNKNOWN
        if self._history_gap:
            return HumanHistoryDurability.INCOMPLETE
        if not self._history_covered:
            return HumanHistoryDurability.UNKNOWN
        if self._history_delayed:
            return HumanHistoryDurability.DELAYED
        return HumanHistoryDurability.COMPLETE

    def drain_human_storage_receipts(self) -> tuple[StorageReceipt, ...]:
        """Drain completed diagnostics while retaining an unresolved exact owner."""
        completed = tuple(self._history_receipts)
        self._history_receipts.clear()
        if self._history_diagnostics_omitted:
            clock = self._history_clock
            assert clock is not None
            gap = self._new_storage_receipt(
                "diagnostic_backlog_omitted",
                None,
                StorageDeadline.start(clock, self._history_interval),
            )
            completed = (*completed, replace(gap, writer_entered=None))
            self._history_diagnostics_omitted = 0
        retained = tuple(
            receipt
            for audit in self._unresolved_owner_audits.values()
            for receipt in audit.values()
        )
        owner = self._history_owner
        return (*completed, *retained) if owner is None else (*completed, *retained, owner.receipt)

    def note_human_history_pass(self, run_id: str) -> None:
        """Cover the applicable history after a startup or turn completes."""
        if run_id == self._history_run_id:
            self._history_covered = True

    def note_human_history_gap(
        self,
        kind: str,
        run_id: str,
        *,
        detail: str | None = None,
        unverified: bool = False,
    ) -> None:
        """Record a dropped audit item or an exception outside native attribution."""
        caller = current_storage_caller()
        clock = self._history_clock
        if clock is None:
            return
        deadline = (
            caller.deadline
            if caller is not None
            else StorageDeadline.start(clock, self._history_interval)
        )
        receipt = self._new_storage_receipt(kind, run_id, deadline, detail=detail)
        if unverified and run_id == self._history_run_id:
            self._history_prior_unknown = True
        self._record_storage_receipt(
            replace(
                receipt,
                writer_entered=None if unverified else False,
                timely=False,
                settlement=Settlement.UNRESOLVED if unverified else Settlement.VERIFIED_NO_WRITE,
            ),
            missed_write=not unverified,
        )

    @property
    def human_storage_quiescent(self) -> bool:
        """Return whether all admitted SQLite work has verified settlement."""
        return self._history_owner is None and self._history_shutdown_clean

    @property
    def human_storage_enabled(self) -> bool:
        """Return whether the storage ownership gate is enabled."""
        return self._history_clock is not None

    async def settle_human_storage_for_teardown(self) -> bool:
        """Wait within the existing process bound for this exact native owner."""
        owner = self._history_owner
        if owner is not None and owner.task is not None:
            await asyncio.wait({owner.task}, timeout=self._history_interval)
        return self.human_storage_quiescent

    def _new_storage_receipt(
        self,
        kind: str,
        run_id: str | None,
        deadline: StorageDeadline,
        *,
        detail: str | None = None,
    ) -> StorageReceipt:
        caller = current_storage_caller()
        bound = caller is not None and caller.run_id == run_id
        self._storage_token += 1
        return StorageReceipt(
            self._storage_token,
            kind,
            run_id,
            caller.turn if caller and bound else None,
            deadline.expires_at,
            False,
            None,
            Settlement.UNRESOLVED,
            command=caller.command if caller and bound else None,
            detail=detail,
        )

    def _record_storage_receipt(self, receipt: StorageReceipt, *, missed_write: bool) -> None:
        if receipt.run_id is not None and receipt.run_id == self._history_run_id:
            self._history_gap |= missed_write
            if receipt.settlement is Settlement.OBSERVED_COMMITTED:
                self._history_delayed |= receipt.timely is False
        if not self._retain_unresolved_command_audit(receipt):
            self._append_history_diagnostic(receipt)

    def _append_history_diagnostic(self, receipt: StorageReceipt) -> None:
        if len(self._history_receipts) == self._history_receipts.maxlen:
            self._history_diagnostics_omitted += 1
        self._history_receipts.append(receipt)

    def _retain_unresolved_command_audit(self, receipt: StorageReceipt) -> bool:
        command = receipt.command
        if (
            receipt.run_id != self._history_run_id
            or receipt.settlement is not Settlement.UNRESOLVED
            or command is None
            or command.owner is None
            or receipt.kind not in {"record_command", "record_safety_evaluation"}
        ):
            return False
        retained = self._unresolved_owner_audits.setdefault(command.owner, {})
        previous = next(iter(retained.values()), None)
        if previous is not None:
            prior = previous.command
            assert prior is not None
            if prior != command:
                if (command.child_generation, command.command_generation, command.attempt) <= (
                    prior.child_generation,
                    prior.command_generation,
                    prior.attempt,
                ):
                    return False
                for displaced in retained.values():
                    self._append_history_diagnostic(displaced)
                retained.clear()
        displaced = retained.get(receipt.kind)
        if displaced is not None:
            self._append_history_diagnostic(displaced)
        retained[receipt.kind] = receipt
        return True

    def _current_native_storage(self) -> _NativeStorage | None:
        owner = self._history_owner
        if owner is not None and owner.task is asyncio.current_task():
            return owner
        return None

    async def _admit_history(
        self,
        access: _StorageAccess,
        kind: str,
        operation: Callable[[], Awaitable[_T]],
        *,
        run_id: str | None,
        detail: str | None,
    ) -> _T:
        clock = self._history_clock
        if clock is None or self._current_native_storage() is not None:
            return await operation()
        caller = current_storage_caller()
        if caller is not None:
            run_id = run_id or caller.run_id
        deadline = (
            caller.deadline
            if caller is not None
            else StorageDeadline.start(clock, self._history_interval)
        )
        receipt = self._new_storage_receipt(kind, run_id, deadline, detail=detail)
        owner = self._history_owner
        if (
            owner is not None
            and access.writes
            and caller is not None
            and caller.turn is not None
            and not self._history_waiting
            and owner.task is not None
            and not owner.task.done()
            and deadline.remaining() > 0
        ):
            self._history_waiting = True
            try:
                await asyncio.wait({owner.task}, timeout=deadline.remaining())
            except asyncio.CancelledError:
                self._refuse_storage(receipt, access)
                raise
            finally:
                self._history_waiting = False
        remaining = deadline.remaining()
        if (
            self._history_owner is not None
            or self._history_waiting
            or self._close_task is not None
            or remaining <= 0
            or (self._connection is None and kind not in {"initialize", "mark_process_epoch_clean"})
        ):
            self._refuse_storage(receipt, access)
            raise HistoryUnavailable("HUMAN history admission unavailable")
        shared = self._connection
        owner = _NativeStorage(receipt, access, shared)
        self._history_owner = owner
        task = asyncio.create_task(
            self._execute_history(owner, deadline, operation),
            name=f"human-storage-{kind}",
        )
        owner.task = task
        task.add_done_callback(self._observe_storage_exception)
        try:
            done, _ = await asyncio.wait({task}, timeout=remaining)
        except asyncio.CancelledError:
            self._finish_storage_ack(owner, timely=False)
            raise
        timely = bool(done) and deadline.remaining() > 0
        self._finish_storage_ack(owner, timely=timely)
        if not timely:
            raise HistoryUnavailable("HUMAN history deadline elapsed", receipt=owner.receipt)
        try:
            return task.result()
        except aiosqlite.Error as exc:
            raise HistoryUnavailable(
                "HUMAN SQLite operation failed", receipt=owner.receipt
            ) from exc

    def _finish_storage_ack(self, owner: _NativeStorage, *, timely: bool) -> None:
        if owner.receipt.timely is None:
            owner.receipt = replace(owner.receipt, timely=timely)
        self._publish_settled_storage(owner)

    def _publish_settled_storage(self, owner: _NativeStorage) -> None:
        if not owner.settled or owner.tainted or owner.published or owner.receipt.timely is None:
            return
        owner.published = True
        self._record_storage_receipt(
            owner.receipt,
            missed_write=(
                owner.access.writes
                and owner.settlement is not Settlement.OBSERVED_COMMITTED
                and (owner.failed or owner.receipt.timely is False)
            ),
        )

    def _refuse_storage(self, receipt: StorageReceipt, access: _StorageAccess) -> None:
        self._record_storage_receipt(
            replace(receipt, timely=False, settlement=Settlement.VERIFIED_NO_WRITE),
            missed_write=access.writes,
        )

    @staticmethod
    def _observe_storage_exception(task: asyncio.Task[object]) -> None:
        if not task.cancelled():
            task.exception()

    async def _execute_history(
        self,
        owner: _NativeStorage,
        deadline: StorageDeadline,
        operation: Callable[[], Awaitable[_T]],
    ) -> _T:
        failed = True
        try:
            if deadline.remaining() <= 0:
                raise HistoryUnavailable("HUMAN history deadline elapsed before entry")
            if owner.shared is not None and owner.shared.in_transaction:
                owner.tainted = True
                raise HistoryUnavailable("shared history connection has an unowned transaction")
            result = await operation()
            if self._connection is not owner.shared and owner.receipt.kind != "initialize":
                owner.tainted = True
                raise HistoryUnavailable("shared history connection changed during admission")
            failed = False
            return result
        finally:
            writer = owner.writer
            if writer is not None and writer is owner.shared and writer.in_transaction:
                try:
                    await self._rollback_connection(writer)
                except Exception:  # noqa: BLE001 - retain the exact, unverified owner
                    owner.tainted = True
            if owner.opened or owner.commit_ambiguous:
                owner.tainted = True
            if owner.tainted:
                self._history_shutdown_clean = False
            elif owner.settlement is Settlement.UNRESOLVED:
                owner.settlement = Settlement.VERIFIED_NO_WRITE
            owner.receipt = replace(
                owner.receipt,
                settlement=owner.settlement if not owner.tainted else Settlement.UNRESOLVED,
            )
            owner.failed = failed
            owner.settled = True
            if not owner.tainted:
                self._history_owner = None
            self._publish_settled_storage(owner)

    async def _open_connection(self, *, writer: bool = False) -> aiosqlite.Connection:
        if self._history_clock is None:
            return await aiosqlite.connect(self._db_path)
        owner = self._current_native_storage()
        connection = aiosqlite.connect(self._db_path, timeout=self._history_interval)
        if owner is not None:
            owner.opened.add(connection)
            if writer:
                owner.writer = connection
                owner.receipt = replace(
                    owner.receipt,
                    writer_entered=None,
                    writer_connection=id(connection),
                )
        try:
            await connection
        except Exception:
            # Failed connection entry stops aiosqlite's worker before raising.
            if owner is not None:
                owner.opened.discard(connection)
                if writer:
                    owner.receipt = replace(owner.receipt, writer_entered=False)
            raise
        if owner is not None and writer:
            self._bind_writer(owner, connection)
        return connection

    async def _close_connection(self, connection: aiosqlite.Connection) -> None:
        await connection.close()
        owner = self._current_native_storage()
        if owner is not None:
            owner.opened.discard(connection)

    @staticmethod
    def _bind_writer(owner: _NativeStorage, connection: aiosqlite.Connection) -> None:
        owner.writer = connection
        owner.receipt = replace(
            owner.receipt, writer_entered=True, writer_connection=id(connection)
        )

    async def _commit_connection(self, connection: aiosqlite.Connection) -> None:
        owner = self._current_native_storage()
        if owner is None:
            await connection.commit()
            return
        self._bind_writer(owner, connection)
        owner.commit_ambiguous = True
        await connection.commit()
        owner.commit_ambiguous = False
        owner.settlement = Settlement.OBSERVED_COMMITTED

    async def _rollback_connection(self, connection: aiosqlite.Connection) -> None:
        owner = self._current_native_storage()
        can_disprove_commit = (
            connection.in_transaction if owner and owner.commit_ambiguous else True
        )
        await connection.rollback()
        if (
            owner is not None
            and owner.writer is connection
            and can_disprove_commit
            and not connection.in_transaction
        ):
            owner.commit_ambiguous = False
            if owner.settlement is not Settlement.OBSERVED_COMMITTED:
                owner.settlement = Settlement.VERIFIED_NO_WRITE

    def _storage_commit_ambiguous(self) -> bool:
        owner = self._current_native_storage()
        return owner is not None and owner.commit_ambiguous

    def _confirm_storage_commit(self) -> None:
        owner = self._current_native_storage()
        if owner is not None:
            owner.commit_ambiguous = False
            owner.settlement = Settlement.OBSERVED_COMMITTED

    @property
    def db_path(self) -> Path:
        """Path to the SQLite database file."""
        return self._db_path

    @property
    def connection(self) -> aiosqlite.Connection:
        """The live connection (initialize() first)."""
        if self._connection is None:
            raise RuntimeError("store is not initialized")
        owner = self._current_native_storage()
        if (
            owner is not None
            and owner.access is _StorageAccess.SHARED_WRITE
            and owner.writer is None
        ):
            self._bind_writer(owner, self._connection)
        return self._connection

    @_bounded(_StorageAccess.READ)
    async def read_ambient_doctrine_evidence(self, run_id: str) -> AmbientDoctrineEvidence:
        """Read conservative ambient-doctrine evidence without modifying the store.

        This offline/corpus-only full-row read deliberately preserves durable
        insertion order: restart resets process-local ticks, so neither recovery
        nor snapshot chronology can be reconstructed by sorting on tick.
        Historical JSON is untrusted corpus data; parsing occurs in the total
        derivation and fails toward a typed ``not_proven`` result rather than an exception.

        Args:
            run_id: The persisted roast-run identifier.

        Returns:
            The run's retained DEVELOPMENT-snapshot evidence.
        """
        try:
            async with self.connection.execute(
                "SELECT config_json FROM roast_runs WHERE id = ?", (run_id,)
            ) as cursor:
                config_row = await cursor.fetchone()
            async with self.connection.execute(
                "SELECT id, recorded_at_utc, payload_json FROM roast_events"
                " WHERE run_id = ? AND kind = ?"
                " ORDER BY id ASC",
                (run_id, RoastEventKind.RECOVERY_REQUIRED.value),
            ) as cursor:
                recovery_rows = [dict(row) for row in await cursor.fetchall()]
            async with self.connection.execute(
                "SELECT id, tick, recorded_at_utc, agent_phase, raw_state_json"
                " FROM telemetry_snapshots WHERE run_id = ? ORDER BY id ASC",
                (run_id,),
            ) as cursor:
                snapshot_rows = [dict(row) for row in await cursor.fetchall()]
            frozen = (
                None
                if config_row is None
                else FrozenRunConfig.model_validate_json(str(config_row["config_json"]))
            )
            return derive_ambient_doctrine_evidence(
                None if frozen is None else frozen.controller,
                recovery_rows,
                snapshot_rows,
            )
        except Exception:  # noqa: BLE001 - a corrupt historical row is not a read failure
            _log.warning("Ambient doctrine evidence unavailable for run %s", run_id)
            return derive_ambient_doctrine_evidence(None, (), ())

    @_bounded(_StorageAccess.DEDICATED_WRITE)
    async def initialize(self) -> None:
        """Open the database, set durability PRAGMAs, apply migrations."""
        if self._connection is not None:
            return
        connection = await self._open_connection(writer=True)
        # Name-keyed rows everywhere: the read projections map columns by name
        # (``row["col"]``), so adding or reordering a SELECT column never silently
        # shifts a positional ``row[N]`` index into the wrong field (#242). A
        # ``sqlite3.Row`` is still positionally indexable, so the single-column
        # PRAGMA reads below keep using ``row[0]``.
        connection.row_factory = aiosqlite.Row
        try:
            await self._configure_durable_connection(connection)
            async with connection.execute("PRAGMA user_version") as cursor:
                version_row = await cursor.fetchone()
            assert version_row is not None
            async with connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite_%' LIMIT 1"
            ) as cursor:
                application_table = await cursor.fetchone()
            # A version-zero file can still be an interrupted/manual database.
            # Treat only an empty, version-zero file that migrates successfully
            # as a fresh-install provenance proof.
            is_new_database = int(version_row[0]) == 0 and application_table is None
            await self._apply_migrations(connection)
        except BaseException:
            # Never leak the connection (and its worker thread) on a
            # failed open/migration — found when the rollback test hung
            # pytest exit on the leaked aiosqlite thread.
            await self._close_connection(connection)
            raise
        owner = self._current_native_storage()
        if owner is not None:
            owner.opened.discard(connection)
            owner.settlement = Settlement.OBSERVED_COMMITTED
        self._connection = connection
        self._shared_closed_for_epoch = False
        self._new_database = is_new_database
        self._fault_lease_absence_trusted = is_new_database

    async def _configure_durable_connection(self, connection: aiosqlite.Connection) -> None:
        """Apply the store's durability settings to one SQLite connection."""
        async with connection.execute("PRAGMA journal_mode=WAL") as cursor:
            mode_row = await cursor.fetchone()
        if mode_row is None or str(mode_row[0]).lower() != "wal":  # pragma: no cover
            # Environment-dependent path: WAL activation only fails on
            # filesystems that cannot support it (e.g. some NFS mounts);
            # not reproducible on local/CI filesystems.
            raise RuntimeError(
                f"could not activate WAL journal mode (got {mode_row}): "
                "the durability bias requires it"
            )
        await connection.execute("PRAGMA synchronous=FULL")
        await connection.execute("PRAGMA foreign_keys=ON")

    async def _apply_migrations(self, connection: aiosqlite.Connection) -> None:
        async with connection.execute("PRAGMA user_version") as cursor:
            row = await cursor.fetchone()
        assert row is not None  # PRAGMA user_version always returns one row
        version = int(row[0])
        for number, script in enumerate(MIGRATIONS, start=1):
            if version < number:
                # Transaction-opening BEGIN only — trigger bodies use
                # BEGIN…END legitimately (e.g. the v2 immutability triggers).
                if re.search(
                    r"\bBEGIN\s*(;|TRANSACTION|DEFERRED|IMMEDIATE|EXCLUSIVE)",
                    script,
                    re.IGNORECASE,
                ):
                    raise ValueError(
                        f"migration {number} embeds its own transaction — "
                        f"_apply_migrations owns BEGIN/COMMIT"
                    )
                # One explicit transaction per migration: SQLite DDL and
                # PRAGMA user_version are both transactional, so a crash
                # or failure anywhere rolls back to the previous version
                # cleanly — never half-applied DDL with a stale version
                # (review finding, E6-S1 PR). Migration scripts must not
                # contain their own BEGIN/COMMIT.
                owner = self._current_native_storage()
                if owner is not None:
                    owner.commit_ambiguous = True
                await connection.executescript(
                    f"BEGIN;\n{script}\nPRAGMA user_version={number};\nCOMMIT;"
                )
                self._confirm_storage_commit()

    @_bounded(_StorageAccess.READ)
    async def schema_version(self) -> int:
        """The applied schema version (PRAGMA user_version)."""
        async with self.connection.execute("PRAGMA user_version") as cursor:
            row = await cursor.fetchone()
        assert row is not None  # PRAGMA user_version always returns one row
        return int(row[0])

    async def close(self) -> None:
        """Close the store without submitting close over an unresolved worker."""
        if self._connection is None and self._history_owner is None:
            return
        if self._history_clock is None and self._connection is not None:
            await self._connection.close()
            self._connection = None
            return
        if self._history_owner is not None and self._history_owner.task is not None:
            owner = self._history_owner
            task = owner.task
            if task is not None and not task.done():
                done, _ = await asyncio.wait({task}, timeout=self._history_interval)
                if not done:
                    raise HistoryUnavailable("HUMAN storage worker is still pending")
            if owner.opened:
                raise HistoryUnavailable("HUMAN storage connection teardown is unverified")
        if self._connection is None:
            return
        task = self._close_task
        if task is None:
            task = asyncio.create_task(self._connection.close(), name="human-storage-close")
            task.add_done_callback(self._observe_storage_exception)
            self._close_task = task
        done, _ = await asyncio.wait({task}, timeout=self._history_interval)
        if not done:
            self._history_shutdown_clean = False
            raise HistoryUnavailable("HUMAN store close deadline elapsed")
        task.result()
        self._connection = None
        self._close_task = None
        self._shared_closed_for_epoch = self.human_storage_quiescent

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def begin_process_restart_clearance(self, process_id: str) -> RestartClearanceState:
        """Durably create this fresh process's required restart gate.

        A process identifier is minted in memory and never reused.  Therefore a
        prior clean marker can never waive this new process's physical-clearance
        obligation.
        """
        now = _utc_now()
        await self.connection.execute(
            "INSERT INTO process_restart_clearance "
            "(process_id, state, created_at_utc, updated_at_utc) VALUES (?, ?, ?, ?)",
            (process_id, RestartClearanceState.REQUIRED.value, now, now),
        )
        await self._commit_connection(self.connection)
        return RestartClearanceState.REQUIRED

    @_bounded(_StorageAccess.DEDICATED_WRITE)
    async def begin_process_epoch(self, process_id: str) -> bool:
        """Mark a live process unclean and return trusted absent-lease provenance.

        A missing lease is usable as the zero-generation CLOSED baseline only
        for an empty database that initialized successfully, or after the
        immediately preceding process recorded a clean shutdown.  A migration
        from v19 or an interrupted predecessor has no such proof and remains
        UNKNOWN until its fault state is resolved.

        A dedicated connection owns this transaction because the main store
        connection also serves periodic background writes.
        """
        # Preserve the initialized-store guard before connecting: an
        # uninitialized store must not create a database or mint provenance.
        _ = self.connection
        connection = await self._open_connection(writer=True)
        connection.row_factory = aiosqlite.Row
        try:
            await self._configure_durable_connection(connection)
            await connection.execute("BEGIN IMMEDIATE")
            async with connection.execute(
                "SELECT status FROM process_epoch WHERE singleton = 1"
            ) as cursor:
                previous = await cursor.fetchone()
            trusted = self._new_database if previous is None else str(previous["status"]) == "clean"
            await connection.execute(
                "INSERT INTO process_epoch (singleton, process_id, status, updated_at_utc) "
                "VALUES (1, ?, 'unclean', ?) "
                "ON CONFLICT(singleton) DO UPDATE SET process_id=excluded.process_id, "
                "status=excluded.status, updated_at_utc=excluded.updated_at_utc",
                (process_id, _utc_now()),
            )
            await self._commit_connection(connection)
        except BaseException:
            with contextlib.suppress(Exception):
                await self._rollback_connection(connection)
            raise
        finally:
            await self._close_connection(connection)
        self._fault_lease_absence_trusted = trusted
        return trusted

    @_bounded(_StorageAccess.DEDICATED_WRITE)
    async def mark_process_epoch_clean(self, process_id: str) -> bool:
        """CAS this live process's epoch to clean after verified shutdown."""
        if self._history_clock is not None:
            return await self._mark_human_epoch_after_shared_close(process_id)
        cursor = await self.connection.execute(
            "UPDATE process_epoch SET status = 'clean', updated_at_utc = ? "
            "WHERE singleton = 1 AND process_id = ? AND status = 'unclean'",
            (_utc_now(), process_id),
        )
        await self._commit_connection(self.connection)
        return cursor.rowcount == 1

    async def _mark_human_epoch_after_shared_close(self, process_id: str) -> bool:
        if not self._shared_closed_for_epoch or self._connection is not None:
            return False
        connection = await self._open_connection(writer=True)
        matched = False
        try:
            await self._configure_durable_connection(connection)
            async with connection.execute(
                "UPDATE process_epoch SET status = 'clean', updated_at_utc = ? "
                "WHERE singleton = 1 AND process_id = ? AND status = 'unclean' "
                "AND NOT EXISTS (SELECT 1 FROM roast_runs WHERE completed_at_utc IS NULL) "
                "AND EXISTS (SELECT 1 FROM process_restart_clearance "
                "WHERE process_id = ? AND state = ?) "
                "AND NOT EXISTS (SELECT 1 FROM fault_control_lease WHERE status != 'closed') "
                "AND (? OR EXISTS (SELECT 1 FROM fault_control_lease WHERE status = 'closed'))",
                (
                    _utc_now(),
                    process_id,
                    process_id,
                    RestartClearanceState.CLEARED.value,
                    self._fault_lease_absence_trusted,
                ),
            ) as cursor:
                matched = cursor.rowcount == 1
            await self._commit_connection(connection)
        except Exception:
            with contextlib.suppress(Exception):
                await self._rollback_connection(connection)
            if not self._storage_commit_ambiguous() or not matched:
                raise
        finally:
            await self._close_connection(connection)
        if not self._storage_commit_ambiguous():
            return matched
        # The exact current process CAS is the only final-marker writer. A
        # separate connection supplies proof if its COMMIT acknowledgement failed.
        verification = await self._open_connection()
        try:
            async with verification.execute(
                "SELECT status FROM process_epoch WHERE singleton = 1 AND process_id = ?",
                (process_id,),
            ) as cursor:
                row = await cursor.fetchone()
            if row is not None and row[0] == "clean":
                self._confirm_storage_commit()
                return True
            return False
        finally:
            await self._close_connection(verification)

    @_bounded(_StorageAccess.READ)
    async def read_process_restart_clearance(self, process_id: str) -> RestartClearanceState:
        """Read this process's durable restart gate, failing closed if absent."""
        async with self.connection.execute(
            "SELECT state FROM process_restart_clearance WHERE process_id = ?", (process_id,)
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return RestartClearanceState.UNKNOWN
        try:
            return RestartClearanceState(str(row["state"]))
        except ValueError:
            return RestartClearanceState.UNKNOWN

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def confirm_process_restart_clearance(self, process_id: str) -> bool:
        """CAS the current process gate from required to cleared."""
        cursor = await self.connection.execute(
            "UPDATE process_restart_clearance SET state = ?, updated_at_utc = ? "
            "WHERE process_id = ? AND state = ? "
            "AND NOT EXISTS (SELECT 1 FROM start_attempt_hold)",
            (
                RestartClearanceState.CLEARED.value,
                _utc_now(),
                process_id,
                RestartClearanceState.REQUIRED.value,
            ),
        )
        await self._commit_connection(self.connection)
        return cursor.rowcount == 1

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def confirm_process_closure_only_clearance(self, process_id: str) -> bool:
        """CAS this fresh process gate from required to D216 closure-only."""
        cursor = await self.connection.execute(
            "UPDATE process_restart_clearance SET state = ?, updated_at_utc = ? "
            "WHERE process_id = ? AND state = ?",
            (
                RestartClearanceState.CLOSURE_ONLY.value,
                _utc_now(),
                process_id,
                RestartClearanceState.REQUIRED.value,
            ),
        )
        await self._commit_connection(self.connection)
        return cursor.rowcount == 1

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def mark_process_restart_clearance_unknown(self, process_id: str) -> None:
        """Fence an uncertain process-clearance transition durably."""
        await self.connection.execute(
            "UPDATE process_restart_clearance SET state = ?, updated_at_utc = ? "
            "WHERE process_id = ?",
            (RestartClearanceState.UNKNOWN.value, _utc_now(), process_id),
        )
        await self._commit_connection(self.connection)

    @_bounded(_StorageAccess.DEDICATED_WRITE)
    async def end_closure_only_recovered_run(
        self,
        *,
        process_id: str,
        run_id: str,
        expected_lease: FaultControlLease,
    ) -> bool:
        """Atomically end one D216 recovered run under its exact closed lease.

        The dedicated transaction changes the recovered history, immutable
        operator audit, and process gate together. It does not issue MCP
        commands or export roast logs.
        """
        connection = await self._open_connection(writer=True)
        connection.row_factory = aiosqlite.Row
        try:
            await self._configure_durable_connection(connection)
            await connection.execute("BEGIN IMMEDIATE")
            async with connection.execute(
                "SELECT state FROM process_restart_clearance WHERE process_id = ?",
                (process_id,),
            ) as cursor:
                clearance = await cursor.fetchone()
            lease = await self._read_fault_control_lease_from_connection(connection)
            if (
                clearance is None
                or str(clearance["state"]) != RestartClearanceState.CLOSURE_ONLY.value
                or lease != expected_lease
                or lease.status is not FaultLeaseStatus.CLOSED
            ):
                await self._rollback_connection(connection)
                return False
            now = _utc_now()
            updated_run = await connection.execute(
                "UPDATE roast_runs SET completed_at_utc = ?, outcome = 'aborted', "
                "agent_phase = ?, updated_at_utc = ? WHERE id = ? "
                "AND completed_at_utc IS NULL AND agent_phase = ?",
                (
                    now,
                    RoastPhase.COMPLETE.value,
                    now,
                    run_id,
                    RoastPhase.OPERATOR_RECOVERY_REQUIRED.value,
                ),
            )
            if updated_run.rowcount != 1:
                await self._rollback_connection(connection)
                return False
            payload = json.dumps(
                {"closure_only": "confirmed", "lease_generation": lease.generation},
                sort_keys=True,
            )
            audit = await connection.execute(
                "INSERT INTO operator_actions (run_id, action, payload_json, result, "
                "recorded_at_utc) VALUES (?, ?, ?, ?, ?)",
                (run_id, OperatorAction.END_RECOVERED_RUN.value, payload, "accepted", now),
            )
            if audit.rowcount != 1:
                await self._rollback_connection(connection)
                return False
            reset_gate = await connection.execute(
                "UPDATE process_restart_clearance SET state = ?, updated_at_utc = ? "
                "WHERE process_id = ? AND state = ?",
                (
                    RestartClearanceState.REQUIRED.value,
                    now,
                    process_id,
                    RestartClearanceState.CLOSURE_ONLY.value,
                ),
            )
            if reset_gate.rowcount != 1:
                await self._rollback_connection(connection)
                return False
            await self._commit_connection(connection)
        except BaseException as exc:
            with contextlib.suppress(Exception):
                await self._rollback_connection(connection)
            if not isinstance(exc, Exception) or not self._storage_commit_ambiguous():
                raise
        finally:
            await self._close_connection(connection)
        verified = await self.closure_only_end_postcondition(
            process_id=process_id,
            run_id=run_id,
            lease_generation=expected_lease.generation,
        )
        if verified:
            self._confirm_storage_commit()
        return verified

    @_bounded(_StorageAccess.INDEPENDENT_READ)
    async def closure_only_end_postcondition(
        self, *, process_id: str, run_id: str, lease_generation: int
    ) -> bool:
        """Prove the exact durable D216 terminal state after an uncertain commit."""
        connection: aiosqlite.Connection | None = None
        try:
            connection = await self._open_connection()
            connection.row_factory = aiosqlite.Row
            await self._configure_durable_connection(connection)
            async with connection.execute(
                "SELECT outcome, agent_phase, completed_at_utc FROM roast_runs WHERE id = ?",
                (run_id,),
            ) as cursor:
                run = await cursor.fetchone()
            async with connection.execute(
                "SELECT state FROM process_restart_clearance WHERE process_id = ?",
                (process_id,),
            ) as cursor:
                clearance = await cursor.fetchone()
            payload = json.dumps(
                {"closure_only": "confirmed", "lease_generation": lease_generation},
                sort_keys=True,
            )
            async with connection.execute(
                "SELECT 1 FROM operator_actions WHERE run_id = ? AND action = ? "
                "AND result = ? AND payload_json = ? LIMIT 1",
                (run_id, OperatorAction.END_RECOVERED_RUN.value, "accepted", payload),
            ) as cursor:
                audit = await cursor.fetchone()
            return (
                run is not None
                and str(run["outcome"]) == "aborted"
                and str(run["agent_phase"]) == RoastPhase.COMPLETE.value
                and run["completed_at_utc"] is not None
                and clearance is not None
                and str(clearance["state"]) == RestartClearanceState.REQUIRED.value
                and audit is not None
            )
        except Exception:  # noqa: BLE001 - unreadable state is not proof
            return False
        finally:
            if connection is not None:
                await self._close_connection(connection)

    @_bounded(_StorageAccess.INDEPENDENT_READ)
    async def read_start_attempt_hold(self) -> StartAttemptHoldRead:
        """Read one validated committed snapshot; unreadable evidence is UNKNOWN.

        Never use the shared connection: an uncommitted deletion there must
        not admit Start. The bounded route may raise HistoryUnavailable before
        entering this body; callers must also fail closed at that boundary.
        """
        unknown = StartAttemptHoldRead(StartAttemptHoldState.UNKNOWN)
        connection: aiosqlite.Connection | None = None
        try:
            connection = await self._open_connection()
            connection.row_factory = aiosqlite.Row
            await self._configure_durable_connection(connection)
            await connection.execute("BEGIN")
            return await self._read_start_hold_snapshot(connection)
        except Exception:  # noqa: BLE001 - malformed or absent evidence is not clearance
            return unknown
        finally:
            if connection is not None:
                await self._close_connection(connection)

    async def _read_start_hold_snapshot(
        self,
        connection: aiosqlite.Connection,
    ) -> StartAttemptHoldRead:
        unknown = StartAttemptHoldRead(StartAttemptHoldState.UNKNOWN)

        async with connection.execute("SELECT * FROM start_attempt_hold LIMIT 2") as cursor:
            expected = (
                "singleton",
                "attempt_key",
                "run_id",
                "process_id",
                "child_epoch",
                "fault_lease_generation",
                "created_at_utc",
            )
            if tuple(col[0] for col in cursor.description) != expected:
                return unknown
            rows = list(await cursor.fetchmany(2))
        if not rows:
            return StartAttemptHoldRead(StartAttemptHoldState.CLEAR)
        if len(rows) != 1:
            return unknown
        row = rows[0]
        if type(row["singleton"]) is not int or row["singleton"] != 1:
            return unknown
        for key in ("attempt_key", "run_id", "process_id"):
            if type(row[key]) is not str or re.fullmatch(r"[0-9a-f]{32}", row[key]) is None:
                return unknown
        for key, minimum in (("child_epoch", 1), ("fault_lease_generation", 0)):
            if type(row[key]) is not int or row[key] < minimum:
                return unknown
        if type(row["created_at_utc"]) is not str:
            return unknown
        created_at = datetime.fromisoformat(row["created_at_utc"])
        if created_at.tzinfo is None or created_at.utcoffset() != timedelta(0):
            return unknown
        async with connection.execute(
            "SELECT 1 FROM roast_runs WHERE id = ?", (row["run_id"],)
        ) as cursor:
            if await cursor.fetchone() is None:
                return unknown
        return StartAttemptHoldRead(
            StartAttemptHoldState.HELD,
            StartAttemptHold(
                attempt_key=row["attempt_key"],
                run_id=row["run_id"],
                process_id=row["process_id"],
                child_epoch=row["child_epoch"],
                fault_lease_generation=row["fault_lease_generation"],
                created_at_utc=created_at,
            ),
        )

    @staticmethod
    def _validate_start_hold(hold: StartAttemptHold) -> None:
        if type(hold) is not StartAttemptHold:
            raise ValueError("expected exact Start hold snapshot")
        for value in (hold.attempt_key, hold.run_id, hold.process_id):
            if type(value) is not str or re.fullmatch(r"[0-9a-f]{32}", value) is None:
                raise ValueError("invalid Start hold identity")
        for value, minimum in ((hold.child_epoch, 1), (hold.fault_lease_generation, 0)):
            if type(value) is not int or not minimum <= value <= 9223372036854775807:
                raise ValueError("invalid Start hold generation")
        timestamp = hold.created_at_utc
        if (
            type(timestamp) is not datetime
            or timestamp.tzinfo is None
            or timestamp.utcoffset() != timedelta(0)
        ):
            raise ValueError("Start hold timestamp must be UTC")

    async def install_start_attempt_hold(self, hold: StartAttemptHold) -> StartHoldInstallOutcome:
        """Install one HUMAN-only hold, with exact committed readback.

        ValueError rejects malformed input before admission. HistoryUnavailable
        reports bounded admission/deadline refusal; cancellation propagates.
        PRECONDITION_REJECTED means no write; INDETERMINATE grants no send
        eligibility, even when later evidence proves a durable installation.
        """
        self._validate_start_hold(hold)
        if not self.human_storage_enabled:
            return StartHoldInstallOutcome.PRECONDITION_REJECTED
        result = await self._change_start_hold(hold=hold, disposition=None, session_id=None)
        return StartHoldInstallOutcome(result)

    async def settle_start_attempt_hold(
        self,
        hold: StartAttemptHold,
        *,
        disposition: StartHoldDisposition,
        session_id: str | None = None,
    ) -> StartHoldSettlementOutcome:
        """Delete only an exact HUMAN hold under a proven terminal disposition.

        ACCEPTED_SESSION requires the exact lowercase 32-hex session identity;
        NON_ENTRY carries no session. The application owns that proof. Neither
        historical settlement nor INDETERMINATE grants current Start permission.
        ValueError, HistoryUnavailable and cancellation retain their meanings.
        """
        self._validate_start_hold(hold)
        if (
            type(disposition) is not StartHoldDisposition
            or (disposition is StartHoldDisposition.NON_ENTRY and session_id is not None)
            or (
                disposition is StartHoldDisposition.ACCEPTED_SESSION
                and (
                    type(session_id) is not str or re.fullmatch(r"[0-9a-f]{32}", session_id) is None
                )
            )
        ):
            raise ValueError("invalid Start hold settlement disposition")
        if not self.human_storage_enabled:
            return StartHoldSettlementOutcome.PRECONDITION_REJECTED
        result = await self._change_start_hold(
            hold=hold,
            disposition=disposition,
            session_id=session_id,
        )
        return StartHoldSettlementOutcome(result)

    @staticmethod
    def _start_hold_values(hold: StartAttemptHold, raw_timestamp: str) -> tuple[object, ...]:
        return (
            hold.attempt_key,
            hold.run_id,
            hold.process_id,
            hold.child_epoch,
            hold.fault_lease_generation,
            raw_timestamp,
        )

    @staticmethod
    def _start_hold_marker(
        hold: StartAttemptHold,
        raw_timestamp: str,
        disposition: StartHoldDisposition,
        session_id: str | None,
    ) -> str:
        return json.dumps(
            dict(
                zip(
                    (
                        "attempt_key",
                        "run_id",
                        "process_id",
                        "child_epoch",
                        "fault_lease_generation",
                        "created_at_utc",
                        "disposition",
                        "session_id",
                    ),
                    (
                        *RoastStore._start_hold_values(hold, raw_timestamp),
                        disposition.value,
                        session_id,
                    ),
                    strict=True,
                )
            ),
            sort_keys=True,
            separators=(",", ":"),
        )

    async def _start_hold_markers(
        self,
        connection: aiosqlite.Connection,
        hold: StartAttemptHold,
    ) -> list[str] | None:
        # A malformed marker cannot be trusted to identify its own attempt.
        async with connection.execute(
            "SELECT run_id, payload_json, result FROM operator_actions "
            "WHERE action = 'start_attempt_hold_settled' AND ("
            "run_id = ? OR NOT json_valid(payload_json) OR "
            "CASE WHEN json_valid(payload_json) THEN "
            "json_extract(payload_json, '$.attempt_key') IS NULL OR "
            "json_extract(payload_json, '$.run_id') IS NULL OR "
            "json_extract(payload_json, '$.attempt_key') = ? OR "
            "json_extract(payload_json, '$.run_id') = ? ELSE 1 END) LIMIT 2",
            (hold.run_id, hold.attempt_key, hold.run_id),
        ) as cursor:
            rows = list(await cursor.fetchall())
        matches: list[str] = []
        for row in rows:
            try:
                payload = json.loads(row["payload_json"])
                candidate = StartAttemptHold(
                    payload["attempt_key"],
                    payload["run_id"],
                    payload["process_id"],
                    payload["child_epoch"],
                    payload["fault_lease_generation"],
                    datetime.fromisoformat(payload["created_at_utc"]),
                )
                self._validate_start_hold(candidate)
                disposition = StartHoldDisposition(payload["disposition"])
                session = payload["session_id"]
                if (
                    row["result"] != "accepted"
                    or row["run_id"] != candidate.run_id
                    or (disposition is StartHoldDisposition.NON_ENTRY and session is not None)
                    or (
                        disposition is StartHoldDisposition.ACCEPTED_SESSION
                        and (
                            type(session) is not str
                            or re.fullmatch(r"[0-9a-f]{32}", session) is None
                        )
                    )
                    or self._start_hold_marker(
                        candidate, payload["created_at_utc"], disposition, session
                    )
                    != row["payload_json"]
                ):
                    return None
                # SQL selects matching identities; canonical validation above proves
                # those identities agree with the audit row and parsed payload.
                matches.append(row["payload_json"])
            except (ValueError, TypeError, KeyError):
                return None
        return matches

    async def _start_hold_epoch_matches(
        self,
        connection: aiosqlite.Connection,
        hold: StartAttemptHold,
    ) -> bool:
        lease = await self._read_fault_control_lease_from_connection(connection)
        async with connection.execute(
            "SELECT 1 FROM process_epoch WHERE singleton = 1 AND process_id = ? "
            "AND status = 'unclean'",
            (hold.process_id,),
        ) as cursor:
            epoch = await cursor.fetchone()
        return (
            epoch is not None
            and lease.status is FaultLeaseStatus.CLOSED
            and lease.generation == hold.fault_lease_generation
        )

    @_bounded(_StorageAccess.DEDICATED_WRITE)
    async def _change_start_hold(
        self,
        *,
        hold: StartAttemptHold,
        disposition: StartHoldDisposition | None,
        session_id: str | None,
    ) -> str:
        connection: aiosqlite.Connection | None = None
        committed = False
        ambiguous = False
        close_failed = False
        outcome = "indeterminate"
        raw_timestamp = hold.created_at_utc.isoformat()
        marker: str | None = None
        try:
            connection = await self._open_connection(writer=True)
            connection.row_factory = aiosqlite.Row
            await self._configure_durable_connection(connection)
            await connection.execute("BEGIN IMMEDIATE")
            markers = await self._start_hold_markers(connection, hold)
            valid = markers == [] and await self._start_hold_epoch_matches(connection, hold)
            if disposition is None:
                async with connection.execute("SELECT 1 FROM start_attempt_hold") as cursor:
                    valid = valid and await cursor.fetchone() is None
                async with connection.execute(
                    "SELECT id, agent_phase, outcome FROM roast_runs "
                    "WHERE completed_at_utc IS NULL LIMIT 2"
                ) as cursor:
                    runs = list(await cursor.fetchall())
                async with connection.execute(
                    "SELECT 1 FROM process_restart_clearance WHERE process_id = ? AND state = ?",
                    (hold.process_id, RestartClearanceState.CLEARED.value),
                ) as cursor:
                    valid = valid and await cursor.fetchone() is not None
                valid = (
                    valid
                    and len(runs) == 1
                    and (
                        runs[0]["id"] == hold.run_id
                        and runs[0]["agent_phase"] == RoastPhase.STARTING.value
                        and runs[0]["outcome"] is None
                    )
                )
            else:
                # Preserve the exact stored spelling, including UTC offsets and precision.
                read = await self._read_start_hold_snapshot(connection)
                async with connection.execute("SELECT * FROM start_attempt_hold") as cursor:
                    rows = list(await cursor.fetchall())
                valid = valid and read.record == hold and len(rows) == 1
                if valid:
                    raw_timestamp = rows[0]["created_at_utc"]
                    valid = tuple(rows[0]) == (1, *self._start_hold_values(hold, raw_timestamp))
                    marker = self._start_hold_marker(hold, raw_timestamp, disposition, session_id)
            if not valid:
                await self._rollback_connection(connection)
                outcome = "precondition_rejected"
            else:
                values = self._start_hold_values(hold, raw_timestamp)
                if disposition is None:
                    await connection.execute(
                        "INSERT INTO start_attempt_hold VALUES (1, ?, ?, ?, ?, ?, ?)",
                        values,
                    )
                else:
                    deleted = await connection.execute(
                        "DELETE FROM start_attempt_hold WHERE singleton = 1 AND attempt_key = ? "
                        "AND run_id = ? AND process_id = ? AND child_epoch = ? "
                        "AND fault_lease_generation = ? AND created_at_utc = ?",
                        values,
                    )
                    if deleted.rowcount != 1:
                        raise ValueError("exact Start hold deletion failed")
                    await connection.execute(
                        "INSERT INTO operator_actions "
                        "(run_id, action, payload_json, result, recorded_at_utc) "
                        "VALUES (?, 'start_attempt_hold_settled', ?, 'accepted', ?)",
                        (hold.run_id, marker, _utc_now()),
                    )
                await self._commit_connection(connection)
                committed = True
        except BaseException as exc:
            ambiguous = self._storage_commit_ambiguous()
            if connection is not None:
                with contextlib.suppress(Exception):
                    await self._rollback_connection(connection)
            if not isinstance(exc, Exception):
                raise
        finally:
            if connection is not None:
                try:
                    await self._close_connection(connection)
                except Exception:  # noqa: BLE001 - clean close is required for success
                    close_failed = True
        if close_failed or not (committed or ambiguous):
            return outcome
        # This read stays inside the original owner and deadline, never re-admits.
        try:
            verified = await self._start_hold_postcondition(hold, raw_timestamp, marker)
        except Exception:  # noqa: BLE001 - read/close failure cannot grant success
            return "indeterminate"
        if verified:
            self._confirm_storage_commit()
        if verified and committed and not ambiguous:
            return "installed_verified" if disposition is None else "settled_verified"
        return "indeterminate"

    async def _start_hold_postcondition(
        self,
        hold: StartAttemptHold,
        raw_timestamp: str,
        marker: str | None,
    ) -> bool:
        connection: aiosqlite.Connection | None = None
        try:
            connection = await self._open_connection()
            connection.row_factory = aiosqlite.Row
            await self._configure_durable_connection(connection)
            await connection.execute("BEGIN")
            async with connection.execute("SELECT * FROM start_attempt_hold") as cursor:
                rows = list(await cursor.fetchall())
            markers = await self._start_hold_markers(connection, hold)
            if marker is None:
                return (
                    markers == []
                    and len(rows) == 1
                    and tuple(rows[0]) == (1, *self._start_hold_values(hold, raw_timestamp))
                    and (await self._read_start_hold_snapshot(connection)).record == hold
                )
            return not rows and markers == [marker]
        except Exception:  # noqa: BLE001 - malformed postconditions never grant success
            return False
        finally:
            if connection is not None:
                await self._close_connection(connection)

    @_bounded(_StorageAccess.READ)
    async def read_fault_control_lease(self) -> FaultControlLease:
        """Read the current lease, classifying unproven absence as UNKNOWN."""
        return await self._read_fault_control_lease_from_connection(self.connection)

    @_bounded(_StorageAccess.READ)
    async def probe_fault_control_lease_absence(self) -> FaultControlLeaseAbsence:
        """Classify whether the singleton lease row is durably absent.

        This deliberately does not project a :class:`FaultControlLease`:
        generation-zero ``UNKNOWN`` is ambiguous between an absent row and a
        failed read, while D220 may admit only an actually readable, absent,
        untrusted row.
        """
        try:
            return await self._probe_fault_control_lease_absence_from_connection(
                self.connection,
                absence_trusted=self._fault_lease_absence_trusted,
            )
        except Exception:  # noqa: BLE001 - unreadable evidence never grants admission
            return FaultControlLeaseAbsence.UNREADABLE

    async def _probe_fault_control_lease_absence_from_connection(
        self,
        connection: aiosqlite.Connection,
        *,
        absence_trusted: bool,
    ) -> FaultControlLeaseAbsence:
        """Probe the singleton row on one connection without projecting it."""
        async with connection.execute(
            "SELECT 1 FROM fault_control_lease WHERE singleton = 1"
        ) as cursor:
            row = await cursor.fetchone()
        if row is not None:
            return FaultControlLeaseAbsence.PRESENT
        return (
            FaultControlLeaseAbsence.ABSENT_TRUSTED
            if absence_trusted
            else FaultControlLeaseAbsence.ABSENT_UNTRUSTED
        )

    @_bounded(_StorageAccess.DEDICATED_WRITE)
    async def initialize_missing_fault_control_safety_record(
        self,
        *,
        process_id: str,
        generation: int,
        operation_id: str,
    ) -> bool:
        """Atomically insert D220's first audited CLOSED safety record.

        The service owns all process/child/e-stop admission fences. SQLite
        proves only durable premises: this exact unclean process epoch, its
        required restart gate, no active run, and an actually absent untrusted
        singleton. The insert is intentionally never an upsert.
        """
        if generation < 1:
            raise ValueError("D220 baseline generation must be positive")
        connection = await self._open_connection(writer=True)
        connection.row_factory = aiosqlite.Row
        try:
            await self._configure_durable_connection(connection)
            await connection.execute("BEGIN IMMEDIATE")
            async with connection.execute("SELECT 1 FROM start_attempt_hold LIMIT 1") as cursor:
                if await cursor.fetchone() is not None:
                    await self._rollback_connection(connection)
                    return False
            absence = await self._probe_fault_control_lease_absence_from_connection(
                connection,
                absence_trusted=self._fault_lease_absence_trusted,
            )
            if absence is not FaultControlLeaseAbsence.ABSENT_UNTRUSTED:
                await self._rollback_connection(connection)
                return False
            async with connection.execute(
                "SELECT 1 FROM process_epoch WHERE singleton = 1 "
                "AND process_id = ? AND status = 'unclean'",
                (process_id,),
            ) as cursor:
                epoch = await cursor.fetchone()
            async with connection.execute(
                "SELECT 1 FROM process_restart_clearance WHERE process_id = ? AND state = ?",
                (process_id, RestartClearanceState.REQUIRED.value),
            ) as cursor:
                clearance = await cursor.fetchone()
            async with connection.execute(
                "SELECT 1 FROM roast_runs WHERE completed_at_utc IS NULL LIMIT 1"
            ) as cursor:
                active = await cursor.fetchone()
            if epoch is None or clearance is None or active is not None:
                await self._rollback_connection(connection)
                return False
            # A generation is a durable server operation identity, not merely
            # a value available while this singleton happens to be absent.
            # Refuse reuse inside the same write transaction so a stale
            # process can never attach a second baseline to an old audit.
            if (
                await self._missing_fault_control_safety_record_audit_count(connection, generation)
                != 0
            ):
                await self._rollback_connection(connection)
                return False
            now = _utc_now()
            await connection.execute(
                "INSERT INTO fault_control_lease "
                "(singleton, run_id, mcp_session_id, generation, status, updated_at_utc) "
                "VALUES (1, NULL, NULL, ?, ?, ?)",
                (generation, FaultLeaseStatus.CLOSED.value, now),
            )
            payload = self._fault_control_safety_record_payload(generation, operation_id)
            await connection.execute(
                "INSERT INTO operator_actions "
                "(run_id, action, payload_json, result, recorded_at_utc) "
                "VALUES (NULL, ?, ?, 'accepted', ?)",
                (OperatorAction.INITIALIZE_SAFETY_RECORD.value, payload, now),
            )
            await self._commit_connection(connection)
        except BaseException as exc:
            with contextlib.suppress(Exception):
                await self._rollback_connection(connection)
            if not isinstance(exc, Exception) or not self._storage_commit_ambiguous():
                raise
        finally:
            await self._close_connection(connection)
        verified = await self.verify_missing_fault_control_safety_record(
            process_id=process_id,
            generation=generation,
            operation_id=operation_id,
        )
        if verified:
            self._confirm_storage_commit()
        return verified

    @_bounded(_StorageAccess.INDEPENDENT_READ)
    async def verify_missing_fault_control_safety_record(
        self,
        *,
        process_id: str,
        generation: int,
        operation_id: str,
    ) -> bool:
        """Prove the exact D220 baseline and its unique matching audit."""
        connection: aiosqlite.Connection | None = None
        try:
            connection = await self._open_connection()
            connection.row_factory = aiosqlite.Row
            await self._configure_durable_connection(connection)
            await connection.execute("BEGIN")
            async with connection.execute(
                "SELECT run_id, mcp_session_id, generation, status FROM fault_control_lease "
                "WHERE singleton = 1"
            ) as cursor:
                lease = await cursor.fetchone()
            async with connection.execute(
                "SELECT 1 FROM process_epoch WHERE singleton = 1 "
                "AND process_id = ? AND status = 'unclean'",
                (process_id,),
            ) as cursor:
                epoch = await cursor.fetchone()
            async with connection.execute(
                "SELECT 1 FROM process_restart_clearance WHERE process_id = ? AND state = ?",
                (process_id, RestartClearanceState.REQUIRED.value),
            ) as cursor:
                clearance = await cursor.fetchone()
            async with connection.execute(
                "SELECT 1 FROM roast_runs WHERE completed_at_utc IS NULL LIMIT 1"
            ) as cursor:
                active = await cursor.fetchone()
            return (
                lease is not None
                and lease["run_id"] is None
                and lease["mcp_session_id"] is None
                and int(lease["generation"]) == generation
                and str(lease["status"]) == FaultLeaseStatus.CLOSED.value
                and epoch is not None
                and clearance is not None
                and active is None
                and await self._has_confirmed_missing_fault_control_safety_record(
                    connection, generation, operation_id
                )
                and await self._has_any_confirmed_missing_fault_control_safety_record(
                    connection, generation
                )
            )
        except Exception:  # noqa: BLE001 - unreadable postcondition is not proof
            return False
        finally:
            if connection is not None:
                with contextlib.suppress(Exception):
                    await self._rollback_connection(connection)
                await self._close_connection(connection)

    @staticmethod
    def _fault_control_safety_record_payload(generation: int, operation_id: str) -> str:
        """Render the canonical D220 baseline-audit payload."""
        return json.dumps(
            {"baseline": "initialised", "generation": generation, "operation_id": operation_id},
            sort_keys=True,
        )

    async def _has_confirmed_missing_fault_control_safety_record(
        self,
        connection: aiosqlite.Connection,
        generation: int,
        operation_id: str,
    ) -> bool:
        """Return whether exactly one matching null-run D220 audit exists."""
        payload = self._fault_control_safety_record_payload(generation, operation_id)
        async with connection.execute(
            "SELECT COUNT(*) FROM operator_actions WHERE run_id IS NULL AND action = ? "
            "AND result = 'accepted' AND payload_json = ?",
            (OperatorAction.INITIALIZE_SAFETY_RECORD.value, payload),
        ) as cursor:
            row = await cursor.fetchone()
        return row is not None and int(row[0]) == 1

    async def _has_any_confirmed_missing_fault_control_safety_record(
        self, connection: aiosqlite.Connection, generation: int
    ) -> bool:
        """Return whether exactly one well-formed D220 audit proves this generation."""
        return (
            await self._missing_fault_control_safety_record_audit_count(connection, generation) == 1
        )

    async def _missing_fault_control_safety_record_audit_count(
        self, connection: aiosqlite.Connection, generation: int
    ) -> int:
        """Count canonical null-run D220 audits for one durable generation."""
        async with connection.execute(
            "SELECT payload_json FROM operator_actions WHERE run_id IS NULL AND action = ? "
            "AND result = 'accepted'",
            (OperatorAction.INITIALIZE_SAFETY_RECORD.value,),
        ) as cursor:
            rows = await cursor.fetchall()
        matching = 0
        for row in rows:
            payload = row["payload_json"]
            if not isinstance(payload, str):
                continue
            try:
                decoded_value = json.loads(payload)
            except json.JSONDecodeError:
                continue
            if not isinstance(decoded_value, dict):
                continue
            decoded = cast("dict[str, object]", decoded_value)
            audit_generation = decoded.get("generation")
            operation_id = decoded.get("operation_id")
            if (
                set(decoded) == {"baseline", "generation", "operation_id"}
                and decoded.get("baseline") == "initialised"
                and type(audit_generation) is int
                and audit_generation == generation
                and isinstance(operation_id, str)
                and payload == self._fault_control_safety_record_payload(generation, operation_id)
            ):
                matching += 1
        return matching

    @staticmethod
    def _stranded_fault_retirement_payload(
        generation: int, mcp_session_id: str, operation_id: str, process_id: str
    ) -> str:
        """Render the canonical D225 stranded-fault retirement audit payload."""
        return json.dumps(
            {
                "generation": generation,
                "mcp_session_id": mcp_session_id,
                "operation_id": operation_id,
                "process_id": process_id,
                "retirement": "operator_attested",
            },
            sort_keys=True,
        )

    @classmethod
    def _parse_stranded_fault_retirement_payload(cls, payload: object) -> dict[str, object] | None:
        """Return one canonical D225 audit payload, or ``None`` if malformed."""
        if not isinstance(payload, str):
            return None
        try:
            decoded_value = json.loads(payload)
        except json.JSONDecodeError:
            return None
        if not isinstance(decoded_value, dict):
            return None
        decoded = cast("dict[str, object]", decoded_value)
        generation = decoded.get("generation")
        session_id = decoded.get("mcp_session_id")
        operation_id = decoded.get("operation_id")
        process_id = decoded.get("process_id")
        if (
            set(decoded)
            != {"generation", "mcp_session_id", "operation_id", "process_id", "retirement"}
            or decoded.get("retirement") != "operator_attested"
            or type(generation) is not int
            or generation < 1
            or not isinstance(session_id, str)
            or not session_id
            or not isinstance(operation_id, str)
            or re.fullmatch(r"[0-9a-f]{32}", operation_id) is None
            or not isinstance(process_id, str)
            or re.fullmatch(r"[0-9a-f]{32}", process_id) is None
        ):
            return None
        canonical = cls._stranded_fault_retirement_payload(
            generation, session_id, operation_id, process_id
        )
        return decoded if payload == canonical else None

    async def _accepted_stranded_fault_retirement_payloads(
        self, connection: aiosqlite.Connection, run_id: str
    ) -> list[object]:
        """Read accepted D225 audit payloads for one run without classifying them."""
        async with connection.execute(
            "SELECT payload_json FROM operator_actions WHERE action = ? AND run_id = ? "
            "AND result = 'accepted'",
            (OperatorAction.RETIRE_STRANDED_FAULT.value, run_id),
        ) as cursor:
            rows = await cursor.fetchall()
        return [row["payload_json"] for row in rows]

    async def _classify_run_bound_closed_lease(
        self,
        connection: aiosqlite.Connection,
        run_id: str,
        generation: int,
        session_id: str | None,
    ) -> FaultLeaseClosureProvenance | None:
        """Classify the closed run-bound lease proof grammar from D212 and D225."""
        legacy = await self._has_confirmed_fault_control_close(connection, run_id, generation)
        malformed_count = 0
        same_generation: list[dict[str, object]] = []
        for payload in await self._accepted_stranded_fault_retirement_payloads(connection, run_id):
            decoded = self._parse_stranded_fault_retirement_payload(payload)
            if decoded is None:
                malformed_count += 1
                continue
            if decoded["generation"] == generation:
                same_generation.append(decoded)
        matches = (
            []
            if session_id is None
            else [entry for entry in same_generation if entry["mcp_session_id"] == session_id]
        )
        match_count = len(matches)
        mismatch_count = len(same_generation) - match_count
        if malformed_count > 0 or mismatch_count > 0:
            return None
        if legacy and match_count >= 1:
            return None
        if legacy:
            return FaultLeaseClosureProvenance.EXACT_SESSION_SAFE_ZERO
        if match_count == 1:
            return FaultLeaseClosureProvenance.OPERATOR_ATTESTED_RETIREMENT
        return None

    async def _has_accepted_stranded_fault_retirement_generation(
        self, connection: aiosqlite.Connection, run_id: str, generation: int
    ) -> bool:
        """Return whether any accepted D225 row decodes to this generation."""
        for payload in await self._accepted_stranded_fault_retirement_payloads(connection, run_id):
            if not isinstance(payload, str):
                continue
            try:
                decoded_value = json.loads(payload)
            except json.JSONDecodeError:
                continue
            if not isinstance(decoded_value, dict):
                continue
            decoded = cast("dict[str, object]", decoded_value)
            if decoded.get("generation") == generation:
                return True
        return False

    @staticmethod
    def _validate_stranded_fault_retirement_arguments(
        *, process_id: str, generation: int, run_id: str, mcp_session_id: str, operation_id: str
    ) -> None:
        """Reject malformed D225 operation identities before opening a connection."""
        if (
            type(generation) is not int
            or generation < 1
            or not all(
                type(value) is str and value
                for value in (process_id, run_id, mcp_session_id, operation_id)
            )
            or re.fullmatch(r"[0-9a-f]{32}", process_id) is None
            or re.fullmatch(r"[0-9a-f]{32}", operation_id) is None
        ):
            raise ValueError("invalid stranded-fault retirement identity")

    @_bounded(_StorageAccess.DEDICATED_WRITE)
    async def retire_stranded_fault_lease(
        self,
        *,
        process_id: str,
        generation: int,
        run_id: str,
        mcp_session_id: str,
        operation_id: str,
    ) -> StrandedFaultRetirementCommit:
        """Atomically retire one exact terminal-faulted OPEN lease under D225.

        Args:
            process_id: The current unclean process's opaque operation identity.
            generation: The exact positive fault-control lease generation.
            run_id: The terminal faulted run bound to the lease.
            mcp_session_id: The exact MCP session bound to the lease.
            operation_id: The unique opaque identity for this retirement attempt.

        Returns:
            A closed enum that distinguishes verified commit, rejected premises,
            and any indeterminate persistence or verification outcome.
        """
        self._validate_stranded_fault_retirement_arguments(
            process_id=process_id,
            generation=generation,
            run_id=run_id,
            mcp_session_id=mcp_session_id,
            operation_id=operation_id,
        )
        connection: aiosqlite.Connection | None = None
        close_failed = False
        committed = False
        outcome = StrandedFaultRetirementCommit.INDETERMINATE
        try:
            connection = await self._open_connection(writer=True)
            connection.row_factory = aiosqlite.Row
            await self._configure_durable_connection(connection)
            await connection.execute("BEGIN IMMEDIATE")
            async with connection.execute(
                "SELECT run_id, mcp_session_id, generation, status FROM fault_control_lease "
                "WHERE singleton = 1"
            ) as cursor:
                lease = await cursor.fetchone()
            if (
                lease is None
                or lease["run_id"] != run_id
                or lease["mcp_session_id"] != mcp_session_id
                or int(lease["generation"]) != generation
                or str(lease["status"]) != FaultLeaseStatus.OPEN.value
            ):
                await self._rollback_connection(connection)
                outcome = StrandedFaultRetirementCommit.PRECONDITION_REJECTED
            else:
                async with connection.execute(
                    "SELECT 1 FROM process_epoch WHERE singleton = 1 AND process_id = ? "
                    "AND status = 'unclean'",
                    (process_id,),
                ) as cursor:
                    epoch = await cursor.fetchone()
                async with connection.execute(
                    "SELECT 1 FROM process_restart_clearance WHERE process_id = ? AND state = ?",
                    (process_id, RestartClearanceState.REQUIRED.value),
                ) as cursor:
                    clearance = await cursor.fetchone()
                async with connection.execute(
                    "SELECT 1 FROM roast_runs WHERE completed_at_utc IS NULL LIMIT 1"
                ) as cursor:
                    active = await cursor.fetchone()
                async with connection.execute(
                    "SELECT id, completed_at_utc, outcome, agent_phase FROM roast_runs "
                    "ORDER BY started_at_utc DESC, rowid DESC LIMIT 1"
                ) as cursor:
                    latest_run = await cursor.fetchone()
                if (
                    epoch is None
                    or clearance is None
                    or active is not None
                    or latest_run is None
                    or latest_run["id"] != run_id
                    or latest_run["completed_at_utc"] is None
                    or str(latest_run["outcome"]) != "faulted"
                    or str(latest_run["agent_phase"]) != RoastPhase.FAULTED.value
                    or await self._has_confirmed_fault_control_close(connection, run_id, generation)
                    or await self._has_accepted_stranded_fault_retirement_generation(
                        connection, run_id, generation
                    )
                ):
                    await self._rollback_connection(connection)
                    outcome = StrandedFaultRetirementCommit.PRECONDITION_REJECTED
                else:
                    now = _utc_now()
                    updated = await connection.execute(
                        "UPDATE fault_control_lease SET status = ?, updated_at_utc = ? "
                        "WHERE singleton = 1 AND generation = ? AND run_id = ? "
                        "AND mcp_session_id = ? AND status = ?",
                        (
                            FaultLeaseStatus.CLOSED.value,
                            now,
                            generation,
                            run_id,
                            mcp_session_id,
                            FaultLeaseStatus.OPEN.value,
                        ),
                    )
                    if updated.rowcount != 1:
                        await self._rollback_connection(connection)
                        outcome = StrandedFaultRetirementCommit.PRECONDITION_REJECTED
                    else:
                        await connection.execute(
                            "INSERT INTO operator_actions "
                            "(run_id, action, payload_json, result, recorded_at_utc) "
                            "VALUES (?, ?, ?, 'accepted', ?)",
                            (
                                run_id,
                                OperatorAction.RETIRE_STRANDED_FAULT.value,
                                self._stranded_fault_retirement_payload(
                                    generation, mcp_session_id, operation_id, process_id
                                ),
                                now,
                            ),
                        )
                        await self._commit_connection(connection)
                        committed = True
        except Exception:  # noqa: BLE001 - every persistence ambiguity fails closed
            if connection is not None:
                try:
                    await self._rollback_connection(connection)
                except Exception:
                    pass
                except BaseException:
                    raise
            outcome = StrandedFaultRetirementCommit.INDETERMINATE
        except BaseException:
            if connection is not None:
                with contextlib.suppress(Exception):
                    await self._rollback_connection(connection)
            raise
        finally:
            if connection is not None:
                try:
                    await self._close_connection(connection)
                except Exception:  # noqa: BLE001 - cleanup ambiguity cannot report success
                    close_failed = True
        if close_failed:
            return StrandedFaultRetirementCommit.INDETERMINATE
        if not committed and not self._storage_commit_ambiguous():
            return outcome
        try:
            verified = await self.verify_stranded_fault_retirement(
                process_id=process_id,
                generation=generation,
                run_id=run_id,
                mcp_session_id=mcp_session_id,
                operation_id=operation_id,
            )
        except Exception:  # noqa: BLE001 - a missing postcondition is indeterminate
            return StrandedFaultRetirementCommit.INDETERMINATE
        if verified:
            self._confirm_storage_commit()
        return (
            StrandedFaultRetirementCommit.COMMITTED_VERIFIED
            if verified
            else StrandedFaultRetirementCommit.INDETERMINATE
        )

    @_bounded(_StorageAccess.INDEPENDENT_READ)
    async def verify_stranded_fault_retirement(
        self,
        *,
        process_id: str,
        generation: int,
        run_id: str,
        mcp_session_id: str,
        operation_id: str,
    ) -> bool:
        """Read-only proof for one exact committed D225 retirement operation."""
        connection: aiosqlite.Connection | None = None
        verified = False
        try:
            connection = await self._open_connection()
            connection.row_factory = aiosqlite.Row
            await self._configure_durable_connection(connection)
            await connection.execute("BEGIN")
            lease = await self._read_fault_control_lease_from_connection(connection)
            if lease != FaultControlLease(
                generation=generation,
                status=FaultLeaseStatus.CLOSED,
                run_id=run_id,
                mcp_session_id=mcp_session_id,
            ):
                return False
            if (
                await self._classify_run_bound_closed_lease(
                    connection, run_id, generation, mcp_session_id
                )
                is not FaultLeaseClosureProvenance.OPERATOR_ATTESTED_RETIREMENT
            ):
                return False
            matches = [
                decoded
                for payload in await self._accepted_stranded_fault_retirement_payloads(
                    connection, run_id
                )
                if (decoded := self._parse_stranded_fault_retirement_payload(payload)) is not None
                and decoded["generation"] == generation
                and decoded["mcp_session_id"] == mcp_session_id
            ]
            if (
                len(matches) != 1
                or matches[0]["operation_id"] != operation_id
                or matches[0]["process_id"] != process_id
            ):
                return False
            async with connection.execute(
                "SELECT 1 FROM process_epoch WHERE singleton = 1 AND process_id = ? "
                "AND status = 'unclean'",
                (process_id,),
            ) as cursor:
                epoch = await cursor.fetchone()
            async with connection.execute(
                "SELECT 1 FROM process_restart_clearance WHERE process_id = ? AND state = ?",
                (process_id, RestartClearanceState.REQUIRED.value),
            ) as cursor:
                clearance = await cursor.fetchone()
            verified = epoch is not None and clearance is not None
        except Exception:  # noqa: BLE001 - unreadable evidence is not proof
            return False
        finally:
            # A failed connect returns in except, so it cannot reach post-finally flow.
            if connection is not None:  # pragma: no branch
                try:
                    await self._rollback_connection(connection)
                except Exception:
                    verified = False
                except BaseException:
                    with contextlib.suppress(Exception):
                        await self._close_connection(connection)
                    raise
                try:
                    await self._close_connection(connection)
                except Exception:
                    verified = False
        return verified

    @_bounded(_StorageAccess.READ)
    async def read_fault_control_lease_closure_provenance(
        self, lease: FaultControlLease
    ) -> FaultLeaseClosureProvenance | None:
        """Read the closed lease's durable proof kind without changing state."""
        try:
            if lease.generation == 0:
                absence = await self._probe_fault_control_lease_absence_from_connection(
                    self.connection,
                    absence_trusted=self._fault_lease_absence_trusted,
                )
                return (
                    FaultLeaseClosureProvenance.BASELINE
                    if (
                        lease.status is FaultLeaseStatus.CLOSED
                        and absence is FaultControlLeaseAbsence.ABSENT_TRUSTED
                    )
                    else None
                )
            durable = await self._read_fault_control_lease_from_connection(self.connection)
            if durable != lease or durable.status is not FaultLeaseStatus.CLOSED:
                return None
            if durable.run_id is None:
                return FaultLeaseClosureProvenance.BASELINE
            return await self._classify_run_bound_closed_lease(
                self.connection,
                durable.run_id,
                durable.generation,
                durable.mcp_session_id,
            )
        except Exception:  # noqa: BLE001 - unreadable closure evidence is not proof
            return None

    async def _read_fault_control_lease_from_connection(
        self, connection: aiosqlite.Connection
    ) -> FaultControlLease:
        """Read a fault lease and its required audit from one connection."""
        async with connection.execute(
            "SELECT run_id, mcp_session_id, generation, status FROM fault_control_lease "
            "WHERE singleton = 1"
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return FaultControlLease(
                generation=0,
                status=(
                    FaultLeaseStatus.CLOSED
                    if self._fault_lease_absence_trusted
                    else FaultLeaseStatus.UNKNOWN
                ),
                run_id=None,
                mcp_session_id=None,
            )
        try:
            status = FaultLeaseStatus(str(row["status"]))
        except ValueError:
            status = FaultLeaseStatus.UNKNOWN
        run_id = None if row["run_id"] is None else str(row["run_id"])
        generation = int(row["generation"])
        # A bare CLOSED row is never an eligible start state.  A crash between
        # the old independent close/event commits used to make precisely that
        # state observable on restart.  Keep it UNKNOWN until the exact audit
        # is durably visible as well.
        if status is FaultLeaseStatus.CLOSED:
            if run_id is None:
                if (
                    row["mcp_session_id"] is not None
                    or not await self._has_any_confirmed_missing_fault_control_safety_record(
                        connection, generation
                    )
                ):
                    status = FaultLeaseStatus.UNKNOWN
            elif (
                await self._classify_run_bound_closed_lease(
                    connection,
                    run_id,
                    generation,
                    None if row["mcp_session_id"] is None else str(row["mcp_session_id"]),
                )
                is None
            ):
                status = FaultLeaseStatus.UNKNOWN
        return FaultControlLease(
            generation=generation,
            status=status,
            run_id=run_id,
            mcp_session_id=(None if row["mcp_session_id"] is None else str(row["mcp_session_id"])),
        )

    async def _has_confirmed_fault_control_close(
        self, connection: aiosqlite.Connection, run_id: str, generation: int
    ) -> bool:
        """Return whether the exact lease has its committed close audit."""
        payload = json.dumps(
            {"generation": generation, "outcome": "confirmed", "status": "closed"},
            sort_keys=True,
        )
        async with connection.execute(
            "SELECT 1 FROM roast_events WHERE run_id = ? AND kind = ? AND payload_json = ? LIMIT 1",
            (run_id, RoastEventKind.FAULT_CONTROLS_ACKNOWLEDGED.value, payload),
        ) as cursor:
            return await cursor.fetchone() is not None

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def open_fault_control_lease(
        self, *, run_id: str | None, mcp_session_id: str | None, generation: int | None = None
    ) -> FaultControlLease:
        """Durably open a newer current lease without allowing stale writers."""
        if generation is None:
            generation = (await self.read_fault_control_lease()).generation + 1
        await self.connection.execute(
            "INSERT INTO fault_control_lease "
            "(singleton, run_id, mcp_session_id, generation, status, updated_at_utc) "
            "VALUES (1, ?, ?, ?, ?, ?) "
            "ON CONFLICT(singleton) DO UPDATE SET run_id=excluded.run_id, "
            "mcp_session_id=excluded.mcp_session_id, generation=excluded.generation, "
            "status=excluded.status, updated_at_utc=excluded.updated_at_utc "
            "WHERE excluded.generation > fault_control_lease.generation",
            (run_id, mcp_session_id, generation, FaultLeaseStatus.OPEN.value, _utc_now()),
        )
        await self._commit_connection(self.connection)
        return await self.read_fault_control_lease()

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def mark_fault_control_lease_unknown(self, generation: int) -> bool:
        """Fail closed after an unconfirmed lease persistence attempt."""
        cursor = await self.connection.execute(
            "UPDATE fault_control_lease SET status = ?, updated_at_utc = ? "
            "WHERE singleton = 1 AND generation = ?",
            (FaultLeaseStatus.UNKNOWN.value, _utc_now(), generation),
        )
        await self._commit_connection(self.connection)
        return cursor.rowcount == 1

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def replace_fault_control_lease_unknown(
        self, run_id: str | None, *, generation: int | None = None
    ) -> FaultControlLease:
        """Advance the lease into UNKNOWN when no exact session can be bound."""
        if generation is None:
            generation = (await self.read_fault_control_lease()).generation + 1
        await self.connection.execute(
            "INSERT INTO fault_control_lease "
            "(singleton, run_id, mcp_session_id, generation, status, updated_at_utc) "
            "VALUES (1, ?, NULL, ?, ?, ?) "
            "ON CONFLICT(singleton) DO UPDATE SET run_id=excluded.run_id, "
            "mcp_session_id=NULL, generation=excluded.generation, "
            "status=excluded.status, updated_at_utc=excluded.updated_at_utc "
            "WHERE excluded.generation > fault_control_lease.generation",
            (run_id, generation, FaultLeaseStatus.UNKNOWN.value, _utc_now()),
        )
        await self._commit_connection(self.connection)
        return await self.read_fault_control_lease()

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def close_fault_control_lease(self, generation: int) -> bool:
        """Close only the current OPEN lease generation through a durable CAS."""
        cursor = await self.connection.execute(
            "UPDATE fault_control_lease SET status = ?, updated_at_utc = ? "
            "WHERE singleton = 1 AND generation = ? AND status = ?",
            (
                FaultLeaseStatus.CLOSED.value,
                _utc_now(),
                generation,
                FaultLeaseStatus.OPEN.value,
            ),
        )
        await self._commit_connection(self.connection)
        return cursor.rowcount == 1

    @_bounded(_StorageAccess.DEDICATED_WRITE)
    async def close_fault_control_lease_atomically(
        self,
        *,
        generation: int,
        run_id: str,
        mcp_session_id: str,
        fault_reason: str | None,
    ) -> FaultControlCloseResult:
        """Atomically close one exact OPEN fault lease and retain its evidence.

        A dedicated SQLite connection takes an immediate transaction, so no
        writer on the normal store connection can commit a lease close without
        the matching acknowledgement event.  For a live FAULTED row the same
        commit finalises immutable history with its already-captured fault
        reason.  Terminal history is intentionally left untouched.

        Args:
            generation: Current in-memory fault lease generation.
            run_id: Exact Agent run bound to the safe-zero proof.
            mcp_session_id: Exact MCP session bound to the safe-zero proof.
            fault_reason: Captured fault reason, when this closes a live run.

        Returns:
            A result confirmed only by a fresh post-commit durable read.
        """
        connection = await self._open_connection(writer=True)
        connection.row_factory = aiosqlite.Row
        live_run_at_begin = False
        payload = json.dumps(
            {"generation": generation, "outcome": "confirmed", "status": "closed"},
            sort_keys=True,
        )
        try:
            await self._configure_durable_connection(connection)
            await connection.execute("BEGIN IMMEDIATE")
            async with connection.execute(
                "SELECT run_id, mcp_session_id, status FROM fault_control_lease "
                "WHERE singleton = 1 AND generation = ?",
                (generation,),
            ) as cursor:
                lease = await cursor.fetchone()
            if (
                lease is None
                or str(lease["status"]) != FaultLeaseStatus.OPEN.value
                or str(lease["run_id"]) != run_id
                or str(lease["mcp_session_id"]) != mcp_session_id
            ):
                await self._rollback_connection(connection)
                return FaultControlCloseResult(
                    historically_committed=False, confirmed=False, run_completed=False
                )
            async with connection.execute(
                "SELECT completed_at_utc FROM roast_runs WHERE id = ?", (run_id,)
            ) as cursor:
                run = await cursor.fetchone()
            if run is None:
                await self._rollback_connection(connection)
                return FaultControlCloseResult(
                    historically_committed=False, confirmed=False, run_completed=False
                )
            live_run_at_begin = run["completed_at_utc"] is None
            now = _utc_now()
            cursor = await connection.execute(
                "UPDATE fault_control_lease SET status = ?, updated_at_utc = ? "
                "WHERE singleton = 1 AND generation = ? AND run_id = ? "
                "AND mcp_session_id = ? AND status = ?",
                (
                    FaultLeaseStatus.CLOSED.value,
                    now,
                    generation,
                    run_id,
                    mcp_session_id,
                    FaultLeaseStatus.OPEN.value,
                ),
            )
            if cursor.rowcount != 1:
                await self._rollback_connection(connection)
                return FaultControlCloseResult(
                    historically_committed=False, confirmed=False, run_completed=False
                )
            await connection.execute(
                "INSERT INTO roast_events "
                "(run_id, kind, source, monotonic_seconds, recorded_at_utc, payload_json) "
                "VALUES (?, ?, ?, NULL, ?, ?)",
                (
                    run_id,
                    RoastEventKind.FAULT_CONTROLS_ACKNOWLEDGED.value,
                    RoastEventSource.OPERATOR.value,
                    now,
                    payload,
                ),
            )
            if live_run_at_begin:
                completed = await connection.execute(
                    "UPDATE roast_runs SET completed_at_utc = ?, outcome = 'faulted', "
                    "agent_phase = ?, fault_reason = COALESCE(?, fault_reason), "
                    "updated_at_utc = ? WHERE id = ? AND completed_at_utc IS NULL "
                    "AND agent_phase = ?",
                    (
                        now,
                        RoastPhase.FAULTED.value,
                        fault_reason,
                        now,
                        run_id,
                        RoastPhase.FAULTED.value,
                    ),
                )
                if completed.rowcount != 1:
                    await self._rollback_connection(connection)
                    return FaultControlCloseResult(
                        historically_committed=False, confirmed=False, run_completed=False
                    )
            await self._commit_connection(connection)
        except Exception:  # noqa: BLE001 - commit ambiguity is fail-closed
            with contextlib.suppress(Exception):
                await self._rollback_connection(connection)
        finally:
            await self._close_connection(connection)

        # A successful COMMIT call is still not enough evidence for an actor
        # whose task was cancelled or whose driver reported ambiguity.  Always
        # independently inspect the exact audit and terminal history, even if
        # COMMIT itself raised after SQLite accepted it.  The singleton may
        # already name a newer e-stop generation; that does not erase proof
        # that this older live runner must finish.
        verification_connection: aiosqlite.Connection | None = None
        try:
            verification_connection = await self._open_connection()
            verification_connection.row_factory = aiosqlite.Row
            await self._configure_durable_connection(verification_connection)
            lease = await self._read_fault_control_lease_from_connection(verification_connection)
            audit_present = await self._has_confirmed_fault_control_close(
                verification_connection, run_id, generation
            )
            async with verification_connection.execute(
                "SELECT completed_at_utc, outcome, agent_phase FROM roast_runs WHERE id = ?",
                (run_id,),
            ) as cursor:
                verified_run = await cursor.fetchone()
        except Exception:  # noqa: BLE001 - unreadable postcondition is fail-closed
            return FaultControlCloseResult(
                historically_committed=False,
                confirmed=False,
                run_completed=False,
                verification_unavailable=True,
                requires_faulted_history=live_run_at_begin,
            )
        finally:
            # A failed connect returns in except, so it cannot reach post-finally flow.
            if verification_connection is not None:  # pragma: no branch
                await self._close_connection(verification_connection)
        history_confirmed = verified_run is not None and (
            not live_run_at_begin
            or (
                verified_run["completed_at_utc"] is not None
                and str(verified_run["outcome"]) == "faulted"
                and str(verified_run["agent_phase"]) == RoastPhase.FAULTED.value
            )
        )
        historically_committed = audit_present and history_confirmed
        if historically_committed:
            self._confirm_storage_commit()
        confirmed = (
            historically_committed
            and lease.generation == generation
            and lease.status is FaultLeaseStatus.CLOSED
            and lease.run_id == run_id
            and lease.mcp_session_id == mcp_session_id
        )
        return FaultControlCloseResult(
            historically_committed=historically_committed,
            confirmed=confirmed,
            run_completed=historically_committed and live_run_at_begin,
        )

    @_bounded(_StorageAccess.INDEPENDENT_READ)
    async def verify_fault_control_lease_close(
        self,
        *,
        generation: int,
        run_id: str,
        mcp_session_id: str,
        requires_faulted_history: bool,
    ) -> FaultControlCloseResult:
        """Independently prove one exact close, audit, and terminal history.

        This is used only after the close transaction's first verification
        connection was unavailable.  It never changes durable state: a caller
        either receives fresh exact evidence or retains an UNKNOWN fence.
        """
        connection: aiosqlite.Connection | None = None
        try:
            connection = await self._open_connection()
            connection.row_factory = aiosqlite.Row
            await self._configure_durable_connection(connection)
            lease = await self._read_fault_control_lease_from_connection(connection)
            audit_present = await self._has_confirmed_fault_control_close(
                connection, run_id, generation
            )
            async with connection.execute(
                "SELECT completed_at_utc, outcome, agent_phase FROM roast_runs WHERE id = ?",
                (run_id,),
            ) as cursor:
                run = await cursor.fetchone()
        except Exception:  # noqa: BLE001 - proof failure must retain the fence
            return FaultControlCloseResult(
                historically_committed=False,
                confirmed=False,
                run_completed=False,
                verification_unavailable=True,
            )
        finally:
            # A failed connect returns in except, so it cannot reach post-finally flow.
            if connection is not None:  # pragma: no branch
                await self._close_connection(connection)
        history_confirmed = run is not None and run["completed_at_utc"] is not None
        if requires_faulted_history and run is not None:
            history_confirmed = history_confirmed and (
                str(run["outcome"]) == "faulted"
                and str(run["agent_phase"]) == RoastPhase.FAULTED.value
            )
        historically_committed = audit_present and history_confirmed
        confirmed = (
            historically_committed
            and lease.generation == generation
            and lease.status is FaultLeaseStatus.CLOSED
            and lease.run_id == run_id
            and lease.mcp_session_id == mcp_session_id
        )
        return FaultControlCloseResult(
            historically_committed=historically_committed,
            confirmed=confirmed,
            run_completed=historically_committed and requires_faulted_history,
        )

    # --- E6-S2: write paths ---
    #
    # Every writer commits immediately: "commit per tick during active
    # roasts" with no forced WAL checkpoint anywhere — SQLite checkpoints
    # WAL automatically; durability comes from synchronous=FULL.

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def create_run(
        self,
        *,
        run_id: str,
        profile: RoastProfile,
        config: AppConfig,
        agent_phase: RoastPhase,
        test_run: bool | None = None,
        enrol: bool = False,
        started_at_utc: str | None = None,
    ) -> None:
        """Insert the roast_runs row (the FK parent for everything else).

        The profile and config are frozen as JSON at run start (plan §5).
        """
        if type(enrol) is not bool:
            raise TypeError("invalid enrolment")
        if test_run is not None and type(test_run) is not bool:
            raise TypeError("test_run must be bool or None")
        now = started_at_utc or _utc_now()
        frozen_config = json.dumps(
            {
                "controller": self._dump(config.controller),
                "safety": self._dump(config.safety),
            },
            sort_keys=True,
        )
        await self.connection.execute(
            "INSERT INTO roast_runs (id, agent_phase, profile_json, config_json,"
            " started_at_utc, created_at_utc, updated_at_utc, test_run,"
            " cloud_enrolled, learning_consent, learning_default_at_start)"
            " SELECT ?, ?, ?, ?, ?, ?, ?, ?,"
            " CASE WHEN ? AND d.v IS NOT NULL THEN 1 END,"
            " CASE WHEN ? THEN d.v END, d.v"
            " FROM (SELECT (SELECT contributes_to_learning FROM cloud_learning_default"
            " WHERE id = 1 AND contributes_to_learning IN (0, 1)) AS v) AS d",
            _private_parameters(
                run_id,
                agent_phase.value,
                profile.model_dump_json(),
                frozen_config,
                now,
                now,
                now,
                None if test_run is None else int(test_run),
                int(enrol),
                int(enrol),
            ),
        )
        await self._commit_connection(self.connection)

    @_bounded(_StorageAccess.READ)
    async def read_export_facts(self, run_id: str) -> SavedRunFacts | None:
        """Read private saved export facts without interpreting logs or provenance."""
        cursor = await self.connection.execute(
            "SELECT r.id, r.completed_at_utc, r.outcome, r.agent_phase, r.test_run,"
            " r.cloud_enrolled, r.learning_consent, r.mcp_session_id, r.profile_json,"
            " EXISTS(SELECT 1 FROM roast_runs other WHERE other.id != r.id"
            " AND other.mcp_session_id = r.mcp_session_id) AS shared_session"
            " FROM roast_runs r WHERE r.id = ?",
            _private_parameters(run_id),
        )
        row = await cursor.fetchone()
        if row is None:
            return None
        try:
            profile = RoastProfile.model_validate_json(row["profile_json"])
        except (ValueError, TypeError):
            profile = EvidenceGap.INVALID
        return SavedRunFacts(
            run_id=row["id"],
            completed=row["completed_at_utc"] is not None,
            outcome=row["outcome"],
            phase=row["agent_phase"],
            marker=row["test_run"],
            cloud_enrolled=row["cloud_enrolled"],
            learning_consent=row["learning_consent"],
            session=row["mcp_session_id"],
            shared_session=bool(row["shared_session"]),
            profile=profile,
        )

    @_bounded(_StorageAccess.READ)
    async def count_completed_runs_for_origin(self, origin_slug: str) -> int:
        """Count prior *completed* roasts whose origin slug matches (#385).

        The per-origin recording roast number (the MCP ``set_recording_metadata``
        filename counter) is derived as ``this count + 1`` so numbering is stable
        and meaningful across agent restarts, replacing the per-process counter
        that reset to 0 each restart (colliding two roasts of the same bean).

        "Completed" means ``completed_at_utc IS NOT NULL`` — a finalised run,
        whatever its outcome (a faulted-but-finalised roast still consumed a
        recording slot). The active run being started is excluded by definition (it
        is not yet completed). The origin is derived from each completed run's
        frozen ``profile_json`` via the shared :func:`recording_origin_slug`, the
        same slug the controller hands the MCP, so the count and the filename agree.

        Deliberately does NOT filter on ``roast_runs.excluded`` (#582): this
        count feeds a recording FILENAME slot number, not history/stats/corpus
        presentation. A soft-discarded run's audio file still physically
        exists on disk under the slot number it was recorded with (the whole
        point of #582 is that nothing is deleted) — excluding it here would
        double-assign that slot to the next real roast of the same bean and
        collide with the discarded run's still-present recording.

        Args:
            origin_slug: The recording-origin slug to match (from
                :func:`recording_origin_slug` on the new run's profile).

        Returns:
            The number of completed runs with the same origin slug (``0`` when this
            is the first roast of the bean).
        """
        cursor = await self.connection.execute(
            "SELECT profile_json FROM roast_runs WHERE completed_at_utc IS NOT NULL"
        )
        rows = await cursor.fetchall()
        count = 0
        for row in rows:
            try:
                profile = RoastProfile.model_validate_json(str(row["profile_json"]))
            except ValueError:  # pragma: no cover - a frozen profile is always valid
                continue
            if recording_origin_slug(profile) == origin_slug:
                count += 1
        return count

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def update_run_phase(self, run_id: str, agent_phase: RoastPhase) -> None:
        """Persist the last-known agent phase (the recovery read, E6-S3).

        A missing run is a programming error and raises — a silent no-op
        here would corrupt the restart-recovery breadcrumb.
        """
        cursor = await self.connection.execute(
            "UPDATE roast_runs SET agent_phase = ?, updated_at_utc = ? WHERE id = ?",
            (agent_phase.value, _utc_now(), run_id),
        )
        await self._commit_connection(self.connection)
        if cursor.rowcount == 0:
            raise RuntimeError(f"no roast_run with id {run_id!r}")

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def record_t0_detected_at(
        self, run_id: str, t0_detected_at_utc: str | None = None
    ) -> None:
        """Persist the absolute charge/T0 instant for restart recovery (#235).

        Written once, when the controller first stamps its charge clock (the
        debounced T0 transition into pre-first-crack), so the persisted instant
        is the detection tick's wall-clock time. On a later
        restart→operator-resume the recovery read restores the advisor's
        charge-referenced DTR clock from it, so the DTR denominator survives
        instead of resetting to ``0.0``.

        Advisory/display-only: no safety gate reads ``t0_detected_at_utc`` (the
        safety policy keys on temperature, never DTR). A missing run is a
        programming error and raises, like :meth:`update_run_phase` — a silent
        no-op would lose the recovery breadcrumb.

        Write-once guard (defence in depth, #260): the UPDATE is scoped to
        ``WHERE t0_detected_at_utc IS NULL`` so the first persisted charge
        instant wins at the storage layer regardless of caller discipline. The
        controller's ``_t0_persisted`` flag and the recover-seed already prevent
        any double-write in live paths, so this is behaviour-preserving for the
        sole current caller (which always writes on the first charged tick, when
        the column is still NULL); the guard protects a future second caller
        from clobbering a recovered T0.

        Args:
            run_id: The active run whose charge instant is being stamped.
            t0_detected_at_utc: ISO-8601 UTC timestamp of the charge/T0 detection;
                defaults to now (the same-tick detection instant).
        """
        charged_at = t0_detected_at_utc or _utc_now()
        cursor = await self.connection.execute(
            "UPDATE roast_runs SET t0_detected_at_utc = ?, updated_at_utc = ?"
            " WHERE id = ? AND t0_detected_at_utc IS NULL",
            (charged_at, _utc_now(), run_id),
        )
        await self._commit_connection(self.connection)
        if cursor.rowcount == 0:
            # Either the run does not exist (a programming error) or T0 is
            # already persisted (the write-once guard fired). Distinguish the
            # two so a missing run still raises but a guarded second write is a
            # silent no-op (first-write-wins).
            exists_cursor = await self.connection.execute(
                "SELECT 1 FROM roast_runs WHERE id = ?", (run_id,)
            )
            row = await exists_cursor.fetchone()
            if row is None:
                raise RuntimeError(f"no roast_run with id {run_id!r}")

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def attach_faulted_run_export(self, run_id: str, manifest: LogManifest) -> bool:
        """Attach a roast-log export to a closed faulted run (#1150).

        A faulted run is closed without an export, and its ``roast_runs`` row is
        then immutable (plan §8). The export is taken after that close and kept
        in ``faulted_run_exports``; :meth:`read_run` falls back to it. First
        write wins, and nothing is attached to a run that is not a closed
        faulted run or that already carries its own manifest.

        Args:
            run_id: The closed faulted run.
            manifest: The export the MCP returned for the run's session.

        Returns:
            ``True`` when the export was attached, ``False`` when it was not
            eligible or one was already attached.
        """
        cursor = await self.connection.execute(
            "INSERT OR IGNORE INTO faulted_run_exports"
            " (run_id, log_dir, export_manifest_json, recorded_at_utc)"
            " SELECT id, ?, ?, ? FROM roast_runs"
            " WHERE id = ? AND outcome = 'faulted' AND completed_at_utc IS NOT NULL"
            " AND export_manifest_json IS NULL",
            (
                manifest.log_dir,
                json.dumps(manifest.model_dump(mode="json"), sort_keys=True),
                _utc_now(),
                run_id,
            ),
        )
        await self._commit_connection(self.connection)
        return cursor.rowcount == 1

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def set_ambient(
        self,
        run_id: str,
        *,
        temperature_c: float | None,
        humidity_percent: float | None,
        pressure_hpa: float | None,
    ) -> None:
        """Persist the ambient reading captured once at charge (#342, D85).

        The MCP owns ambient (temperature/humidity/pressure, an optional
        Yoctopuce probe); this stores a single reading snapshot on
        ``roast_runs`` for the corpus. Read-only corpus metadata — no safety
        gate, transition, or advisor context ever reads these columns (fail-soft
        by design, mirroring the MCP's own ``AmbientStatus``: an unavailable /
        disabled probe persists ``None`` for all three fields rather than
        raising).

        Written once, on the ACTIVE run, the first tick the runner observes the
        charge/T0 transition (mirroring :meth:`record_t0_detected_at`'s
        lifecycle) — the *caller* (``api._persist_ambient_if_charged``) owns the
        once-only latch. In the same statement this also sets the explicit
        ``ambient_captured`` flag (SCHEMA_V10, #463) to ``1`` — the capture RAN,
        regardless of whether the reading itself is null, so a
        ``status='ok'``-with-null-temperature capture still latches and cannot
        re-fire post-restart. (``ambient_temp_c IS NOT NULL`` alone cannot serve
        as that "already captured" sentinel, since a null reading is itself a
        valid persisted value.) A missing run is a programming error and
        raises, like :meth:`record_t0_detected_at`.

        Args:
            run_id: The active run whose ambient reading is being stamped.
            temperature_c: Ambient temperature in Celsius, or ``None`` when the
                probe is unavailable/disabled.
            humidity_percent: Ambient relative humidity percentage, or ``None``.
            pressure_hpa: Ambient barometric pressure in hectopascals, or
                ``None``.
        """
        cursor = await self.connection.execute(
            "UPDATE roast_runs SET ambient_temp_c = ?, ambient_humidity_pct = ?,"
            " ambient_pressure_hpa = ?, ambient_captured = 1, updated_at_utc = ?"
            " WHERE id = ?",
            (temperature_c, humidity_percent, pressure_hpa, _utc_now(), run_id),
        )
        await self._commit_connection(self.connection)
        if cursor.rowcount == 0:
            raise RuntimeError(f"no roast_run with id {run_id!r}")

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def record_event(
        self,
        *,
        run_id: str,
        kind: RoastEventKind,
        source: RoastEventSource,
        monotonic_seconds: float | None = None,
        payload: object = None,
        recorded_at_utc: str | None = None,
    ) -> None:
        """Append one agent-level event (plan §5 roast_events)."""
        await self.connection.execute(
            "INSERT INTO roast_events"
            " (run_id, kind, source, monotonic_seconds, recorded_at_utc, payload_json)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                run_id,
                kind.value,
                source.value,
                monotonic_seconds,
                recorded_at_utc or _utc_now(),
                None if payload is None else json.dumps(payload, sort_keys=True),
            ),
        )
        await self._commit_connection(self.connection)

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def record_telemetry(
        self,
        *,
        run_id: str,
        tick: int,
        agent_phase: RoastPhase,
        elapsed_seconds: float,
        interval_seconds: float,
        telemetry: RoastTelemetry | None,
        mcp_phase: str | None = None,
        heat_level_percent: int | None = None,
        fan_level_percent: int | None = None,
        development_percent: float | None = None,
        charge_elapsed_seconds: float | None = None,
        post_fc_recovery_enabled: bool | None = None,
        post_fc_heat_authority_state: PostFcHeatAuthorityState | None = None,
        post_fc_ror_setpoint_c_per_min: float | None = None,
        post_fc_smoothed_ror_c_per_min: float | None = None,
        post_fc_effective_heat_ceiling_percent: int | None = None,
        raw_state_json: str | None = None,
        fc_prediction: FcPredictionSnapshot | None = None,
    ) -> bool:
        """Persist a periodic telemetry row or a D96 authority transition.

        The controller persists every tick; rows are only inserted every
        ``telemetry_log_interval_seconds`` (plan §5, default 5 s), except that
        a change in the resolved D96 flag or authority state always writes so a
        short recovery/glide cycle cannot disappear between periodic samples.
        Returns whether a row was written. The first row of a run always writes.
        """
        last = self._last_telemetry_elapsed.get(run_id)
        # DEVELOPMENT owns live D96 authority. Persist entry/exit of that
        # ownership domain even when a same-tick historical witness repeats the
        # prior authority value; otherwise the periodic throttle can move the
        # phase boundary a tick late and overstate validation durations.
        d96_state = (
            post_fc_recovery_enabled,
            post_fc_heat_authority_state,
            agent_phase is RoastPhase.DEVELOPMENT,
        )
        d96_state_changed = (
            run_id in self._last_telemetry_d96_state
            and self._last_telemetry_d96_state[run_id] != d96_state
        )
        if (
            last is not None
            and (elapsed_seconds - last) < interval_seconds
            and not d96_state_changed
        ):
            return False
        await self.connection.execute(
            "INSERT INTO telemetry_snapshots"
            " (run_id, tick, recorded_at_utc, elapsed_seconds, agent_phase, mcp_phase,"
            "  bean_temp_c, env_temp_c, bean_ror_c_per_min, env_ror_c_per_min,"
            "  heat_level_percent, fan_level_percent, cooling_on, development_percent,"
            "  charge_elapsed_seconds, post_fc_recovery_enabled,"
            "  post_fc_heat_authority_state, post_fc_ror_setpoint_c_per_min,"
            "  post_fc_smoothed_ror_c_per_min,"
            "  post_fc_effective_heat_ceiling_percent, raw_state_json,"
            "  fc_eta_slope_seconds, fc_eta_model_seconds, fc_anchor_state,"
            "  fc_anchor_charge_seconds, fc_planned_finish_charge_seconds)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
            "  ?, ?, ?, ?, ?)",
            (
                run_id,
                tick,
                _utc_now(),
                elapsed_seconds,
                agent_phase.value,
                mcp_phase,
                None if telemetry is None else telemetry.bean_temp_c,
                None if telemetry is None else telemetry.env_temp_c,
                None if telemetry is None else telemetry.bean_ror_c_per_min,
                None if telemetry is None else telemetry.env_ror_c_per_min,
                heat_level_percent,
                fan_level_percent,
                None if telemetry is None else int(telemetry.cooling_on),
                development_percent,
                charge_elapsed_seconds,
                None if post_fc_recovery_enabled is None else int(post_fc_recovery_enabled),
                (
                    None
                    if post_fc_heat_authority_state is None
                    else post_fc_heat_authority_state.value
                ),
                post_fc_ror_setpoint_c_per_min,
                post_fc_smoothed_ror_c_per_min,
                post_fc_effective_heat_ceiling_percent,
                raw_state_json,
                None if fc_prediction is None else fc_prediction.slope_eta_seconds,
                None if fc_prediction is None else fc_prediction.model_eta_seconds,
                None if fc_prediction is None else fc_prediction.anchor_state.value,
                None if fc_prediction is None else fc_prediction.anchor_fc_charge_seconds,
                None if fc_prediction is None else fc_prediction.planned_finish_charge_seconds,
            ),
        )
        await self._commit_connection(self.connection)
        self._last_telemetry_elapsed[run_id] = elapsed_seconds
        self._last_telemetry_d96_state[run_id] = d96_state
        return True

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def record_safety_evaluation(
        self,
        *,
        run_id: str,
        tick: int,
        evaluation: SafetyEvaluation,
    ) -> int:
        """Persist a SafetyEvaluation; returns the row id for linking
        advisor decisions and commands to their verdict."""
        cursor = await self.connection.execute(
            "INSERT INTO safety_evaluations"
            " (run_id, tick, rule, verdict, input_heat, input_fan,"
            "  adjusted_heat, adjusted_fan, reason, recorded_at_utc)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run_id,
                tick,
                evaluation.rule,
                evaluation.verdict.value,
                evaluation.input_heat,
                evaluation.input_fan,
                evaluation.adjusted_heat,
                evaluation.adjusted_fan,
                evaluation.reason,
                _utc_now(),
            ),
        )
        await self._commit_connection(self.connection)
        if cursor.lastrowid is None:  # pragma: no cover — SQLite guarantees it
            raise RuntimeError("INSERT into safety_evaluations returned no lastrowid")
        return cursor.lastrowid

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def record_advisor_decision(
        self,
        *,
        run_id: str,
        tick: int,
        provider: str,
        model: str,
        prompt_version: str,
        context: AdvisorContext,
        latency_ms: int | None,
        decision: RoastDecision | None,
        status: Literal["ok", "timeout", "malformed", "provider_error"],
        safety_evaluation_id: int | None = None,
    ) -> None:
        """Persist an advisory outcome — context as a hash, never raw
        (plan policy: log prompt input hashes, not large payloads)."""
        context_hash = hashlib.sha256(context.model_dump_json().encode()).hexdigest()
        await self.connection.execute(
            "INSERT INTO advisor_decisions"
            " (run_id, tick, provider, model, prompt_version, context_hash,"
            "  latency_ms, decision_json, status, safety_evaluation_id, recorded_at_utc)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run_id,
                tick,
                provider,
                model,
                prompt_version,
                context_hash,
                latency_ms,
                None if decision is None else decision.model_dump_json(),
                status,
                safety_evaluation_id,
                _utc_now(),
            ),
        )
        await self._commit_connection(self.connection)

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def record_command(
        self,
        *,
        run_id: str,
        tick: int,
        tool: RoastCommand,
        source: Literal["policy", "advisor", "operator", "safety", "recovery"],
        status: Literal["ok", "failed"],
        args: object = None,
        result: object = None,
        safety_evaluation_id: int | None = None,
    ) -> None:
        """Append one executed/failed MCP command (the decision trace)."""
        await self.connection.execute(
            "INSERT INTO command_log"
            " (run_id, tick, tool, args_json, source, safety_evaluation_id,"
            "  status, result_json, recorded_at_utc)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run_id,
                tick,
                tool.value,
                None if args is None else json.dumps(args, sort_keys=True),
                source,
                safety_evaluation_id,
                status,
                None if result is None else json.dumps(result, sort_keys=True),
                _utc_now(),
            ),
        )
        await self._commit_connection(self.connection)

    async def record_fault_control_evaluation(
        self, *, run_id: str, evaluation: SafetyEvaluation
    ) -> int:
        """Persist a terminal fault-control admission at its independent tick.

        Historical terminal controls have no live controller tick.  Tick zero is
        reserved here as the trace-local ordering anchor; the linked command
        outcome supplies the admission/dispatch/confirmation detail.
        """
        return await self.record_safety_evaluation(run_id=run_id, tick=0, evaluation=evaluation)

    async def record_fault_control_command(
        self,
        *,
        run_id: str,
        tool: RoastCommand,
        status: Literal["ok", "failed"],
        args: object,
        result: object,
        safety_evaluation_id: int | None,
    ) -> None:
        """Append one terminal fault-control outcome linked to its admission."""
        await self.record_command(
            run_id=run_id,
            tick=0,
            tool=tool,
            source="recovery",
            status=status,
            args=args,
            result=result,
            safety_evaluation_id=safety_evaluation_id,
        )

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def record_operator_action(
        self,
        *,
        action: str,
        result: Literal["accepted", "rejected", "failed"],
        run_id: str | None = None,
        payload: object = None,
    ) -> None:
        """Append one operator action (run_id nullable: actions like
        emergency stop may precede any run record)."""
        await self.connection.execute(
            "INSERT INTO operator_actions (run_id, action, payload_json, result,"
            " recorded_at_utc) VALUES (?, ?, ?, ?, ?)",
            (
                run_id,
                action,
                None if payload is None else json.dumps(payload, sort_keys=True),
                result,
                _utc_now(),
            ),
        )
        await self._commit_connection(self.connection)

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def begin_fault_acknowledgement_confirmation(self, run_id: str) -> int:
        """Persist a revocable acknowledgement-confirmation audit candidate.

        A fault acknowledgement crosses several awaited boundaries.  The
        candidate is deliberately not a confirmation: an admitted emergency
        stop can still supersede it before the runner emits a success event.
        Only :meth:`resolve_fault_acknowledgement_confirmation` may turn this
        row into the closed outcome.
        """
        cursor = await self.connection.execute(
            "INSERT INTO operator_actions (run_id, action, payload_json, result,"
            " recorded_at_utc) VALUES (?, ?, ?, ?, ?)",
            (
                run_id,
                "acknowledge_fault",
                json.dumps({"fault_acknowledgement": "pending_confirmation"}, sort_keys=True),
                "accepted",
                _utc_now(),
            ),
        )
        await self._commit_connection(self.connection)
        action_id = cursor.lastrowid
        assert action_id is not None  # pragma: no cover - SQLite assigns INTEGER PRIMARY KEY
        return int(action_id)

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def resolve_fault_acknowledgement_confirmation(
        self, action_id: int, *, confirmed: bool
    ) -> bool:
        """Resolve one pending acknowledgement candidate to its final outcome.

        The update is narrowly guarded so an unrelated audit row cannot be
        rewritten.  A superseded candidate stays durable as failed evidence;
        it never remains a false successful confirmation.
        """
        outcome = "confirmed" if confirmed else "superseded_by_emergency_stop"
        result: Literal["accepted", "rejected", "failed"] = "accepted" if confirmed else "failed"
        cursor = await self.connection.execute(
            "UPDATE operator_actions SET payload_json = ?, result = ? "
            "WHERE id = ? AND action = ? AND payload_json IN (?, ?)",
            (
                json.dumps({"fault_acknowledgement": outcome}, sort_keys=True),
                result,
                action_id,
                "acknowledge_fault",
                json.dumps({"fault_acknowledgement": "pending_confirmation"}, sort_keys=True),
                json.dumps({"fault_acknowledgement": "confirmed"}, sort_keys=True),
            ),
        )
        await self._commit_connection(self.connection)
        return cursor.rowcount == 1

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def begin_fault_controls_acknowledgement_event(self, run_id: str, generation: int) -> int:
        """Persist a revocable candidate for one fault-lease close event.

        A closed lease can be superseded by a global e-stop while this durable
        event write awaits.  The candidate is therefore deliberately not a
        confirmed close until its caller resolves it through the current
        in-memory generation fence.
        """
        cursor = await self.connection.execute(
            "INSERT INTO roast_events"
            " (run_id, kind, source, monotonic_seconds, recorded_at_utc, payload_json)"
            " VALUES (?, ?, ?, NULL, ?, ?)",
            (
                run_id,
                RoastEventKind.FAULT_CONTROLS_ACKNOWLEDGED.value,
                RoastEventSource.OPERATOR.value,
                _utc_now(),
                json.dumps(
                    {
                        "generation": generation,
                        "status": "pending_confirmation",
                        "outcome": "pending",
                    },
                    sort_keys=True,
                ),
            ),
        )
        await self._commit_connection(self.connection)
        event_id = cursor.lastrowid
        assert event_id is not None  # pragma: no cover - SQLite assigns INTEGER PRIMARY KEY
        return int(event_id)

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def resolve_fault_controls_acknowledgement_event(
        self, event_id: int, *, generation: int, confirmed: bool
    ) -> bool:
        """Resolve one pending fault-lease close event without stale success."""
        payload = (
            {"generation": generation, "status": "closed", "outcome": "confirmed"}
            if confirmed
            else {
                "generation": generation,
                "status": "superseded_by_emergency_stop",
                "outcome": "failed",
            }
        )
        pending = json.dumps(
            {
                "generation": generation,
                "status": "pending_confirmation",
                "outcome": "pending",
            },
            sort_keys=True,
        )
        confirmed_payload = json.dumps(
            {"generation": generation, "status": "closed", "outcome": "confirmed"},
            sort_keys=True,
        )
        cursor = await self.connection.execute(
            "UPDATE roast_events SET payload_json = ? WHERE id = ? AND kind = ? "
            "AND payload_json IN (?, ?)",
            (
                json.dumps(payload, sort_keys=True),
                event_id,
                RoastEventKind.FAULT_CONTROLS_ACKNOWLEDGED.value,
                pending,
                confirmed_payload,
            ),
        )
        await self._commit_connection(self.connection)
        return cursor.rowcount == 1

    @staticmethod
    def _dump(model: BaseModel) -> dict[str, object]:
        return model.model_dump(mode="json")

    @staticmethod
    def _optional_float(value: object) -> float | None:
        """Project one nullable numeric SQLite value as a finite float or ``None``."""
        if value is None:
            return None
        converted = float(cast("float", value))
        return converted if math.isfinite(converted) else None

    @_bounded(_StorageAccess.READ)
    async def read_first_executed_drop_event(self, run_id: str) -> DropEventAnchor | None:
        """Read the first durably recorded executed ``drop_beans`` event.

        Args:
            run_id: The roast run identifier.

        Returns:
            The first durable executed-drop anchor, or ``None`` when no
            closed-grammar event payload proves an executed bean drop.
        """
        async with self.connection.execute(
            "SELECT id, kind, recorded_at_utc, payload_json FROM roast_events"
            " WHERE run_id = ? AND kind = ? ORDER BY id ASC",
            (run_id, RoastEventKind.COMMAND_EXECUTED.value),
        ) as cursor:
            rows = [
                TerminationEventRow(
                    event_id=int(row["id"]),
                    kind=str(row["kind"]),
                    payload_json=None if row["payload_json"] is None else str(row["payload_json"]),
                    recorded_at_utc=None
                    if row["recorded_at_utc"] is None
                    else str(row["recorded_at_utc"]),
                )
                for row in await cursor.fetchall()
            ]
        return select_first_executed_drop_event(rows)

    @_bounded(_StorageAccess.READ)
    async def read_drop_event_recorded_at(self, run_id: str) -> str | None:
        """Read the first executed ``drop_beans`` event timestamp for a run.

        Args:
            run_id: The roast run identifier.

        Returns:
            The first durable executed-drop timestamp, or ``None`` when no
            executed bean drop was persisted.
        """
        anchor = await self.read_first_executed_drop_event(run_id)
        return None if anchor is None else anchor.recorded_at_utc

    @_bounded(_StorageAccess.READ)
    async def read_termination(self, run_id: str) -> RunTermination:
        """Classify persisted abnormal-termination evidence without writing.

        Args:
            run_id: The roast run identifier.

        Returns:
            A fail-closed termination classification. A missing run is never
            returned as ``None`` or interpreted as normal.
        """
        async with self.connection.execute(
            "SELECT outcome FROM roast_runs WHERE id = ?", (run_id,)
        ) as cursor:
            run_row = await cursor.fetchone()
        async with self.connection.execute(
            "SELECT id, kind, payload_json FROM roast_events WHERE run_id = ?"
            " AND kind IN (?, ?, ?) ORDER BY id ASC",
            (
                run_id,
                RoastEventKind.COMMAND_EXECUTED.value,
                RoastEventKind.COMMAND_FAILED.value,
                RoastEventKind.FAULT.value,
            ),
        ) as cursor:
            event_rows = [
                TerminationEventRow(
                    event_id=int(row["id"]),
                    kind=str(row["kind"]),
                    payload_json=None if row["payload_json"] is None else str(row["payload_json"]),
                )
                for row in await cursor.fetchall()
            ]
        async with self.connection.execute(
            "SELECT recorded_at_utc FROM safety_evaluations"
            " WHERE run_id = ? AND verdict = ? ORDER BY id ASC",
            (run_id, SafetyVerdict.EMERGENCY_STOP.value),
        ) as cursor:
            emergency_stop_recorded_at_utc = [
                None if row["recorded_at_utc"] is None else str(row["recorded_at_utc"])
                for row in await cursor.fetchall()
            ]
        return classify_termination(
            run_found=run_row is not None,
            run_outcome=None if run_row is None else cast(str | None, run_row["outcome"]),
            drop_anchor=await self.read_first_executed_drop_event(run_id),
            event_rows=event_rows,
            emergency_stop_recorded_at_utc=emergency_stop_recorded_at_utc,
        )

    @_bounded(_StorageAccess.READ)
    async def read_drop_reading(self, run_id: str) -> DropReading | None:
        """Read a complete authoritative drop temperature and DTR for a run.

        Both queries are read-only and use durable insertion order, so a
        controller restart's reset tick cannot reorder persisted telemetry.

        Args:
            run_id: The roast run identifier.

        Returns:
            The event-anchored or development-row fallback reading, or
            ``None`` when persisted evidence is incomplete.
        """
        async with self.connection.execute(
            "SELECT agent_phase, bean_temp_c, development_percent, recorded_at_utc"
            " FROM telemetry_snapshots WHERE run_id = ? ORDER BY id ASC",
            (run_id,),
        ) as cursor:
            rows = [
                DropReadingRow(
                    agent_phase=str(row["agent_phase"]),
                    bean_temp_c=self._optional_float(row["bean_temp_c"]),
                    development_percent=self._optional_float(row["development_percent"]),
                    recorded_at_utc=None
                    if row["recorded_at_utc"] is None
                    else str(row["recorded_at_utc"]),
                )
                for row in await cursor.fetchall()
            ]
        return select_drop_reading(rows, await self.read_drop_event_recorded_at(run_id))

    @staticmethod
    def _reference_onset_pair(
        candidates: list[object],
        started_at_utc: object,
        fc_at: object,
        clock_rows: list[tuple[aiosqlite.Row, float]],
        usable_rows: list[aiosqlite.Row],
        first_dev: aiosqlite.Row,
    ) -> tuple[float, float] | None:
        """Return a complete safe onset landmark pair, or ``None`` to fall back."""
        onset = earliest_onset_within_event_window(candidates, started_at_utc, fc_at)
        if onset is None:
            return None
        clock_seconds = [seconds for _, seconds in clock_rows]
        if any(
            current < previous
            for previous, current in zip(clock_seconds, clock_seconds[1:], strict=False)
        ):
            return None
        anchors = [(row["recorded_at_utc"], seconds) for row, seconds in clock_rows]
        mapped = utc_to_run_seconds(onset.isoformat(), anchors)
        first_t = RoastStore._optional_float(usable_rows[0]["charge_elapsed_seconds"])
        last_t = RoastStore._optional_float(usable_rows[-1]["charge_elapsed_seconds"])
        first_dev_t = RoastStore._optional_float(first_dev["charge_elapsed_seconds"])
        if (
            mapped is None
            or first_t is None
            or last_t is None
            or first_dev_t is None
            or mapped < first_t
            or mapped > last_t
            or mapped > first_dev_t
        ):
            return None
        temperature = interpolate_at(
            mapped,
            [(row["charge_elapsed_seconds"], row["bean_temp_c"]) for row in usable_rows],
        )
        return None if temperature is None else (mapped, temperature)

    # --- E6-S3: recovery reads, run completion, immutability exceptions ---

    @_bounded(_StorageAccess.READ)
    async def read_latest_run(self) -> PersistedRun | None:
        """The startup recovery read (orchestration plan § Persistence):
        the most recent run with its last persisted phase. None on a
        fresh database."""
        async with self.connection.execute(
            "SELECT id, agent_phase, outcome, started_at_utc, completed_at_utc,"
            " t0_detected_at_utc, ambient_captured, profile_json, config_json"
            " FROM roast_runs"
            " ORDER BY started_at_utc DESC, rowid DESC LIMIT 1"
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        return PersistedRun(
            run_id=str(row["id"]),
            agent_phase=RoastPhase(str(row["agent_phase"])),
            outcome=row["outcome"],  # CHECK-constrained; None when still active
            started_at_utc=str(row["started_at_utc"]),
            completed_at_utc=None
            if row["completed_at_utc"] is None
            else str(row["completed_at_utc"]),
            t0_detected_at_utc=None
            if row["t0_detected_at_utc"] is None
            else str(row["t0_detected_at_utc"]),
            # #463: the explicit flag (SCHEMA_V10), not ``ambient_temp_c IS NOT
            # NULL`` — a captured-but-null reading must still latch.
            ambient_captured=bool(row["ambient_captured"]),
            profile=RoastProfile.model_validate_json(str(row["profile_json"])),
            frozen_config=FrozenRunConfig.model_validate_json(str(row["config_json"])),
        )

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def complete_run(
        self,
        *,
        run_id: str,
        outcome: Literal["completed", "aborted", "faulted"],
        agent_phase: RoastPhase,
        fault_reason: str | None = None,
        log_dir: str | None = None,
        export_manifest: object = None,
        mcp_session_id: str | None = None,
    ) -> None:
        """Finalize a run; from this point the immutability triggers guard
        everything except the operator/cloud fields."""
        now = _utc_now()  # one instant: completed_at == updated_at at completion
        session_assignment = (
            " mcp_session_id = COALESCE(mcp_session_id, ?)"
            if mcp_session_id is None
            else " mcp_session_id = COALESCE(mcp_session_id,"
            " CASE WHEN cloud_enrolled IS NULL AND learning_default_at_start IS NULL"
            " THEN NULL ELSE ? END)"
        )
        cursor = await self.connection.execute(
            "UPDATE roast_runs SET completed_at_utc = ?, outcome = ?, agent_phase = ?,"
            " fault_reason = ?, log_dir = ?, export_manifest_json = ?, updated_at_utc = ?,"
            + session_assignment
            + " WHERE id = ?",
            _private_parameters(
                now,
                outcome,
                agent_phase.value,
                fault_reason,
                log_dir,
                None if export_manifest is None else json.dumps(export_manifest, sort_keys=True),
                now,
                mcp_session_id,
                run_id,
            ),
        )
        await self._commit_connection(self.connection)
        if cursor.rowcount == 0:
            raise RuntimeError(f"no roast_run with id {run_id!r}")

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def finalize_stale_faulted_run(self, run_id: str) -> None:
        """Terminally finalise a prior-session unfinalised FAULTED run (#331).

        On restart, a previous session's faulted run that the operator never
        acknowledged is still ``completed_at_utc IS NULL`` — which ``active_run``
        treats as live, so it is restored as the ACTIVE run and blocks the UI from
        starting a fresh roast. This stamps ``completed_at`` with outcome
        ``faulted`` so the stale run lands in HISTORY (terminal) instead of being
        recovered as active — a fresh boot is then clean/idle.

        Distinct from :meth:`complete_run`: it deliberately does NOT touch
        ``fault_reason`` (or any diagnostic field) — the reason persisted when the
        run first faulted last session is PRESERVED for diagnosis. It only flips
        the run terminal; ``agent_phase`` stays ``faulted``.

        The UPDATE is GUARDED to a genuinely-faulted, unfinalised run
        (``agent_phase = 'faulted' AND completed_at_utc IS NULL``) so the method
        can never terminalise an ACTIVE non-faulted run — it matches its name /
        contract, and accidental misuse raises rather than silently corrupting a
        live roast. A non-matching id/phase touches no row and raises.

        This is a STORE write only — it resumes nothing, issues no MCP write, and
        does not touch heat/fan (the restart-never-auto-resumes invariant is about
        actuation, untouched here).
        """
        now = _utc_now()  # one instant: completed_at == updated_at at finalisation
        cursor = await self.connection.execute(
            "UPDATE roast_runs SET completed_at_utc = ?, outcome = 'faulted',"
            " updated_at_utc = ? WHERE id = ? AND completed_at_utc IS NULL"
            " AND agent_phase = ?",
            (now, now, run_id, RoastPhase.FAULTED.value),
        )
        await self._commit_connection(self.connection)
        if cursor.rowcount == 0:
            raise RuntimeError(f"no unfinalized FAULTED roast_run with id {run_id!r}")

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def finalize_orphaned_run(self, run_id: str, *, recency_window_seconds: float) -> None:
        """Terminally finalise an operator-cleared STALE run (#525), or raise.

        Generalises :meth:`finalize_stale_faulted_run` for the OPERATOR-invoked
        case: any unfinalised phase (not just ``faulted``) that the caller has
        already established is not its own tracked active run (guard (a), the
        service layer's ``run_id != self.active_run_id`` check — this method
        has no visibility into that and does not re-check it). Stamps
        ``completed_at_utc`` / ``outcome = 'aborted'`` / ``updated_at_utc`` in
        one instant; ``agent_phase`` and ``fault_reason`` are left UNTOUCHED,
        mirroring :meth:`finalize_stale_faulted_run`'s preserve-diagnosis
        rationale — this finalises an already-abandoned run, it does not
        reclassify what happened during it.

        Two independent atomicity guards, both evaluated against the CURRENT
        row at the instant of the write (never a value read moments earlier):

        1. ``completed_at_utc IS NULL`` in the UPDATE's own WHERE clause (#525
           guard (b)) — a concurrent finalize (another clear, a legitimate
           completion) loses the race cleanly: this call's rowcount is 0 and
           it raises, never silently re-finalising an already-terminal row.
        2. Guard (c) is a TWO-CLAUSE liveness gate (recent WRITE-recency OR
           recent START-recency), safety-reviewer PASS-WITH-CONDITIONS +
           PR #548 round-1 P1 fold — closes the gap guard (a) structurally
           cannot: a single process can only ever attest to its OWN
           active-run pointer, never to whether some OTHER process is
           live-driving this exact run_id.

           2a. A ``NOT EXISTS`` telemetry-recency subquery: a live roast
               persists a telemetry row on every controller tick (throttled
               only by ``telemetry_log_interval_seconds``, never by phase),
               so ANY row within the EFFECTIVE window (see ``Args`` — PR
               #548 round-2 P1: derived from the run's OWN frozen config,
               never just the answering process's, since the two can
               genuinely differ in the exact cross-process case this whole
               gate exists for) of now is durable, shared-DB evidence that
               some process is actively ticking this run.
           2b. ``started_at_utc <= threshold`` (the P1 fold): clause 2a alone
               has a real hole in the window BEFORE the first tick.
               ``RoastRunner.start()`` drives ``controller.start_run()`` —
               which issues the profile's initial heat/fan through the
               safety policy — and returns BEFORE ``run()``'s scheduler ever
               calls ``tick_once()`` (the sole caller of
               ``_publish_and_persist_telemetry``). So a run created moments
               ago can have heat/fan ACTIVELY COMMANDED with ZERO telemetry
               rows — clause 2a alone would pass ``NOT EXISTS`` and let an
               impostor process finalise a row whose hardware is being
               driven right now. Requiring the run to ALSO be older than the
               SAME recency window closes this: a genuinely stale orphan is
               by definition minutes old, so this costs a real orphan
               nothing, while a just-started run (regardless of whether its
               first tick has landed yet) is refused with the same
               ``RunActivelyDrivenError`` / "actively driven" 409 as clause
               2a. Uses the IDENTICAL ``threshold`` string as 2a (same
               format-contract constraint applies) — not a separate window,
               so there is only one recency budget to reason about.

           Together: this generalises "MCP-state gate: never clear while the
           machine could be hot" (#525's original ask) into an honest
           DB-liveness check across the run's WHOLE unfinalised lifetime, not
           just from tick 1 onward — an own-process MCP-idle read cannot
           observe a DIFFERENT process's roaster, so it would be a no-op at
           best and misleading at worst; recent telemetry OR a recent start
           is the one signal any process can trust regardless of who is
           driving the run.

        This is a STORE write only — it resumes nothing, issues no MCP write,
        and never touches heat/fan (the restart-never-auto-resumes invariant
        is about actuation, untouched here).

        Args:
            run_id: The stranded run to finalise.
            recency_window_seconds: The ANSWERING process's own recency
                window (scaled against ITS configured
                ``telemetry_log_interval_seconds`` — never a bare constant).
                This is a fail-closed FLOOR, not necessarily the effective
                window: PR #548 round-2 P1 — the answering process may not
                be the run's OWNER, and the two processes' configured
                ``telemetry_log_interval_seconds`` can genuinely differ (the
                exact cross-process case this whole gate exists for). The
                EFFECTIVE window used for both clauses is
                ``max(recency_window_seconds, the run's OWN frozen interval ×
                4, 20.0)`` — read from the target run's own frozen
                ``config_json`` (immutable once written; no race to guard
                against, unlike ``completed_at_utc``/telemetry). Taking the
                LARGER of the two is the fail-closed direction: a wider
                window only makes the clear HARDER, never easier, so an
                impostor process with a shorter-interval config can never
                use its own narrower window to slip past an owner's
                genuinely slower cadence. Falls back to
                ``recency_window_seconds`` alone if the run predates the
                ``config_json``/``telemetry_log_interval_seconds`` key (not
                reachable in practice — the column is ``NOT NULL`` since
                schema v1 — but a missing key degrades safely rather than
                raising).

        Raises:
            RuntimeError: No unfinalised run matches ``run_id`` (unknown id,
                or it was already finalised — guard (b)).
            RunActivelyDrivenError: A telemetry row exists inside the
                EFFECTIVE recency window (clause 2a), OR the run started
                within it (clause 2b, the pre-first-tick P1 fold) — guard
                (c): some process is still driving this run.
        """
        row_cursor = await self.connection.execute(
            "SELECT json_extract(config_json, '$.controller.telemetry_log_interval_seconds')"
            " FROM roast_runs WHERE id = ?",
            (run_id,),
        )
        interval_row = await row_cursor.fetchone()
        owner_interval = None if interval_row is None else interval_row[0]
        # The run's OWN window, mirroring the answering process's own
        # max(floor, 4x interval) scaling exactly (RoastService's
        # _stale_session_recency_window_seconds) — computed here so a run
        # frozen with a slower cadence gets the SAME margin an owning
        # process would apply to itself, regardless of who is asking.
        owner_window_seconds = (
            None if owner_interval is None else max(20.0, 4.0 * float(owner_interval))
        )
        effective_window_seconds = (
            recency_window_seconds
            if owner_window_seconds is None
            else max(recency_window_seconds, owner_window_seconds)
        )
        # Format contract (safety-reviewer note): this must stay
        # datetime.now(UTC).isoformat() (a "+00:00" offset, matching
        # _utc_now()'s telemetry-write format) — a "Z"-suffixed or naive
        # datetime would silently break the lexicographic TEXT comparison
        # below (SQLite has no datetime type; every ">"/"<=" here is a plain
        # string compare, correct ONLY because every writer — telemetry AND
        # roast_runs.started_at_utc — uses this exact form). The SAME
        # threshold string backs both clause 2a and clause 2b (one recency
        # budget, not two independently-drifting windows.
        threshold = (datetime.now(UTC) - timedelta(seconds=effective_window_seconds)).isoformat()
        now = _utc_now()  # one instant: completed_at == updated_at at finalisation
        cursor = await self.connection.execute(
            "UPDATE roast_runs SET completed_at_utc = ?, outcome = 'aborted',"
            " updated_at_utc = ? WHERE id = ? AND completed_at_utc IS NULL"
            # Clause 2b (P1 fold): a run started WITHIN the recency window is
            # refused regardless of telemetry — closes the pre-first-tick gap.
            " AND started_at_utc <= ?"
            " AND NOT EXISTS ("
            "   SELECT 1 FROM telemetry_snapshots"
            "   WHERE telemetry_snapshots.run_id = roast_runs.id"
            "   AND telemetry_snapshots.recorded_at_utc > ?"
            " )",
            (now, now, run_id, threshold, threshold),
        )
        await self._commit_connection(self.connection)
        if cursor.rowcount == 0:
            # Disambiguate: already finalized / unknown id (RuntimeError) vs.
            # blocked by guard (c)'s recency check — either clause 2a or 2b
            # (RunActivelyDrivenError) — a follow-up read against the row the
            # WHERE clause actually saw.
            completed_cursor = await self.connection.execute(
                "SELECT completed_at_utc FROM roast_runs WHERE id = ?", (run_id,)
            )
            completed_row = await completed_cursor.fetchone()
            if completed_row is None or completed_row["completed_at_utc"] is not None:
                raise RuntimeError(f"no unfinalized roast_run with id {run_id!r}")
            raise RunActivelyDrivenError(
                f"roast_run {run_id!r} has telemetry within the last "
                f"{effective_window_seconds:.0f}s — some process is actively driving it"
            )

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def set_operator_rating(
        self, run_id: str, *, rating: Literal[1, 2, 3, 4, 5], notes: str | None | Absent = ABSENT
    ) -> None:
        """Operator self-rating — one of the explicit immutability
        exceptions on completed runs (plan §5). Completed runs only: the
        store enforces the contract so E7 never has to (an in-progress
        run cannot be silently stamped with a rating)."""
        cursor = await self.connection.execute(
            "UPDATE roast_runs SET operator_rating = ?,"
            " operator_notes = CASE WHEN ? THEN operator_notes ELSE ? END,"
            " updated_at_utc = ? WHERE id = ? AND completed_at_utc IS NOT NULL",
            _private_parameters(
                rating, notes is ABSENT, None if notes is ABSENT else notes, _utc_now(), run_id
            ),
        )
        await self._commit_connection(self.connection)
        if cursor.rowcount == 0:
            raise RuntimeError(f"no completed roast_run with id {run_id!r}")

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def set_roasted_weight(self, run_id: str, *, roasted_weight_grams: float) -> None:
        """Operator-entered roasted-out weight (#388) — completed runs only.

        The same immutability-exception lifecycle as :meth:`set_operator_rating`:
        captured post-roast after weighing, guarded to completed runs so an
        in-progress run cannot be stamped. The weight-loss % is derived on read,
        never stored.

        The roasted weight must not exceed the EFFECTIVE charge (the
        corrected charge when present, else the frozen profile default) —
        folded into the UPDATE's own ``WHERE`` clause (#520 round-2 P3) so the
        bound is checked ATOMICALLY against the row's CURRENT state, not a
        value the caller read moments earlier: two concurrent corrections
        (this call and a racing :meth:`set_corrected_charge`) could otherwise
        each pass an API-layer pre-check against a stale snapshot. A
        zero-``rowcount`` UPDATE is then disambiguated by a follow-up read —
        "unknown/in-progress" (:class:`RuntimeError`) vs. "physically
        impossible against the current row" (:class:`PhysicallyImpossibleWeightError`).

        Args:
            run_id: The completed run to update.
            roasted_weight_grams: The roasted-out weight in grams (> 0; the API
                model enforces the bound before this is called — this is the
                atomic BACKSTOP, not the primary UX feedback path).

        Raises:
            RuntimeError: The run is unknown or still in progress.
            PhysicallyImpossibleWeightError: The write would exceed the
                run's current effective charge weight.
        """
        cursor = await self.connection.execute(
            "UPDATE roast_runs SET roasted_weight_grams = ?, updated_at_utc = ?"
            " WHERE id = ? AND completed_at_utc IS NOT NULL"
            " AND ? <= COALESCE(corrected_charge_grams,"
            "   json_extract(profile_json, '$.bean_weight_grams'))",
            (roasted_weight_grams, _utc_now(), run_id, roasted_weight_grams),
        )
        await self._commit_connection(self.connection)
        if cursor.rowcount == 0:
            await self._raise_disambiguated_weight_error(run_id)

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def set_corrected_charge(self, run_id: str, *, corrected_charge_grams: float) -> None:
        """Operator-entered CHARGE-weight correction (#520) — completed runs only.

        The same immutability-exception lifecycle as :meth:`set_roasted_weight`:
        the frozen ``profile_json.bean_weight_grams`` stays untouched (it is what
        the controller/advisor actually ran with) — the corrected value lands in
        this separate column instead. Derived weight-loss % on read prefers this
        value over the frozen charge weight when present (see ``read_run`` /
        ``list_runs``).

        The correction must not fall below the run's CURRENT
        ``roasted_weight_grams`` (when one exists) — folded into the UPDATE's
        own ``WHERE`` clause (#520 round-2 P3), the same atomicity fix as
        :meth:`set_roasted_weight`'s own bound, closing the identical race in
        the other direction.

        Args:
            run_id: The completed run to update.
            corrected_charge_grams: The corrected green/charge weight in grams
                (> 0; the API model enforces the bound, plus the
                not-below-roasted-weight physical-sanity check, before this is
                called — this is the atomic BACKSTOP, not the primary UX
                feedback path).

        Raises:
            RuntimeError: The run is unknown or still in progress.
            PhysicallyImpossibleWeightError: The write would fall below the
                run's current roasted-out weight.
        """
        cursor = await self.connection.execute(
            "UPDATE roast_runs SET corrected_charge_grams = ?, updated_at_utc = ?"
            " WHERE id = ? AND completed_at_utc IS NOT NULL"
            " AND (roasted_weight_grams IS NULL OR ? >= roasted_weight_grams)",
            (corrected_charge_grams, _utc_now(), run_id, corrected_charge_grams),
        )
        await self._commit_connection(self.connection)
        if cursor.rowcount == 0:
            await self._raise_disambiguated_weight_error(run_id)

    async def _raise_disambiguated_weight_error(self, run_id: str) -> None:
        """Distinguish a zero-``rowcount`` weight/charge UPDATE's cause (#520
        round-2 P3): unknown/in-progress run vs. a physically-impossible
        write against the row's current state. Shared by
        :meth:`set_roasted_weight` / :meth:`set_corrected_charge` so the two
        atomic ``WHERE``-clause bounds report the same error shape.

        Raises:
            RuntimeError: No completed run matches ``run_id``.
            PhysicallyImpossibleWeightError: The run exists and is completed,
                so the UPDATE's zero rowcount can only be the cross-value
                bound.
        """
        async with self.connection.execute(
            "SELECT 1 FROM roast_runs WHERE id = ? AND completed_at_utc IS NOT NULL",
            (run_id,),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            raise RuntimeError(f"no completed roast_run with id {run_id!r}")
        raise PhysicallyImpossibleWeightError(
            f"roast_run {run_id!r}: the write is physically impossible against "
            f"the run's current roasted/charge weights"
        )

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def set_run_excluded(self, run_id: str, *, excluded: bool) -> None:
        """Soft-exclude (or restore) a completed run from history/corpus (#582).

        The same completed-only immutability-exception lifecycle as
        :meth:`set_operator_rating` / :meth:`set_roasted_weight` /
        :meth:`set_corrected_charge`: a discard/restore is entered after the
        roast has finished (``completed_at_utc IS NOT NULL``), so an
        in-progress run can never be silently hidden mid-roast. Reversible by
        design — calling this again with the opposite value un-discards a
        run. Nothing else is touched: the run row, its telemetry, events,
        safety/advisor/command rows, and any exported audio stay exactly as
        they were (soft flag, never a delete — the store has no delete-run
        path at all, see the v2 ``BEFORE DELETE`` trigger).

        Args:
            run_id: The completed run to discard or restore.
            excluded: ``True`` to discard (hide from history + corpus
                retrieval), ``False`` to restore.

        Raises:
            RuntimeError: No completed run matches ``run_id``.
        """
        cursor = await self.connection.execute(
            "UPDATE roast_runs SET excluded = ?, updated_at_utc = ?"
            " WHERE id = ? AND completed_at_utc IS NOT NULL",
            (1 if excluded else 0, _utc_now(), run_id),
        )
        await self._commit_connection(self.connection)
        if cursor.rowcount == 0:
            raise RuntimeError(f"no completed roast_run with id {run_id!r}")

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def add_tasting(
        self,
        run_id: str,
        *,
        stars: Literal[1, 2, 3, 4, 5],
        notes: str | None = None,
        tasted_at_utc: str | None = None,
        brew_method: BrewMethod | None = None,
        grind_note: str | None = None,
        attributes: list[TastingAttribute] | None = None,
        defects: list[TastingDefect] | None = None,
    ) -> RoastTasting:
        """Append one tasting entry (#522, D91) — completed runs only.

        The same completed-only lifecycle as :meth:`set_operator_rating`, but this
        table has no immutability-trigger exception to lean on: ``roast_tastings``
        is a separate append-only table (see ``SCHEMA_V11_TASTINGS``), so the
        completed-run guard is an explicit existence check here rather than an
        UPDATE ``rowcount``. A revisit tasting is always a NEW row — this method
        never updates an existing entry.

        Args:
            run_id: The completed run this tasting belongs to.
            stars: 1-5 star rating (mirrors :meth:`set_operator_rating`).
            notes: Optional free-text tasting notes.
            tasted_at_utc: Optional UTC ISO-8601 instant the tasting happened
                (distinct from ``recorded_at_utc``, stamped here). Left ``None``
                (not defaulted to "now") when the operator does not supply one.
            brew_method: Optional brew method (``models.BrewMethod``).
            grind_note: Optional free-text grind note.
            attributes: Optional positive attribute tags (``models.TastingAttribute``).
            defects: Optional defect tags (``models.TastingDefect``).

        Returns:
            The persisted :class:`RoastTasting`, including its assigned id.

        Raises:
            RuntimeError: The run is unknown or still in progress.
        """
        async with self.connection.execute(
            "SELECT 1 FROM roast_runs WHERE id = ? AND completed_at_utc IS NOT NULL",
            (run_id,),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            raise RuntimeError(f"no completed roast_run with id {run_id!r}")
        recorded_at = _utc_now()
        cursor = await self.connection.execute(
            "INSERT INTO roast_tastings (run_id, tasted_at_utc, recorded_at_utc, stars,"
            " notes, brew_method, grind_note, attributes_json, defects_json)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run_id,
                tasted_at_utc,
                recorded_at,
                stars,
                notes,
                brew_method,
                grind_note,
                json.dumps(attributes or [], sort_keys=True),
                json.dumps(defects or [], sort_keys=True),
            ),
        )
        await self._commit_connection(self.connection)
        tasting_id = cursor.lastrowid
        assert tasting_id is not None  # pragma: no cover — AUTOINCREMENT always assigns one
        return RoastTasting(
            id=tasting_id,
            tasted_at_utc=tasted_at_utc,
            recorded_at_utc=recorded_at,
            stars=stars,
            notes=notes,
            brew_method=brew_method,
            grind_note=grind_note,
            attributes=list(attributes) if attributes else [],
            defects=list(defects) if defects else [],
        )

    @_bounded(_StorageAccess.READ)
    async def list_tastings(self, run_id: str) -> list[RoastTasting]:
        """Every tasting entry for a run, oldest first (#522) — the natural
        revisit order (first taste, then any later refinement). Empty list for a
        run with no tastings yet or an unknown run id (mirrors ``read_run``'s
        ``None``-for-unknown convention at the collection level: an empty list,
        not an error, since "no tastings" and "unknown run" both render the
        same empty state and the caller already 404s on the run itself)."""
        async with self.connection.execute(
            "SELECT id, tasted_at_utc, recorded_at_utc, stars, notes, brew_method,"
            " grind_note, attributes_json, defects_json FROM roast_tastings"
            " WHERE run_id = ? ORDER BY id ASC",
            (run_id,),
        ) as cursor:
            rows = await cursor.fetchall()
        return [
            RoastTasting(
                id=int(row["id"]),
                tasted_at_utc=None if row["tasted_at_utc"] is None else str(row["tasted_at_utc"]),
                recorded_at_utc=str(row["recorded_at_utc"]),
                stars=int(row["stars"]),
                notes=None if row["notes"] is None else str(row["notes"]),
                brew_method=None
                if row["brew_method"] is None
                else cast(BrewMethod, str(row["brew_method"])),
                grind_note=None if row["grind_note"] is None else str(row["grind_note"]),
                attributes=cast(
                    list[TastingAttribute],
                    [] if row["attributes_json"] is None else json.loads(row["attributes_json"]),
                ),
                defects=cast(
                    list[TastingDefect],
                    [] if row["defects_json"] is None else json.loads(row["defects_json"]),
                ),
            )
            for row in rows
        ]

    # --- E7-S1: API read paths (component plan §6) ---
    #
    # Read-only projections backing the REST surface. They return the typed
    # response models from models.py directly: the SQL-to-DTO mapping belongs
    # with the schema it reads, and the store already owns every other
    # persistence concern (writes, recovery reads, immutability).

    @_bounded(_StorageAccess.READ)
    async def active_run(self) -> PersistedRun | None:
        """The current in-progress run, or ``None``.

        "Active" means a run with no ``completed_at_utc`` — ``complete_run``
        stamps that field for every terminal outcome (completed, aborted,
        *and* faulted), so a faulted/finished run never counts as active.
        Backs the ``POST /api/roasts`` 409 guard and the health route's
        active-run id; survives restart because it reads persisted state, not
        in-memory flags."""
        async with self.connection.execute(
            "SELECT id, agent_phase, outcome, started_at_utc, completed_at_utc,"
            " profile_json FROM roast_runs WHERE completed_at_utc IS NULL"
            " ORDER BY started_at_utc DESC, rowid DESC LIMIT 1"
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        return PersistedRun(
            run_id=str(row["id"]),
            agent_phase=RoastPhase(str(row["agent_phase"])),
            outcome=row["outcome"],
            started_at_utc=str(row["started_at_utc"]),
            completed_at_utc=None
            if row["completed_at_utc"] is None
            else str(row["completed_at_utc"]),
            profile=RoastProfile.model_validate_json(str(row["profile_json"])),
        )

    @_bounded(_StorageAccess.READ)
    async def list_runs(self) -> list[RoastSummary]:
        """The roast history list (plan §6): newest first.

        Development percent comes from the run's latest non-null telemetry
        snapshot via a correlated subquery — one statement, no N+1 — and is
        ``None`` for a run that never recorded one.

        First-crack time is the chronologically earliest accepted ``first_crack``
        event, except an MCP event may use the earliest valid backdated onset in
        state snapshots persisted at or after that confirmation. Operator,
        legacy, malformed, absent, and out-of-window onset paths retain the event
        timestamp. Unlike the exporter’s whole-run diagnostic sweep, this history
        projection deliberately considers only post-confirmation state.

        The subquery orders by ``recorded_at_utc`` (the event time), NOT by the
        insertion ``id``: ``record_event`` accepts an explicit ``recorded_at_utc``,
        so a later-inserted event can carry an earlier timestamp, and ordering by
        ``id`` would then return the wrong FC time. The stored value is always
        ``datetime.now(UTC).isoformat()`` (see :func:`_utc_now`) — a fixed-width
        ISO-8601 string with a constant ``+00:00`` offset — so a lexicographic
        ``ORDER BY`` on the text column is also chronological.

        Advisor stats (#184) — consults, clamped, rejected, failed — are
        aggregated here from ``advisor_decisions`` so the history list no longer
        N+1s ``GET /api/roasts/{id}/timeline`` to derive them client-side. The
        counts are FK-exact: ``consults`` is every persisted decision row;
        ``failed`` is those whose ``status`` is not ``ok``; ``clamped`` /
        ``rejected`` count a consult against its linked safety evaluation. The
        ``idx_advisor_run_tick`` index covers the advisor lookups; all are
        correlated subqueries (one statement, no N+1). A NULL or dangling
        advisor-side safety FK counts as neither clamped nor rejected, so pre-FK
        rows under-report rather than guessing from a non-unique tick. A run with
        no advisor decisions yields zeros, which the SPA renders as "no advice".

        The clamp/reject verdict values the clamped/rejected subqueries compare
        against are sourced from the typed :class:`SafetyVerdict` enum
        (``SafetyVerdict.CLAMP.value`` / ``SafetyVerdict.REJECT.value``) and
        **bound as query parameters**, never raw SQL string literals (D15: a
        verdict rename must surface as a type error, not silently dodge the
        compare).

        A discarded run (``excluded = 1``, #582) is filtered out of this list
        entirely — the whole point of the soft-exclude flag is to keep a
        bad-data roast out of the operator-facing history surface without
        deleting it. Its row, telemetry, events, and every child table stay
        untouched; :meth:`read_run` still returns it (carrying
        ``excluded=True``) for a direct link."""
        async with self.connection.execute(
            "SELECT r.id, r.started_at_utc, r.completed_at_utc, r.agent_phase,"
            " r.outcome, r.profile_json, r.operator_rating, r.roasted_weight_grams,"
            " r.corrected_charge_grams,"
            " r.ambient_temp_c, r.ambient_humidity_pct, r.ambient_pressure_hpa,"
            " (SELECT t.development_percent FROM telemetry_snapshots t"
            "  WHERE t.run_id = r.id AND t.development_percent IS NOT NULL"
            "  ORDER BY t.id DESC LIMIT 1) AS dev_pct,"
            " (SELECT e.recorded_at_utc FROM roast_events e"
            "  WHERE e.run_id = r.id AND e.kind = 'first_crack'"
            "  ORDER BY e.recorded_at_utc ASC, e.id ASC LIMIT 1) AS fc_at,"
            " (SELECT e.source FROM roast_events e"
            "  WHERE e.run_id = r.id AND e.kind = 'first_crack'"
            "  ORDER BY e.recorded_at_utc ASC, e.id ASC LIMIT 1) AS fc_source,"
            " (SELECT COUNT(*) FROM advisor_decisions a"
            "  WHERE a.run_id = r.id) AS advisor_consults,"
            " (SELECT COUNT(*) FROM advisor_decisions a"
            "  WHERE a.run_id = r.id AND a.status != 'ok') AS advisor_failed,"
            " (SELECT COUNT(*) FROM advisor_decisions a WHERE a.run_id = r.id AND"
            "  (SELECT s.verdict FROM safety_evaluations s"
            "   WHERE s.id = a.safety_evaluation_id) = ?) AS advisor_clamped,"
            " (SELECT COUNT(*) FROM advisor_decisions a WHERE a.run_id = r.id AND"
            "  (SELECT s.verdict FROM safety_evaluations s"
            "   WHERE s.id = a.safety_evaluation_id) = ?) AS advisor_rejected"
            " FROM roast_runs r WHERE r.excluded = 0"
            " ORDER BY r.started_at_utc DESC, r.rowid DESC",
            # D15: the verdict values bound as query parameters come from the typed
            # SafetyVerdict enum, never raw SQL string literals — a rename of an
            # enum member is a pyright error here, not a silently-passing string.
            (SafetyVerdict.CLAMP.value, SafetyVerdict.REJECT.value),
        ) as cursor:
            rows = await cursor.fetchall()
        onset_candidates: dict[str, list[object]] = {}
        onset_query = (
            "SELECT t.run_id, CASE WHEN json_valid(t.raw_state_json) "
            "THEN json_extract(t.raw_state_json, '$.first_crack_status.detected_at_utc') END "
            "AS onset_candidate FROM telemetry_snapshots t "
            "WHERE EXISTS (SELECT 1 FROM roast_runs r WHERE r.id = t.run_id "
            "AND r.excluded = 0) AND EXISTS (SELECT 1 FROM roast_events e "
            "WHERE e.id = (SELECT first_event.id FROM roast_events first_event "
            "WHERE first_event.run_id = t.run_id AND first_event.kind = 'first_crack' "
            "ORDER BY first_event.recorded_at_utc ASC, first_event.id ASC LIMIT 1) "
            "AND e.source = ? AND t.recorded_at_utc >= e.recorded_at_utc) "
            "GROUP BY t.run_id, CASE WHEN json_valid(t.raw_state_json) "
            "THEN json_extract(t.raw_state_json, '$.first_crack_status.detected_at_utc') END"
        )
        async with self.connection.execute(onset_query, (RoastEventSource.MCP.value,)) as cursor:
            for onset_row in await cursor.fetchall():
                onset_candidates.setdefault(str(onset_row["run_id"]), []).append(
                    onset_row["onset_candidate"]
                )
        summaries: list[RoastSummary] = []
        for row in rows:
            profile = RoastProfile.model_validate_json(str(row["profile_json"]))
            roasted_weight = self._optional_float(row["roasted_weight_grams"])
            corrected_charge = self._optional_float(row["corrected_charge_grams"])
            first_crack_at = None if row["fc_at"] is None else str(row["fc_at"])
            if is_mcp_first_crack_source(row["fc_source"]):
                onset = earliest_onset_within_event_window(
                    onset_candidates.get(str(row["id"]), []), row["started_at_utc"], row["fc_at"]
                )
                if onset is not None:
                    first_crack_at = onset.isoformat()
            summaries.append(
                RoastSummary(
                    id=str(row["id"]),
                    started_at_utc=str(row["started_at_utc"]),
                    completed_at_utc=None
                    if row["completed_at_utc"] is None
                    else str(row["completed_at_utc"]),
                    first_crack_at_utc=first_crack_at,
                    agent_phase=RoastPhase(str(row["agent_phase"])),
                    outcome=row["outcome"],
                    bean_origin=profile.bean_origin,
                    bean_varietal=profile.bean_varietal,
                    country=profile.country,
                    bean_species=profile.bean_species,
                    is_blend=profile.is_blend,
                    processing=profile.processing,
                    altitude_m=profile.altitude_m,
                    rating=None if row["operator_rating"] is None else int(row["operator_rating"]),
                    roasted_weight_grams=roasted_weight,
                    corrected_charge_grams=corrected_charge,
                    weight_loss_percent=weight_loss_percent(
                        charge_weight_grams=corrected_charge or profile.bean_weight_grams,
                        roasted_weight_grams=roasted_weight,
                    ),
                    development_percent=self._optional_float(row["dev_pct"]),
                    advisor_consults=int(row["advisor_consults"]),
                    advisor_failed=int(row["advisor_failed"]),
                    advisor_clamped=int(row["advisor_clamped"]),
                    advisor_rejected=int(row["advisor_rejected"]),
                    ambient_temp_c=self._optional_float(row["ambient_temp_c"]),
                    ambient_humidity_pct=self._optional_float(row["ambient_humidity_pct"]),
                    ambient_pressure_hpa=self._optional_float(row["ambient_pressure_hpa"]),
                    # Always False here: the WHERE clause above already filters
                    # excluded=1 rows out of this list entirely (#582).
                    excluded=False,
                )
            )
        return summaries

    @_bounded(_StorageAccess.READ)
    async def read_run(self, run_id: str) -> RoastDetail | None:
        """Run detail (plan §6): profile, phase, outcome, export manifest.
        ``None`` when no run has that id.

        Unlike :meth:`list_runs`, this returns a discarded run (``excluded =
        1``, #582) too — carrying ``excluded=True`` — so a direct link to a
        discarded roast still works; only the history list hides it."""
        async with self.connection.execute(
            "SELECT id, agent_phase, profile_json, outcome, started_at_utc,"
            " completed_at_utc, fault_reason, operator_rating, operator_notes,"
            " roasted_weight_grams, corrected_charge_grams, ambient_temp_c,"
            " ambient_humidity_pct, ambient_pressure_hpa,"
            # #1150: a faulted run's export is attached beside the immutable row.
            " COALESCE(roast_runs.export_manifest_json, faulted_run_exports.export_manifest_json)"
            " AS export_manifest_json,"
            " excluded"
            " FROM roast_runs LEFT JOIN faulted_run_exports"
            " ON faulted_run_exports.run_id = roast_runs.id WHERE id = ?",
            (run_id,),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        manifest = (
            None
            if row["export_manifest_json"] is None
            else LogManifest.model_validate_json(str(row["export_manifest_json"]))
        )
        agent_phase = RoastPhase(str(row["agent_phase"]))
        profile = RoastProfile.model_validate_json(str(row["profile_json"]))
        roasted_weight = self._optional_float(row["roasted_weight_grams"])
        corrected_charge = self._optional_float(row["corrected_charge_grams"])
        return RoastDetail(
            id=str(row["id"]),
            agent_phase=agent_phase,
            profile=profile,
            outcome=row["outcome"],
            started_at_utc=str(row["started_at_utc"]),
            completed_at_utc=None
            if row["completed_at_utc"] is None
            else str(row["completed_at_utc"]),
            fault_reason=None if row["fault_reason"] is None else str(row["fault_reason"]),
            rating=None if row["operator_rating"] is None else int(row["operator_rating"]),
            notes=None if row["operator_notes"] is None else str(row["operator_notes"]),
            roasted_weight_grams=roasted_weight,
            corrected_charge_grams=corrected_charge,
            weight_loss_percent=weight_loss_percent(
                charge_weight_grams=corrected_charge or profile.bean_weight_grams,
                roasted_weight_grams=roasted_weight,
            ),
            export_manifest=manifest,
            # Derived read-only from the phase (E10 option (a)): the SPA's action
            # bar mirrors this set; the live SSE phase_changed frame re-sends it.
            enabled_actions=enabled_operator_actions(agent_phase),
            ambient_temp_c=self._optional_float(row["ambient_temp_c"]),
            ambient_humidity_pct=self._optional_float(row["ambient_humidity_pct"]),
            ambient_pressure_hpa=self._optional_float(row["ambient_pressure_hpa"]),
            excluded=bool(row["excluded"]),
        )

    @_bounded(_StorageAccess.READ)
    async def read_telemetry_points(
        self, run_id: str, *, downsample: int = 1
    ) -> list[TelemetryPoint]:
        """Insertion-ordered telemetry snapshots, sampled every ``downsample`` rows.

        ``downsample`` must be >= 1; ``1`` returns every snapshot. The stride
        is index-based and keeps the first row, so the series start is stable
        regardless of stride. The durable insertion id owns chronology because
        the process-local tick counter restarts at zero after agent recovery."""
        if downsample < 1:
            raise ValueError("downsample must be >= 1")
        async with self.connection.execute(
            "SELECT tick, elapsed_seconds, agent_phase, bean_temp_c, env_temp_c,"
            " bean_ror_c_per_min, env_ror_c_per_min, heat_level_percent,"
            " fan_level_percent, cooling_on, development_percent, charge_elapsed_seconds"
            ", post_fc_recovery_enabled, post_fc_heat_authority_state,"
            " post_fc_ror_setpoint_c_per_min, post_fc_smoothed_ror_c_per_min,"
            " post_fc_effective_heat_ceiling_percent"
            " FROM telemetry_snapshots WHERE run_id = ? ORDER BY id ASC",
            (run_id,),
        ) as cursor:
            rows = list(await cursor.fetchall())
        sampled = rows[::downsample]
        return [
            TelemetryPoint(
                tick=int(row["tick"]),
                elapsed_seconds=self._optional_float(row["elapsed_seconds"]),
                agent_phase=RoastPhase(str(row["agent_phase"])),
                bean_temp_c=self._optional_float(row["bean_temp_c"]),
                env_temp_c=self._optional_float(row["env_temp_c"]),
                bean_ror_c_per_min=self._optional_float(row["bean_ror_c_per_min"]),
                env_ror_c_per_min=self._optional_float(row["env_ror_c_per_min"]),
                heat_level_percent=None
                if row["heat_level_percent"] is None
                else int(row["heat_level_percent"]),
                fan_level_percent=None
                if row["fan_level_percent"] is None
                else int(row["fan_level_percent"]),
                cooling_on=None if row["cooling_on"] is None else bool(row["cooling_on"]),
                development_percent=self._optional_float(row["development_percent"]),
                charge_elapsed_seconds=self._optional_float(row["charge_elapsed_seconds"]),
                post_fc_recovery_enabled=None
                if row["post_fc_recovery_enabled"] is None
                else bool(row["post_fc_recovery_enabled"]),
                post_fc_heat_authority_state=None
                if row["post_fc_heat_authority_state"] is None
                else PostFcHeatAuthorityState(str(row["post_fc_heat_authority_state"])),
                post_fc_ror_setpoint_c_per_min=self._optional_float(
                    row["post_fc_ror_setpoint_c_per_min"]
                ),
                post_fc_smoothed_ror_c_per_min=self._optional_float(
                    row["post_fc_smoothed_ror_c_per_min"]
                ),
                post_fc_effective_heat_ceiling_percent=None
                if row["post_fc_effective_heat_ceiling_percent"] is None
                else int(row["post_fc_effective_heat_ceiling_percent"]),
            )
            for row in sampled
        ]

    @_bounded(_StorageAccess.READ)
    async def read_timeline(self, run_id: str) -> RoastTimeline:
        """The decision trace (plan §6): roast events, safety verdicts,
        advisor decisions, and the command trail, each insertion-ordered.

        Returns an empty trace for an unknown run id — distinguishing
        not-found is the run-detail route's job, not the timeline's."""
        async with self.connection.execute(
            "SELECT kind, source, monotonic_seconds, recorded_at_utc, payload_json"
            " FROM roast_events WHERE run_id = ? ORDER BY id ASC",
            (run_id,),
        ) as cursor:
            event_rows = await cursor.fetchall()
        events = [
            TimelineEvent(
                kind=RoastEventKind(str(row["kind"])),
                source=RoastEventSource(str(row["source"])),
                monotonic_seconds=self._optional_float(row["monotonic_seconds"]),
                recorded_at_utc=str(row["recorded_at_utc"]),
                payload=_timeline_payload(_loads(row["payload_json"])),
            )
            for row in event_rows
        ]
        async with self.connection.execute(
            "SELECT id, tick, rule, verdict, input_heat, input_fan, adjusted_heat,"
            " adjusted_fan, reason, recorded_at_utc FROM safety_evaluations"
            " WHERE run_id = ? ORDER BY id ASC",
            (run_id,),
        ) as cursor:
            safety_rows = await cursor.fetchall()
        safety_evaluations = [
            TimelineSafetyEvaluation(
                id=int(row["id"]),
                tick=int(row["tick"]),
                rule=str(row["rule"]),
                # The store CHECK constraints pin these columns to the typed
                # wire forms; cast at the read boundary rather than re-validate.
                verdict=cast(TimelineVerdict, str(row["verdict"])),
                input_heat=None if row["input_heat"] is None else int(row["input_heat"]),
                input_fan=None if row["input_fan"] is None else int(row["input_fan"]),
                adjusted_heat=None if row["adjusted_heat"] is None else int(row["adjusted_heat"]),
                adjusted_fan=None if row["adjusted_fan"] is None else int(row["adjusted_fan"]),
                reason=str(row["reason"]),
                recorded_at_utc=str(row["recorded_at_utc"]),
            )
            for row in safety_rows
        ]
        async with self.connection.execute(
            "SELECT tick, provider, model, prompt_version, latency_ms, status,"
            " decision_json, safety_evaluation_id, recorded_at_utc FROM advisor_decisions"
            " WHERE run_id = ? ORDER BY id ASC",
            (run_id,),
        ) as cursor:
            advisor_rows = await cursor.fetchall()
        advisor_decisions = [
            TimelineAdvisorDecision(
                tick=int(row["tick"]),
                provider=str(row["provider"]),
                model=str(row["model"]),
                prompt_version=str(row["prompt_version"]),
                latency_ms=None if row["latency_ms"] is None else int(row["latency_ms"]),
                status=cast(AdvisorTraceStatus, str(row["status"])),
                decision=_loads(row["decision_json"]),
                safety_evaluation_id=None
                if row["safety_evaluation_id"] is None
                else int(row["safety_evaluation_id"]),
                recorded_at_utc=str(row["recorded_at_utc"]),
            )
            for row in advisor_rows
        ]
        async with self.connection.execute(
            "SELECT tick, tool, source, status, args_json, result_json,"
            " safety_evaluation_id, recorded_at_utc FROM command_log"
            " WHERE run_id = ? ORDER BY id ASC",
            (run_id,),
        ) as cursor:
            command_rows = await cursor.fetchall()
        commands = [
            TimelineCommand(
                tick=int(row["tick"]),
                tool=RoastCommand(str(row["tool"])),
                source=cast(CommandTraceSource, str(row["source"])),
                status=cast(CommandTraceStatus, str(row["status"])),
                args=_loads(row["args_json"]),
                result=_loads(row["result_json"]),
                safety_evaluation_id=None
                if row["safety_evaluation_id"] is None
                else int(row["safety_evaluation_id"]),
                recorded_at_utc=str(row["recorded_at_utc"]),
            )
            for row in command_rows
        ]
        return RoastTimeline(
            run_id=run_id,
            events=events,
            safety_evaluations=safety_evaluations,
            advisor_decisions=advisor_decisions,
            commands=commands,
        )

    # --- #567 Slice A: reference-curve retrieval + representation ---
    #
    # Pure retrieval + representation logic for a completed, well-rated past
    # roast of the same bean (design note, issue #567, §1/§3/§6.4a). Read-only;
    # nothing here is wired into ``start_roast``, ``AdvisorContext``, the
    # controller, replay, or config — that plumbing is Slice B. Deliberately
    # bypasses the schema-v1 ``reference_roasts`` table: that table is a
    # dormant M2 cloud-sync cache shaped for a different (future) producer
    # (design note §2) — these methods query ``roast_runs`` /
    # ``telemetry_snapshots`` directly instead.

    async def _ranked_reference_run_ids(
        self,
        origin_slug: str,
        charge_grams: float,
        *,
        min_rating: int,
        weight_tolerance_frac: float,
    ) -> list[str]:
        """Every qualifying reference run id, best-first (shared by :meth:`find_reference_run`
        and :meth:`load_reference_roast`, Fix B — PR #574 review).

        Retrieval rule (design note §1.2/§1.4): among COMPLETED runs
        (``completed_at_utc IS NOT NULL AND outcome = 'completed'`` — a
        faulted-but-finalized run consumed a recording slot per
        :meth:`count_completed_runs_for_origin`, but its trajectory is never a
        *good* reference, so it is excluded here even though it would still
        count toward that unrelated metric), never DISCARDED
        (``excluded = 0`` — #582: a soft-excluded run is bad-data by the
        operator's own explicit call, so it must never surface as a
        reference candidate — the corpus-hygiene point of the flag), rated
        ``>= min_rating`` whose frozen ``profile_json`` slugs
        (:func:`~roastpilot_agent.models.recording_origin_slug`) to
        ``origin_slug`` and whose actual charge weight is within
        ``weight_tolerance_frac`` of ``charge_grams``. "Actual charge" is
        ``corrected_charge_grams`` when the operator corrected it, else the
        frozen ``profile_json.bean_weight_grams`` — the same fallback
        :meth:`list_runs` / :meth:`read_run` already use for weight-loss %.

        The completion/outcome/rating filter runs in SQL (``ORDER BY
        operator_rating DESC, completed_at_utc DESC`` does the
        best-rated/tie-break-recency ordering); the slug and charge-weight
        checks run in Python row-by-row against that ordering, so the
        returned list is ALREADY correctly ranked — no re-sort needed.
        Collecting every passing candidate (not just the first) lets
        :meth:`load_reference_roast` fall through to the next-best candidate
        when the top-ranked one turns out to have no usable telemetry.

        Args:
            origin_slug: The recording-origin slug to match.
            charge_grams: This roast's charge weight in grams — the tolerance
                band (``weight_tolerance_frac`` of THIS value, design note
                §1.4) a candidate's actual charge weight must fall within.
            min_rating: The minimum ``operator_rating`` (1-5) a candidate must
                have.
            weight_tolerance_frac: The fractional charge-weight tolerance
                (e.g. ``0.10`` = ±10 %) applied to ``charge_grams``.

        Returns:
            Every qualifying run id, best-rated first (ties broken by most
            recent completion) — empty when none qualify.
        """
        async with self.connection.execute(
            "SELECT id, profile_json, corrected_charge_grams FROM roast_runs"
            " WHERE completed_at_utc IS NOT NULL AND outcome = 'completed'"
            " AND excluded = 0"
            " AND operator_rating >= ?"
            " ORDER BY operator_rating DESC, completed_at_utc DESC",
            (min_rating,),
        ) as cursor:
            rows = await cursor.fetchall()
        tolerance = weight_tolerance_frac * charge_grams
        ranked: list[str] = []
        for row in rows:
            try:
                profile = RoastProfile.model_validate_json(str(row["profile_json"]))
            except ValueError:  # pragma: no cover - a frozen profile is always valid
                continue
            if recording_origin_slug(profile) != origin_slug:
                continue
            actual_charge = self._optional_float(row["corrected_charge_grams"])
            if actual_charge is None:
                actual_charge = profile.bean_weight_grams
            if abs(actual_charge - charge_grams) <= tolerance:
                ranked.append(str(row["id"]))
        return ranked

    @_bounded(_StorageAccess.READ)
    async def find_reference_run(
        self,
        origin_slug: str,
        charge_grams: float,
        *,
        min_rating: int = 3,
        weight_tolerance_frac: float = 0.10,
    ) -> str | None:
        """Find the best completed reference run for a bean + charge weight.

        A thin projection of :meth:`_ranked_reference_run_ids` onto its
        top-ranked id — see that method's docstring for the full retrieval
        rule. Note this is the best-RATED match, not necessarily the best
        *usable* one (an older run might have no development telemetry);
        :meth:`load_reference_roast` is the one that falls through to the
        next-best candidate when the top one can't be built (Fix B, PR #574
        review) — this method's ``str | None`` contract (and its existing
        callers/tests) is unchanged.

        Args:
            origin_slug: The recording-origin slug to match (from
                :func:`~roastpilot_agent.models.recording_origin_slug` on the
                roast being started).
            charge_grams: This roast's charge weight in grams.
            min_rating: The minimum ``operator_rating`` (1-5) a candidate must
                have. Defaults to ``3`` (the design note's quality floor).
            weight_tolerance_frac: The fractional charge-weight tolerance
                (default ``0.10`` = ±10 %) applied to ``charge_grams``.

        Returns:
            The best-qualifying run's ``id``, or ``None`` when no completed,
            rated, same-origin, comparable-weight run exists.
        """
        ranked = await self._ranked_reference_run_ids(
            origin_slug,
            charge_grams,
            min_rating=min_rating,
            weight_tolerance_frac=weight_tolerance_frac,
        )
        return ranked[0] if ranked else None

    async def _build_reference_roast(self, run_id: str, origin_slug: str) -> ReferenceRoast | None:
        """Build a :class:`~roastpilot_agent.models.ReferenceRoast` from a run's telemetry.

        PRIVATE (Codex PR #574 finding): this method only checks that
        ``run_id`` was ever rated — it does NOT re-check ``outcome ==
        'completed'`` or the ``>= min_rating`` quality floor that
        :meth:`_ranked_reference_run_ids` enforces at retrieval time. It
        assumes ``run_id`` is already a pre-filtered, retrieval-selected id
        (the outcome/quality predicate is kept solely in
        :meth:`_ranked_reference_run_ids`, not duplicated here). Calling it
        directly with an arbitrary run id bypasses that filtering — the only
        supported entry point for "a completed, well-rated reference" is
        :meth:`load_reference_roast`; :meth:`find_reference_run` is the
        best-match id query, and this builder is its internal, unfiltered
        materialization step.

        Reads ``telemetry_snapshots`` for ``run_id`` in insertion order and derives:

        - **Landmarks**: drop temperature is anchored to the executed
          ``drop_beans`` event while DTR is the last frozen value; when that
          evidence is incomplete, both fall back to the LAST
          ``development``-phase row. First
          crack uses the accepted MCP event's backdated onset only when its
          wall-clock mapping and interpolated temperature form a complete,
          usable pre-drop pair no later than confirmation; otherwise both
          first-crack values remain the FIRST ``development``-phase row.
        - **Curve**: downsampled to at most 30 points, evenly spaced by index,
          always including the first and last usable row (design note §3.1).
          A row is "usable" when both ``charge_elapsed_seconds`` and
          ``bean_temp_c`` are recorded (``t_s``/``bean_c`` are non-optional on
          :class:`~roastpilot_agent.models.ReferenceCurveSample``). The curve
          is also TRIMMED to rows at or before the last-development row (Fix
          D, PR #574 review), so the roast's "good shape" ends before the
          post-drop cooling tail (falling temperatures) begins.

        Args:
            run_id: The reference run's ``roast_runs.id`` (typically one of
                the ids ranked by :meth:`_ranked_reference_run_ids`).
            origin_slug: The recording-origin slug to stamp onto the returned
                :class:`~roastpilot_agent.models.ReferenceRoast` (this method
                does not re-derive it from the run's own frozen profile —
                the caller already has it from the retrieval side).

        Returns:
            The built :class:`~roastpilot_agent.models.ReferenceRoast`, or
            ``None`` when the run doesn't exist, was never rated, has no
            ``development``-phase telemetry, or every pre-drop telemetry row
            is missing its charge-elapsed clock (no usable curve point).
        """
        async with self.connection.execute(
            "SELECT operator_rating, started_at_utc,"
            " (SELECT e.recorded_at_utc FROM roast_events e WHERE e.run_id = roast_runs.id"
            "  AND e.kind = 'first_crack' AND julianday(e.recorded_at_utc) IS NOT NULL"
            "  AND NOT EXISTS (SELECT 1 FROM roast_events malformed"
            "   WHERE malformed.run_id = roast_runs.id AND malformed.kind = 'first_crack'"
            "   AND julianday(malformed.recorded_at_utc) IS NULL)"
            "  ORDER BY julianday(e.recorded_at_utc) ASC, e.id ASC"
            "  LIMIT 1) AS fc_at,"
            " (SELECT e.source FROM roast_events e WHERE e.run_id = roast_runs.id"
            "  AND e.kind = 'first_crack' AND julianday(e.recorded_at_utc) IS NOT NULL"
            "  AND NOT EXISTS (SELECT 1 FROM roast_events malformed"
            "   WHERE malformed.run_id = roast_runs.id AND malformed.kind = 'first_crack'"
            "   AND julianday(malformed.recorded_at_utc) IS NULL)"
            "  ORDER BY julianday(e.recorded_at_utc) ASC, e.id ASC"
            "  LIMIT 1) AS fc_source"
            " FROM roast_runs WHERE id = ?",
            (run_id,),
        ) as cursor:
            run_row = await cursor.fetchone()
        if run_row is None or run_row["operator_rating"] is None:
            return None
        operator_rating = int(run_row["operator_rating"])
        onset_candidates: list[object] = []
        if is_mcp_first_crack_source(run_row["fc_source"]):
            onset_query = (
                "SELECT CASE WHEN json_valid(t.raw_state_json) THEN "
                "json_extract(t.raw_state_json, '$.first_crack_status.detected_at_utc') "
                "END AS onset_candidate "
                "FROM telemetry_snapshots t WHERE t.run_id = ? AND EXISTS "
                "(SELECT 1 FROM roast_events e WHERE e.id = "
                "(SELECT first_event.id FROM roast_events first_event "
                "WHERE first_event.run_id = t.run_id AND first_event.kind = 'first_crack' "
                "AND julianday(first_event.recorded_at_utc) IS NOT NULL "
                "AND NOT EXISTS (SELECT 1 FROM roast_events malformed "
                "WHERE malformed.run_id = t.run_id AND malformed.kind = 'first_crack' "
                "AND julianday(malformed.recorded_at_utc) IS NULL) "
                "ORDER BY julianday(first_event.recorded_at_utc) ASC, first_event.id ASC LIMIT 1) "
                "AND e.source = ? AND julianday(t.recorded_at_utc) IS NOT NULL "
                "AND julianday(t.recorded_at_utc) >= julianday(e.recorded_at_utc)) "
                "GROUP BY CASE WHEN json_valid(t.raw_state_json) THEN "
                "json_extract(t.raw_state_json, '$.first_crack_status.detected_at_utc') END"
            )
            async with self.connection.execute(
                onset_query, (run_id, RoastEventSource.MCP.value)
            ) as cursor:
                onset_candidates = [row["onset_candidate"] for row in await cursor.fetchall()]

        async with self.connection.execute(
            "SELECT charge_elapsed_seconds, bean_temp_c, env_temp_c,"
            " bean_ror_c_per_min, agent_phase, development_percent, recorded_at_utc"
            " FROM telemetry_snapshots WHERE run_id = ? ORDER BY id ASC",
            (run_id,),
        ) as cursor:
            rows = list(await cursor.fetchall())

        # Typed RoastPhase comparison (D15: never string-compare a phase in
        # core logic) — indexed so the last-development position can be
        # shared between the drop landmark and the curve trim below (Fix A +
        # Fix D, PR #574 review).
        development_indices = [
            index
            for index, row in enumerate(rows)
            if RoastPhase(str(row["agent_phase"])) is RoastPhase.DEVELOPMENT
        ]
        if not development_indices:
            return None
        first_dev = rows[development_indices[0]]
        last_dev_index = development_indices[-1]

        # Trim the curve to rows AT OR BEFORE the drop (Fix D): the post-drop
        # cooling tail keeps recording a FALLING bean temperature, which must
        # never appear in "what a good roast's shape looked like".
        pre_drop_rows = rows[: last_dev_index + 1]
        clock_rows: list[tuple[aiosqlite.Row, float]] = []
        for row in pre_drop_rows:
            seconds = self._optional_float(row["charge_elapsed_seconds"])
            if seconds is not None:
                clock_rows.append((row, seconds))
        usable = [
            row
            for row in pre_drop_rows
            if self._optional_float(row["charge_elapsed_seconds"]) is not None
            and self._optional_float(row["bean_temp_c"]) is not None
        ]
        if not usable:
            return None
        sample_rows = [usable[i] for i in self._evenly_spaced_indices(len(usable), 30)]
        curve = [
            ReferenceCurveSample(
                t_s=float(cast("float", row["charge_elapsed_seconds"])),
                bean_c=float(cast("float", row["bean_temp_c"])),
                env_c=self._optional_float(row["env_temp_c"]),
                ror_c_min=self._optional_float(row["bean_ror_c_per_min"]),
            )
            for row in sample_rows
        ]

        onset_pair = self._reference_onset_pair(
            onset_candidates,
            run_row["started_at_utc"],
            run_row["fc_at"],
            clock_rows,
            usable,
            first_dev,
        )
        first_crack_elapsed_s, first_crack_temp_c = (
            onset_pair
            if onset_pair is not None
            else (
                self._optional_float(first_dev["charge_elapsed_seconds"]),
                self._optional_float(first_dev["bean_temp_c"]),
            )
        )
        drop_reading = await self.read_drop_reading(run_id)
        landmarks = ReferenceLandmarks(
            first_crack_temp_c=first_crack_temp_c,
            first_crack_elapsed_s=first_crack_elapsed_s,
            drop_temp_c=None if drop_reading is None else drop_reading.bean_temp_c,
            drop_development_percent=(
                None if drop_reading is None else drop_reading.development_percent
            ),
            operator_rating=operator_rating,
        )
        return ReferenceRoast(
            source_run_id=run_id,
            origin_slug=origin_slug,
            landmarks=landmarks,
            curve=curve,
        )

    @_bounded(_StorageAccess.READ)
    async def load_reference_roast(
        self,
        origin_slug: str,
        charge_grams: float,
        *,
        min_rating: int = 3,
        weight_tolerance_frac: float = 0.10,
    ) -> ReferenceRoast | None:
        """The best USABLE reference: ranks candidates, builds the first that succeeds.

        Unlike :meth:`find_reference_run` (which only ever returns the
        top-RATED id), this iterates every ranked candidate from
        :meth:`_ranked_reference_run_ids` and returns the first one
        :meth:`_build_reference_roast` can actually build — falling through
        past a top-ranked candidate with no usable telemetry (e.g. an older
        run with no ``development``-phase rows) to the next-best one (Fix B,
        PR #574 review).

        Args:
            origin_slug: The recording-origin slug to match.
            charge_grams: This roast's charge weight in grams.
            min_rating: The minimum ``operator_rating`` a candidate must have
                (see :meth:`_ranked_reference_run_ids`).
            weight_tolerance_frac: The fractional charge-weight tolerance
                (see :meth:`_ranked_reference_run_ids`).

        Returns:
            The best USABLE :class:`~roastpilot_agent.models.ReferenceRoast`,
            or ``None`` when no candidate qualifies, or every qualifying
            candidate fails to build (see :meth:`_build_reference_roast`).
        """
        ranked = await self._ranked_reference_run_ids(
            origin_slug,
            charge_grams,
            min_rating=min_rating,
            weight_tolerance_frac=weight_tolerance_frac,
        )
        for run_id in ranked:
            reference = await self._build_reference_roast(run_id, origin_slug)
            if reference is not None:
                return reference
        return None

    @staticmethod
    def _evenly_spaced_indices(count: int, max_samples: int) -> list[int]:
        """Evenly-spaced sample indices over ``count`` items, capped at ``max_samples``.

        Always includes index ``0`` and ``count - 1`` (design note §3.1: a
        plain index-stride selection could otherwise miss a boundary row by
        construction). Returns every index unchanged when ``count <=
        max_samples``.

        Args:
            count: The number of items to sample from.
            max_samples: The maximum number of indices to return.

        Returns:
            A sorted, deduplicated list of indices into a ``count``-length
            sequence, at most ``max_samples`` long.
        """
        if count <= max_samples:
            return list(range(count))
        step = (count - 1) / (max_samples - 1)
        indices = {round(i * step) for i in range(max_samples)}
        return sorted(indices)

    # --- #303: bean-profile library CRUD (D45) ---
    #
    # The saved-profile library behind the Start-Roast dropdown. Purely additive
    # over the v4 ``bean_profiles`` table — none of these paths touch
    # ``roast_runs``, so a saved profile and a frozen roast snapshot are wholly
    # independent (editing a profile cannot mutate a past roast). Delete is a soft
    # archive (``archived = 1``), never a hard DELETE, so a profile referenced by
    # a past roast's notes is never dangling.

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def expire_bean_sourcing_drafts(self, *, now_utc: str | None = None) -> int:
        """Clear expired, unclaimed draft snapshots while retaining metrics.

        Args:
            now_utc: Injectable UTC boundary for deterministic tests.

        Returns:
            The number of snapshots cleared.
        """
        now = now_utc or _utc_now()
        cursor = await self.connection.execute(
            "UPDATE bean_sourcing_attempts SET draft_snapshot_json = NULL,"
            " claim_expires_at_utc = NULL WHERE saved_profile_id IS NULL"
            " AND draft_snapshot_json IS NOT NULL AND claim_expires_at_utc <= ?",
            (now,),
        )
        await self._commit_connection(self.connection)
        return cursor.rowcount

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def clear_unclaimed_bean_sourcing_drafts(self, *, owner_instance_id: str) -> int:
        """Clear one service owner's unclaimed drafts during orderly shutdown.

        Args:
            owner_instance_id: The shutting-down service instance. A live peer's
                drafts in the shared SQLite database are left untouched.

        Returns:
            The number of snapshots cleared. Aggregate attempt telemetry remains.
        """
        if self._connection is None:
            return 0
        cursor = await self._connection.execute(
            "UPDATE bean_sourcing_attempts SET draft_snapshot_json = NULL,"
            " claim_expires_at_utc = NULL WHERE saved_profile_id IS NULL"
            " AND draft_snapshot_json IS NOT NULL AND owner_instance_id = ?",
            (owner_instance_id,),
        )
        await self._commit_connection(self._connection)
        return cursor.rowcount

    @_bounded(_StorageAccess.READ)
    async def next_bean_sourcing_expiry(self) -> str | None:
        """Return the earliest unclaimed draft expiry, if one exists."""
        async with self.connection.execute(
            "SELECT MIN(claim_expires_at_utc) AS expires_at"
            " FROM bean_sourcing_attempts WHERE saved_profile_id IS NULL"
            " AND draft_snapshot_json IS NOT NULL"
        ) as cursor:
            row = await cursor.fetchone()
        if row is None or row["expires_at"] is None:
            return None
        return str(row["expires_at"])

    @_bounded(_StorageAccess.DEDICATED_WRITE)
    async def start_bean_sourcing_attempt(
        self,
        *,
        provider: str,
        model_slug: str,
        prompt_version: str,
        owner_instance_id: str = "direct-store",
        started_at_utc: str | None = None,
    ) -> str:
        """Durably admit one bean-sourcing attempt before remote work starts."""
        attempt_id = uuid.uuid4().hex
        started = started_at_utc or _utc_now()
        lease_expires = (
            datetime.fromisoformat(started) + _BEAN_SOURCING_LEASE_DURATION
        ).isoformat()
        confirmation_cutoff = (
            datetime.fromisoformat(started) - _BEAN_SOURCING_LEASE_CONFIRMATION
        ).isoformat()
        admission_connection = await self._open_connection(writer=True)
        try:
            await admission_connection.execute("PRAGMA busy_timeout=500")
            await admission_connection.execute("BEGIN IMMEDIATE")
            await admission_connection.execute(
                "UPDATE bean_sourcing_attempts SET completed_at_utc = ?,"
                " outcome = 'cancelled', usage_evidence = 'unknown'"
                " WHERE outcome = 'in_progress' AND lease_expires_at_utc <= ?"
                " AND lease_expired_observed_at_utc <= ?",
                (started, started, confirmation_cutoff),
            )
            await admission_connection.execute(
                "UPDATE bean_sourcing_attempts SET lease_expired_observed_at_utc = ?"
                " WHERE outcome = 'in_progress' AND lease_expires_at_utc <= ?"
                " AND lease_expired_observed_at_utc IS NULL",
                (started, started),
            )
            await admission_connection.execute(
                "UPDATE bean_sourcing_attempts SET draft_snapshot_json = NULL,"
                " claim_expires_at_utc = NULL WHERE saved_profile_id IS NULL"
                " AND draft_snapshot_json IS NOT NULL AND claim_expires_at_utc <= ?",
                (started,),
            )
            await admission_connection.execute(
                "INSERT INTO bean_sourcing_attempts"
                " (id, provider, model_slug, prompt_version, owner_instance_id,"
                " started_at_utc, lease_expires_at_utc, outcome)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, 'in_progress')",
                (
                    attempt_id,
                    provider,
                    model_slug,
                    prompt_version,
                    owner_instance_id,
                    started,
                    lease_expires,
                ),
            )
            await self._commit_connection(admission_connection)
        except BaseException:
            await self._rollback_connection(admission_connection)
            raise
        finally:
            await self._close_connection(admission_connection)
        return attempt_id

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def reconcile_interrupted_bean_sourcing_attempts(
        self,
        *,
        completed_at_utc: str | None = None,
        lease_deadline_utc: str | None = None,
    ) -> int:
        """Terminalize admissions left in progress by a previous process exit.

        Args:
            completed_at_utc: Injectable startup timestamp for deterministic tests.
            lease_deadline_utc: Optional lease cutoff; defaults to completion time.

        Returns:
            The number of orphaned attempts marked cancelled.
        """
        completed = completed_at_utc or _utc_now()
        lease_deadline = lease_deadline_utc or completed
        confirmation_cutoff = (
            datetime.fromisoformat(completed) - _BEAN_SOURCING_LEASE_CONFIRMATION
        ).isoformat()
        cursor = await self.connection.execute(
            "UPDATE bean_sourcing_attempts SET completed_at_utc = ?,"
            " outcome = 'cancelled', usage_evidence = 'unknown'"
            " WHERE outcome = 'in_progress' AND lease_expires_at_utc <= ?"
            " AND lease_expired_observed_at_utc <= ?",
            (completed, lease_deadline, confirmation_cutoff),
        )
        await self.connection.execute(
            "UPDATE bean_sourcing_attempts SET lease_expired_observed_at_utc = ?"
            " WHERE outcome = 'in_progress' AND lease_expires_at_utc <= ?"
            " AND lease_expired_observed_at_utc IS NULL",
            (completed, lease_deadline),
        )
        await self._commit_connection(self.connection)
        return cursor.rowcount

    @_bounded(_StorageAccess.DEDICATED_WRITE)
    async def renew_bean_sourcing_attempt_lease(
        self,
        attempt_id: str,
        *,
        owner_instance_id: str,
        renewed_at_utc: str | None = None,
    ) -> bool:
        """Extend a live attempt lease only for its owning service instance."""
        renewed = renewed_at_utc or _utc_now()
        expires = (datetime.fromisoformat(renewed) + _BEAN_SOURCING_LEASE_DURATION).isoformat()
        lease_connection = await self._open_connection(writer=True)
        try:
            await lease_connection.execute("PRAGMA busy_timeout=500")
            cursor = await lease_connection.execute(
                "UPDATE bean_sourcing_attempts SET lease_expires_at_utc = ?,"
                " lease_expired_observed_at_utc = NULL"
                " WHERE id = ? AND owner_instance_id = ? AND outcome = 'in_progress'",
                (expires, attempt_id, owner_instance_id),
            )
            await self._commit_connection(lease_connection)
            return cursor.rowcount == 1
        except BaseException:
            await self._rollback_connection(lease_connection)
            raise
        finally:
            await self._close_connection(lease_connection)

    @_bounded(_StorageAccess.DEDICATED_WRITE)
    async def finish_bean_sourcing_attempt(
        self,
        attempt_id: str,
        *,
        outcome: Literal[
            "success",
            "fetch_error",
            "extraction_error",
            "provider_error",
            "preempted",
            "cancelled",
        ],
        latency_ms: int,
        request_tokens: int | None,
        response_tokens: int | None,
        usage_evidence: Literal["exact", "partial", "unknown"],
        timed_out_runs: int,
        draft: BeanProfileDraft | None = None,
        claimable_draft: bool = True,
        catalogue_discovered_count: int | None = None,
        catalogue_extracted_count: int | None = None,
        completed_at_utc: str | None = None,
    ) -> None:
        """Commit one terminal attempt outcome without retaining unsafe inputs."""
        completed = completed_at_utc or _utc_now()
        snapshot: str | None = None
        expires: str | None = None
        on_page_count: int | None = None
        estimated_count: int | None = None
        if outcome == "success" and claimable_draft and draft is None:
            raise ValueError("a successful bean-sourcing attempt requires a draft")
        if outcome == "success" and not claimable_draft and draft is not None:
            raise ValueError("a nonclaimable bean-sourcing success cannot carry a draft")
        catalogue_counts = (catalogue_discovered_count, catalogue_extracted_count)
        if outcome == "success" and not claimable_draft and None in catalogue_counts:
            raise ValueError("a nonclaimable catalogue success requires aggregate counts")
        if claimable_draft and any(value is not None for value in catalogue_counts):
            raise ValueError("a claimable bean draft cannot carry catalogue counts")
        if (
            catalogue_discovered_count is not None
            and catalogue_extracted_count is not None
            and catalogue_extracted_count > catalogue_discovered_count
        ):
            raise ValueError("catalogue extracted count cannot exceed discovered count")
        if outcome == "success" and draft is not None:
            # Single-product success carries one claimable draft baseline.
            # Catalogue success deliberately carries no draft: it records only
            # aggregate attempt metrics and the distinct catalogue prompt version;
            # choosing a result starts the existing single-product flow (D121).
            snapshot_fields = BeanProfileInput.model_fields.keys()
            snapshot_data = {
                field: getattr(draft, field) for field in snapshot_fields if field != "source_url"
            }
            snapshot = json.dumps(snapshot_data, sort_keys=True, separators=(",", ":"))
            expires = (datetime.fromisoformat(completed) + timedelta(hours=24)).isoformat()
            on_page_count = sum(value == "on_page" for value in draft.field_sources.values())
            estimated_count = sum(
                value == "origin_estimated" for value in draft.field_sources.values()
            )
        finish_connection = await self._open_connection(writer=True)
        try:
            await finish_connection.execute("PRAGMA busy_timeout=500")
            await finish_connection.execute("BEGIN IMMEDIATE")
            cursor = await finish_connection.execute(
                "UPDATE bean_sourcing_attempts SET completed_at_utc = ?, latency_ms = ?,"
                " outcome = ?, request_tokens = ?, response_tokens = ?, usage_evidence = ?,"
                " timed_out_runs = ?, on_page_field_count = ?,"
                " origin_estimated_field_count = ?, catalogue_discovered_count = ?,"
                " catalogue_extracted_count = ?, draft_snapshot_json = ?,"
                " claim_expires_at_utc = ? WHERE id = ? AND outcome = 'in_progress'",
                (
                    completed,
                    latency_ms,
                    outcome,
                    request_tokens,
                    response_tokens,
                    usage_evidence,
                    timed_out_runs,
                    on_page_count,
                    estimated_count,
                    catalogue_discovered_count,
                    catalogue_extracted_count,
                    snapshot,
                    expires,
                    attempt_id,
                ),
            )
            if cursor.rowcount != 1:
                raise RuntimeError(f"bean-sourcing attempt {attempt_id} was not in progress")
            await self._commit_connection(finish_connection)
        except BaseException:
            await self._rollback_connection(finish_connection)
            raise
        finally:
            await self._close_connection(finish_connection)

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def create_bean_profile(
        self,
        profile_input: BeanProfileInput,
        *,
        draft_attempt_id: str | None = None,
    ) -> BeanProfile:
        """Persist a new saved bean profile and return it with its id + timestamps.

        Mints a fresh uuid4 id and stamps ``created_at`` == ``updated_at`` at the
        same instant; the full :class:`BeanProfile` is stored as one JSON column
        (the same dump shape ``roast_runs.profile_json`` uses).

        Args:
            profile_input: The operator-supplied bean-profile fields (no id /
                timestamps — the store owns those).

        Returns:
            The saved :class:`BeanProfile`, with id and timestamps populated.
        """
        async with self._bean_profile_write_lock:
            now = _utc_now()
            profile = BeanProfile(
                id=uuid.uuid4().hex,
                created_at=now,
                updated_at=now,
                **profile_input.model_dump(),
            )
            if draft_attempt_id is None:
                await self.connection.execute(
                    "INSERT INTO bean_profiles (id, name, profile_json, archived,"
                    " created_at_utc, updated_at_utc) VALUES (?, ?, ?, 0, ?, ?)",
                    (profile.id, profile.name, profile.model_dump_json(), now, now),
                )
                await self._commit_connection(self.connection)
                return profile

            # A dedicated connection owns this transaction. The main store
            # connection also serves the periodic expiry task; sharing it here
            # would let an unrelated commit split the claim transaction.
            claim_connection = await self._open_connection(writer=True)
            claim_connection.row_factory = aiosqlite.Row
            try:
                await claim_connection.execute("PRAGMA foreign_keys=ON")
                await claim_connection.execute("PRAGMA busy_timeout=500")
                await claim_connection.execute("BEGIN IMMEDIATE")
                await claim_connection.execute(
                    "UPDATE bean_sourcing_attempts SET draft_snapshot_json = NULL,"
                    " claim_expires_at_utc = NULL WHERE saved_profile_id IS NULL"
                    " AND draft_snapshot_json IS NOT NULL AND claim_expires_at_utc <= ?",
                    (now,),
                )
                async with claim_connection.execute(
                    "SELECT draft_snapshot_json, saved_profile_id, outcome,"
                    " claim_expires_at_utc FROM bean_sourcing_attempts WHERE id = ?",
                    (draft_attempt_id,),
                ) as cursor:
                    attempt = await cursor.fetchone()
                if attempt is not None and attempt["saved_profile_id"] is not None:
                    async with claim_connection.execute(
                        "SELECT profile_json FROM bean_profiles WHERE id = ?",
                        (attempt["saved_profile_id"],),
                    ) as cursor:
                        saved_row = await cursor.fetchone()
                    if saved_row is None:  # pragma: no cover - protected by the schema FK
                        raise RuntimeError("claimed draft references a missing bean profile")
                    saved_profile = BeanProfile.model_validate_json(str(saved_row["profile_json"]))
                    saved_input = BeanProfileInput.model_validate(saved_profile.model_dump())
                    if saved_input == profile_input:
                        await self._rollback_connection(claim_connection)
                        return saved_profile
                    raise BeanDraftAttemptAlreadyClaimedError(
                        "draft attempt was already saved with different profile values"
                    )
                if (
                    attempt is None
                    or attempt["outcome"] != "success"
                    or attempt["draft_snapshot_json"] is None
                    or attempt["claim_expires_at_utc"] is None
                    or str(attempt["claim_expires_at_utc"]) <= now
                ):
                    raise BeanDraftAttemptClaimError(
                        "draft attempt is unknown, expired, or unsuccessful"
                    )
                baseline = cast(dict[str, Any], json.loads(str(attempt["draft_snapshot_json"])))
                saved_values = profile_input.model_dump(mode="json")
                changed_fields = sorted(
                    field for field, value in baseline.items() if saved_values[field] != value
                )
                await claim_connection.execute(
                    "INSERT INTO bean_profiles (id, name, profile_json, archived,"
                    " created_at_utc, updated_at_utc) VALUES (?, ?, ?, 0, ?, ?)",
                    (profile.id, profile.name, profile.model_dump_json(), now, now),
                )
                claim = await claim_connection.execute(
                    "UPDATE bean_sourcing_attempts SET saved_profile_id = ?,"
                    " changed_fields_json = ?, claimed_at_utc = ?,"
                    " draft_snapshot_json = NULL, claim_expires_at_utc = NULL"
                    " WHERE id = ? AND outcome = 'success' AND saved_profile_id IS NULL",
                    (profile.id, json.dumps(changed_fields), now, draft_attempt_id),
                )
                if claim.rowcount != 1:  # pragma: no cover - lock + transaction defence
                    raise BeanDraftAttemptClaimError("draft attempt was already saved")
                await self._commit_connection(claim_connection)
            except BaseException:
                await self._rollback_connection(claim_connection)
                raise
            finally:
                await self._close_connection(claim_connection)
            return profile

    @_bounded(_StorageAccess.READ)
    async def list_bean_profiles(self) -> list[BeanProfile]:
        """The active (non-archived) saved profiles, name-ordered (#303).

        Backs the Start-Roast dropdown. Archived profiles are excluded so a
        soft-deleted bean never reappears as selectable, while its row survives so
        any past roast that referenced it stays intact.
        """
        async with self.connection.execute(
            "SELECT profile_json FROM bean_profiles WHERE archived = 0"
            " ORDER BY name COLLATE NOCASE ASC, id ASC"
        ) as cursor:
            rows = await cursor.fetchall()
        return [BeanProfile.model_validate_json(str(row["profile_json"])) for row in rows]

    @_bounded(_StorageAccess.READ)
    async def catalogue_ranking_axes(
        self,
    ) -> tuple[
        list[tuple[str | None, ProcessingMethod | None]],
        list[tuple[str, ProcessingMethod]],
    ]:
        """Read only the distinct local facts used by catalogue ranking.

        This deliberately avoids :meth:`list_runs`, whose history projection
        materializes full profiles and correlated telemetry/advisor aggregates.
        Catalogue ranking needs only active-profile country/process axes and
        completed, non-excluded 4--5-star country/process pairs.

        Returns:
            ``(profile_axes, rated_pairs)``. Profile axes retain either nullable
            component so missing-country and missing-processing sets can be
            built independently; rated pairs require both components.
        """
        async with self.connection.execute(
            "SELECT DISTINCT json_extract(profile_json, '$.country') AS country,"
            " json_extract(profile_json, '$.processing') AS processing"
            " FROM bean_profiles WHERE archived = 0"
        ) as cursor:
            profile_rows = await cursor.fetchall()
        async with self.connection.execute(
            "SELECT DISTINCT json_extract(profile_json, '$.country') AS country,"
            " json_extract(profile_json, '$.processing') AS processing"
            " FROM roast_runs WHERE excluded = 0 AND outcome = 'completed'"
            " AND operator_rating >= 4"
            " AND json_extract(profile_json, '$.country') IS NOT NULL"
            " AND json_extract(profile_json, '$.processing') IS NOT NULL"
        ) as cursor:
            rated_rows = await cursor.fetchall()
        profile_axes: list[tuple[str | None, ProcessingMethod | None]] = [
            (
                None if row["country"] is None else str(row["country"]),
                None
                if row["processing"] is None
                else cast(ProcessingMethod, str(row["processing"])),
            )
            for row in profile_rows
        ]
        rated_pairs: list[tuple[str, ProcessingMethod]] = [
            (
                str(row["country"]),
                cast(ProcessingMethod, str(row["processing"])),
            )
            for row in rated_rows
        ]
        return profile_axes, rated_pairs

    @_bounded(_StorageAccess.READ)
    async def get_bean_profile(self, profile_id: str) -> BeanProfile | None:
        """One active saved profile by id, or ``None`` (unknown or archived)."""
        async with self.connection.execute(
            "SELECT profile_json FROM bean_profiles WHERE id = ? AND archived = 0",
            (profile_id,),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        return BeanProfile.model_validate_json(str(row["profile_json"]))

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def update_bean_profile(
        self, profile_id: str, profile_input: BeanProfileInput
    ) -> BeanProfile:
        """Edit a saved profile in place; bumps ``updated_at`` only (#303).

        Future-roasts-only by construction: this touches no ``roast_runs`` row, so
        a past roast's frozen ``profile_json`` snapshot is unaffected (the
        edit-is-safe guarantee). ``created_at`` and the id are preserved.

        Args:
            profile_id: The active profile to edit.
            profile_input: The replacement bean-profile fields.

        Returns:
            The updated :class:`BeanProfile`.

        Raises:
            BeanProfileNotFoundError: No active profile has that id.
        """
        existing = await self.get_bean_profile(profile_id)
        if existing is None:
            raise BeanProfileNotFoundError(profile_id)
        now = _utc_now()
        updated = BeanProfile(
            id=existing.id,
            created_at=existing.created_at,
            updated_at=now,
            **profile_input.model_dump(),
        )
        cursor = await self.connection.execute(
            "UPDATE bean_profiles SET name = ?, profile_json = ?, updated_at_utc = ?"
            " WHERE id = ? AND archived = 0",
            (updated.name, updated.model_dump_json(), now, profile_id),
        )
        await self._commit_connection(self.connection)
        if cursor.rowcount == 0:
            # TOCTOU: the profile was archived (or deleted) between the
            # get_bean_profile() read above and this UPDATE, so the
            # ``archived = 0`` guard matched no row. Fail closed with the
            # not-found error rather than return the fabricated ``updated`` model
            # — never report a phantom success for a row that was not written.
            raise BeanProfileNotFoundError(profile_id)
        return updated

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def delete_bean_profile(self, profile_id: str) -> None:
        """Soft-delete (archive) a saved profile (#303).

        Sets ``archived = 1`` so the bean drops out of the dropdown while its row
        survives — a profile referenced by a past roast's notes is never dangling,
        and ``roast_runs`` is untouched. Idempotent at the storage layer only via
        the not-found guard: a second delete of an already-archived id raises (it
        is no longer an *active* profile).

        Archiving deliberately does NOT bump ``updated_at_utc``: ``updated_at`` is
        a *profile-edit* timestamp (the embedded ``profile_json.updated_at`` is its
        source of truth), and a soft-delete edits no profile content. Bumping only
        the column would leave it disagreeing with the stale ``updated_at`` inside
        ``profile_json``; leaving both untouched keeps the row's two timestamps
        consistent without re-serializing the blob. (The archive instant is not
        separately recorded — it is not part of the BeanProfile contract; add an
        ``archived_at`` column if an audit trail is ever needed.)

        Raises:
            BeanProfileNotFoundError: No active profile has that id.
        """
        cursor = await self.connection.execute(
            "UPDATE bean_profiles SET archived = 1 WHERE id = ? AND archived = 0",
            (profile_id,),
        )
        await self._commit_connection(self.connection)
        if cursor.rowcount == 0:
            raise BeanProfileNotFoundError(profile_id)

    @_bounded(_StorageAccess.SHARED_WRITE)
    async def seed_bean_profile(self, seed: BeanProfile) -> bool:
        """Idempotently insert a built-in seed profile by its fixed id (#303).

        Used at startup to seed the Ethiopia Koke profile for the first roast.
        Keyed on the seed's stable ``id`` with ``INSERT OR IGNORE`` so a restart
        never double-inserts (and never clobbers an operator's later edit to the
        seeded row). The full :class:`BeanProfile` is passed in (id + timestamps
        already set) so the seed values are the single source of truth.

        Args:
            seed: The fully-formed seed profile (stable id + timestamps).

        Returns:
            ``True`` if the row was inserted this call; ``False`` if it already
            existed (the idempotent no-op).
        """
        cursor = await self.connection.execute(
            "INSERT OR IGNORE INTO bean_profiles (id, name, profile_json, archived,"
            " created_at_utc, updated_at_utc) VALUES (?, ?, ?, 0, ?, ?)",
            (seed.id, seed.name, seed.model_dump_json(), seed.created_at, seed.updated_at),
        )
        await self._commit_connection(self.connection)
        return cursor.rowcount > 0


def _loads(value: Any) -> dict[str, Any] | None:
    """Parse a stored JSON text column into a dict payload.

    The trace columns (event payloads, advisor decisions, command args/results)
    are written with ``json.dumps`` of dict payloads; a NULL column reads back
    as ``None``. A non-object JSON value is wrapped so the typed model field
    (``dict[str, Any] | None``) always holds a mapping."""
    if value is None:
        return None
    parsed: object = json.loads(str(value))
    if isinstance(parsed, dict):
        return cast("dict[str, Any]", parsed)
    return {"value": parsed}


def _timeline_payload(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    """Project durable event payloads onto the REST-visible timeline boundary."""
    if payload is None or RECOVERY_PAYLOAD_KEY not in payload:
        return payload
    return {key: value for key, value in payload.items() if key != RECOVERY_PAYLOAD_KEY}


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()
