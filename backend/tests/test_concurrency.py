"""Database-level serialization between reference recall and release signing."""
import threading

from core.db import transaction
from core.errors import DomainError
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


def build_case():
    with transaction() as conn:
        refs = make_references(conn)
        setup_segment(conn)
        add_trace(conn, "TR-BEFORE", "ISO-1", Phase.BEFORE, leak_trace(5))
        findings.queue(conn, "TR-BEFORE")
        findings.calculate(conn, "TR-BEFORE")
        repair.record(
            conn, "ISO-1",
            repair.RepairForm(before_trace="TR-BEFORE", patched_seam="前级接缝补缝",
                              repair_receipt="RCP-FIX"),
            "operator",
        )
        add_trace(conn, "TR-HOLD", "ISO-1", Phase.HOLD, hold_trace(6),
                  measured_at=later_time())
        findings.queue(conn, "TR-HOLD")
        findings.calculate(conn, "TR-HOLD")
    return refs


def release_form():
    return repair.ReleaseForm(hold_trace="TR-HOLD", release_receipt="RCP-REL")


def test_release_committed_first_makes_recall_skip_the_segment():
    refs = build_case()
    release_locked = threading.Event()
    let_release_finish = threading.Event()
    outcomes = {}

    def do_release():
        with transaction() as conn:
            # Acquire the segment row lock exactly as repair.release() would.
            from domain.isolations import current
            current(conn, "ISO-1")
            release_locked.set()
            assert let_release_finish.wait(timeout=5)
            outcomes["release"] = repair.release(conn, "ISO-1", release_form(), "admin")

    def do_recall():
        assert release_locked.wait(timeout=5)
        with transaction() as conn:
            outcomes["recall"] = references.recall(
                conn, refs[0], RecallForm(reason="参考标错"), "admin"
            )

    releaser = threading.Thread(target=do_release)
    recaller = threading.Thread(target=do_recall)
    releaser.start()
    assert release_locked.wait(timeout=5)
    recaller.start()
    threading.Event().wait(0.3)  # let the recall queue up on the row lock
    let_release_finish.set()
    releaser.join(timeout=5)
    recaller.join(timeout=5)

    assert "release" in outcomes
    assert outcomes["recall"]["affected_isolations"] == []
    with transaction() as conn:
        assert conn.execute(
            "SELECT 1 FROM organ_releases WHERE isolation_code='ISO-1'"
        ).fetchone() is not None
        assert conn.execute(
            "SELECT status FROM leakage_findings WHERE trace_code='TR-HOLD'"
        ).fetchone()["status"] == "active"
        # The recalled reference is still flagged globally.
        assert conn.execute(
            "SELECT recalled FROM calibration_traces WHERE code=%s", (refs[0],)
        ).fetchone()["recalled"] is True


def test_recall_committed_first_blocks_the_release():
    refs = build_case()
    recall_locked = threading.Event()
    let_recall_finish = threading.Event()
    outcomes = {}

    def do_recall():
        with transaction() as conn:
            conn.execute(
                "SELECT 1 FROM duct_isolations WHERE code='ISO-1' FOR UPDATE"
            )
            recall_locked.set()
            assert let_recall_finish.wait(timeout=5)
            outcomes["recall"] = references.recall(
                conn, refs[0], RecallForm(reason="参考标错"), "admin"
            )

    def do_release():
        assert recall_locked.wait(timeout=5)
        try:
            with transaction() as conn:
                repair.release(conn, "ISO-1", release_form(), "admin")
        except DomainError as exc:
            outcomes["release_error"] = exc.status

    recaller = threading.Thread(target=do_recall)
    releaser = threading.Thread(target=do_release)
    recaller.start()
    assert recall_locked.wait(timeout=5)
    releaser.start()
    threading.Event().wait(0.3)  # let the release queue up behind the recall lock
    let_recall_finish.set()
    recaller.join(timeout=5)
    releaser.join(timeout=5)

    assert outcomes["recall"]["affected_isolations"] == ["ISO-1"]
    assert outcomes.get("release_error") == 409
    with transaction() as conn:
        assert conn.execute(
            "SELECT 1 FROM organ_releases WHERE isolation_code='ISO-1'"
        ).fetchone() is None
        statuses = conn.execute(
            "SELECT trace_code, status FROM leakage_findings ORDER BY trace_code"
        ).fetchall()
        assert {row["status"] for row in statuses} == {"invalid"}
        assert len(outcomes["recall"]["recompute_jobs"]) == 2


def test_concurrent_recompute_jobs_converge_on_one_result():
    with transaction() as conn:
        refs = make_references(conn)
        setup_segment(conn)
        add_trace(conn, "TR-BEFORE", "ISO-1", Phase.BEFORE, leak_trace(5))
        findings.queue(conn, "TR-BEFORE")
        findings.calculate(conn, "TR-BEFORE")
        references.recall(conn, refs[0], RecallForm(reason="参考标错"), "admin")

    errors = []

    def recompute():
        try:
            with transaction() as worker:
                findings.calculate(worker, "TR-BEFORE")
        except Exception as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=recompute) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)

    assert not errors
    with transaction() as conn:
        row = conn.execute(
            "SELECT * FROM leakage_findings WHERE trace_code='TR-BEFORE'"
        ).fetchone()
        assert row["status"] == "active"
        assert conn.execute(
            "SELECT count(*) AS n FROM leakage_finding_versions WHERE trace_code='TR-BEFORE'"
        ).fetchone()["n"] == 1
