"""End-to-end job lifecycle through the durable queue worker."""
import pytest

from core.db import transaction
from core.errors import DomainError
from core.queue_worker import perform_one
from domain import findings, references, repair
from domain.isolations import Phase
from domain.references import RecallForm

from tests.conftest import (
    add_trace,
    hold_trace,
    later_time,
    leak_trace,
    make_references,
    setup_segment,
)


def drain_jobs(limit=20):
    processed = 0
    while processed < limit and perform_one():
        processed += 1
    return processed


def test_worker_diagnoses_then_recomputes_after_recall():
    with transaction() as conn:
        refs = make_references(conn)
        setup_segment(conn)
        add_trace(conn, "TR-BEFORE", "ISO-1", Phase.BEFORE, leak_trace(5))
        findings.queue(conn, "TR-BEFORE")

    assert drain_jobs() == 1
    with transaction() as conn:
        first = findings.result(conn, "TR-BEFORE")
        assert first["status"] == "active"
        assert first["features"]["training_rows"] == 28
        job_state = conn.execute(
            "SELECT status, count(*) AS n FROM jobs GROUP BY status"
        ).fetchall()
        assert {row["status"]: row["n"] for row in job_state} == {"succeeded": 1}

    # Recall enqueues recompute jobs for the segment's submitted traces.
    with transaction() as conn:
        outcome = references.recall(conn, refs[0], RecallForm(reason="参考标错"), "admin")
        assert len(outcome["recompute_jobs"]) == 1
        with pytest.raises(DomainError):
            findings.result(conn, "TR-BEFORE")

    assert drain_jobs() == 1
    with transaction() as conn:
        recomputed = findings.result(conn, "TR-BEFORE")
        assert recomputed["status"] == "active"
        assert recomputed["reference_digest"] != first["reference_digest"]
        assert recomputed["features"]["training_rows"] == 27


def test_worker_fails_recompute_and_keeps_release_blocked_when_batch_short():
    with transaction() as conn:
        refs = make_references(conn, leak_count=12, good_count=12)
        setup_segment(conn)
        add_trace(conn, "TR-BEFORE", "ISO-1", Phase.BEFORE, leak_trace(5))
        findings.queue(conn, "TR-BEFORE")

    drain_jobs()
    with transaction() as conn:
        repair.record(
            conn, "ISO-1",
            repair.RepairForm(before_trace="TR-BEFORE", patched_seam="前级接缝补缝",
                              repair_receipt="RCP-FIX"),
            "operator",
        )
        add_trace(conn, "TR-HOLD", "ISO-1", Phase.HOLD, hold_trace(6),
                  measured_at=later_time())
        findings.queue(conn, "TR-HOLD")
    drain_jobs()

    good_refs = [code for code in refs if code.startswith("REF-G-")]
    with transaction() as conn:
        references.recall(conn, good_refs[0], RecallForm(reason="健康参考标错"), "admin")
    drain_jobs()

    with transaction() as conn:
        failed = conn.execute(
            "SELECT status, count(*) AS n FROM jobs GROUP BY status ORDER BY status"
        ).fetchall()
        assert {row["status"]: row["n"] for row in failed}["failed"] >= 1
        finding = conn.execute(
            "SELECT status FROM leakage_findings WHERE trace_code='TR-BEFORE'"
        ).fetchone()
        assert finding["status"] == "invalid"
        try:
            repair.release(
                conn, "ISO-1",
                repair.ReleaseForm(hold_trace="TR-HOLD", release_receipt="RCP-REL"),
                "admin",
            )
            raised = False
        except DomainError:
            raised = True
        assert raised
