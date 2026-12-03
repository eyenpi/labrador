"""The database: connecting and applying migration files."""

from importlib import resources

import psycopg
from psycopg.rows import dict_row


def connect(dsn: str, **options) -> psycopg.Connection:
    """A connection whose rows are dicts and whose times are in UTC, as the reports and pages read them."""
    conn = psycopg.connect(dsn, row_factory=dict_row, **options)
    conn.execute("SET TIME ZONE 'UTC'")
    return conn


def migrate(dsn: str) -> list[str]:
    """Apply the migration files that have not been applied. Returns their names."""
    files = sorted(
        (f for f in resources.files("labrador.migrations").iterdir() if f.name.endswith(".sql")),
        key=lambda f: f.name,
    )
    applied = []
    with psycopg.connect(dsn, autocommit=True) as conn:
        # The first file makes the table that keeps count. Before it, nothing has been applied.
        counted = conn.execute("SELECT to_regclass('migration') IS NOT NULL").fetchone()[0]
        done = {row[0] for row in conn.execute("SELECT name FROM migration")} if counted else set()
        for f in files:
            if f.name in done:
                continue
            with conn.transaction():
                conn.execute(f.read_text())
                conn.execute("INSERT INTO migration (name) VALUES (%s)", (f.name,))
            applied.append(f.name)
    return applied
