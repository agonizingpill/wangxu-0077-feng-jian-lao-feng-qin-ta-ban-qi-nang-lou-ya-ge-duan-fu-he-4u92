import os
from datetime import datetime, timedelta, timezone
from random import Random

import pytest


def later_time(minutes=5):
    return datetime.now(timezone.utc) + timedelta(minutes=minutes)

os.environ.setdefault(
    "DATABASE_URL", "postgresql://wangxu@/wangxu_test?host=/tmp/wangxu-pg&port=5433"
)
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("PROJECT_ID", "wangxu-0077")
os.environ.setdefault("JWT_SECRET", "local-demo-change-this-jwt-key-at-deployment")
os.environ.setdefault("SEED_DEMO", "false")

from core.bootstrap import migrate  # noqa: E402
from core.db import transaction  # noqa: E402
from core.passwords import encode_password  # noqa: E402


def clear(conn):
    conn.execute(
        "TRUNCATE TABLE leakage_finding_versions, organ_releases, bellows_repairs, "
        "leakage_findings, pressure_traces, reference_batches, duct_isolations, "
        "calibration_traces, organ_bellows, organs, jobs, users RESTART IDENTITY CASCADE"
    )


def make_references(conn, leak_count=14, good_count=14, prefix="REF", rng_seed=11):
    rng = Random(rng_seed)
    codes = []

    def insert(code, leakage, decay):
        base = rng.uniform(580, 660)
        samples = [
            round(base * (1 - step * decay) + rng.uniform(-0.3, 0.3), 3)
            for step in range(8)
        ]
        conn.execute(
            "INSERT INTO calibration_traces(code, samples, leakage) VALUES (%s,%s::jsonb,%s)",
            (code, __import__("json").dumps(samples), leakage),
        )
        codes.append(code)

    for index in range(leak_count):
        insert(f"{prefix}-L-{index:02}", True, 0.028)
    for index in range(good_count):
        insert(f"{prefix}-G-{index:02}", False, 0.003)
    return codes


def leak_trace(rng_seed):
    rng = Random(rng_seed)
    base = 620.0
    return [round(base * (1 - step * 0.03) + rng.uniform(-0.4, 0.4), 3) for step in range(8)]


def hold_trace(rng_seed):
    rng = Random(rng_seed)
    base = 620.0
    return [round(base * (1 - step * 0.002) + rng.uniform(-0.2, 0.2), 3) for step in range(8)]


def setup_segment(conn, *, isolation="ISO-1", bellows="BEL-1", valve="VALVE-1",
                  min_ratio=0.90):
    conn.execute("INSERT INTO organs VALUES ('ORG-1','测试风琴')")
    conn.execute(
        "INSERT INTO organ_bellows VALUES (%s,'ORG-1',%s,'前级',%s)",
        (bellows, valve, min_ratio),
    )
    conn.execute(
        "INSERT INTO duct_isolations VALUES (%s,%s,%s,'RCP-ISO','operator')",
        (isolation, bellows, valve),
    )
    return isolation


def add_trace(conn, code, isolation, phase, samples, valve="VALVE-1", actor="operator",
              measured_at=None):
    from hashlib import sha256
    import json

    digest = sha256(json.dumps(samples, separators=(",", ":")).encode()).hexdigest()
    if measured_at is None:
        return conn.execute(
            "INSERT INTO pressure_traces"
            "(code,isolation_code,phase,actual_valve,samples,fingerprint,recorded_by) "
            "VALUES (%s,%s,%s,%s,%s::jsonb,%s,%s) RETURNING *",
            (code, isolation, phase, valve, json.dumps(samples), digest, actor),
        ).fetchone()
    return conn.execute(
        "INSERT INTO pressure_traces"
        "(code,isolation_code,phase,actual_valve,samples,fingerprint,recorded_by,measured_at) "
        "VALUES (%s,%s,%s,%s,%s::jsonb,%s,%s,%s) RETURNING *",
        (code, isolation, phase, valve, json.dumps(samples), digest, actor, measured_at),
    ).fetchone()


def users(conn):
    for username, role in (("admin", "admin"), ("operator", "operator")):
        conn.execute(
            "INSERT INTO users(username,password,role,active) VALUES (%s,%s,%s,true)",
            (username, encode_password(f"{username}-pw"), role),
        )


@pytest.fixture()
def conn():
    migrate()
    with transaction() as setup:
        clear(setup)
        users(setup)
        setup.commit()
    with transaction() as connection:
        yield connection
        connection.commit()


@pytest.fixture(autouse=True)
def committed_baseline():
    """Tests opening their own connections still need committed users and a clean db."""
    migrate()
    with transaction() as setup:
        clear(setup)
        users(setup)
        setup.commit()
    yield
