"""Durable lifecycle ownership claims reject cross-worker races."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from alembic import command
from alembic.config import Config

from autonomy.persistent_audit_trail import PersistentAuditTrail


def test_legacy_sqlite_claim_is_atomic_across_connections(tmp_path):
    database = tmp_path / "legacy-claims.db"
    first = PersistentAuditTrail(database)
    second = PersistentAuditTrail(database)
    barrier = Barrier(2)

    def claim(store, scope):
        barrier.wait()
        return store.claim_lifecycle_action("same-action", scope, "a" * 64)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(
                lambda args: claim(*args),
                [(first, "tenant-a"), (second, "tenant-b")],
            ))
        claims = dict(zip(("tenant-a", "tenant-b"), results, strict=True))
        winner = next(scope for scope, result in claims.items() if result is None)
        loser = "tenant-b" if winner == "tenant-a" else "tenant-a"
        assert claims[loser] == "scope"
        assert first.claim_lifecycle_action("same-action", winner, "a" * 64) is None
        assert first.claim_lifecycle_action("same-action", loser, "a" * 64) == "scope"
        assert first.claim_lifecycle_action("same-action", winner, "b" * 64) == "fingerprint"
    finally:
        first.close()
        second.close()


def test_shared_sqlite_claim_is_durable_and_idempotent(tmp_path, monkeypatch):
    database_url = f"sqlite:///{tmp_path / 'shared-claims.db'}"
    monkeypatch.setenv("CLOUDOPS_DATABASE_URL", database_url)
    config = Config("backend/alembic.ini")
    config.set_section_option("alembic", "sqlalchemy.url", database_url.replace("%", "%%"))
    command.upgrade(config, "head")
    first = PersistentAuditTrail(database_url)
    second = PersistentAuditTrail(database_url)
    try:
        assert first.claim_lifecycle_action("shared-action", "tenant-a", "c" * 64) is None
        assert second.claim_lifecycle_action("shared-action", "tenant-a", "c" * 64) is None
        assert second.claim_lifecycle_action("shared-action", "tenant-b", "c" * 64) == "scope"
        assert second.claim_lifecycle_action("shared-action", "tenant-a", "d" * 64) == "fingerprint"
    finally:
        first.close()
        second.close()
        command.downgrade(config, "base")
