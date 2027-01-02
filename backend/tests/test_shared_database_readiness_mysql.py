"""Exercise the real shared-database readiness probe against MySQL 8.4."""

from __future__ import annotations

import os

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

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

        # Simulate a partially upgraded deployment: keep the executor-claim
        # table available, but roll the rest of the schema back to revision
        # 0005. The old readiness probe checked only for a non-empty revision
        # and therefore missed the absent tenant/rate-limit/lifecycle schema.
        command.downgrade(config, "0005_persistence_import_runs")
        engine = create_engine(MYSQL_URL, future=True)
        try:
            with engine.begin() as connection:
                connection.execute(text(
                    "CREATE TABLE IF NOT EXISTS action_execution_claims ("
                    "action_id VARCHAR(255) NOT NULL PRIMARY KEY, "
                    "claim_token VARCHAR(32) NOT NULL, "
                    "claimed_at VARCHAR(40) NOT NULL"
                    ") ENGINE=InnoDB"
                ))
        finally:
            engine.dispose()

        assert not main._shared_database_ready(MYSQL_URL)
    finally:
        command.upgrade(config, "head")

    assert main._shared_database_ready(MYSQL_URL)
