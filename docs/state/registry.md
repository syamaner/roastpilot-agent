# RoastPilot Agent Project State Registry

**24 Nov 2026: #1135 (PR #1136 and the form slice): per-bean expected first crack.**
Bean profiles gain an optional `first_crack_bean_temp_c` (160-195 °C, below
the drop target), editable in the Start form and the profile modal. When set,
the D239 anchor, its freeze point and the advisor's first-crack ETA aim at it;
blank keeps the 176 °C config default. The pre-FC late-Maillard trim stays on
the config target (retargeting it is a separate decision). The operator's 47
Artisan logs show no seasonal first-crack shift but a wide per-bean spread
(about 172 °C Taiwan, 180 °C Cuba and Kona). No live-readiness claim.

**23-24 Nov 2026: D239 S3 (#1131, PRs #1132/#1133/#1134 and 3d): finish law.**
A closed-loop two-node plant harness (3a), the pure predictive finish-tracking
law (3b) and its controller wiring behind `finish_control.enabled`, default
off (3c), with fail-closed heat on any failed drop. 3d adds the
`FINISH_CONTROL=1|0` switch to `roast-live.sh` and a "Finish law:" banner
line. Operator decision (#1138): the first cold roast runs supervised with
the law on, the first-crack default stays 176 °C (not recalibrated from
summer runs) and the per-bean field stays blank; winter runs then
recalibrate. Software complete; physical validation open. No live-readiness
claim.

**23 Nov 2026 — D239 S2 (#1118, PRs #1120/#1123/#1125): first-crack anchor, observe-only.**
The 30 s slope ETA anchors D239's predicted first crack; a fitted two-node
model using the live room reading runs in shadow. The offline study
(docs/research/fc-predictor) found the five-sample slope 40-60 s early and
the room term worth about 0.5 s/°C. The anchor, both ETAs and the planned
finish F/(1-p) are logged every tick (schema V23, 0.5 s telemetry interval in
roast-live.sh) and steer nothing. Next: S3 finish-tracking heat/fan law and
the temperature-led drop. No live-readiness claim.

**23 Nov 2026 — D239 S1 (#1116, PR #1117): winter-roast AUTOMATIC route.**
The winter roast returns to the ordinary AUTOMATIC `serve` route under D239
(roastpilot-plan#104): the anticipated first crack anchors control, the
observed first crack is evidence, and the automatic drop is temperature-led.
S1 adds `first_crack_source=operator_only` (MCP detection recorded as shadow
evidence), a 150 °C operator-mark plausibility floor, and the 196 °C ceiling
guard armed from charge under `operator_only`, failing closed to latched heat
off if its drop fails. A refused mark is not yet shown on the dashboard
(#1121). The HUMAN/v3 owned-transport branches stay unmerged and parked.
Next: S2 estimator and anchor (#1118: research #1119, module #1120, then
observe-only wiring). No live-readiness claim; physical validation remains
open.

**22 Nov 2026 — #1111 T3a review repair (private mock-only caller):**
The private service opt-in remains bound to exact mock producer
`39de5634bc454e546234998a4f6c2e0f7ad4dd21`. An entered heat or fan call
with a lost reply records UNKNOWN on its exact current, non-closed run even
after independent emergency admission; replacement and closed ownership are
untouched. No routine lever is sent after a mark disposition or actuator
UNKNOWN. The mock can hold its last acknowledged pre-FC heat until an
independently eligible action; UNKNOWN withholds protective/fault Drop and
containment while independent emergency eligibility remains.
T3b recipe Drop, #248 emergency preemption during a held mark, and #256 staged
Hottop Start are separate work. Any later runner/observer change needs its own
combined evidence against the exact producer. Completion remains conditional
on protected delivery, lead-owned full native and protected stdio proof, and
independent review. This synthetic software repair makes no live-readiness
claim; #954 and E11-S3 remain open.


**21 Nov 2026, D238 T3a (#1111) conditional software completion:**

| Scope | Status |
|-------|--------|
| Private manual/mock pre-FC path and exact opt-in bootstrap inventory | Software completion conditional on verified protected merge. Combined focused proof passed; protected producer witness and full gate remain lead-owned and are not claimed here. Physical, deployment, routine Drop, held-mark emergency and winter qualification work remain open. E11-S3 and #954 remain open. |

**18 Nov 2026, D230 A2 software delivery (#1077):**
Protected S1 (#1092) supplied the server's bounded HUMAN history durability
projection. S2 renders the current run's validated status on the dashboard
and in recovery, including a verified detail-read refusal. Server phase and
action authority still come from the accepted snapshots and events.
A2 software is complete on protected merge. Next-roast acceptance and
target-hardware qualification remain open, alongside E11-S3 and #954.

**11 Nov 2026, #1079 watchdog probe import-readiness split:**
The A1 S1 full native gate failed at
`test_live_exit_watchdog_bounds_cancellation_resistant_owner` inside the
exhaustive QA wrapper. The original receipt remains failed evidence. The four
subsequent bounded probes (D/W/D/W) are diagnostics only. The original
failure has no proven cause.

The probe now reuses the 30 s startup budget for interpreter startup and the
real CLI and API imports. The 5 s lifecycle bound starts at the last reading
that saw the readiness marker absent, before the stand-in spawn and teardown.
The watchdog grace remains 0.25 s. Post-kill output collection now uses the
phased helper's single 5 s collection. The total observation bound changes
from roughly 5 s plus 2 s to less than 30 s plus 5 s plus 5 s. This is
test-only evidence and makes no A1, E11, #954 or live-readiness claim.

Review after the full gate passed at `4b11345c` found a registration race
between spawning the stand-in and publishing its PID. That gate did not
cover the race. Its receipts stay bound to `4b11345c`.

The stand-in now exits on stdin EOF or after 60 s. If the outer probe is
killed before it can publish the PID, closing the pipe releases the stand-in.
A release marker distinguishes that path from the expected SIGKILL during
normal teardown. The new test exercises the window after `Popen` returns and
before PID publication. The fork-to-exec window is reasoned from descriptor
inheritance and exec semantics. The topology probe's nested spawn at
`tests/test_process_exit.py:190` at `4b11345c` has a similar publication
window and remains a follow-up.

The earlier A6 paired receipts already isolated inherited output. The
survivor assertion failed with the assertion present, and the paired test
passed after assertion removal, with success recorded before final cleanup.
Those receipts demonstrate no second A6 defect.

**5 Nov 2026, #1069 software-only first-crack diagnostic retention:**
The normal MCP mirror and existing raw-state, detail, SSE and SPA type paths
retain four MCP-computed inference diagnostics as values or explicit null.
No evaluator, threshold, control, capture, hardware, acceptance or
qualification behaviour changed. E11-S3 remains in progress and #954 remains
open.

**2 Nov 2026, #1066 scheduled CI maintenance (single slice):**
The filesystem failure reproduced locally: the process-global `os.fstat`
injection reached pytest's `FDCapture.snap`, after the store's lineage descriptor
had failed through the closed `ROOT_UNUSABLE` mapping and been closed. Both
calls were on the test thread; no leaked-thread cause was observed. Branch A
scopes the injected failure to ledger-tracked open descriptors, delegates a
separately opened foreign descriptor to the real OS, and bounds the patch to
the test body. The original closed-failure, chain-free, double-close and no-leak
assertions remain, with explicit fault-fired-once and closed-descriptor checks.
The bake-off test now narrows both optional scores before subtraction;
undefined production scores still remain `None`.
The verified local environment is Python 3.11.14, pytest 9.2.0 and pinned
Pyright 1.1.410; it differs from inspected CI's Python 3.11.17 / pytest 9.1.1.
Exact-head local controls and gate receipts are retained in private evidence;
hosted checks, independent QA and ready-head Codex review remain pending.
The bounded sibling audit found four capture-usage `os.fstat` patches that
synthesize ownership for all descriptors after real OS lookup; these are
follow-up candidates, unchanged here. Other sibling patches delegate foreign
descriptors. The writer-only `_require_owned` raw `fstat` is outside admission
and remains unchanged, with caller error mapping audited separately.
This is CI maintenance only: no E11, #954, E11-S3 or hardware status changes.
Cloud sync and its automation remain paused; no epic status table changes.

**27 Oct 2026, #955 A0 E15 cloud-sync epic and state (docs only):**
D220 allocates E15 (Agent) and C9 (Cloud); E13/E14 keep their D91 meanings.
The new `docs/epics/E15-cloud-sync.md` records the Agent units and dependency
contracts under governing Plan pin
`3e33bb140fe600740ea00b85046f2e4aef4ccc9c`.
P0 is merged in Plan; A0 is this documentation/state PR.
Units E1m and E1–E8 are not started; each needs a fresh ratified contract.
G1–G6 are operator-only and not performed; client features stay off.
No runtime, activation, live cloud, upload, credential, deployment or hardware
completion is claimed. #955 stays open.
The active epic pointer, epic order, E11, #954 and E11-S3 are unchanged.

**26 Oct 2026, #1028 hidden-script strict typing (single slice):**
Historical evidence, reviewed head `b157074` on old base `4f0a792` (not
final-head proof): root cause confirmed with pinned Pyright 1.1.410: with no
`exclude` key, Pyright applied its default exclusions, and `**/.*` matched the
`.agents` component. The six capture-agent-usage modules were therefore
import-resolved through `extraPaths` for `tests/` but never checked as source
files. Local and `--pythonpath` runs found 219 source files before the fix
(`Auto-excluding **/.*`; a targeted run reported `No source files found`). The
W1 witness was an injected `int` error in `capture_usage_codex.py`, which still
exited 0. `[tool.pyright]` now sets the closed
`exclude = ["**/node_modules", "**/__pycache__"]`, and `include`, `extraPaths`
and strictness are unchanged. Both modes now find 225 files (219 + 6) and exit
0. In W3, the same injection exits 1 and names the file and line in all six
modules, with every restore sha256-verified.
The 305 exposed strict errors were fixed with type-only changes. Always-raising
helpers became `NoReturn`, and `_safe_identifier` gained an accurate
`TypeGuard[str]`. String-form `cast`s sit inside or after existing
`isinstance` guards, whose composite conditions are kept unsplit, so no type
expression is evaluated at runtime. Other fixes are a typing-only scandir
`Protocol`, an explicit `TypeAdapter[Any]`, and a Protocol method body.
`set(...)` became `frozenset(...)` in equality checks. Eleven line-specific
ignores, each with a stated reason, keep defensive guards that Pyright proves
redundant, `locals()`-guarded names, the test-only `_candidate_binding` and an
intentional global rebinding. There are no file or block suppressions, no
strictness change and no dependency change.
`tests/test_tooling_coverage.py` adds T1, which pins `exclude` and hidden-root
inclusion. It also adds an offline real-Pyright witness with a negative control,
and that control proves the witness assertion rejects the pre-fix
configuration. The route is GATE_MACHINERY: the full native three-root gate and
the exhaustive witness are required at the handback head. No speed gain,
hardware result, or capture runtime, permission or provider change is claimed.
No epic row exists and no Plan decision is amended.
Integrated-head evidence (addendum A1): `main` at `3d3cc53` was merged without
conflict, and every reviewed production hunk is unchanged (the transcript diff
differs only in context next to D219 code). The newly checked D219 code raised
six strict errors in one `modelUsage` envelope expression in
`capture_usage_transcript.py`. They were cleared with identity-only string
`cast`s and a `TYPE_CHECKING`-only `collections.abc.Set` import, keeping the
evaluation order, short-circuiting and results. At the integrated head, E_base
is still 219, and local and `--pythonpath` runs both find 225 files and exit 0.
W3 again exits 1 naming the file and line in all six modules, and T1/T2 and
their ratified mutations were re-run with sha256-verified restores. Re-deriving
coverage against `3d3cc53` gave four uncovered changed lines and eight partial
branch sites, matching the approved historical list. Focused tests appended to
`tests/test_capture_agent_usage.py` now cover all of them, and each guard was
proven by a restored-by-copy mutation (12 of 12 killed). These are the sink
close guard and the `run_command` writer outcome in `capture_usage_cli.py`, and
the totals, nested-object, candidate-binding, final-scan, account-home and
selected-generation guards in `capture_usage_native_codex.py`.

**25 Oct 2026, #1061 slice 1 verdict assertion overlap:**
Removed the redundant six-input "never emits ACCEPT" verdict assertion and its
unused inventory and type import. The retained exact positive mapping and null
expectations exclude ACCEPT for all six inputs; DOM and AdvisoryPanel tests
retain their separate rendering and integration coverage. The helper, component,
snapshots and product pixels are unchanged. Focused evidence is not an all-marker
full gate. No speed gain or hardware result is claimed. #1061 stays open pending
the separate capture-pin qualification. #954 and E11-S3 remain unchanged.

**25 Oct 2026, #1059 screenshot-helper behavioural contract:**
Replaced the screenshot helper's existence-only smoke with six behavioural cases
against the unchanged helper. They exercise page and locator forwarding, pending
matcher completion, failure propagation and rejection before matcher invocation.
The existing screenshot-policy assertions and inventory remain intact. Helper
code, budgets, browser configuration, snapshots and product pixels are unchanged.
This is ordinary behavioural-test strengthening with an additive state record;
focused contract evidence is not an all-marker full gate or browser acceptance.
No speed gain or hardware result is claimed. #954 and E11-S3 remain unchanged.

**24 Oct 2026, #1055 D218 local validation routes (implementation):**
Plan D218 is merged. This Agent slice aligns the validation instructions and adds
finite guards for the declared route mapping, fallback and consumer consistency.
They do not classify semantic risk or prove process compliance. The previous
universal local full-gate rule remains in force until this Agent slice merges;
this GATE_MACHINERY policy change itself requires full native validation with
the exhaustive witness passed before activation. That evidence is pending.

After activation, trusted docs-only and routine changes use their applicable
focused local gates. Safety and gate-machinery changes retain full native
validation. Known combinations take the broadest applicable route and union
obligations; missing, stale, unknown, unreviewed, conflicting or ambiguous
assessment requires full. Uncertain safety also requires safety review.
ROUTINE loses the per-change single-process all-marker guarantee; hosted and
nightly ordinary tests remain under xdist, widening D217's sequential-execution
residual. Focused evidence is not a full gate. Current-head assessment,
independent review, coverage and protected delivery controls remain required.
Hosted selections, schedule and witness semantics are unchanged. No tests are
culled or moved and no speedup is claimed. #954 / E11-S3 remain open and
unchanged; no hardware acceptance is implied. Historical evidence is preserved.

**24 Oct 2026, completed test optimisation work (state reconciliation):**
The optimisation work is complete: explicit test-run profiles (#1042, PR #1047),
the fake-gate reliability repair (#1043, PR #1046), the real MCP lifecycle probe
repair (#1044, PR #1045), environment-verifier optimisation (#1049, PR #1050),
and ordinary CI timing instrumentation (#1051, PR #1052) have been delivered.
The #1049 result is a qualified targeted local measurement: a 36.32% median
reduction on the environment-verifier path only, with no CI, full-suite or
aggregate percentage inferred.

The #1048 experiment is complete but inconclusive, and is not a speed
qualification. Rejected trials #1038–#1041 remain rejected. This reconciliation
reopens no experiment and changes no method or worker policy; it claims no
aggregate speedup.

Final historical evidence at the #1051 head records the full gate at 14,046
passed, 14 skipped and exit 0; current-head hosted CI, Codecov, three CodeQL
analyses and Codex review were accepted. The normal timing report was complete:
13,991 unique cases, 13,972 passed, 19 skipped, four workers and zero completeness
counters. These are the completed #1051 results, not fresh validation of this
documentation change.

The earlier #1051, #1042 and #1043 entries retain their authoring-time pending
or still-required statements as historical records; those statements are now
superseded for the completed optimisation work. Earlier interrupted and FAILED
runs, including those recorded in the #1044 entry, remain exactly as recorded.
The later successful #1051 gate supersedes them as current evidence without
retrospectively changing any failed or interrupted result to PASS.

This closes the optimisation work only. #1028 (hidden-script strict typing),
#961 (cold capture validation coverage), and #954 / E11-S3 remain open, with
their acceptance, status and priority unchanged. No Plan decision is amended.

**22 Oct 2026, #1051 ordinary CI timing attribution (implementation):**
The ordinary four-worker worksteal lane explicitly loads a bounded controller-only
pytest report plugin. It records native setup/call/teardown timings and worker IDs,
with closed incomplete-data counters and timing limitations, and uploads the
sanitised JSON on success or failure. Nested collection probes strip only the
exact activation tokens. Selection, coverage roots, budgets and native outcomes
are unchanged. This tooling slice makes no performance or E11 completion claim.
Focused native integration and finite guard proofs cover timing, sanitisation,
exit preservation, bounds and nested isolation. Full-suite and hosted evidence
remain pending at authoring time; #954 and E11-S3 remain unchanged.

**21 Oct 2026, #1042 explicit test-run profiles (rebind):** new test-only
`scripts/run_tests.py` (`--profile ci|local|nightly`, `--lane`, `--workers`,
`--dry-run`) maps closed choices to fixed native pytest argv over the existing
lane partition: with `--lane all`, `ci` and `local` omit only the
`exhaustive_only` inventory and `nightly` includes it; `local` defaults to the
ordinary lane alone, while `ci` and `nightly` default to `all`; `--workers`
(default 4) applies to the ordinary lane only, and serial, stress and packaging
never run under xdist. It runs shell-free from the repository root through the
launching interpreter, stops at the first failed lane and propagates its code.
It is a coverage-neutral execution and selection interface: it does not replace
the single-process all-marker full gate or CI coverage, does not reproduce
hosted CI and makes no performance claim. `AGENTS.md` gains one 9-line usage
paragraph after line 102.

Rebind: `scripts/run_tests.py`, `tests/test_run_tests.py` and `AGENTS.md` are
byte-identical ports of prior head `35a8c36`, checked out by git object onto
`d33c1b0` (helper SHA-256 `0bcadd09…`; all three blob ids equal the old
objects; `AGENTS.md` lines 1-102 are unchanged and the paragraph adds 610
bytes, for a 64936-byte file). `AGENTS.md`, `pyproject.toml`,
`tests/conftest.py`, `.github/workflows/ci.yml` and `web/package-lock.json` are
byte-identical from prior base `ac1108c` to `d33c1b0`. Fresh rebind evidence
(interim worker evidence): one single-process run of `.venv/bin/python -m pytest
tests/test_run_tests.py --cov=scripts --cov-branch --cov-report=term-missing -p
no:cacheprovider` exited 0 with 69 passed, 0 failed and 0 skipped (2.44 s), and
covered all 104 helper statements and 24 branches, with only the `__main__`
pragma excluded; the shell-execution sweep over both new files is empty, and the
lane-argv sweep finds only the expected `ci.yml`, `AGENTS.md`, governance, D217
witness, helper, test and historical registry sites, none edited.

Historical (OLD, not re-run in this rebind): the 26 valid helper-guard mutation
proofs at the old head stay applicable only because the helper, the test module
and the context files above are byte-identical; the initial invalid G12 mutant
(a SyntaxError) is not counted. A completed seven-selection inventory proof at
`35a8c36` is historical and is not the current-head selection proof; earlier
interrupted inventory attempts and every old-head full-gate attempt remain
incomplete, never PASS. The new-head selection proof and full gate are still
required. CI, `pyproject.toml`, existing tests and markers are unchanged. No E11
status, hardware, Pi, release, speed, CI ETA or host-cause claim; #954 and
E11-S3 remain open and unchanged.

**20 Oct 2026, #1043 gated fake World runs release their own fake gates (rebind):**
the failure class is a fake gate on a production-shielded cleanup, released only
in the test body: if an earlier entry wait failed, the shielded cleanup stop
(`_ChildOwner.shielded_cleanup`, deliberately unchanged) kept waiting on a closed
fake gate and the run task stayed pending into pytest's function-loop teardown.
In `tests/test_cold_characterisation_two_phase.py`, `Gates` gains `release_all`,
and a harness-only `OwnedRun` context manager drains exactly its one owned task
through `drain_owned`: cancel, release that test's own fake gates, then a bounded
`asyncio.wait` of `OWNED_DRAIN_SECONDS = 5.0` (never `wait_for`, never any other
task). It never suppresses: an error in flight wins and carries a note, while an
undrained task or a cleanup error with nothing in flight fails the test. The four
in-class consumers (T8 cancellation reaping, C1 repeated cancellation, R2 caller
cancellation during containment and the Port shielded-cleanup test) only create
their task inside `async with OwnedRun(...)` and re-indent; every assertion, ID,
marker, parameter, gate name and expected operation is unchanged and in order,
and the 5 s entry guards stay. Nine IDs are added:
`test_1043_converted_consumers_drain_on_an_entry_wait_failure[t8|c1_repeated|r2|port]`,
`test_1043_drain_owned_is_finite_against_a_cancellation_resistant_task` and
`test_1043_owned_run_preserves_the_original_and_reports_its_own_failures[original-undrained|none-undrained|original-release_raises|none-release_raises]`.
The sibling sites (the unshielded Port interrupted stop, T17, TP12, the ungated
cleanup awaits and the advisor `ignore_cancel` gate) are unchanged; the engine's
thread gates are a different class, left as a follow-up candidate. Production
code, timing and resource limits, CI, dependencies, coverage and markers are
unchanged.

Rebind: this is the same test-only change rebound onto `1c822c2`, which already
contains #1044. The module is byte-identical to prior head `0625a67`, and the
module, its observer, `two_phase.py`, `tests/conftest.py`, `pyproject.toml` and
`web/package-lock.json` are byte-identical from prior base `ac1108c` to
`1c822c2`. Fresh rebind evidence (interim worker evidence, each exit 0):
collection gives the 465 base IDs unchanged and in order plus the nine new IDs
(474); the byte-identity diff against `0625a67` is empty; an AST recompute over
all 409 top-level statements at the new base (every current statement is
covered; how the historical 380-node figure was counted is unverified) finds
every one preserved in order except the
authorised `Coroutine` import addition, `Gates.release_all` and the four
consumer wrappers (the Port consumer also adding its local release function);
the class sweep keeps its 12 members; and one single-process focused run of the
module and its observer gave 540 passed, 0 failed and 0 skipped in 18.09 s.

Historical (OLD, not re-run in this rebind): at `ac1108c`/`0625a67` (safety
commits `0700e22` and `3891306`), 12 initial mutation recipes produced 21
call-phase failures and 7 updated recipes produced 11, all with 0 errors,
restored by hash check and with no backstop hit. The four initial wrapper-revert
recipes failed only the helper identity assertion, which is wiring evidence; the
seven revision 3 replacements include four real captured-waiter behavioural
failures and supersede those wiring-only claims. These receipts stay applicable
only because every relevant path above is byte-identical. Prior `qa` and
`safety-reviewer` PASS verdicts applied to the old head only. The old head's
full gate FAILED (exit 1: 3 failed, 13863 passed, 14 skipped in 28959.85 s); it
is neither pending nor passed, and the #1044 fixes are not evidence that it now
passes. A final new-head full gate is still required.

Limits: a failure before task creation leaves nothing to own; if the test task
itself is cancelled mid-drain, that cancellation propagates and the owned task
may stay pending; and asyncio cannot force a task to finish, so a task still
pending after every owned blocker is released is reported in the call phase but
may still delay loop teardown (that would indicate a real production
non-termination). This fixes one proven failure path only: it does not identify
#1042's wait site or the causes of the old full-gate failures, and it claims no
speedup, CI ETA or hardware result. No E11 status, plan or decision change;
#954 and E11-S3 remain open.

**20 Oct 2026, #1044 real MCP lifecycle probe deadline split into two phases:**
`tests/test_process_exit.py::test_parse_and_real_mcp_subprocess_exits_cleanly`
no longer has one combined 30 s bound covering interpreter import startup and
the work under test. The child now has at most 30 s to finish its real
`roastpilot_agent` imports and atomically publish a fresh, PID-bound private
ready marker immediately before the existing lifecycle, then at most 30 s for
the original real mock-driver MCP start, bootstrap-safe server-info assertion,
bounded parse, MCP stop, child-gone check and interpreter exit. The lifecycle
bound is anchored at the last reading that saw the marker absent, so total
observation is at most 60 s plus the existing bounded cleanup (MCP group, then
the outer group only while unreaped, one 5 s collection). Missing, stale,
invalid or late readiness, premature exit, either overrun, a failed original
assertion or a surviving owned process stays a hard failure; there is no retry,
skip or blanket timeout increase. Test name, markers, decorator, `main()`,
`PidCapturingProcess` and assertions are unchanged, as are production
start/call/stop/parser budgets and the other five probes. Focused stdlib-sentinel
proofs cover both phases and owned-group cleanup. This is a reliability
correction to the test deadline's meaning: normal execution is not deliberately
delayed, and no speedup or full-suite/CI gain is claimed. Installer deadlines and
their separately observed failures are unchanged and not resolved. #954 and
E11-S3 are unchanged. No new decision number.

Review-repair round (test harness only; real 30 s + 30 s defaults unchanged):
an ordinary exception from the one bounded post-kill output collection is now
cleanup trouble, so the phase failure keeps its reason plus cleanup context and
an incidental primary exception is re-raised as the same object, noted when
collection is incomplete. Proof-only bounded waits raise a distinct assertion,
the proof fixture records and rejects any signal to an already-reaped outer
for every consumer, and two negative proofs use a generous 100 s injected
import budget instead of artificial 5/9 s startup margins. Known retained
residual: the outer group is signalled only while its leader is unreaped, so a
hypothetical descendant left in that group after leader exit would not be
signalled; current MCP children own separate sessions and parsing uses threads.
Cleanup wording reports attempted cleanup, not proof that every signal landed.

Approved amendment A1 (third file, test only): in
`tests/test_capture_agent_usage.py`, the native Git live-overflow test (IDs
`[1]`/`[2]`) no longer asserts that the whole call took under 1 s. Each
parameter first runs a real child writing exactly the 64 KiB cap, which must be
drained and accepted (exact output, no failure, exit 0), then a real child
writing cap + 1 bytes that lingers. That call must fail exactly once at the
overflow site with no mapped exception context, strictly before the deadline
computed from production's own first monotonic reading plus its unchanged 5 s
constant, and the still-live child must then be signal-terminated and reaped
with both pipes closed and quiet diagnostics. Observation uses only an
argv-only Popen spy, a `_fail` recorder and a module-binding time proxy, all
delegating to saved originals and restored per call; nothing fakes a clock,
selector, read, kill or pipe, and no new elapsed threshold is added. A
synthetic 0.05 s deadline case keeps the witness non-vacuous. Production code,
the 64 KiB cap and the 5 s deadline are unchanged. The earlier interrupted full
run is incomplete diagnostic evidence only (exit 2: 2 failed, 2720 passed,
1 skipped; one genuine whole-call elapsed failure of about 1.64 s on the stderr
overflow case, and one nested-suite failure induced by the interruption); no
pass is inferred from it and no cause of that latency or of host contention is
claimed. No speedup is claimed and no decision number is added. #954 and E11-S3
are unchanged.

A1 repair (test only): the at-cap and overflow writer children now arm a real
20 s SIGALRM self-deadline before their first potentially blocking write
(previously their only self-limit was a sleep reached after that write); a
self-deadline death is never accepted as live termination. The independent
rescue now closes open pipes of every captured handle, including already-reaped
ones, while kill and wait still apply only to running handles, and one new
real-child regression covers that. Production code, the 64 KiB cap and the 5 s
deadline remain unchanged.

Approved amendment A2 (test selection only): in `tests/test_pi_installer.py`,
`test_two_installer_runs_overlap_without_cross_run_leaks` now marks only its
`[success]`, `[partial-launch]` and `[cleanup-continues]` parameters `serial`
(C3: real installer overlap/partial-launch scenario with fixed 180 s bounds), so
no unrelated test runs alongside them. Success and cleanup-continues still start
two real installers that overlap internally; partial-launch starts one real
installer, waits for its live barrier descendant and then injects the second
launch failure. The other nine parameters stay ordinary, all twelve node IDs
and their order are unchanged, and the bodies, helpers, assertions and 180 s
bounds are unchanged. The closed installer serial inventory in
`tests/test_pytest_governance.py` grows from seven to exactly ten. The CI serial
lane and the exhaustive witness's serial selection now carry these three cases.
This is a candidate fix only: the earlier r2 full run remains FAIL (exit 1:
1 failed, 13875 passed, 14 skipped in 16248.97 s; the sole failure was the
exhaustive witness, whose inner ordinary run had 3 failed, 13806 passed and
16 skipped in 10334.14 s, while all three cases passed in the outer
single-process run). Only the last inner traceback (the hostname-barrier
readiness assertion) was retained, so the earlier individual causes are
unknown. No host cause, regression cause, speedup, CI ETA or serial-placement
success is claimed, and no decision number is added. #954 and E11-S3 are
unchanged.

**17 Oct 2026, #1036 one real packaging wheel reused per test module:**
`tests/test_packaging.py` changes exactly three lines: `built_wheel` is now
`scope="module"`, takes a typed `pytest.TempPathFactory` and builds into
`tmp_path_factory.mktemp("dist")`. The genuine `python -m build --wheel` call,
`check=True`, one-wheel cardinality guard and return are unchanged, so the four
consumers share one real read-only wheel per module instance in one pytest
process. The separate stale-`web/dist` marker, rebuild and cleanup test stays
unchanged and independent. Clean-venv install, CLI `--version` and
packaged-SPA-path assertions are unchanged; no live HTTP request is claimed
(the older, overstated docstring is retained). No production, build-hook, CI,
dependency, marker, helper or assertion change. All 15 original packaging
cases keep their IDs, order, parameters and selection markers; all 13871
global IDs keep their order. No recurring test is added (K = 0); the one-time
diagnostic, mutation and review cost was real.

Disclosed trade-off: consumers lose independent per-consumer rebuilds, and a
build failure is one cached fixture error reported as 4 ERROR (still
fail-closed). Current consumers are read-only; future ones must preserve the
artifact's immutability, a convention the O2 observations support but nothing
enforces in general. A diagnostic plugin saw 5 real backend calls in baseline
(4 ordinary, 1 stale) and 2 (1 ordinary, 1 stale) in each of two separate
candidate processes, each with the 4 consumers on one artifact, 10 unchanged
boundary SHA-256 readings and distinct output directories. Their digests
happened to match; no universal bitwise reproducibility is claimed.

Fault recipes M1-M4, confined to the fixture, each used a safety commit, exact
snapshot, hash-checked restore and fresh bytecode prefix. M1 (function scope)
kept all 15 cases passing but O1 counted 4 builds: an observation failure, not
an original-test kill. M2 (build exit 1), M3 (no-op, zero wheels) and M4
(duplicate wheel) each gave the intended 4 setup ERROR and 11 PASS. Four mutant
processes: 48 PASS, 12 ERROR; four restored-candidate (not baseline) witnesses:
60 PASS. No invalid mutation or rescue. Pip compilation in the tests' own fresh
smoke venvs may write `.pyc` files; source prefix cold controls held.
Collection-tooling serialisation fixes were tooling, not subject, failures.

Fixed predeclared value test, whole 15-case module, fresh-process BSD `time`
real seconds (coverage and probes off; identical Python 3.11.14, 114 declared
versions, Node 22.22.2, npm 10.9.7, plugins, options and bytecode controls).
Values are B vs C throughout, regardless of execution order:
pair 1 (B then C) 81.03 vs 49.00, 39.5285697%; pair 2 (C then B) 78.57 vs
46.18, 41.2243859%; pair 3 (B then C) 77.82 vs 46.48, 40.2724235%. Median
relative 40.27242354%, median raw 32.03 s, K = 0, net 32.03 s. Peak-RSS deltas
-2,719,744, -1,130,496 and -3,211,264 bytes (median -2,719,744). All four bars
pass; all six trials 15 PASS, 0 skips; no tuning, selection or rescue. No other
parent model, test or build ran during the series; unrelated host load was not
controlled. A module gain, not a full-suite or whole-CI claim (the Package job
is off the ordinary critical path). Supplementary Coverage API runs (config
off, branch on, exact includes, started before pytest import) passed on B and
C: 12 measured production files have identical statements, executed, missing
and branch arcs; changed lines 200, 201 and 212 were all hit, with no missing
lines or new missing arcs. Coverage config, policy and thresholds unchanged;
Node/npm and the uninstrumented build and clean-venv children are not covered.

Independent native QA: local PASS, 15 PASS 0 skips, static gates 0, no blocking
or medium finding; one low informational note (the shared-artifact
immutability convention) is retained and disclosed above. QA ran a
byte-identical external mirror at the same commit with the declared bundled
Node 24.19.0 / npm 11.17.0 (not claimed equivalent to the Node 22 gates); the
attested source stayed ignored-clean, tracked bytes in both roots unchanged.
The normal command printer rejects an absolute mirror selector, so the lead
used the standing AGENTS procedural exception to render the verified absolute
path with the unchanged committed renderers and the byte-identical five
permission rules; no helper, role, permission or gate source changed, no denied
provider call was retried, and all five commands ran exactly and in order. The
lead's npm alias was corrected before QA launch to the bundle's real CLI. The
author earlier omitted explicit `cd` prefixes; the parent verified actual cwd,
own venv, imports and source writes, with no universal-discipline claim.

Focused local evidence only. The final current-head single-process all-markers
coverage, static and CLI gates, product audit, hosted required checks, CodeQL,
ready-head Codex review and protected merge remain mandatory and unrecorded;
no future pass, timing or merge is implied. No E11 status, hardware-ready claim
or new decision number. The parent orchestrated, profiled, validated and
adjudicated; the same named native leaf authored source and docs. Lead-adopted
under the standing autonomy exception; no individual human review is claimed.

**17 Oct 2026, #1034 installed-model setup trimmed in four installer
fallback cases:** `tests/test_pi_installer.py` gains a private
`_seed_installed_model` helper. On a fresh harness it creates only the two
fixture files, `model_quantized.onnx` (`MODEL`) and
`preprocessor_config.json` (`CONFIG`), under the genuine rooted
`var/lib/roastpilot-agent/models/onnx/int8` path as regular non-link 0644
files, and refuses the tested used-root and used-log states; it reuses the
existing fixture bytes and computes or invents no digest. Four cases now
seed instead of running a first successful install: the `missing-peer`,
`symlink` and `incomplete` parameters of
`test_only_complete_verified_installed_models_are_reused`, and
`test_failed_reuse_digest_inspection_falls_back_to_fresh_model_acquisition`.
Their first successful setup calls and initial log-offset handling are the
deliberately replaced lines (offset 0 on a fresh log); the real subject
installer runs, fault inputs, mutation branches, second-run arguments and
environment, and subject assertions are unchanged. `bad-digest` keeps its
genuine first full install and real fallback run. The four anchors stay
byte-identical: idempotence
(`test_installer_full_run_is_idempotent_and_keeps_secret_protected`), valid
reuse (`test_rerun_reuses_verified_model_and_retains_a_valid_existing_key`)
and promotion (`test_model_digests_cover_stage_root_snapshot_and_destination`,
`test_promoted_model_files_are_mode_0644`).

The trimmed cases now start from a fresh machine with model files present,
not a re-run after a full install, so pipx state, unit, env file, hostname
marker, groups and fake counters differ. Genuine positive and negative
reinstall contexts remain at class level (`bad-digest` and the anchors);
whole-machine trace equivalence is not claimed. The helper is a private
trusted fixture helper, not a general snapshot API or hostile
filesystem-race boundary; there is no shared, cached or `autouse` seam and
no production change. All 596 original installer cases keep their IDs,
order, parameters and selection markers, plus seven appended proofs (603);
the global collection keeps all 13864 old IDs in order plus the 7 (13871).
P1 checks the exact 9-path tree, bytes, modes, regular non-links, no extra
state and both fresh-only refusals. P2 runs the actual Bash installer on the
seed: reuse through the exact `--from-dir` directory, no `MODEL_FETCH`,
valid files afterwards. P3 covers five explicit routing values with a
distinct `RuntimeError` blocker (`_blocked_installer_run`, used only by P3;
the subject `_run` stays real), including an unknown value raising
`AssertionError` before seed or run. P3's `parametrize` is the only new
marker; selection policy is unchanged.

Mutation evidence: 21 recipes, 19 killing and 2 expected survivors. The four
fallback recipes ran in baseline B and candidate C (8 processes, 10 failed
subject nodes); 9 helper and 6 wiring recipes ran on C (15 processes). Of 25
mutant processes, 23 failed as intended and the 2 survivors passed; the 41
mutant node outcomes were 32 failed and 9 passed (non-primary P3 cases and
the survivors). Each attempt used exact file-copy snapshot and restoration
with hash checks and a fresh bytecode prefix, then a restored witness (25
processes, 41 green nodes; no invalid attempt or rescue rerun). Baseline
mutants temporarily used base test bytes inside the author's own worktree;
both files were restored to the candidate safety commit before the
same-node witnesses, so no per-variant baseline-green rerun is claimed. The
initial baseline profile and three separate matched baseline 7-case
processes were green (the normal B controls). Survivors S1/S2 (offset forced
to 0 in `bad-digest`) pass on B and C: pre-existing and disclosed, not an
introduced regression or production defect. These are finite named
regressions, not a universal no-regression claim.

Fixed value test, 7-case cohort, complete fresh-process wall seconds
(startup, collection, setup, cleanup; coverage off; matched Python 3.11.14,
114 declared versions, plugins and options):

- pair 1 (B then C): B 93.221365333 vs C 65.740600250, a 29.47904162% saving;
- pair 2 (C then B): B 90.889727417 vs C 65.632834333, a 27.78850130% saving;
- pair 3 (B then C): B 90.392274500 vs C 65.796962625, a 27.20952870% saving.

Median raw saving 25.25689308398 s, median relative 27.7885012991%. K, the
complete fresh-process wall of all seven proofs (9.253393500, 9.243783083,
9.137340125 s), is 9.24378308299 s; net 16.01311000099 s. Peak-RSS deltas
+1,622,016, -458,752 and +2,424,832 bytes (median +1,622,016, within the
33,554,432-byte bar). All four predeclared bars pass; every trial is
retained, with no threshold tuning or favourable selection. No other parent
model, test or build ran during the accepted series; unrelated host load was
not controlled. The cohort gain is not a full-suite or hosted CI claim. C1
(the five original fallback cases, proofs excluded): identical statements,
missing lines and branch arcs in B and C for the 15 measured production
Python files; every changed executable line in `_seed_installed_model` and in
the two consumer functions' wiring was hit (`_blocked_installer_run`
runs only under the P3 proofs, so only in C2). C2 (those five plus
all seven proofs): all 69 changed executable test lines and every new arc
executed. Both used a supplementary Coverage API run (`config_file=False`,
exact file includes, started before pytest import); no repository coverage
configuration, source policy or threshold changed. No Python coverage of
Bash is claimed; Bash evidence is the trace assertions and the fallback mutations.

Independent native local QA passed with no blocking or medium finding; the
low pre-existing offset survivor is consciously retained outside this slice.
This entry records measured local focused evidence only: the full current-head
single-process all-markers coverage, static and CLI gates, final product
audit and hosted protected delivery checks remain mandatory and are not
recorded here. Test infrastructure only: no production, script, dependency,
provider, permission, CI, selection-marker or hardware change, and no E11
status claim. Lead-adopted under the operator's autonomy exception, not
individually human-reviewed. The parent orchestrated, profiled, validated
and adjudicated; the same named native leaf authored the committed source
and this entry.

**17 Oct 2026, #1032 real report cost rows reused in bean-sourcing layout
tests:** `tests/test_bakeoff_bean_sourcing.py` gains a builder,
`_build_default_roster_cost_rows`, and a module-scoped
`default_roster_cost_rows` fixture. The stateless builder makes one real
`bo.estimate_cost(bo.load_corpus(bo.DEFAULT_FIXTURES_DIR), bo.MODEL_ROSTER)`
call over the full committed corpus and the full default roster each time it
is invoked. Fixture setup invokes it once per pytest module instance (so once
per xdist worker) and holds the rows in memory only; P1 and P4 call the
builder directly, and P2 and the excluded real-path tests call the producer
independently. Each
fixture call returns a fresh list of the shared frozen `ModelCostEstimate`
rows. The 21 presentation-only `render_report` tests mapped in the contract
take that fixture instead of `corpus` and keep their literal prefixes `[:1]`,
`[:2]` and `[:3]`. The function-scoped `corpus`, `small_corpus` and
`three_page_corpus` fixtures are byte-unchanged for every other consumer, and
the estimator, pricing, pipeline, budget, retry, custom-roster and statistics
tests stay on their real paths (genuine statistics, default 10,000 resamples).
The 282 original cases keep their IDs, order, assertions, parameters and
markers; four unmarked proof cases are appended (286 in total). They cover
real-producer use on full inputs through call-time spies, exact equality of
prefixes 1, 2 and 3 with the authentic original expression, fresh lists over
shared frozen rows (consumer mutation isolation and `FrozenInstanceError`),
and propagation of loader and estimator failures followed by a real
successful rebuild.

Nine named mutation recipes were run on the initial head and again on the
repaired head: 18 actual executions against the 4 proof cases. Every execution
failed at its intended named assertion (P4's estimator and loader cases at the
second and first `DID NOT RAISE` respectively), was restored by exact byte
copy with a hash check, and was followed by all four proofs passing. There
were no invalid or surviving attempts.

The first value series, on the initial head, passed every fixed bar: median
saving 24.9903% (11.6204 s raw), K 4.52073 s, net 7.09969 s, median peak-RSS
delta −4,767,744 bytes. Its supplementary test-module coverage then found two
P4 recorder-body lines never executed. The repair changed only P4: its
recorder now delegates to the captured real estimator, and after both failure
probes the same stateless builder makes one real successful call, asserting
one genuine row per default-roster entry from exactly one estimator call over
the full corpus. All three pairs, all three K runs and both coverage checks
were then renewed on the repaired head (baseline B vs candidate C, complete
fresh-process seconds over the original 282-case selection, coverage off):

- pair 1 (B then C): 46.916 vs 35.019, a 25.36% saving;
- pair 2 (C then B): 46.624 vs 34.972, a 24.99% saving;
- pair 3 (B then C): 46.847 vs 34.738, a 25.85% saving.

The median saving was 25.3592% (11.89759 s). K, the median complete
fresh-process wall time of all four proofs including startup, collection and
cleanup, was 5.08726 s (runs 4.98589, 5.10075 and 5.08726 s), for a net
6.81033 s. Peak-RSS deltas were −6,651,904, +9,453,568 and +4,603,904 bytes
(median +4,603,904, within the 33,554,432-byte bar). All four fixed bars pass.
Both complete series are retained; no favourable rerun, series selection or
bar change was made. Script coverage over the original 282 cases has exactly
identical missing statements and branch arcs in B and C, and test-module
coverage over all 286 cases executes all 110 added or changed executable
statement lines and every added branch arc, with no pragma and no change to
coverage configuration, source selection or thresholds.

These are module-only measurements, not a whole-suite or hosted CI claim, and
unrelated host load was not controlled. Equivalence is proven only for the
finite prefixes 1, 2 and 3; the 21 consumers no longer each repeat the
producer, and a builder failure now fans out as setup errors to them. Fixture
scope, the absence of `autouse` and each wiring literal are audited in the
diff rather than mutation-killed. Independent local QA review passed with no
must-fix or should-fix finding. Delivery of this change requires the full
single-process all-markers coverage, static and CLI gates and the hosted,
protected delivery checks; this entry does not record their result. Test
infrastructure only: no production, script, provider, permission, CI,
dependency, marker or hardware change, and no E11 status claim. Lead-adopted
under the operator's autonomy exception, not individually human-reviewed.

**17 Oct 2026, #1030 unused bean-parser import skipped at session cleanup:**
the root `tests/conftest.py` `pytest_sessionfinish` hook now returns before
importing `roastpilot_agent.bean_sourcing` only when the module is absent from
`sys.modules` and the cached package is an exact `ModuleType` whose raw
namespace has the canonical exact-`str` `__name__`, an exact-list `__path__`
of exact-`str` entries, and no `bean_sourcing` or `__getattr__` entry. The
check reads only that raw namespace and makes no dynamic attribute lookup.
Every unknown, malformed, dynamic, subclassed or `None`-valued state falls
through to the unchanged original typed import, lock, capture and clear, and
`shutdown(wait=True, cancel_futures=True)` outside the lock. One new
line-specific comment suppresses the two strict Pyright unknown-type
diagnostics on the path-entry check; the hook gains no other new suppression
or cast, and its three existing private-usage ignores remain. A new unmarked
module adds 29 proof cases: skip, 15 fall-through states compared with a
literal copy of the original import under a meta-path blocker, a `None`
attribute, 5 loaded forms, and lock, order, argument, repeat, failure and
real-executor cleanup checks. The fifteenth state, added after QA found the
negative proof missing, is a list-subclass `__path__` whose iterator must not
be invoked. All existing cases and fixtures are preserved. The original 28
guard and cleanup mutants plus one list-subclass mutant (29 variants) each
failed at their intended behavioural check. This is finite assurance under
ordinary import machinery and cache assumptions, not a universal proof; under
those assumptions no cleanup that the original hook would perform is skipped.
Trade-off: a `bean_sourcing` that no test imported is no longer import-smoked
by unrelated cleanup, whether it is broken or its package path cannot resolve
it; the dedicated bean-sourcing and catalogue test modules still import it
at collection, and the full gate runs both.

Three alternating matched pairs of the unchanged real five-scenario
environment-guard node (fresh single processes, coverage off; baseline B vs
candidate C call seconds):

- pair 1 (B then C): 9.679 vs 6.258, a 35.34% saving;
- pair 2 (C then B): 9.446 vs 6.275, a 33.57% saving;
- pair 3 (B then C): 9.565 vs 6.354, a 33.57% saving.

The median saving was 33.57% (3.211 s). Peak-RSS deltas were +311,296,
−32,768 and +294,912 bytes (median +294,912). Against the original 28 cases,
K (the median complete fresh-process wall time of all new cases, including
startup, collection and session cleanup) was 0.750 s, for a net 2.461 s.
These matched pairs are retained unchanged: for the selected node, only a
conftest comment has changed since, and the executable tokens, the selected
test and production dependency bytes are the same. After the QA repair, K
for all 29 cases was remeasured in three fresh full processes (0.730, 0.730
and 0.781 s), a median of 0.730 s, for a net 2.481 s. All four fixed bars
still pass. The two K results are not evidence of a proof speed-up: the
corpus differs and host load was not controlled. No new pair series, tuning
or threshold change was made. These are selected-node measurements, not a
whole-suite or CI forecast. Test
infrastructure only: no production, CI, marker, sentinel, dependency or
hardware change, and no E11 status claim. These measurements do not replace
the full all-markers coverage, static and CLI gates, independent QA, security
and product review, or protected delivery requirements. Lead-adopted under
the operator's autonomy exception, not individually human-reviewed.

**17 Oct 2026, #1026 Codex scanner opaque string-run skip:** once a JSON
string's 64-character discriminator prefix is already full and marked
truncated, and only in ordinary string state, the Codex root scanner skips
ordinary characters to the next quote, backslash or C0 control. That
character still enters the unchanged per-character automaton. Escape and
`\u` states never skip. Decoded chunks are still at most 64 KiB, with strict
UTF-8, unchanged scanner state and messages, and the real 8 MiB event and
64 MiB aggregate limits. A frozen copy of the original scanner keeps its
executable syntax tree. It differs only by renames and two line-specific
comments for inherited typing errors, with no whole-file suppression. The
copy is compared with the candidate over a finite exhaustive short-suffix
corpus, 2,500 seeded events and literal, chunked-stream, error, work and
retention anchors. This is finite assurance, not a proof over all inputs,
and it assumes CPython `re` is correct. All 1,023 existing cases in the
capture test module keep their bodies, assertions and markers. The slice adds
65 cases: 58 parser proof cases in that module and 7 overlap-readiness helper
cases in the installer test module. The oracle hash pin (T0) keeps its
unchanged source hash, but now reads the oracle's exact line span from its own
module file by syntax-tree position instead of `inspect.getsource`.

A first full all-markers attempt failed and is preserved as evidence, not as
a completion. The outer run had 1 failure, 2,717 passes and 1 skip before the
parent stopped it gracefully. Its nested ordinary four-worker run had 4
failures, 13,756 passes and 16 skips in 2,952.99 s. The four failures were:

- the docs-marker exactness guard, which correctly reported the T0
  `inspect.getsource` result as an ambiguous same-module helper-class receiver;
- three positive installer overlap cases (`success`, `partial-launch` and
  `cleanup-continues`), which missed the 35 s startup deadline before reaching
  the hostname barrier.

No host-load or root-cause claim is made. The repair changes only tests. T0
uses the syntax-tree span described above, and the docs-marker classifier is
unchanged. The positive overlap harness now allows 180 s for startup, 180 s
for completion and a 180 s fake barrier (set for the positive overlap only).
It fails early when an owned installer exits before readiness. The fake's
default 30 s barrier and its exits 64 and 65 are unchanged, as are the real
overlap, the nonce and owned-process-group cleanup. The 180 s figures are
test allowances, not production requirements, and the production installer is
unchanged. Adding the installer test module to this slice's file scope is a
lead-adopted extension under the operator's autonomy authorisation and exception to AGENTS.md;
it was not individually ratified by a human.

Both measurement series used 3 alternating matched pairs of the two unchanged
real 64 MiB aggregate stress nodes (each node in a separate fresh process;
summed call-phase seconds, baseline B vs candidate C). The initial series
covered the candidate with the 58 parser proof cases:

- pair 1 (B then C): 21.101 vs 0.399, a 98.11% saving;
- pair 2 (C then B): 20.963 vs 0.501, a 97.61% saving;
- pair 3 (B then C): 25.204 vs 0.828, a 96.72% saving.

Its median saving was 97.61% (20.70 s). The new cases cost K = 7.71 s
(median all-phase), for a net 12.99 s. Median peak RSS was 53,362,688 bytes
lower. The final remeasurement covered the repaired head, with K covering all
65 added cases:

- pair 1 (B then C): 21.995 vs 0.409, a 98.14% saving;
- pair 2 (C then B): 21.869 vs 0.407, a 98.14% saving;
- pair 3 (B then C): 21.837 vs 0.404, a 98.15% saving.

Its median saving was 98.14% (21.46 s), with K = 3.76 s, for a net 17.70 s.
Median peak RSS was 54,673,408 bytes lower. All four unchanged ratified bars
passed in both series. The series are not evidence of a change between them:
unrelated host load was not controlled and the proof corpus differs. These are
finite measurements of the selected nodes, not a whole-suite or ordinary-CI
forecast. Usage capture is not activated, and permissions, providers and
hardware are unchanged. These measurements do not substitute for the full
all-markers gate or independent review. This records test and tooling
infrastructure only, with no E11 status, hardware, Pi, installation or
release claim.

**16 Oct 2026, #1024 fake filesystem-check early dispatch:** the installer
test harness's fake `test` command now runs its unchanged check logic (fault
injections 41/48/41, post-success `-d` hook/46, `0/1` normalisation,
shell-builtin backend) before the shell reads the unrelated multi-command
dispatcher; the shared recording, secret-environment and locale prefix still
runs first, and the external fake-command seam and `/usr/bin/env bash`
selection are unchanged. New nodes witness the early exit against a
non-filesystem control and the prefix order. Over 3 alternating matched pairs
of three unchanged installer nodes (summed call-phase seconds, baseline B vs
candidate C): pair 1 (B then C) 52.709 vs 48.989, 7.06% saving; pair 2 (C then
B) 53.870 vs 49.746, 7.66%; pair 3 (B then C) 53.925 vs 49.590, 8.04%. Median
saving 7.66% (4.12 s); the two new nodes cost K = 1.10 s (median all-phase),
for a net 3.03 s; all three ratified bars passed. Unrelated host load was not
controlled. This is a finite measurement of the selected tests, not a module,
whole-suite or CI claim. `packaging/` is unchanged. This records test
infrastructure only, with no E11 status, hardware, Pi, installation or release
claim.

**15 Oct 2026, #1022 docs-marker audit imported-source parse reuse:** within
one bounded docs-reader audit operation, the analyser's four imported-module
parse sites share the syntax tree of byte-identical imported source text
through the existing per-operation proxy memo, bounded by entry and
source-character budgets with least-recently-used eviction and an
authentic-parse bypass for oversized text. File reads, import resolution,
reader decisions, ambiguity and error behaviour are unchanged; failed parses
are never retained and nothing persists beyond the operation. Comparisons with
the cache-disabled parser over a finite fixture corpus and a one-time
current-repository check, with literal anchors, preserve the tested outcomes;
this is not a proof over all sources. Reuse engages only in the admitted
standard recording warnings context. The captured default action, filters,
dispatcher and handlers must remain unchanged before lookup and after parsing;
other contexts parse authentically. Admission also requires every filter
record to be a standard five-field tuple with a known action, `None` or
compiled string-pattern message selectors, `None`, exact-string or compiled
string-pattern module selectors, a `Warning` category whose metaclass is
exactly `type`, and a non-negative integer line; other records parse
authentically. Within the same admitted recording
context, repeated identical parser warnings may be recorded fewer times. This
diagnostic exception was explicitly approved by the maintainer at contract
ratification. This records test infrastructure only, with no E11 status,
hardware, Pi, installation or release claim. Timing and memory evidence is
recorded in the PR and issue.

**15 Oct 2026, #1019 governance declaration scan:** the declaration-state
scanner in the review-authority governance test now reuses its pending
next-opener and next-terminator positions instead of re-searching each
remaining suffix for every token. The opener grammar (an exclamation-mark
opener followed by an uppercase letter), non-nesting state, first-close
behaviour, unterminated declarations and boundary semantics are unchanged.
Comparisons against a frozen copy of the original scanner, over finite
exhaustive and seeded corpora, and independent literal anchors preserve the
tested declaration and boundary outcomes, with deterministic bounded-work
proofs; this is not an exhaustive proof over all strings. This records test
infrastructure only, with no E11 status, hardware, Pi, installation or
release claim. Timing evidence is recorded in the PR and issue.

**14 Oct 2026, #1017 fake filesystem-check backend:** the installer test
harness's fake `test` command remains the external command at the installer's
privilege seam, but now evaluates each check with the shell's own `test`
instead of spawning a second external checker. Recording, locale and
secret-environment checks, fault injections (41/48/41), the post-success `-d`
mutation hook and the 0/1 normalisation are unchanged. New
`test_fake_test_backend_*` nodes prove agreement with the external reference
for the seven installer check forms, liveness, injections and the hook, and
that a default run stays inside that proven domain. `packaging/` is unchanged.
This records test infrastructure only, with no E11 status, hardware, Pi,
installation or release claim. Timing evidence is recorded in the PR and issue.

**14 Oct 2026, #1015 nested QA-wrapper witness partition (D217):** the single
`exhaustive_only` witness runs its closed-environment nested suite as three
sequential, proven-disjoint selections (ordinary under four-worker `worksteal`,
serial plus stress in one process, packaging in one process) plus one bounded
broad gate-only worker probe. Ordinary tests no longer have guaranteed
single-process sequential execution under the closed environment (D217 G2);
the mandatory outer single-process full gate is unchanged and not equivalent.
This records test infrastructure only, with no E11 status, hardware, Pi,
installation or release claim. Timing evidence is recorded in the PR and issue.

**14 Oct 2026 — #1013 MCP 0.2.4 dependency adoption:** this records dependency
adoption only. The public 0.2.4 release is not a cold candidate; D196 remains
unchanged. This makes no installation, hardware, Pi or epic-completion claim.
coffee-roaster-mcp#234 may remain open for nested-suite optimisation.

**5 Oct 2026 — D210/D211 retrospective cold qualification:** the original
completed supervised 10+10 cold run returned `NOT_CONFORMANT`, exit 6, because
its original D210 evaluator misclassified the exact MCP prepared-session reason.
That result, original evaluator/wheel identities and sealed bytes remain unchanged.
A separate offline policy 4 interpretation revision 1 assessment returned
`temperature_screened_conformant` with zero findings; the corrected wheel was
not installed on Pi. Independent safety, MCP-contract, QA, security and direct
Pi-evidence reviews completed. The final independent Pi reviewer returned PASS
for the narrow retrospective 10+10 cold qualification, accepting the separate
supplementary artifact receipt as host attestation. #954 stays OPEN; E11-S3 is
in progress. The separately authorised live acceptance and release gates remain
outstanding. This supersedes earlier E11-S3 physical-run and review status
snapshots. Historical policies 1–3 and original policy 4 remain reproducible.
Current runtime requires the revised exact result class/revision. See the D211
section of `docs/deployment/cold-characterisation-runbook.md` for evidence limits.


#1071 (D225): the operator-attested stranded-fault retirement software (store transaction,
service and endpoint, and operator UI) is delivered and tested hardware-free only; it is not
deployed or validated on Pi hardware. E11-S3 remains in progress and #954 stays open. D225
clauses 9 and 10 (successor candidate binding and any retained-Pi database action) remain
separate operator-gated steps.

## Active Epic

**6 Sep 2026 — D-ToS-1 governance reconciliation (#938).** Verified live
`main` branch protection: `required_approving_review_count=0`; strict mode;
`enforce_admins=true`; `required_conversation_resolution=true`; force-push/
deletion `false`; app-pinned required checks `Checks`, `Web (lint + typecheck
+ unit)`, `Web (Playwright snapshots)`, and `codecov/patch`.
`CLAUDE_HEADLESS_ENABLED` is unset: consumer-OAuth headless Claude CI (the
hosted `Claude Code Review` job and the `@claude` responder) is retired under
D-ToS-1, merged in agent commit
`299fb5a93d09e54f58d370f7a35e5ce15f278150` (PR #923). A skipped headless job
is expected, never a failure. The D108-D118 PR-scoped Claude approval bridge
mechanism is retained in the codebase but **dormant**: it gates nothing while
`main` requires zero approving reviews. Restoring it is an operator-owned
branch-protection decision, not automatic. The merge bar remains CI,
`codecov/patch`, CodeQL handling, GitHub Codex's exact-current-head review
and wait, `required_conversation_resolution`, independent triage, and
risk-routed authenticated local Claude assurance. This entry supersedes the
operative approval wording in the "31 Jul 2026 — CLAUDE PR-SCOPED APPROVAL
RESTORED (#663 / D108-D118)" record, the earlier 31-Jul "#663 / D108-D118"
status summary, and the residual June instructions to arm or require the
SHA-scoped `review-gate`, plus the 17-Aug #735 statement that the headless
review itself still runs unskipped, all now marked historical. D108-D118
already retired that SHA-scoped mechanism; D-ToS-1 is unrelated to that
retirement; it must not be restored.

**1 Sep 2026 — #702 (D180/D181) closure:** PR #872 merged at
`fdb354cd7b697261faf55212eee73e9504528281`; the issue is closed and the
project item is Done. Main CI run `33542699280` and CodeQL run `33542699137`
are green; disposable proofs #930, #931, and #933 completed. All 98 threads
are resolved; the final 22 were independently classified as 17 addressed and
5 deferred to #932 under the finite approved AST boundary. Plan PR #55 merged
to main at `44996e047f9b76ec702ecf535448da03b738e859`. D181 narrows and
corrects D180's final implementation and evidence clauses. This closure
supersedes the in-progress or stays-open-pending language in all earlier #702
(D180) entries below, which are now historical.

**4 Oct 2026 — #954 D210 local candidate:** **Historical snapshot — physical-run,
review and sequencing status superseded by the 5 Oct D210/D211 entry above.**
At that time, cold phases were fixed at
600 seconds each (recording-off then recording-on), with relative advisory
minutes 4–9 and the unchanged 60-second transition budget. Current success
requires strict policy 4. Historical 30+30 evidence keeps its original policies
1–3; mixed, unknown or substituted generations fail closed. Local plan binding:
`6a4d2321b737491f7f25a428efd2cefa95b3d34b`. Independent safety, security and QA
review and exact candidate/artifact freezing belong to the lead. Installation
is tomorrow-only (5 October 2026); the machine is off tonight. No physical
qualification has passed; #954 remains open and E11-S3 remains unstarted.
No PR, CI or slow/full suite precedes operator-owned 10+10 qualification.
This entry supersedes only current runtime policy/duration wording below;
historical evidence and all other gates retain their original meaning.

**4 Oct 2026 — #997 D209 cold temperature activation (software only; #954 is
open):** **Historical snapshot — physical-run,
review and sequencing status superseded by the 5 Oct D210/D211 entry above.**
At that time, the cold temperature work was delivered as software across S1 (PR
#998), S2a (PR #999), T1 (PR #1000) and T2 (the runtime activation plus the
runbook, registry and E11 reconciliation). Every cold tick now retains a paired
tick-temperature record from the same read; the D209 engineering screen (bean
and environment temperatures within 5 to 40 °C from the 60-second boundary,
accepted-packet progress, a Celsius last packet, raw/typed agreement and no
newly counted fault) aborts a phase without finalisation; an operator-asserted
reviewed MCP candidate is recorded for each phase; and runtime success requires
temperature conformance policy 3. The candidate is an operator assertion and
does not attest the bytes that are installed. No release, installation,
hardware, Pi or physical cold run has taken place: E11-S3 is not started, #954
is open, and every supervised gate is unexecuted. This is software and
documentation evidence only.

**3 Oct 2026 — #954 cold characterisation software delivered (#954 stays
OPEN):** **Historical snapshot — physical-run,
review and sequencing status superseded by the 5 Oct D210/D211 entry above.**
At that time, the software for the supervised cold characterisation was delivered
across U1 (PR #993), U2 (PR #994), the U3 cold view (PR #995) and U4 (the
`roastpilot-agent cold-characterisation` action, same-loop hosting of the
read-only app, and `docs/deployment/cold-characterisation-runbook.md`). No
hardware, Pi or physical cold run has taken place: the supervised gate chain
is outstanding and unexecuted, E11-S3 is not started, and #954 is open. This
is software and documentation evidence only.

**12 Sep 2026 — #138 E11-S2 native installer and deployment-documentation
completion:** the four planned software/documentation slices are complete. The
native installer and managed service/configuration paths, pinned local model,
and `docs/deployment/pi-appliance.md` are delivered; E11-S3 remains not
started and E11 stays in progress. This is package and documentation evidence,
not Raspberry Pi, Hottop, microphone, serial-device, or supervised live-roast
evidence. D191/D192 characterisation, independent Pi evidence review,
complete-appliance validation, and separately authorised supervised live-roast
acceptance remain outstanding. #949 remains a separate follow-up for
concurrent-maintenance serialization.

**30 Aug 2026 — #702 (D180) collection-governance addendum:** Following
`c5342b1`, pytest function collection is pinned to `test_*` and the
docs-reader audit enforces that exact shape. The audit also fails closed on
un-attributable module-scope docs reads and collected test classes with
unaudited inherited bases. This is local governance coverage only; hosted
proof, coverage status, final review, and merge remain separate in-progress
evidence.

**30 Aug 2026 — #702 (D180) test-coverage addendum:** Following `7bef8e3`,
the exact-head repair adds direct docs-only gate-result mapping coverage in
both modes and multi-chunk live-output coverage after the closed Git-output
limit is set. These are test-only fail-closed proofs; they do not update the
separate hosted-proof, coverage-status, final-review, or merge state.

**30 Aug 2026 — #702 (D180) exact-head evidence addendum:** The earlier
`3f0bf47` closure addendum is superseded only for later evidence. `998c29c`
hardened the docs CI fast-path governance; `803327d` added hidden-Codecov-
artifact coverage; `3d313ea` added deterministic live Git polling guard
coverage; and `4e7eb35` made the existing live per-call-timeout proof unable
to fall through clock exhaustion. The current exact-head Python suite recorded
**6525 passed, 4 skipped**. That is local gate evidence, not an assertion that
the hosted docs-only/mixed proof runs or Codecov coverage status are current at
this later head; final review and merge remain in progress.

**30 Aug 2026 — #702 (D180) slice-3 exact-head closure addendum (head
`3f0bf4752e30f68875900d8c520d4bbcc166dda7`; supersedes the overlapping
same-day mutation catalogues below):** The ratified M1-M28 table remains
historical evidence and is not renumbered. Later, separate AST-governance
mutations covered a direct imported-class method, a chained imported-class
instance, an assigned/re-aliased imported-class instance, and an invoked
bound-reader alias; each was proven RED before byte-exact restoration and
GREEN after restoration. The later Codecov executable-guard mutation was
likewise proven RED, restored byte-exactly, and GREEN after restoration.

**29 Aug 2026 (second lead audit correction, supersedes the entry directly
below) — #702 (D180) slice 3: the exact, literal ratified section 3.9 M1-M28
table (not a self-reconstructed catalogue) was executed on the same commit
`382b089` (unchanged tree; every mutation was byte-exactly restored via `cp`,
never `git`). Each item below was applied to the real committed file,
proven RED against its guard test with real pytest output, restored, `diff`-
confirmed byte-identical against a fresh pre-mutation snapshot, then
confirmed GREEN again. `ci.yml`/`codeql.yml` mutations restore from
`/tmp/rp702-exact-snapshots/{ci.yml,codeql.yml}`; `ci_change_classifier.py`
mutations from the matching snapshot; the three test-file mutations (M25-M27)
each snapshot their own file first.

| # | Mutation | Guard test | Result |
|---|---|---|---|
| M1 | `classify` runs `python scripts/ci_change_classifier.py` (head copy, not `.ci-gate-base/...`) | `test_ci_gate_result_governance.py::test_every_protected_script_invocation_is_base_trusted` | RED -> restored -> GREEN |
| M2 | A gate job runs `python3 scripts/ci_gate_result.py` (head copy) | same as M1 | RED -> restored -> GREEN |
| M3 | Trusted-base checkout `ref:` widened to `${{ github.sha }}` | same as M1 | RED -> restored -> GREEN |
| M4 | A gate job gains a second, plain (non-`.ci-gate-base`) `actions/checkout` | same as M1 | RED -> restored -> GREEN |
| M5 | classify's base checkout step moved before the head checkout step | same as M1 | RED -> restored -> GREEN |
| M6 | A `*-full-only` worker's `if:` condition deleted | `test_pytest_governance.py::test_full_only_workers_carry_the_exact_literal_condition_and_no_status_function` | RED -> restored -> GREEN |
| M7 | A worker's `if:` inverted to `== 'docs-only'` | same as M6 | RED -> restored -> GREEN |
| M8 | `always() &&` prepended to a full-only worker's `if:` | same as M6 | RED -> restored -> GREEN |
| M9 | A gate job's `needs:` list drops one job with no matching `ci_gate_result.py` argv change | `test_pytest_governance.py::test_gate_needs_equals_the_union_of_its_declared_argv_classes` | RED -> restored -> GREEN |
| M10 | `Checks` job `name:` renamed to `Checks (gate)` | `test_pytest_governance.py::test_checks_is_a_fail_closed_aggregate_of_every_python_gate` | RED -> restored -> GREEN |
| M11 | Trigger-level `paths-ignore: ["docs/**"]` added | `test_pytest_governance.py::test_no_trigger_level_path_filtering_or_continue_on_error` | RED -> restored -> GREEN |
| M12 | `continue-on-error: true` added to a gate step | same as M11 | RED -> restored -> GREEN |
| M13 | `docs-fastpath`'s Codecov upload step deleted | `test_tooling_coverage.py::test_ci_normalizes_coverage_filenames_before_codecov_upload` | RED -> restored -> GREEN |
| M14 | `docs-fastpath`'s `--cov`/`--cov-branch` flags dropped from its pytest command | `test_pytest_governance.py::test_docs_fastpath_job_structure_and_dependency_group` | RED -> restored -> GREEN |
| M15 | `git diff --check` whitespace-validation step deleted from `docs-fastpath` | same as M14 | RED -> restored -> GREEN |
| M16 | Classifier returns `docs-only` for `push`/`schedule` (drop only the `event_name != "pull_request"` sub-condition, SHA checks kept) — non-PR CodeQL "skip" | `test_ci_change_classifier.py::test_non_pr_or_malformed_inputs_are_full_without_git` | RED (1 of 4 params: `push`) -> restored -> GREEN |
| M17 | `contents: read` removed from CodeQL `classify` job's narrowed `permissions:` | `test_codeql_workflow_governance.py::test_classify_job_pins_checkout_by_sha_and_narrows_permissions` | RED -> restored -> GREEN |
| M18 | `timeout=` argument dropped from `_run_git`'s `subprocess.run` call | `test_ci_change_classifier.py::test_run_git_uses_only_the_local_closed_command_shape` | RED -> restored -> GREEN |
| M19 | The `deadline`/`time.monotonic()` pre-flight check removed from `_run_git` | `test_ci_change_classifier.py::test_a_slow_git_call_past_the_per_call_timeout_is_full` / `test_run_git_rejects_a_call_already_past_its_deadline` | RED -> restored -> GREEN |
| M20 | `classify_change` returns `DOCS_ONLY` instead of `FULL` on a caught `subprocess.TimeoutExpired` | `test_ci_change_classifier.py::test_directly_raised_timeout_expired_is_full` | RED -> restored -> GREEN |
| M21 | `_DOCS_PATH_PATTERN` widened to also accept top-level `README.md` | `test_ci_change_classifier.py::test_boundary_crossing_or_unusual_path_is_full` (the `(b"A", b"README.md")` case) | RED -> restored -> GREEN |
| M22 | Rename/copy both-path allowlist check — `all(_is_docs_markdown_path(path) for path in paths)` replaced with destination-only admission (`_is_docs_markdown_path(paths[-1])`) | `test_ci_change_classifier.py::test_boundary_crossing_or_unusual_path_is_full` (the `(b"C100", b"src/old.py", b"docs/new.md")` case — source outside the docs grammar, destination inside it) | RED (exactly that one parametrized case failed: `DOCS_ONLY` instead of correct `FULL`; the sibling `R100` case, whose destination itself fails the grammar, correctly stayed green under the same mutation) -> restored -> GREEN |
| M23 | `metadata[0] in _REGULAR_FILE_MODES` (the object-mode check) dropped from `_is_regular_file` | `test_ci_change_classifier.py::test_symlink_is_full_even_when_its_path_matches_the_docs_grammar` | RED -> restored -> GREEN |
| M24 | The entire `event_name != "pull_request" or not SHA or not SHA` guard clause deleted (distinct from M16: all three conditions, not just the event-name one) | `test_ci_change_classifier.py::test_non_pr_or_malformed_inputs_are_full_without_git` | RED (all 4 of 4 params) -> restored -> GREEN |
| M25 | `@pytest.mark.docs` removed from `test_agent_model_pins.py::test_topology_reference_table_rows_match_the_map` (a genuine `docs/agent-topology.md` reader) | `test_ci_change_classifier.py::test_docs_reading_tests_carry_the_exact_docs_marker_and_nothing_else` | RED -> restored -> GREEN |
| M26 | A new unmarked reader injected into `test_config.py` using `os.path.join("docs", stem + ".md")` + `open(path).read()` | same as M25 | RED (detector correctly caught the hidden non-literal read) -> restored -> GREEN |
| M27 | Module-level `pytestmark = pytest.mark.docs` reintroduced at the top of `test_config.py` | same as M25 (`_module_has_pytestmark_docs` sub-check) | RED -> restored -> GREEN |
| M28 | `scripts/ci_change_classifier.py` deleted entirely | `test_ci_change_classifier.py` (collection-level `ModuleNotFoundError`) + `test_ci_gate_result_governance.py::test_protected_script_files_are_present_at_their_exact_regular_repository_paths`/`test_protected_script_presence_rejects_a_symlink_mutation`/`test_protected_scripts_import_only_the_standard_library` | RED (collection error + 3 governance failures) -> restored -> GREEN |

All 28 restorations were verified byte-identical to their pre-mutation
snapshot via `diff` before re-confirming green, matching this repo's
cp-restore mutation convention (never `git checkout --`/`restore`/`reset`).
The working tree was confirmed clean (`git diff --stat` empty, `git status
--porcelain --ignored` showing only ordinary build/cache artefacts) after
all 28 items.

**Pinned-container `Web (Playwright snapshots)` evidence (new this session):**
`docker pull --platform linux/amd64 ghcr.io/syamaner/roastpilot-agent/
playwright:v1.55.1-noble` succeeded (the exact SHA/tag `ci.yml`'s
`web-snapshots-worker` job resolves via `github.repository`). Ran, inside
that exact container, the workflow's real sequence against the current
worktree mounted at `/workspace` (isolated Docker volumes for
`web/node_modules` and `web/dist` so host-arm64 binaries never leaked into
the linux/amd64 container run): install Python 3.11 (via `ppa:deadsnakes`,
since the base image ships 3.12 and `actions/setup-python`'s mechanism isn't
locally reproducible bit-for-bit) into a fresh venv, `pip install -e .`,
`npm ci`, `npm run build`, `npx playwright test` (no `--update-snapshots`,
no baseline regeneration). Result: **36 of 37 passed**; the one failure
(`dashboard.spec.ts:125` `dashboard-fault`, an off-by-one chart-scale
assertion, `toBeGreaterThanOrEqual(241)` received `240`) was re-run alone
inside the same container and **passed clean** — confirmed as a pre-existing
flake, not a regression: `git diff --stat $(git merge-base origin/main HEAD)
-- web/` is **empty** for this entire branch, so this slice touches zero
files under `web/` and cannot be its cause. All host-generated artefacts
(`web/test-results/`, the two Docker volumes) were removed after the run;
`git status --porcelain --ignored` confirmed clean before and after.

The full local gate suite was re-run after all of the above (no source fix
was needed this session — every mutation restored to the exact prior green
state): `ruff check` clean, `ruff format --check` clean (220 files), `pyright`
strict 0 errors/0 warnings, and a single-process `python -m pytest` with
`OPENROUTER_API_KEY` stripped (no `ROASTPILOT_*` vars were set) — EXIT=0,
6395 tests collected, no failures.

**29 Aug 2026 (lead audit correction) — #702 (D180) slice 3's handback is
corrected: the prior entry below understated verification with a 14-mutation
sample. The corrected, complete local verification on the same commit
`c254d221b20cd5cec91282d17cb1ad34e6635398` (unchanged — no source fix was
needed, only fuller execution): a self-reconstructed 28-item mutation
catalogue (this session had no literal access to the original contract's
verbatim section 3.9 table, disclosed rather than fabricated) — every item
proven red, then byte-exactly restored via `cp` and confirmed `diff`-clean
against a fresh pre-mutation snapshot, then green. `cd web && npx playwright
test` was run for real (not skipped): 12 passed, 25 failed, and every single
failure traced to the identical documented cause ("A snapshot doesn't exist
at .../*-darwin.png" — only Linux CI baselines are committed by project
design; confirmed by inspecting every failure message, none were functional).
A full single-process `python -m pytest` gate with `OPENROUTER_API_KEY` and
the entire `ROASTPILOT_*` namespace stripped (leak-check itself passed
clean, printing no values) ran twice: the first attempt showed one
self-inflicted failure from running the mutation sweep concurrently with
this background gate (the nested `test_rendered_qa_full_suite_gate_runs_
under_the_actual_wrapper` subprocess re-read `ci_change_classifier.py`
mid-mutation — a real process-isolation mistake, not a product defect); the
second, isolated re-run passed clean (EXIT=0, 0 failures, 6395/6395, 99%
coverage). The sole changed non-test Python source file,
`scripts/ci_change_classifier.py`, measured at 100% statement and 100%
branch coverage (126 stmts / 50 branches, 0 missed) via its dedicated test
modules. `git diff --check` was clean; the four structural class-sweep greps
were re-run with exact outputs matching the first pass; `docs/recent-fixes.md`
was read in full and cross-checked — no listed hazard signature matches this
diff; the `pr-preflight` skill's orient/gates/size/self-critique steps were
followed (its independent-review and draft/ready/merge steps are out of
scope by explicit operator instruction: no model input, no push, no PR).

**29 Aug 2026 — #702 (D180) slice 3 implemented and locally gated on branch
`feature/702-docs-only-ci-fast-path-3`, base `fa221a1`. Every exact CI-lane
command from `ci.yml` was run locally against a fresh worktree-local `.venv`
and passed: `quality` (ruff check, ruff format --check, pyright strict,
`check_contract_drift.py`, CLI smoke), `pytest-ordinary` (`-n 4 --dist
worksteal -m "not serial and not stress"`), `pytest-serial` (`-m "serial and
not stress"`, includes the pre-existing `test_rendered_qa_full_suite_gate_
runs_under_the_actual_wrapper` nested-harness test), the three named
`pytest-stress` node IDs, `package` (real wheel build + clean-venv install +
SPA-bundled smoke), the coverage combine/xml/`tooling_coverage.py`
normalize/report pipeline, and `web` (`npm ci`, lint, typecheck, build,
`vitest run --coverage`: 74 files / 1210 tests). A separate, freshly
provisioned `docs-ci`-only venv (no `coffee-roaster-mcp`, no ML/audio stack,
no Playwright, no build tooling) ran the exact `docs-fastpath` pytest
command end to end: 70 of 6395 collected tests selected
(`-m "(docs or docs_ci) and not stress"`), all passing in ~18s, coverage.xml
generated and normalized cleanly by `tooling_coverage.py` — empirically
confirming the Tier-1 minimal dependency group is sufficient. 14 genuine
source mutations (bounded worktime, base-trusted checkout structure, argv/
needs equality, the `docs-ci` group's `coffee-roaster-mcp` exclusion, exact
docs-marker placement — both under- and over-marking, the AST detector's
`docs/` prefix requirement, the unresolved-dynamic-call fail-closed raise,
the frozen `ci_gate_result.py` helper's `_expected_result` logic, and
`_REGULAR_FILE_MODES` widened to admit a symlink) were each applied to the
real committed file (snapshotted first via `cp`, restored the same way,
never via git), proven to fail the intended guard test(s) red, then restored
to green — full detail in the handback. The `Web (Playwright snapshots)`
job's real Docker/Linux run was not executed locally (project convention:
baselines are generated and diffed only inside the pinned CI container, never
on a dev machine — see `web/tests/e2e/README.md`); its job structure is
covered instead by the static YAML governance tests. Two real, in-scope bugs
were found and fixed by this local execution that could not have been caught
by static review alone: a base-trusted-reference prefix check that only
matched when the script sat directly under `.ci-gate-base/` (missed the real
`.ci-gate-base/scripts/` layout), and three monkeypatched test doubles for
`_run_git`/`_is_regular_file` missing the new `deadline` keyword parameter.
`ci.yml` splits `Checks`/`Web (lint + typecheck + unit)`/
`Web (Playwright snapshots)` into tiny always-on gate jobs (one base
checkout + one `ci_gate_result.py` invocation) plus `*-worker` jobs that run
only when `classify.outputs.mode != 'docs-only'`, and adds `docs-fastpath`
(docs-only-only: whitespace/diff validation, the new `docs-ci` dependency
group, the `(docs or docs_ci) and not stress` pytest lane, and a real
Codecov upload). Both `ci_gate_result.py` and `ci_change_classifier.py` now
execute from a trusted base checkout (`.ci-gate-base`, resolved via
`github.event.pull_request.base.sha` on `pull_request` or the default
branch otherwise) rather than the pull request's own copy — base-trusted
execution — with the classify step order fixed at head-checkout,
base-checkout, run. `ci_change_classifier.py` gained a bounded per-call
Git timeout (20s) and a total worktime budget (60s, checked before each
subsequent call so an exceeded budget issues no further Git call); this
hardening is inert on the slice's own PR (which runs the base copy from
`main`) and takes effect starting with the next PR. `codeql.yml` gained a
matching `classify` job (narrowed to `contents: read`, SHA-pinned checkout)
and `analyze` now needs it with the same docs-only skip condition; every
non-`pull_request` trigger (push, schedule, `workflow_dispatch`) is
unaffected because the classifier returns `full` for any non-`pull_request`
event. The five module-level `pytestmark = pytest.mark.docs` markers are
replaced by exact per-function `@pytest.mark.docs` decorators on the ~36
functions that actually read committed `docs/**/*.md` content (an AST
reader-detector extended for non-literal construction — `.joinpath`,
`os.path.join`, f-strings, `str.format`, loop-bound glob aliases, same-module
helper/fixture call graphs, and a named-reason failure on an unresolved
dynamic read receiver); a new `docs_ci` marker covers focused fast-path
tooling/workflow-structure tests that do not read committed Markdown. The
three slice-1/2a inertness governance tests ("no job may consume this yet")
are replaced by equally mechanical consumption guards, not deleted.

**Residual, stated rather than buried (D180 §2.2):** base-trusted execution
removes the classifier/gate-helper *bytes* from pull-request control but
cannot remove the *workflow file itself* from `pull_request`-event control;
containment is the existing D118 privileged-review-override path plus these
`main`-side governance tests.

**Explicitly NOT claimed by this entry (hosted-CI only, per the D180
contract's proof protocol — this delegation committed both the implementation
and provisional plan branches locally but did not push or open a PR, per
explicit operator instruction):** every gate above ran locally, not on a
GitHub Actions runner, so the live CodeQL docs-only skip, the `main`-push
full-coverage Codecov upload, the disposable docs-only/mixed proof-PR pair,
the GHCR-container `Web (Playwright snapshots)` run, and the D118
dispatch/merge lifecycle are all still unobserved. `#702` stays open pending
that hosted evidence. PR #864 (superseded slice-2 branch) is untouched by
this delegation.

**Operating notes:** (1) if `classify` fails, is cancelled, or times out, the
gates fail closed (`MODE` empty) — re-run the workflow run. (2) a pull
request whose base commit predates `fa221a1` has no
`scripts/ci_gate_result.py` at that commit, so a gate step exits non-zero
(helper absent) until the branch is updated onto current `main`; strict-mode
branch protection already requires this before merge.

**27 Aug 2026 — #710 (RP-C) slice 3 implementation complete (`Refs #710`,
decision-level acceptance half 2 pending): the deterministic joint-window
drop planner (`post_fc_control.plan_joint_window`,
`post_fc_control.JointWindowInputs` / `JointWindowPlan`,
`models.JointWindowStatus`) is now surfaced to the advisor. Six new
`advisor.AdvisorContext.joint_window_*` fields are built by
`controller.RoastController._build_advisor_context` on every advisory tick,
atomically populated together or left atomically `None` together (never
partial), sourced from the SAME `PhaseControlLimits` instance and the SAME
`drop_dev_margin_percent` the safety gate and the rest of the advisor
context already use — no second derivation, no new drop authority, no new
`DropReason`, and no drop path (ceiling guard, the D84 dev-target anchor, or
the advisor's own `should_drop` branch) reads the new fields back. The whole
group stays `None` by default: `config.JointWindowPlanner.enabled=False`
default-off, and D177's existing cross-field invariant (planner enabled
requires `post_first_crack_control.ceiling_guard_drop_enabled=True`)
unchanged. A new selectable-only control-teaching version,
`advisor._C12_JOINT_WINDOW_SECTION` (spliced onto `c11` as `c12`), teaches
the D176-ratified temperature-first policy — continue toward the effective
target and accept a development-ratio overrun when materially
temperature-short, bounded by the controller-owned deterministic ceiling
guard — and never restores the superseded "drop temperature-short" framing.
`c3` remains the live default; `c12` is selectable only for an operator-run
A/B. The SPA hand-mirror
(`web/src/pages/config/configSchema.ts`) adds the matching `c12` option,
twelve entries total, the first eleven byte-unchanged.

Evidence posture (D176, decision-level only — no RP-D physical-outcome
improvement is claimed, and none is reserved by this entry; that claim stays
reserved for #707 supervised hardware validation or a validated #580
simulator): half 1 of the D176 acceptance ("the deterministic planner
reports `TEMP_SHORT` before the DTR window closes" on the recorded
temp-short fixtures) is already satisfied and recorded, sanitized, in the
issue's own comment thread — nothing further is restated here. Half 2 (the
isolated c11-versus-c12 `should_drop`-withholding comparison, run by the
lead with an operator-local, uncommitted harness against private recorded
evidence per the issue's protocol) is **PENDING** as of this commit — this
implementation slice ships no comparison harness (`scripts/joint_window_validate.py`
remains the half-1 validator only, unchanged) and performs no private-evidence
work. Per the fail-closed default, this PR links `Refs #710`, not `Closes`,
until half 2 records a recorded PASS.

**26 Aug 2026 — #811 closed: administrative closure of the Codex-led-delivery
pilot, not pilot sample 12 — this PR adds no product behaviour, capture
parser, workflow, dependency, test fixture, production artifact, or plan
decision. An independent product audit against the implementation tree found
AC1–AC11 met in committed code. AC12's 10–15-sample paired-reporting
requirement is also met because the pilot completed eleven samples in the
window. The audit returned verdict CLOSE.
Separately, the requested provider-efficiency comparability assessment remains
unsupported because whole-delivery-tree Codex, parent-interactive, and
hosted-review usage capture is incomplete; `whole_tree_verified` (a per-record
field in `capture_usage_models.py`) is false at aggregate pilot scope, so no
whole-delivery-tree verification holds pilot-wide. No efficiency
comparison is drawn and no routing, price, quota, or model-allocation policy
change is proposed or made here. No new plan D-number is taken by this
closeout. No hardware operation and no production artifact publication
occurred. The pilot completed eleven samples, within the required 10–15
band: (1) #794/PR #839, (2) #788/PR #840, (3) #778/PR #841, (4) #754/PR #842,
(5) #783 slice 1/PR #843, (6) #783 slice 2/PR #844, (7) #783 slice 3/PR #845,
(8) #789/PR #846, (9) #773/PR #847, (10) #742/PR #851, (11) #726 item 3/PR
#852. Capture-infrastructure PRs #814, #819, #821, #827, #837, #838, #848,
and #849 were excluded from the sample count as infrastructure work, not a
pilot sample (the same D173 rule applies to capture-infrastructure work under
#811). PR #850 is an
unrelated deterministic-test repair, neither capture infrastructure nor a
pilot sample.**

**24 Aug 2026 — #773 closed: the "Per-worktree gate environment" recipe in
`docs/agent-team-worktrees.md` now fails closed on all three findings it
shipped with (PR #772 / #738 / #733). A pre-creation absence guard (lexists-
aware, catches a dangling `.venv` symlink) blocks `python3.11 -m venv .venv`
from silently reusing a contaminated venv, with a guarded rebuild remedy that
refuses `--clear` and `rm -rf .venv/` through a possibly-borrowed symlink; all
three containment/provenance probes now exit non-zero on `False` via an
explicit `SystemExit` (never a bare `assert`, which `PYTHONOPTIMIZE` strips);
and the pytest gate strips the whole `ROASTPILOT_*` namespace, not just
`OPENROUTER_API_KEY`, with a same-prefix post-strip verification line that
fails closed on any residual and never prints a value. New executable module
`tests/test_worktree_gate_recipe.py` extracts and runs the recipe's own bytes
under a closed grammar (34 collected hardware-free cases), including a
whole-block `set -e` fail-fast proof and case-insensitive `ROASTPILOT_`
strip/verification coverage. The Class C sibling —
`VALIDATION_ROLE_COMMANDS` in
`.agents/skills/capture-agent-usage/scripts/capture_usage_models.py`, which
carries no environment-stripping prefix at all — is a genuine sibling of the
same finding class and is explicitly OUT OF SCOPE here; it is recorded under
the existing #811 / D166-D168 line, not a new issue. #811 now closes the
validation gate's pyright toolchain over the same root-bound environment:
the exact dev-only `pyright[nodejs]` and `nodejs-wheel-binaries` pins are a
coupled bump that resolves Node through venv-contained `nodejs_wheel`, without
host PATH widening or a runtime download; validation roots are reprovisioned
after either pin moves.**

<!-- historical-evidence: begin -->
**[HISTORICAL — SUPERSEDED 6 Sep 2026 by the D-ToS-1 entry at the top of this file.]**
**17 Aug 2026 — #735 story-closing implementation complete: `claude-code-review.yml` enables `track_progress`
only for `opened`/`synchronize`/`ready_for_review`/`reopened` and disables it
(fail-closed) for `edited` and any other action, because the action does not
support progress-comment tracking there; `edited` stays in the trigger list
and the review itself still runs unskipped. This removes the prior
mark-ready/reopen draft-cycle workaround for metadata edits.**
<!-- historical-evidence: end -->
The trigger remains configured, but under D-ToS-1 its headless job skips while
`CLAUDE_HEADLESS_ENABLED` is unset; the retained `track_progress` implementation
above is not undone.

**11 Aug 2026 — #781 closed by slice 2: D156/D157 wire the flag-gated post-FC fan destination ceiling and a one-way RUN-scoped release latch: once released it stays released for the rest of the run, surviving every transition including an operator resume, and is cleared only by `start_run`. The load-bearing case is a resume back to pre-first-crack reaching DEVELOPMENT again on a second first-crack edge; the direct recovery-to-DEVELOPMENT resume is separately inert because the floor is unknown there. In practice enforcement also requires the post-FC control loop: with the loop inert, the unknown heat floor releases a climbing bean immediately.**

> **STATUS UPDATE — 12 Aug 2026 (the #787 sweep RAN, and it inverted the issue's premise;
> two wrong claims in this file corrected — one mis-citation, one factual). Read before the
> block below.**
>
> **Both members #787 named are LATENT. An unnamed sibling is LIVE.** Measured against a
> read-only copy of the operator's store, by running the defective and the corrected
> expression over every run and diffing the outputs — not by arguing reachability.
>
> - **`store.py:1832` (`dev_pct … ORDER BY t.tick DESC`) produces the same value as
>   `ORDER BY t.id DESC` on EVERY run.** All five restart-affected runs carry **0 rows with
>   a non-null `development_percent`** (they are faulted/aborted bring-up runs that never
>   reached development), so the subquery returns NULL under either ordering. The claim
>   carried in #785, in #787, and in the 11 Aug overnight block below — that history "shows a stale
>   development percentage" — is **false as a present-tense statement about this store** (it
>   shows nothing), and **overstated even as a mechanism**: a tick reset makes the ordering
>   non-chronological, which returns a pre-restart row only when a pre-restart non-null row
>   still outranks every post-restart one. A long enough resumed epoch overtakes it and
>   returns the right row by coincidence. "Not chronological, possibly stale" is the true
>   mechanism; "shows a pre-restart DTR" is not.
> - **`store.py:2298` (reference-roast curve) is latent too:** 0 of the 15 rated runs has a
>   tick reset, and that read requires a rated run.
> - **The live sibling: a lookup keyed on `tick` where an exact foreign key already exists.**
>   `tick` is not unique within a run, and the dominant cause is **not** restarts — the
>   controller writes several `safety_evaluations` rows per tick (28 runs, including both
>   RP-B arms and all three `agent-store` corpus entries). `advisor_decisions.safety_evaluation_id`
>   is an FK to `safety_evaluations(id)`, populated **368 of 368**. The history counts and the
>   SPA trace tables both discarded it and guessed by tick, last-wins.
>   **All figures below are PRE-#809 measurements.** **The store half is now FIXED** — PR #809
>   (`7df0f4d`) landed slice 1, which re-keys the history counts onto
>   `a.safety_evaluation_id` and moves both named tick orderings onto insertion `id`. **The
>   SPA half is now FIXED by #787 slice 2**, which carries the row ids on the wire and
>   re-keys the detail projections onto `safety_evaluation_id`.
>   Measured before that fix: **27 of 368** advisor rows misjoined across **17 runs**; on
>   **10** rows across **3 rated roasts** the verdict differed, every one an `allow` reported
>   as a `reject`, so history **over-reported rejections**. Before slice 2, on the SPA,
>   **438 of 806** (54%) decision-trace rows across **20 runs** were attached to an advisor
>   recommendation that did not produce them.
>   The FE could not do better before slice 2: `TimelineSafetyEvaluation` carried no `id` on
>   the wire and the TS type dropped `safety_evaluation_id`, while the model contract
>   documented the field as the FE join key. Both keys are now present and used.
>
> **The lesson, and it is the one to carry: measure the DEFECT, not its precondition.**
> Reachability for the five restart-affected runs was established carefully and then restated
> as the defect firing. One query settles latent-vs-live, and it changes what the work is
> worth. Sweeping the *class* rather than the issue's *named mechanism* is what surfaced the
> live member.
>
> **⚠ TWO CLAIMS IN THIS FILE WERE WRONG AND ARE CORRECTED IN PLACE — one a mis-citation,
> one a factual error.** The first marker fixes a citation that pointed at the wrong symbol;
> the second fixes the tick-ordering mechanism and its stated consequence, and carries no
> citation at all. Both carry an
> inline correction marker at the claim itself, opening with a bracket, the word Corrected,
> and this block's date; find both with
> `rg -n '^>\s*\[Corrected 12 Aug 2026' docs/state/registry.md` rather than by line number
> (the anchor matters: an unanchored pattern also matches this sentence and the command
> itself, which is how the first two attempts at this line failed) — an
> earlier draft of THIS paragraph cited them as "lines 158 and 264", which inserting this
> block promptly falsified, in the very sentence warning about citation drift.
> The first is the sharper one: the paragraph warning "quote the authoritative line; do not
> summarise it" **contained a drifted citation of its own** — it cited `config.py:1195-1197`
> as "c11's prose", which at `634ebf4` is the middle of an `AmbientFanDoctrine` docstring
> about lever quantisation. The cite was
> plausibly right when written on 11 Aug and drifted in **#800** (`a8b9cc1`) alone — verified,
> not assumed: at `eed04fd`, which already contains #797, `config.py:1195-1197` still reads
> "…subordinate to the fan-brake rule — when heat is at its floor and the bean…", and only
> `a8b9cc1` moves that text away.
> **Prefer a symbol to a line number for anything durable:** c11's prose is
> **`_C11_AMBIENT_FAN_SECTION` in `advisor.py`** — that is the symbol whose literal CONTAINS
> the fan-brake carve-out ("the only brake left once heat is already at its floor");
> `_CONTROL_TEACHING_PROMPTS["c11"]` merely splices that section into c10, so citing the
> assignment lands a reader on plumbing rather than prose. The config-side mirror is the
> **`step_max_pp` field docstring** in `config.py` (". . . when heat is at its floor and the
> bean is still climbing, fan is the only brake left"), NOT the `AmbientFanDoctrine` class
> docstring, which does not carry the floor language at all. Note what this means about the
> original cite: `config.py:1195-1197` was pointing at roughly the right REGION — the
> `step_max_pp` docstring — and mislabelling it as "c11's prose" when it is the config-side
> mirror of it. Both symbols are greppable and survive line drift; verify with
> `rg -n '_C11_AMBIENT_FAN_SECTION|step_max_pp' src/roastpilot_agent/advisor.py src/roastpilot_agent/config.py`.
> A line number in this file is a claim with a short half-life, because this file is read at
> the start of every task and its cites are followed rather than re-derived.
>
> **STATUS UPDATE — 11 Aug 2026, evening (#781 CLOSED via PR #800; #787 reopened as a
> sweep with #785 folded in; D157 amended twice). Read before the block below.**
>
> **#781 is closed by PR #800** (`a8b9cc1`), which carries two operator-ratified changes on
> top of the slice-2 wiring.
>
> **1. The fan-ceiling release latch is RUN-scoped, not per-DEVELOPMENT-dwell.** The clear
> moved out of `transition_to` into `start_run`; the three siblings
> (`_post_fc_fan_ceiling_engaged_once` and the two once-per-dwell log flags) stay per-dwell.
> The per-dwell form had been justified on symmetry with the fields cleared in the same
> `transition_to` cluster, which is a code-symmetry argument that undersold the safety axis.
>
> **⚠ The load-bearing edge is NOT the obvious one, and this matters more than the change
> itself.** A DIRECT `operator_recovery_required -> development` resume cannot re-narrow the
> ceiling under *either* scope: `transition_to` clears `_post_fc_engaged` unconditionally,
> only the true first-crack edge sets it, the post-FC loop is gated on that flag, so
> `_last_post_fc_output` stays `None` and the predicate is declined by its floor-unknown
> carve-out before it ever reads the latch.
>
> **⚠ "Run-scoped" means within one PROCESS, not across a restart.** The latch is in-memory
> only: `RoastController.__init__` sets it `False` and the restart-recovery path does not
> restore it, so a roast that had earned release, then restarted, resumes UNLATCHED and a
> later second first-crack edge can narrow the ceiling again. That is accepted and unchanged
> (a restart with a possibly-active run enters `operator_recovery_required` and never
> auto-resumes heat or fan), and the source comment at the field says so, but the exception
> belongs here too rather than only in the code. The path that earns the change is one edge
> further out: `operator_recovery_required` lists `ROASTING_PRE_FIRST_CRACK` among its legal
> targets and `api.py::_parse_resume_target` accepts it, and the true-FC-edge gate is keyed on
> the EDGE rather than on whether first crack has already happened this run. So a resume back
> to pre-first-crack followed by a second detection re-engages the loop and reaches a dwell
> with a KNOWN floor (measured: `effective_floor_percent` 25), where the ceiling genuinely
> binds. **An analysis during the PR checked only the direct edge, concluded the change was
> behaviourally inert, and nearly had the field reverted.** A pre-open `safety-reviewer` pass
> then enumerated the graph: of 31 within-run paths back to DEVELOPMENT that avoid
> `start_run`, **20 can reach a known floor and every one ends on a second first-crack edge**,
> across five families (direct, via preheating, via faulted, via cooling, via
> cooling->complete->idle). Do not re-derive this from the direct-resume edge.
>
> **2. A ceiling equal to the lever maximum is not an engagement.** `post_fc_fan_ceiling_percent`
> legally accepts 100, at which the fan box is not narrowed at all, yet the controller logged an
> engagement and set `engaged_once`, which then licensed a false release record. Fixed in the
> shared predicate (`post_fc_fan_ceiling_engaged` now requires the ceiling BELOW
> `_LEVER_MAX_PERCENT`) rather than as another conjunct at the consuming site: this was the
> **fifth** member of that false-telemetry class and the previous four were each fixed at their
> own consumer, which is why a fifth kept appearing. A 9,600-combination sweep confirmed the
> resolved fan box is unchanged. **Still an open operator call:** whether config should simply
> REJECT 100, the delete-the-surface option. Nothing is blocked on it.
>
> **The recurring failure of this session, worth reading before the next sweep.** The same
> stale `per-dwell` claim was fixed six times at increasing radius: the three sites the diff
> touched, then three more docstrings in `src/` (found by sweeping the concept, after a review
> named only three), then this very file (found by Codex, because the sweep had been scoped to
> `src/` and never touched `docs/`). Each round fixed what was in front of it and left the
> siblings one directory out. **Sweep by widening the radius, not by fixing the list you were
> handed.** Three separate checks also ran, produced confident output, and verified nothing: a
> test count reconstructed from progress dots (the missing pytest summary line is `-qq`,
> because `pyproject` already sets `-q`, not buffering); a probe that measured an inert loop
> because the baseline test config ships `post_first_crack_control.enabled=False`; and a
> reviewer finding read from that reviewer's own uncommitted mutation. Check what you are
> actually reading, against `git show HEAD:` and against the exit code.
>
> **#787 is REOPENED as the resettable-clock sweep and #785 is CLOSED into it.** #787's narrow
> ratified behaviour (refuse to export a non-monotonic telemetry clock) shipped in `21c9f90`;
> what stays open is the sweep its own body always named. Known members: `store.py:1832` (the
> history `dev_pct` subquery, #785's own site) and **`store.py:2298`** (the reference-roast
> curve read), which #785 did not name. `scripts/store_to_fixture.py:366/:463/:625` are
> GUARDED rather than open, because `21c9f90`'s refusal raises before them; they become live
> again if that guard is ever relaxed to stitching or truncation. `scripts/rpd_corpus_score.py`
> is immune. **#783 and #788 stay standalone** (different classes, different fix sites; folding
> them was tried overnight and reverted).
>
> **Plan repo:** D157 amended for the run scope (`d9b0d28`), then path-corrected (`5863f95`)
> to name the load-bearing edge, both as addenda rather than rewrites so the supersession stays
> traceable.

> **STATUS UPDATE — 11 Aug 2026 (the #792 data refresh is DONE; three control decisions
> ratified; #749 is CUT).** Read before the overnight block below.
>
> **The post-#779 regeneration ran** (operator-authorised). All three `agent-store` corpus
> entries were re-exported on the corrected onset anchors, and
> `docs/advisor/store-roast-corpus-manifest.json` plus
> `docs/advisor/postfc-validation-2026-06-28.md` now carry the corrected figures.
> **Directions were derived per roast, never assumed, and they genuinely differ in sign:**
> `3fbfd888` 10.8 → **11.5** (+0.7), `d251013e` 11.1 → **12.9** (+1.8),
> `5a32334c` 12.7 → **12.6** (−0.1). The lone downward move is structural: that roast's
> first crack is operator-marked, #784 leaves the FC mark alone, so only the denominator
> moved. Cross-checked from first principles against the store's own event timestamps
> (DTR via onset: `3fbfd888` 11.57 %, `5a32334c` 12.60 %, `d251013e` 13.01 % — labelled
> because that is NOT the order the corrections are listed in above; the exporter reproduces
> each to ~0.1 pp).
>
> **The validation report's central conclusion SURVIVES** — Colombia Washed roasts still
> under-develop against the 17–18 % per-origin prior, now at 12.6 / 12.9 %. Two statements
> did not: `d251013e` **has since been rated 3/5**, so the corpus carries two labelled
> bake-off entries rather than one and that action item is discharged; and first-crack
> temperatures re-resolved (188→187, 185→183, and `5a32334c` gained 186 °C where the
> manifest carried null).
>
> **⚠ PROVENANCE the regeneration surfaced — bigger than the outlier it started as.** The
> frozen `development_percent` is **version-stamped at #337** (closed 23 Jun 2026), so the
> corpus holds **two definitions of DTR**: 9 runs before that boundary, 41 on or after.
> `3fbfd888` (21 Jun) is PRE-#337, so its frozen 10.84 faithfully records the receive-time
> anchor then in force — a version artefact, not a defect. `5a32334c` (27 Jun) agrees to
> 0.02 pp. **Only `d251013e` is genuinely anomalous** (post-#337, MCP-sourced, frozen 14.09
> EXCEEDING the onset-derived 13.01 by 1.08 pp — the wrong direction for any anchoring
> explanation), and that narrow question is what #792 now owns.
>
> **The consequence to record:** `rpd_corpus_score` reads that field directly, so June-versus-
> August DTRs are **not like-for-like** *inside the store corpus*. Exposure measured: of the
> **15 rated runs** (the shipped RP-D corpus), exactly **one** is pre-#337 — `3fbfd888`.
> **The RP-D result stands**, on the arithmetic rather than on a clamp: that roast's 203 °C
> drop misses the 195 °C target by 8 °C, which exceeds the ±3 °C tolerance on its own, so it
> is **not a HIT under either DTR definition**; its scalar does move, 0.063 → 0.155, shifting
> the 15-run mean by about 0.006.
>
> **Two claims made here earlier were wrong, and are WITHDRAWN rather than restated
> (round 4 on #795).** (1) That the scalar was "unaffected because `max(0.0, raw)` clamps
> before DTR can matter" — it never clamps; `raw` is **positive** at +0.063, because the 8 °C
> miss consumes 0.937 of a ≤1.0 budget rather than exhausting it. (2) That "the per-origin DTR
> priors were derived across the boundary", with the priors named as the thing to re-check —
> they are **not store-derived at all**. `scripts/alog_classify.py` computes them from Artisan
> event marks and contains no reference to `telemetry_snapshots.development_percent`, so #337
> cannot contaminate them and re-checking them on that basis would be a **false calibration
> task**. Both were caught by Codex, verified independently, and are recorded here so neither
> is reinstated from the older text above.
>
> **The D129 RP-B eval set was NOT regenerated, deliberately.** Its consumer #749 is cut
> (below), and the name-to-run-id mapping is a gitignored operator-held file absent from
> this machine. Inventing the mapping would have silently calibrated against the wrong
> roasts — a worse outcome than not regenerating.
>
> **#749 IS CUT (operator spend decision, 11 Aug), and #740 goes with it.** Its purpose
> was to inform an RP-B verdict hardware already delivered on 10 Aug. Do not start it and
> do not write a contract for it. **#708 (recovery v2: runway-aware trigger + bounded
> fast-raise) and #710 (deterministic joint-window drop planner) also stay unkicked** — they
> are #707's children as defined further down this file, and their scope is unchanged. What
> is new and NOT either of them is a curve-driven RoR-setpoint design, raised on 11 Aug and
> deliberately NOT started, on the #567 precedent
> (built across three slices, then parked on a negative bake-off). Offline support is
> directional only — 4-star median required-RoR 4.9 vs 3-star 6.5, overlapping ranges,
> n=16. Raise the design question BEFORE any contract, not after.
>
> **Three ratifications recorded.** **#781** — the post-FC fan **destination** ceiling
> (value 70 = physical level 7, flag-gated default OFF), superseding the 6 Aug prompt-only
> ratification; recorded as **D156** in the plan repo. The filed menu's slew clamp was
> rejected because it bounds the step, not the destination, which is exactly what c11
> already did. **#787** — option 1, refuse to export a non-monotonic telemetry clock.
> **#793** filed for the ratified split-out: post-FC heat authority is silently inherited
> from the pre-FC trim and nothing says so.
>
> **A correction worth keeping.** #781's carve-out was briefed as "heat at or below its
> post-FC base ceiling"; both authoritative sources (c11's prose at `config.py:1195-1197`
> and the issue) say **heat at its floor**.
> [Corrected 12 Aug 2026: that `config.py:1195-1197` cite is WRONG at `634ebf4` — those
> lines are an `AmbientFanDoctrine` docstring about lever quantisation. c11's prose is
> `_C11_AMBIENT_FAN_SECTION` in `advisor.py` (the symbol whose literal contains the
> carve-out, not `_CONTROL_TEACHING_PROMPTS["c11"]`, which only splices it into c10); the
> config-side mirror is the **`step_max_pp` field docstring** in `config.py`, not the
> `AmbientFanDoctrine` class docstring. The old cite was pointing at roughly the right
> region and mislabelling it. The **substance below is unaffected** — "heat at its floor"
> is still what both sources say. See the 12 Aug block at the top: cite durable text by
> symbol, not line.] The paraphrase drifted and was caught by the
> contract pass, not by a gate. Three of today's defects were the same shape — a durable
> text written correctly once, then re-stated slightly wrong downstream (this, the
> follow-up count below, and #758's body describing as open a half that had already
> shipped in `6bd4944`). **Quote the authoritative line; do not summarise it.**

> **STATUS UPDATE — 11 Aug 2026 (overnight: the fixture-anchor defect is CLOSED,
> the non-finite family is finished, and seven follow-ups are filed). Read with the
> 10 Aug evening block below.**
>
> **#779 CLOSED via PR #784.** `store_to_fixture` anchored both marks on
> `roast_events` rows, which the agent stamps at the first-crack/T0 **confirmation**
> while the controller honours the MCP's backdated **onset** (#337). Measured on the
> fixture's own clock (the controller tick clock the exporter reads, not the wall
> clock): **22.20 s** at first crack, **10.86 s** at T0. The two errors partly offset,
> netting **3.07 pp low** — enough to turn a roast that **HIT** its 16 % DTR target
> into one reading 3 pp under-developed. `charge_seconds` now resolves from
> `roast_runs.t0_detected_at_utc` and `first_crack_seconds` from
> `raw_state_json.first_crack_status.detected_at_utc`, each mapped onto the
> run-relative clock by the nearest telemetry row (rows carry both clocks, so the
> mapping self-calibrates). **Validated on the real store: 13.2 → 16.3 %** against a
> frozen 16.2693 (residual 0.031 pp), first crack 179.0 → 177.0 °C, drop unchanged.
> **This was a hard dependency of #749**, whose baseline arm is c10, the
> DTR-*trusting* prompt — building that harness first would have calibrated it
> against bad fixtures.
>
> **⚠ OPERATOR ACTION, GATES #749: regenerate the store-sourced fixtures**, including
> the D129 RP-B eval set, before #749 runs. The before → after table on #784 makes the
> regeneration self-checking.
>
> **The regeneration is NOT purely local.** No store-sourced *fixture* is tracked in
> git, but two **committed derivatives** carry `store_to_fixture` output computed with
> the old confirmation anchors, so correcting only the local fixtures would leave the
> repository-visible numbers wrong:
> `docs/advisor/store-roast-corpus-manifest.json` (three `agent-store` entries, DTR
> 10.8 / 12.7 / 11.1 %) and
> `docs/advisor/postfc-validation-2026-06-28.md`, which repeats those values **and
> draws control-loop conclusions from them**. Either regenerate both alongside the
> fixtures, or explicitly correct and freeze them as historical. Tracked as **#792**.
>
> **Do NOT assume a correction direction for these entries.** DTR is
> `(drop − fc) / (drop − t0)`: moving first crack earlier raises the numerator while
> moving T0 earlier raises the denominator, so the sign depends on which backdate
> dominates **on that roast**. The only measured figure here is `eaafde88`
> (+3.07 pp, FC delay 22.20 s against T0 10.86 s) and it is **not** one of these
> entries; the manifest carries no run ids and the fixtures are untracked, so the
> per-entry delays cannot be derived from committed data. Derive each direction from
> its own store data at regeneration time. The one structural asymmetry worth knowing
> is that the middle entry is `fc_source: "operator"`, and #784 honours an operator
> first-crack override by leaving its FC mark untouched — so if its T0 anchor applies,
> only the denominator moves and its archived 12.7 % can only fall, never rise. Feeding
> #792 an assumed direction would give the "do the conclusions change?" decision an
> unsupported premise.
>
> **#757 CLOSED via PR #790** (`30f665c`) — the read/serialisation sibling of the #756
> non-finite family. The SSE half is the real defect: a bare `NaN` token made the
> SPA's `parseData` return `{}` and discard the **entire frame** every affected tick.
> **The REST half's premise is corrected, not implemented:** the claimed 500 on
> `GET /api/roasts/{run_id}` does not reproduce (28 API routes, 0 untyped), and the
> `null` comes from FastAPI's `dump_json` fast path rather than from pydantic —
> `model_dump(mode="json")` keeps a raw `inf`. The first cut set
> `default_response_class=FiniteJSONResponse`, which **disabled that fast path on 26
> of 28 routes** at ~5.2–5.5× serialisation cost on the same event loop as the 1 Hz
> controller tick; caught by the pre-open `safety-reviewer` pass and removed.
>
> **Seven follow-ups were filed overnight** (#783, #785, #786, #787, #788, #789, #792). Six
> had reachability established against the real store rather than argued.
>
> **This block deliberately no longer carries an open/closed COUNT.** Three separate counts
> here drifted within a single day, each one going stale the moment an issue was reopened,
> and the third drift was introduced by the commit that fixed the second. A hand-maintained
> tally beside a live board is a defect generator; **the board is the source of truth — run
> `gh issue list --state open --limit 200` rather than trusting a number in this file** — the
> bare command defaults to **30** and there are currently 43 open, so it would silently hide
> the oldest 13 and reproduce, in the replacement, exactly the undercount it replaced. What
> follows is the standing
> context per issue, which does not rot the way a count does.
>
> **#787** (**an agent restart resets tick AND `elapsed_seconds` together** —
> the same five runs — so exported fixture row times are non-monotonic for them,
> independent of the anchor fix). Its precondition is now settled from the store: none of
> the five is in the corpus manifest, none carries an operator rating, all are
> `faulted`/`aborted`, and all five have `ambient_captured = 0`, so none can be in the
> D129 ambient eval set either. **Operator ratified option 1 (refuse to export, fail
> closed) on 11 Aug.** **#789** (non-finite required telemetry temperatures now serialise
> `null` while TS declares them non-null). **#792**, whose scope has MOVED: the
> regeneration it was filed for is done (11 Aug, see the block above), and what remains is the
> single unexplained `d251013e` frozen-DTR discrepancy — frozen 14.09 against an onset-derived
> 13.01, post-#337 and MCP-sourced, in a direction no anchoring story explains.
>
> **Only #786** (shared UTC-parse / nearest-row tie-break) is closed, won't-fix.
>
> **CORRECTION (11 Aug — #783, #785 and #788 were all REOPENED).** All three had been folded
> into #787, and all three folds were wrong for the same reason: **#787 was ratified as one
> narrow behaviour — *refuse to export a fixture with a non-monotonic telemetry clock* — not
> as a class sweep.** The test that matters is not "is this an instance of the class" but
> "**does #787's ratified FIX reach this site**", and for these three it does not:
>
> - **#783** is the onset-vs-confirmation **anchor** class (#779's siblings), and
>   `scripts/plant_model_arx_study.py:382` still reads the `first_crack` **event row**
>   rather than the backdated onset; `docs/recent-fixes.md:779-781` names that site and the
>   history FC display as outstanding.
> - **#788** is exporter cross-check hygiene (string-based onset dedup, fallback warning,
>   degenerate mark sets escaping the cross-check) — a clock refusal never reaches it.
> - **#785** *is* genuinely a resettable-clock defect, and it still is not covered:
>   `store.py:1830-1832` selects `dev_pct` with `ORDER BY t.tick DESC`, so a restart that
>   resets `tick` makes history show a **pre-restart** DTR. Class membership was never the
>   point; the export path and a history read are different code.
>   [Corrected 12 Aug 2026, on TWO counts. (1) The mechanism above is stated too strongly.
>   A tick reset does not by itself make `ORDER BY t.tick DESC` select a pre-restart row; it
>   makes tick ordering **non-chronological**, which selects a pre-restart row only when some
>   pre-restart non-null row still has a higher tick than every post-restart non-null row. A
>   resumed epoch long enough for its ticks to overtake the pre-restart maximum returns the
>   correct row — by coincidence, not by design. So the defect is "the ordering is not
>   chronological and may be stale", not "history shows a pre-restart DTR". (2) The
>   present-tense consequence is false regardless: measured over every run in the operator's
>   store, `ORDER BY t.tick DESC` and `ORDER BY t.id DESC` return the SAME value everywhere,
>   because all five restart-affected runs have 0 rows with a non-null
>   `development_percent` — none reached development. History shows no stale DTR; it shows
>   nothing. The fix is still correct and is being made, but it hardens a LATENT trap. See
>   the 12 Aug block at the top.]
>
> **CLOSEOUT (23 Aug 2026 — #783):** The final reference-context consumer now
> adopts a proven MCP onset elapsed/temperature pair atomically, otherwise
> retaining the first-development pair; the standalone onset-anchor class is closed.
>
> **Two lessons, and the second is the sharper one.** First: consolidating by surface
> similarity rather than by defect class silently discards work, and it reads as tidy while
> doing it. Second: **#785 was reopened a full round AFTER #783 and #788, because the same
> commit that corrected those two explicitly asserted this one was fine.** A fix applied to
> the instances you noticed, while restating confidence about the one you did not re-derive,
> is not a class sweep — it is the same defect wearing the fix as cover.
>
> **The aggregate is the lesson, not any one of them** — but the lesson INVERTED over the
> course of 11 Aug and the inversion is the useful part. Seven filings against two closed
> stories took the board from 38 to 43 overnight (38 + 7 filed − 2 stories closed = 43),
> which read as over-filing, and four were promptly retracted. **Three of those four
> retractions were then reversed the same day**, leaving exactly one (#786) that was
> genuinely surplus. So the overnight session's real error was much smaller than the
> next morning's correction claimed, and **the correction itself did more damage than the
> over-filing did** — it closed three live defects. Filing is still not free, and one issue
> owning a class still beats N issues that are its instances — **but only when the issues
> really are instances of that class, and only when the owning issue's ratified scope
> actually reaches them.** Retracting is not free either, and it fails silently.
>
> **`scripts/rpd_corpus_score.py` is immune to the clock-reset class** — it reads
> `ORDER BY id ASC`. The shipped RP-D corpus result (15 scored / 3 HITs) stands.
>
> **Process note worth keeping.** Three separate findings across #784 — the tick
> ordering, the restart clock, and the operator-override gate — were **one mistake in
> three shapes**: checking that a thing *existed* when what mattered was whether its
> *precondition or provenance* held. The #790 finding was the inverse: a guard
> ratified as free defence-in-depth was actively disabling the mechanism that made
> the code correct. Both are recorded as classes to sweep rather than sites to patch.
>
> **STATUS UPDATE — 10 Aug 2026, EVENING (the RP-B hardware arm RAN; read before
> the merge-status block below).** The paired single-variable c10-vs-c11 hardware
> arm that #709 was waiting for is DONE, on Guatemala Conebosque (Washed),
> target 195 °C / 16 %, back to back, identical config apart from the prompt.
> **Result: c11 binds as written, and as written it does not fix the problem.**
> Baseline `eaafde88` (c10): first crack 179, drop **183**, DTR **16.27 %**, weight
> loss 10.4 %. Treatment `0dcb58ec` (c11): first crack 184, drop **188**, DTR
> **16.44 %**, weight loss 12.3 %. **Both arms gained exactly +4 °C across
> development**, so the treatment's 5 °C better drop is inherited from its higher
> first-crack temperature. c11 is a POST-first-crack doctrine, so it cannot have caused
> a pre-crack offset; but the treatment was always SECOND in a fixed-order pair, so
> warm-machine and run order are confounded and these two roasts cannot separate them.
> The offset was flagged contemporaneously BEFORE the crack, not fitted afterwards.
> An order-swapped repeat would be needed to attribute it. Both still
> MISS the joint window (|Δdrop| 12 and 7 against a 3 °C HIT criterion). Scored with
> the shipped `scripts/rpd_corpus_score.py`: HIT **0/2**, baseline scalar **0.00**,
> treatment scalar **0.36**. **The baseline's 0.00 is the metric's genuine verdict on
> its numbers**, not an artefact of the accidental e-stop: `joint_window_score`
> computes `raw = -0.034` for this pair, and `scalar = max(0.0, raw) * penalty`
> clamps BEFORE the abnormal-termination penalty multiplies, so a non-faulted
> rerun of the same
> 183 °C / 16.27 % would also score 0.00. What the abnormal termination WOULD have
> suppressed is the `hit` flag, which is False here on the numbers anyway. **DTR was a HIT in both arms** (+0.27 and
> +0.44 pp against a ±2 pp window), so the joint failure is ENTIRELY temperature,
> not development time. Read DTR from the FROZEN `development_percent`, not from
> the last development-phase row (~8 s early), and never take temperature off the
> same trailing row: on `0dcb58ec` the last row carrying `development_percent` is a
> COOLING row whose `bean_temp_c` reads 195.0, which is NOT the 188 drop. **What c11 did:** every fan step after the
> first was exactly `ambient_fan_step_max_pp` (10 pp), which the baseline never
> showed, so the doctrine demonstrably takes effect. **What it did not do:** bound
> the destination. The advisor walked fan to **90** in disciplined steps, HIGHER
> than the baseline's 65, and the rate of rise still collapsed 6.0 to 3.0. The arm
> is VALID: `raw_state_json.ambient_status` proves a live, sub-boundary probe
> (23.36-23.48 °C, advancing poll stamp) across all 11 development ticks, which is
> the evidence #742 says the run record cannot give you.
> **c11 is NOT promoted; c3 remains the live default and RP-B (#709) stays open
> and inert.** The cup gate is still open: both roasts are unrated (D42 labels due).
>
> **The blocker moved, and it is not a prompt.** **#781 (new)**: post-FC lever
> authority is asymmetric. At the drop the controller held heat 70 while the
> advisor held fan 90; heat is capped at `heat_engage + 15` over an engage value
> the pre-FC trim had already pinned at 60, while fan is uncapped to 100 with no
> slew limit. Every temp-short drop in this corpus has that shape. A sub-finding
> worth splitting if judged separable: the late-Maillard trim silently sets the
> post-FC heat ceiling, and nothing in `/config`, the banner, or the trim docs
> says so. **D96 recovery fired again** (#708 comment; the 6 Aug treatment in the block below
> already entered `recovering` and raised heat 60 to 67, so this is the SECOND hardware
> firing, not the first). What is new is WHEN:
> on the treatment it entered at development 11.1 %, i.e. 4.9 pp of runway, which
> SATISFIES #708's own proposed acceptance bar, lifted the ceiling 60 to 75 and
> heat to 70 (5 pp unused), and improved bean climb only 2.8 to 3.75 °C/min. Net
> +4 °C, identical to the baseline arm that had no recovery at all. **Keep that
> conditional** (Codex P2 on PR #782): the treatment also ran c11 and drove fan to 90
> against the baseline's 65, so this establishes that 4.9 pp of runway was
> insufficient UNDER THAT AIRFLOW — it cannot show entry timing is non-binding
> independently of the changed fan behaviour. Do not drop timing from a v2 scope on
> this evidence; it argues for #781 being addressed ALONGSIDE recovery timing, not
> instead of it.
>
> **#779 (new) — a #337 residual that corrupts every store-sourced fixture.**
> `store_to_fixture` anchors first crack on the agent's event row, which carries the
> detector's CONFIRMATION rather than the MCP's backdated onset (25.5 s apart on
> `eaafde88`). `charge_seconds` has the same defect via the `t0_detected` event row,
> 11 s the other way, so the DTR DENOMINATOR is affected too. Net: fixture DTR reads
> ~3 pp LOW (13.2 % against a true 16.27 %) and `first_crack_temp_c` 1-2 °C high. `rpd_corpus_score.py` is NOT
> affected (it reads `telemetry_snapshots.development_percent`, controller-computed),
> so the shipped 15-scored/3-HITs corpus result stands. Affected: `bakeoff_replay`
> arms, the #739 RP-B eval set, and the unbuilt #749 harness, which would compare
> c10 against c11 on fixtures whose DTR is wrong while c10 is precisely the prompt
> that teaches the model to trust the deterministic DTR. Fixtures need regenerating
> once it lands. Diagnosed by the operator live during the roast.
>
> Evidence for both roasts (fixtures, MCP session logs, READMEs) is preserved
> OUTSIDE the repo at `~/roasts/evidence/rp-b-roast{1,2}-*/`, per the no-roast-logs
> rule. Baseline `eaafde88` carries `outcome = 'faulted'` from an ACCIDENTAL
> post-drop emergency stop (operator error, 2 m 43 s after the drop, beans already
> out); the safety record was deliberately left unedited and an `operator_notes`
> entry explains it. Score it from the `drop_beans` event, not from
> `outcome = 'completed'`.
>
> **STATUS UPDATE — 10 Aug 2026 (#738 gate environment; #733 role controls).**
> **#738 closed via PR #772 (`6514d22`)**, adding the
> **"Per-worktree gate environment (venv, pyright, pytest) — added Aug 2026
> (#738, #733)"** section to `docs/agent-team-worktrees.md`; that section is the
> citation target for this slice. **#773 was filed with the three P2s deferred
> from #772's review under its declared stopping rule**, and **#767 gained two
> D152 delegation frictions** on 10 Aug. This slice closes **#733** by routing
> the worktree, copy-restore, and committed-tree controls into every
> Bash-capable role prompt. The orchestrator ruled that **no new plan D-number
> is warranted** for the reviewer-worktree-at-the-reviewed-sha rule: topology
> §8 item 6 already makes it normative, and another D-number would create a
> second authoritative-looking copy of the operational control.
>
> **STATUS UPDATE — 10 Aug 2026 (weekend merges; D152 changes the execution
> model). Read with the 8/9 Aug blocks below.** Five PRs landed 9-10 Aug:
> **#753** (ambient freshness-gate bypasses, closed #745), **#759** (non-finite
> ambient triad voiding, closed #752), **#755** (D151 — `model_slug` shadowing
> fix; #747 held open deliberately as its evidence record; #754 narrowed to
> the `PUT /api/config` invalidation question), **#763** (reviewer-prompt
> recall + delegation cap + main-session operator decision, closed #761), and
> **#765 (D152, closed #764): Codex-MCP is now the DEFAULT implementer for
> contracted slices, safety-critical included.** The new read-only
> `story-planner` role writes the implementation contract and delegation is
> fail-closed without one; three pre-delegation gates and the
> stripped-untrusted-bytes rules live in AGENTS.md's implementation-delegation
> bullet. Follow-ups: #762 (verify-stage batching), #766 (planner read
> confinement), #767 (four deferred watermark/guard P2s). **#756 is FIXED in
> this slice:** non-finite bean/environment temperatures and RoR values are
> voided at the MCP reading boundary; the policy independently faults
> non-finite temperatures closed; temperature ceilings and the telemetry
> staleness bound must be finite. #757/#758 complete that family, and #742
> remains the scoring blocker for the c11 hardware arm.
>
> **STATUS UPDATE — 8 Aug 2026 (RP-D shipped; RP-B is next). Read with the 6 Aug
> block below.** [Corrected 9 Aug: RP-B is now IN FLIGHT, not next — PR #731
> merged 8 Aug, PR #741 (ambient freshness) merged 9 Aug; see the next free decision number below.] The
> joint-drop-objective tree (**#707 / D122**) advanced: **RP-D
> (#711) — the joint-objective bake-off metric — has SHIPPED its
> code** across two PRs on `main`: **PR-D1 (#724)** the pure `joint_window_score` HIT+scalar core in
> `scripts/bakeoff_replay.py`, and **PR-D2 (#725)** the standalone offline corpus
> scorer `scripts/rpd_corpus_score.py`. The ratified metric (D124): HIT =
> `|Δdrop| ≤ 3 °C` AND `DTR ∈ target ± 2 pp`; 50/50 scalar (window-edge 0.5);
> fixed constants; abnormal termination fail-closed; D42 rating printed beside
> every score. **Corpus result: 15 scored / 3 HITs** — the joint window IS
> achievable (Sumatra `43c84c98`, El Durazno `edbe9a76` + `a4299aea`); the
> Conebosque A/B both MISS 0.00 (baseline 188 °C/21%, treatment 190 °C/24%),
> correcting the earlier "no joint-HIT yet" read. **Design:** RP-D scores achieved
> OUTCOMES, so it is a standalone corpus scorer reading the frozen `profile_json`
> targets, deliberately NOT wired into `advisor_bakeoff.py` (the replay context's
> targets default to the achieved values = a self-comparison that always HITs);
> D124 clarified in `roastpilot-plan`. **Follow-ups:** **#726**'s shared
> `RoastStore.read_drop_reading`, boundary-relative abnormal-termination classifier,
> and snapshot/URI helper are complete. **#711
> itself stays OPEN by design** — its remaining item, registering the two
> Conebosque roasts as labelled fixtures, is folded into RP-B's kickoff (they are
> RP-B's replay-harness eval input, not needed by the store-reading scorer). No PR
> used `Closes #711`, so file state (metric code shipped) and GitHub state (issue
> open for the residual fixture item + the #726 follow-ups) agree — no drift.
> **Next in the D122 sequence: RP-B (#709) — the c11 ambient-fan doctrine.**
> [Corrected 9 Aug: RP-B is in flight — PR #731 and PR #741 both merged; the c11 doctrine still ships DISABLED and #742/#745 gate scoring a hardware arm.]
> [Corrected 10 Aug: #745 closed 9 Aug via PR #753, and #759 closed the non-finite triad half (#752); **#742 is now the remaining SCORING blocker** for a c11 hardware arm. **The #756 safety gate is fixed in this slice:** the live projection voids non-finite bean/environment temperatures and RoR values, the policy independently faults non-finite temperatures closed, and the temperature ceilings plus telemetry-staleness bound must be finite. #757/#758 complete that non-finite family.]
> **Eval-model correction (Codex catch on the docs PR, now D125):** RP-D scores a
> roast's ACHIEVED outcome, which a replay cannot change, so an offline c3-vs-c11
> replay yields the SAME RP-D score for both arms — RP-D cannot discriminate a
> fan/heat-doctrine change offline. The offline RP-B comparison is DECISION-level
> (fan-direction agreement at recorded ambient); RP-D is the acceptance gate on a
> real single-variable HARDWARE roast (or a validated plant simulator, #580).
> Plan design for the RP-D scorer + RP-B c11 doctrine is **D124**; the eval-model
> correction is **D125** (roastpilot-plan). *(This block said "next free plan
> decision number: D126" when it was written on 8 Aug. That number is spent, and
> the claim is removed rather than corrected in place: a dated status block is
> not the right home for a fast-moving fact, and two authoritative-looking
> answers in one file is what caused the reuse incident in the first place. The
> free number is stated ONCE, at the end of this status block — not at the end of
> the file, which continues for well over a thousand lines of historical status.)*
>
> **STATUS UPDATE — 6 Aug 2026 (updates the control-loop framing in the 2 Aug
> block below).** The D96 recovery law (#559) has now had its flag-on hardware
> validation: a paired Guatemala Conebosque (washed) A/B (baseline recovery-off
> vs treatment recovery-on), run on `main` at `e3c67f0`; both arms are in the
> trace DB, evidence on #559. **Structural/safety result: PASS** (the raise path
> was genuinely exercised, `holding` to `recovering`, heat 60 to 67 within the
> entry+15pp = 75 cap, the 196 C guard armed, every write ALLOW, zero
> clamp/reject/fault). **Efficacy result: INSUFFICIENT on this bean** (baseline
> dropped 188 C at 21% DTR, treatment 190 C at 24%; both temp-short and
> DTR-over). Recovery fired too late (at the DTR target, no runway, because the
> decaying measured-anchored setpoint chased the crashing RoR down) and too
> weakly (67 of 75, 8 pp unused); the upstream cause is the advisor driving fan
> to 85-100 and crashing RoR. First crack was heard to peter out and the roasted
> beans came out under-expanded (about 75% jar fill, both arms similar, decent
> dry aroma), the physical fingerprint of the RoR crash. **`recovery_enabled`
> stays default-off; the cup is the final gate (tasting deferred).** Follow-up is
> the joint-drop-objective tree **#707** (children: #708 recovery v2 runway-aware
> trigger + fast-raise, #709 ambient-aware fan doctrine, #710 deterministic
> joint-window drop planner, #711 joint-objective bake-off metric), all decisions
> operator-ratified and recorded as **D122**. Next hardware roast is one variable
> at a time, RP-B before RP-A, per operator ruling.
>
> **STATUS UPDATE — 7 Aug 2026 (catalogue + advisor follow-up batch SHIPPED).**
> The Shopify `products.json` catalogue fix **#712 shipped (#715)** — discovery now
> reads the collection's exact membership from the same-origin `products.json`
> endpoint (hardened `fetch_vendor_page`, allowlisted handles, XXE-safe body-html
> stripping, origin-correct fail-soft, ≤2 fetches), falling back to HTML for
> non-Shopify vendors. A follow-up batch then closed five issues — four merged to
> `main`, one closed won't-fix:
> **#714** (#719) removed a false "a wrong guess cannot burn the batch" safety
> claim from the bean-sourcing scouting note (advisory copy must not promise
> outcomes the mechanism does not enforce); **#716** (#720) bounds a product's
> `products.json` tags text with its own sub-budget, selected shortest-first so a
> long marketing tag cannot starve a short identity tag out of `body_html`'s
> evidence budget; **#717** (#722) preserves a Shopify Markets locale/market path
> prefix in generated product URLs (no more default-market/404 links). **#705 part
> 1 SHIPPED (#721):** the advisor DTR-arithmetic slip (it recomputed DTR from raw
> seconds ~6 pp low) is addressed by new **selectable prompt `c10`** teaching the
> model to use the deterministic `development_time_ratio` already in context; `c3`
> stays the live default. **#705 is now CLOSED** (part 1 delivered c10); the
> remaining math-reliability bake-off + re-pin work is **part 2, tracked under the
> open #396 prompt/model A/B** (paid, operator-gated, NOT yet run), and c10's
> promotion to default is gated on it. **#718 closed won't-fix (D123):** honouring a
> filter/sort-scoped collection
> URL by falling back to HTML discovery would reintroduce the #712 crowding bug, and
> `products.json` is the correct membership source, so full membership stays.
>
> **STATUS UPDATE — 2 Aug 2026 (supersedes every framing below).** Read this block
> first; everything under it is retained history, and several of its forward-looking
> statements (June hardware target, "harness complete target: July 2026", #327 as the
> open P1) are now spent. Nothing below this line should be treated as a live plan
> without checking the GitHub issue.
>
> **Control loop.** The D35 split shipped and is hardware-validated across roasts
> 3–15. **#327 (deterministic anticipatory trim) and #228 (pre-FC advisory layer) are
> both CLOSED** — the "trim is the P1 control priority" line below is spent. The live
> control thread is **#559** (D96 recovery law): merged **dormant** and awaiting the
> operator's flag-on hardware validation roast. It is the only control work that is
> ready-but-unproven; the watch-list is on the issue, and an agent analyses the trace
> after the operator runs it. **#699 / PR #700 shipped the validation trace needed
> for that roast:**
> the live dashboard exposes the resolved recovery flag, controller-owned authority
> state, RoR target/measurement, and effective heat ceiling; schema v16 retains the
> same fields for a deterministic post-roast summary (cycles, entry time, authority
> durations, ceiling, and glide retriggers). This is observability only — it does not
> enable or alter the dormant recovery law, and #559 remains the hardware-promotion
> gate. **#567** (reference curves) shipped disabled and is
> **PARKED** after a negative offline bake-off (#578) — if revisited, fix the data
> representation, not the c9 prose. **#396** (prompt/model A/B) and **#653** (visual
> tolerance) are operator decisions: propose, never decide.
>
> **Bean sourcing (the July build).** Draft-a-BeanProfile-from-a-vendor-URL shipped as
> a second, human-gated LLM surface outside the safety envelope: backend #587, the
> #590 containment gates (the D1 free-text gate is LIVE — `_draft_from_identity`
> applies whole-phrase containment to `name`/`country`/`bean_origin`/`farm`/
> `bean_varietal`, demoting anything not code-verified on the page; only the four
> typed-field lexical certification gates are parked, and per #617 no lexical
> hardening will be attempted on them again), the #601 reasoning-arm bake-off and
> spend-integrity stack (results in `docs/advisor/bean-sourcing-bakeoff-2026-07-22.md`),
> and the #637 draft-from-URL UI. Residual hardening #596/#597 closed 26–27 Jul.
> **#588 / D119 closes the runtime-monitoring gap:** schema v14 records every
> admitted extraction attempt (including failures/preemption), qualified usage,
> latency and provenance counts, then atomically correlates at most one explicit
> save to a bounded, server-held baseline without retaining URLs/evidence/error
> text. The scoring/small-N bake-off harness already shipped as
> `scripts/bakeoff_bean_sourcing.py`. **#573 / D121 catalogue recommendations is
> SHIPPED:** backend slice #696 provides bounded discovery, one-call extraction,
> deterministic local ranking, roast-start pre-emption, and aggregate schema-v15
> telemetry; the story-closing UI adds a collection-page form, explainable result
> cards, and an exact server-owned product-URL handoff into the existing editable
> draft flow. Recommendations never order or save a bean — the operator must select,
> review, edit, and explicitly save the profile.
> **#591 socket-level SSRF pinning is SHIPPED:** HTTPX now retains hostname URLs and
> natural cookie/pooling/Host/TLS semantics while the httpcore TCP backend resolves,
> validates, and dials only public IP literals at connect time; the URL-rewrite,
> explicit Host/SNI, and disabled-keepalive workarounds are retired. Remaining open
> follow-up: **#595** (rate-limit/auth on the billable endpoint).
>
> **Review + process.** PR size is a **reviewability guide, not a hard cap** (#661,
> 26 Jul) — a cohesive single-slice story stays one PR. `security-reviewer` is now
> wired into the `review-branch` roster (#598/#678); **#680** tracks two fail-opens
> found in that workflow post-merge.
> [Superseded 6 Sep 2026 by the D-ToS-1 entry at the top of this file: `main`
> no longer requires any approving review, and the D108-D118 mechanism below
> is retained but dormant.]
> <!-- historical-evidence: begin -->
> **[HISTORICAL — RETAINED EVIDENCE, SUPERSEDED 6 Sep 2026 by the D-ToS-1
> governance reconciliation at the top of this file.]**
> **#663 / D108-D118 is ACTIVE (31 Jul):** the
> PR-scoped Claude approval bridge and bounded solo-maintainer privileged override are
> on `main`; live adversarial proofs passed; `main` now requires one stale-dismissing
> approval. The temporary 25-Jul Claude outage exception is closed. The retired
> SHA-scoped `review-gate` must not be restored.
> <!-- historical-evidence: end -->
> **#683 CodeQL triage is down from
> 3,532 alerts to one open first-party alert** (`js/prototype-pollution-utility` in
> `web/src/pages/config/configState.ts`); the fixture-provenance, workflow-permission,
> Python logging, and digest batches are complete, but #683 stays open for that final
> UI adjudication.
>
> **Milestone reality.** M1 build continues; the "July 2026 harness complete" and
> "first supervised hardware session in June" targets below are historical. E11
> (packaging) is operator-gated and IN PROGRESS — E11-S1 is split, with SPA bundling
> shipped and the `[pi]` extra still blocked on D27 Phase 2, while E11-S2 and E11-S3
> are not started. E12 (validation/demo) is operator-gated and not started. (Codex P2,
> #681: this line previously called E11 "not started" and then described its shipped
> half in the same sentence, which would have a cold-start session plan E11 from
> scratch.)
> **⚠ THIS PARAGRAPH ONCE CACHED A DECISION NUMBER. It no longer does (#798, closed
> 11 Aug 2026).** Every number it asserted went stale, four times over, including one
> revision whose own warning-about-staleness went stale. The derivation RULE below is sound
> and is the part to keep; only a cached number rots. The rest of the paragraph is retained
> as written so the rule and its rationale stay legible:
>
> **Next free plan decision number: DERIVE IT, do not read it from here.** This file
> deliberately no longer asserts one. D150 is the decision that settled the question,
> recorded in `00-repository-structure.md` on 9 Aug 2026: **one shared D-number series
> for the whole `roastpilot-plan` repo, next free being one past the highest number
> defined anywhere in it.** The rule is the durable part; a cached number is not.
>
> ```
> cd ~/git/roastpilot-plan && git pull --ff-only \
> && grep -rhoE '\bD[0-9]+\b' --include='*.md' . | sed 's/D//' | sort -n | tail -1 \
>   | awk '{print "D" $1+1}'
> ```
>
> **The `awk` step is load-bearing, not cosmetic.** Without it the pipeline prints the
> highest number that is already SPENT, directly under a sentence promising the next FREE
> one, so a session following this file literally would reuse a live decision number. That
> is exactly the collision #798 exists to prevent, and an earlier revision of this very
> paragraph shipped without it (caught in review on PR #801). Verify the output is one
> higher than any number you can find in the repo before you use it.
>
> **The `&&` after the pull is load-bearing too, and for the same reason.** Without it a
> failed `git pull` (no network, no credentials, a non-fast-forward checkout) still lets the
> grep run against the STALE local clone and print a plausible number. That is the same
> fail-open direction as the defect this block closes: an authoritative-looking answer
> derived from a repository that is behind. Chained, nothing is emitted unless the refresh
> succeeded. The digit class is `+` rather than `{1,3}` for the same durability reason: at
> D1000 a three-digit bound stops matching, because the trailing word boundary fails, and
> the command would then report D1000 as free forever.
>
> **Why the number was deleted rather than corrected (#798, closed 11 Aug 2026).** It had
> been asserted and gone stale FOUR times, and the correction each time merely restarted the
> same clock. A hand-maintained number sitting beside a live source of truth is a defect
> generator, and this file is read at the start of every task, so a stale number here produces
> duplicate decision records, which is precisely what D150 exists to prevent. Same reasoning
> retired the hand-maintained issue-count tally on 11 Aug. Note the tokens appear in **five**
> different formats across the plan repo, enumerated authoritatively further down this file:
> `| D<n> |` table rows, `**D<n> (date) — ...**` paragraphs, `## D<n>: ...` headings,
> `**D<n> — ...**` bold paragraphs with the date inside the sentence, and
> `- **D<n>** (date): ...` bullets. All five live in `*.md` files, which is why the command
> above greps `*.md` and needs no `git log` pass. Do not paraphrase that list from memory:
> an earlier draft of THIS paragraph invented "commit subjects" and "cross-ref lists" as
> formats, which would have implied the command undercounts.
> Do **not** derive the number from any one file's own maximum:
> that per-file reading is exactly what produced the collisions described below,
> and it produced another on 9 Aug (see the operator flag there).
>
> **There is a live decision-number COLLISION in the plan repo, and it is not yet
> resolved.** `roastpilot-agent/plan.md` (this programme's file, in the SEPARATE `~/git/roastpilot-plan` repository — not a path inside this one) and
> `roastpilot-cloud/factory.md` (the cloud programme) **both independently define
> D103-D130** — 28 numbers meaning entirely different things in each file.
> **Operator flag (9 Aug 2026):** D130 is the newest of those and it postdates
> D150 — `plan.md`'s D130 (advisor model pin, recorded 18:24 on 9 Aug) collides
> with `factory.md`'s D130 (27 Jul 2026), which is precisely the collision D150
> ratified at 13:59 the same day to prevent. It is left in place and NOT
> renumbered here: D-numbers appear in commit messages and issues, so the
> resolution is the operator's call, and it belongs to a separate thread. Cite
> D130 with its file until then.
> [Resolved 10 Aug for the D130 pair specifically: `plan.md` no longer defines
> any D130 — the advisor-pin decision was recorded as **D151** (plan-repo
> commit 784fc53, PR #755), so `factory.md`'s D130 (27 Jul, ordered context
> evidence) is now the only D130. The historical D103-D129 dual definitions
> remain, so a bare citation in that range still needs its file named.]
> `plan.md` D108 is the PR-scoped Claude approval bridge `AGENTS.md` cites;
> `factory.md` D108 is an unrelated cloud slice decision. The same holds for
> D122, D124 and D127, all of which RP-B cites. **So a bare "D127" is ambiguous:
> name the file whenever a reader could be in either programme.**
>
> The collision is DRIFT, not design. Up to D102 the repo demonstrably ran ONE
> shared series across files: D1-D4 are cross-repo, `plan.md` defines neither
> D10-D13 nor D97-D101 (those are in `roastpilot-cloud/plan.md`), D9 is defined
> in `roastpilot-agent/README.md` and D14 in `00-repository-structure.md`, and
> D2 is superseded by D97 from a different file — D5-D99 interleave with zero
> collisions. Both files then began incrementing independently from D103.
>
> **The convention is SETTLED as of D150: one shared series.** Renumbering was
> rejected (D-numbers appear in merged commits, closed issues and `AGENTS.md`,
> none rewritable) and per-programme prefixes were rejected as a second
> convention alongside the bare historical numbers. Continuing `plan.md`'s own
> count at D130 would manufacture the 28th collision, so do not do that.
>
> **Deriving this number is a known trap; three separate attempts got it wrong on
> 9 Aug alone** (D126 stale, then D150 by correct-answer-wrong-reasoning, then
> D130 from a per-file assumption the history contradicts). Decisions are defined
> in FIVE formats and no single grep catches them all: `| D<n> |` table rows
> (`roastpilot-agent/plan.md`, `roastpilot-cloud/plan.md`,
> `00-repository-structure.md`), `**D<n> (date) — ...**` paragraphs
> (`factory.md` up to D143), `## D<n>: ...` headings (`factory.md` D145
> onward), `**D<n> — ...**` bold paragraphs carrying the date inside the
> sentence (`00-repository-structure.md`, where D14 lives), and
> `- **D<n>** (date): ...` bullets (`roastpilot-agent/README.md`, where D9
> lives). **Those last two formats are why an earlier revision of this audit
> recorded D9 and D14 as never defined — they are defined, and that claim was
> wrong** (corrected 9 Aug 2026, roastpilot-agent#750). The only real gap is
> D144, deliberately renumbered to D145; it is not a number to reclaim. Re-derived
> the sweep must cover all five formats. **No current highest-number is asserted here
> either (#798, closed 11 Aug 2026)** — see the derivation command above. The historical
> figures that used to sit in this paragraph had themselves gone stale twice, the second time
> while carrying a warning that the paragraph above it was stale, which is as clear a
> demonstration as the defect gets.
>
> D125 records the RP-D eval-model
> correction — discriminates only on hardware/simulator, not replay; D124 records
> the RP-D scorer + RP-B c11 design, roastpilot-agent#711/#709; D123 the #718
> catalogue query-scope won't-fix.

> **STATUS UPDATE — 21 Jun 2026 (superseded by the 2 Aug block above):** the D35 control work
> is BUILT and **hardware-validated by roast 3** (first clean end-to-end roast). Pre-FC
> deterministic floor (#222) + post-FC LLM loop (#223/#226/#276) + model pin (gpt-4o + c1, D43)
> all SHIPPED. The floor shipped FLAT (heat 100 → FC); the §3 anticipatory **trim** was never
> built and the floor overshoots (D46) → **#327 deterministic anticipatory trim is the P1
> control priority, ahead of #228.** Full roast-3 detail + decisions D46–D50 in the Active
> Context section below. The historical PREP-phase note (14 Jun) is kept for the record:
>
> **ACTIVE DIRECTION — D35 (14 Jun 2026): the deterministic-control-loop advisor
> redesign is the priority, in a PREP phase (NO build until engineers are brought in;
> operator decision).** The supervised hardware roasts (#134 attempts 2–4) surfaced that
> the free-form LLM advisor mishandles in-roast control — it baked a batch (#218: fan
> overkill, heat 70→40→20→0, self-contradiction). D35 splits the control path at first
> crack: **deterministic pre-FC** (controller owns the levers; no LLM), **LLM advises
> heat+fan+drop post-FC** inside a safety box. Grounded in the operator's working n8n
> system, where the LLM merely *follows* a deterministic decision tree (tool-calling),
> rather than freely controlling the levers — the controller still owns the loop. Plan:
> `roastpilot-plan/roastpilot-agent/deterministic-control-loop-plan.md` + `plan.md` §1 D35.
> Tracking: **epic #221** (phases #222 pre-FC determinism / #223 post-FC LLM+box / #224
> test-harness+corpus+eval). **Superseded:** #214, #172 (prompt work, closed). **Subsumes:**
> #209 (settle window → no-op). **Promoted load-bearing:** #205, #219 (**#219 charge-references
> the advisor DTR clock, server-side only; the SPA chart/readout origin stays run-referenced —
> charge-origin chart deferred to #220**). **§7 forward goals:**
> parameterised plan interface (a future learning loop → anticipatory pre-FC) + outcome-
> labelled roast logs as a fine-tune training corpus (learning brain → roastpilot-cloud, D29).
> Forward-looking #209/#211 (charge cluster) are MERGED. **Observability slice DONE on `main`**
> (#217/#219/#220 + #205, plus the #235/#239 DTR-correctness fixes — shipped ahead of the first
> roast, NOT deferred; see the 15–16 Jun session note below and plan D35a). #210/#212 (operability)
> remain deferred to after the next roast. **The D35 keystone #222/#223/#224 (epic #221) is still
> OPEN — the critical path to the next #134 roast.** **E11 (packaging) remains gated** behind D35 +
> the D28/D27 gates below.
>
> **D36 (14 Jun, operator) — refines D35 §7.1.** (a) The post-FC loop's context (#223) gains a
> **windowed telemetry series** (5 s samples; recent full-res window + milestone summary —
> turning point / recovery / drying-end / FC) + **derived features** (predicted-FC ETA off the
> *profile* FC band not a hardcoded 180 — extrapolated off **raw/low-lag** RoR; RoR
> curvature/crash-flick; control-signal entropy as the anti-thrash signal) — **folded into
> #223, part of the first roast.** **TP+recovery and distance-from-reference are computed but
> remain validate-first CANDIDATES** (the 15 Jun research found no external evidence they
> predict the roast) — display them, but do **not** feed them to the post-FC advisor as trusted
> context on the first roast until #229 validates them on our `.alog` set. (b) **Deferred after the
> first good roast:** **#228** an anticipatory pre-FC LLM **advisory layer** over the
> deterministic floor (late-Maillard→FC; advisory-only, same safety box + deadband +
> execute-or-not, fails closed to the deterministic trim; must clear the baked-roast negative
> cases on #224 first) + **#229** a curve-insight feature spike. The deterministic pre-FC trim
> (#222) stays the always-on floor, unchanged for the first roast. Cadence stays ~10 s pre-FC /
> ~5 s post-FC (decoupled from the 5 s sample resolution). Plan: D36 in `roastpilot-plan/roastpilot-agent/plan.md` §1; research note `docs/research/2026-06-14-roast-curve-features.md`.
>
> **D40/D41 (16 Jun) — design-review round 2 + the model-roster screen.** D40 settled five
> operator answers (validate on our data not shadow-mode; **#223 split into #273–#277**;
> "reference curve" = the roast-so-far telemetry; full-roster bake-off; deadband = a short
> dwell + history-in-every-prompt). The bake-off then RAN (8 models, 28 roasts, prompt v4):
> **a SCREEN, not a pin** — the **FC latency gate is decisive** (only gpt-4o / gpt-4o-mini /
> gemini-3.1-flash-lite clear ~5 s; sonnet-4.6 / gpt-5.5 / opus-4.8 / even gpt-5-mini@low all
> bust), recall 1.0 for all but gpt-5-mini (0.96), and the **pre-FC heat-cut/fan-into-crack pattern showed
> systematically** (worst heat-dir: gpt-5-mini 0.26, frontier ~0.40; survivors 0.82–0.84) —
> a **v4 prompt-gap, not a model fault**, captured as `docs/advisor/negative-cases/`. **No
> model pinned** (incumbent `gemini-3.1-flash-lite` D33 stands; gpt-4o confirmed latency-viable);
> the real pin comes from a **capture-enabled re-run with the #274 teaching prompt**, paired
> before→after (**D41**). Summary: `docs/advisor/bakeoff-summary-2026-06-16.md`. **Harness
> hardening from the run, all on `main`:** #280/#283 (observability + checkpoint/resume + cost
> guard), #284/#285 (persist prompt+response+**reasoning** + most-interesting-cells surfacing) —
> *the scores find the symptom, only the reasoning found the cause*; #281 (bounded-concurrency
> replay) queued on top. Plan: D40/D41 in `plan.md` §1.

- Epic file: `docs/epics/E11-packaging.md` — **E11-S1's D27 dependency/publication
  gate is ✅ CLEARED by published `coffee-roaster-mcp==0.2.0`; this PR delivers the
  exact `[pi]` extra.** E11-S2 and E11-S3 remain not started. `coffee-roaster-mcp#157`
  and #194 remain open for separate hardware and acceptance boundaries; E11-S1 package
  delivery is not Pi hardware-readiness or acceptance evidence. See **D28**.
- Project: RoastPilot (GitHub user project, owner `syamaner`)
- Repository: `syamaner/roastpilot-agent`
- Package: `roastpilot-agent`
- Import package: `roastpilot_agent`
- Console entrypoint: `roastpilot-agent`
- Current phase: M1 build. **The July-2026 "harness complete" target below WAS met as
  written** (Codex P2, #681, correcting this line): the definition is exactly three
  conditions — E9 vertical slice green in CI, E10 dashboard usable for a live roast,
  and one supervised real-hardware roast end-to-end — and all three hold (roasts 3–15).
  The definition itself says E11/E12 polish may run into August, so their being
  operator-gated is the milestone working as specified, not a miss. See the 2 Aug
  status block at the top for the live position.
- **July milestone (D17)** — "harness complete" = (1) E9 vertical slice
  green in CI + (2) E10 dashboard usable for a live roast + (3) one
  supervised real-hardware roast end-to-end. E11/E12 polish may run into
  August; demo assets recorded by end of August. Every session optimizes
  for this finish line. *(Historical: the first supervised hardware session was
  targeted for June and happened — roasts 3 onward; roast 15 is the most recent,
  tracked in #559. The end-of-August demo-asset date is still live.)*

## Working Rules

- Before starting implementation, read this registry, then the active epic
  file, then the GitHub issue for the story.
- One PR per SLICE (a story is PR-planned at kickoff into coherent review
  units, normally targeting about 400 changed logic lines — see AGENTS.md
  PR-Hygiene); branch
  `feature/{issue-number}-{slug}-{slice}`; the PR that completes a story updates
  the epic file's status table in the same PR.
- Plans live in `~/git/roastpilot-plan` and are the source of truth; record
  resolved open items in component plan §11.
- Closing an epic = create the next epic's story issues from its spec
  file, update this registry, and flip the epic's project item to Done;
  an epic's project item goes In Progress when its first story does.
- Epic order: E1 ✅ → E2 ✅ → E3 ✅ → E4 ✅ → E5 ✅ → E6 ✅ → **E8** (advisor), then E7 →
  E9 (vertical slice) → E10 (SPA) → E11 (packaging) → E12 (validation/demo).

## Active Context

**25 Aug 2026 — D174 / #742 implementation ready for PR review.** The branch
provides conservative retained DEVELOPMENT telemetry-snapshot and ordered
recovery evidence. It does not prove advisor use or hardware behaviour; #742
was not merged or closed at that pre-merge point, then subsequently merged and
closed via PR #851.

[Superseded 6 Sep 2026 by the D-ToS-1 entry at the top of this file: `main` no
longer requires any approving review. The 31 Jul 2026 "CLAUDE PR-SCOPED
APPROVAL RESTORED (#663 / D108-D118)" record immediately below is retained
verbatim as historical evidence; it is dormant, not current policy.]

<!-- historical-evidence: begin -->

**[HISTORICAL — RETAINED EVIDENCE, SUPERSEDED 6 Sep 2026 by the D-ToS-1
governance reconciliation recorded at the top of this file. The approval
requirement this record describes no longer applies.]**

**31 Jul 2026 — CLAUDE PR-SCOPED APPROVAL RESTORED (#663 / D108-D118).** The
25-Jul operator-authorized outage exception is closed. The trusted bridge merged in
#679 and the bounded privileged-PR override merged in #688. The pre-activation
adversarial proofs passed before protection changed; the ordinary-PR enforcement
proof and final protection verification passed immediately after activation.
Shift-left security, QA, and independent triage rejected draft PR #662's attempted
suspension protocol:
GitHub commit statuses are SHA-scoped while review findings and conversation
resolution are PR-scoped; two PRs may share a SHA, a draft success can remain
visible during `ready_for_review`, and `concurrency.queue: max` serializes without
guaranteeing dispatch order. #662 was closed unmerged rather than shipping a known
fail-open gate. Live `main` protection was then verified after removing only
`review-gate`: required status checks are `Checks`, `Web (lint + typecheck + unit)`,
`Web (Playwright snapshots)`, and `codecov/patch`, all app-pinned; strict mode,
`required_conversation_resolution`, and `enforce_admins` remain enabled. Codecov
ingestion recovered on 26 Jul and #646 restored its patch gate. #676 and #678
then live-proved that authenticated zero-Python diffs receive a normal
`codecov/patch` check-run. Dependabot #675 also received `codecov/patch` SUCCESS
at 11:54:20 after its tokenless public-repository upload completed at 11:53:33;
#677's apparent permanent deadlock was a timing misdiagnosis and is not an
activation prerequisite. Merge policy still requires full
local gates, applicable local domain reviewers, an exact-head authenticated
Codex trigger/wait/triage pass (including the documented bounded silent/stalled
fallback), and independent lead/`pr-triage` adjudication.
**Restoration design (D108 amended by D109-D118):** retire the SHA status and use a trusted
default-branch bridge to turn a successful exact-PR/head/base Claude run into
an exact-commit PR approval. That evidence is monotonic for unchanged identity:
later same-head runs are additive and cannot revoke it; an intentional replacement
requires recording the reason, preventing auto-merge, dismissing first, and only
then rerunning. That dismissal creates a durable exact-identity evidence epoch:
approval bodies carry versioned workflow/run-number/attempt order, and only a
strictly newer run may approve. Approval/exemption bodies embed the full PR/head/base-branch
identity and retain the reviewed base-tip SHA as audit metadata. A push or base
retarget invalidates stale evidence. Retarget reconciliation snapshots bridge
reviews before reloading the live PR, removes stale identities only from that
snapshot, and preserves the live identity. This handles delayed A-to-B-to-C and
A-to-B-to-A delivery without touching evidence created after the snapshot;
draft approval survives ready/reopen when the bytes do not change, while both
lifecycle events start a fresh additive review so failed/missing history recovers.
Every normal-PR metadata edit likewise starts an additive review because GitHub
orders its workflow run before job conditions; only a base retarget dismisses
identity-bound evidence. Dependabot exclusion follows PR authorship.
An exact incoming run newer than stale inventory is authoritative; temporarily
empty run association receives bounded exact-run refresh plus one retry. Approval
publication creates a non-counting pending review, revalidates identity and the
dismissal epoch, submits the known review as `APPROVE`, then revalidates both
again. Lost create responses cannot publish active evidence; exact full-body/run
pending evidence is adopted and resumed, while different-run pending work is
never deleted by a concurrent handler. Pending reviews are snapshotted before
the live PR is reloaded; only superseded-head/base evidence in that snapshot is
deleted and the stale handler aborts, so later-created current work is safe.
Known owned pending evidence is deleted on pre-submit identity or epoch abort.
Lost submit responses are state-checked:
exact approved evidence proceeds to validation and exact pending evidence is
retained for explicit retry. Any raced approval is dismissed; cleanup or
validation failure blocks activation pending operator audit.
GitHub review `body` is nullable; collection scanners normalize only `null` to
empty text before marker filtering. A missing member or any other non-string
value remains malformed and fails closed.
Bridge handlers run without workflow concurrency because GitHub can replace a
pending same-group event; their identity checks and tombstones are deliberately
order-safe. JSON mutations declare their media type. Dependabot author routing
is enforced in both event channels, removes false normal evidence, and leaves
privileged changes for explicit maintainer approval.
Because `syamaner` is the only maintainer and GitHub forbids author self-approval,
D118 supplies one capability-scoped operator path for privileged PRs: a typed
`repository_dispatch` that always executes trusted default-branch code, rechecks
the sender has `maintain`/`admin`, requires an affirmative workflow/helper file
match (ordinary and 3,000-file-indeterminate inventories are rejected), and records
the exact identity, actor, and reason in a labelled bot approval. It is not available
to ordinary PRs and never checks out PR code.
Because REST cannot make that sequence atomic, slice 2 had to live-prove that an
approval bound to a non-current commit never satisfies merge. Dependabot uses a
trusted labelled
exemption, while workflow or privileged-helper edits require an explicit recorded
maintainer approval because their upstream review result is untrusted. Slice 1 shipped
the mechanism and operating policy without changing protection. Slice 2 live-proved
same-SHA/different-PR, draft→ready, stale-push, rerun, privileged-path, and ordinary-path
behavior, then enabled Actions PR approvals plus one required stale-dismissing approval.
PR #689 proved a labelled operator override on exact head `4469208`, dismissal after
the head advanced to `f744af6`, and a fresh exact-head approval; documentation-only
PR #686 was rejected by the privileged path. After enforcement, ordinary PR #690 was
`REVIEW_REQUIRED` with no reviews, then received a normal bridge approval bound to exact
head `aaa8d95` only after Claude run 30635910889 completed successfully. All disposable
proof PRs #686/#687/#689/#690 were closed unmerged. Live protection was re-read after
activation: strict app-pinned `Checks`, both Web checks, and `codecov/patch`; one approval
with stale dismissal; conversation resolution and admin enforcement on; protected-base
force-push/deletion off. Claude's draft approval survives a no-code ready
transition, but Codex independently re-reviews that transition: mark ready before
the final Codex round and accept only a fully-paginated, bot-authenticated
exact-head verdict posted after ready. Board: #663 closes with the activation-record
PR. The broader month-stale registry refresh remains a separate doc-only slice; this
entry records only state that changes #663.
Strict required-status mode, stale-review dismissal, admin enforcement, and
disabled protected-base force-push/deletion are load-bearing for D110: a normal
base-tip advance cannot merge a behind head, and the required head update
dismisses approval and starts fresh review.

<!-- historical-evidence: end -->

**25 Jul 2026 — #665 MCP/pytest shutdown hardening completed (D104).** Three CI runs reached
the complete pytest summary and then failed to exit, exposing lifecycle ownership bugs rather than
test failures. The fix keeps a cancellation-resistant MCP owner referenced until it finishes,
refuses to spawn a replacement owner meanwhile, requires ``stop`` to finalize a completed retained
owner without reusing its now-stale PID kill hook, and explicitly joins the test-bounded
bean-sourcing parse executor at pytest session end. Linux thread tracing also exposed three replay
CLI stores whose cleanup had relied only on Uvicorn entering lifespan; the CLI now retains
idempotent source-cleanup ownership across early server return and failure. A fresh-process
regression covers real mock-driver MCP start/stop plus parse-pool use and verifies both the probe
and captured MCP child exit. Final evidence: an unprivileged Linux full suite returned with only
``MainThread`` live, and GitHub CI completed its contract-drift, coverage-upload, and CLI-smoke
steps after pytest. This is cross-cutting process/CI hardening, not a new E11 story row; issue #665
and plan decisions D104/D105 carry its acceptance and ownership contract. Residual boundaries are
explicit: P1 #667 owns a live-mode event-loop policy for a pathological MCP owner that suppresses
cancellation indefinitely. P1 #668 adds D120's audited, incident-bound in-process operator
acknowledgement after unconfirmed teardown, including the `/start` UI's explicit physical-verification
checkbox, required reason, incident-bound submission, and double-submit/stale-incident handling. The
incident and acknowledgement gate are process-local: physical verification plus
a controlled full agent restart remains the legacy recovery boundary and is not represented by an
acknowledgement audit row. Restart recovery still never auto-resumes heat or fan.

**16 Aug 2026 — #832 test/CI feedback-time completed.** Slice 1 (#833) removed the proven
test-runtime hotspots; slice 2 parallelises ordinary Python tests with four work-stealing workers,
keeps the 12 serial tests in `tests/test_packaging.py`, `tests/test_mcp_respawn_real_child.py`,
`tests/test_milestone1_real_mcp.py`, and `tests/test_process_exit.py` because they respectively
mutate the repository, own real-child/MCP lifecycle, or drive process groups, and shards the three
real production-size parser boundaries in a stress matrix. The Package job owns the packaging tests;
one coverage job combines every lane before normalisation and Codecov upload. Actions timing moved
from the 940.57-second Python coverage / 17m20s `Checks` baseline to the slice-1 783.72-second /
14m36s intermediate result; CI run 31980963964 attempts 1/2/3 completed the slice-2 exact-head
coverage critical path in 258s, 252s, and 265s respectively, from workflow start through combined
upload. The worst result, 265s, is a 71.8% reduction from 940.57s; all three attempts were green on
`e181981` with no timing/order flakes. If Codecov processes the report but the required status is
missing, rerun the dedicated Coverage job by database job id with `gh run rerun --job <coverage job id>`;
it reuses persisted lane artifacts and re-uploads the combined report, without a junk commit. D104/D105
`pytest_sessionfinish` executor-join ownership is unchanged. This is cross-cutting process/CI governance,
not a new epic story row; package, Web, Playwright, coverage, and branch protection authorities are
unchanged.

**18 Jul 2026 (later — D102 plant-model experiment + the discard-roast feature).** After #567
parked, the operator's diagnosis that the system lacks RoR PROJECTION (only the pre-FC FC-ETA
projects; post-FC is reactive) opened a new control-theoretic track: **D102 — a learned plant
model (heat/fan → RoR) → predictive (MPC) post-FC control**, the process-model half of the D42
learning loop, captured in `roastpilot-plan/roastpilot-agent/plant-model-mpc-plan.md` + issue #580.
**Phase-1 ARX feasibility MERGED (PR #581): verdict NEEDS-MORE-DATA — the blocker is EXCITATION,
not sample count** (heat is pinned ~65 %, the advisor moves fan not heat, so the heat→RoR channel is
barely stimulated; ARX barely beats persistence in the BT≥150 control regime). Corpus = 47 Artisan
`.alog` + 14 store runs (the WAL-safe copy fix caught a completed run hiding in the WAL, 13→14),
same Hottop + room; reproducible via committed harness + a data-manifest fingerprint (no raw roast
data in the repo). Path to GO: designed excitation (safe heat staircase/PRBS) + a grey-box FOPDT +
a control-regime acceptance gate. **Discard-roast feature (#582, PR #583):** a reversible `excluded`
flag that filters a bad-data roast out of history + the learning corpus WITHOUT deleting — motivated
by the 18 Jul Brazil second batch (FC detector didn't fire, operator marked ~7 °C late → bogus DTR
6.7 %). Schema V13, NO immutability-trigger change (safety-reviewer PASS: `excluded` mutable while
real-field UPDATE + DELETE still abort); `list_runs` + reference retrieval + the fixture exporter all
filter `excluded=0`; `count_completed_runs_for_origin` deliberately NOT filtered (recording-slot
counter — excluding would collide the discarded run's preserved audio). The FC-miss audio + a
labelled `fc-miss-label.json` are preserved under `~/roasts/captures/` for FC-detector fine-tuning.
Roasts this day: Brazil Santos baseline (dev 14, dropped ~188/15.3 %) + a second batch (discarded).
Follow-up tracked: the plant-model harness (`scripts/plant_model_arx_study.py`) also reads the store
unfiltered and should skip discarded runs once #582 lands.

**18 Jul 2026 — #567 REFERENCE CURVES: offline bake-off ran NEGATIVE → feature PARKED
(PR #578, data). The build stays DISABLED; no hardware roast warranted.** Operator picked the
3-arm bake-off (design §6.4) as the validation gate, then chose **park** on the result. New harness
`scripts/bakeoff_reference_567.py` (store-roast replay + self-excluding reference retrieval + 3 arms
+ spend cap/resume/dry-run); 10 held-out runs / gpt-4o / 0 errors / ~$2; result
`docs/advisor/reference-curve-bakeoff-2026-07-18.md` (raw per-tick JSON deliberately
NOT committed — AGENTS.md forbids checked-in roast logs). **Two clean findings:** (1) the
reference DATA untaught is INERT — arm2==arm1 on 8/10, aggregate unchanged (12.4→12.3 % DTR), model
never cites it (the 30-pt curve is ignored without teaching, cutting against the design's "data beats
prose" hope); (2) the c9 TEACHING moves the drop EARLIER/shorter (12.4→10.6 % DTR, toward
under-development, worst case DTR 6.5 %) and cites the reference only 3/38 — the fragile-prose
perturbation the whole arc warned of, not reasoning from the reference. Caveats: n=3 beans /
replay-only; corpus references are mostly 3★ (weak teachers). **Revisit direction (if ever): the DATA
REPRESENTATION (surface the reference as labelled comparison numbers — the arithmetic form the model
reasons on), NOT more c9 prose — a redesign, hence parked not iterated.** Gate did its job (caught a
regression pre-hardware). Ops gotcha recorded: the advisor reads `OPENROUTER_API_KEY` from
`os.environ`, so a stale shell-profile export SHADOWS a valid `.env` value → `401 User not found`;
pass the `.env` value explicitly to bake-off scripts. **The [[567-reference-curves-v1-shipped]] code
(3 slices) stays on `main`, disabled — do not re-build; #567 remains OPEN, now parked.**

**17 Jul 2026 — #567 REFERENCE CURVES: full code build SHIPPED across three slices
(PRs #574/#575/#576), feature ships DISABLED. Operator picked #567 to build (said they'll do the
D96 validation roast after it lands).** The designed-but-empty `reference_roasts` is now a working
advisor-context input — the operator's own best-rated past roast of the SAME bean, retrieved at
roast start and shown to the advisor as read-only context — gated OFF by default. Serial stack off
`main`, lead-orchestrated (one `engineer-be` per slice + `safety-reviewer`/`qa` pre-open reviews +
Codex post-open); ~13 reviewer findings folded across the stack, zero un-triaged threads:
- **Slice A (#574, `46c5922`) — retrieval + representation, INERT (no wiring).**
  `ReferenceCurveSample`/`ReferenceLandmarks`/`ReferenceRoast` models + `RoastStore.find_reference_run`
  / `load_reference_roast` (private `_build_reference_roast`): best-rated (≥3) completed prior run of
  the same `recording_origin_slug` within ±10 % charge weight, tie-break recency, best-USABLE
  fall-through, `outcome='completed'` filter, clock-safe drop/FC landmarks off the development-phase
  telemetry rows (no cooling-tail bug, §6.4a), ≤30-pt curve trimmed at drop. qa (3 test gaps) + Codex
  (5: raw-string `RoastPhase`→typed `is`, faulted-run exclusion, unbuildable fall-through, curve trim,
  private builder) all folded.
- **Slice B (#575, `02b6626`) — plumbing, flag-gated default OFF.**
  `controller.reference_curve.enabled` (default `False` = zero store reads, empty context, identical
  CONTROL behaviour); `AdvisorContext.reference_curve`/`reference_landmarks` (read-only, shape-only, no
  levers); fail-soft flag-gated retrieval retrieved ONCE in the common `_build_runner` (covers fresh
  start + operator-resume; the just-created run excluded by hard SQL); replay pins retrieval OFF
  (`use_live_reference_retrieval` hatch, mirrors the post-FC pin — no lookahead leak). **safety-reviewer
  PASS** (six invariants traced: read-only, no control authority, restart-no-auto-resume, fail-soft);
  qa folded (retrieve-once `calls==1` proof, end-to-end replay no-leak, doc precision).
- **Slice C (#576, `c544667`) — c9 teaching + Config selector.** c9 = c8 + one minimal, non-imperative
  reference section ("deviations are information, not commands"; names NO numbers; subordinate to the
  profile's own targets and the joint-objective teaching); selectable-only, **c3 stays the live
  default**; c9 added to the SPA prompt-version selector. qa PASS; Codex folded (expose c9 in the UI
  selector) + one reasoned dismissal (`reference_curve.enabled` is env/launch-toggled like every
  post-FC sibling flag — `post_first_crack_control.enabled`/`ceiling_guard`/`recovery_enabled` are all
  absent from `/config` too — not a piecemeal UI decision for a prompt PR).
**#567 stays OPEN** — feature ships DISABLED; promotion is gated on (1) the 3-arm offline bake-off
(design §6.4: c8-no-ref / c8-ref-untaught / c9-ref-taught) as the FIRST gate, THEN (2) a hardware roast
with a live reference (El Durazno / Colombia / Sumatra all qualify in the corpus). **The 3-arm bake-off
is the next validation step — paid OpenRouter, produces DATA; offered, operator-gated.** Process notes:
LSP diagnostics were STALE all session (phantom `build_reference_roast`/`tz` flags — real `pyright`
always authoritative); the auto-mode classifier blocked `git commit --amend`/force-push in the main
loop → used normal commits (squash-merge collapses them).

**16 Jul 2026 — BATCH 4 COMPLETE: four tracks, three PRs merged + one design note
(PRs #568/#570/#569; note on #567). D96 recovery law now FULLY BUILT on main.** Operator: "file
it and run with it. Any other autonomous tasks, update the boards and get teams on them." Four
parallel tracks, lead-orchestrated (per-track engineer + Opus safety reviewers), all landed:
- **#563 → #570 (told-ceiling separation) MERGED** — the highest-leverage advisor fix; full
  detail in the entry directly below. C4 bake-off PASS (9/15 vs 14/15 rationale-conflation, 0
  regression).
- **#561 → #569 (post-failure heat-to-base clamp, D96 slice 1.5) MERGED — completes the D96
  recovery law on main** (slice 1 #560 + slice 1.5 #561 + slice 2 c8 #562, all flag-gated OFF).
  Most-scrutinised path of the batch: TWO Opus safety reviews (core PASS + a focused re-review
  PASS) + TWO Codex rounds, every finding real — a fourth uncovered drop path (operator_drop), a
  stale-advisor-output gap after the forced recovery exit, a fail-safe-down hole (forcing HOLDING
  re-enabled a base-seeking raise) → the `_post_fc_raise_suppressed_after_clamp` latch; then a
  failed-corrective-write asymmetry + the latch stranding fan → `self_healing` param + heat-only
  suppression via a threaded `actuated_heat`. **CI caught a real sibling interaction:** the branch,
  built pre-#570, used `ceiling_guard_temp_c=220/230` fixtures that #570's told-ceiling change now
  feeds into `PhaseControlLimits` → tripped its `emergency>bitter` validator → test-only fix
  mirroring #563's `_ISOLATED_CEILING_GUARD_LIMITS` (the #453 build-before-a-sibling-merges class).
- **#566 → #568 (rating + tasting merged into one entry gesture) MERGED — 7 Codex rounds, every
  finding real, three async-state-machine classes converged at the ROOT** (not point-patched):
  (1) cache-seed races → surgical merge-only `setQueryData` + `exact` cancel; (2) partial-retry/
  lock → frozen partial-failure mode + full-payload capture + a module-scoped `useSyncExternalStore`
  lock on the full `isFrozen` lifecycle (throughline: UI-coordination state does NOT belong in the
  server cache); (3) component keying (RoastRating keyed by runId like its sibling). A durable
  codex-wait specimen: green CI passed at round 1; the diff-read caught real cross-widget data-loss
  across 7 rounds. Stopping-line judgment applied (effort-vs-value, not a mechanical severity gate).
- **#567 (reference curves) — design note FINALIZED + attached to the issue; build PARKED at the
  operator gate** (new-feature scope). n=3 corpus, replay-pinned-off, 3-arm bake-off, ship-disabled
  flag; store re-verification fixed two stale facts (n=1→n=3 beans; a cooling-tail DTR artifact →
  authoritative 190°C/715s/15.1% + 191°C/687s/12.4% off `development_percent`). **Open follow-on
  (operator-raised):** a deterministic bean-SIMILARITY retrieval (altitude/density/moisture/
  processing/size) as #567 v2 fallback for beans with no exact-slug match — assessed as sound but
  gated on a schema gap (density + moisture not captured; altitude is a weak density proxy) and the
  n=3 validation limit; a scoped research pass offered.

**Process ledger:** the two-lens review (Opus safety-reviewer + Codex diff-read) repeatedly
surfaced real interaction bugs neither caught alone (sharpest on the #569 clamp); author-fixes /
lead-triages held throughout (D23); auto-merge never armed on the safety PRs; #570/#569/#568 all
merged on the Codex-silent fallback (well-vetted). New runtime bean added same session: **Brazil
Santos (Natural)** — 250 g / drop 195 / dev 14 % (de-risked first roast; extend to 15-16 % for
deeper chocolate). **Next:** the D96 validation roast (c3 + /config trim 60 + Sumatra dev 19 +
`recovery_enabled` flip — operator-gated hardware); the #567 build decision + the similarity-v2
research; #396 full-corpus advisor A/B (optional).

**16 Jul 2026 — #563 TOLD-CEILING SEPARATION SHIPPED (design → Opus safety review
PASS → C4 bake-off PASS → PR).** The highest-leverage advisor fix the D96 prompt-testing arc
found: `RoastControlPolicy._bitter_ceiling_temp_c()` capped the told bitter ceiling at
`min(196, target_drop_temp_c)`, making the told number IDENTICAL to the drop target on every
seeded profile (195 == 195) — a told≠enforced violation the c7/c8 prompt teaching's
ceiling-minus-bean-temperature gap arithmetic then read as "no overshoot flexibility, drop
early" (a correct inference from a false premise). Fix: the told ceiling now reflects what is
ACTUALLY enforced — `ceiling_guard_temp_c` when the post-FC ceiling guard is enabled (the
number that fires the real deterministic drop), or the hard `SafetyLimits.bitter_ceiling_temp_c`
when the guard is disabled (an accepted, documented told≠enforced gap in that configuration —
only the 230 °C e-stop is truly enforced there, but teaching 230 °C would license far more
overshoot than the operator's empirical bitter line). Neither branch reads `target_drop_temp_c`
any more — the target and ceiling are independent numbers. **Process, in full:** design note
(consumer trace: `safety.py` never reads either temp field, so the only consumer is the advisor
context; replay is definitionally immune, `advisor=None`/`run_loop=False`) → Opus safety review
(`safety-563`) PASS with 5 conditions (keyword-only `post_fc_control` param mirroring
`pre_fc_levers`; a semantically-flipping test rewritten + a guard-value-mismatch test added so
the wiring is proven, not a numeric coincidence; the told≠enforced gap commented at the code
site; C4 merge-gate bake-off; no target>ceiling validator — that configuration is pre-existing/
tested, unaffected by this change) → implementation (found + fixed 5 `test_controller.py`
D96/#560 recovery-law tests whose `ceiling_guard_temp_c=220.0` isolation fixture became
inconsistent with the box's own validator once the guard temp started feeding the told ceiling
directly — a `SafetyLimits` override restored their original intent; also surfaced a fail-closed
hardening: an inconsistent guard config now raises `ValidationError` at construction instead of
silently misinforming the model) → the Opus reviewer's own masked-regression check (nearly
false-alarmed on a pytest worktree-resolution artifact, re-ran with isolation, confirmed the 5
edited tests still go RED without the real fix) → C4 mini bake-off (~30 calls gpt-4o+c3, ~$0.60,
roast-12's real trajectory + 4 constructed probe ticks 191-194 °C): **the mechanism-level read
was the real evidence** — 9/15 (60%) of old-scheme rationales explicitly stated the conflated
"ceiling equals target" premise (one reasoning off a ceiling the bean had already EXCEEDED) vs
14/15 (93%) of new-scheme rationales correctly citing the real 196 °C line with genuine
headroom; raw drop-rate table noisier (the conflation mostly changes the STATED REASON, not
always the decision, once DTR is in-window near either number); zero regression. Cross-refs:
issue #563, D96 (the arc that found the root cause), memory `told-vs-enforced-bitter-ceiling`.

**16 Jul 2026 — D96 BUILT END-TO-END OVERNIGHT (PRs #558/#560/#562/#564); THE
PROMPT-TESTING ARC FOUND THE TOLD-CEILING ROOT CAUSE (#563).** Slice 1 (#560): the
bounded-bidirectional recovery law, merged DORMANT (`recovery_enabled=False`; validators require
the ceiling guard AND the master flag) after five review rounds — entry/exit hysteresis with a
ceiling glide, the drop-tick raise suppression (actuated-level-compared after a P1 showed the
skip could freeze LOWERING writes on failed drops), #561 filed as slice 1.5 (post-failure
heat-to-base clamp, before promotion). Slice 2 (#562): c8 (pace-not-edges + bottom-edge
target-seeking + fan→RoR coupling) + AdvisorContext gains the loop's setpoint and a
PostFcHeatAuthorityState enum (told==enforced, mutation-tested). #564: the teaching revision —
numeric-comparison ceiling framing, an anticipatory per-minute-arithmetic drop trigger
(bean_ror_c_per_min as the unit, bitter_ceiling_temp_c explicitly named), confidence-scale pin.
**Four live bake-off runs (192 calls, $1.56, operator's standing OpenRouter approval) drove the
revisions and found the structural root cause:** c7/c8's original ceiling emphasis hallucinated
"bean at ceiling" 8 °C early; post-fix the failure MOVED to inference ("ceiling==target ⇒ no
overshoot room ⇒ drop early") — a CORRECT reading of a misleading input, because
`_bitter_ceiling_temp_c()` caps the told ceiling at min(196, target_drop) → 195==195 on every
profile, a told≠enforced violation vs the real 196 guard → **#563 (likely the highest-leverage
advisor fix)**. Design fact recorded: joint-objective PATIENCE architecturally outweighs the
anticipatory projection when DTR is short (models hold ~50% even at a sub-actuation gap, without
miscomputing) — #563's true-ceiling separation may dissolve the contest. #396 provisional:
prompt >> model; gpt-4.1-mini decision-competitive at 1/6 cost. c3 stays the default AND the
live selection; c7/c8 selectable-only with the full record on #499. **Validation-roast recipe,
all merged: c3 + /config trim 60 + Sumatra dev 19 + `recovery_enabled` flip; watch the first
raise event, exit re-trigger, real plant gain.** Also merged: #558 (the roast-day UI P1 pair —
mismatch-view reload brick, stale-card false positive). Proposed next tracks: #563 design pass;
reference curves (the designed-but-empty `reference_roasts` — the D95 bean-aware input; the
operator's own context question surfaced it).

**15 Jul 2026 (latest) — D94 AFFORDABILITY LAW FALSIFIED PRE-MERGE (D95); PR #551 CLOSED
UNMERGED; D88's VALIDATED STACK STANDS.** The operator's flat-cup verdict on roasts 13/14
ratified the #521 affordability-anchored post-FC setpoint (D94 + same-day m=0.1 hysteresis
amendment). It survived an Opus design review, a store-exact literal derivation, an Opus diff
review, and a 10-case fail-then-pass test matrix — and was then FALSIFIED by a Codex P2:
the remaining-dwell budget omitted the time already elapsed at the decision instant, a
near-CONSTANT ~22.0 s (the FC detector's 20 s confirmation window + processing; measured
21.99-22.02 s across all four D88-era roasts). Corrected, the law fires on NOTHING — its only
validating cut (roast 14) was a <0.4 °C/min artifact of the omitted term cancelling the
60 s-window RoR's lag. No corrected form is constructible with current instrumentation (no
shorter-window RoR exists; pre-crack ramps converge; the 12-vs-14 quality difference lives in
the BEAN — identical realized drop signatures, opposite cups). Full record: PR #551 (closed,
branch `feature/521-affordability-anchor` preserved), plan D95, issue #521 (closed,
`prevented-pre-pr`). **Standing:** D88's hold-at-engagement + never-add-heat + 196 guard (the
9/10 stack, byte-unchanged). **SHIPPED same day (constructive follow-through):** #499 part 2 as
**c7** — the roast-13 fix as prompt TEACHING, not arithmetic (PR #554; selectable, c3 stays
default; promotion gated on hardware validation per the bar on #499); and the **Sumatra seed
dev target 17→19** (PR #553 — guard floor 16 now rejects the failed 15.1 % repeat; the first
proposal's `pre_fc_heat=60` mechanism was ALSO Codex-falsified — the field governs the whole
pre-FC ramp, so the per-roast momentum lever is the /config late-Maillard trim depth ~60,
documented in the seed comment; runtime rows corrected operator-side incl. the El Durazno
13→16 drift). Next-roast recipe: Sumatra + /config trim ~60 + c7 selected. **Enablers filed:** coffee-roaster-mcp#196
(short-window RoR field), #380 (more motivated — it shrinks this exact error class at the
source). Durable lessons in D95: validate control-law arithmetic against input CLOCK SEMANTICS
before ratifying; knife-edge validation margins are the tell; n=2 different-bean evidence fits
bean identity, not physics (bean-aware laws belong to the E14/D42 corpus trajectory, not the
controller).

**14 Jul 2026 — BATCH 3 COMPLETE: #525 + #530 + E11 KICKED OFF (PRs #546–#548).**
Three tracks, three teammates in explicit worktrees. **#548 (#525 stale-session clear, D92):**
the #523 S4 gap closed as a pure store write behind a three-guard design — (a) own-active-run
409, (b) atomic unfinalised WHERE, (c) a **two-clause per-run-budgeted liveness gate** (recent
telemetry OR recent start; effective window = `max(answerer_window, owner_window)` where each
window is `max(20.0, 4 * telemetry_log_interval_seconds)` — the owner's interval read from the
target run's frozen `config_json`, the answerer's from its own live config; wider wins,
fail-closed) — with zero MCP writes pinned by a call-count test and audit rows on every
path incl. 404s. The full arc: design note → Opus design review PASS-WITH-CONDITIONS (found the
shadowed-live-run kill chain: a clear could abort a ticking roast AND 410 its API e-stop) → D92
(the issue's "MCP-idle gate" formally replaced by DB write-recency) → Opus impl review PASS →
Codex rounds 1-2 each finding a REAL hole (the pre-first-telemetry actuation window → the
start-recency clause; answerer-vs-owner window config provenance → per-run json_extract) →
round 3 silent. Load-bearing facts recorded in code + D92: a same-process bare orphan is
unreachable by construction (start_roast critical section + recover_on_start's two-bucket
funnel — the stale card and clear action are inherently multi-process tools);
`roast_runs.config_json` freezes controller config at creation (per-run provenance pattern).
**#547 (#137, D93): E11 is now IN PROGRESS** — S1's wheel/SPA half shipped (hatchling build
hook scoped to the wheel target, rebuild-always-when-npm, package-data resolution + clean-venv
install proof, CI package job); **the `[pi]` extra is HELD** — coffee-roaster-mcp 0.1.13 still
hard-requires transformers, so #137 stays open blocked on coffee-roaster-mcp#157 (D27 Phase 2,
Pi-5-gated); base wheel verified lean. **#546 (#530):** the devices-spread viewport override +
missing `fullPage` fixed; the bottom third of every page (ratings, weights, tastings, export,
config safety/recovery pane) is in the visual baselines for the first time. 16 verified review
findings folded + 1 evidence-based refutation across the batch; zero un-triaged threads.
Remaining backlog unchanged: #521 (tasting-gated), #396 (credits-gated), #137's extra half +
MCP#194/#157 (Pi-5-gated), E11-S2/S3, E12 (operator-supervised), #380 (wrong-premise candidate
vs the fc-detector-lag no-magic-offset decision — flagged, not closed).

**5 Sep 2026 — #137 E11-S1 package completion (supersedes only the stale #137 blocking
prose below):** the package publishes the exact `pi = ["coffee-roaster-mcp==0.2.0"]`
extra while the development group deliberately remains at 0.1.13 for its mock-driver
mirrors and fixtures. CI keeps those conflicting pins in separate venvs: x86 proves the
base wheel; a bounded full-only native hosted ARM64 job builds its own wheel, installs
`wheel[pi]`, verifies `aarch64`, the exact MCP pin, no `torch`/`torchaudio`/`transformers`,
and the CLI plus replay-mode bundled SPA. This is hosted package compatibility evidence,
not Raspberry Pi hardware validation. E11-S1 is done; E11-S2 and E11-S3 remain not started;
the epic remains in progress. This does not state that `coffee-roaster-mcp#157` or #194 is
closed, and does not change their separate hardware-validation boundaries.

**12–13 Jul 2026 — OVERNIGHT TEAM BATCH + FOLLOW-UP BATCH 2 COMPLETE (18 PRs, 3 repos,
MCP v0.1.13).** Batch 1 (four tracks: fe-523 / be-signals / mcp-audio / fc-docs — 13 PRs: agent
#524/#527/#528/#529/#532/#534/#535/#536/#538, MCP #192/#193/#195, FC #67): the #523 UX/IA
restructure (/live = roast state, /start = only start surface, / = links hub, nav always visible;
PRs #528/#529/#532/#535, closes #517), #522 tasting-signal capture for E14 (#527, SCHEMA_V11),
#520 charge correction (#534, SCHEMA_V12, atomic cross-endpoint bounds), #516 health instance_id
defence for the port-impostor class (#536), the AGENTS.md **Codex-wait rule** (#524 — operator-
instituted after #518 merged mid-review; the rule prevented a real 11-test coverage regression
the same night), and the MCP #190/#191 audio-overflow arc (MCP PRs #192/#193/#195: reader-thread
split, capture-time stamping, milestone recovery with earliest-eligible cutoffs) → **v0.1.13
released** + agent pin/mirror bump (#538). Batch 2 (operator: "launch the five"; serial
be-signals track, PRs #540–#544): #531 flake→poll-until-condition, #526 unmount guard (+ the
React-18 finding: unmount-guard tests on local-state-only paths are PROVABLY vacuous — recorded
in recent-fixes), #539 overflow diagnostics in MicStatus/drawer, #533 tasting UX debt (+ Codex
caught the new completed-gate violating the batch's own freshness class → 5s live-only poll),
#537 mismatch-view field-protocol copy (3 fold rounds incl. a real P1: e-stop-first before the
launcher-restart step — the launcher force-kills without heat-off). 7 verified findings folded in
batch 2, zero dismissed, zero un-triaged threads across both batches. Deferred deliberately:
#525 (stale-session clear — needs its safety design pass), #530 (snapshot viewport story), #521
(tasting-gated), #396 (credits-gated), MCP#194 Pi-5 soak (hardware-gated). Roasts 13 (El
Salvador — first merged-stack validation; advisor fan actuation + joint drop 190 °C / 20.9 %)
and 14 (Sumatra — late FC at 186 °C, dev 15.1 %; operator steer → #521 RoR-aware decisive heat
cuts) logged same weekend; tastings pending.

**12 Jul 2026 (PM) — PAPER-RIGOUR BATCH COMPLETE: #495 CLOSED (3 parallel tracks, PRs
agent #508/#509/#510 + FC #64/#65).** Every pre-submission gate item is now committed, reviewed,
reproducible evidence: **McNemar p=0.0039 REPRODUCED exactly** from the committed bake-off
artifacts (`scripts/advisor_significance.py`, PR #508; Wilcoxon p=0.0098 explicitly marked
newly-computed — qa caught the retroactive-embellishment risk against the original D34 commit);
**FP discrepancy reconciled with forensics** (FC PR #64: README's "6 FP" scored a 13-min-stale
split — gitignored experiments/ was the systemic cause; the citable number is baseline_v5 int8
= 91.1 % P / 97.6 % R / F1 0.943 on the current 303-set); **int8 re-benchmarked on the deployed
checkpoint** (no quality loss — marginally ahead — ~2× latency); **RF+MFCC comparator** (FC PR
#65: pre-registered protocol, NOT competitive — F1 0.474, recall 42.9 % disqualifying; the
transparency check itself made reproducible after qa's catch); **plan-repo Dependabot triaged**
(all 30 alerts = Figma-sketch-only deps, dismissed not_used). **Bonus find: #507** — assigned
MCP#189, the engineer PROVED it wrong-premise (the agent's controller mirrors, never reset on
any drop/e-stop path, were the real source of roast-12's stale 91 % readout through cooling)
→ fixed via typed AppliedRoasterState adoption from the command's own result payload at all
five call sites (PRs #509+#510; safety review split the verdict with precision — e-stop paths
correct, drop paths failed closed on observability → Optional-return at one choke point;
Codex caught the out-of-range ValidationError escape post-merge, closed same-day). FC repo
process note: NO required status checks there — --auto merges instantly; lead merges manually
on verified green until the operator decides on protection. Next: paper WRITING (rigour done);
D89 Tier 2 ratification when wanted; #396 c1-vs-c3 A/B remains the one open experiment thread.

**12 Jul 2026 — D89 TIER-1 BATCH COMPLETE + D88 FLAGS PROMOTED (plan D90; PRs #501–#505).**
Tasting ratified the validation (taper cup 9/10, "like sugar" — the program's best-rated roast;
the 9/10-Jul cups "a bit flat" → El Durazno seed dev target 13→16 %). Shipped in order: **#497**
(advisor context carries ACTUATED heat/fan + loop-mode flag via a shared helper the actuation
gate also calls; Codex extension folded — all four offline builders populate the fields), **#498**
(advisor fan actuates in loop mode via COALESCED SINGLE-WRITER — pre-open safety review caught a
BLOCKER before the PR existed: two per-tick writers colliding on the command rate limit silently
dropped the advisor's fan exactly when heat moved; redesigned, re-verified by the same reviewer
instance; intended one-tick fan lag documented), **#499** (joint drop-window prompt + DTR window
[target ± drop_dev_margin_percent] from the SAME constant the drop-coherence guard enforces;
style NAME only — option A ruling on the #499 thread; 3 post-merge Codex prompt catches fixed in
#504 incl. the assembled-prompt CONTRADICTION class → new assemble-then-assert test class +
recent-fixes.md entry), **#505** (both D88 flags default-ON + launch-script `=0` opt-outs +
runbook + **the replay-pins-baseline invariant**: `build_replay_service` pins post-FC flags OFF
unless `use_live_post_fc_control=True` — without it the promoted guard default injected a
policy/ceiling_guard drop into a recorded 206 °C fixture, pre-empting its operator drop;
measured per-fixture, Playwright baselines unaffected). Next roast runs the merged stack BY
DEFAULT. Open on **#495**: paper-rigour items, the #499 offline prompt comparison (blocked on
the .env key refresh), plan-repo Dependabot triage. D89 Tier 2 needs its own ratification.

**11 Jul 2026 — D88 VALIDATION A/B PASSED + D89 MERGED-CONTROL DIRECTION RATIFIED.**
Roasts 11/12 (runs `d55b0fce` baseline / `edbe9a76` treatment, Guatemala El Durazno 2×250 g,
dev target 15 %): the D88 taper's first hardware run **held every structural property** — heat
anchored at its 65 % engagement value and NEVER rose (trace-verified benign: measured RoR
7.0→5.0 sat at/below the declining setpoint 7→4, so the never-add-heat ceiling was the binding
constraint; nothing to cut), the 196 °C guard stayed correctly silent, and the convergence
thesis validated: **treatment dropped 194 °C @ 13.4 % vs baseline 190 °C @ 15.0 %** (the
baseline's heat-0 over-brake stalled temp while DTR accrued — targets diverged; the taper kept
them together). Weights 215 g / 218 g. Both drops advisor-called (earlier-only authority).
**Both flags remain default OFF** — promotion + taper-constant tuning gate on the operator's
tasting (roasts 9–12). Same-day pre-roast tooling: **PR #496** (CEILING_GUARD launch toggle +
independent per-flag banner lines; pre-open qa caught the untested call-site wiring — mutation
kill verified). **Findings filed:** #497 (AdvisorContext carries NO actuated heat/fan — the
advisor reasoned from an imagined heat-0 in loop mode), #498 (loop-mode fan stayed pinned 40 by
D88(5) design; operator steer = dynamic fan up to 100 %), #499 (drop decisions are
first-past-the-post — both arms sacrificed one target, in opposite directions). **D89 ratified
(plan repo): merged post-FC control — Tier 1 division-by-lever via #497→#498→#499 in order;
Tier 2 bounded advisor nudge (±1.5 °C/min proposal) on the taper SETPOINT, never the actuator,
own ratification before code.** Next: operator tasting verdict → the Tier-1 batch. Also this
session: conference research pack DONE (blog-sources/24-*, 109 verified citations + grounded
method inventory; pre-submission gate = #495); tracking issue **#495** holds all remaining
rigour tasks. Memory `roast11-12-d88-validation-ab`.

**9–10 Jul 2026 (overnight) — AUTONOMOUS BATCH COMPLETE: 7 PRs merged, the roast-night
findings all actioned. #405 REWORKED per D88 (both flags OFF), #484 fixed with real-child tests,
the config-UI trio closed.** One lead + 4 worktree tracks + a persistent review roster; operator
away (MCP release approval delegated — none needed).

- **#405 rework (PRs #490/#493, plan D88 — supersedes D83's law):** trace analysis of the A/B
  (`docs/analysis/2026-07-09-roast9-10-postfc-ab.md`, PR #487) measured the flaw exactly — the
  fixed 8.0 target sat ABOVE the measured 6.1 engagement RoR; the loop actuated 72→91 % from the
  FIRST post-FC tick while the advisor said 0; ALL verdicts ALLOW (a control-law gap, not a safety
  gap). **Corrected record: roast 2's drop was ADVISOR-triggered at 194 °C / 16.51 % — the
  earlier-only authority WORKED and ended the runaway.** The D88 law (safety-reviewer ratified
  with 7 amendments, then verified the implementation incl. mutation tests): setpoint tapers from
  the MEASURED engagement RoR (clamped [end, start-max]) down to 4.0 over 90 s; output can NEVER
  exceed heat-at-engagement (the 1 % anti-stall floor wins); taper clock on the actuation clock
  with gap-resume dt capped (a Codex catch — the integrator was also exposed); PLUS a DECOUPLED
  196 °C ceiling-guard drop on its OWN flag (fires regardless of the loop flag and after
  recovery-resume; the first cross-section AppConfig validator; typed `DropReason`). **Both flags
  default OFF — the flip is the operator's conscious decision at the validation roast (D88/A2).**
- **#484 fixed (PR #492):** the stdio session lives in ONE owner task (respawn = a request, never a
  cross-task teardown); the fail-closed surface covers EVERY exit — wedged-timeout, raising aclose
  (a safety-reviewer-DISPROVEN "unreachable" pragma → policy: force-terminate +
  `stop_unconfirmed=True`), cancelled stop (mark-then-re-raise), startup-abort overrun. NEW
  real-child (mock-driver) respawn suite incl. the exact operator repro — both tests fail pre-fix.
  The fake-only respawn coverage gap that let the crash through is closed.
- **Config-UI trio closed:** #483 (PR #486 — save rebaselines from the PUT response; + 2 Codex race
  fixes: disable-while-pending, cancelQueries-before-setQueryData), #482 (PR #491 — inherit fields
  show the SOURCE-yaml value "Inherit from yaml (audio)", never a bogus "Disabled"/"0";
  restore-to-yaml; shared resolver so the GET + spawn paths can't drift; ui-reviewer drove the UI
  to confirm the scare dead).
- **Review-system ledger:** Codex 7 real catches (2 save races, sibling-pressure on a pragma, the
  taper gap-swallow incl. the integrator, 3 lifecycle-cancellation bugs) — every one in code the
  other lenses had passed. safety-reviewer EMPIRICALLY disproved a second false "unreachable"
  pragma (the night's recurring class: 4 comments/docstrings-that-LIE caught + fixed). qa
  mutation-testing killed 4 weak tests. **Incident:** a reviewer's `git checkout --` wiped
  uncommitted work in a shared worktree → recovered from its captured diff + author line-by-line
  verification → the worktree runbook now mandates lead safety-commits before reviews + a
  cp-snapshot mutation protocol (no tree-mutating git in shared worktrees). **pr-preflight
  refined:** the coverage check now runs `--cov-branch` (#492's patch failure was 3 diff
  branch-partials that line-coverage missed).
- **Next:** the beans (ratings feed the corpus + the taste verdict); the NEXT supervised roast
  validates D88 (flip taper + ceiling-guard consciously, re-A/B); then #323/#380 tuning. E11/E12
  remain the post-validation arc.

---

**9 Jul 2026 (evening) — FIRST SUPERVISED HARDWARE A/B of #405. The A/B did its job: it
CAUGHT A REAL #405 DESIGN FLAW. #460 STAYS OFF (plan D87).** Guatemala El Durazno (White Honey),
2×250 g, baseline (advisor-driven) vs #405 deterministic post-FC loop.
- **Roast 1 baseline (#405 OFF, `bf85c77a`):** clean, on-target — drop 189 °C, **DTR 13.6 %**, advisor
  ramped fan + called the drop at 189/13.1 %.
- **Roast 2 #405 ON (`a4299aea`):** the flaw. Post-FC RoR declined to ~5 °C/min; the loop's fixed
  ~8 °C/min target made it **crank heat to 89 %** to chase the band → bean racing the 196 ceiling →
  **potential overroast**. The advisor CORRECTLY wanted heat 0 (brake) but was overridden. Operator
  caught it + manually dropped ~193. **Both extremes fail** (loop over-heats / a hard-0 advisor
  over-brakes) → **post-FC needs a DECLINING-RoR taper + a hard ceiling-guard drop** (drop on bean ≥
  ceiling regardless of dev %). Plan **D87** supersedes D83's fixed-band; #405 has the full brief.
- **Big validation night:** ambient probe end-to-end (Yocto → MCP → agent → **live UI triad** + on
  both roast_run rows), the Guatemala seed, `POST_FC_LOOP=1` toggle + banner, accurate T0, weight
  entry, dual-mic recording — all proven on real hardware in one session.
- **Bugs surfaced live:** **#484 (HIGH)** — changing a `/config` device setting MID-SESSION crashes
  the app (the respawn's anyio cancel-scope bug on the real stdio child; only tested vs a fake MCP
  before). Workaround: set config then RESTART, never mid-session. Plus **#482/#483** (config UI
  inherit-render + stuck save-warning). Ratings pending (taste tomorrow) → full trace+taste A/B then.
- **Next priorities:** (1) rework #405 post-FC (declining-RoR taper + ceiling-guard) → then re-A/B;
  (2) fix #484; (3) #482/#483. Memory `roast9-10-postfc-ab-hardware`.

---

**9 Jul 2026 (daytime) — CONFIG-SCREEN audit → 2 gaps closed (#473/#474 merged), 1 filed (#475).**
Operator asked: is `/config` functional, where's the link, are temp-sensor settings exposed? Audit
(read-only investigation): **functional YES** for its scope (real GET/PUT round-trip, safety
read-only, applies-next-roast via MCP respawn, strong component tests); **link = NONE** (URL-only —
no home tile, no nav link); **temp-sensor = NOT exposed** (ambient shipped after the Config UI, so
`ambient.mode`/`device`/`poll` had zero representation in the config model/overlay/schema). Shipped:
**#473** (Settings home tile + nav link — the screen was built but unreachable; the "data-complete is
not done / last-mile" class, memory `data-complete-is-not-done-last-mile`) + **#474** (ambient/
temp-sensor mode/device/poll editable in `/config`, extends the D78/D80 MCP-device pattern 1:1 —
tri-state inherit, passthrough-merge overlay matching the MCP `AmbientConfig` keys, applies next-roast
via respawn). Both `qa`-PASS pre-open, merged CLEAN. **#475** (config Playwright e2e) filed, low-pri
Todo. Context: a GitHub Actions `pull_request`-trigger outage mid-session blocked CI for ~1h (repo
workflows didn't fire, only managed CodeQL) — the #472 registry PR needed a one-off operator
admin-override (enforce_admins toggled + RESTORED); CI recovered and #473/#474 merged normally. See
memory `baseline-regen-skip-ci-retrigger` for the `[skip ci]` re-trigger gotcha.

---

**8 Jul 2026 — AMBIENT-UI SHIPPED (#464 + follow-ups #467/#463, D86) + an AUTONOMOUS
HOUSEKEEPING BATCH. Everything not gated on the hardware roast is now done and consistent across all
three repos.** Two threads this session:

- **Ambient probe now SHOWN in the UI (#464/D86 — closed) + both follow-ups closed.** #342 captured/
  stored the triad and exposed it on `RoastDetail`/`RoastSummary`, but the frontend rendered none of
  it (grep of `web/src` = zero refs) and it was deliberately off the SSE frame (D85 — corpus-only).
  Operator asked "are we showing this when roasting?" → we weren't. **D86 revises D85's SSE-exclusion
  point** (operator chose live=latest, option A): the readout rides the SSE telemetry frame, mirroring
  `mic_status` 1:1 — **no MCP change** (the MCP already ~30s-caches + reports `ambient_status`; the
  agent already mirrors it per tick). Shipped: **#466** (BE — `project_live_ambient` → `RoastTelemetry`
  → `TelemetryEventData`, built in api.py not the controller → no safety surface) + **#468** (FE —
  live "Room" readout on the dashboard, charge-time card on detail, history column; null→"—"). Two
  follow-ups also DONE: **#467** (replay SYNTHESIZES a representative ambient — 21/45/1013 via
  `_synthesized_ambient`, mirroring `_synthesized_mic_status`, since exports carry no ambient — so
  `dashboard-live` + demos show real values not "—") and **#463** (explicit `ambient_captured`
  store-V10 latch replaces the `temp IS NOT NULL` inference so a status=ok-with-null-temp capture
  never re-fires post-restart). Review roster earned its keep: `qa` caught the #241 "fixtures test
  nothing" anti-pattern + the baseline-regen Playwright run caught a testid-on-container bug (unit
  tests don't run `.spec.ts`) + Codex caught a `formatAmbientCell` non-finite gap and a
  `.playwright-mcp/` artifact sweep-in. CI-plumbing lesson captured: the `web-snapshots-update`
  `[skip ci]` re-trigger trap (memory `baseline-regen-skip-ci-retrigger`).
- **Cross-repo autonomous batch (sibling repos, all merged):** `coffee-first-crack-detection` went
  from ZERO CI to full CI (#57 gates + torch-free-import guard, #59 ruff/format/pyright cleanup +
  wire), gained `record_mics.py` streaming disk writes + verify (#49), an HF card/Space **sync
  workflow** (#34 — secret-gated; operator added `HF_TOKEN`, so it's LIVE and validated end-to-end on
  a real card change), and a **model-card correctness fix** (#63 — Pi/ONNX examples updated to the
  D27 torch-free API, proven runnable; an INT8-parity overclaim corrected: the mel-diff test proves
  FRONT-END equivalence, not full/quantized-model parity). #55 precision analysis posted (the "4 FP"
  headline is unreproducible from committed data; saved matrices show 5–6; the `pi_inference` 0.90 +
  confirmation gate is the likely near-free fix; sweep on request). `coffee-roaster-mcp` gained the
  pre-open logic-churn size-check discipline (#187/#188).

**Unchanged:** the **supervised hardware roast** is still the one high-leverage unlock — it flips on
the #405 post-FC RoR loop (#460) and lights up #323 (ceiling-drop) + #380 (FC-lag, deferred) tuning.
MCP #157 (D27 Phase 2) needs a Pi 5. #396 (advisor A/B) is available on request (paid).

---

**7 Jul 2026 — #342 AMBIENT PROBE SHIPPED, both repos, hardware-validated. The Yoctopuce
Yocto-Meteo-V2-C (temp/humidity/pressure) is now captured per-roast as corpus metadata. On the
operator's re-raised architecture question the integration home moved from agent-direct to
MCP-OWNED (plan D85 revises D60) — the MCP owns the roaster rig's other USB sensor (the FC mic), so
ambient follows the same pattern and the agent stays hardware-free.** Two-repo build, both merged:

- **coffee-roaster-mcp 0.1.12 (PR #186, PUBLISHED to PyPI + MCP Registry)** — reads the Yocto-Meteo
  over USB (new `yoctopuce` dep, lazy-loaded), fail-soft `AmbientSessionRuntime` (absent/erroring
  probe → `unavailable`, never blocks a roast) with a staleness cache (USB read ≤ once per
  `poll_interval_seconds`, default 30 s, never on the 1 Hz state read), exposing the triad as
  `ambient_status` on `get_roast_state` — mirroring the FC-mic pipeline, riding existing state (no
  new tool). Default `mode: disabled` ⇒ zero change for existing configs. 31 tests, qa PASS.
- **roastpilot-agent (#342, PR #461, merged `699883b`)** — `AmbientStatus(MCPMirror)` (byte-for-byte
  the MCP dataclass) + pin bump 0.1.11→0.1.12; `roast_run` schema V9 (3 nullable columns, outside the
  completion-immutability trigger); capture-at-charge via `_persist_ambient_if_charged` (a fail-soft,
  once-latched, restart-latch-restored sibling of `_persist_t0_if_charged` — reads the already-mirrored
  raw MCP state, **no controller/safety surface**); optional fields on RoastDetail/RoastSummary.
  mcp-contract-checker + qa + Claude-review all PASS.

**Hardware-validated end-to-end** against the plugged-in probe through the real production factory
path: **29.7 °C / 41.2 % / 1008.3 hPa**. **To enable on the next roast:** set `ambient.mode: yoctopuce`
in the MCP yaml (see `docs/examples/coffee-roaster-mcp.known-good.yaml`); the final live-roast
confirmation (agent spawns MCP mode=yoctopuce → charge → triad on the `roast_run`) happens naturally
at the next supervised roast — non-blocking, default-off corpus metadata. Two noted non-blocking
follow-ups: `ambient_captured` derives from `temp IS NOT NULL` (a status=ok-with-null-temp is not
constructible per the MCP contract); the plan §2 "13-tool" baseline is stale (14 since 0.1.9). **This
does not change #405 — the enable-flip (#460) still awaits its supervised hardware roast.**

---

**2 Jul 2026 — #405 POST-FC CONTROL REDESIGN: BUILD COMPLETE, behind a flag (default OFF).
All four slices merged; the only remaining step is the ENABLE-FLIP, which is gated on a supervised
hardware roast. Design is plan-repo D82/D83/D84.** (registry synced 7 Jul.) #405 replaces the
advisor-driven post-FC brake (which over-cut in roasts 7/8 → under-temp drops) with a deterministic
post-FC control regime, all gated behind `controller.post_first_crack_control.enabled` (**default
`False` = byte-for-byte today's fully-advisor post-FC — nothing is live**). What merged to `main`:

- **Slice A (#455)** — `RoastStyle` roast-style vocabulary (plain `Enum` LIGHT/MEDIUM/DARK →
  drop_temp_c/dtr_target seeds; optional `roast_style` profile field). Additive, back-compat.
- **Slice B1 (#456)** — the pure PI RoR-target controller (`post_fc_control.py`): EMA-smoothed RoR,
  deadband, conditional-integration anti-windup, bumpless-transfer reset, clamp `[floor≥1, ceiling]`
  (crash-to-0 structurally impossible), deterministic (dt passed in). INERT until B2.
- **Slice B2 (#457)** — wires the loop into the DEVELOPMENT tick: the controller owns heat (PI loop) +
  fan (pinned), the advisor's post-FC levers are gated off when the loop is active (`should_drop`
  still honored), safety box floor/target built FROM the actuated PI output (#412 told==enforced),
  loop state advances only on an actually-executed write, bumpless `reset()` at the true FC edge.
- **Slice C (#458)** — the deterministic drop anchor: fires `drop_beans` when
  `bean_temp ≥ target_drop_temp_c AND system_dev% ≥ target_development_percent` (the SYSTEM
  development %, never the advisor's claimed number), gated behind the same flag+engaged bundle.
  Precedence (D84): the profile's EXPLICIT drop targets are authoritative; `roast_style` is a UI
  seed/fallback, so existing profiles are unchanged. LLM-earlier-only: the advisor `should_drop` +
  #313 coherence path is the earlier window; the anchor caps the drop at target, so the LLM can only
  pull the drop earlier, never delay.

**Remaining (the sole open #405 work): the ENABLE-FLIP** — flip `post_first_crack_control.enabled`
default → `True` and tune the conservative PI gains (kp 3.0 / ki 0.1 / target 8 °C·min⁻¹ / floor 25 /
fan 40) on real thermal response. **Gated on a supervised hardware roast** — a replay/bake-off cannot
validate a closed loop that changes the trajectory (D34/D35a), so hardware is the tuning + sign-off
gate. Tracked as its own issue; #405 stays **In Progress** until the flip lands and validates. Route
the flip PR through safety-reviewer (Opus) + the full roster. A non-blocking follow-up noted on #457:
under a misconfigured `min_seconds_between_commands > control_interval_seconds` the loop retries +
re-persists a REJECT every 1 s (DB-write volume only, not reachable with defaults).

**Process note — the layered review earned its keep:** the independent roster caught a real
control-path bug on 3 of the 4 slices, each the told≠enforced/#412 class, all fixed pre-merge, each
missed by the *other* lenses (B1: safety-reviewer fuzzed a mislabeled `# pragma: no cover`; B2:
safety-reviewer caught a resume-edge phantom seed + false-invariant docstring; B2: **Codex** caught an
actuator-failure phantom advance that safety-reviewer + qa + sim + Claude-review all missed). Run the
same full roster on the enable-flip (the riskiest step). **This does not change other priorities.**

---

**1 Jul 2026 — TIER-1 AUTONOMOUS FIX BATCH COMPLETE. All 7 follow-up issues merged
(#404, #439, #426, #423, #412, #409, #443) across two parallel tracks — config cluster (Track A)
and live-view (Track B) — each in its own git worktree, lead-plus-subagents.** One PR per issue,
domain reviewer + qa run on the branch BEFORE opening (shift-left), codex advisory-but-triaged
post-open. What merged:

- **#404 (PR #444)** — T0 chart marker anchors to the telemetry-recovered charge origin
  (`elapsed − charge_elapsed`), not the detection-fire frame; fixes the roast-7/8 wrong-position bug.
- **#439 (PR #445)** — `/config` `mcp_device` tri-state inherit/override (null = keep hand-authored
  yaml / value = override); fixes boolean null→off collapse, un-clearable overrides, blank-driver
  writing `driver:""`. Codex caught 2 real P2s post-open (override unclearable on device-enumeration
  error; blank-`""`→yaml crash class on `serial_port`/`audio_input_device`, same class on the API surface).
- **#426 (PR #447)** — a saved-file value no longer shadows a top-level JSON-section env var
  (`ROASTPILOT_ADVISOR='{...}'`); PER-FIELD injection so a PARTIAL blob keeps the other saved fields
  (qa caught the whole-section-skip regression pre-open; codex caught uppercase-key + nested-blob P2s).
- **#423 (PR #446)** — `/live` is the single live-roast home (control view → sticky last-roast summary
  on finalise, NOT snap-to-start) and `/` collapses to a pure launcher (revises #403 → plan **D81**).
  Codex caught 4 real finished-view data-flow P2s (health not refetched on completion so the summary
  never triggered; "Roast complete" shown for FAULTED runs; stale in-progress snapshot; stats from
  lossy downsampled telemetry) — all folded to drive the view from the terminal server-outcome record.
- **#412 (PR #448)** — deterministic deadband+slew damping for the #386 adaptive-trim thrash; opt-in,
  OFF by default (byte-for-byte the fixed 65% cut). **KEYSTONE / control-path**: the first cut bounded
  only the RETURNED trim value; codex caught (and the Opus safety-reviewer CONFIRMED on re-examination)
  that the ACTUATED roaster command was NOT bounded — the safety box floor was built from the undamped
  target (clamped the damped value back UP on the heat-up leg, 12pp jump) and state advanced on
  rate-limited/rejected ticks (2×slew between real commands). Reworked to feed the damped depth into the
  box floor+target and advance state only after an accepted write; tests now assert on the actuated MCP
  command stream. qa AND the first safety pass both missed it because the tests asserted the returned
  value — the layered/independent review is what caught it.
- **#409 (PR #449)** — turning-point (post-charge bean-temp minimum) landmark event + chart marker,
  mirroring drying_end (new `RoastEventKind.TURNING_POINT`, store schema V8 with a data-preservation
  test, live + detail markers, FE contract parity same PR). Observability-only, threshold OUT of
  `/config`. Codex caught 3 clock/correctness P2s (marker one tick early — the same class as the #404
  T0 fix, reintroduced; timeline showing the debounce-relative clock; false landmark on first-sample-≥0
  RoR) — all folded (payload-anchored marker, charge-referenced timeline clock, negative-RoR witness gate).
- **#443 (PR #450)** — exposes the #412 damping knobs (deadband/slew) in the `/config` Late-Maillard
  Trim category (revealed when adaptive depth is on); removes the "not in schema" note. Server enforces
  the `deadband < slew` cross-field constraint (422 + hint).

**Process notes:** Codex earned its seat hard — it caught real defects on nearly every PR that qa +
the Opus domain reviewers missed, most notably the #412 actuated-command control bug. Independent
triage held throughout (author never self-adjudicated; the lead + safety-reviewer + codex as separate
lenses). One process slip (a teammate started the #443 dependency early, causing a worktree branch
switch mid-review) was caught and untangled with zero work lost. Shift-left worked: most rework was
folded pre-open; the post-open rework that remained was healthy (real codex catches). **This does not
change roast priorities — #405 (deterministic post-FC heat floor) remains the top control priority.**

---

**30 Jun 2026 — CONFIG UI (#413) IS DONE. The device-selection UI shipped and saved
device/hardware config now applies next-roast; the Config UI epic is complete.** A second
lead-plus-subagents session closed out the remaining PR3 + S4 work (the block below was the
"functionally complete for the agent-settings path" state; device selection + hardware
apply-next-roast were still pending then). Nine PRs merged this session:

- **#433 (#431)** — respawn the MCP child when saved `mcp_device` config changes, so DEVICE/hardware
  config (serial port, driver, audio input, recording, FC detection) applies next-roast via a safe
  **between-roasts** respawn (under `_start_lock`, behind the active-run guard; **never** auto-resumes
  heat/fan). Independent safety-reviewer PASS — but **Codex then caught two real P1s the Opus safety
  review passed**: a stale force-terminate hook that would SIGKILL a recycled pid after a respawn, and
  an unconfirmed-stop being masked. Both fixed + re-verified. Closes #431.
- **#434 / #435 / #436 / #437 (#419 PR3)** — DeviceSelect (single) + `/api/config/devices` wiring,
  DeviceMultiSelect (recording devices), the env-override badge, and the Hardware/Audio/First-Crack
  category panels + mic-test "not available in M1" placeholder. Backend-enumerated dropdowns (never
  free-text), wired to `mcp_device` via PUT. **#419 closed.**
- **#438** — device endpoint emits the audio device **NAME** (not the sounddevice index) as the
  selectable value, so a picked mic saves the name substring the MCP yaml matches (Codex P2 catch).
- **#440 / #441 (#421 S4)** — a11y (arrow-key listbox nav + trigger accessible-name + open-to-list
  focus), group subheadings, category reorder, responsive `<900px` (outer + per-row single-column),
  `valuesEqual` array dirty-guard, help-copy accuracy. **#421 closed.**

**Deferred follow-up filed: #439** — the `mcp_device` tri-state inherit/override semantics
(null = keep the hand-authored MCP yaml / value = override) are not yet modelled in the UI (booleans
collapse null→off; can't clear an override back to inherit; blank `roaster_driver` → `driver:""`).
All non-safety; device selection itself works. Earlier-deferred follow-ups still open: **#426**
(top-level-JSON env shadow), **#423** (sticky `/live` summary), an on-demand mic-test backend sample.

**Process notes (this session):** the layered review kept earning its keep — Codex caught P1 safety
bugs no other lens did, and `qa` caught real test-quality + a11y gaps (a malformed `checkbox`-in-`listbox`
role nesting; smoke-tests-masquerading-as-behaviour). Ran FE + BE tracks in parallel via **explicit
git worktrees** (one per track, per the runbook) after an initial shared-checkout collision was caught
and untangled with no work lost. **This does not change roast priorities — #405 (deterministic post-FC
heat floor) remains the top control priority.**

---

**30 Jun 2026 — CONFIG UI (#413) FUNCTIONALLY COMPLETE for the agent-settings path. The agent now owns one unified
config and renders the MCP yaml from it (D76/D78), and saved settings drive the next roast. Plan
decision D79 (`roastpilot-plan` `fb59c10`).** A single long lead-plus-subagents session built the
operator's settings surface end to end. Seven PRs on `main`:

- **#422** routing shell — reload-safe `/live` + home launcher + `/config` route (also fixed the
  roast-7 reload-loses-the-live-roast bug). **Closes #403.**
- **#424 / #425 / #427 (S1)** — unified config model + env-overrides-file persistence + per-field
  metadata; `GET`/`PUT /api/config` (PUT excludes safety); read-only `/api/config/devices`
  (agent-direct `pyserial` + `sounddevice`). Two Opus-safety BLOCKERS caught + fixed in #424 (a
  `Safety:` casing bypass + a 3-field coverage hole → a wholesale `ROASTPILOT_SAFETY__` prefix skip).
- **#429 (S3)** — MCP-yaml passthrough-merge + `mcp_device` through `/api/config` + apply-on-respawn;
  preserves the pinned model `revision` / `onnx_threads` / profile **by construction**.
- **#430** — reload `load_app_config()` at `start_roast` so AGENT settings (advisor model/prompt,
  pre-FC levers, trim) apply next-roast (the D78 apply-next-roast guarantee).
- **#428 (S2)** — the `/config` view: category rail + per-field validation + save model; Safety read-only.

**Apply-next-roast is SPLIT:** AGENT config applies next-roast now (#430); DEVICE config (serial/audio/FC
→ MCP yaml) still needs an MCP respawn → **DEFERRED to #431.** **Slice status:** S1 (#418) ✅ closed ·
S3 (#420) ✅ closed · reload (#430) ✅ · S2 view (#428) ✅. **REMAINING:** S2 **PR3** (env badges + device
dropdowns + the Hardware/Audio/FC categories now backed by #429 + a mic-test "not available in M1"
placeholder, under **#419**) and **S4** polish (**#421**). Other deferred follow-ups: **#426**
(top-level-JSON env shadow), **#423** (sticky `/live` summary), an on-demand mic-test backend sample
endpoint.

**Governance — Codex earned its review seat (reverses the 15-Jun D37 disable).** Re-enabled 30 Jun, and
on its first real outing it caught a run of bugs the Opus safety-reviewer (PASSed twice), the contract
checker, and the author all missed: a roast-breaking render-source regression (a normal `roast-live.sh`
roast would spawn the MCP on defaults, dropping the Hottop config), a credential-redirection hole, a
cross-request `os.environ` mutation, and the apply-next-roast gap itself. **Operator decision (30 Jun): Codex is ADVISORY-BUT-TRIAGED, NOT a required gate — the
planned `review-gate` flip-on-BOTH-reviews wiring is CANCELLED** (its re-post-on-every-trigger
churn would deadlock conversation-resolution if its inline threads gated merge). Operating rule:
auto-reviews at PR creation, re-trigger with `codex review` only ONCE on the final commit **[SUPERSEDED 27 Jul 2026 by plan D142: Codex auto-reviews at the READY transition, not at creation; this line records the 30 Jun operating rule and is kept as history, see AGENTS.md for the current one]**; the lead
verifies each finding vs current code, folds the real ones, resolves the stale re-posts by hand
(D23 — author never self-triages). AGENTS.md roster updated to match (this PR). Memories:
`agent-config-ui-story`, `claude-review-not-a-required-check`. **This does not change roast priorities —
#405 (deterministic post-FC heat floor) remains the top control priority; the block below is unchanged.**

---

**28 Jun 2026 — ROAST 8 + the c5/c6 control prompts. Roast 8 = the FIRST fully
autonomous LLM-driven drop on this stack that landed a proper roast. c5/c6 prompts merged
(selectable; c3 stays default). The deterministic post-FC heat floor (#405) is now the
ACTIVE PRIORITY (In Progress).** Plan decisions **D72/D73/D74** (`roastpilot-plan`).
What landed on `main` / happened tonight:

- **c5 prompt MERGED (#406; D72).** Post-FC heat-floor control-teaching ("keep the bean
  climbing"). Additive + selectable; **c3 stays the live default**. Refs #396.
- **c6 prompt MERGED (#407; D72).** c5 + an explicit heat-RECOVERY action ("if heat = 0 and
  the bean is below drop temp, RESTORE heat"). Additive + selectable; c3 stays default. Refs #396.
- **roast-live.sh banner MERGED (#408).** The runner now reads out the resolved advisor model
  + prompt, tagged ⚠ EXPERIMENT when non-default. Refs #396.
- **Bake-off (mini+c6 round; D73).** gpt-4o vs **gpt-4.1-mini** × c3/c4/c5/c6 × 3 Colombia +
  Artisan. **gpt-4.1-mini WINS the Artisan heat-fidelity reference** (heat-MAE ~18–22 vs gpt-4o
  ~30–40, ~2× closer; higher drop-F1; ~5× cheaper) — the EXACT metric D43/D69 pinned gpt-4o on.
  c6 recovers the post-FC floor (strong for mini, late for gpt-4o). **Pin NOT overturned** (the
  replay eval scores RECOVERY not PREVENTION; mini was never hardware-run until roast 8).
  Recommendation = add a **mini arm** (mini+c4 / mini+c6 vs gpt-4o+c1) to the #396 A/B. Commented on #396.
- **ROAST 8 (hardware, 28 Jun; D74) = FIRST FULLY AUTONOMOUS LLM-DRIVEN DROP that landed a
  proper roast.** Config = gpt-4.1-mini + c6 (the experiment), pre-FC trim fixed 65 %. The
  controller executed mini's `should_drop` through the safety box (operator did not touch the
  drop) at **bean 193 °C / DTR 21.1 % / RoR 3, t+13:01 from charge** — a solid slightly-developed
  medium for washed Colombia Huila, far better than roast 7's under-temp 188 °C / 16 %.
  **c6 hardware verdict: does NOT prevent the over-brake** (heat still crashed 40→0 one tick
  post-FC) **but DOES recover from it** (~30 s later, 0→30→40, fast enough the bean never
  stalled — roast 7 / gpt-4o+c3 never recovered). So c6 = a real improvement, but the wobble
  persists → **#405 (deterministic post-FC heat floor + LLM-drop-only) is the robust fix and is
  now the priority** (board: In Progress).
- **Filed: #409** — tag the turning point (post-charge bean-temp minimum) as a landmark event +
  chart marker, mirroring drying_end (open; board To Do). (Plan **D74**.)

**Open / next:** **#405** (deterministic post-FC redesign — TOP priority, carries the roast-8 +
c6 evidence), **#396** (the operator-gated prompt A/B — now wants a mini arm; do NOT close),
**#404** (T0 chart marker mis-anchored to the detection-fire point, not the backdated charge —
open; supersedes the #387 line), **#409** (turning-point landmark), **#386** (pre-FC adaptive-trim
thrash — already closed via #402's interim toggle / config-gated depth), **#342** (ambient probe),
**MCP E11-S3** (Pi soak), **#178** / **#179**.

---

**28 Jun 2026 (later) — BAKE-OFF RE-VALIDATION + ADVISOR/CORPUS CLOSEOUT. The post-FC pin HOLDS
(no re-pin), c4 added selectable (c3 stays default), the store corpus + finalists report shipped,
Colombia dev stepped to 16 %. #277 and #224 are CLOSED; the open follow-up is the operator-gated
#396 prompt A/B.** Plan decisions **D69/D70/D71** (`roastpilot-plan` `8b23178`). What landed on `main`
tonight (PRs #395 / #397 / #394):

- **#277 post-FC loop re-validation — DONE; the gpt-4o + c1 pin HOLDS (D69).** A fresh finalists
  bake-off (17 known-good mediums × 3 finalists, scored on the c3 live prompt;
  `docs/advisor/bakeoff-finalists-2026-06-28.md` + `docs/advisor/postfc-validation-2026-06-28.md`, shipped in #395)
  gave gemini-3.1-flash-lite the drop-F1 lead (0.931 vs gpt-4o 0.765 / 0.611 on the 6-roast screen)
  — but that gap is a **c1→c3 PROMPT confound, not a model verdict**: gpt-4o recovered to drop-F1
  0.833 on c1 (both c3 never-drops, artisan-01/-12, returned F1=1.0), and at TRACE level it stated
  the drop conditions (dev at target, bean at drop temp) then BRAKED (heat-0 + fan-up, the c3
  fan-brake) instead of dropping. The D43 pin's deciding axis was heat-magnitude fidelity (gpt-4o
  ≈7.5 pp on c1 vs gemini ≈22 pp), unchanged. **NO re-pin.** **grok-4.3 REMOVED from the finalist
  roster** (6.12 s median FC latency > the 2.5 s gate AND confidence > 1.0 on 3 ticks =
  `AdvisorUnsafeOutputError`); screen-coverage only (`finalist=False`).
- **c4 control prompt MERGED (#397; D70).** c4 = c3 + a brake-vs-drop decisiveness section (the
  fan-brake shapes the APPROACH while behind target; once IN the drop window, `should_drop=TRUE`,
  not more braking) — targeting the exact c3 overshoot D69 found. **Additive + selectable; `c3`
  STAYS the live default** (`AdvisorConfig.prompt_version` default `c3`). The **c1-vs-c3-vs-c4 A/B
  is #396** (operator-gated, full 17-roast set / all three prompts / one session) — **any
  prompt-default change is gated on #396**, no flip ships off this analysis alone.
- **#224 corpus — DONE.** Roasts 3–6 → replay fixtures (two-clock reconciliation + the
  `phase_changed`→cooling drop clock) + a labelled-corpus manifest
  (`docs/advisor/store-roast-corpus-manifest.json`); `store_to_fixture` v6+v7 compat. Shipped in #395.
- **Colombia Huila seed dev 13 → 16 % (#394; D71).** Auto-drop now has room to land ~192–193 °C; the
  195 °C ceiling is UNCHANGED (it caps bitter regardless). The planned de-risk step-up toward the
  bean's ~18 % research DTR, safe after roast 6 validated the full stack.

**Closed by this session:** #277 (post-FC loop re-validation — pin holds), #224 (consolidate roast
logs → labelled replay corpus). **Open follow-up:** **#396** — the operator-gated c1-vs-c3-vs-c4
prompt A/B that gates any prompt-default change. Everything else open before the next roast (roast 7)
is unchanged from the block below (#386 / #342 / MCP E11-S3 / #178 / #179).

---

**28 Jun 2026 — BEFORE-NEXT-ROAST BATCH SHIPPED. The two MCP releases + the agent batch all landed;
#387 re-diagnosed as a NON-BUG (T0 is correct); #134 validated by roast 6 → E11 unblocked. Roast 7
is ready. This supersedes every "P0 = run roast 4" / "0.1.10 bundle still open" framing below.** The
recording-flywheel + accuracy gaps from the roast-5/6 session are now closed on `main`; `coffee-roaster-mcp`
is pinned at **0.1.11** (`pyproject.toml:131`). What shipped tonight:

- **MCP 0.1.10 SHIPPED** (published — PyPI + MCP Registry): **#180** (numpy-vectorised WAV flush — the
  roast-5 recording overflow that starved FC detection, now 0.28 ms / 13× / byte-identical PCM16) +
  **#162** (per-request SDK log flood; fix = the guard reads `getEffectiveLevel() <= WARNING`, so it no
  longer no-ops before the SDK raises the level). Agent pin bumped 0.1.9 → 0.1.10 (#390).
- **MCP 0.1.11 SHIPPED** (published): **#181** (the recorder finalises at session **STOP**, not first
  crack → recordings now span charge→drop; auggie-confirmed the FC training pipeline `chunk_audio.py`
  slides across the FULL recording, so truncating at FC was discarding ~80 % of the **negative-class**
  training data) + **#178** (live in-session mic peak/RMS dBFS readout on the FC-status). Agent pin
  bumped 0.1.10 → 0.1.11 (#391).
- **Agent batch merged (PR #391):**
  - **#387 — RE-DIAGNOSED as NOT a bug; the T0-accuracy question is CLOSED.** The roast-6 store trace
    shows T0 is stamped at the turning point within ~2 s (sampling granularity), NOT ~11 s late. The
    earlier "~11 s late" was a **chart-read artifact** — the 170 °C *rising* crossing was misread as the
    turning point, vs the true 174 °C *peak* ~14 s later. Auggie-confirmed against `coffee-roaster-mcp`
    `session.py:1590-1630`: the MCP backdates `beans_added` to the running-max bean-temp peak;
    `auto_t0_drop_threshold_c` only controls detection latency / the backdate *delta*, NEVER the stamped
    origin. Resolution = a turning-point regression test + lowering the *example* threshold 25→15
    (robustness only; it does not move the origin). **The #174 T0 fix is correct.** (Plan **D66**.)
  - **#385** — store-backed per-origin recording `roast_num` (the counter syncs forward so a fallback
    can't collide).
  - **#388** — capture roasted weight + compute `weight_loss_percent`, an objective D42 corpus label
    alongside the operator rating; the API + FE reject `roasted > charge`. (Plan **D68**.)
- **#181 implements D65's recorder-lifecycle decouple** (recording spans the full roast; recorder
  lifecycle = the SESSION, not FC) — the negative-class-data rationale is recorded as plan **D67**.
- **#134 validated by roast 6** (auto-FC detection + advisor drop + full recording, supervised, clean
  light roast) → **E11 (Pi packaging) is unblocked** on the D28 hardware-roast gate. (E11's other gate,
  the D27 torch-free chain, is independent and unchanged.)

**Remaining OPEN before the next roast (roast 7):**
- **#386** — adaptive pre-FC trim DEPTH from curve / RoR / FC-ETA (keep it deterministic).
- **#342** — ambient probe (Yoctopuce Yocto-Meteo-V2-C, plan D60); agent-startable on probe arrival.
- **MCP E11-S3** — Pi 5 dual-mic + FC-detection CPU soak (the overflow bites harder on the Pi 5: RP1,
  `onnx_threads=2`, int8; #180 necessary but maybe not sufficient — logged in the E11 epic).
- **#178** — live mic peak/RMS levels validated at the next roast (shipped in 0.1.11; confirm on hardware).
- **#179** — pin pyright (unpinned caused 2 CI failures).

**Roast 7 readiness:** full charge→drop recordings (#181) + accurate T0 (#387 closed) + live mic levels
(#178) + roasted-weight/loss-% label (#388) + per-origin roast numbering (#385), all on `main` @ 0.1.11.

---

**27 Jun 2026 (later) — ROASTS 5 + 6 + MCP 0.1.9 + the recording-overflow saga. Roast 6 is the
FIRST FULL-STACK SUCCESS with auto-FC; roast 5 aborted on a recording regression, since fixed. All
agent work stays on `feature/134-roast4-colombia-huila-seed` (NO PR yet — still the roast branch).**
The session built the FC training-data flywheel onto live hardware and shook out the decoupling
invariant (D65) the hard way.

- **MCP 0.1.9 RELEASED** (operator-approved publish; PyPI + MCP Registry): **#175** (per-window FC
  confidence observability — `fc_window` log rows + a `first_crack_detection` summary) + **#176**
  (config-driven roast audio capture: mono + **multi-device "option A" = two INDEPENDENT USB-mic
  streams, NOT sample-locked** — research-confirmed fine for FC training; + a record-check CLI + the
  **14th tool `set_recording_metadata(origin, roast_num)`** + `record_mics`-compatible naming
  `mic{N}-{origin}-roast{N}.wav` + a session JSON).
- **Agent-side 0.1.9 integration DONE** (the local "task #9"), all on `feature/134`, safety-reviewer
  **PASS:** pin bump 0.1.8 → 0.1.9, the `mcp_client` mirror for the 14th tool, and
  `controller.start_run` now derives a deduped `recording_origin_slug` + a per-process `roast_num`
  and calls `set_recording_metadata` **BEFORE `start_roast_session`** (HARD ordering — after, the
  MCP silently falls back to no metadata). Live config gained a `recording` section (both mics @
  16 kHz, autocapture → `~/roasts/captures`).
- **ROAST 5 = ABORTED by a recording regression (coffee-roaster-mcp #180).** The multi-device
  capture's WAV flush packed each 16 k-sample block one-by-one via a `struct.pack` Python loop (GIL
  held ~3.6 ms) **inside the detector's capture-read worker AND the 2nd-mic thread** → stalled the
  detector read → **30 consecutive mic overflows → audio faulted, FC dead** → operator stopped
  pre-FC. **#180 FIXED tonight** (numpy-vectorised flush: 0.28 ms, 13×, byte-identical PCM16) on
  `feature/180-vectorise-recording-flush` (`fe1a9c6`), **editable-installed into the agent .venv**
  (operator's "local MCP release without CI") + **soak-validated** (2.5 min @ onnx_threads=8, both
  mics: max 1 consecutive overflow, no fault). Proper **0.1.10** PR/release still pending.
- **ROAST 6 = FULL-STACK SUCCESS.** Deterministic trim engaged (heat 100 → 65 at ~155 °C),
  **auto-FC detected on a real roast for the FIRST time** (R4 missed, R5 faulted), the advisor drove
  a clean dev%-gated drop (~190 °C / ~13.9 %, under the 195 ceiling, confidence 0.98), both mics
  captured. The lowered USB-PnP gain (operator set it after a clip-headroom concern) did NOT starve
  detection. **#134 flagged validated by roast 6** (recommend close → unblocks E11; operator's gate).
- **Open 0.1.10 bundle + follow-ups filed:** coffee-roaster-mcp **#180** (the flush fix, done,
  awaiting release) + **#181** (recorder lifecycle stops at FC — it is owned by the FC-detection
  pipeline → must capture the FULL roast) + **#162 REOPENED** (per-request log flood: the guard reads
  `getEffectiveLevel()` = inherited default WARNING at startup before the SDK's `.run()` sets INFO, so
  the guard skips; fix = guard on `.level`/NOTSET; **#173 closed as a dup**) + **#178** (live
  mic-levels check at roaster start) + **#179** (pin pyright — unpinned caused 2 CI failures). Agent:
  **#385** (store-backed roast_num), **#386** (adaptive pre-FC trim DEPTH from curve/RoR/FC-ETA — keep
  it deterministic), **#387** (T0 STILL ~11 s late after #174 — backdate not reaching the turning
  point; suspects: `auto_t0_drop_threshold_c=25` too coarse / MCP backdate short / agent delta),
  **#388** (capture roasted weight + compute weight-loss % as an objective D42 corpus label). **E11
  gained E11-S3** (Pi dual-mic + FC CPU soak — the overflow bites harder on the Pi 5: RP1,
  onnx_threads=2, int8; #180 necessary but maybe not sufficient).
- **Stale issues closed:** MCP #175 + #176 (shipped in 0.1.9), #173 (dup of #162).
- **Plan (source of truth):** the recording/training-data-capture architecture is **D65** (revises
  D64) — option A two-independent-mic streams + the best-effort-and-decoupled-from-the-FC-read-loop-
  AND-lifecycle invariant + the 0.1.10 bundle + the weight-loss-% label (#388).
- **Branch state:** `feature/134` now carries the 0.1.9 wiring (pin / mirror / `set_recording_metadata`
  ordering / `recording` config) **on top of** the prior roast-4 seed + #379 timeline fix + the E11-S3
  doc edit, and **still needs PR(s) to `main`** once the roast season pauses.

**27 Jun 2026 (later) — ROAST 4 IN PROGRESS. New bean (Colombia Huila) seeded + de-risked; one FE
bug found+fixed; two follow-ups filed. Work is on `feature/134-roast4-colombia-huila-seed` (NO PR
yet — operator's deliberate mode for the roast session).** Branch = 4 commits off `main`: Colombia
seed → dev 15→18 → dev 18→13 → #379 timeline fix.

- **Roast 4 bean = Colombia Excelso Huila (Washed)** (Redber GRE-COEX-BE250), seeded as the second
  built-in `BeanProfile` (`seed.py`, idempotent at `serve` startup). Charge 170–200, **drop 195**,
  250 g (1 kg / 4 batches), washed, pre-FC levers at config default.
- **Dev guide DE-RISKED to 13 %** for this first roast on the bean (operator). Research (our `.alog`
  corpus + a deep-research pass) put the *eventual* medium at **~18 % DTR** for a washed high-grown
  bean (Costa Rica analog 17.7 %; same-machine Roast Rebels Hottop page 19 %) — but for roast 1 the
  operator guides LIGHT (13 %) to avoid a dark roast, knowing audio FC lags ~30 s so true development
  runs longer than the number. Memory `per-origin-dtr-washed-highgrown`. **Priority: watch the
  AUTO-drop fire** (should land light ~188–193 before the 195 ceiling); **the un-gated manual drop is
  the backstop** (confirmed in code: `controller.py` — the #313 coherence guard gates only the advisor
  drop, never the operator DROP BEANS). Residual risk = the #323 guard-vs-ceiling hold on a fast
  (40 °C-ambient) roast.
- **Preflight done, all green:** Hottop serial present (`cu.usbserial-DN016OJ3`, was just powered off),
  USB-PnP mic present, real driver (not mock), FC audio, advisor **REACHABLE** (gpt-4o, key good —
  the attempt-1 trap avoided), Colombia profile loaded (dev 13 / drop 195).
- **Roast 3 rated 2★ "too dark / bitter"** by the operator (the D42 corpus label) — its detail page
  shows the overshoot live: 5× advisor-drop REJECT while the bean climbed 197→203 °C (the #323
  guard-vs-ceiling conflict). Direct evidence for why roast 4 is de-risked.

**Follow-ups filed this session (all sequenced POST-roast-4):**
- **#379 — detail Timeline milestone times blank — FIXED on-branch (`35fd2ff`, no PR).** Root cause:
  `EventTimeline.tsx` placed milestones via `event.payload.tick`, but controller milestone events
  (first_crack/run_completed/logs_exported) carry no tick — only `monotonic_seconds`. Fix rebases each
  event's monotonic to the T0 event's. FE-only, lint+typecheck+513 unit tests green. Detail Playwright
  baselines need regen at PR time. The Decision-trace `RECOMMENDED/EXECUTED = —/—` and pre-T0 `TIME = —`
  are **working-as-intended** (passive telemetry rows / pre-charge ticks), not bugs.
- **#380 — FC-lag offset → re-pointed to an MCP-config architecture.** Originally an agent-side dev%
  offset; operator's better framing: put it in `coffee-roaster-mcp` (single source of truth for FC
  timing, already onset-backdates via #337) as **optional config** (`first_crack.onset_offset_seconds`),
  MCP reports the corrected FC, the agent computes dev% from it, UI follows — no agent offset, no
  double-correction. Corrected dev% releases the auto-drop earlier ⇒ mitigates #323. **Revises D49/D57**
  (needs a plan D-number) + safety review; tune to roast-4 data first.
- **coffee-roaster-mcp #173 — console-flood regression.** The 1 Hz `CallToolRequest` INFO flood is back
  on 0.1.8: `quiet_sdk_per_request_log()` guards on `getEffectiveLevel() < WARNING` but runs *before*
  logging is configured, so the guard is False and it no-ops; the SDK then sets INFO. **Cosmetic only**
  (no roast/control/safety impact). Fix = unconditional `setLevel` (or post-`.run()`), 0.1.9 + pin bump.

**27 Jun 2026 — STATE SYNC (no code). `main` @ `92cdab3`; the autonomous/no-hardware backlog is
fully cleared and roast 4 (#134) is re-validated as the sole next operator gate.** Two housekeeping
items this session, no roaster behaviour touched:

- **#318 is CLOSED + merged** (the D59 read-out slice #374/#375/#376 landed) — the "Untouched: #318"
  lines in the 24 Jun / 22 Jun blocks below are SUPERSEDED; there is no open #318 work.
- **#342 ambient covariate — sensor decision synced across all surfaces (plan D60).** The operator
  ordered the **Yoctopuce Yocto-Meteo-V2-C USB probe** (in transit, 27 Jun); it supersedes the
  issue's original Home-Assistant-REST plan. Plan `D60` was already committed (`roastpilot-plan`
  `c3bad82`); this session re-synced the **#342 issue title + Integration section**, the
  `operator-decisions-318-342-176` memory, and this registry to match. **#342 becomes agent-startable
  the moment the probe arrives** — a single no-roast build (read the triad over USB at charge, fail
  soft to null, store on `roast_run`, add `yoctopuce` to `pyproject.toml`). NOT on the GitHub project
  board (project 5 tracks only a subset; #134 isn't on it either — board reconciliation is a separate
  operator call).

Everything else remains exactly as the 24 Jun block records: **roast 4 (#134) is the keystone gate**
(validates the #336 trim + c3 prompt + MCP 0.1.8 on hardware; gates E11/E12/#323/#228/#277/M2). The
config that roast 4 must validate is confirmed live on `main`: MCP pin `0.1.8` (`pyproject.toml:115`),
`late_maillard_trim` default 65 %/60 s/155 °C (`config.py` `LateMaillardTrim`, default fields ~L126–138), advisor `prompt_version="c3"`
(`config.py:479`). Operator prerequisite unchanged: a **fresh, non-expiring OpenRouter key** (the
13 Jun attempt-1 failure mode).
<!-- historical-evidence: begin -->
**[HISTORICAL — SUPERSEDED 6 Sep 2026 by the D-ToS-1 entry at the top of this
file.]**
Open operator action carried over: arm the `review-gate` required check (#159 /
D58).
<!-- historical-evidence: end -->

**24 Jun 2026 — PRE-ROAST-4 RELIABILITY + CLEANUP BATCH COMPLETE (the measured "after-v2"
PR-hygiene sample). The next gate remains the operator running roast 4.** Four issues closed as
lead/PM with engineer/reviewer teammates; every PR through `pr-preflight` (gates + self-critique +
the pre-open domain reviewer on the branch) and independent D23 triage (author never self-triages):

- **#212 — Ctrl-C hangs the server on a live roast — FIXED (PR #365, `f6c0c52`).** `MCPServerProcess.stop()`
  was an unbounded `_stack.aclose()` that could hang forever on a wedged MCP child (the thing that
  bit roast 3). Now bounded by `MCPConfig.stop_timeout_seconds` (10 s) via `asyncio.timeout`; on
  timeout it force-terminates the child process group (`os.killpg(SIGKILL)`; SDK spawns with
  `start_new_session=True` so pgid==pid) and sets a `stop_unconfirmed` seam. Teardown order
  unchanged — heat-off (`safe_shutdown_heat_off`, already bounded) still lands BEFORE `mcp.stop`.
  safety-reviewer PASS; a folded low turned out to be a real test-not-collected coverage gap.
- **#177 — harden the wedged-child shutdown — FIXED (PR #367, `2fc1d91`).** Single retry of the
  heat-off write on timeout before giving up (the first attempt's `CancelledError` propagates out
  before the FAULTED transition, so the retry hits a still-hot run); persist a 'stop unconfirmed'
  marker for BOTH signals — heat-off-unconfirmed and the force-killed child (`COMMAND_FAILED` reuse →
  no FE-contract change), making #212's flag *read* not dead code; multi-start reset of
  `_stop_unconfirmed` in `start()`. Markers are diagnosis-only — restart still enters
  `operator_recovery_required`. safety-reviewer PASS.
- **#159 — auto-merge-before-`claude-review` race — FIXED + plan D58 (PR #366, `12d14e1`).** A
  <!-- historical-evidence: begin -->
  **[HISTORICAL — SUPERSEDED 6 Sep 2026 by the D-ToS-1 entry at the top of this
  file.]**
  skip-aware `review-gate` commit-status workflow (pending on open → success-only/fail-closed when
  Claude Code Review completes; Dependabot + workflow-editing PRs auto-pass at stamp time).
  **Validated end-to-end on three real PRs this batch** (#366/#367/#368). **OPERATOR ACTION
  OUTSTANDING:** mark `review-gate` a REQUIRED status check on `main` to arm it (build gate + operator
  activates; the mechanism is inert until required). See plan D58.
  <!-- historical-evidence: end -->
- **#306 — per-tick MCP console flood — CLOSED via the MCP release lockstep.** Root cause is
  child-side (the MCP SDK's `mcp.server.lowlevel.server` per-request INFO, piped as raw stderr — the
  agent can't filter another process's logger), so NO agent code change. Fixed in
  **coffee-roaster-mcp#162 → v0.1.8** (raise that logger to WARNING only when more verbose, never
  lowering a stricter user setting — observability-only), RELEASED to PyPI + the MCP Registry
  (operator-approved publish); agent pin bumped 0.1.7 → 0.1.8 (PR #368, `4a4e03f`), mcp-contract-checker
  PASS (13-tool surface / 11 model mirrors / the #337 backdating fields all unchanged). Filed **#369**
  (non-blocking: the round-trip test skip-gate keys off the homebrew binary, not the venv-resolved one).

**PR-hygiene after-v2 sample (`--since 364`, n=3 logic PRs #365/#366/#367):** churn median **389**
(>800 **0%**), **avoidable churn = 0** (no rebase/CI-retrigger/flake/lint commits), **preventable
rework = 0%** — the 2 rework commits both HEALTHY (real Augment correctness catches the pre-open
review missed: the #365 force-terminate-hook re-raise + the #366 fail-closed flip). Lead 0.3 h
open→merge. v2 targets hit on this small sample; n=3 is not a trend (re-measure at n≥15). Honest
caveat: an independent post-open lens (Augment) still earned its keep twice; shift-left's biggest wins
are metric-blind (#306 resolved with zero agent code; the folded coverage gap). Memory
`pr-flow-improvement-experiment`.

**Still open / next:**
<!-- historical-evidence: begin -->
**[HISTORICAL — SUPERSEDED 6 Sep 2026 by the D-ToS-1 entry at the top of this
file.]**
**operator activates the `review-gate` required check (#159 / D58)**
<!-- historical-evidence: end -->
Everything else is OPERATOR-GATED — **roast 4 (#134)** + device SSE (#135), then the post-roast-4 sequence (#323
ceiling-override → #228 LAST → M2/D42). Untouched: #318. Nothing else agent-startable until roast 4.

**#300 — roast-data pipeline (D44) — DONE (store → labelled replay fixture).** The store-side
sibling of `alog_to_fixture.py`: `scripts/store_to_fixture.py` reads a completed roast out of the
agent SQLite store (read-only) and emits the same `roast.jsonl` + `summary.json` the bake-off scores,
mapping store event kinds → the three fixture kinds (`t0_detected`→`beans_added` /
`first_crack`→`first_crack_detected` / `run_completed`→`beans_dropped`). Adds the #300/D42 outcome
label on `summary.json` — `operator_rating` / `operator_notes` (from `roast_runs`) + a `degree`
(`core_medium` ≤195 / `soft_medium` (195,197] / `over` >197) from the shared `scripts/roast_degree.py`
helper, which `alog_to_fixture.py` now emits too (parity). Privacy invariant held: real stores are
never committed; the unit test builds a synthetic store via the store write API and asserts the
output parses via `bakeoff_replay.load_roast` with the label fields present. Registering a real
fixture into the bake-off set stays a LOCAL operator action (gitignored). Extends #224 (consolidation
half); feeds D42. Real roast-2/3 ingestion is a manual operator validation, not a committed test.

---

**23 Jun 2026 (later) — MCP v0.1.7 BACKDATING LOCKSTEP COMPLETE. The only remaining gate is the
operator running roast 4.** `coffee-roaster-mcp` **v0.1.7 released** (operator-approved publish): #169
(auto-T0 → turning point) + #170 (FC → crack onset) backdating, on PyPI + the MCP Registry.
The agent-side consumer **#337 merged (#362, `7f70fd1`; plan D57)**: bumps the pin 0.1.6 → 0.1.7 and
honours the backdated timestamps by subtracting the MCP-domain backdating *delta* from the agent's
receive clock (never the non-comparable absolute cross-process value), failing closed to receive-tick
when fields are absent/invalid. Independent D23 review caught that the author's "display-only"
self-assessment was wrong: the backdated clocks feed `_development_percent`, which the #313
drop-coherence guard reads → the advisor drop releases ~1-2 pp earlier on a truer dev% (fails safe;
the #327 trim's FC-ETA is charge-clock-independent, so the trim is unaffected). **OPERATOR-CONFIRMED
decision:** accept the ~1-2 pp-earlier release with `drop_dev_margin_percent` UNCHANGED at the 3 pp
default, and **RE-CHECK where the advisor drop releases on roast 4**, tuning the margin only if needed
(memory `roast4-drop-release-watch-337`). Reviews: safety not-blocking, mcp-contract-checker PASS,
claude-review no-blockers. This supersedes the "open/gated" framings for #169/#170/#337 below.

**23 Jun 2026 — ROAST-4 PREP CYCLE COMPLETE (first run under the new PR-hygiene discipline,
#356). Before-roast-4 reliability/readability shipped; one cleanup closed as superseded; the
DRYING_END landmark added end-to-end. The next gate is the operator running roast 4.** Worked the
post-roast-3 follow-up order as lead/PM with engineer teammates; every PR through `pr-preflight`
(gates + self-critique + domain reviewer on the branch) and independent triage (D23, the author
never self-triages):

- **#339 SSE Last-Event-ID resume — MERGED (#357, `b1155fd`).** Broadcaster ring buffer +
  replay-on-subscribe + endpoint Last-Event-ID header/query + a consumer-layer drain id-guard. The
  live SPA no longer drops fault/recovery/CLAMP events on reconnect. Memory `sse-resume-needs-consumer-id-guard`.
- **#344 centred Savitzky–Golay smoothing — MERGED (#358, `cc690e7`).** SG on bean + RoR,
  display-only, centred (no net lag), live-tail-to-raw fallback, fitted centre clamped to the
  window's raw range. Window pinned **21 s**, validated vs a roast-3 replay.
- **#346 freeze `_roast_elapsed_seconds` server-side — CLOSED as superseded by #330 (plan D56).**
  `elapsed_seconds` is one multi-purpose field (curve x-axis + persistence throttle + readout); a
  blanket server freeze regresses the cooling curve and stops cooling rows persisting (caught
  18→14 points pre-push). The readout-freeze belongs at the presentation layer, already shipped by
  #330. No code change. (Engineer caught the regression before opening a PR.)
- **#351 server DRYING_END signal + dry-end chart marker — COMPLETE (BE #359 `1d40733`, FE #360
  `ac0fcb3`).** Bean-temp threshold approach, validated against the operator's 47 .alog roasts (all
  47 carry a computed Dry-End temp, ~150 °C, median 149 / mean 150.5 / σ 4.9), pinned **150.0 °C**.
  BE: turning-point-gated first-cross latch pre-FC, `drying_end` SSE event + persisted timeline,
  deliberately NOT a RoastMilestone so it never reaches the advisor (observability-only). FE: the
  `dry_end` marker on both the live dashboard and the reload/detail path (placed from the server's
  own threshold cross against persisted telemetry). Independent qa caught a test-oracle coincidence
  + two coverage gaps before merge. Memories `artisan-roast-logs-dataset` (the DRY_BT validation),
  `event-kind-be-fe-contract-parity` (a backend event-kind change reds the FE contract gate).

**PR-hygiene "after" sample (this cycle = the measured after for the #356 experiment):** 3 logic
PRs, churn median 735→504, PRs >800 → 0 %, but >400 and the ~42 % review-fix share stayed flat —
the win is size *composition* + zero avoidable churn, plus the metric-blind catch (#346 closed
before any PR opened). Written up in blog post 17 + the `pr-flow-improvement-experiment` memory.

**Still open / next:** everything remaining is OPERATOR-GATED — roast 4 (#134) + device SSE (#135);
the `coffee-roaster-mcp` #169/#170 v0.1.7 backdating release (CI-green/review-clean, MERGEABLE) with
the agent **#337** (honour the backdated T0/FC timestamp) + the MCP pin bump **in lockstep**; then
the post-roast-4 sequence (#323 ceiling-override → #228 LAST → M2/D42). Untouched: #318. Nothing
else agent-startable until roast 4.

---

**22 Jun 2026 — POST-ROAST-3 BACKLOG CLEARED (15 PRs merged; agent-team session). The
P0 deterministic trim, the full control+safety serial, the chart sub-track, and the
independent FE are all DONE. Roast 4 (supervised validation of the trim + c3) is the
next operator gate.** A large autonomous agent-team session cleared the operator's
pre-triaged post-roast-3 backlog. State recorded:

- **P0 deterministic anticipatory heat trim SHIPPED + ENABLED (#336/#327).** Late-Maillard
  → FC trim, **65 % / 60 s / 155 °C** defaults (operator-approved), hysteresis latch, fails
  closed to the flat deterministic floor; a NaN-latch bug was caught pre-merge.
  **safety-reviewer PASS ×4.** Shipped **enabled** for roast-4 supervised validation — this
  is the fix for the roast-3 overshoot (D46). #327 is now CLOSED.
- **Control + safety serial — DONE:** #343/#210 (DROP BEANS allowed from faulted — dump beans
  off a hot drum), #348/#332 (acknowledge_fault latency — FAULT-latched wedged-child re-read
  no longer starves the action queue), #350/#331 (auto-finalize a stale prior-session faulted
  run on restart, no longer strands boot; safety-reviewer endorsed #331 auto-finalize-over-surface),
  #349/#328 (**c3 control prompt** — fan as an active post-FC brake; **c3 is now the live
  default for roast 4**, advisory-only).
- **Chart sub-track — DONE:** #334/#326 (chart x-axis + cursor = charge-referenced ROAST TIME,
  preheat negative), #341/#307 (live-chart UX: temp auto-range + hysteresis so no clip/collapse,
  RoR fixed, heat/fan as a subordinate overlay, charge-band in frame), #352/#309 (chart event
  markers — charge/T0, FC, drop, cooling; all server-sourced), #353/#325 (advisory-history rows
  show roast-time + bean-temp).
- **Independent FE — DONE:** #335/#324 (home/menu landing hub + persistent nav + state-aware `/`),
  #347/#315 (bean-profile product/source URL + hardened validation), #345/#330 (preheat clock
  freezes on a terminal/fault phase), #354/#329 (restored/reloaded fault renders ACKNOWLEDGE from
  the hydrated snapshot).
- **e2e reliability — DONE:** #340/#338 (lossless e2e settle barrier + idempotent replay stepping —
  the flaky-gate fix that unblocked the merge pipeline).

**Operator decisions captured this session:** trim defaults 65 %/60 s/155 °C shipped ENABLED for
roast-4 supervised validation (operator-approved); **c3 prompt is the live default** (operator
flagged); **centred Savitzky-Golay chosen for chart smoothing** (#344 — approved, not yet built);
#331 auto-finalize-over-surface (safety-reviewer endorsed). Two operator-facing semantics notes,
both safety-PASS'd: (a) **#348** — acknowledging a fault while the bean is still above the hard
ceiling FINALISES that tick rather than auto-e-stopping (heat is already off; e-stop stays
reachable); (b) **#350/#329** — a hot fault surviving a restart no longer auto-offers in-app
cooling for that run (a future "cool from idle / history" button is the enhancement). **Plan-repo
D-numbers still want the operator's plan commit:** the #327 trim (plan §3 / §8.4) and the c3 default.

**Follow-ups filed this session (open, NOT in the original backlog):**
- **#344** — chart smoothing (centred Savitzky-Golay; approved, build pending).
- **#346** — server-side `_roast_elapsed_seconds` freeze on terminal phases (makes the #330 client
  hold redundant).
- **#351** — server DRYING_END signal → then the chart dry-end marker (deferred from #309).
- **#337** — honours MCP v0.1.7 backdated T0/FC (IN PR #362). NOT display-only: the backdated
  clocks raise `_development_percent` (~+1.8 pp), which the #313 drop-coherence guard reads →
  advisor-drop-release ~1-2 pp earlier (truer dev%, fails safe — a guard REJECT is still a held
  drop, no roaster write). **MERGED #362 (D57); OPERATOR-CONFIRMED decision:** keep
  `drop_dev_margin_percent` unchanged at the 3 pp default, RE-CHECK on roast 4 and tune only if
  needed. Mechanism: the controller subtracts the MCP-domain backdating *delta* (`confirmed_at −
  onset`, surfaced on `RoastTelemetry`) from its own receive-tick clock — never the cross-process
  absolute MCP `monotonic_seconds`; manual marks / pre-0.1.7 payloads / negative deltas fall back to
  receive-tick (future-rejection holds).
- Unfiled control idea: the deterministic floor should step fan up toward ~50 at FC.

**Operator-gated / untouched (leave as-is):** coffee-roaster-mcp **#169/#170** (T0/FC backdating —
CI-green + review-clean, awaiting the operator's gated merge + v0.1.7 release); **#323** (drop-ceiling
override — the guard-vs-ceiling conflict from roast 3); **#134/#135** (supervised hardware roast + device
SSE); **#228** (pre-FC anticipatory LLM advisory layer — deferred LAST, D50).

**#318 RESOLVED as option C + read-out UI (24 Jun, D59):** pre-FC heat/fan are now per-bean
deterministic values the controller owns off the bean profile (BE slice PR #374/#375, merged). FE
slice (this PR) makes the dashboard control row render pre-FC heat/fan as READ-OUTS, not dials
(server-phase-gated) so nothing silently reverts. Closes #318.

**Next gate:** roast 4 — supervised validation of the deterministic trim (#336, enabled) + the c3
prompt (live default), targeting a clean ≤195 °C drop. Then the operator's call on marking #134 Done.

---

**21 Jun 2026 — FIRST CLEAN END-TO-END HARDWARE ROAST (roast 3). #134 substantively
cleared on the harness; the deterministic control floor is hardware-validated; the
anticipatory trim is now the P1 control priority.** Roast 3 (Ethiopia Yirgacheffe Koke
natural, ceiling 195 °C) completed: charged, roasted, dropped, cooled, **NO end-of-roast
segfault** (the thing that aborted roasts 1 & 2). Beans over-developed (drop 203 °C);
taste pending. Plan decisions **D46–D50** (plan repo, commit 7e45402). What this session
recorded:

- **Deterministic floor VALIDATED but OVERSHOOTS (D46).** The D35 floor (heat 100 / fan 30
  → FC) is safe and works, but **#222 shipped it FLAT** — the plan's §3 phase table specs a
  late-Maillard anticipatory heat **trim** that was never built (plan ↔ impl drift). Roast 3:
  flat 100 → late FC → env 239 °C → at FC the post-FC loop (c2) cut heat correctly (10→0 by
  bean ~193) but drum/bean momentum **coasted the bean 193 → 203 even at heat 0**; the #313
  drop-coherence guard then held the drop for dev% (5.9 % < 10 % floor) until bean 203 — **8 °C
  over the 195 ceiling** (the guard-vs-ceiling conflict, #323). **→ the deterministic
  anticipatory heat trim (#327) is the P1 control priority, AHEAD of #228.**
- **Merged this session:** #319 (advisory trail cap + always-build), #320 (fault-latch +
  escalation — tamed the roast-2 fault-event tick-spam), #321 (c2 prompt + Koke drop 195),
  #322 (pin `coffee-roaster-mcp==0.1.6` + in-venv spawn, closes the homebrew trap).
- **coffee-roaster-mcp v0.1.6 shipped (D47):** the audio-teardown UAF (#165) was the
  roast-1/2 end-of-roast SIGSEGV (NOT a pydantic ABI mismatch); + drum (#163) + mic (#160).
  Roast 3 completing clean validates #165 on hardware. The agent's fail-closed caught the
  segfault on both prior roasts — invariant validated on hardware.
- **Chart/UX decided (D48):** #307 (temp axis auto-range/no-clip; RoR axis fixed/may-clip;
  heat/fan as a 0–100 % step-line overlay; smoothing still open), #326 (chart x = roast-time
  charge-referenced, preheat negative), #324 (home/menu landing page), #325 (advisory-history
  rows show roast-time + bean-temp). **A local chart-regression fix (#316 blank-preheat-chart)
  is uncommitted in `web/src/pages/dashboard/useDashboardEvents.ts` — needs its own engineer
  PR (9 guard tests must flip to serve-referenced); NOT part of this docs sync.**
- **Detection backdating (D49):** T0 + FC should backdate to onset, not confirmation —
  coffee-roaster-mcp #167 (T0) + #168 (FC sibling, filed this session).
- **#228 sequenced LAST (D50):** the pre-FC anticipatory LLM advisory layer ships only after
  the deterministic floor + trim are hardware-validated; it refines the trim and fails closed
  to it.

**Issues filed this session:** agent **#327** (P1 deterministic anticipatory trim), **#329**
(restored/reloaded fault doesn't render ACKNOWLEDGE), **#330** (preheat clock keeps ticking
after e-stop), **#331** (prior-session faulted run restored as ACTIVE, blocks UI), **#332**
(investigate: acknowledge_fault slow while latched — #320 starving the action queue?); mcp
**#168** (FC backdating). Earlier today: agent **#323/#324/#325/#326** + #307 decision
comments; mcp **#167**.

**Next-roast priority order (operator):** **P1 #327 deterministic anticipatory trim** (roast
quality) + **#324 home page** (FE/BE parallelizable); then the P2 UI bugs (#329/#330/#331/#332
+ the #316 chart-fix PR first); **#228 LAST** (post-trim, hardware-validated).

---

**15–16 Jun 2026 — two batches of autonomous agent-execution work (dev orchestration,
NOT roast autonomy — the advisor stays advisory-only and never controls hardware) +
safety-operability + observability merged to `main`; D35 keystone still the critical
path.** The latest session-cluster cleared a large pre-roast backlog without starting the
D35 build. Honest state:

- **Observability slice — DONE** (was D35a-listed "deferred", now shipped ahead of the
  roast): live curve fixed Y-axis (#217 → #232), charge-referenced DTR/drop clock
  (#219 → #234), live development time + DTR on the dashboard (#220 → #238), display-only
  RoR smoothing (#205 → #243). The post-FC loop's DTR inputs and the operator's post-FC
  readouts are now in place before #223.
- **Safety-operability / DTR-correctness — DONE:** charge clock (T0) survives restart
  (#235 → #259), development time / DTR freeze at the drop (#239 → #261), `acknowledge_fault`
  FE-gating + audit-only guard (#117 → #264; substance shipped earlier in #206).
- **E10 follow-up housekeeping — DONE** (all merged; see `docs/epics/E10-spa.md` "E10
  follow-ups — closed"): #102 (pin pyright → #231), #104 (recovery-lifespan test → #233),
  #121 (#236) + #237 (#255) contract-drift gate, #111 (FC-time on history → #240), #184
  (advisor stats on summary, kills the history N+1 → #245), #244 (#247) + #105 (#249)
  refactors, #133 (#250) + #126 (#256) + #241 (#252) + #253 (#258) test-hardening, #155
  (#254) curve hydration, #242 (#248) name-keyed rows, #103 (#251) replay-harness
  hardening, #257 Dependabot. **#112 closed** (GAP A shipped via #220; GAP B = live
  FC-detector health is M2/MCP scope, out of E10).
<!-- historical-evidence: begin -->
**[HISTORICAL — SUPERSEDED 6 Sep 2026 by the D-ToS-1 entry at the top of this file.]**
- **Governance / CI — DONE:** PR review roster = Claude Code Review (+ human reviewers);
  the Augment Code trial ended 28 Jun 2026, and Codex + CodeRabbit were disabled (#246,
  **plan D37**) — a conversation-resolution gate + a re-review-on-every-push bot was a
  non-terminating merge loop. CI Playwright
  image mirrored to GHCR off MCR's anonymous-pull hot path; `mirror-playwright.yml`
  self-refreshes weekly + on bump (#262/#263, **plan D38**).
<!-- historical-evidence: end -->

**Remaining backlog:**
- **D35 keystone (epic #221) — pre-FC floor + post-FC loop SHIPPED + hardware-validated
  (roast 3, 21 Jun):** **#222** pre-FC deterministic policy (DONE, but shipped FLAT — the
  §3 anticipatory trim is missing, see below) → **#223/#226/#276** post-FC LLM control loop
  (DONE; c2 cut heat correctly at FC) → **#224/#277** replay harness + corpus + LLM eval
  (#277 ran, model PINNED gpt-4o + c1, D43; #224 consolidation open). **The roast-3 overshoot
  was a pre-FC floor problem, not a post-FC loop problem.**
- **P0 control priority: #327 deterministic anticipatory heat trim — DONE (22 Jun, #336,
  enabled, safety-reviewer PASS ×4).** Fixes the roast-3 overshoot; awaiting roast-4
  validation. See the 22 Jun block at the top for the full session.
- **D36/D50 (post-trim, LAST):** #228 pre-FC anticipatory LLM advisory layer (refines the
  #327 trim, fails closed to it); #229 curve-feature spike (DONE).
- **Advisor behavior:** #218 (fan/heat over-adjust — the attempt-3 evidence for D35).
  Post-FC fan-as-brake addressed by the c3 prompt (#328/#349, DONE 22 Jun).
- **Safety-operability follow-ups:** #210 (DROP from faulted — **DONE 22 Jun, #343**),
  #212 (Ctrl+C hangs on a live roast), #177 (wedged-MCP-child shutdown timeout), #176
  (cooling on graceful shutdown). #159 (auto-merge-vs-review governance race; interim:
  don't `--auto` substantive PRs).
- **22 Jun follow-ups (open):** #344 (Savitzky-Golay chart smoothing, approved), #346
  (server-side roast-elapsed freeze), #351 (server DRYING_END + chart marker), #337
  (agent honors MCP backdated T0/FC timestamp, gated on the MCP release).
- **Operator-gated:** #323 (drop-ceiling override), mcp #169/#170 (T0/FC backdating,
  awaiting operator merge + v0.1.7). (#318 resolved as option C + read-out UI, D59 — BE
  #374/#375 merged, FE read-out slice in PR; Closes #318.)
- **E11 (packaging, BLOCKED — D28 + D27):** #136/#137/#138, gated on #134 (supervised
  hardware roast) + the torch-free chain.
- **E12 (validation/demo):** #139/#140/#141, #134.

E1–E6 are complete: safety policy, deterministic controller, typed MCP
client, and SQLite persistence (schema v2 with trigger-enforced
completed-run immutability, typed write paths with per-tick commits,
recovery reads proven across the E4/E6 seam).

**E8 (Advisor) is complete** — all four stories: `FakeAdvisor` (#53), the
provider-agnostic `PydanticAIAdvisor` (#54, D18), the change-based
call-frequency policy (#55), and the operator-judged bake-off (#57, D20).
The bake-off set the default to `anthropic/claude-opus-4.8` via OpenRouter
with the electric-roaster prompt `v1`, resolving plan §11 item 1 — the last
M1 open item. Captured in `docs/advisor-bakeoff-2026-06-08.md` (reproducible
via `scripts/advisor_bakeoff.py`); default is config-swappable (D18).

**Advisor re-evaluated on real roasts (14–15 Jun).** A 28-roast bake-off built
from the operator's Artisan `.alog` history **re-pinned the model to
`google/gemini-3.1-flash-lite` (D33, merged #195)** — the only model that
reliably calls the drop; opus + frontier/slow models over-hold. A prompt sweep
(#194) found **`v4`** (profile-anchored drop) closes a recall gap in `v2`
(recall 0.68→1.0); validated on 19 held-out roasts (generalizes 19/19) + a
target-sensitivity addendum. **`v4` re-pinned (D34, operator-approved 15 Jun)** on
branch `feature/194-advisor-prompt-v4-v8` — PR open. Full record + tables:
`docs/advisor/experiment.md`. Pre-roast deps remaining before #134: #189
(phase-resolved slug), #191 (D32 cadence), allowed_bots; mic-check shipped
(`coffee-roaster-mcp==0.1.4`).

**E7 (API + SSE) is complete** — #67 (REST routes), #68 (operator action
queue), #69 (SSE stream) all merged; epic tracking #70 closed. The full
REST + SSE surface the SPA renders from: one backend authority, the SPA
never calls MCP. `RoastService` in `api.py` is the backend authority and
the E9 wiring seam (store + active-run guard + operator queue +
`EventBroadcaster`).

**M1 stories are all closed through E8.** **E9 (vertical slice) is now
active** — the active epic. It is a deliberate single-session, sequential,
same-file (`controller.py`/`api.py`) safety-critical integration; parallel
implementation is the documented anti-pattern. E10 (SPA) follows E9 and
*is* the positive fan-out case.

**E7's SSE contract is ready.** `models.SseEventType` / `SseEvent` /
`TelemetryEventData` + `api.EventBroadcaster` are the typed event surface
E9 (vertical slice) and E10 (SPA) render from.

**E9 wires the live controller tick loop + MCP child into `RoastService`**
(drain the operator queue through full safety; emit events + per-tick
telemetry into the broadcaster) and adds controller handlers for the four
operator actions without one today (`mark_beans_added`, `start_cooling`,
`pause_advisory`, `resume_advisory` — see `docs/epics/E07-api.md` E9 notes,
D19). E9 green in CI realizes D17 criterion (1). The E10 UI kickoff brief is
waiting in the plan repo.

**E9 is complete** — both stories merged. **E9-S1 (#80):** the E7 handoff
wiring (`RoastRunner` live loop, 4 new D19 handlers, `RoasterControlAdapter`,
queue bound + 410 guard, restart recovery via the app lifespan) and the green
12-step mock slice (`tests/test_milestone1.py`). **E9-S2 (#81):** the same flow
against the real `coffee-roaster-mcp==0.1.3` spawned as a stdio subprocess in
mock-driver mode (`tests/test_milestone1_real_mcp.py`); added the dev dep +
`libportaudio2` to CI and wired `MCPConfig.env` forwarding. Traces in
`docs/e9-decision-trace-2026-06-09.md` (fake) and
`docs/e9-decision-trace-real-mcp-2026-06-09.md` (real). **E9 green in CI
realizes D17 criterion (1).**

**E9 is complete (criterion (1) realized).** Both stories merged; epic #82
closed.

**E10 (SPA) — fan-out complete; S6 deterministic close + curve fast-follow DONE
(ui-reviewer/Safari deferred).** The deliberate positive fan-out case (the contrast to E9's
single-session anti-pattern), delivered as a **supervised agent team** (D23):
foundation-first, then one teammate per page. **S1–S5 all merged to `main`** —
S1 replay harness (#101), S2 foundation (#100), the E7 `enabled_actions` contract
(#107, D25) + its S2 foundation follow-up (#115: a `phase_changed` field drift a
page *consumer* caught that two review passes had missed), and the genuine 3-way
page fan-out S3 dashboard (#113) / S4 history (#114) / S5 detail (#116), built in
parallel in isolated git worktrees after the `isolation:worktree` flag silently
no-op'd (runbook: `docs/agent-team-worktrees.md`). **D17 criterion (2) met** —
the dashboard is usable for a live roast.

**S6 (tests + SSE behavior) — DONE (five PRs merged).** The post-fan-out close-out
preceded it (status sync #118/#119, the `product-pm` audit PASS, the revert audit).
S6's PRs on `main`:
1. **PR2 #120** — contract-fixture drift guard: pins the SPA's hand-mirrored types
   (both `lib/types.ts` and `pages/dashboard/events.ts`) against REAL server frames
   so the `phase_changed`-class drift can't recur; must-fail-on-rename proven.
2. **PR3 #123** — `useRoastStream` frame-loss fix (#122): the single-slot
   `lastEvent` dropped page-local frames under a burst, so the dashboard could lose
   the fault/recovery/**CLAMP** frame. Now a non-lossy append buffer + cursor drain.
3. **PR1 #125** — the **D26 canvas un-mask matrix**: the uPlot chart is now IN the
   snapshots (dashboard-live/fault/recovery, detail, history, foundation), the
   determinism kit, CI-Docker-only baselines + the `web-snapshots-update.yml`
   producer; the fault baseline shows the real `SafetyPolicy` reason.
4. **#130** — replay `--step` stepped-elapsed = sim-time (#128): a `_SimClock` off
   the recorded frame timestamps, so a developed-state curve spreads across the real
   roast duration instead of collapsing onto one x.
5. **#132** — the **`dashboard-developed` curve snapshot** (#131) + the `LiveCurve`
   scale-collapse fix: the chart built every uPlot scale unranged from the empty
   mount, so the curve never drew for ANY consumer (the canvas-mask hid it); a
   `self.data` range callback (charge band folded into °C) + a scale-covers-data
   guard fix it. ALL baselines regenerated — every curve now renders.

**The fan-out's signature result: FOUR real foundation bugs surfaced by
consumer-side work that review had missed — #115 (contract drift), #122 (frame
loss), #128 (replay stepped-elapsed curve collapse), #131 (LiveCurve scales never
ranged → curve never drew).**

**Deferred (recorded, not dropped):**
- **`ui-reviewer` MCP pass** (API-fragile) + **Safari/iPad SSE** (§11.4,
  real-device) — genuinely deferred.

Open follow-ups: #124 (active_run_id→null fault teardown), #126 (detail
CLAMP-highlight above viewport), #121 (contract continuous-auto-catch), #133 (S6
review defers: ror scale in hook, scale-covers asserts on live/fault),
#103/#104/#105/#111/#112/#117/#102. Kickoff brief:
`roastpilot-plan/roastpilot-agent/e10-ui-kickoff.md`.

**Advisor decision trace, surfaced (#167 + #170).** #167 (merged) persists
`advisor_decisions` on both controller paths + exposes them on
`GET /api/roasts/{id}/timeline` (`TimelineAdvisorDecision`). #170 (SPA) renders that
trace durably: the **roast detail** page gains an advisor-spined **decision
timeline** (one row per consult incl. preheat + failures — provider_error/timeout/
malformed show the failure, never a blank panel — with provider/model, latency, the
recommended heat/fan + rationale on `ok`, and the linked safety verdict joined by
tick via the shared `VerdictBadge`), plus a summary-chip header; the **history** list
gains a per-roast advisor summary column (consults / clamped / rejected / failed),
derived client-side from each row's cached `/timeline` (the summary contract carries
no advisor stats; backend untouched). New Playwright state
`roast-detail-advisor-failed`. SPA renders from server data only.

**E11 (Packaging) is next in epic order but BLOCKED — do not start (D28 + D27).**
Two independent gates must clear first:
1. **Operator manual tests (D28)** — human-owned (@syamaner): **#135** (E10-S6 manual
   Safari/iPadOS SSE on real devices) is **✅ DONE/CLOSED** (validated on iPad + iPhone
   Safari, latest iPadOS/iOS — connects/streams + reconnect + the critical GET-only
   check); **#134** (E12-S1 supervised hardware roast through the agent harness, D17
   criterion 3) is the **sole remaining gate** (operator running it 13 Jun). *Both*
   must be Done before E11 implementation begins. Rationale: prove the harness on real
   hardware + devices before packaging/distributing it.
2. **Torch-free chain (D27)** — Phase 1 **`coffee-first-crack-detection#54`** (FC-repo
   librosa filterbank + accuracy gate ≥96.86 % acc / 96.9 % precision on the 191-sample
   v2 set) → Phase 2 **`coffee-roaster-mcp#157`** (torch-free MCP release); E11's `[pi]`
   extra pins `coffee-roaster-mcp#157`. (Both are CROSS-REPO — NOT this repo's #54 [E8-S2
   advisor] or #157 [the hardware-readout PR].)
E11 stories #136/#137/#138 are staged (Todo). Contract-buildable scaffolding may be
pre-staged **only on explicit operator opt-in**. (D28 was recorded 13 Jun 2026 after
this gate was lost across a session — agreed verbally, written nowhere durable.)

**13 Jun bridge (E10→E11) — landed on `main`, #143–#162.** Pre-E11 enabler +
hardening, NOT a start on E11 implementation (still gated):
- **Live-serve entrypoint (#143):** `roastpilot-agent serve [--host --port --spa-dir]`
  builds the live stack (`live.build_live_service` → `MCPServerProcess` →
  `RoasterControlAdapter` → `RoastService`, recovery lifespan, fail-closed) + a
  **static SPA mount** in `create_app`. The missing glue to run the supervised roast
  THROUGH the agent (#134); early-completes **E11-S1's "api.py serves the SPA"** (the
  wheel build-hook + `[pi]` extra still remain). `serve` forwards `COFFEE_*` to the MCP
  child; **Ctrl-C now safely stops** — graceful shutdown commands heat→0 through the
  safety path (controller e-stop) BEFORE stopping the MCP child, bounded + fail-closed
  (#142). A hard kill (SIGKILL/power loss) is uncatchable → still restart →
  `operator_recovery_required`, never auto-resume.
<!-- historical-evidence: begin -->
**[HISTORICAL — SUPERSEDED 6 Sep 2026 by the D-ToS-1 entry at the top of this file.]**
- **Governance-as-code:** `main` is branch-protected (required checks + codecov +
  `required_conversation_resolution` + `enforce_admins`, no bypass; auto-merge on).
  `claude-review` posts **blocking inline** findings (`--comment`) but is intentionally
  **NOT a required check** (fails by design on workflow-editing + Dependabot PRs; the
  gate is the inline threads + conversation-resolution). AGENTS.md gained a **Code
  Review Rubric** (#147).
<!-- historical-evidence: end -->
- **Demo/operator ergonomics:** one-command launch scripts `scripts/roast-replay.sh`
  (#135 device test) + `scripts/roast-live.sh` (#134), wait-for-ready + rebuild-stale-SPA
  (#150–#152); the **known-good MCP config** at
  `docs/examples/coffee-roaster-mcp.known-good.yaml` (#149) — uses the FC
  **library-default** profile (0.6/5/20s/overlap0.7), distinct from the Pi `pi_inference`
  profile (0.90/3/30/0.3) E11 will bundle.
- **Device-test fix (#154):** the dashboard live curve now backfills from `/telemetry`
  on (re)connect + renders an **M:SS** time axis (was blank on late-join, raw seconds).
  Low follow-ups → #155.
- **Hardware-sensing startup readout (#157):** `serve` prints the MCP child's resolved
  runtime (real Hottop vs `mock` driver, port, FC mode/model) before uvicorn serves —
  a can't-miss "right hardware + FC on?" console block for the #134 roast.
- **Start Roast button (#158/#160):** the dashboard idle state renders a **Start Roast**
  form (`POST /api/roasts`) — operate the roast without `curl`. Celsius 100–240 °C bounds
  on the temp inputs. The ONLY operator entry-point added; per the **automated-roaster
  minimal-UX** principle, heat/fan stay read-outs, not dials (no manual `set_heat`/`set_fan`).
- **Persistent live decision trace (#161/#162):** `serve` now writes the agent store to a
  **persistent** path (`--db` > `ROASTPILOT_DB` > `$XDG_STATE_HOME/roastpilot/…`), not a
  tempdir — the per-tick telemetry + every CLAMP/REJECT `SafetyEvaluation` + advisor
  decisions survive shutdown and a restart can read prior run state for recovery. Found
  *during* the #134 roast (operator asked where logs go). `roast-live.sh` defaults the
  trace to `~/roasts/roastpilot.sqlite3` and shows it in the READY banner. Replay stays
  ephemeral. (`--db` + `--replay` together now errors, not silently ignored.)

**Profile UX (D29, 13 Jun):** profiles stay inline-per-roast (D7) — no saved-profile
library / dropdown / clone / post-start edit. Profile *selection / reuse / rating-matched
recommendation* is deferred to **roastpilot-cloud** (feedback-learning), not yet fully
planned. Keeps the appliance UX minimal; the cloud owns the profile/feedback brain.

**Gate status (21 Jun update):** **#134 (supervised hardware roast) substantively CLEARED on
the harness** — roast 3 ran end-to-end (charge → roast → drop → cool, no segfault) on the
agent harness; the harness, safety fail-closed, deterministic floor, post-FC loop, and
persistent trace all worked. Residual on #134 is roast *quality* (the #327 trim, not a harness
gate) — operator to confirm whether to mark #134 Done now or after a clean ≤195 drop. **#135**
(device SSE) is DONE/CLOSED. **E11 still blocked on the independent D27 torch-free chain**
regardless. Historical context below.

**Gate status (13 Jun):** E11 still blocked. Of the two D28 operator manual tests, **#135**
(device SSE) is **DONE/CLOSED**; **#134** (supervised hardware roast) was the **sole remaining
operator gate** — operator running it 13 Jun, now with a persistent trace (#161). The
torch-free chain (D27: `coffee-first-crack-detection#54` → `coffee-roaster-mcp#157`,
cross-repo) is the other, independent gate. Bridge follow-ups still
open: **#155** (curve-hydration lows), **#159** (auto-merge-vs-review governance race;
interim rule: don't `--auto` substantive PRs). **#142** (graceful-shutdown → heat off) is
now **DONE** — see the build order below.

**#134 FIRST ATTEMPT (13 Jun 2026) — harness worked, run did NOT complete; gate still
OPEN.** The supervised roast was attempted live: `serve` + MCP child + FC model load +
tick loop + telemetry + dashboard + safety (537 evals: 428 ALLOW / 108 REJECT / 1
EMERGENCY_STOP) + UI Emergency Stop **all worked**. The **only** failure: the OpenRouter
key was a **1-day key, expired** → advisor `provider_error` every tick (401, never reached
OpenRouter) → operator e-stopped in **preheat** before charging beans. So **no beans
charged, no roast completed — #134 NOT passed.** Unblock = a fresh non-expiring key
(operator). The attempt also surfaced real gaps (below). Trace persisted at
`~/roasts/roastpilot.sqlite3`.

**LOCKED PLAN (13 Jun): do ALL of the below BEFORE the next #134 attempt** (operator
agreed). Mostly core-file (controller/advisor/config/safety/api/cli) → **sequential
single-owner**, NOT a parallel team (shared-surface; safety-critical — the "when not to
fan out" rule). Safety items route through **safety-reviewer**; tests via **qa**. Build
order:
1. ✅ **#142** Ctrl-C/SIGINT → heat off on shutdown (the safety hole hit live) — **DONE**
   (PR #175; safety-reviewer **PASS**; reuse `operator_emergency_stop`, bounded +
   fail-closed before `mcp.stop`). Follow-ups: #177 (wedged-child timeout), #176 (cooling).
2. 🟢 **#168** validate advisor reachability at startup + surface errors live ("advisor
   configured" only checks the key is *present* — would've caught the expired key).
   **Startup half DONE** (PR feature/168): a bounded, best-effort reachability probe
   (`RoastAdvisor.healthcheck()` → `AdvisorHealth`; `PydanticAIAdvisor` runs a cheap
   completion, `FakeAdvisor` is deterministic) prints **"advisor REACHABLE (provider/
   model)"** vs a loud **"⚠️ advisor UNREACHABLE: <error>"** at `serve` startup — as
   prominent as the mock-driver warning, never blocks serve (advisory-paused is valid).
   The result is exposed on `GET /api/health` (`advisor` field) so the dashboard can
   render an ADVISOR-OFFLINE state. Remaining: the **in-roast** dashboard ADVISOR-OFFLINE
   render (FE task — data is now available) + the distinct in-roast error indicator.
3. 🟢 **#167** persist `advisor_decisions` (table had ZERO call sites — trace dropped).
   **DONE** (PR feature/167): the controller now records an advisor row on **both** paths
   — success (`status='ok'`, the `RoastDecision`, latency, provider/model/prompt) and
   failure (`timeout`/`malformed`/`provider_error`; `unsafe`→`malformed`, `decision=None`)
   — each linked to the `safety_evaluation_id` of the verdict it produced (`persist_evaluation`
   now returns the row id; new `SnapshotSink.persist_advisor_decision`; advisor exposes a
   provider-agnostic `descriptor`). The timeline route already returns the rows, now enriched
   with the linked `safety_evaluation_id`. Controller diff is persistence-wiring only — no
   transition/verdict/call-policy change. Next: **#170** surface the advisor timeline in
   detail/history (FE).
4. 🟠 **#171** phase-dependent advisor cadence: preheat 30 s / **charged** 10 s / FC
   as-fast-as-it-returns (~5–7 s floor). "beans dropped" = **charged**. Keep change-based
   early-fire. **PR open** (`feature/171-phase-cadence`): `ControllerConfig.advisory_min_interval_seconds`
   is now a `dict[RoastPhase, float]` consult-floor map (default preheat 30 / pre-FC 10 /
   development 0); `advisory_interval_for(phase)` resolves it, 0/absent = unthrottled so the
   `AdvisoryCallPolicy` heartbeat fires every tick once the prior serial call returns. Delta
   triggers still short-circuit sooner. **Call-frequency only — no verdict/transition/execution
   change.** Awaiting CI + claude-review triage; not yet merged.
5. 🟢 **#172** stage-tuned prompt — **Option 2** (one prompt, per-stage sections:
   PREHEAT / DRYING-MAILLARD / FC-DEV) + fill `AdvisorContext` gaps
   (`target_development_percent`, charge band); **bake-off-gated** (not safety).
   **SCAFFOLD DONE, content pending bake-off (#173).** PR `feature/172-stage-tuned-prompt`:
   added the `v3` prompt (Option 2, one prompt with explicit PREHEAT / DRYING-MAILLARD /
   FC-DEVELOPMENT sections, first draft carrying v2's electric-Hottop framing) selectable
   but NOT default — **`AdvisorConfig.prompt_version` stays `v2`** until the bake-off
   validates v3; populated `AdvisorContext.target_development_percent` + the charge
   guidance band (`charge_guidance_min_c`/`max_c`) from the frozen profile in
   `controller._build_advisor_context`. **Prompt + context-population additive only — no
   verdict / transition / target-execution change**; advisor stays advisory-only.
6. 🟢 **#173** phase-dependent MODEL — fast model post-FC (haiku-4.5 / gemini-flash /
   gpt-5-mini-reasoning-off); **re-run bake-off weighting latency post-FC**; new D-number.
   **MECHANISM DONE** (PR `feature/173-per-phase-model`): `AdvisorConfig` gains a per-phase
   override map `model_slug_by_phase: dict[RoastPhase, str]` + a `model_for(phase)` resolver
   (falls back to base `model_slug`); `DEFAULT_ADVISOR_MODEL` (`anthropic/claude-opus-4.8`)
   is fanned across preheat/pre-FC/development so **the default is Opus everywhere — zero
   behavior change**. `PydanticAIAdvisor` selects the model by `context.phase` at
   `get_recommendation` time via a per-slug agent cache (`build_model(config, model_slug=…)`);
   the injected-model test seam still pins all phases; descriptor/healthcheck keep the base
   slug. **Additive config + selection only — no verdict/transition/call-policy change**;
   advisor stays advisory-only. **The bake-off SETS THE VALUES** (operator-gated: needs a
   valid key + operator judgment + API cost, weighting latency post-FC) → new D-number — the
   one piece that cannot be fully autonomous.
7. ✅ **#166** advisor unavailable → **fail-closed after N** (operator's call) — **DONE**
   (PR #185, **D30**, safety-reviewer **PASS**). N consecutive *availability* failures
   (`provider_error`/`timeout`, default N=3) → heat 0 % + overrun-safe fan +
   `operator_recovery_required` via a **RECOVERY** verdict; `malformed`/`unsafe` are
   **transparent** (don't count or reset the streak); paused advisor never accrues; resets
   on `ok`/`start_run`/`operator_resume`.
8. 🟢 **#165** RoR display (from preheat, mark charge) — **DONE** (PR #186): RoR was already
   plumbed bean RoR → telemetry/SSE → SPA and plotted by the shared `LiveCurve` (right-axis
   green series + legend °C/min + cursor) on dashboard AND detail; finished with an
   operator-facing live RoR readout in the dashboard `RoastHeader` + confirmed the charge
   (T0) marker; pre-charge RoR **shown, not hidden** (13 Jun operator clarification). Display
   only. · ✅ **#164** richer bean identity — **DONE** (PR #188): `RoastProfile` gains
   optional/defaulted `country` / `farm` / `description` / `bean_species` (a constrained
   `Literal`, **not** a `models.py` Enum — no safety-reviewer escalation) / `is_blend`,
   keeping `bean_origin` + `bean_varietal` (cultivar). Blend model = `is_blend` flag, primary
   carries the structured fields, secondaries in `description` (no structured component list).
   Back-compat: pre-#164 frozen `profile_json` still deserializes (test). Surfaced on the Start
   Roast form (identity vs roast-targets fieldsets + blend toggle), detail TitleBlock
   (provenance line + species/blend tags + description), and history (country + Blend badge);
   summary projection carries country/species/is_blend. **Identity metadata only — no
   safety/controller/enum behavior change.** Plan: D7 extension wants a new D-number (lead).

**Operator-dependencies for "all before next roast":** every code fix is buildable/testable
with the **FakeAdvisor** (no key). Only the **#173 / #172 bake-off model+prompt selection**
needs a live key + operator judgment + API cost — that step is operator-gated, done as a
focused session once the key is in hand.

**29 Dec 2026 — E15-E1m local roast-start marker (Refs #957):**
Start/API/SPA capture a strict test-run choice as immutable local provenance.
Software delivered with hardware-free tests; cloud sync remains off. E1,
G1–G6 and activation remain pending; #957 stays open. No upload, eligibility,
real-roaster or readiness claim. The active pointer and A0 history are unchanged.


**31 Dec 2026 — E15-E1 offline curated export (Refs #957):**
E1 is delivered in software, offline, with the feature off and no production
evidence source. The independent code-stage audit accepted
`ec734677776446cae41b1977ca6168f41cb2a566`; focused hardware-free behavioural tests,
changed-line branch coverage and guard mutations support this bounded delivery.
Private start enrolment and copied consent stay immutable; historical rows receive
no backfill, and recovery remains local without demonstrable fresh Start identity.
The create draft uses only approved public metadata and a verified summary; curve
proof remains independent. Omitted rating notes preserve the saved note and explicit
null clears it. The MCP producer's purpose, origin, event-absence and ordered-sample
proof and E2+ durable intent/outbox, delivery and settings remain dependencies; slug
and artifact policy remain unresolved. No upload, activation, production, live-cloud
or hardware-readiness claim. #957 stays open. The active pointer and existing
history are unchanged.
