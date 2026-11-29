import os
import uuid

import psycopg
import pytest
from psycopg.rows import dict_row

from labrador import db as labrador_db

SERVER = os.environ["LABRADOR_TEST_DSN"]


def _admin():
    return psycopg.connect(SERVER, autocommit=True)


def _dsn(name):
    return SERVER.rsplit("/", 1)[0] + "/" + name


@pytest.fixture(scope="session")
def template():
    """One database with the migrations applied. Each test gets a copy."""
    name = "template_" + uuid.uuid4().hex[:8]
    with _admin() as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    labrador_db.migrate(_dsn(name))
    yield name
    with _admin() as admin:
        admin.execute(f'DROP DATABASE "{name}"')


@pytest.fixture
def dsn(template):
    name = "test_" + uuid.uuid4().hex[:8]
    with _admin() as admin:
        admin.execute(f'CREATE DATABASE "{name}" TEMPLATE "{template}"')
    yield _dsn(name)
    with _admin() as admin:
        admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


@pytest.fixture
def db(dsn):
    """A connection for the test to read the rows back."""
    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as conn:
        yield conn
