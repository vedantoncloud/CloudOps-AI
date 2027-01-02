from fastapi import FastAPI
from fastapi.testclient import TestClient

from autonomy.audit import AuditTrail
from autonomy.audit_api import audit_trail, router
from autonomy.gitops import GitOpsChange, GitOpsEngine
from auth import AccessControlMiddleware, Principal


def make_client():
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def make_change_set():
    return GitOpsEngine().create_change_set(
        source_action_id="action-audit-1",
        changes=[
            GitOpsChange(
                resource_type="ec2",
                resource_id="i-12345678",
                field="desired_state",
                current_value="running",
                desired_value="stopped",
                reason="audit test",
            )
        ],
        requires_approval=True,
    )


def test_audit_trail_records_and_filters_events():
    trail = AuditTrail()

    event = trail.record(
        action_id="action-1",
        action_type="scale",
        resource_type="ec2",
        resource_id="i-123",
        old_status="pending",
        new_status="approved",
        event="approved",
        details={"approved_by": "operator"},
    )

    assert event.action_id == "action-1"
    assert event.new_status == "approved"
    assert trail.get_events("action-1") == [event]
    assert trail.get_events("missing") == []


def test_audit_api_lists_events():
    client = make_client()
    audit_trail.clear()

    audit_trail.record(
        action_id="action-api-1",
        action_type="scale",
        resource_type="ec2",
        resource_id="i-api",
        old_status="pending_approval",
        new_status="approved",
        event="approved",
        details={"approved_by": "operator"},
    )

    response = client.get("/autonomy/audit/events")

    assert response.status_code == 200
    data = response.json()

    assert len(data) == 1
    assert data[0]["action_id"] == "action-api-1"
    assert data[0]["event"] == "approved"
    assert data[0]["details"]["approved_by"] == "operator"


def test_audit_api_filters_by_action_id():
    client = make_client()
    audit_trail.clear()

    for action_id in ["action-a", "action-b"]:
        audit_trail.record(
            action_id=action_id,
            action_type="scale",
            resource_type="ec2",
            resource_id=action_id,
            old_status="pending",
            new_status="approved",
            event="approved",
        )

    response = client.get(
        "/autonomy/audit/events",
        params={"action_id": "action-b"},
    )

    assert response.status_code == 200
    data = response.json()

    assert len(data) == 1
    assert data[0]["action_id"] == "action-b"


def test_gitops_approval_can_be_audited():
    audit_trail.clear()

    change_set = make_change_set()
    GitOpsEngine().approve(change_set, "operator")

    audit_trail.record(
        action_id=change_set.source_action_id,
        action_type="gitops_change",
        resource_type="infrastructure",
        resource_id=change_set.change_id,
        old_status="pending_approval",
        new_status="approved",
        event="gitops_approved",
        details={"approved_by": "operator"},
    )

    events = audit_trail.get_events(change_set.source_action_id)

    assert len(events) == 1
    assert events[0].event == "gitops_approved"
    assert events[0].details["approved_by"] == "operator"


def test_gitops_apply_and_verify_can_be_audited():
    audit_trail.clear()

    change_set = make_change_set()
    engine = GitOpsEngine()
    engine.approve(change_set, "operator")

    apply_result = engine.apply(change_set, dry_run=True)

    audit_trail.record(
        action_id=change_set.source_action_id,
        action_type="gitops_change",
        resource_type="infrastructure",
        resource_id=change_set.change_id,
        old_status="approved",
        new_status=apply_result.status.value,
        event="gitops_applied",
        details={
            "dry_run": apply_result.dry_run,
            "applied_changes": apply_result.applied_changes,
        },
    )

    verified = engine.verify(change_set)

    audit_trail.record(
        action_id=change_set.source_action_id,
        action_type="gitops_change",
        resource_type="infrastructure",
        resource_id=change_set.change_id,
        old_status="applied",
        new_status=change_set.status.value,
        event="gitops_verified",
        details={"verified": verified},
    )

    events = audit_trail.get_events(change_set.source_action_id)

    assert [event.event for event in events] == [
        "gitops_applied",
        "gitops_verified",
    ]
    assert events[-1].new_status == "verified"


def test_rejected_gitops_change_can_be_audited():
    audit_trail.clear()

    change_set = make_change_set()
    GitOpsEngine().reject(change_set, "operator", "unsafe change")

    audit_trail.record(
        action_id=change_set.source_action_id,
        action_type="gitops_change",
        resource_type="infrastructure",
        resource_id=change_set.change_id,
        old_status="pending_approval",
        new_status="rejected",
        event="gitops_rejected",
        details={
            "rejected_by": "operator",
            "reason": "unsafe change",
        },
    )

    events = audit_trail.get_events(change_set.source_action_id)

    assert len(events) == 1
    assert events[0].event == "gitops_rejected"
    assert events[0].new_status == "rejected"



def test_audit_event_list_and_export_enforce_tenant_and_actor_visibility():
    audit_trail.clear()
    for action_id, tenant_id, actor_id in (
        ("tenant-a-own", "tenant-a", "alice"),
        ("tenant-a-peer", "tenant-a", "bob"),
        ("tenant-b-peer", "tenant-b", "carol"),
    ):
        audit_trail.record(
            action_id=action_id,
            action_type="review",
            resource_type="ec2",
            resource_id=action_id,
            old_status="pending",
            new_status="approved",
            event="approved",
            details={"tenant_id": tenant_id},
            actor_id=actor_id,
        )

    tokens = {
        "operator-a": Principal("alice", "operator", "tenant-a"),
        "admin-a": Principal("dana", "admin", "tenant-a"),
        "reader-b": Principal("carol", "reader", "tenant-b"),
    }
    app = FastAPI()
    app.add_middleware(AccessControlMiddleware, mode="token", tokens=tokens)
    app.include_router(router)
    client = TestClient(app)

    operator_events = client.get(
        "/autonomy/audit/events",
        headers={"Authorization": "Bearer operator-a"},
    )
    assert operator_events.status_code == 200
    assert [item["action_id"] for item in operator_events.json()] == ["tenant-a-own"]

    forged_actor_filter = client.get(
        "/autonomy/audit/events",
        params={"actor_id": "bob"},
        headers={"Authorization": "Bearer operator-a"},
    )
    assert forged_actor_filter.status_code == 403

    admin_events = client.get(
        "/autonomy/audit/events",
        headers={"Authorization": "Bearer admin-a"},
    )
    assert admin_events.status_code == 200
    assert {item["action_id"] for item in admin_events.json()} == {
        "tenant-a-own", "tenant-a-peer"
    }

    admin_export = client.get(
        "/autonomy/audit/events/export",
        headers={"Authorization": "Bearer admin-a"},
    )
    assert admin_export.status_code == 200
    assert {line.split('"action_id": "')[1].split('"')[0]
            for line in admin_export.text.splitlines()} == {
        "tenant-a-own", "tenant-a-peer"
    }

    other_tenant_events = client.get(
        "/autonomy/audit/events",
        headers={"Authorization": "Bearer reader-b"},
    )
    assert other_tenant_events.status_code == 200
    assert [item["action_id"] for item in other_tenant_events.json()] == ["tenant-b-peer"]
