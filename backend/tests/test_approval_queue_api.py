from .conftest import console_response, read_console_source
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from autonomy.action_models import ActionPlan, ActionStatus, ActionTarget, RiskLevel
from autonomy import api


def _plan(action_id: str, status: ActionStatus) -> ActionPlan:
    plan = ActionPlan(
        action_type="review_instance_state",
        target=ActionTarget(resource_type="ec2_instance", resource_id=action_id),
        reason="Review the instance state.",
        risk=RiskLevel.LOW,
    )
    plan.action_id = action_id
    plan.status = status
    return plan


def _request(tenant_id: str | None = None):
    return SimpleNamespace(state=SimpleNamespace(
        tenant_scoped=tenant_id is not None,
        tenant_id=tenant_id,
    ))


def test_approval_queue_filters_pending_and_paginates(monkeypatch):
    plans = {
        "pending-old": _plan("pending-old", ActionStatus.PENDING_APPROVAL),
        "approved": _plan("approved", ActionStatus.APPROVED),
        "pending-new": _plan("pending-new", ActionStatus.PENDING_APPROVAL),
    }
    monkeypatch.setattr(api, "_plan_registry", plans)
    monkeypatch.setattr(api, "_plan_tenants", {key: "tenant-a" for key in plans})

    first_page = api.list_pending_approvals(_request("tenant-a"), limit=1)
    second_page = api.list_pending_approvals(_request("tenant-a"), limit=1, offset=1)

    assert first_page["total"] == 2
    assert first_page["approvals"][0]["action_id"] == "pending-old"
    assert second_page["approvals"][0]["action_id"] == "pending-new"
    assert first_page["approvals"][0]["created_at"]

    newest_first = api.list_pending_approvals(_request("tenant-a"), sort="newest")
    assert newest_first["approvals"][0]["action_id"] == "pending-new"


def test_approval_queue_is_scoped_to_authenticated_tenant(monkeypatch):
    plans = {
        "a": _plan("a", ActionStatus.PENDING_APPROVAL),
        "b": _plan("b", ActionStatus.PENDING_APPROVAL),
    }
    monkeypatch.setattr(api, "_plan_registry", plans)
    monkeypatch.setattr(api, "_plan_tenants", {"a": "tenant-a", "b": "tenant-b"})

    result = api.list_pending_approvals(_request("tenant-a"))

    assert result["total"] == 1
    assert [item["action_id"] for item in result["approvals"]] == ["a"]


def test_approval_queue_filters_search_risk_and_resource_before_pagination(monkeypatch):
    ec2 = _plan("ec2-target", ActionStatus.PENDING_APPROVAL)
    ec2.risk = RiskLevel.HIGH
    ec2.reason = "Investigate payment worker"
    s3 = _plan("s3-target", ActionStatus.PENDING_APPROVAL)
    s3.target.resource_type = "s3_bucket"
    s3.risk = RiskLevel.HIGH
    other_risk = _plan("other-risk", ActionStatus.PENDING_APPROVAL)
    other_risk.risk = RiskLevel.LOW
    monkeypatch.setattr(api, "_plan_registry", {
        "ec2-target": ec2, "s3-target": s3, "other-risk": other_risk,
    })

    result = api.list_pending_approvals(
        _request(), risk=RiskLevel.HIGH, resource_type=" ec2_instance ",
        search=" PAYMENT ", limit=1,
    )

    assert result["total"] == 1
    assert [item["action_id"] for item in result["approvals"]] == ["ec2-target"]


def test_approval_queue_search_includes_action_id_and_returns_empty_page(monkeypatch):
    monkeypatch.setattr(api, "_plan_registry", {
        "specific-run-42": _plan("specific-run-42", ActionStatus.PENDING_APPROVAL),
    })

    result = api.list_pending_approvals(_request(), search="RUN-42", offset=5)

    assert result["total"] == 1
    assert result["approvals"] == []
    assert result["offset"] == 5


def test_approval_queue_rejects_oversized_search():
    with pytest.raises(HTTPException) as error:
        api.list_pending_approvals(_request(), search="x" * 201)

    assert error.value.status_code == 422


