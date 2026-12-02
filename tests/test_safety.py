"""E3-S1/E3-S2: temperature, overrun, and telemetry-validity rules
(component plan §8; orchestration plan § Safety Policy, § Milestone 1
Module Blueprint).

Command validation (E3-S3), e-stop plumbing (E3-S4), and phase/source
validity (E3-S5, D16) extend this suite.
"""

from typing import Literal

import pytest

from roastpilot_agent.config import SafetyLimits
from roastpilot_agent.models import (
    ACTIVE_ROAST_PHASES,
    OperatorAction,
    RoastCommand,
    RoastEventSource,
    RoastPhase,
)
from roastpilot_agent.safety import (
    COMMAND_PHASE_MATRIX,
    OPERATOR_ACTION_COMMAND,
    POST_DROP_CEILING_RULES,
    SafetyEvaluation,
    SafetyPolicy,
    SafetyVerdict,
    enabled_operator_actions,
)


@pytest.fixture
def policy() -> SafetyPolicy:
    return SafetyPolicy(SafetyLimits())


def test_all_clear_within_limits(policy: SafetyPolicy) -> None:
    evaluation = policy.evaluate_telemetry(
        phase=RoastPhase.DEVELOPMENT, bean_temp_c=195.0, env_temp_c=215.0, t0_confirmed=True
    )
    assert evaluation.verdict is SafetyVerdict.ALLOW
    assert evaluation.rule == "all_clear"
    assert evaluation.adjusted_heat is None
    assert evaluation.adjusted_fan is None


@pytest.mark.parametrize("non_finite", [float("nan"), float("inf"), float("-inf")])
@pytest.mark.parametrize("member", ["bean", "env"])
def test_non_finite_temperature_faults_closed(
    policy: SafetyPolicy, non_finite: float, member: Literal["bean", "env"]
) -> None:
    """Every non-finite direction faults before comparison-based rules.

    In particular, a rewrite such as ``not (value <= ceiling)`` is not an
    adequate guard: ``-inf <= ceiling`` is true, so negative infinity would
    fall through to ``all_clear``. Explicit finiteness is the required fence.
    """
    bean = non_finite if member == "bean" else 195.0
    env = non_finite if member == "env" else 215.0

    evaluation = policy.evaluate_telemetry(
        phase=RoastPhase.DEVELOPMENT,
        bean_temp_c=bean,
        env_temp_c=env,
        t0_confirmed=True,
    )

    assert evaluation.verdict is SafetyVerdict.FAULT
    assert evaluation.rule == "non_finite_telemetry"
    assert evaluation.adjusted_heat == 0
    assert evaluation.adjusted_fan == policy.limits.overrun_safe_fan_percent


def test_non_finite_pre_t0_fault_and_finite_ceiling_estop(
    policy: SafetyPolicy,
) -> None:
    """Pin both outcomes without claiming this NaN case proves rule ordering.

    The ``inf`` cells in ``test_non_finite_temperature_faults_closed`` pin the
    finiteness rule ahead of both ceiling rules: moving it below them changes
    those cells from the required FAULT into an EMERGENCY_STOP.
    """
    invalid = policy.evaluate_telemetry(
        phase=RoastPhase.PREHEATING,
        bean_temp_c=float("nan"),
        env_temp_c=210.0,
        t0_confirmed=False,
    )
    finite_breach = policy.evaluate_telemetry(
        phase=RoastPhase.DEVELOPMENT,
        bean_temp_c=231.0,
        env_temp_c=220.0,
        t0_confirmed=True,
    )

    assert invalid.verdict is SafetyVerdict.FAULT
    assert invalid.rule == "non_finite_telemetry"
    assert finite_breach.verdict is SafetyVerdict.EMERGENCY_STOP
    assert finite_breach.rule == "max_bean_temp"


def test_max_bean_temp_triggers_emergency_stop(policy: SafetyPolicy) -> None:
    evaluation = policy.evaluate_telemetry(
        phase=RoastPhase.DEVELOPMENT, bean_temp_c=230.1, env_temp_c=220.0, t0_confirmed=True
    )
    assert evaluation.verdict is SafetyVerdict.EMERGENCY_STOP
    assert evaluation.rule == "max_bean_temp"


def test_max_env_temp_triggers_emergency_stop(policy: SafetyPolicy) -> None:
    evaluation = policy.evaluate_telemetry(
        phase=RoastPhase.ROASTING_PRE_FIRST_CRACK,
        bean_temp_c=180.0,
        env_temp_c=240.1,
        t0_confirmed=True,
    )
    assert evaluation.verdict is SafetyVerdict.EMERGENCY_STOP
    assert evaluation.rule == "max_env_temp"


def test_bean_ceiling_takes_precedence_when_both_breached(policy: SafetyPolicy) -> None:
    evaluation = policy.evaluate_telemetry(
        phase=RoastPhase.DEVELOPMENT, bean_temp_c=235.0, env_temp_c=245.0, t0_confirmed=True
    )
    assert evaluation.verdict is SafetyVerdict.EMERGENCY_STOP
    assert evaluation.rule == "max_bean_temp"


@pytest.mark.parametrize(("bean", "env"), [(230.0, 220.0), (200.0, 240.0)])
def test_ceilings_are_strict_bounds(policy: SafetyPolicy, bean: float, env: float) -> None:
    """A reading exactly at a ceiling does not trip it."""
    evaluation = policy.evaluate_telemetry(
        phase=RoastPhase.DEVELOPMENT, bean_temp_c=bean, env_temp_c=env, t0_confirmed=True
    )
    assert evaluation.verdict is SafetyVerdict.ALLOW


