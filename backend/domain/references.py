"""Recall mislabeled bench references and pin the batches each segment scores on."""
from pydantic import BaseModel, Field

from core.errors import DomainError
from core.jobs import enqueue
from psycopg.types.json import Jsonb


class RecallForm(BaseModel):
    reason: str = Field(min_length=3, max_length=200)


def active_reference_codes(conn, isolation_code):
    return [
        row["reference_code"]
        for row in conn.execute(
            "SELECT b.reference_code FROM reference_batches b "
            "JOIN calibration_traces c ON c.code = b.reference_code "
            "WHERE b.isolation_code=%s AND NOT c.recalled ORDER BY b.reference_code",
            (isolation_code,),
        ).fetchall()
    ]


def batch_rows(conn, isolation_code):
    codes = active_reference_codes(conn, isolation_code)
    if not codes:
        return []
    return conn.execute(
        "SELECT code, samples, leakage FROM calibration_traces "
        "WHERE code = ANY(%s) AND NOT recalled ORDER BY code",
        (codes,),
    ).fetchall()


def ensure_batch(conn, isolation_code):
    """Freeze the currently effective references at the first queueing."""
    existing = conn.execute(
        "SELECT 1 FROM reference_batches WHERE isolation_code=%s LIMIT 1",
        (isolation_code,),
    ).fetchone()
    if existing is not None:
        return
    conn.execute(
        "INSERT INTO reference_batches(isolation_code, reference_code) "
        "SELECT %s, code FROM calibration_traces WHERE NOT recalled",
        (isolation_code,),
    )


def recall(conn, code, form, actor):
    reference = conn.execute(
        "SELECT * FROM calibration_traces WHERE code=%s FOR UPDATE", (code,)
    ).fetchone()
    if reference is None:
        raise DomainError(404, "Calibration reference not found")
    if reference["recalled"]:
        raise DomainError(409, "The calibration reference was already recalled")

    affected = conn.execute(
        "SELECT DISTINCT b.isolation_code FROM reference_batches b "
        "LEFT JOIN organ_releases r ON r.isolation_code = b.isolation_code "
        "WHERE b.reference_code = %s AND r.isolation_code IS NULL",
        (code,),
    ).fetchall()

    # Lock every touched segment in a stable order so a concurrent release and the
    # recall serialize on the same duct_isolations rows without deadlocking.
    for row in sorted(affected, key=lambda item: item["isolation_code"]):
        conn.execute(
            "SELECT 1 FROM duct_isolations WHERE code=%s FOR UPDATE",
            (row["isolation_code"],),
        )

    rechecked = conn.execute(
        "SELECT DISTINCT b.isolation_code FROM reference_batches b "
        "LEFT JOIN organ_releases r ON r.isolation_code = b.isolation_code "
        "WHERE b.reference_code=%s AND r.isolation_code IS NULL",
        (code,),
    ).fetchall()
    isolation_codes = [row["isolation_code"] for row in rechecked]

    conn.execute(
        "UPDATE calibration_traces SET recalled=true, recalled_at=now(), recall_reason=%s "
        "WHERE code=%s",
        (form.reason, code),
    )

    trace_codes = []
    reason = f"reference {code} recalled"
    for isolation_code in isolation_codes:
        pending = conn.execute(
            "SELECT t.code FROM pressure_traces t "
            "JOIN leakage_findings f ON f.trace_code = t.code "
            "WHERE t.isolation_code=%s AND f.status='active' ORDER BY t.code FOR UPDATE",
            (isolation_code,),
        ).fetchall()
        for trace_row in pending:
            trace_code = trace_row["code"]
            finding = conn.execute(
                "SELECT * FROM leakage_findings WHERE trace_code=%s", (trace_code,)
            ).fetchone()
            conn.execute(
                "INSERT INTO leakage_finding_versions"
                "(trace_code, leakage, leak_probability, hold_ratio, reference_digest, "
                " features, superseded_reason) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                (trace_code, finding["leakage"], finding["leak_probability"],
                 finding["hold_ratio"], finding["reference_digest"],
                 Jsonb(finding["features"]), reason),
            )
            conn.execute(
                "UPDATE leakage_findings SET status='invalid', invalidated_at=now(), "
                "invalidated_reason=%s WHERE trace_code=%s",
                (reason, trace_code),
            )
            trace_codes.append(trace_code)

    jobs = [
        enqueue(conn, "diagnose_bellows", {"code": trace_code})["id"]
        for trace_code in trace_codes
    ]
    return {
        "reference": code,
        "recalled_by": actor,
        "reason": form.reason,
        "affected_isolations": isolation_codes,
        "recompute_jobs": jobs,
    }
