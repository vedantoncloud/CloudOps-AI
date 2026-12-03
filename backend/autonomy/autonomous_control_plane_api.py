"""Hardened FastAPI surface for the unified autonomous control plane."""

from __future__ import annotations

import hashlib
import json
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, field_validator

from autonomy.action_models import ActionPlan, ActionStatus, ActionTarget, RiskLevel
from autonomy.audit_api import audit_trail
from autonomy.approval_execution import ApprovalExecutionBridge
from autonomy.autonomous_control_plane import AutonomousControlPlane
from autonomy.autonomous_lifecycle import AutonomousLifecycleOrchestrator
from autonomy.provider import CloudProvider


router = APIRouter(
    prefix="/autonomy/control-plane",
    tags=["autonomous-control-plane"],
)

control_plane = AutonomousControlPlane(
    lifecycle=AutonomousLifecycleOrchestrator(
        audit_trail=audit_trail,
        approval_bridge=ApprovalExecutionBridge(
            execution_claim_store=audit_trail.claim_action_execution,
        ),
    )
)


class ReadOnlyAPIProvider(CloudProvider):
    """Provider-neutral dry-run adapter for the API surface."""

    @property
    def provider_name(self) -> str:
        return "aws"

    def get_ec2_instances(
        self,
        state: str | None = None,
        tag_filter: str | None = None,
    ) -> dict[str, Any]:
        return {"resources": [], "read_only": True}

    def get_ec2_summary(self) -> dict[str, Any]:
        return {"count": 0, "read_only": True}

    def get_s3_buckets(self) -> dict[str, Any]:
        return {"resources": [], "read_only": True}


_provider_registry: dict[str, CloudProvider] = {
    "aws": ReadOnlyAPIProvider(),
}


class ControlPlaneRunRequest(BaseModel):
    provider: str = "aws"
    resource_type: str
    resource_id: str
    action_type: str
    reason: str = "Autonomous control-plane request"
    risk: str = "medium"
    target: dict[str, Any] = Field(default_factory=dict)
    approved_by: str | None = None
    rejected_by: str | None = None
    rejection_reason: str | None = None
    idempotency_key: str | None = None
    idempotency_seen: bool = False
    dry_run: bool = True

    @field_validator(
        "provider",
        "resource_type",
        "resource_id",
        "action_type",
        mode="before",
    )
    @classmethod
    def validate_required_text(cls, value: Any) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("value cannot be empty")
        return value.strip()

    @field_validator("reason")
    @classmethod
    def normalize_reason(cls, value: str) -> str:
        value = value.strip()
        return value or "Autonomous control-plane request"

    @field_validator("risk")
    @classmethod
    def normalize_risk(cls, value: str) -> str:
        return value.strip().lower()

    @field_validator("idempotency_key")
    @classmethod
    def normalize_idempotency_key(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None


def _risk(value: str) -> RiskLevel:
    try:
        return RiskLevel(value.strip().lower())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid risk: {value}") from exc


def _target(payload: ControlPlaneRunRequest) -> ActionTarget:
    return ActionTarget(
        resource_type=payload.resource_type,
        resource_id=payload.resource_id,
    )


def _action(
    payload: ControlPlaneRunRequest,
    tenant_id: str | None = None,
) -> ActionPlan:
    # ApprovalExecutionBridge is shared by the process. Namespace its key by
    # tenant, resource, action, and idempotency key to prevent state collisions.
    if payload.idempotency_key is None:
        # Without an explicit idempotency key, every submission is a new
        # approval request and must not inherit an earlier approval.
        action_id = f"api-{uuid4().hex}"
    else:
        identity = json.dumps(
            [
                tenant_id,
                payload.resource_type,
                payload.resource_id,
                payload.action_type,
                payload.idempotency_key,
            ],
            separators=(",", ":"),
            ensure_ascii=True,
        )
        action_id = f"api-{hashlib.sha256(identity.encode('utf-8')).hexdigest()[:32]}"
    return ActionPlan(
        action_id=action_id,
        action_type=payload.action_type,
        target=_target(payload),
        reason=payload.reason,
        risk=_risk(payload.risk),
        status=ActionStatus.PENDING_APPROVAL,
    )


def _provider(name: str) -> CloudProvider:
    provider = _provider_registry.get(name.strip().lower())
    if provider is None:
        raise HTTPException(status_code=400, detail=f"Unknown provider: {name}")
    return provider


@router.post("/run")
def run_control_plane(payload: ControlPlaneRunRequest, request: Request) -> dict[str, Any]:
    try:
        tenant_id = (
            request.state.tenant_id
            if getattr(request.state, "tenant_scoped", False)
            else None
        )
        action = _action(payload, tenant_id=tenant_id)
        principal = getattr(request.state, "principal", None)
        actor_id = getattr(principal, "subject", None)

        # The request may select whether to submit an approval decision, but
        # its claimed reviewer name is never an identity source.
        approved_by = actor_id if payload.approved_by is not None else None
        rejected_by = actor_id if payload.rejected_by is not None else None
        if rejected_by is not None and not (payload.rejection_reason or "").strip():
            raise ValueError("rejection_reason is required when rejecting.")

        result = control_plane.run(
            provider=_provider(payload.provider),
            action=action,
            resource_type=payload.resource_type,
            resource_id=payload.resource_id,
            approved_by=approved_by,
            rejected_by=rejected_by,
            rejection_reason=payload.rejection_reason,
            idempotency_key=payload.idempotency_key,
            idempotency_seen=payload.idempotency_seen,
            dry_run=payload.dry_run,
            actor_id=actor_id,
            tenant_id=tenant_id,
        )

        return {
            "action_id": action.action_id,
            "outcome": result.outcome,
            "executed": result.executed,
            "governed": result.governed.evidence,
            "lifecycle": (
                None if result.lifecycle is None else result.lifecycle.evidence
            ),
            "evidence": result.evidence,
        }
    except HTTPException:
        raise
    except (ValueError, KeyError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail="Control-plane evaluation is unavailable",
        ) from exc