@pytest.mark.parametrize(
    ("bean", "env", "rule"),
    [(200.0, 241.0, "max_env_temp_after_drop"), (231.0, 220.0, "max_bean_temp_after_drop")],
)
def test_ceiling_after_drop_with_heat_off_is_recorded_not_stopped(
    policy: SafetyPolicy, bean: float, env: float, rule: str
) -> None:
    """#1149: in cooling with heat exactly 0 %, a ceiling breach is the empty
    drum overshooting. It is recorded (distinct rule, breach in the reason)
    and does not emergency-stop a finished roast."""
    evaluation = policy.evaluate_telemetry(
        phase=RoastPhase.COOLING,
        bean_temp_c=bean,
        env_temp_c=env,
        t0_confirmed=True,
        heat_level_percent=0,
    )
    assert evaluation.verdict is SafetyVerdict.ALLOW
    assert evaluation.rule == rule
    assert "exceeds the hard ceiling" in evaluation.reason
    assert "after the drop" in evaluation.reason
    assert evaluation.adjusted_heat is None
    assert evaluation.adjusted_fan is None


@pytest.mark.parametrize("heat", [1, 55, 100, None])
@pytest.mark.parametrize(
    ("bean", "env", "rule"), [(200.0, 241.0, "max_env_temp"), (231.0, 220.0, "max_bean_temp")]
)
def test_ceiling_after_drop_with_heat_on_or_unknown_still_stops(
    policy: SafetyPolicy, heat: int | None, bean: float, env: float, rule: str
) -> None:
    """#1149: only heat known to be exactly 0 % relaxes the post-drop ceiling.
    Any heat above 0 %, or an unknown heat, keeps the emergency stop."""
    evaluation = policy.evaluate_telemetry(
        phase=RoastPhase.COOLING,
        bean_temp_c=bean,
        env_temp_c=env,
        t0_confirmed=True,
        heat_level_percent=heat,
    )
    assert evaluation.verdict is SafetyVerdict.EMERGENCY_STOP
    assert evaluation.rule == rule


@pytest.mark.parametrize("phase", [p for p in RoastPhase if p is not RoastPhase.COOLING])
@pytest.mark.parametrize(
    ("bean", "env", "rule"), [(200.0, 241.0, "max_env_temp"), (231.0, 220.0, "max_bean_temp")]
)
def test_ceiling_with_heat_off_outside_cooling_still_stops(
    policy: SafetyPolicy, phase: RoastPhase, bean: float, env: float, rule: str
) -> None:
    """#1149: heat 0 % relaxes nothing before the drop. Every phase other
    than cooling keeps the emergency stop at the unchanged ceiling."""
    evaluation = policy.evaluate_telemetry(
        phase=phase, bean_temp_c=bean, env_temp_c=env, t0_confirmed=True, heat_level_percent=0
    )
    assert evaluation.verdict is SafetyVerdict.EMERGENCY_STOP
    assert evaluation.rule == rule


def test_post_drop_rule_names_are_the_published_constants() -> None:
    """#1149: the controller keys its one-time alert on these constants."""
    assert (
        frozenset({"max_bean_temp_after_drop", "max_env_temp_after_drop"})
        == POST_DROP_CEILING_RULES
    )


def test_post_drop_reason_names_both_breaches(policy: SafetyPolicy) -> None:
    """#1149 review (low): when both probes are over, the recorded reason keeps
    the env breach that the bean branch would otherwise hide."""
    evaluation = policy.evaluate_telemetry(
        phase=RoastPhase.COOLING,
        bean_temp_c=231.0,
        env_temp_c=245.0,
        t0_confirmed=True,
        heat_level_percent=0,
    )
    assert evaluation.rule == "max_bean_temp_after_drop"
    assert "231.0" in evaluation.reason
    assert "environment temperature 245.0" in evaluation.reason


def test_non_finite_after_drop_with_heat_off_still_faults(policy: SafetyPolicy) -> None:
    """#1149: the post-drop relaxation sits below the non-finite fence."""
    evaluation = policy.evaluate_telemetry(
        phase=RoastPhase.COOLING,
        bean_temp_c=float("nan"),
        env_temp_c=241.0,
        t0_confirmed=True,
        heat_level_percent=0,
    )
    assert evaluation.verdict is SafetyVerdict.FAULT
    assert evaluation.rule == "non_finite_telemetry"


def test_post_drop_ceilings_are_still_strict_bounds(policy: SafetyPolicy) -> None:
    """#1149: at exactly the ceiling there is no breach to record."""
    evaluation = policy.evaluate_telemetry(
        phase=RoastPhase.COOLING,
        bean_temp_c=230.0,
        env_temp_c=240.0,
        t0_confirmed=True,
        heat_level_percent=0,
    )
    assert evaluation.verdict is SafetyVerdict.ALLOW
    assert evaluation.rule == "all_clear"


def test_pre_t0_overrun_default_severity_is_recovery(policy: SafetyPolicy) -> None:
    evaluation = policy.evaluate_telemetry(
        phase=RoastPhase.PREHEATING, bean_temp_c=200.1, env_temp_c=210.0, t0_confirmed=False
    )
    assert evaluation.verdict is SafetyVerdict.RECOVERY
    assert evaluation.rule == "pre_t0_overrun"
    assert evaluation.adjusted_heat == 0
    assert evaluation.adjusted_fan == 100


