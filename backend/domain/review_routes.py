"""Expose asynchronous pressure diagnostics and objective release tests."""
from fastapi import APIRouter, Depends

from core.access import allow
from core.db import transaction
from domain import findings, isolations, leak_model, references, repair

router = APIRouter(tags=["Air loss and repair review"])


@router.post("/calibration-traces", status_code=201)
def baseline(form: leak_model.BaselineForm, _actor=Depends(allow("admin"))):
    with transaction() as conn:
        return leak_model.learn_reference(conn, form)


@router.post("/calibration-traces/{code}/recall", status_code=200)
def recall(code: str, form: references.RecallForm, actor=Depends(allow("admin"))):
    with transaction() as conn:
        return references.recall(conn, code, form, actor["username"])


@router.get("/isolations/{code}/reference-batch")
def reference_batch(code: str, _actor=Depends(allow())):
    with transaction() as conn:
        isolations.isolation(conn, code)
        rows = references.batch_rows(conn, code)
        return {
            "isolation_code": code,
            "reference_codes": [row["code"] for row in rows],
            "reference_digest": leak_model.digest_of(rows),
            "effective_references": len(rows),
        }


@router.post("/traces/{code}/finding", status_code=202)
def analyze(code: str, _actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return {"job": findings.queue(conn, code)}


@router.get("/traces/{code}/finding")
def read(code: str, _actor=Depends(allow())):
    with transaction() as conn:
        return findings.result(conn, code)


@router.get("/traces/{code}/finding/versions")
def read_versions(code: str, _actor=Depends(allow())):
    with transaction() as conn:
        return findings.versions(conn, code)


@router.post("/isolations/{code}/repair", status_code=201)
def mend(code: str, form: repair.RepairForm, actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return repair.record(conn, code, form, actor["username"])


@router.get("/isolations/{code}/repair")
def repairs(code: str, _actor=Depends(allow())):
    with transaction() as conn:
        return repair.work(conn, code)


@router.post("/isolations/{code}/release", status_code=201)
def approve(code: str, form: repair.ReleaseForm, actor=Depends(allow("admin"))):
    with transaction() as conn:
        return repair.release(conn, code, form, actor["username"])


@router.get("/isolations/{code}/release")
def receipt(code: str, _actor=Depends(allow())):
    with transaction() as conn:
        return repair.release_receipt(conn, code)
