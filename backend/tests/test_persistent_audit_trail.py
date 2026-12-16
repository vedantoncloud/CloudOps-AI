import sqlite3

import pytest

from autonomy.persistent_audit_trail import PersistentAuditTrail


def record(trail, action_id="action-1"):
    return trail.record(
        action_id=action_id,
        action_type="review_instance_state",
        resource_type="ec2",
        resource_id="i-123",
        old_status="approved",
        new_status="executing",
        event="execution_started",
        details={"nested": {"value": 1}},
        actor_id="operator-1",
    )


def test_events_and_hash_chain_survive_reopening_database(tmp_path):
    database = tmp_path / "events.db"
    first = PersistentAuditTrail(database)
    record(first)
    record(first, "action-2")

    reopened = PersistentAuditTrail(database)
    assert [event.action_id for event in reopened.get_events()] == [
        "action-1",
        "action-2",
    ]
    assert reopened.get_integrity_diagnostics().valid
    assert reopened.get_integrity_diagnostics().event_count == 2
    assert reopened.get_integrity_snapshot() == (True, 2)
    assert reopened.verify_integrity()
    assert reopened.get_events("action-2")[0].actor_id == "operator-1"


def test_invalid_record_does_not_append_to_database(tmp_path):
    trail = PersistentAuditTrail(tmp_path / "events.db")
    with pytest.raises(ValueError, match="action_id cannot be empty"):
        trail.record(
            action_id=" ",
            action_type="review",
            resource_type="ec2",
            resource_id="i-123",
            old_status="approved",
            new_status="executing",
            event="started",
        )
    assert trail.get_events() == []
    assert trail.get_integrity_diagnostics().valid


def test_database_record_tampering_is_reported_at_first_bad_event(tmp_path):
    database = tmp_path / "events.db"
    trail = PersistentAuditTrail(database)
    record(trail)
    record(trail, "action-2")
    with sqlite3.connect(database) as connection:
        connection.execute(
            "UPDATE audit_events SET event_hash = ? WHERE sequence = 2",
            ("0" * 64,),
        )

    result = PersistentAuditTrail(database).get_integrity_diagnostics()
    assert (result.valid, result.event_count, result.first_invalid_index) == (
        False,
        2,
        1,
    )


def test_clear_removes_persisted_events_and_resets_integrity(tmp_path):
    database = tmp_path / "events.db"
    trail = PersistentAuditTrail(database)
    record(trail)
    trail.clear()

    reopened = PersistentAuditTrail(database)
    assert reopened.get_events() == []
    assert reopened.get_integrity_diagnostics().valid

def test_existing_sqlite_audit_database_adds_tenant_scope_and_backfills(tmp_path):
    import json
    import sqlite3

    database = tmp_path / "legacy-events.db"
    event = {
        "action_id": "legacy-tenant-event",
        "action_type": "test",
        "resource_type": "service",
        "resource_id": "legacy-resource",
        "old_status": "pending",
        "new_status": "completed",
        "event": "legacy_completed",
        "timestamp": "2026-01-01T00:00:00+00:00",
        "details": {"tenant_id": "tenant-legacy"},
        "actor_id": "legacy-actor",
    }
    with sqlite3.connect(database) as connection:
        connection.execute(
            "CREATE TABLE audit_events ("
            "sequence INTEGER PRIMARY KEY AUTOINCREMENT, "
            "event_json TEXT NOT NULL, event_hash TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO audit_events (event_json, event_hash) VALUES (?, ?)",
            (json.dumps(event), "legacy-hash"),
        )

    trail = PersistentAuditTrail(database)
    try:
        scoped = trail.get_events(tenant_id="tenant-legacy", tenant_scoped=True)
        assert [item.action_id for item in scoped] == ["legacy-tenant-event"]
        assert trail.get_events(tenant_id="other-tenant", tenant_scoped=True) == []
    finally:
        trail.close()



def test_execution_claim_survives_reopening_database(tmp_path):
    database = tmp_path / "execution-claims.db"
    first = PersistentAuditTrail(database)
    assert first.claim_action_execution("action-1") is True

    reopened = PersistentAuditTrail(database)
    assert reopened.claim_action_execution("action-1") is False
    assert reopened.claim_action_execution("action-2") is True


def test_independent_audit_trails_atomically_claim_same_action(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    database = tmp_path / "concurrent-execution-claims.db"
    trails = [PersistentAuditTrail(database), PersistentAuditTrail(database)]
    barrier = Barrier(3)

    def claim(trail):
        barrier.wait(timeout=5)
        return trail.claim_action_execution("shared-action")

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(claim, trail) for trail in trails]
        barrier.wait(timeout=5)
        results = [future.result(timeout=5) for future in futures]

    assert sorted(results) == [False, True]


def test_audit_clear_does_not_release_execution_claims(tmp_path):
    trail = PersistentAuditTrail(tmp_path / "clear-claims.db")
    assert trail.claim_action_execution("action-1") is True
    trail.clear()

    assert trail.claim_action_execution("action-1") is False



def test_legacy_sqlite_detects_deleted_tail_event_against_autoincrement_sequence(tmp_path):
    database = tmp_path / "deleted-tail.db"
    trail = PersistentAuditTrail(database)
    record(trail, "action-1")
    record(trail, "action-2")

    with sqlite3.connect(database) as connection:
        connection.execute("DELETE FROM audit_events WHERE sequence = 2")

    result = trail.get_integrity_diagnostics()
    assert (result.valid, result.event_count, result.first_invalid_index) == (
        False,
        1,
        1,
    )
    with pytest.raises(ValueError, match="head is inconsistent"):
        trail.get_verifiable_export()


def test_legacy_sqlite_detects_all_events_deleted_without_clear(tmp_path):
    database = tmp_path / "deleted-all.db"
    trail = PersistentAuditTrail(database)
    record(trail, "action-1")

    with sqlite3.connect(database) as connection:
        connection.execute("DELETE FROM audit_events")

    result = trail.get_integrity_diagnostics()
    assert (result.valid, result.event_count, result.first_invalid_index) == (
        False,
        0,
        0,
    )