def test_pre_t0_overrun_fault_severity() -> None:
    policy = SafetyPolicy(SafetyLimits(pre_t0_overrun_severity="fault"))
    evaluation = policy.evaluate_telemetry(
        phase=RoastPhase.PREHEATING, bean_temp_c=200.1, env_temp_c=210.0, t0_confirmed=False
    )
    assert evaluation.verdict is SafetyVerdict.FAULT
    assert evaluation.rule == "pre_t0_overrun"
    assert evaluation.adjusted_heat == 0
    assert evaluation.adjusted_fan == 100


def test_pre_t0_overrun_exact_bound_does_not_trip(policy: SafetyPolicy) -> None:
    evaluation = policy.evaluate_telemetry(
        phase=RoastPhase.PREHEATING, bean_temp_c=200.0, env_temp_c=210.0, t0_confirmed=False
    )
    assert evaluation.verdict is SafetyVerdict.ALLOW


def test_pre_t0_overrun_requires_preheating_phase(policy: SafetyPolicy) -> None:
    """201 °C is a normal bean temperature once roasting — only preheating
    without confirmed T0 makes it an overrun."""
    for phase in (RoastPhase.ROASTING_PRE_FIRST_CRACK, RoastPhase.DEVELOPMENT):
        evaluation = policy.evaluate_telemetry(
            phase=phase, bean_temp_c=201.0, env_temp_c=215.0, t0_confirmed=True
        )
        assert evaluation.verdict is SafetyVerdict.ALLOW


def test_pre_t0_overrun_not_applied_once_t0_confirmed(policy: SafetyPolicy) -> None:
    """Confirmed T0 during the preheating->roasting handover window must not
    fire the overrun rule (no confirmed T0 is a rule precondition)."""
    evaluation = policy.evaluate_telemetry(
        phase=RoastPhase.PREHEATING, bean_temp_c=201.0, env_temp_c=215.0, t0_confirmed=True
    )
    assert evaluation.verdict is SafetyVerdict.ALLOW


def test_hard_ceiling_outranks_overrun_in_preheating(policy: SafetyPolicy) -> None:
    """A pre-T0 reading above the bean ceiling is an emergency stop, not a
    recovery — severity order is ceilings first."""
    evaluation = policy.evaluate_telemetry(
        phase=RoastPhase.PREHEATING, bean_temp_c=231.0, env_temp_c=215.0, t0_confirmed=False
    )
    assert evaluation.verdict is SafetyVerdict.EMERGENCY_STOP
    assert evaluation.rule == "max_bean_temp"


def test_custom_safe_fan_value_is_used() -> None:
    policy = SafetyPolicy(SafetyLimits(overrun_safe_fan_percent=80))
    evaluation = policy.evaluate_telemetry(
        phase=RoastPhase.PREHEATING, bean_temp_c=205.0, env_temp_c=210.0, t0_confirmed=False
    )
    assert evaluation.adjusted_fan == 80


def test_evaluations_are_persisted_ready(policy: SafetyPolicy) -> None:
    """Every outcome carries rule + reason (plan §5 safety_evaluations)."""
    for bean, env, phase, t0 in [
        (195.0, 215.0, RoastPhase.DEVELOPMENT, True),
        (231.0, 215.0, RoastPhase.DEVELOPMENT, True),
        (180.0, 241.0, RoastPhase.PREHEATING, False),
        (205.0, 210.0, RoastPhase.PREHEATING, False),
    ]:
        evaluation = policy.evaluate_telemetry(
            phase=phase, bean_temp_c=bean, env_temp_c=env, t0_confirmed=t0
        )
        assert evaluation.rule
        assert evaluation.reason


# --- E3-S2: telemetry validity rules ---


INACTIVE_PHASES = [
    RoastPhase.IDLE,
    RoastPhase.STARTING,
    RoastPhase.COMPLETE,
    RoastPhase.FAULTED,
    RoastPhase.OPERATOR_RECOVERY_REQUIRED,
]

ACTIVE_PHASES = [
    RoastPhase.PREHEATING,
    RoastPhase.ROASTING_PRE_FIRST_CRACK,
    RoastPhase.DEVELOPMENT,
    RoastPhase.COOLING,
]


def test_active_roast_phases_vocabulary() -> None:
    assert frozenset(ACTIVE_PHASES) == ACTIVE_ROAST_PHASES


@pytest.mark.parametrize("phase", ACTIVE_PHASES)
def test_missing_telemetry_faults_closed_in_active_phases(
    policy: SafetyPolicy, phase: RoastPhase
) -> None:
    evaluation = policy.evaluate_telemetry_validity(
        phase=phase, telemetry_age_seconds=None, max_stale_seconds=3.0
    )
    assert evaluation.verdict is SafetyVerdict.FAULT
    assert evaluation.rule == "missing_telemetry"
    assert evaluation.adjusted_heat == 0
    assert evaluation.adjusted_fan == 100


@pytest.mark.parametrize("phase", ACTIVE_PHASES)
def test_stale_telemetry_faults_closed_in_active_phases(
    policy: SafetyPolicy, phase: RoastPhase
) -> None:
    evaluation = policy.evaluate_telemetry_validity(
        phase=phase, telemetry_age_seconds=3.1, max_stale_seconds=3.0
    )
    assert evaluation.verdict is SafetyVerdict.FAULT
    assert evaluation.rule == "stale_telemetry"
    assert evaluation.adjusted_heat == 0
    assert evaluation.adjusted_fan == 100


