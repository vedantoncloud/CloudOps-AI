from .conftest import console_response, read_console_source
import csv
import io
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from auth import AccessControlMiddleware, Principal

from autonomy.gitops import GitOpsChange, GitOpsEngine
from autonomy.gitops_api import registry, router
from autonomy.gitops_registry import GitOpsConflictError


def make_app(*, auth=True):
    app = FastAPI()
    if auth:
        app.add_middleware(AccessControlMiddleware, mode="development", tokens={})
    app.include_router(router)
    return app


def make_tenant_client():
    app = make_app(auth=False)
    app.add_middleware(
        AccessControlMiddleware,
        mode="token",
        tokens={
            "tenant-a": Principal("alice", "operator", "tenant-a"),
            "tenant-b": Principal("bob", "operator", "tenant-b"),
            "tenant-a-admin": Principal("admin-alice", "admin", "tenant-a"),
        },
    )
    return TestClient(app)


def make_change_set(*, requires_approval=True, reason="Resize instance"):
    return GitOpsEngine().create_change_set(
        source_action_id="action-api",
        changes=[
            GitOpsChange(
                resource_type="ec2",
                resource_id="i-api-123",
                field="instance_type",
                desired_value="t3.large",
                current_value="t3.medium",
                reason=reason,
            )
        ],
        requires_approval=requires_approval,
    )


def setup_function():
    registry.clear()


def test_list_changes_starts_empty():
    client = TestClient(make_app())

    response = client.get("/autonomy/gitops/changes")

    assert response.status_code == 200
    assert response.json() == {"changes": [], "total": 0, "limit": 50, "offset": 0}


def test_get_missing_change_returns_404():
    client = TestClient(make_app())

    response = client.get(
        "/autonomy/gitops/changes/missing-change"
    )

    assert response.status_code == 404


def test_registered_change_can_be_fetched():
    change_set = make_change_set()
    registry.register(change_set)

    client = TestClient(make_app())

    response = client.get(
        f"/autonomy/gitops/changes/{change_set.change_id}"
    )

    assert response.status_code == 200

    data = response.json()

    assert data["change_id"] == change_set.change_id
    assert data["source_action_id"] == "action-api"
    assert data["status"] == "pending_approval"
    assert data["change_count"] == 1


def test_list_changes_returns_registered_changes():
    change_set = make_change_set()
    registry.register(change_set)

    client = TestClient(make_app())

    response = client.get("/autonomy/gitops/changes")

    assert response.status_code == 200
    assert response.json()["total"] == 1
    assert len(response.json()["changes"]) == 1


def test_pending_endpoint_returns_pending_changes():
    change_set = make_change_set()
    registry.register(change_set)

    client = TestClient(make_app())

    response = client.get(
        "/autonomy/gitops/changes/pending"
    )

    assert response.status_code == 200
    assert len(response.json()) == 1
    assert response.json()[0]["change_id"] == change_set.change_id


def test_approve_endpoint_changes_status():
    change_set = make_change_set()
    registry.register(change_set)

    client = TestClient(make_app())

    response = client.post(
        f"/autonomy/gitops/changes/{change_set.change_id}/approve",
        json={
            "approved_by": "operator",
        },
    )

    assert response.status_code == 200

    data = response.json()

    assert data["status"] == "approved"
    assert data["approved_by"] == "local-development"




def test_approve_stale_worker_conflict_returns_409(monkeypatch):
    change_set = make_change_set()
    registry.register(change_set)

    def raise_conflict(*args, **kwargs):
        raise GitOpsConflictError(
            "GitOps change set was modified by another worker; reload and retry"
        )

    monkeypatch.setattr(registry, "approve", raise_conflict)
    client = TestClient(make_app())

    response = client.post(
        f"/autonomy/gitops/changes/{change_set.change_id}/approve",
        json={"approved_by": "operator"},
    )

    assert response.status_code == 409
    assert response.json()["detail"] == (
        "GitOps change set was modified by another worker; reload and retry"
    )



def test_gitops_review_rejects_caller_supplied_identity_without_principal():
    change_set = make_change_set()
    registry.register(change_set)
    client = TestClient(make_app(auth=False))

    approved = client.post(
        f"/autonomy/gitops/changes/{change_set.change_id}/approve",
        json={"approved_by": "forged-admin"},
    )
    rejected = client.post(
        f"/autonomy/gitops/changes/{change_set.change_id}/reject",
        json={"rejected_by": "forged-reviewer", "reason": "Risk too high"},
    )

    assert approved.status_code == 401
    assert rejected.status_code == 401
    assert approved.json()["detail"] == "Authenticated principal required for GitOps review decisions"
    assert rejected.json()["detail"] == "Authenticated principal required for GitOps review decisions"
    assert change_set.status.value == "pending_approval"


