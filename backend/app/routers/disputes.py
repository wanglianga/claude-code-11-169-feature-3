"""退货争议与材料保全 HTTP 路由：全部动作委托 app.disputes 领域服务。

角色：顾客(本人) / 原仓检人 wh01（逐项回应）/ 拍录岗 cap01 / 核验岗 ver01 /
独立裁定员 jd01、jd02 / 客服 cs01（补核批准、调整审批）/ 财务 fin01（调整付款走既有调整端点）/ admin。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Header, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .. import disputes
from ..auth import Actor, current_actor, decode_token
from ..domain import BusinessError

router = APIRouter(prefix="/api/disputes")


def biz_error(e: BusinessError):
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=e.status_code,
                        content={"detail": e.message, "code": e.code, "extra": e.extra})


# ---------------------------------------------------------------- 请求模型

class BatchClockIn(BaseModel):
    day: int = Field(ge=0, le=30)
    hour: int = 9
    minute: int = 0


class CreateBatchIn(BaseModel):
    batch_id: str
    protocol: str = disputes.PROTOCOL_SEAL
    customer_id: str = "u_lin"
    label: dict
    price_fen: int = 7900
    unit_count: int = 10
    anchor_ts: str | None = None
    order_id: str | None = None
    sku_key: str = "P-BOX-STACK-DEMO"
    run_id: str | None = None


class AddIssueIn(BaseModel):
    face: str
    defect: str
    title: str
    statement: str
    ts: str | None = None
    day: int | None = None


class CreateCaseIn(BaseModel):
    case_id: str | None = None
    unit_id: str
    customer_id: str | None = None
    original_inspector_id: str = "u_wang"
    locked_amount_fen: int | None = None
    claim_summary: str = ""
    issue: dict
    ts: str | None = None
    day: int | None = None


class RespondIssueIn(BaseModel):
    text: str
    ts: str | None = None
    day: int | None = None


class ChallengeIn(BaseModel):
    text: str


class CaptureIn(BaseModel):
    face: str
    title: str | None = None
    evidence_class: str = "WAREHOUSE_OBSERVATION"
    material_kind: str = "PHOTO"
    visible_faces: list[str] | None = None
    unknown_parts: str = ""
    quality: str = "CLEAR"
    defect: str | None = None
    blurry: bool = False
    source_ref: str | None = None
    captured_at: str | None = None
    day: int | None = None
    case_id: str | None = None
    issue_id: str | None = None


class VerifyIn(BaseModel):
    note: str = "核验岗核对件号标记、哈希、可见面与拍录项目完整性"
    ts: str | None = None
    day: int | None = None


class SealIn(BaseModel):
    location: str = "封存库位 A-07（演练）"
    ts: str | None = None
    day: int | None = None


class SupplementApproveIn(BaseModel):
    face: str
    reason: str
    ts: str | None = None
    day: int | None = None


class SupplementExecuteIn(BaseModel):
    case_id: str
    face: str
    defect: str | None = None
    title: str | None = None
    unknown_parts: str | None = None
    ts: str | None = None
    day: int | None = None


class TamperIn(BaseModel):
    detail: str
    ts: str | None = None
    day: int | None = None


class ReleaseIn(BaseModel):
    release_to: str = "获准处理方（演练：退货收纳盒合规处置）"
    ts: str | None = None
    day: int | None = None


class ReviewResolveIn(BaseModel):
    impact: str
    resolution_note: str
    original_ruling_id: str | None = None
    new_ruling_id: str | None = None
    ts: str | None = None
    day: int | None = None


class RecusalIn(BaseModel):
    reason: str
    ts: str | None = None
    day: int | None = None


class AssignAdjudicatorIn(BaseModel):
    adjudicator_id: str
    ts: str | None = None


class FindingIn(BaseModel):
    issue_id: str
    verdict: str = Field(pattern="^(SUPPORTED|REFUTED|UNPROVEN|MISSING)$")
    reason: str = ""
    evidence_ids: list[str] | None = None


class RulingIn(BaseModel):
    decision: str = Field(pattern="^(MERCHANT_LIABLE|CUSTOMER_RESPONSIBLE|PARTIAL|MISSING_EVIDENCE_MERCHANT_BEAR)$")
    reason: str
    findings: list[FindingIn]
    award_fen: int = Field(ge=0)
    evidence_scope_ids: list[str] | None = None
    excluded_evidence_ids: list[str] | None = None
    missing_evidence: list[dict] | None = None
    late_handling: str | None = None
    ts: str | None = None
    day: int | None = None
    ruling_id: str | None = None
    adjustment_proposal: dict | None = None


class ReplyIn(BaseModel):
    reply: str = Field(pattern="^(ACCEPT|OBJECT|ACK)$")
    note: str | None = None


class AdjustmentIn(BaseModel):
    amount_fen: int | None = Field(default=None, ge=1)
    reason: str | None = None


class CrossUnitAttemptIn(BaseModel):
    target_face: str
    copy_from_evidence_id: str
    ts: str | None = None
    day: int | None = None


# ---------------------------------------------------------------- 元信息 / 批次

@router.get("/meta")
def dispute_meta(actor: Actor | None = Depends(current_actor)):
    return disputes.agreement_meta()


@router.get("/protocol-compare")
def protocol_compare(actor: Actor | None = Depends(current_actor)):
    return disputes.protocol_compare()


@router.get("/batches")
def list_batches(actor: Actor = Depends(current_actor)):
    return disputes.list_batches(actor)


@router.post("/batches")
def create_batch(body: CreateBatchIn, actor: Actor = Depends(current_actor)):
    actor.require("cs", "admin")
    try:
        anchor = body.anchor_ts or disputes.scn_ts(0, 9)
        return disputes.create_box_batch(
            batch_id=body.batch_id, protocol=body.protocol, customer_id=body.customer_id,
            label=body.label, price_fen=body.price_fen, unit_count=body.unit_count, anchor_ts=anchor,
            order_id=body.order_id, sku_key=body.sku_key, run_id=body.run_id or body.batch_id)
    except BusinessError as e:
        return biz_error(e)


@router.get("/batches/{batch_id}")
def get_batch(batch_id: str, actor: Actor = Depends(current_actor)):
    try:
        return disputes.batch_detail(batch_id, actor)
    except BusinessError as e:
        return biz_error(e)


@router.post("/batches/{batch_id}/cases")
def create_case(batch_id: str, body: CreateCaseIn, actor: Actor = Depends(current_actor)):
    actor.require("cs", "admin", "customer")
    try:
        bd = disputes.batch_detail(batch_id)
        customer_id = body.customer_id or bd["customer_id"]
        if actor.role == "customer" and actor.id != bd["customer_id"]:
            from fastapi import HTTPException
            raise HTTPException(403, "只能为本人批次开立争议案件")
        amount = body.locked_amount_fen or bd["unit_price_fen"]
        return disputes.register_case(
            case_id=body.case_id or disputes.new_id("DC"), batch_id=batch_id, unit_id=body.unit_id,
            customer_id=customer_id, original_inspector_id=body.original_inspector_id,
            locked_amount_fen=amount, claim_summary=body.claim_summary or body.issue.get("title", ""),
            issue=body.issue, ts=body.ts, day=body.day, run_id=bd.get("run_id"))
    except BusinessError as e:
        return biz_error(e)


@router.post("/batches/{batch_id}/clock")
def advance_clock(batch_id: str, body: BatchClockIn, actor: Actor = Depends(current_actor)):
    actor.require("cs", "warehouse", "adjudicator", "admin")
    try:
        return disputes.set_batch_clock(batch_id, body.day, body.hour, body.minute, actor.id)
    except BusinessError as e:
        return biz_error(e)


@router.post("/batches/{batch_id}/release")
def release_batch(batch_id: str, body: ReleaseIn, actor: Actor = Depends(current_actor)):
    actor.require("warehouse", "admin")
    try:
        return disputes.release_batch(batch_id, actor_id=actor.id, release_to=body.release_to,
                                       ts=body.ts, day=body.day)
    except BusinessError as e:
        return biz_error(e)


@router.post("/batches/{batch_id}/seal-check")
def seal_check(batch_id: str, body: VerifyIn | None = None, actor: Actor = Depends(current_actor)):
    actor.require("verifier", "warehouse", "adjudicator", "admin")
    b = body or VerifyIn()
    try:
        return disputes.seal_integrity_check(batch_id, actor_id=actor.id, ts=b.ts, day=b.day)
    except BusinessError as e:
        return biz_error(e)


# ---------------------------------------------------------------- 案件 / 争点

@router.get("/cases/{case_id}")
def get_case(case_id: str, actor: Actor = Depends(current_actor)):
    try:
        return disputes.case_detail(case_id, actor)
    except BusinessError as e:
        return biz_error(e)


@router.post("/cases/{case_id}/issues")
def add_issue(case_id: str, body: AddIssueIn, actor: Actor = Depends(current_actor)):
    actor.require("customer", "admin")
    try:
        return disputes.add_issue(case_id, face=body.face, defect=body.defect, title=body.title,
                                  statement=body.statement, actor_id=actor.id, ts=body.ts, day=body.day)
    except BusinessError as e:
        return biz_error(e)


@router.post("/cases/{case_id}/recusal")
def recusal(case_id: str, body: RecusalIn, actor: Actor = Depends(current_actor)):
    try:
        return disputes.request_recusal(case_id, actor_id=actor.id, reason=body.reason, ts=body.ts, day=body.day)
    except BusinessError as e:
        return biz_error(e)


@router.post("/cases/{case_id}/assign-adjudicator")
def assign_adjudicator(case_id: str, body: AssignAdjudicatorIn, actor: Actor = Depends(current_actor)):
    actor.require("cs", "admin")
    try:
        return disputes.assign_adjudicator(case_id, body.adjudicator_id, ts=body.ts)
    except BusinessError as e:
        return biz_error(e)


@router.post("/cases/{case_id}/reply")
def customer_reply(case_id: str, body: ReplyIn, actor: Actor = Depends(current_actor)):
    actor.require("customer")
    try:
        return disputes.customer_reply(case_id, actor_id=actor.id, reply=body.reply, note=body.note)
    except BusinessError as e:
        return biz_error(e)


@router.post("/cases/{case_id}/adjudicate")
def adjudicate(case_id: str, body: RulingIn, actor: Actor = Depends(current_actor)):
    actor.require("adjudicator", "admin")
    try:
        return disputes.adjudicate_case(
            case_id, adjudicator_id=actor.id,
            decision=body.decision, reason=body.reason,
            findings=[f.model_dump() for f in body.findings], award_fen=body.award_fen,
            evidence_scope_ids=body.evidence_scope_ids, excluded_evidence_ids=body.excluded_evidence_ids,
            missing_evidence=body.missing_evidence, late_handling=body.late_handling,
            ts=body.ts, day=body.day, ruling_id=body.ruling_id,
            adjustment_proposal=body.adjustment_proposal)
    except BusinessError as e:
        return biz_error(e)


@router.post("/cases/{case_id}/adjustment")
def case_adjustment(case_id: str, body: AdjustmentIn, actor: Actor = Depends(current_actor)):
    actor.require("cs", "adjudicator", "admin")
    try:
        return disputes.create_case_adjustment(case_id, actor_id=actor.id, amount_fen=body.amount_fen,
                                               reason=body.reason)
    except BusinessError as e:
        return biz_error(e)


@router.get("/cases/{case_id}/missing-faces")
def missing_faces(case_id: str, actor: Actor = Depends(current_actor)):
    try:
        disputes.case_detail(case_id, actor)
        return {"missing": disputes.list_missing_faces(case_id)}
    except BusinessError as e:
        return biz_error(e)


# ---------------------------------------------------------------- 争点回应 / 质疑

@router.post("/issues/{issue_id}/respond")
def respond_issue(issue_id: str, body: RespondIssueIn, actor: Actor = Depends(current_actor)):
    actor.require("warehouse", "admin")
    try:
        return disputes.respond_issue(issue_id, text=body.text, actor_id=actor.id, ts=body.ts, day=body.day)
    except BusinessError as e:
        return biz_error(e)


@router.post("/issues/{issue_id}/challenge")
def challenge_issue(issue_id: str, body: ChallengeIn, actor: Actor = Depends(current_actor)):
    try:
        return disputes.challenge_issue(issue_id, challenger_id=actor.id, text=body.text)
    except BusinessError as e:
        return biz_error(e)


@router.post("/evidence/{evidence_id}/challenge")
def challenge_evidence(evidence_id: str, body: ChallengeIn, actor: Actor = Depends(current_actor)):
    try:
        return disputes.challenge_evidence(evidence_id, challenger_id=actor.id, text=body.text)
    except BusinessError as e:
        return biz_error(e)


# ---------------------------------------------------------------- 拍录 / 核验 / 封签 / 补核 / 擅拆

@router.post("/units/{unit_id}/capture")
def capture(unit_id: str, body: CaptureIn, actor: Actor = Depends(current_actor)):
    actor.require("capture", "warehouse", "admin")
    try:
        # 批次由件反查；材料可挂案件/争点，也可仅挂批次
        from .. import db as _db
        with _db.txn() as conn:
            u = conn.execute("SELECT batch_id FROM box_units WHERE id=?", (unit_id,)).fetchone()
            if u is None:
                raise BusinessError(404, "UNIT_NOT_FOUND", f"件不存在: {unit_id}")
            batch_id = u["batch_id"]
        return disputes.add_evidence(
            batch_id=batch_id, unit_id=unit_id, title=body.title or f"{disputes.FACES.get(body.face,{}).get('label',body.face)}拍录",
            evidence_class=body.evidence_class, material_kind=body.material_kind, capturer_id=actor.id,
            captured_at=body.captured_at, day=body.day, case_id=body.case_id, issue_id=body.issue_id,
            face=body.face, visible_faces=body.visible_faces, unknown_parts=body.unknown_parts,
            quality=body.quality, defect=body.defect, blurry=body.blurry, source_ref=body.source_ref)
    except BusinessError as e:
        return biz_error(e)


@router.post("/units/{unit_id}/verify")
def verify(unit_id: str, body: VerifyIn, actor: Actor = Depends(current_actor)):
    actor.require("verifier", "warehouse", "admin")
    try:
        from .. import db as _db
        with _db.txn() as conn:
            u = conn.execute("SELECT batch_id FROM box_units WHERE id=?", (unit_id,)).fetchone()
            batch_id = u["batch_id"] if u else None
        return disputes.verify_unit(batch_id=batch_id, unit_id=unit_id, verifier_id=actor.id,
                                    ts=body.ts, day=body.day, note=body.note)
    except BusinessError as e:
        return biz_error(e)


@router.post("/units/{unit_id}/confirm-package")
def confirm_package(unit_id: str, body: VerifyIn, actor: Actor = Depends(current_actor)):
    actor.require("verifier", "warehouse", "admin")
    try:
        from .. import db as _db
        with _db.txn() as conn:
            u = conn.execute("SELECT batch_id FROM box_units WHERE id=?", (unit_id,)).fetchone()
            batch_id = u["batch_id"] if u else None
        return disputes.confirm_package_unit(batch_id=batch_id, unit_id=unit_id, verifier_id=actor.id,
                                             ts=body.ts, day=body.day)
    except BusinessError as e:
        return biz_error(e)


@router.post("/units/{unit_id}/seal")
def seal(unit_id: str, body: SealIn, actor: Actor = Depends(current_actor)):
    actor.require("warehouse", "admin")
    try:
        from .. import db as _db
        with _db.txn() as conn:
            u = conn.execute("SELECT batch_id FROM box_units WHERE id=?", (unit_id,)).fetchone()
            batch_id = u["batch_id"] if u else None
        return disputes.apply_seal(batch_id=batch_id, unit_id=unit_id, actor_id=actor.id,
                                   ts=body.ts, day=body.day, location=body.location)
    except BusinessError as e:
        return biz_error(e)


@router.post("/units/{unit_id}/supplement-approve")
def supplement_approve(unit_id: str, body: SupplementApproveIn, actor: Actor = Depends(current_actor)):
    actor.require("cs", "adjudicator", "admin")
    try:
        # 由件找案件（一件可能多案，取最近）
        from .. import db as _db
        with _db.txn() as conn:
            c = conn.execute("SELECT id FROM dispute_cases WHERE unit_id=? ORDER BY created_at DESC LIMIT 1",
                              (unit_id,)).fetchone()
            if c is None:
                raise BusinessError(404, "CASE_NOT_FOUND", "该件尚无争议案件")
            case_id = c["id"]
        return disputes.approve_supplement(case_id, body.face, approver_id=actor.id, reason=body.reason,
                                           ts=body.ts, day=body.day)
    except BusinessError as e:
        return biz_error(e)


@router.post("/units/{unit_id}/supplement-execute")
def supplement_execute(unit_id: str, body: SupplementExecuteIn, actor: Actor = Depends(current_actor)):
    actor.require("verifier", "warehouse", "admin")
    try:
        return disputes.execute_supplement(body.case_id, body.face, capturer_id=actor.id, defect=body.defect,
                                           title=body.title, unknown_parts=body.unknown_parts, ts=body.ts, day=body.day)
    except BusinessError as e:
        return biz_error(e)


@router.post("/units/{unit_id}/tamper")
def tamper(unit_id: str, body: TamperIn, actor: Actor = Depends(current_actor)):
    actor.require("warehouse", "admin")
    try:
        return disputes.tamper_open(unit_id, actor_id=actor.id, detail=body.detail, ts=body.ts, day=body.day)
    except BusinessError as e:
        return biz_error(e)


@router.post("/units/{unit_id}/cross-unit-attempt")
def cross_unit_attempt(unit_id: str, body: CrossUnitAttemptIn, actor: Actor = Depends(current_actor)):
    actor.require("warehouse", "capture", "admin")
    try:
        from .. import db as _db
        with _db.txn() as conn:
            u = conn.execute("SELECT batch_id FROM box_units WHERE id=?", (unit_id,)).fetchone()
            batch_id = u["batch_id"] if u else None
        return disputes.submit_substitute_evidence(batch_id=batch_id, unit_id=unit_id, target_face=body.target_face,
                                                   copy_from_evidence_id=body.copy_from_evidence_id,
                                                   actor_id=actor.id, ts=body.ts, day=body.day)
    except BusinessError as e:
        return biz_error(e)


# ---------------------------------------------------------------- 复核

@router.post("/reviews/{review_id}/resolve")
def resolve_review(review_id: str, body: ReviewResolveIn, actor: Actor = Depends(current_actor)):
    actor.require("adjudicator", "warehouse", "cs", "admin")
    try:
        return disputes.resolve_review(review_id, reviewer_id=actor.id, impact=body.impact,
                                        resolution_note=body.resolution_note, ts=body.ts, day=body.day,
                                        original_ruling_id=body.original_ruling_id,
                                        new_ruling_id=body.new_ruling_id)
    except BusinessError as e:
        return biz_error(e)


# ---------------------------------------------------------------- 材料文件（SVG，令牌可走 query 供 <img> 使用）

def _actor_from_token(raw: str | None) -> Actor:
    if not raw:
        raise BusinessError(401, "UNAUTHORIZED", "缺少登录令牌")
    payload = decode_token(raw)
    return Actor(id=payload["uid"], username=payload["username"], name=payload["name"], role=payload["role"])


@router.get("/artifacts/{evidence_id}/file")
def artifact_file(evidence_id: str, token: str | None = Query(default=None),
                  authorization: str | None = Header(default=None)):
    raw = token
    if not raw and authorization and authorization.startswith("Bearer "):
        raw = authorization[7:]
    try:
        actor = _actor_from_token(raw)
        path = disputes.artifact_access_path(evidence_id, actor)
    except BusinessError as e:
        return biz_error(e)
    except Exception:
        from fastapi import HTTPException
        raise HTTPException(status_code=401, detail="登录态无效或已过期")
    return FileResponse(str(path), media_type="image/svg+xml")