@pytest.mark.parametrize("phase", INACTIVE_PHASES)
def test_telemetry_validity_not_enforced_outside_active_roast(
    policy: SafetyPolicy, phase: RoastPhase
) -> None:
    """idle/starting/complete/faulted/recovery: no beans in play or no
    session telemetry yet — missing/stale telemetry must not fault."""
    for age in (None, 60.0):
        evaluation = policy.evaluate_telemetry_validity(
            phase=phase, telemetry_age_seconds=age, max_stale_seconds=3.0
        )
        assert evaluation.verdict is SafetyVerdict.ALLOW


def test_telemetry_exactly_at_staleness_bound_is_fresh(policy: SafetyPolicy) -> None:
    evaluation = policy.evaluate_telemetry_validity(
        phase=RoastPhase.DEVELOPMENT, telemetry_age_seconds=3.0, max_stale_seconds=3.0
    )
    assert evaluation.verdict is SafetyVerdict.ALLOW
    assert evaluation.rule == "all_clear"


def test_fresh_telemetry_is_all_clear(policy: SafetyPolicy) -> None:
    evaluation = policy.evaluate_telemetry_validity(
        phase=RoastPhase.PREHEATING, telemetry_age_seconds=0.4, max_stale_seconds=3.0
    )
    assert evaluation.verdict is SafetyVerdict.ALLOW


# --- E3-S2: MCP read/write failure rules ---


def test_zero_mcp_failures_all_clear(policy: SafetyPolicy) -> None:
    for evaluation in (
        policy.evaluate_mcp_failure(operation="read", consecutive_failures=0),
        policy.evaluate_mcp_failure(operation="write", consecutive_failures=0),
    ):
        assert evaluation.verdict is SafetyVerdict.ALLOW
        assert evaluation.rule == "all_clear"


def test_transient_mcp_read_failures_tolerated(policy: SafetyPolicy) -> None:
    for failures in (1, 2):
        evaluation = policy.evaluate_mcp_failure(operation="read", consecutive_failures=failures)
        assert evaluation.verdict is SafetyVerdict.ALLOW
        assert evaluation.rule == "mcp_read_failure_tolerated"


def test_exhausted_mcp_read_failures_fault_closed(policy: SafetyPolicy) -> None:
    evaluation = policy.evaluate_mcp_failure(operation="read", consecutive_failures=3)
    assert evaluation.verdict is SafetyVerdict.FAULT
    assert evaluation.rule == "mcp_read_failures_exhausted"
    assert evaluation.adjusted_heat == 0
    assert evaluation.adjusted_fan == 100


def test_exhausted_mcp_write_failures_fault_closed(policy: SafetyPolicy) -> None:
    evaluation = policy.evaluate_mcp_failure(operation="write", consecutive_failures=5)
    assert evaluation.verdict is SafetyVerdict.FAULT
    assert evaluation.rule == "mcp_write_failures_exhausted"
    assert evaluation.adjusted_heat == 0
    assert evaluation.adjusted_fan == 100


def test_mcp_failure_threshold_is_configurable() -> None:
    policy = SafetyPolicy(SafetyLimits(max_consecutive_mcp_failures=1))
    evaluation = policy.evaluate_mcp_failure(operation="write", consecutive_failures=1)
    assert evaluation.verdict is SafetyVerdict.FAULT


def test_negative_failure_count_is_a_programming_error(policy: SafetyPolicy) -> None:
    with pytest.raises(ValueError):
        policy.evaluate_mcp_failure(operation="read", consecutive_failures=-1)


def test_e3_s2_evaluations_are_persisted_ready(policy: SafetyPolicy) -> None:
    evaluations = [
        policy.evaluate_telemetry_validity(
            phase=RoastPhase.DEVELOPMENT, telemetry_age_seconds=None, max_stale_seconds=3.0
        ),
        policy.evaluate_telemetry_validity(
            phase=RoastPhase.COOLING, telemetry_age_seconds=10.0, max_stale_seconds=3.0
        ),
        policy.evaluate_mcp_failure(operation="read", consecutive_failures=4),
        policy.evaluate_mcp_failure(operation="write", consecutive_failures=1),
    ]
    for evaluation in evaluations:
        assert evaluation.rule
        assert evaluation.reason


# --- E3-S3: command validation rules ---


def test_command_within_bounds_allowed(policy: SafetyPolicy) -> None:
    evaluation = policy.evaluate_command(
        requested_heat=70, requested_fan=40, seconds_since_last_command=None
    )
    assert evaluation.verdict is SafetyVerdict.ALLOW
    assert evaluation.adjusted_heat == 70
    assert evaluation.adjusted_fan == 40


@pytest.mark.parametrize(("heat", "fan"), [(0, 0), (100, 100), (0, 100)])
def test_command_boundary_values_allowed(policy: SafetyPolicy, heat: int, fan: int) -> None:
    evaluation = policy.evaluate_command(
        requested_heat=heat, requested_fan=fan, seconds_since_last_command=None
    )
    assert evaluation.verdict is SafetyVerdict.ALLOW


