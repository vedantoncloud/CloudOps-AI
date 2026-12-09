from dataclasses import dataclass
from enum import Enum
from typing import Any

from autonomy.action_models import ActionPlan, ActionStatus


class RecoveryDecision(str, Enum):
    NO_ACTION = "no_action"
    RECOVERY_REQUIRED = "recovery_required"


@dataclass(frozen=True)
class StartupRecoveryResult:
    action_id: str
    previous_status: ActionStatus
    decision: RecoveryDecision
    message: str
    details: dict[str, Any]


class StartupRecoveryManager:
    """Safely identify unfinished actions after an application restart.

    Startup recovery never executes infrastructure actions automatically.
    """

    RECOVERY_REQUIRED_STATUSES = frozenset({
        ActionStatus.EXECUTING,
        ActionStatus.VERIFYING,
        ActionStatus.ROLLBACK_REQUIRED,
    })

    def inspect(self, action: ActionPlan) -> StartupRecoveryResult:
        if action.status in self.RECOVERY_REQUIRED_STATUSES:
            return StartupRecoveryResult(
                action_id=action.action_id,
                previous_status=action.status,
                decision=RecoveryDecision.RECOVERY_REQUIRED,
                message=(
                    "Unfinished action detected after startup; "
                    "manual recovery handling is required."
                ),
                details={
                    "action_type": action.action_type,
                    "resource_type": action.target.resource_type,
                    "resource_id": action.target.resource_id,
                    "automatic_execution": False,
                },
            )

        return StartupRecoveryResult(
            action_id=action.action_id,
            previous_status=action.status,
            decision=RecoveryDecision.NO_ACTION,
            message="No startup recovery is required for this action.",
            details={
                "action_type": action.action_type,
                "resource_type": action.target.resource_type,
                "resource_id": action.target.resource_id,
                "automatic_execution": False,
            },
        )

    def inspect_all(
        self,
        actions: list[ActionPlan],
    ) -> list[StartupRecoveryResult]:
        return [self.inspect(action) for action in actions]

def build_recovery_snapshot(store) -> dict[str, Any]:
    """Inspect persisted plans without changing state or executing infrastructure actions."""
    stored_plans = store.load_all()
    manager = StartupRecoveryManager()
    results = manager.inspect_all([plan for plan, _tenant_id in stored_plans])
    recovery_required = []
    for (plan, tenant_id), result in zip(stored_plans, results):
        if result.decision != RecoveryDecision.RECOVERY_REQUIRED:
            continue
        recovery_required.append({
            "action_id": result.action_id,
            "tenant_id": tenant_id,
            "previous_status": result.previous_status.value,
            "decision": result.decision.value,
            "message": result.message,
            "details": result.details,
        })

    return {
        "status": "healthy",
        "scanned_at": __import__("datetime").datetime.now(
            __import__("datetime").timezone.utc
        ).isoformat(),
        "actions_scanned": len(stored_plans),
        "recovery_required_count": len(recovery_required),
        "recovery_required": recovery_required,
        "automatic_execution": False,
    }
