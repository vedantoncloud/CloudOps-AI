import pytest

from autonomy.action_models import ActionPlan, ActionStatus, ActionTarget, RiskLevel
from autonomy.audit import AuditTrail
from autonomy.execution_verification import ExecutionVerificationBridge
from autonomy.executor import ExecutionResult


class InvalidStatusExecutor:
    def __init__(self, result):
        self.result = result

    def execute(self, action, *, dry_run=True):
        action.status = ActionStatus.EXECUTING
        return self.result


def test_non_executing_result_is_rejected_before_execution_audit():
    action = ActionPlan(
        action_type="review_instance_state",
        target=ActionTarget(resource_type="ec2_instance", resource_id="i-123"),
        reason="regression test",
        risk=RiskLevel.LOW,
        requires_approval=True,
        rollback_available=True,
        status=ActionStatus.APPROVED,
        action_id="act-invalid-result-status",
    )
    audit = AuditTrail()
    result = ExecutionResult(
        action_id=action.action_id,
        status=ActionStatus.FAILED,
        dry_run=True,
        executed=False,
        successful=False,
        message="malformed executor result",
        details={},
    )
    bridge = ExecutionVerificationBridge(
        executor=InvalidStatusExecutor(result),
        audit_trail=audit,
    )

    with pytest.raises(
        ValueError,
        match="Execution result must represent an executing action",
    ):
        bridge.execute_and_verify(action)

    assert audit.get_events(action.action_id) == []