@pytest.mark.parametrize(
    ("heat", "fan", "expected_heat", "expected_fan"),
    [
        (110, 40, 100, 40),
        (-5, 40, 0, 40),
        (70, 101, 70, 100),
        (70, -1, 70, 0),
        (150, -10, 100, 0),
    ],
)
def test_out_of_bounds_command_is_clamped(
    policy: SafetyPolicy, heat: int, fan: int, expected_heat: int, expected_fan: int
) -> None:
    evaluation = policy.evaluate_command(
        requested_heat=heat, requested_fan=fan, seconds_since_last_command=None
    )
    assert evaluation.verdict is SafetyVerdict.CLAMP
    assert evaluation.rule == "command_bounds"
    assert evaluation.adjusted_heat == expected_heat
    assert evaluation.adjusted_fan == expected_fan


def test_command_rate_limited(policy: SafetyPolicy) -> None:
    evaluation = policy.evaluate_command(
        requested_heat=70, requested_fan=40, seconds_since_last_command=1.0
    )
    assert evaluation.verdict is SafetyVerdict.REJECT
    assert evaluation.rule == "command_rate_limited"
    assert evaluation.adjusted_heat is None
    assert evaluation.adjusted_fan is None


def test_command_exactly_at_rate_limit_allowed(policy: SafetyPolicy) -> None:
    evaluation = policy.evaluate_command(
        requested_heat=70, requested_fan=40, seconds_since_last_command=2.0
    )
    assert evaluation.verdict is SafetyVerdict.ALLOW


def test_rate_limit_checked_before_bounds(policy: SafetyPolicy) -> None:
    """A rate-limited command is rejected outright, not clamped."""
    evaluation = policy.evaluate_command(
        requested_heat=150, requested_fan=40, seconds_since_last_command=0.5
    )
    assert evaluation.verdict is SafetyVerdict.REJECT
    assert evaluation.rule == "command_rate_limited"


def test_rate_limit_is_configurable() -> None:
    policy = SafetyPolicy(SafetyLimits(min_seconds_between_commands=5.0))
    evaluation = policy.evaluate_command(
        requested_heat=70, requested_fan=40, seconds_since_last_command=4.9
    )
    assert evaluation.verdict is SafetyVerdict.REJECT


def test_drop_recommendation_allowed_in_development(policy: SafetyPolicy) -> None:
    evaluation = policy.evaluate_drop_recommendation(phase=RoastPhase.DEVELOPMENT)
    assert evaluation.verdict is SafetyVerdict.ALLOW
    assert evaluation.rule == "drop_eligibility"


@pytest.mark.parametrize(
    "phase",
    [phase for phase in RoastPhase if phase is not RoastPhase.DEVELOPMENT],
)
def test_drop_recommendation_rejected_outside_development(
    policy: SafetyPolicy, phase: RoastPhase
) -> None:
    evaluation = policy.evaluate_drop_recommendation(phase=phase)
    assert evaluation.verdict is SafetyVerdict.REJECT
    assert evaluation.rule == "drop_eligibility"


@pytest.mark.parametrize("status", ["malformed", "unsafe"])
def test_advisor_failure_rejects_and_holds_current_targets(
    policy: SafetyPolicy, status: Literal["malformed", "unsafe"]
) -> None:
    # timeout / provider_error are the availability class (D30): they route to
    # evaluate_advisor_availability, not here — this rule is now the
    # reachable-but-misbehaving (malformed / unsafe) hold only.
    evaluation = policy.evaluate_advisor_failure(
        status=status,
        current_heat=65,
        current_fan=55,
    )
    assert evaluation.verdict is SafetyVerdict.REJECT
    assert evaluation.rule == f"advisor_{status}"
    assert evaluation.adjusted_heat == 65
    assert evaluation.adjusted_fan == 55


def test_advisor_low_confidence_rejects_and_holds_current_targets(
    policy: SafetyPolicy,
) -> None:
    """#276: a below-floor-confidence recommendation is REJECTed and the
    deterministic fallback holds the current targets (no actuation)."""
    evaluation = policy.evaluate_advisor_low_confidence(
        confidence=0.1,
        min_confidence=0.2,
        current_heat=70,
        current_fan=45,
    )
    assert evaluation.verdict is SafetyVerdict.REJECT
    assert evaluation.rule == "advisor_low_confidence"
    assert evaluation.adjusted_heat == 70
    assert evaluation.adjusted_fan == 45


@pytest.mark.parametrize("failures", [1, 2])
def test_advisor_availability_below_threshold_holds_current_targets(
    policy: SafetyPolicy, failures: int
) -> None:
    """D30 (#166): availability failures below the default threshold (3) are
    tolerated — REJECT holding the current targets, exactly the prior
    hold-current behavior."""
    evaluation = policy.evaluate_advisor_availability(
        consecutive_failures=failures, current_heat=70, current_fan=30
    )
    assert evaluation.verdict is SafetyVerdict.REJECT
    assert evaluation.rule == "advisor_unavailable_tolerated"
    assert evaluation.adjusted_heat == 70
    assert evaluation.adjusted_fan == 30


def test_advisor_availability_at_threshold_fails_closed_to_recovery(policy: SafetyPolicy) -> None:
    """At the threshold the verdict is RECOVERY — heat 0 %, the configured safe
    fan — so the controller enters operator_recovery_required (not a fault)."""
    evaluation = policy.evaluate_advisor_availability(
        consecutive_failures=3, current_heat=70, current_fan=30
    )
    assert evaluation.verdict is SafetyVerdict.RECOVERY
    assert evaluation.rule == "advisor_unavailable_exhausted"
    assert evaluation.adjusted_heat == 0
    assert evaluation.adjusted_fan == SafetyLimits().overrun_safe_fan_percent