def test_approve_missing_change_returns_404():
    client = TestClient(make_app())

    response = client.post(
        "/autonomy/gitops/changes/missing/approve",
        json={
            "approved_by": "operator",
        },
    )

    assert response.status_code == 404


def test_approve_empty_user_returns_422():
    change_set = make_change_set()
    registry.register(change_set)

    client = TestClient(make_app())

    response = client.post(
        f"/autonomy/gitops/changes/{change_set.change_id}/approve",
        json={
            "approved_by": "",
        },
    )

    assert response.status_code == 422


def test_reject_endpoint_changes_status():
    change_set = make_change_set()
    registry.register(change_set)

    client = TestClient(make_app())

    response = client.post(
        f"/autonomy/gitops/changes/{change_set.change_id}/reject",
        json={
            "rejected_by": "operator",
            "reason": "Risk too high",
        },
    )

    assert response.status_code == 200

    data = response.json()

    assert data["status"] == "rejected"
    assert data["metadata"]["rejected_by"] == "local-development"
    assert data["metadata"]["rejection_reason"] == "Risk too high"


def test_reject_missing_change_returns_404():
    client = TestClient(make_app())

    response = client.post(
        "/autonomy/gitops/changes/missing/reject",
        json={
            "rejected_by": "operator",
            "reason": "Risk too high",
        },
    )

    assert response.status_code == 404


def test_apply_before_approval_is_blocked():
    change_set = make_change_set()
    registry.register(change_set)

    client = TestClient(make_app())

    response = client.post(
        f"/autonomy/gitops/changes/{change_set.change_id}/apply",
        json={
            "dry_run": True,
        },
    )

    assert response.status_code == 200

    data = response.json()

    assert data["success"] is False
    assert data["status"] == "pending_approval"


def test_approved_change_can_be_dry_run_applied():
    change_set = make_change_set()
    registry.register(change_set)

    client = TestClient(make_app())

    approved = client.post(
        f"/autonomy/gitops/changes/{change_set.change_id}/approve",
        json={
            "approved_by": "operator",
        },
    )

    assert approved.status_code == 200

    response = client.post(
        f"/autonomy/gitops/changes/{change_set.change_id}/apply",
        json={
            "dry_run": True,
        },
    )

    assert response.status_code == 200

    data = response.json()

    assert data["success"] is True
    assert data["dry_run"] is True
    assert data["status"] == "applied"
    assert data["applied_changes"] == 1


def test_real_apply_is_rejected():
    change_set = make_change_set()
    registry.register(change_set)

    client = TestClient(make_app())

    client.post(
        f"/autonomy/gitops/changes/{change_set.change_id}/approve",
        json={
            "approved_by": "operator",
        },
    )

    response = client.post(
        f"/autonomy/gitops/changes/{change_set.change_id}/apply",
        json={
            "dry_run": False,
        },
    )

    assert response.status_code == 200

    data = response.json()

    assert data["success"] is False
    assert data["dry_run"] is False
    assert data["status"] == "failed"


def test_verify_after_dry_run_succeeds():
    change_set = make_change_set()
    registry.register(change_set)

    client = TestClient(make_app())

    client.post(
        f"/autonomy/gitops/changes/{change_set.change_id}/approve",
        json={
            "approved_by": "operator",
        },
    )

    applied = client.post(
        f"/autonomy/gitops/changes/{change_set.change_id}/apply",
        json={
            "dry_run": True,
        },
    )

    assert applied.json()["success"] is True

    response = client.post(
        f"/autonomy/gitops/changes/{change_set.change_id}/verify",
        json={
            "observed_values": {
                "ec2/i-api-123/instance_type": "t3.large",
            }
        },
    )

    assert response.status_code == 200

    data = response.json()

    assert data["verified"] is True
    assert data["status"] == "verified"


def test_verify_failure_is_reported():
    change_set = make_change_set()
    registry.register(change_set)

    client = TestClient(make_app())

    client.post(
        f"/autonomy/gitops/changes/{change_set.change_id}/approve",
        json={
            "approved_by": "operator",
        },
    )

    client.post(
        f"/autonomy/gitops/changes/{change_set.change_id}/apply",
        json={
            "dry_run": True,
        },
    )

    response = client.post(
        f"/autonomy/gitops/changes/{change_set.change_id}/verify",
        json={
            "observed_values": {
                "ec2/i-api-123/instance_type": "t3.medium",
            }
        },
    )

    assert response.status_code == 200

    data = response.json()

    assert data["verified"] is False
    assert data["status"] == "failed"


