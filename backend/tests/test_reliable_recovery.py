from types import SimpleNamespace

from autonomy.action_models import ActionPlan, ActionStatus, ActionTarget, RiskLevel
from autonomy.executor import ExecutionResult
from autonomy.recovery import RecoveryCoordinator
from autonomy.reliable_recovery import ReliableRecoveryBoundary


class FailingCoordinator:
    def verify_and_recover(self, action, execution_result, *, rollback_successful=True):
        raise RuntimeError("https://internal.example/?access_token=do-not-expose")


class CompletedCoordinator:
    def verify_and_recover(self, action, execution_result, *, rollback_successful=True):
        action.status = "completed"
        return action


def test_recovery_exception_becomes_explicit_failure():
    action = SimpleNamespace(action_id="action-001", status=ActionStatus.FAILED)
    result = ReliableRecoveryBoundary(FailingCoordinator()).recover(
        action, SimpleNamespace(), run_id="run-001"
    )
    assert result.outcome == "failed"
    assert result.failed is True
    assert result.evidence["run_id"] == "run-001"
    assert result.evidence["failure"]["stage"] == "verification_or_recovery"
    assert result.evidence["failure"]["exception_type"] == "RuntimeError"
    assert result.evidence["failure"]["error_code"] == "recovery_failed"
    assert "message" not in result.evidence["failure"]
    assert "internal.example" not in str(result.evidence)
    assert "do-not-expose" not in str(result.evidence)


def test_recovery_does_not_retry():
    calls = {"count": 0}

    class CountingCoordinator:
        def verify_and_recover(self, action, execution_result, *, rollback_successful=True):
            calls["count"] += 1
            raise RuntimeError("one attempt")

    result = ReliableRecoveryBoundary(CountingCoordinator()).recover(
        SimpleNamespace(action_id="a", status=ActionStatus.FAILED),
        SimpleNamespace(),
    )
    assert result.failed is True
    assert calls["count"] == 1


def test_successful_recovery_boundary_preserves_completed_state():
    action = SimpleNamespace(action_id="action-002", status=ActionStatus.FAILED)
    result = ReliableRecoveryBoundary(CompletedCoordinator()).recover(
        action, SimpleNamespace(), run_id="run-002"
    )
    assert result.outcome == "completed"
    assert result.action.status == "completed"
    assert result.evidence["run_id"] == "run-002"
    assert result.evidence["action_id"] == "action-002"


def test_existing_recovery_coordinator_remains_usable():
    boundary = ReliableRecoveryBoundary(RecoveryCoordinator())
    assert boundary.coordinator is not None


def test_rollback_validation_is_not_reported_as_recovered():
    action = ActionPlan(
        action_type="review_instance_state",
        target=ActionTarget(resource_type="ec2", resource_id="i-validation"),
        reason="Validate rollback semantics.",
        risk=RiskLevel.MEDIUM,
        rollback_available=True,
        status=ActionStatus.EXECUTING,
    )
    execution_result = ExecutionResult(
        action_id=action.action_id,
        status=ActionStatus.EXECUTING,
        dry_run=True,
        executed=False,
        successful=False,
        message="Simulated execution failure.",
        details={},
    )

    result = ReliableRecoveryBoundary().recover(action, execution_result)

    assert result.outcome == "validated"
    assert result.validated is True
    assert result.recovered is False
    assert result.action.status == ActionStatus.ROLLBACK_VALIDATED
    assert result.evidence["rollback_validated"] is True
