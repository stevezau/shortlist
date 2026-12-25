"""Alembic environment: runs the migrations over a live connection.

There is no offline (`--sql`) mode: the migrations inspect the database to decide what is left to do.

Each revision runs in one transaction with its version stamp, so a container stopped partway through leaves
nothing of that revision behind. Most revisions skip their backfill and indexes once their table or column
exists, so a half-applied one would be stamped as done without them.
"""

from alembic import context
from sqlalchemy import engine_from_config, event, pool

from shortlist.server.db.models import Base

config = context.config
target_metadata = Base.metadata


def run_migrations() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    # pysqlite opens a transaction only before a DML statement, so CREATE and ALTER would commit on their own.
    # Turning that off and issuing BEGIN ourselves is SQLAlchemy's documented way to get transactional DDL.
    @event.listens_for(connectable, "connect")
    def _no_implicit_transactions(dbapi_connection, _record) -> None:
        dbapi_connection.isolation_level = None

    @event.listens_for(connectable, "begin")
    def _begin(connection) -> None:
        connection.exec_driver_sql("BEGIN IMMEDIATE")

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,
            transactional_ddl=True,
            transaction_per_migration=True,
        )
        with context.begin_transaction():
            context.run_migrations()


run_migrations()