def test_advisor_availability_threshold_is_configurable() -> None:
    """``max_consecutive_advisor_failures`` arms the stop sooner/later."""
    policy = SafetyPolicy(SafetyLimits(max_consecutive_advisor_failures=2))
    assert (
        policy.evaluate_advisor_availability(
            consecutive_failures=1, current_heat=50, current_fan=50
        ).verdict
        is SafetyVerdict.REJECT
    )
    assert (
        policy.evaluate_advisor_availability(
            consecutive_failures=2, current_heat=50, current_fan=50
        ).verdict
        is SafetyVerdict.RECOVERY
    )


def test_advisor_availability_rejects_zero_failures(policy: SafetyPolicy) -> None:
    """The rule is only ever called after a failure: 0 is a programming error."""
    with pytest.raises(ValueError):
        policy.evaluate_advisor_availability(
            consecutive_failures=0, current_heat=50, current_fan=50
        )


def test_e3_s3_evaluations_are_persisted_ready(policy: SafetyPolicy) -> None:
    evaluations = [
        policy.evaluate_command(
            requested_heat=70, requested_fan=40, seconds_since_last_command=None
        ),
        policy.evaluate_command(
            requested_heat=120, requested_fan=40, seconds_since_last_command=None
        ),
        policy.evaluate_command(
            requested_heat=70, requested_fan=40, seconds_since_last_command=0.1
        ),
        policy.evaluate_drop_recommendation(phase=RoastPhase.PREHEATING),
        policy.evaluate_advisor_failure(status="malformed", current_heat=50, current_fan=50),
        policy.evaluate_advisor_availability(
            consecutive_failures=1, current_heat=50, current_fan=50
        ),
    ]
    for evaluation in evaluations:
        assert evaluation.rule
        assert evaluation.reason


# --- E3-S4: emergency stop and verdict plumbing ---


@pytest.mark.parametrize("phase", list(RoastPhase))
def test_emergency_stop_reachable_from_every_phase(policy: SafetyPolicy, phase: RoastPhase) -> None:
    evaluation = policy.evaluate_emergency_stop(phase=phase)
    assert evaluation.verdict is SafetyVerdict.EMERGENCY_STOP
    assert evaluation.rule == "emergency_stop"


def test_emergency_stop_is_structurally_ungated() -> None:
    """The e-stop rule must never grow advisor/UI/cloud gates: its
    signature accepts the phase and an operator reason — nothing else."""
    import inspect

    parameters = set(inspect.signature(SafetyPolicy.evaluate_emergency_stop).parameters)
    assert parameters == {"self", "phase", "operator_reason"}


def test_emergency_stop_records_operator_reason(policy: SafetyPolicy) -> None:
    evaluation = policy.evaluate_emergency_stop(
        phase=RoastPhase.DEVELOPMENT, operator_reason="smoke from the drum"
    )
    assert "smoke from the drum" in evaluation.reason


def test_command_evaluations_record_requested_inputs(policy: SafetyPolicy) -> None:
    """input_heat/input_fan persist exactly what was requested (plan §5),
    including out-of-range and rate-limited requests."""
    allowed = policy.evaluate_command(
        requested_heat=70, requested_fan=40, seconds_since_last_command=None
    )
    assert (allowed.input_heat, allowed.input_fan) == (70, 40)

    clamped = policy.evaluate_command(
        requested_heat=150, requested_fan=-10, seconds_since_last_command=None
    )
    assert (clamped.input_heat, clamped.input_fan) == (150, -10)
    assert (clamped.adjusted_heat, clamped.adjusted_fan) == (100, 0)

    rate_limited = policy.evaluate_command(
        requested_heat=80, requested_fan=60, seconds_since_last_command=0.5
    )
    assert (rate_limited.input_heat, rate_limited.input_fan) == (80, 60)
    assert rate_limited.adjusted_heat is None


def test_out_of_range_inputs_are_recordable() -> None:
    """input fields are deliberately unbounded — the trace must show the
    request exactly as made; only adjusted values are bounded."""
    evaluation = SafetyEvaluation(
        rule="command_bounds",
        verdict=SafetyVerdict.CLAMP,
        input_heat=1000,
        input_fan=-50,
        adjusted_heat=100,
        adjusted_fan=0,
        reason="recording an absurd request verbatim",
    )
    assert evaluation.input_heat == 1000
    assert evaluation.input_fan == -50


def test_every_rule_method_is_persisted_ready(policy: SafetyPolicy) -> None:
    """E3-S4 plumbing: every evaluation from every rule method carries a
    non-empty rule and reason, and a typed verdict."""
    evaluations = [
        policy.evaluate_telemetry(
            phase=RoastPhase.DEVELOPMENT, bean_temp_c=195.0, env_temp_c=215.0, t0_confirmed=True
        ),
        policy.evaluate_telemetry_validity(
            phase=RoastPhase.DEVELOPMENT, telemetry_age_seconds=None, max_stale_seconds=3.0
        ),
        policy.evaluate_mcp_failure(operation="read", consecutive_failures=4),
        policy.evaluate_command(
            requested_heat=70, requested_fan=40, seconds_since_last_command=None
        ),
        policy.evaluate_drop_recommendation(phase=RoastPhase.DEVELOPMENT),
        policy.evaluate_advisor_failure(status="malformed", current_heat=50, current_fan=50),
        policy.evaluate_advisor_availability(
            consecutive_failures=4, current_heat=50, current_fan=50
        ),
        policy.evaluate_emergency_stop(phase=RoastPhase.FAULTED),
    ]
    for evaluation in evaluations:
        assert evaluation.rule
        assert evaluation.reason
        assert isinstance(evaluation.verdict, SafetyVerdict)


