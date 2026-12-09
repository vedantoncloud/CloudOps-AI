from autonomy.action_models import (
    ActionPlan,
    ActionStatus,
    ActionTarget,
    RiskLevel,
)
from autonomy.startup_recovery import (
    RecoveryDecision,
    StartupRecoveryManager,
    build_recovery_snapshot,
)
from autonomy.action_plan_store import ActionPlanStore
from alembic import command
from alembic.config import Config


def create_action(status: ActionStatus) -> ActionPlan:
    action = ActionPlan(
        action_type="investigate_cpu_capacity",
        target=ActionTarget(
            resource_type="ec2",
            resource_id="i-startup-test",
        ),
        reason="Test startup recovery",
        risk=RiskLevel.MEDIUM,
        requires_approval=True,
        rollback_available=True,
    )
    action.status = status
    return action


def test_executing_action_requires_startup_recovery():
    manager = StartupRecoveryManager()

    result = manager.inspect(
        create_action(ActionStatus.EXECUTING)
    )

    assert result.action_id.startswith("act-")
    assert result.previous_status == ActionStatus.EXECUTING
    assert result.decision == RecoveryDecision.RECOVERY_REQUIRED
    assert result.details["automatic_execution"] is False


def test_verifying_action_requires_startup_recovery():
    manager = StartupRecoveryManager()

    result = manager.inspect(
        create_action(ActionStatus.VERIFYING)
    )

    assert result.decision == RecoveryDecision.RECOVERY_REQUIRED
    assert result.previous_status == ActionStatus.VERIFYING


def test_rollback_required_action_requires_startup_recovery():
    manager = StartupRecoveryManager()

    result = manager.inspect(
        create_action(ActionStatus.ROLLBACK_REQUIRED)
    )

    assert result.decision == RecoveryDecision.RECOVERY_REQUIRED
    assert result.previous_status == ActionStatus.ROLLBACK_REQUIRED


def test_pending_approval_requires_no_recovery():
    manager = StartupRecoveryManager()

    result = manager.inspect(
        create_action(ActionStatus.PENDING_APPROVAL)
    )

    assert result.decision == RecoveryDecision.NO_ACTION
    assert result.previous_status == ActionStatus.PENDING_APPROVAL


def test_succeeded_action_requires_no_recovery():
    manager = StartupRecoveryManager()

    result = manager.inspect(
        create_action(ActionStatus.SUCCEEDED)
    )

    assert result.decision == RecoveryDecision.NO_ACTION


def test_failed_action_requires_no_recovery():
    manager = StartupRecoveryManager()

    result = manager.inspect(
        create_action(ActionStatus.FAILED)
    )

    assert result.decision == RecoveryDecision.NO_ACTION


def test_cancelled_action_requires_no_recovery():
    manager = StartupRecoveryManager()

    result = manager.inspect(
        create_action(ActionStatus.CANCELLED)
    )

    assert result.decision == RecoveryDecision.NO_ACTION


def test_rolled_back_action_requires_no_recovery():
    manager = StartupRecoveryManager()

    result = manager.inspect(
        create_action(ActionStatus.ROLLED_BACK)
    )

    assert result.decision == RecoveryDecision.NO_ACTION


def test_startup_recovery_never_allows_automatic_execution():
    manager = StartupRecoveryManager()

    result = manager.inspect(
        create_action(ActionStatus.EXECUTING)
    )

    assert result.details["automatic_execution"] is False
    assert result.decision == RecoveryDecision.RECOVERY_REQUIRED


def test_inspect_all_returns_result_for_each_action():
    manager = StartupRecoveryManager()

    actions = [
        create_action(ActionStatus.EXECUTING),
        create_action(ActionStatus.SUCCEEDED),
        create_action(ActionStatus.ROLLBACK_REQUIRED),
    ]

    results = manager.inspect_all(actions)

    assert len(results) == 3
    assert results[0].decision == RecoveryDecision.RECOVERY_REQUIRED
    assert results[1].decision == RecoveryDecision.NO_ACTION
    assert results[2].decision == RecoveryDecision.RECOVERY_REQUIRED


def test_recovery_result_contains_resource_context():
    manager = StartupRecoveryManager()

    result = manager.inspect(
        create_action(ActionStatus.VERIFYING)
    )

    assert result.details["action_type"] == "investigate_cpu_capacity"
    assert result.details["resource_type"] == "ec2"
    assert result.details["resource_id"] == "i-startup-test"

def test_persisted_recovery_snapshot_reports_only_unfinished_actions(tmp_path):
    store = ActionPlanStore(database_path=tmp_path / "recovery.db")
    executing = create_action(ActionStatus.EXECUTING)
    succeeded = create_action(ActionStatus.SUCCEEDED)
    rollback = create_action(ActionStatus.ROLLBACK_REQUIRED)
    store.save_many([executing, succeeded], "tenant-a")
    store.save_many([rollback], "tenant-b")

    snapshot = build_recovery_snapshot(store)

    assert snapshot["status"] == "healthy"
    assert snapshot["actions_scanned"] == 3
    assert snapshot["recovery_required_count"] == 2
    assert {item["action_id"] for item in snapshot["recovery_required"]} == {
        executing.action_id, rollback.action_id,
    }
    assert {item["tenant_id"] for item in snapshot["recovery_required"]} == {
        "tenant-a", "tenant-b",
    }
    assert snapshot["automatic_execution"] is False
    assert store.get(executing.action_id)[0].status == ActionStatus.EXECUTING
    assert store.get(rollback.action_id)[0].status == ActionStatus.ROLLBACK_REQUIRED
    store.close()


def test_empty_persisted_store_has_healthy_empty_recovery_snapshot(tmp_path):
    store = ActionPlanStore(database_path=tmp_path / "empty-recovery.db")

    snapshot = build_recovery_snapshot(store)

    assert snapshot["status"] == "healthy"
    assert snapshot["actions_scanned"] == 0
    assert snapshot["recovery_required_count"] == 0
    assert snapshot["recovery_required"] == []
    assert snapshot["automatic_execution"] is False
    store.close()

def test_shared_sql_store_recovery_snapshot_is_read_only(tmp_path):
    url = f"sqlite:///{tmp_path / 'shared-recovery.db'}"
    config = Config("backend/alembic.ini")
    config.set_section_option("alembic", "sqlalchemy.url", url.replace("%", "%%"))
    command.upgrade(config, "head")
    store = ActionPlanStore(database_url=url)
    try:
        executing = create_action(ActionStatus.EXECUTING)
        completed = create_action(ActionStatus.SUCCEEDED)
        store.save_many([executing, completed], "tenant-shared")

        snapshot = build_recovery_snapshot(store)

        assert snapshot["actions_scanned"] == 2
        assert snapshot["recovery_required_count"] == 1
        assert snapshot["recovery_required"][0]["action_id"] == executing.action_id
        assert snapshot["recovery_required"][0]["tenant_id"] == "tenant-shared"
        assert store.get(executing.action_id)[0].status == ActionStatus.EXECUTING
        assert store.get(completed.action_id)[0].status == ActionStatus.SUCCEEDED
    finally:
        store.close()
        command.downgrade(config, "base")
