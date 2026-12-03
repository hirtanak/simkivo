"""Alembic environment: runs on the engine handed over by `simkivo_api.migrate`."""

from alembic import context

engine = context.config.attributes["engine"]
with engine.begin() as conn:
    # batch mode: SQLite cannot ALTER most column/constraint changes in place
    context.configure(connection=conn, render_as_batch=True)
    with context.begin_transaction():
        context.run_migrations()
