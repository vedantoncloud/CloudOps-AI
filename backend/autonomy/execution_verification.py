from dataclasses import dataclass, field
from typing import Any, Callable

from autonomy.action_models import ActionPlan, ActionStatus
from autonomy.audit import AuditTrail
from autonomy.executor import ActionExecutor, ExecutionResult
from autonomy.verifier import ActionVerifier


class VerificationOutcome(str):
    VERIFIED = "verified"
    FAILED = "failed"


@dataclass(frozen=True)
class ExecutionVerificationResult:
    action_id: str
    old_status: str
    new_status: str
    execution_result: ExecutionResult
    verified: bool
    verification_outcome: str
    audit_event_count: int
    evidence: dict[str, Any] = field(default_factory=dict)

    @property
    def successful(self) -> bool:
        return self.verified

    @property
    def requires_rollback(self) -> bool:
        return self.new_status == ActionStatus.ROLLBACK_REQUIRED.value


class ExecutionVerificationBridge:
    """Connect bounded execution, verification, and lifecycle auditing.

    The bridge reuses the existing ActionExecutor and ActionVerifier.
    Real infrastructure mutation remains disabled by ActionExecutor.
    """

    def __init__(
        self,
        *,
        executor: ActionExecutor | None = None,
        verifier: ActionVerifier | None = None,
        audit_trail: AuditTrail | None = None,
    ) -> None:
        self.executor = executor or ActionExecutor()
        self.verifier = verifier or ActionVerifier()
        self.audit_trail = audit_trail or AuditTrail()

    def execute_and_verify(
        self,
        action: ActionPlan,
        *,
        dry_run: bool = True,
        execution_hook: Callable[[ActionPlan, ExecutionResult], None] | None = None,
        verification_details: dict[str, Any] | None = None,
        actor_id: str | None = None,
        tenant_id: str | None = None,
    ) -> ExecutionVerificationResult:
        self._validate_action(action)

        if action.status != ActionStatus.APPROVED:
            raise PermissionError(
                "Action must be approved before execution."
            )

        old_status = action.status.value

        execution_result = self.executor.execute(
            action,
            dry_run=dry_run,
        )

        # Validate identity before writing lifecycle audit events. This keeps
        # a mismatched executor result from being recorded as a valid event.
        self._validate_execution_result(action, execution_result)

        executing_status = action.status.value

        try:
            self.audit_trail.record(
                action_id=action.action_id,
                action_type=action.action_type,
                resource_type=action.target.resource_type,
                resource_id=action.target.resource_id,
                old_status=old_status,
                new_status=executing_status,
                event="action_execution_completed",
                actor_id=actor_id,
                details={
                    "dry_run": execution_result.dry_run,
                    "executed": execution_result.executed,
                    "successful": execution_result.successful,
                    "message": execution_result.message,
                    **dict(execution_result.details),
                    **({"tenant_id": tenant_id} if tenant_id is not None else {}),
                },
            )
        except Exception as exc:
            self._record_verification_failure(
                action,
                old_status=executing_status,
                event="action_execution_audit_failed",
                error=exc,
                actor_id=actor_id,
                tenant_id=tenant_id,
            )
            raise

        if execution_hook is not None:
            try:
                execution_hook(action, execution_result)
            except Exception as exc:
                self._record_verification_failure(
                    action,
                    old_status=executing_status,
                    event="action_execution_hook_failed",
                    error=exc,
                    actor_id=actor_id,
                    tenant_id=tenant_id,
                )
                raise

        try:
            verified_action = self.verifier.verify(
                action,
                execution_result,
            )
        except Exception as exc:
            self._record_verification_failure(
                action,
                old_status=executing_status,
                event="action_verification_failed",
                error=exc,
                actor_id=actor_id,
                tenant_id=tenant_id,
            )
            raise

        new_status = verified_action.status.value
        verified = verified_action.status == ActionStatus.SUCCEEDED
        outcome = (
            VerificationOutcome.VERIFIED
            if verified
            else VerificationOutcome.FAILED
        )

        details = {
            "verification_outcome": outcome,
            "execution_successful": execution_result.successful,
            "dry_run": execution_result.dry_run,
            "executed": execution_result.executed,
        }

        if verification_details:
            details.update(verification_details)

        try:
            self.audit_trail.record(
                action_id=action.action_id,
                action_type=action.action_type,
                resource_type=action.target.resource_type,
                resource_id=action.target.resource_id,
                old_status=executing_status,
                new_status=new_status,
                event="action_verification_completed",
                details={**details, **({"tenant_id": tenant_id} if tenant_id is not None else {})},
                actor_id=actor_id,
            )
        except Exception as exc:
            self._record_verification_failure(
                action,
                old_status=new_status,
                event="action_verification_audit_failed",
                error=exc,
                actor_id=actor_id,
                tenant_id=tenant_id,
            )
            raise

        events = self.audit_trail.get_events(action.action_id)

        return ExecutionVerificationResult(
            action_id=action.action_id,
            old_status=old_status,
            new_status=new_status,
            execution_result=execution_result,
            verified=verified,
            verification_outcome=outcome,
            audit_event_count=len(events),
            evidence={
                "action_id": action.action_id,
                "action_type": action.action_type,
                "resource_type": action.target.resource_type,
                "resource_id": action.target.resource_id,
                "execution_status": executing_status,
                "verification_status": new_status,
                "verification_outcome": outcome,
                "dry_run": execution_result.dry_run,
                "executed": execution_result.executed,
                "execution_successful": execution_result.successful,
                "audit_event_count": len(events),
            },
        )

    def verify(
        self,
        action: ActionPlan,
        execution_result: ExecutionResult,
        *,
        verification_details: dict[str, Any] | None = None,
        actor_id: str | None = None,
        tenant_id: str | None = None,
    ) -> ExecutionVerificationResult:
        """Verify an already completed execution result and audit it."""
        self._validate_action(action)
        self._validate_execution_result(action, execution_result)

        old_status = action.status.value

        try:
            verified_action = self.verifier.verify(
                action,
                execution_result,
            )
        except Exception as exc:
            self._record_verification_failure(
                action,
                old_status=old_status,
                event="action_verification_failed",
                error=exc,
                actor_id=actor_id,
                tenant_id=tenant_id,
            )
            raise

        new_status = verified_action.status.value
        verified = verified_action.status == ActionStatus.SUCCEEDED
        outcome = (
            VerificationOutcome.VERIFIED
            if verified
            else VerificationOutcome.FAILED
        )

        details = {
            "verification_outcome": outcome,
            "execution_successful": execution_result.successful,
            "dry_run": execution_result.dry_run,
            "executed": execution_result.executed,
        }

        if verification_details:
            details.update(verification_details)

        try:
            self.audit_trail.record(
                action_id=action.action_id,
                action_type=action.action_type,
                resource_type=action.target.resource_type,
                resource_id=action.target.resource_id,
                old_status=old_status,
                new_status=new_status,
                event="action_verification_completed",
                details={**details, **({"tenant_id": tenant_id} if tenant_id is not None else {})},
                actor_id=actor_id,
            )
        except Exception as exc:
            self._record_verification_failure(
                action,
                old_status=new_status,
                event="action_verification_audit_failed",
                error=exc,
                actor_id=actor_id,
                tenant_id=tenant_id,
            )
            raise

        events = self.audit_trail.get_events(action.action_id)

        return ExecutionVerificationResult(
            action_id=action.action_id,
            old_status=old_status,
            new_status=new_status,
            execution_result=execution_result,
            verified=verified,
            verification_outcome=outcome,
            audit_event_count=len(events),
            evidence={
                "action_id": action.action_id,
                "action_type": action.action_type,
                "resource_type": action.target.resource_type,
                "resource_id": action.target.resource_id,
                "execution_status": old_status,
                "verification_status": new_status,
                "verification_outcome": outcome,
                "dry_run": execution_result.dry_run,
                "executed": execution_result.executed,
                "execution_successful": execution_result.successful,
                "audit_event_count": len(events),
            },
        )

    def _record_verification_failure(
        self,
        action: ActionPlan,
        *,
        old_status: str,
        event: str,
        error: Exception,
        actor_id: str | None,
        tenant_id: str | None,
    ) -> None:
        """Leave an executing action in an explicit recovery state on failure.

        This records a rollback requirement only; it never performs a rollback
        or infrastructure mutation. Exception text is deliberately omitted
        from the audit payload to avoid leaking provider credentials/details.
        """
        if action.status not in {
            ActionStatus.EXECUTING,
            ActionStatus.SUCCEEDED,
            ActionStatus.FAILED,
        }:
            return

        action.status = (
            ActionStatus.ROLLBACK_REQUIRED
            if action.rollback_available
            else ActionStatus.FAILED
        )
        details = {
            "failure_stage": event,
            "exception_type": type(error).__name__,
            "rollback_required": action.status == ActionStatus.ROLLBACK_REQUIRED,
            "message": "Lifecycle verification failed; inspect protected application logs.",
        }
        if tenant_id is not None:
            details["tenant_id"] = tenant_id

        try:
            self.audit_trail.record(
                action_id=action.action_id,
                action_type=action.action_type,
                resource_type=action.target.resource_type,
                resource_id=action.target.resource_id,
                old_status=old_status,
                new_status=action.status.value,
                event=event,
                details=details,
                actor_id=actor_id,
            )
        except Exception:
            # Preserve the recovery state and original failure if audit storage
            # is unavailable; reconciliation can repair the missing record.
            pass

    def _validate_action(self, action: ActionPlan) -> None:
        if not action.action_id or not action.action_id.strip():
            raise ValueError("action_id cannot be empty")

        if not action.action_type or not action.action_type.strip():
            raise ValueError("action_type cannot be empty")

        if (
            not action.target.resource_type
            or not action.target.resource_type.strip()
        ):
            raise ValueError("resource_type cannot be empty")

        if (
            not action.target.resource_id
            or not action.target.resource_id.strip()
        ):
            raise ValueError("resource_id cannot be empty")

    @staticmethod
    def _validate_execution_result(
        action: ActionPlan,
        execution_result: ExecutionResult,
    ) -> None:
        if execution_result.action_id != action.action_id:
            raise ValueError(
                "Execution result does not match the action being verified."
            )
        if execution_result.status != ActionStatus.EXECUTING:
            raise ValueError(
                "Execution result must represent an executing action."
            )
