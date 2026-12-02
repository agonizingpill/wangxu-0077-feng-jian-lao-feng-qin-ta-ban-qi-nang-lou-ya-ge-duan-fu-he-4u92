"""Persist worker-backed classifications tied to recorded pressure traces."""
from psycopg.types.json import Jsonb

from core.errors import DomainError
from core.jobs import enqueue
from domain import leak_model
from domain.isolations import current, trace
from domain.references import batch_rows, ensure_batch


def result(conn, code, *, required=True):
    row = conn.execute("SELECT * FROM leakage_findings WHERE trace_code=%s", (code,)).fetchone()
    if row is None:
        if required:
            raise DomainError(409, "The pressure trace still needs a model finding")
        return None
    if row["status"] != "active":
        raise DomainError(409, "The earlier finding is invalidated and a recompute is pending")
    return row


def versions(conn, code):
    trace(conn, code)
    return conn.execute(
        "SELECT * FROM leakage_finding_versions WHERE trace_code=%s ORDER BY id",
        (code,),
    ).fetchall()


def queue(conn, code):
    evidence = trace(conn, code)
    current(conn, evidence["isolation_code"])
    ensure_batch(conn, evidence["isolation_code"])
    return enqueue(conn, "diagnose_bellows", {"code": code})


def calculate(conn, code):
    evidence = trace(conn, code)
    # Lock the segment: recall and release both take this same row lock, so a
    # recompute can never race a release or interleave with an invalidation.
    conn.execute(
        "SELECT 1 FROM duct_isolations WHERE code=%s FOR UPDATE",
        (evidence["isolation_code"],),
    )
    prior = conn.execute(
        "SELECT * FROM leakage_findings WHERE trace_code=%s", (code,)
    ).fetchone()

    rows = batch_rows(conn, evidence["isolation_code"])
    digest = leak_model.digest_of(rows)

    if prior is not None:
        if prior["reference_digest"] == digest:
            # Same effective batch as the stored scoring: an old queued job is
            # finishing late, so it must never overwrite the current result.
            return prior
        if prior["status"] == "active":
            # The reference set changed without a recall invalidation path
            # (defensive): retire the stale active scoring before replacing it.
            conn.execute(
                "INSERT INTO leakage_finding_versions"
                "(trace_code, leakage, leak_probability, hold_ratio, reference_digest, "
                " features, superseded_reason) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                (code, prior["leakage"], prior["leak_probability"], prior["hold_ratio"],
                 prior["reference_digest"], Jsonb(prior["features"]),
                 "reference batch changed"),
            )

    # Fit on the pinned batch; raises when each leakage class lacks twelve rows.
    probability, _, model = leak_model.fit(rows, evidence["samples"])
    values = (
        code, probability >= .5, probability,
        model["pressure_features"]["hold_ratio"], digest, Jsonb(model),
        "active", None, None,
    )
    return conn.execute(
        "INSERT INTO leakage_findings"
        "(trace_code, leakage, leak_probability, hold_ratio, reference_digest, features, "
        " status, invalidated_at, invalidated_reason) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) "
        "ON CONFLICT (trace_code) DO UPDATE SET "
        "leakage=EXCLUDED.leakage, leak_probability=EXCLUDED.leak_probability, "
        "hold_ratio=EXCLUDED.hold_ratio, reference_digest=EXCLUDED.reference_digest, "
        "features=EXCLUDED.features, status='active', invalidated_at=NULL, "
        "invalidated_reason=NULL RETURNING *",
        values,
    ).fetchone()
