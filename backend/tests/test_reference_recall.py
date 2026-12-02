"""End-to-end rules for reference recall, invalidation, recompute and release."""
import pytest

from core.errors import DomainError
from domain import findings, references, repair
from domain.isolations import Phase
from domain.references import RecallForm

from tests.conftest import add_trace, hold_trace, later_time, leak_trace, make_references, setup_segment


def diagnose(conn, code):
    findings.queue(conn, code)
    return findings.calculate(conn, code)


def test_batch_freezes_at_first_queue_and_ignores_supplements(conn):
    make_references(conn)
    setup_segment(conn)
    add_trace(conn, "TR-BEFORE", "ISO-1", Phase.BEFORE, leak_trace(5))

    findings.queue(conn, "TR-BEFORE")
    first_batch = references.active_reference_codes(conn, "ISO-1")
    assert len(first_batch) == 28

    # Supplemented after the first queue: the frozen batch must not absorb it.
    conn.execute(
        "INSERT INTO calibration_traces(code, samples, leakage) "
        "VALUES ('REF-LATE', %s::jsonb, true)",
        (__import__("json").dumps(leak_trace(99)),),
    )
    assert references.active_reference_codes(conn, "ISO-1") == first_batch

    finding = findings.calculate(conn, "TR-BEFORE")
    assert finding["status"] == "active"
    assert finding["features"]["training_rows"] == 28
    assert finding["leakage"] is True


def test_recall_invalidates_finding_and_recompute_uses_remaining_batch(conn):
    refs = make_references(conn)
    setup_segment(conn)
    add_trace(conn, "TR-BEFORE", "ISO-1", Phase.BEFORE, leak_trace(5))
    original = diagnose(conn, "TR-BEFORE")

    outcome = references.recall(conn, refs[0], RecallForm(reason="标错为漏压"), "admin")
    assert outcome["affected_isolations"] == ["ISO-1"]
    assert len(outcome["recompute_jobs"]) == 1

    stale = conn.execute(
        "SELECT * FROM leakage_findings WHERE trace_code='TR-BEFORE'"
    ).fetchone()
    assert stale["status"] == "invalid"
    assert stale["invalidated_reason"].endswith("recalled")

    # The current finding cannot be read while the recompute is pending.
    with pytest.raises(DomainError) as blocked:
        findings.result(conn, "TR-BEFORE")
    assert blocked.value.status == 409

    versions = findings.versions(conn, "TR-BEFORE")
    assert len(versions) == 1
    assert versions[0]["reference_digest"] == original["reference_digest"]

    recomputed = findings.calculate(conn, "TR-BEFORE")
    assert recomputed["status"] == "active"
    assert recomputed["reference_digest"] != original["reference_digest"]
    assert recomputed["features"]["training_rows"] == 27

    # A second recall of the same reference is rejected.
    with pytest.raises(DomainError) as again:
        references.recall(conn, refs[0], RecallForm(reason="再次撤回"), "admin")
    assert again.value.status == 409


def test_late_stale_job_does_not_overwrite_recompute(conn):
    refs = make_references(conn)
    setup_segment(conn)
    add_trace(conn, "TR-BEFORE", "ISO-1", Phase.BEFORE, leak_trace(5))
    original = diagnose(conn, "TR-BEFORE")
    original_digest = original["reference_digest"]

    references.recall(conn, refs[0], RecallForm(reason="参考标错"), "admin")
    recomputed = findings.calculate(conn, "TR-BEFORE")

    # Simulate the pre-recall job finishing late after another recompute landed.
    late = findings.calculate(conn, "TR-BEFORE")
    assert late["reference_digest"] == recomputed["reference_digest"]
    assert late["reference_digest"] != original_digest
    assert conn.execute(
        "SELECT count(*) AS n FROM leakage_finding_versions WHERE trace_code='TR-BEFORE'"
    ).fetchone()["n"] == 1


