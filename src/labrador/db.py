"""The database: connecting and applying migration files."""

from importlib import resources

import psycopg


def migrate(dsn: str) -> list[str]:
    """Apply the migration files that have not been applied. Returns their names."""
    files = sorted(
        (f for f in resources.files("labrador.migrations").iterdir() if f.name.endswith(".sql")),
        key=lambda f: f.name,
    )
    applied = []
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS migration"
            " (name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        done = {row[0] for row in conn.execute("SELECT name FROM migration")}
        for f in files:
            if f.name in done:
                continue
            with conn.transaction():
                conn.execute(f.read_text())
                conn.execute("INSERT INTO migration (name) VALUES (%s)", (f.name,))
            applied.append(f.name)
    return applied
