"""Alembic environment for the shared CloudOps persistence schema."""

from logging.config import fileConfig
import os

from alembic import context
from sqlalchemy import engine_from_config, pool

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

database_url = os.environ.get("CLOUDOPS_DATABASE_URL")
if not database_url:
    raise RuntimeError(
        "CLOUDOPS_DATABASE_URL must be set explicitly before running migrations"
    )
config.set_section_option("alembic", "sqlalchemy.url", database_url.replace("%", "%%"))

target_metadata = None


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        future=True,
    )
    try:
        with connectable.connect() as connection:
            migration_lock_acquired = False
            if connection.dialect.name == "mysql":
                # Several API/test workers may bootstrap the same shared database
                # concurrently. MySQL DDL is not transactional, so serialize
                # Alembic runners on the same connection before reading the
                # current revision and applying migrations.
                lock_result = connection.exec_driver_sql(
                    "SELECT GET_LOCK('cloudops_alembic_migrations', 60)"
                ).scalar_one()
                if lock_result != 1:
                    raise RuntimeError(
                        "Could not acquire the shared MySQL migration lock"
                    )
                migration_lock_acquired = True

            try:
                context.configure(
                    connection=connection,
                    target_metadata=target_metadata,
                    compare_type=True,
                )
                with context.begin_transaction():
                    context.run_migrations()
            finally:
                if migration_lock_acquired:
                    connection.exec_driver_sql(
                        "SELECT RELEASE_LOCK('cloudops_alembic_migrations')"
                    )
    finally:
        connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