def test_verify_missing_change_returns_404():
    client = TestClient(make_app())

    response = client.post(
        "/autonomy/gitops/changes/missing/verify",
        json={
            "observed_values": {},
        },
    )

    assert response.status_code == 404


def test_gitops_change_lists_and_detail_are_tenant_scoped():
    owned = make_change_set()
    owned.metadata["tenant_id"] = "tenant-a"
    foreign = make_change_set()
    foreign.change_id = "change-foreign"
    foreign.metadata["tenant_id"] = "tenant-b"
    registry.register(owned)
    registry.register(foreign)
    client = make_tenant_client()
    headers = {"Authorization": "Bearer tenant-a"}

    listed = client.get("/autonomy/gitops/changes", headers=headers)
    assert [item["change_id"] for item in listed.json()["changes"]] == [owned.change_id]
    assert client.get(
        f"/autonomy/gitops/changes/{foreign.change_id}", headers=headers
    ).status_code == 404


def test_change_list_filters_search_and_status_before_pagination():
    first = make_change_set()
    first.change_id = "change-first"
    first.metadata["tenant_id"] = "tenant-a"
    second = make_change_set()
    second.change_id = "change-special-second"
    second.metadata["tenant_id"] = "tenant-a"
    foreign = make_change_set()
    foreign.change_id = "change-foreign"
    foreign.change_id = "change-special-foreign"
    foreign.metadata["tenant_id"] = "tenant-b"
    registry.register(first)
    registry.register(second)
    registry.register(foreign)
    client = make_tenant_client()

    response = client.get(
        "/autonomy/gitops/changes?search=SPECIAL&status=pending_approval&limit=1&offset=0",
        headers={"Authorization": "Bearer tenant-a"},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 1
    assert data["limit"] == 1
    assert [item["change_id"] for item in data["changes"]] == [second.change_id]


def test_change_list_paginates_newest_first_and_allows_empty_offset_page():
    older = make_change_set()
    older.change_id = "change-older"
    newer = make_change_set()
    newer.change_id = "change-newer"
    registry.register(older)
    registry.register(newer)
    client = TestClient(make_app())

    first = client.get("/autonomy/gitops/changes?limit=1&offset=0").json()
    beyond_end = client.get("/autonomy/gitops/changes?limit=1&offset=2").json()

    assert first["total"] == 2
    assert [item["change_id"] for item in first["changes"]] == [newer.change_id]
    assert beyond_end["total"] == 2
    assert beyond_end["changes"] == []


def test_change_list_rejects_invalid_status_and_bounds_page_size():
    client = TestClient(make_app())

    assert client.get("/autonomy/gitops/changes?status=unknown").status_code == 400
    assert client.get("/autonomy/gitops/changes?limit=201").status_code == 422


def test_foreign_gitops_change_cannot_be_mutated_and_actor_is_authenticated():
    foreign = make_change_set()
    foreign.metadata["tenant_id"] = "tenant-b"
    registry.register(foreign)
    client = make_tenant_client()
    headers = {"Authorization": "Bearer tenant-a"}

    denied = client.post(
        f"/autonomy/gitops/changes/{foreign.change_id}/approve",
        headers=headers,
        json={"approved_by": "forged"},
    )
    assert denied.status_code == 404
    assert foreign.status.value == "pending_approval"

    owned = make_change_set()
    owned.metadata["tenant_id"] = "tenant-a"
    owned.change_id = "change-owned"
    registry.register(owned)
    approved = client.post(
        f"/autonomy/gitops/changes/{owned.change_id}/approve",
        headers=headers,
        json={"approved_by": "forged"},
    )
    assert approved.status_code == 200
    assert approved.json()["approved_by"] == "alice"

    approval_events = [
        event
        for event in registry.audit_trail.get_events(action_id="action-api")
        if event.resource_id == owned.change_id
        and event.event == "gitops_change_approved"
    ]
    assert approval_events
    assert approval_events[-1].actor_id == "alice"

    rejected = make_change_set()
    rejected.metadata["tenant_id"] = "tenant-a"
    rejected.change_id = "change-rejected"
    registry.register(rejected)
    rejection = client.post(
        f"/autonomy/gitops/changes/{rejected.change_id}/reject",
        headers=headers,
        json={"rejected_by": "forged", "reason": "Policy requirements not met"},
    )
    assert rejection.status_code == 200
    assert rejection.json()["metadata"]["rejected_by"] == "alice"

    rejection_events = [
        event
        for event in registry.audit_trail.get_events(action_id="action-api")
        if event.resource_id == rejected.change_id
        and event.event == "gitops_change_rejected"
    ]
    assert rejection_events
    assert rejection_events[-1].actor_id == "alice"

def test_tenant_admin_gitops_reads_remain_scoped_to_own_tenant():
    owned = make_change_set(reason="Tenant A change")
    owned.change_id = "change-tenant-a-admin"
    owned.metadata["tenant_id"] = "tenant-a"
    foreign = make_change_set(reason="Tenant B secret change")
    foreign.change_id = "change-tenant-b-admin"
    foreign.metadata["tenant_id"] = "tenant-b"
    registry.register(owned)
    registry.register(foreign)
    client = make_tenant_client()
    headers = {"Authorization": "Bearer tenant-a-admin"}

    listed = client.get("/autonomy/gitops/changes", headers=headers)
    pending = client.get("/autonomy/gitops/changes/pending", headers=headers)
    exported = client.get("/autonomy/gitops/changes/export.csv", headers=headers)
    own_detail = client.get(
        f"/autonomy/gitops/changes/{owned.change_id}", headers=headers
    )
    foreign_detail = client.get(
        f"/autonomy/gitops/changes/{foreign.change_id}", headers=headers
    )

    assert listed.status_code == 200
    assert listed.json()["total"] == 1
    assert [item["change_id"] for item in listed.json()["changes"]] == [owned.change_id]
    assert pending.status_code == 200
    assert [item["change_id"] for item in pending.json()] == [owned.change_id]
    assert exported.status_code == 200
    assert owned.change_id in exported.text
    assert foreign.change_id not in exported.text
    assert own_detail.status_code == 200
    assert own_detail.json()["change_id"] == owned.change_id
    assert foreign_detail.status_code == 404


def test_gitops_csv_export_applies_search_status_and_tenant_scope():
    matching = make_change_set(reason="Resize production instance")
    matching.change_id = "change-matching"
    matching.metadata["tenant_id"] = "tenant-a"
    other = make_change_set()
    other.change_id = "change-other"
    other.metadata["tenant_id"] = "tenant-a"
    foreign = make_change_set()
    foreign.change_id = "change-foreign"
    foreign.metadata["tenant_id"] = "tenant-b"
    registry.register(matching)
    registry.register(other)
    registry.register(foreign)
    client = make_tenant_client()

    response = client.get(
        "/autonomy/gitops/changes/export.csv?status=pending_approval&search=PRODUCTION",
        headers={"Authorization": "Bearer tenant-a"},
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert 'attachment; filename="gitops-changes.csv"' in response.headers["content-disposition"]
    records = list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert len(records) == 1
    assert records[0]["Change ID"] == matching.change_id
    assert records[0]["Resource ID"] == "i-api-123"
    assert records[0]["Reason"] == "Resize production instance"


def test_gitops_csv_export_neutralizes_spreadsheet_formulas_and_handles_empty_result():
    change_set = make_change_set(reason='=HYPERLINK("https://example.invalid")')
    registry.register(change_set)
    client = TestClient(make_app())

    exported = client.get("/autonomy/gitops/changes/export.csv")
    records = list(csv.DictReader(io.StringIO(exported.content.decode("utf-8-sig"))))
    assert records[0]["Reason"].startswith("'=HYPERLINK")

    empty = client.get("/autonomy/gitops/changes/export.csv?search=does-not-match")
    assert empty.status_code == 200
    assert len(list(csv.reader(io.StringIO(empty.content.decode("utf-8-sig"))))) == 1


def test_gitops_csv_export_rejects_invalid_filters():
    client = TestClient(make_app())

    assert client.get("/autonomy/gitops/changes/export.csv?status=unknown").status_code == 400
    assert client.get("/autonomy/gitops/changes/export.csv?search=" + "x" * 201).status_code == 422

def test_gitops_export_is_available_in_console_with_current_filters_and_auth():
    console = read_console_source()

    assert 'id="exportGitops"' in console
    assert "$('exportGitops').addEventListener('click',exportGitops)" in console
    assert "/autonomy/gitops/changes/export.csv" in console
    assert "Authorization:'Bearer '+bearer" in console
    assert "query.set('status',status)" in console
    assert "query.set('search',search)" in console
