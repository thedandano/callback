"""Alembic environment: runs revisions on the engine `migrate.py` hands over.

`migrate.upgrade_engine` passes a ready engine in `config.attributes["engine"]` (so a Postgres
URL never goes through Alembic's config and keeps its driver, sslmode and timeouts). The URL
route stays for the local `callback migrate`.
"""

from alembic import context
from sqlalchemy import create_engine

config = context.config
given = config.attributes.get("engine")
engine = (
    given if given is not None else create_engine(config.get_main_option("sqlalchemy.url") or "")
)
with engine.begin() as connection:
    context.configure(connection=connection, target_metadata=None)
    with context.begin_transaction():
        context.run_migrations()
if given is None:
    engine.dispose()