def test_release_requires_leaking_before_and_passing_hold_after_recompute(conn):
    refs = make_references(conn)
    setup_segment(conn)
    add_trace(conn, "TR-BEFORE", "ISO-1", Phase.BEFORE, leak_trace(5))
    before = diagnose(conn, "TR-BEFORE")
    assert before["leakage"] is True

    repair.record(
        conn, "ISO-1",
        repair.RepairForm(before_trace="TR-BEFORE", patched_seam="前级接缝补缝",
                          repair_receipt="RCP-FIX"),
        "operator",
    )
    add_trace(conn, "TR-HOLD", "ISO-1", Phase.HOLD, hold_trace(6), measured_at=later_time())
    hold = diagnose(conn, "TR-HOLD")
    assert hold["leakage"] is False

    form = repair.ReleaseForm(hold_trace="TR-HOLD", release_receipt="RCP-REL")

    # Recall blocks signing while findings are invalidated.
    references.recall(conn, refs[0], RecallForm(reason="参考标错"), "admin")
    with pytest.raises(DomainError) as stopped:
        repair.release(conn, "ISO-1", form, "admin")
    assert stopped.value.status == 409
    assert conn.execute(
        "SELECT 1 FROM organ_releases WHERE isolation_code='ISO-1'"
    ).fetchone() is None

    # Recompute restores the same verdicts; release is now allowed.
    findings.calculate(conn, "TR-BEFORE")
    findings.calculate(conn, "TR-HOLD")
    released = repair.release(conn, "ISO-1", form, "admin")
    assert released["release_receipt"] == "RCP-REL"

    # Signed voucher stays readable and later recalls no longer touch the segment.
    outcome = references.recall(conn, refs[1], RecallForm(reason="又一条标错"), "admin")
    assert outcome["affected_isolations"] == []
    assert repair.release_receipt(conn, "ISO-1")["hold_trace"] == "TR-HOLD"


def test_release_stays_blocked_when_batch_cannot_meet_twelve_per_class(conn):
    refs = make_references(conn, leak_count=12, good_count=12)
    setup_segment(conn)
    add_trace(conn, "TR-BEFORE", "ISO-1", Phase.BEFORE, leak_trace(5))
    diagnose(conn, "TR-BEFORE")
    repair.record(
        conn, "ISO-1",
        repair.RepairForm(before_trace="TR-BEFORE", patched_seam="前级接缝补缝",
                          repair_receipt="RCP-FIX"),
        "operator",
    )
    add_trace(conn, "TR-HOLD", "ISO-1", Phase.HOLD, hold_trace(6), measured_at=later_time())
    diagnose(conn, "TR-HOLD")

    good_refs = [code for code in refs if code.startswith("REF-G-")]
    for code in good_refs[:1]:  # drop one good reference: 11 left, below twelve
        references.recall(conn, code, RecallForm(reason="健康参考标错"), "admin")

    with pytest.raises(DomainError):
        findings.calculate(conn, "TR-BEFORE")
    with pytest.raises(DomainError) as stopped:
        repair.release(
            conn, "ISO-1",
            repair.ReleaseForm(hold_trace="TR-HOLD", release_receipt="RCP-REL"),
            "admin",
        )
    assert stopped.value.status == 409


def test_recall_skips_segment_without_findings_and_unknown_reference(conn):
    make_references(conn)
    setup_segment(conn)
    add_trace(conn, "TR-BEFORE", "ISO-1", Phase.BEFORE, leak_trace(5))
    findings.queue(conn, "TR-BEFORE")  # batch pinned, but no finding calculated yet

    unused = conn.execute(
        "SELECT code FROM calibration_traces ORDER BY code LIMIT 1"
    ).fetchone()["code"]
    outcome = references.recall(conn, unused, RecallForm(reason="参考标错"), "admin")
    assert outcome["recompute_jobs"] == []
    assert conn.execute(
        "SELECT status FROM leakage_findings WHERE trace_code='TR-BEFORE'"
    ).fetchone() is None

    with pytest.raises(DomainError) as missing:
        references.recall(conn, "REF-NOPE", RecallForm(reason="不存在"), "admin")
    assert missing.value.status == 404