def test_approval_queue_rejects_unknown_sort_order():
    with pytest.raises(HTTPException, match="sort must be oldest or newest") as error:
        api.list_pending_approvals(_request(), sort="priority")

    assert error.value.status_code == 422


def test_approval_queue_http_rejects_invalid_risk_filter():
    app = FastAPI()
    app.include_router(api.router)

    response = TestClient(app).get("/autonomy/approvals?risk=extreme")

    assert response.status_code == 422


def test_approval_console_exposes_and_submits_filters():
    from pathlib import Path

    html = read_console_source()

    assert 'id="approvalSearch"' in html
    assert 'id="approvalRisk"' in html
    assert 'id="approvalResourceType"' in html
    assert 'id="approvalSort"' in html
    assert "query.set('search',$('approvalSearch').value.trim())" in html
    assert "query.set('risk',$('approvalRisk').value)" in html
    assert "query.set('resource_type',$('approvalResourceType').value)" in html
    assert "query.set('sort',$('approvalSort').value)" in html
    assert "p.created_at?new Date(p.created_at).toLocaleString()" in html


@pytest.mark.parametrize("kwargs", [{"limit": 0}, {"limit": 201}, {"offset": -1}])
def test_approval_queue_rejects_invalid_pagination(kwargs):
    with pytest.raises(HTTPException) as error:
        api.list_pending_approvals(_request(), **kwargs)

    assert error.value.status_code == 422


def test_reject_plan_records_authenticated_reviewer_and_reason(monkeypatch):
    plan = _plan("pending", ActionStatus.PENDING_APPROVAL)
    monkeypatch.setattr(api, "_plan_registry", {"pending": plan})
    monkeypatch.setattr(api, "_plan_tenants", {"pending": "tenant-a"})
    request = _request("tenant-a")
    request.state.principal = SimpleNamespace(subject="reviewer-a")

    result = api.reject_plan(
        "pending", api.RejectionRequest(reason="   Outside approved scope. "), request
    )

    assert result["action"]["status"] == "rejected"
    assert result["action"]["decision_by"] == "reviewer-a"
    assert result["action"]["decision_reason"] == "Outside approved scope."


def test_cancel_plan_records_authenticated_actor(monkeypatch):
    plan = _plan("pending", ActionStatus.PENDING_APPROVAL)
    monkeypatch.setattr(api, "_plan_registry", {"pending": plan})
    monkeypatch.setattr(api, "_plan_tenants", {"pending": "tenant-a"})
    request = _request("tenant-a")
    request.state.principal = SimpleNamespace(subject="operator-a")

    result = api.cancel_plan("pending", request)

    assert result["action"]["status"] == "cancelled"
    assert result["action"]["decision_by"] == "operator-a"
    assert result["action"]["decision_reason"] is None


def test_reject_plan_hides_foreign_tenant_action():
    request = _request("tenant-a")

    with pytest.raises(HTTPException) as error:
        api.reject_plan("foreign", api.RejectionRequest(reason="Not in scope."), request)

    assert error.value.status_code == 404


def test_rejection_request_requires_nonblank_reason():
    with pytest.raises(ValueError):
        api.RejectionRequest(reason="   ")



def test_approve_plan_records_authenticated_actor_and_tenant_audit(monkeypatch):
    plan = _plan("pending-approval", ActionStatus.PENDING_APPROVAL)
    monkeypatch.setattr(api, "_plan_registry", {"pending-approval": plan})
    monkeypatch.setattr(api, "_plan_tenants", {"pending-approval": "tenant-a"})
    request = _request("tenant-a")
    request.state.principal = SimpleNamespace(subject="reviewer-a")
    persisted = {}
    monkeypatch.setattr(
        api, "_persist_plan",
        lambda action, audit_event=None: persisted.update(
            action=action, audit_event=audit_event
        ),
    )

    result = api.approve_plan("pending-approval", request)

    assert result["action"]["status"] == "approved"
    assert result["action"]["decision_by"] == "reviewer-a"
    assert persisted["audit_event"]["actor_id"] == "reviewer-a"
    assert persisted["audit_event"]["details"] == {"tenant_id": "tenant-a"}
    assert persisted["audit_event"]["event"] == "plan_approved"