# --- E3-S5: command×phase matrix and FC/T0 source validity (D16) ---


def test_matrix_covers_every_command() -> None:
    """Every MCP write command has a row — no command escapes the matrix."""
    assert set(COMMAND_PHASE_MATRIX) == set(RoastCommand)


@pytest.mark.parametrize("command", list(RoastCommand))
@pytest.mark.parametrize("phase", list(RoastPhase))
def test_command_phase_matrix_exhaustive(
    policy: SafetyPolicy, command: RoastCommand, phase: RoastPhase
) -> None:
    """All commands × all phases: the verdict matches the matrix cell and
    is always one of ALLOW/REJECT with rule command_phase_validity."""
    evaluation = policy.evaluate_command_phase(command=command, phase=phase)
    assert evaluation.rule == "command_phase_validity"
    expected = (
        SafetyVerdict.ALLOW if phase in COMMAND_PHASE_MATRIX[command] else SafetyVerdict.REJECT
    )
    assert evaluation.verdict is expected


def test_d16_canonical_invalid_combinations(policy: SafetyPolicy) -> None:
    """The two invalid examples named by D16."""
    heat_during_cooling = policy.evaluate_command_phase(
        command=RoastCommand.SET_HEAT, phase=RoastPhase.COOLING
    )
    assert heat_during_cooling.verdict is SafetyVerdict.REJECT

    stop_cooling_during_development = policy.evaluate_command_phase(
        command=RoastCommand.STOP_COOLING, phase=RoastPhase.DEVELOPMENT
    )
    assert stop_cooling_during_development.verdict is SafetyVerdict.REJECT


def test_drop_beans_allowed_from_faulted(policy: SafetyPolicy) -> None:
    """#210: DROP BEANS is ALLOWED from FAULTED — the operator must be able to
    dump beans from a hot drum after an e-stop/fault so they stop scorching. The
    matrix row gains FAULTED alongside the normal roasting/development drop; the
    controller issues it without leaving faulted (heat stays off)."""
    evaluation = policy.evaluate_command_phase(
        command=RoastCommand.DROP_BEANS, phase=RoastPhase.FAULTED
    )
    assert evaluation.verdict is SafetyVerdict.ALLOW
    # DROP is still rejected where there are no beans / no abort case (preheating).
    preheating = policy.evaluate_command_phase(
        command=RoastCommand.DROP_BEANS, phase=RoastPhase.PREHEATING
    )
    assert preheating.verdict is SafetyVerdict.REJECT


# --- E10 option (a) / D25: enabled_actions derivation over the matrix ---


@pytest.mark.parametrize("phase", list(RoastPhase))
def test_enabled_actions_match_matrix_for_mapped_actions(phase: RoastPhase) -> None:
    """The MCP-write actions in ``enabled_operator_actions`` are exactly the
    matrix rows for their backing command — a read-only projection, no second
    matrix. (The control-only three are pinned against the real controller in
    test_controller.py's biconditional test.)"""
    enabled = set(enabled_operator_actions(phase))
    for action, command in OPERATOR_ACTION_COMMAND.items():
        assert (action in enabled) is (phase in COMMAND_PHASE_MATRIX[command])


def test_enabled_actions_returns_declaration_order() -> None:
    """A stable, snapshot-friendly order (OperatorAction declaration order)."""
    enabled = enabled_operator_actions(RoastPhase.PREHEATING)
    ordered = [a for a in OperatorAction if a in set(enabled)]
    assert enabled == ordered


def test_enabled_actions_empty_of_writes_in_complete() -> None:
    """COMPLETE: no MCP-write action is permitted except e-stop (always), and
    acknowledge_recovery/acknowledge_fault are excluded (not their phase) — only
    the ungated advisory toggles + e-stop remain."""
    enabled = set(enabled_operator_actions(RoastPhase.COMPLETE))
    assert enabled == {
        OperatorAction.EMERGENCY_STOP,
        OperatorAction.PAUSE_ADVISORY,
        OperatorAction.RESUME_ADVISORY,
    }


def test_enabled_actions_in_faulted_allow_cooling_drop_and_acknowledge() -> None:
    """FAULTED (#206 + #210): the operable-faulted state must surface the cooling
    controls (start/stop), DROP BEANS (#210 — dump the beans out of a hot drum so
    they stop scorching after an abort), e-stop (always), and acknowledge_fault —
    so a fault never strands a physically-running machine or scorching beans —
    plus the ungated advisory toggles. SET_HEAT is NOT here (heat stays off);
    acknowledge_recovery is excluded (not the recovery phase)."""
    enabled = set(enabled_operator_actions(RoastPhase.FAULTED))
    assert enabled == {
        OperatorAction.START_COOLING,
        OperatorAction.STOP_COOLING,
        OperatorAction.DROP_BEANS,
        OperatorAction.EMERGENCY_STOP,
        OperatorAction.ACKNOWLEDGE_FAULT,
        OperatorAction.PAUSE_ADVISORY,
        OperatorAction.RESUME_ADVISORY,
    }


