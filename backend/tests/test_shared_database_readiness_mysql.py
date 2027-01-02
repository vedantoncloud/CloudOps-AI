"""Exercise the real shared-database readiness probe against MySQL 8.4."""

from __future__ import annotations

import os

import pytest
from alembic import command
from alembic.config import Config

import main


MYSQL_URL = os.environ.get("CLOUDOPS_MYSQL_TEST_URL")
pytestmark = pytest.mark.skipif(
    not MYSQL_URL,
    reason="MySQL CI service is not configured",
)


def _migration_config() -> Config:
    config = Config("backend/alembic.ini")
    config.set_section_option("alembic", "sqlalchemy.url", MYSQL_URL.replace("%", "%%"))
    return config


def test_mysql_readiness_rejects_an_outdated_shared_schema_and_accepts_head():
    assert MYSQL_URL
    config = _migration_config()
    command.upgrade(config, "head")

    try:
        assert main._shared_database_ready(MYSQL_URL)

        # Revision 0005 predates tenant-scoped audit events, shared rate-limit
        # counters, and durable lifecycle claims. The readiness probe must not
        # route traffic to this structurally incomplete schema.
        command.downgrade(config, "0005_persistence_import_runs")
        assert not main._shared_database_ready(MYSQL_URL)
    finally:
        command.upgrade(config, "head")

    assert main._shared_database_ready(MYSQL_URL)
