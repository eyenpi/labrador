"""The labrador command, called the way the server calls it."""

import uuid

import pytest

from labrador.cli import main
from tests.conftest import _admin, _dsn
from tests.test_seed import FILES


@pytest.fixture
def blank(monkeypatch, tmp_path):
    """A database with nothing in it, named in the environment as on the server."""
    name = "blank_" + uuid.uuid4().hex[:8]
    with _admin() as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    settings = tmp_path / "settings.toml"
    settings.write_text("first_poll_days = 7\n")
    monkeypatch.setenv("DATABASE_URL", _dsn(name))
    monkeypatch.setenv("LABRADOR_SETTINGS", str(settings))
    monkeypatch.setenv("LABRADOR_COMMIT", "3f2c1ab")
    yield
    with _admin() as admin:
        admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


def test_migrate_seed_and_status_from_the_command_line(blank, tmp_path, capsys):
    for name, text in FILES.items():
        (tmp_path / name).write_text(text)

    assert main(["migrate"]) == 0
    assert "applied 0001_tables.sql" in capsys.readouterr().out

    assert main(["seed", str(tmp_path)]) == 0
    assert "channel: 5 rows" in capsys.readouterr().out

    assert main(["status"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("labrador 3f2c1ab")
    assert "5 channels: 3 on, 3 never polled" in out

    # A second seed says why it stops, and ends with an error code.
    assert main(["seed", str(tmp_path)]) == 1
    assert "already has rows" in capsys.readouterr().err
