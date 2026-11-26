"""Alembic environment: migrations run on the app's own database connection (app.db.engine)."""

from alembic import context

from app.db import Base, engine

target_metadata = Base.metadata


def run() -> None:
    """Run the migrations on a connection (the app passes one; the command line opens one)."""
    connection = context.config.attributes.get("connection")
    if connection is not None:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()
        return
    with engine.begin() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


run()