def test_every_operator_action_is_reachable_in_some_phase() -> None:
    """Every direct controller action is enabled in at least one phase.

    D212's composite action, D216's recovered-run End, and D220's missing
    safety-record initialisation are deliberately absent: all require API-owned,
    lease-bound durable proof rather than a controller phase. Keeping them out
    of this matrix prevents a future controller-only route from bypassing that
    proof.
    """
    reachable = {a for phase in RoastPhase for a in enabled_operator_actions(phase)}
    direct_actions = set(OperatorAction) - {
        OperatorAction.STOP_COOLING_AND_ACKNOWLEDGE,
        OperatorAction.END_RECOVERED_RUN,
        OperatorAction.INITIALIZE_SAFETY_RECORD,
        OperatorAction.RETIRE_STRANDED_FAULT,
    }
    assert reachable == direct_actions
    assert OperatorAction.STOP_COOLING_AND_ACKNOWLEDGE not in reachable
    assert OperatorAction.END_RECOVERED_RUN not in reachable
    assert OperatorAction.INITIALIZE_SAFETY_RECORD not in reachable
    assert OperatorAction.RETIRE_STRANDED_FAULT not in reachable


def test_emergency_stop_matrix_row_is_every_phase() -> None:
    """The matrix must never contradict the E3-S4 e-stop invariant."""
    assert COMMAND_PHASE_MATRIX[RoastCommand.EMERGENCY_STOP] == frozenset(RoastPhase)


def test_set_heat_never_valid_without_active_control() -> None:
    """Heat is rejected in every phase outside preheating/roasting/development
    — including cooling, faulted, and recovery (no-auto-resume support)."""
    for phase in (
        RoastPhase.IDLE,
        RoastPhase.STARTING,
        RoastPhase.COOLING,
        RoastPhase.COMPLETE,
        RoastPhase.FAULTED,
        RoastPhase.OPERATOR_RECOVERY_REQUIRED,
    ):
        evaluation = policy_for_matrix().evaluate_command_phase(
            command=RoastCommand.SET_HEAT, phase=phase
        )
        assert evaluation.verdict is SafetyVerdict.REJECT


def policy_for_matrix() -> SafetyPolicy:
    return SafetyPolicy(SafetyLimits())


@pytest.mark.parametrize("transition", ["t0", "first_crack"])
@pytest.mark.parametrize("source", list(RoastEventSource))
def test_event_source_validity(
    policy: SafetyPolicy, transition: str, source: RoastEventSource
) -> None:
    """FC/T0 transitions: MCP detection and operator action only."""
    evaluation = policy.evaluate_event_source(
        transition=transition,  # pyright: ignore[reportArgumentType]
        source=source,
    )
    assert evaluation.rule == "event_source_validity"
    if source in (RoastEventSource.MCP, RoastEventSource.OPERATOR):
        assert evaluation.verdict is SafetyVerdict.ALLOW
    else:
        assert evaluation.verdict is SafetyVerdict.REJECT


@pytest.mark.parametrize("transition", ["t0", "first_crack"])
@pytest.mark.parametrize("source", list(RoastEventSource))
def test_event_source_validity_operator_only(
    policy: SafetyPolicy, transition: str, source: RoastEventSource
) -> None:
    """#1116: operator_only rejects MCP for first crack only; T0 and the
    operator are unchanged, and non-MCP/operator sources stay rejected."""
    evaluation = policy.evaluate_event_source(
        transition=transition,  # pyright: ignore[reportArgumentType]
        source=source,
        operator_only_first_crack=True,
    )
    accepted = source is RoastEventSource.OPERATOR or (
        source is RoastEventSource.MCP and transition == "t0"
    )
    assert evaluation.verdict is (SafetyVerdict.ALLOW if accepted else SafetyVerdict.REJECT)
    if source is RoastEventSource.MCP and transition == "first_crack":
        assert "shadow evidence" in evaluation.reason


@pytest.mark.parametrize(
    ("bean", "verdict"),
    [
        (None, SafetyVerdict.REJECT),
        (41.0, SafetyVerdict.REJECT),
        (149.9, SafetyVerdict.REJECT),
        (150.0, SafetyVerdict.ALLOW),
        (189.0, SafetyVerdict.ALLOW),
    ],
)
def test_operator_first_crack_plausibility_floor(
    policy: SafetyPolicy, bean: float | None, verdict: SafetyVerdict
) -> None:
    """#1116: inclusive floor; no reading fails closed."""
    evaluation = policy.evaluate_operator_first_crack_plausibility(
        bean_temp_c=bean, min_bean_temp_c=150.0
    )
    assert evaluation.rule == "operator_first_crack_plausibility"
    assert evaluation.verdict is verdict
    assert evaluation.reason


def test_advisor_can_never_drive_t0_or_fc(policy: SafetyPolicy) -> None:
    """The talk's core invariant, stated directly."""
    for transition in ("t0", "first_crack"):
        evaluation = policy.evaluate_event_source(
            transition=transition,  # pyright: ignore[reportArgumentType]
            source=RoastEventSource.ADVISOR,
        )
        assert evaluation.verdict is SafetyVerdict.REJECT
        assert "operator" in evaluation.reason


def test_e3_s5_evaluations_are_persisted_ready(policy: SafetyPolicy) -> None:
    evaluations = [
        policy.evaluate_command_phase(command=RoastCommand.SET_HEAT, phase=RoastPhase.COOLING),
        policy.evaluate_command_phase(
            command=RoastCommand.DROP_BEANS, phase=RoastPhase.DEVELOPMENT
        ),
        policy.evaluate_event_source(transition="t0", source=RoastEventSource.MCP),
        policy.evaluate_event_source(transition="first_crack", source=RoastEventSource.SAFETY),
    ]
    for evaluation in evaluations:
        assert evaluation.rule
        assert evaluation.reason
