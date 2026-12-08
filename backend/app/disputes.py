"""退货争议与材料保全领域服务（虚构收纳盒 · 明示商家约定 BOX_DISPUTE_AGREEMENT_V1）。

本模块落实题目要求的完整链路：
  具体件 × 具体差异主张 → 证据四分类（双方自述 / 交寄前资料 / 实际仓检观察 / 独立核验）
  → 带件标记的各面资料与封签（实际生成 SVG 并计算 sha256）→ 质疑 → 补核
  → 独立于原经办的裁定员逐争点作出有理由决定（范围锁定本件与争议金额）
  → 复核（回避 / 封签损坏 / 材料归错件，不删除原观点，裁定版本 append-only）
  → 顾客答复 → 经独立调整单办理再退/追偿，不修改原支付成功记录。

保全组织由本题开发者选定为 **SEAL_RETAIN_V1（原物封签留存到本案裁定及允许的补核结束）**：
10 件第 0 日收到、常规第 5 日裁定 → 每件占用 5 件日，合计 50 件日；
拍录岗/核验岗逐件依次操作，每件两岗合计 5 分钟（拍录 3 + 核验 2），10 件合计 50 分钟。
EVIDENCE_PACKAGE_V1（逐件证据包、第 1 日确认齐全后转出 → 10 件日 + 50 分钟）
仅由对照剧本 box-package-missing 与 /meta 对照计算演示，不是页面采用的保全组织。

所有时间戳可由调用方注入剧本脚本时间（与 scenarios.py 同一套 scn_ts 日历）。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from . import db, domain
from .domain import BusinessError, new_id, parse_ts, scn_ts

# ---------------------------------------------------------------- 常量与约定

AGREEMENT_KEY = "BOX_DISPUTE_AGREEMENT_V1"
AGREEMENT_NAME = "虚构收纳盒退货争议与材料保全约定（本题明示，不判断真实法律责任）"

PROTOCOL_SEAL = "SEAL_RETAIN_V1"          # 本平台选定并在页面落实
PROTOCOL_PACKAGE = "EVIDENCE_PACKAGE_V1"  # 商家同样认可的对照办法（对照剧本/纯算）

PROTOCOL_META = {
    PROTOCOL_SEAL: {
        "key": PROTOCOL_SEAL,
        "name_cn": "原物封签留存（本平台选定）",
        "desc": "每件生成带件标记的各面资料并加贴封签，原物留存封存库位至本案裁定及允许的补核结束；"
                "后来可追加检查未预料部位（如第3日底面）；前置制作较少，但持续占库且不能流转。",
        "sample_item_days": 50,       # 10 件 × 第0日→第5日 = 50 件日
        "sample_work_minutes": 50,    # 每件拍录3+核验2=5 分钟 × 10
        "release_day": 5,
        "can_inspect_unplanned_face": True,
    },
    PROTOCOL_PACKAGE: {
        "key": PROTOCOL_PACKAGE,
        "name_cn": "逐件证据包 + 确认齐全后释放（对照办法）",
        "desc": "逐件按获批拍录项目制作证据包并经核验岗独立核验，确认齐全后第1日把实物释放到获准处理方；"
                "积压少、占库仅 10 件日，但前置工作多；后来发现缺角度（如底面未拍）时实物已不可追回。",
        "sample_item_days": 10,       # 10 件 × 第0日→第1日 = 10 件日
        "sample_work_minutes": 50,
        "release_day": 1,
        "can_inspect_unplanned_face": False,
    },
}

# 获批拍录项目（第0日标准六面；不含底面 —— 底面是第3日才提出的未预料部位）
STANDARD_PLAN = ["LID_TOP", "LID_EDGE", "FRONT", "BACK", "LEFT", "RIGHT"]

FACES: dict[str, dict[str, str]] = {
    "LID_TOP": {"label": "盒盖顶面", "short": "盖顶"},
    "LID_EDGE": {"label": "盒盖沿/扣位", "short": "盖沿"},
    "FRONT": {"label": "正面", "short": "正面"},
    "BACK": {"label": "背面", "short": "背面"},
    "LEFT": {"label": "左面", "short": "左面"},
    "RIGHT": {"label": "右面", "short": "右面"},
    "BOTTOM": {"label": "底面", "short": "底面"},
    "INTERIOR": {"label": "内部", "short": "内部"},
    "SEAL": {"label": "封签影像", "short": "封签"},
}

EVIDENCE_CLASSES = {
    "PARTY_STATEMENT": {"label": "双方自述", "color": "gray",
                        "note": "当事人陈述本身不是客观物证，须与其他材料印证，不能单独定事实。"},
    "PRE_SHIPMENT": {"label": "交寄前资料", "color": "blue",
                     "note": "顾客在把退件交承运前形成的照片/视频截帧；记录拍录者、时间、件号与可见面。"},
    "WAREHOUSE_OBSERVATION": {"label": "实际仓检观察", "color": "orange",
                              "note": "仓检岗到场拆包、逐件验收时的实际拍录与观察；原仓检人是该项观察的责任人。"},
    "INDEPENDENT_VERIFY": {"label": "独立核验", "color": "green",
                           "note": "核验岗/裁定员安排的独立拍录与复核；与原经办无利益同一。"},
}

QUALITY_LABEL = {"CLEAR": "清晰", "BLURRY": "模糊", "PARTIAL": "角度不全"}

DECISION_LABEL = {
    "MERCHANT_LIABLE": "商家承担该件争议款",
    "MISSING_EVIDENCE_MERCHANT_BEAR": "缺证按约由商家承担",
    "PARTIAL": "部分支持（金额在锁定范围内调整）",
    "CUSTOMER_RESPONSIBLE": "顾客主张不成立（仓检判断获支持）",
}

VERDICT_LABEL = {
    "SUPPORTED": "主张有证据支持",
    "REFUTED": "被证据反驳",
    "UNPROVEN": "事实不清/证据不足，不得作不利认定",
    "MISSING": "该面/该事实缺证",
}

REVIEW_TRIGGER_LABEL = {
    "ADJUDICATOR_RECUSAL": "原裁定员回避",
    "SEAL_DAMAGE": "物封签损坏/封存链异常",
    "MATERIAL_MISASSIGN": "材料归错件/同图跨件",
}

AGREEMENT_CLAUSES = [
    "本约定仅适用于本题虚构「叠盒乐」收纳盒与本地演练平台，不判断任何真实法律责任。",
    "顾客须就【具体件（件号）】与【具体差异（面/缺陷）】提出主张；原仓检人须逐项回应；"
    "裁定由独立于原经办的裁定员作出，并逐争点给出有理由决定。",
    "证据区分双方自述、交寄前资料、实际仓检观察、独立核验；每份材料记录拍录者、时间、件号、可见面与未知部分；"
    "sha256 相同只能证明内容相同，不能证明照片拍的是该件。",
    "保全二选一：封签留存（可追加检查未预料部位、占库 50 件日）或证据包齐全后第1日释放（占库 10 件日+50 分钟工时）。"
    "商家认可两种办法。",
    "商家若因自己释放实物或未覆盖获批拍录项目而无法举证，按本约定承担【本次锁定件、锁定争议金额】内的对应争议款；"
    "不强迫顾客补充其客观上不可能取得的证据，也不得拿别件底图顶替。",
    "裁定范围锁定本次件与争议金额；顾客事后追加一项差异不自动扩大到整单；已有真实付款记录保留不改写；"
    "需再退或追偿一律走独立调整单（审批+付款），不直接改原支付成功记录。",
    "双方各见获准证据与裁定理由；寄件标签上的姓名、地址、电话仅向本案当事人与履职岗位开放，无关用户不可见。",
    "原裁定员回避、封签损坏或材料归错件必须开复核并说明对结论/可复核范围的影响；复核与新版本裁定不删除原观点。",
]

ARTIFACT_DIR = Path(db.DB_PATH).parent / "dispute_artifacts"
ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)

STAFF_ROLES = {"cs", "warehouse", "finance", "dispatch", "adjudicator", "capture", "verifier", "admin"}
PII_FULL_ROLES = {"cs", "warehouse", "adjudicator", "capture", "verifier", "admin"}


# ---------------------------------------------------------------- 通用辅助

def _esc(s: Any) -> str:
    return (str(s if s is not None else "")
            .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def _name(conn: sqlite3.Connection, uid: str | None) -> str:
    if not uid:
        return "系统"
    r = conn.execute("SELECT name FROM users WHERE id=?", (uid,)).fetchone()
    return r["name"] if r else uid


def _ts(ts: str | None, day: int | None, batch: dict | None = None) -> str:
    if ts:
        return ts
    if day is not None:
        return scn_ts(day, 9)
    if batch and batch.get("script_clock"):
        return batch["script_clock"]
    return db.now_iso()


def _day_of(ts: str, anchor: str | None) -> int | None:
    if not anchor:
        return None
    try:
        return (parse_ts(ts).date() - parse_ts(anchor).date()).days
    except Exception:
        return None


def _devent(conn: sqlite3.Connection, *, batch_id: str, action: str, ts: str,
            case_id: str | None = None, actor_id: str | None = None, actor_role: str | None = None,
            day: int | None = None, detail: Any = None, run_id: str | None = None) -> None:
    conn.execute(
        "INSERT INTO dispute_events(case_id,batch_id,ts,script_day,actor_id,actor_role,action,detail,run_id)"
        " VALUES(?,?,?,?,?,?,?,?,?)",
        (case_id, batch_id, ts, day, actor_id, actor_role, action,
         json.dumps(detail, ensure_ascii=False) if detail is not None else None, run_id),
    )


def _cevent(conn: sqlite3.Connection, *, batch_id: str, action: str, ts: str,
            unit_id: str | None = None, unit_no: str | None = None, day: int | None = None,
            actor_id: str | None = None, actor_role: str | None = None, post: str | None = None,
            work_minutes: int = 0, from_location: str | None = None, to_location: str | None = None,
            note: str | None = None, detail: Any = None, run_id: str | None = None) -> None:
    conn.execute(
        "INSERT INTO dispute_custody_events(batch_id,unit_id,unit_no,ts,script_day,actor_id,actor_role,"
        "action,post,work_minutes,from_location,to_location,note,detail,run_id) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (batch_id, unit_id, unit_no, ts, day, actor_id, actor_role, action, post, work_minutes,
         from_location, to_location, note,
         json.dumps(detail, ensure_ascii=False) if detail is not None else None, run_id),
    )


def mask_phone(phone: str | None) -> str:
    if not phone:
        return "—"
    digits = "".join(ch for ch in phone if ch.isdigit())
    if len(digits) >= 7:
        return digits[:3] + "****" + digits[-4:]
    return "****"


def mask_address(addr: str | None) -> str:
    if not addr:
        return "—"
    # 保留到区/县级，详细门牌号脱敏
    for sep in ("区", "县", "市"):
        idx = addr.find(sep)
        if idx >= 0 and idx + 1 < len(addr):
            return addr[: idx + 1] + "****（详细地址已脱敏）"
    return "****（详细地址已脱敏）"


def label_for_viewer(label_json: str | None, actor: Any | None) -> dict | None:
    if not label_json:
        return None
    label = json.loads(label_json)
    role = getattr(actor, "role", None)
    uid = getattr(actor, "id", None)
    full = role in PII_FULL_ROLES or (role == "customer" and uid == label.get("customer_id"))
    out = dict(label)
    out["pii_full"] = bool(full)
    if not full:
        out["sender_phone"] = mask_phone(label.get("sender_phone"))
        out["sender_address"] = mask_address(label.get("sender_address"))
    return out


def authorize_batch_view(batch: dict, actor: Any | None) -> None:
    """争议材料仅本案顾客与履职岗位可见；无关顾客/用户 403。"""
    if actor is None:
        raise BusinessError(401, "UNAUTHORIZED", "缺少登录令牌")
    if actor.role == "admin" or actor.role in STAFF_ROLES:
        return
    if actor.role == "customer" and actor.id == batch["customer_id"]:
        return
    raise BusinessError(403, "DISPUTE_FORBIDDEN",
                        "该退货争议与当前账号无关：争点、证据与寄件标签仅向本案当事人和履职岗位开放")


# ---------------------------------------------------------------- 实际生成带件标记的资料（SVG）

def _svg_doc(body: str, *, title: str, width: int = 960, height: int = 640) -> bytes:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
        f'font-family="PingFang SC, Microsoft YaHei, Noto Sans CJK SC, sans-serif">'
        f'<rect width="{width}" height="{height}" fill="#f7f8fc"/>'
        f'<rect x="14" y="14" width="{width-28}" height="{height-28}" rx="18" fill="#ffffff" stroke="#d9deea" stroke-width="2"/>'
        f'{body}</svg>'
    ).encode("utf-8")


def _crack_points(face: str, x: int, y: int) -> str:
    if face == "BOTTOM":
        pts = [(x - 150, y - 40), (x - 90, y - 10), (x - 40, y - 34), (x + 10, y + 6),
               (x + 60, y - 18), (x + 120, y + 10), (x + 160, y - 6)]
    elif face in ("LID_EDGE", "LID_TOP"):
        pts = [(x - 120, y), (x - 70, y - 26), (x - 20, y - 6), (x + 30, y - 30),
               (x + 80, y - 8), (x + 130, y - 24)]
    else:
        pts = [(x - 90, y - 60), (x - 40, y - 20), (x - 60, y + 30), (x + 10, y + 70),
               (x + 50, y + 120)]
    return " ".join(f"{px},{py}" for px, py in pts)


def render_material_svg(*, ev_id: str, unit_no: str, title: str, class_label: str, class_color: str,
                       capturer: str, captured_at: str, face_label: str, visible_labels: list[str],
                       unknown: str, quality: str = "CLEAR", defect: str | None = None,
                       blurry: bool = False, source_ref: str | None = None) -> bytes:
    """生成一张带【件号】【拍录者】【时间】【可见面】【未知部分】标记的演练资料图。

    这是真实写入磁盘、可经 HTTP 读取的 SVG；content_hash 对生成字节取 sha256。
    """
    q_label = QUALITY_LABEL.get(quality, quality)
    blur_filter = '<filter id="blur"><feGaussianBlur stdDeviation="2.8"/></filter>' if blurry else ""
    group_filter = ' filter="url(#blur)"' if blurry else ""
    color_map = {"gray": "#6b7280", "blue": "#2f54eb", "orange": "#e8610a", "green": "#15a05a",
                 "red": "#d93026", "violet": "#722ed1", "cyan": "#08979c"}
    cc = color_map.get(class_color, "#2f54eb")
    ts_short = captured_at.replace("T", " ")[:16]
    vis = "、".join(visible_labels) if visible_labels else "未标注"
    crack = ""
    if defect:
        crack = (
            f'<polyline points="{_crack_points("BOTTOM" if "BOTTOM" in (face_label or "") else "LID_EDGE", 480, 330)}" '
            f'fill="none" stroke="#d93026" stroke-width="7" stroke-linecap="round" stroke-linejoin="round"/>'
            f'<polyline points="{_crack_points("BOTTOM" if "BOTTOM" in (face_label or "") else "LID_EDGE", 480, 330)}" '
            f'fill="none" stroke="#7a1410" stroke-width="2.5" stroke-linecap="round"/>'
            f'<text x="640" y="250" font-size="26" fill="#d93026" font-weight="700">裂纹（{_esc(defect)}）</text>'
        )
    # 收纳盒示意（按面变换取景）
    if "底面" in face_label:
        box = (
            f'<g{group_filter}>'
            f'<rect x="250" y="250" width="460" height="200" rx="26" fill="#e8f1ff" stroke="#8fb0f2" stroke-width="4"/>'
            f'<rect x="280" y="278" width="400" height="144" rx="16" fill="#dce9ff" stroke="#b9cffb" stroke-width="2"/>'
            f'<text x="480" y="360" text-anchor="middle" font-size="30" fill="#5b6675">收纳盒 · 底面视图</text>'
            f'{crack}</g>'
        )
    elif "盖沿" in face_label or "盖顶" in face_label:
        box = (
            f'<g{group_filter}>'
            f'<rect x="230" y="270" width="500" height="150" rx="22" fill="#eaf7f0" stroke="#8fd0b0" stroke-width="4"/>'
            f'<rect x="230" y="250" width="500" height="46" rx="18" fill="#d6f2e4" stroke="#8fd0b0" stroke-width="4"/>'
            f'<line x1="250" y1="296" x2="710" y2="296" stroke="#5aa985" stroke-width="3" stroke-dasharray="10 8"/>'
            f'<text x="480" y="360" text-anchor="middle" font-size="30" fill="#5b6675">收纳盒 · 盒盖/盖沿视图</text>'
            f'{crack}</g>'
        )
    else:
        box = (
            f'<g{group_filter}>'
            f'<rect x="280" y="250" width="400" height="210" rx="24" fill="#fff4e6" stroke="#f0b878" stroke-width="4"/>'
            f'<rect x="280" y="250" width="400" height="40" rx="18" fill="#ffe2c2" stroke="#f0b878" stroke-width="4"/>'
            f'<text x="480" y="370" text-anchor="middle" font-size="30" fill="#5b6675">收纳盒 · {_esc(face_label)}</text>'
            f'{crack}</g>'
        )
    blur_note = ('<rect x="250" y="470" width="460" height="44" rx="10" fill="#fdeceb" stroke="#d93026"/>'
                 '<text x="480" y="499" text-anchor="middle" font-size="22" fill="#d93026" font-weight="700">'
                 '⚠ 模糊/低清资料：裂纹新旧与位置无法辨认，不能单独据此认定「商家胜诉」</text>') if blurry else ""
    body = f"""
    {blur_filter}
    <rect x="14" y="14" width="{960-28}" height="74" rx="18" fill="{cc}"/>
    <text x="40" y="48" font-size="26" fill="#ffffff" font-weight="700">{_esc(title)}</text>
    <text x="40" y="74" font-size="17" fill="#ffffff" opacity="0.92">{_esc(class_label)} · 资料编号 {_esc(ev_id)}</text>
    <rect x="700" y="28" width="226" height="48" rx="10" fill="#fff7d6" stroke="#e0b93c" stroke-width="2"/>
    <text x="813" y="60" text-anchor="middle" font-size="24" fill="#8a6d00" font-weight="800">件号 {_esc(unit_no)}</text>
    <text x="40" y="128" font-size="20" fill="#1f2733">可见面：<tspan font-weight="700">{_esc(face_label)}</tspan>　|　质量：
      <tspan font-weight="700" fill="{('#d93026' if blurry or quality=='BLURRY' else '#15a05a')}">{_esc(q_label)}</tspan>
      {('　|　来源：' + _esc(source_ref)) if source_ref else ''}</text>
    <text x="40" y="158" font-size="17" fill="#5b6675">拍录者：{_esc(capturer)}　·　拍摄/形成时间：{_esc(ts_short)}
     　·　实际可见面：{_esc(vis)}</text>
    {box}
    {blur_note}
    <rect x="40" y="528" width="880" height="86" rx="12" fill="#f1f3f7" stroke="#e4e8f0"/>
    <text x="58" y="558" font-size="17" fill="#1f2733" font-weight="700">未知部分 / 未覆盖范围：</text>
    <text x="58" y="586" font-size="16" fill="#5b6675">{_esc(unknown or '未声明')}</text>
    <text x="480" y="632" text-anchor="middle" font-size="14" fill="#8a94a6">
      本地演练生成资料（虚构收纳盒）· sha256 见系统记录 · 哈希相同仅证明内容相同，不证明拍摄对象是该件</text>
    <text x="880" y="200" text-anchor="middle" font-size="40" fill="{cc}" opacity="0.08" font-weight="900"
      transform="rotate(-18 880 200)">{_esc(unit_no)}</text>
    """
    return _svg_doc(body, title=title)


def render_seal_svg(*, seal_no: str, unit_no: str, seal_hash: str, applied_by: str,
                    applied_at: str, location: str, status: str = "INTACT") -> bytes:
    st_label = {"INTACT": "封签完好", "RESEALED": "授权补核后重新封签", "BROKEN": "封签损坏/被擅拆",
                "OPEN_AUTHORIZED": "授权开签中", "RELEASED": "随物转出"}.get(status, status)
    st_color = "#15a05a" if status in ("INTACT", "RESEALED") else ("#d93026" if status in ("BROKEN",) else "#d48806")
    body = f"""
    <circle cx="480" cy="300" r="190" fill="#fff" stroke="#d93026" stroke-width="10"/>
    <circle cx="480" cy="300" r="160" fill="none" stroke="#d93026" stroke-width="3" stroke-dasharray="14 10"/>
    <text x="480" y="250" text-anchor="middle" font-size="44" fill="#d93026" font-weight="900">封 签</text>
    <text x="480" y="310" text-anchor="middle" font-size="30" fill="#1f2733" font-weight="800">{_esc(seal_no)}</text>
    <text x="480" y="356" text-anchor="middle" font-size="26" fill="#1f2733">件号 {_esc(unit_no)}</text>
    <text x="480" y="400" text-anchor="middle" font-size="18" fill="#5b6675" class="mono">hash {_esc(seal_hash[:16])}…</text>
    <rect x="330" y="440" width="300" height="52" rx="10" fill="{st_color}"/>
    <text x="480" y="475" text-anchor="middle" font-size="24" fill="#fff" font-weight="700">{_esc(st_label)}</text>
    <text x="480" y="560" text-anchor="middle" font-size="17" fill="#5b6675">施封人：{_esc(applied_by)} · {_esc(applied_at.replace('T',' ')[:16])}</text>
    <text x="480" y="588" text-anchor="middle" font-size="17" fill="#5b6675">封存库位：{_esc(location or '—')}</text>
    """
    return _svg_doc(body, title=f"封签 {seal_no}")


def _write_artifact(ev_id: str, data: bytes) -> tuple[str, str]:
    path = ARTIFACT_DIR / f"{ev_id}.svg"
    path.write_bytes(data)
    return str(path), hashlib.sha256(data).hexdigest()


def artifact_path_for(ev_id: str) -> Path:
    return ARTIFACT_DIR / f"{ev_id}.svg"


# ---------------------------------------------------------------- 批次与商业订单（原付款保留）

def create_box_batch(*, batch_id: str, protocol: str, customer_id: str, label: dict,
                     price_fen: int = 7900, unit_count: int = 10, anchor_ts: str,
                     received_ts: str | None = None, order_id: str | None = None,
                     sku_key: str = "P-BOX-STACK-DEMO", product_title: str = "「叠盒乐」透明收纳盒（虚构演练商品）",
                     run_id: str | None = None, capture_plan: list[str] | None = None) -> dict[str, Any]:
    """建立 10 件收纳盒争议批次，并建立对应的已支付订单（原支付成功记录真实入账、后续不改写）。"""
    if protocol not in PROTOCOL_META:
        raise BusinessError(400, "BAD_PROTOCOL", f"未知保全协议: {protocol}")
    if unit_count != 10:
        raise BusinessError(400, "BAD_BATCH_SIZE", "本题样例固定 10 件")
    received_ts = received_ts or anchor_ts
    order_id = order_id or f"O-BOX-{batch_id}"
    plan = capture_plan or STANDARD_PLAN
    with db.txn() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO products(sku_key,product_id,model,title,spec_name,list_price_fen,"
            "stock_on_hand,stock_reserved,stock_quarantine,run_id) VALUES(?,?,?,?,?,?,?,0,0,?)",
            (sku_key, "P-BOX-STACK", "StackBox", product_title, "透明款 · 大号（虚构）", price_fen, 100, run_id),
        )
        p = conn.execute("SELECT stock_on_hand FROM products WHERE sku_key=?", (sku_key,)).fetchone()
        if p and p["stock_on_hand"] == 100 and run_id:
            # 仅在本剧本自建 SKU 时补一条期初台账（与 scenarios.make_sku 同构）
            exists = conn.execute("SELECT 1 FROM stock_ledger WHERE ref_id=?", (f"{run_id}-opening",)).fetchone()
            if not exists:
                conn.execute(
                    "INSERT INTO stock_ledger(ts,sku_key,delta_on_hand,delta_reserved,delta_quarantine,"
                    "balance_on_hand,balance_reserved,balance_quarantine,reason,ref_type,ref_id,actor_id,note,run_id)"
                    " VALUES(?,?,?,0,0,?,?,0,'OPENING_BALANCE','scenario',?,'system','剧本初始可售库存',?)",
                    (anchor_ts, sku_key, 100, 100, 100, f"{run_id}-opening", run_id),
                )
        total = price_fen * unit_count
        created = parse_ts(received_ts) - __import__("datetime").timedelta(days=2)
        created_s = created.isoformat(timespec="seconds")
        conn.execute(
            "INSERT INTO orders(id,customer_id,payer_user_id,payment_no,status,total_fen,created_at,paid_at,"
            "delivered_at,delivery_proof,run_id) VALUES(?,?,?,?, 'DELIVERED',?,?,?,?,NULL,?)",
            (order_id, customer_id, customer_id, "PAY-" + order_id, total, created_s, created_s,
             received_ts, run_id),
        )
        db_add_purchase_money(conn, order_id, customer_id, total, created_s, run_id)
        line_id = f"L-{order_id}"
        conn.execute(
            "INSERT INTO order_lines(id,order_id,sku_key,product_title,model,spec_name,unit_price_fen,qty,delivered_qty,run_id)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (line_id, order_id, sku_key, product_title, "StackBox", "透明款 · 大号（虚构）",
             price_fen, unit_count, unit_count, run_id),
        )
        conn.execute(
            "INSERT INTO box_batches(id,run_id,protocol,agreement_version,customer_id,order_id,sku_key,"
            "product_title,unit_price_fen,unit_count,anchor_ts,script_clock,capture_plan,label_json,status,"
            "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'ACTIVE',?,?)",
            (batch_id, run_id, protocol, AGREEMENT_KEY, customer_id, order_id, sku_key, product_title,
             price_fen, unit_count, anchor_ts, anchor_ts, json.dumps(plan, ensure_ascii=False),
             json.dumps({**label, "customer_id": customer_id}, ensure_ascii=False), anchor_ts, anchor_ts),
        )
        for i in range(1, unit_count + 1):
            uid = f"U-{batch_id}-{i:02d}"
            unit_no = f"BX-2026-{i:04d}" if protocol == PROTOCOL_SEAL else f"PKG-BX-{i:04d}"
            conn.execute(
                "INSERT INTO order_units(id,line_id,order_id,sku_key,unit_no,status,current_rma_id,run_id)"
                " VALUES(?,?,?,?,?, 'DELIVERED',NULL,?)",
                (uid, line_id, order_id, sku_key, unit_no, run_id),
            )
            conn.execute(
                "INSERT INTO box_units(id,batch_id,seq,unit_no,location,custody_status,check_complete,"
                "package_ready,received_day,note,run_id) VALUES(?,?,?,?,?,?,0,0,0,'第0日随退件批次到场',?)",
                (uid, batch_id, i, unit_no, "收货登记区", "RECEIVED", run_id),
            )
            _cevent(conn, batch_id=batch_id, unit_id=uid, unit_no=unit_no, action="RECEIVE", ts=received_ts,
                    day=0, actor_id="u_wang", actor_role="warehouse", to_location="收货登记区",
                    note="第0日收到具体件并登记件号（10件同批）", run_id=run_id)
        _cevent(conn, batch_id=batch_id, action="BATCH_RECEIVED", ts=received_ts, day=0,
                actor_id="u_wang", actor_role="warehouse",
                detail={"unit_count": unit_count, "protocol": protocol, "plan": plan},
                note="10 件收纳盒第 0 日全部收到；常规第 5 日裁定（封签协议）/第 1 日证据包转出（包协议）",
                run_id=run_id)
        _devent(conn, batch_id=batch_id, action="BATCH_CREATED", ts=received_ts, day=0,
                actor_id=customer_id, actor_role="customer",
                detail={"protocol": protocol, "order_id": order_id, "total_fen": total}, run_id=run_id)
    return batch_detail(batch_id)


def db_add_purchase_money(conn: sqlite3.Connection, order_id: str, customer_id: str,
                          total_fen: int, ts: str, run_id: str | None) -> None:
    conn.execute(
        "INSERT INTO money_ledger(ts,direction,amount_fen,kind,ref_type,ref_id,payer_user_id,actor_id,"
        "note,idempotency_key,run_id) VALUES(?,'IN',?,'PURCHASE','order',?,?,?,'收纳盒订单实付（本地演练支付成功，保留不改写）',?,?)",
        (ts, total_fen, order_id, customer_id, customer_id, f"MONEY:PURCHASE:{order_id}", run_id),
    )


def set_batch_clock(batch_id: str, day: int, hour: int = 9, minute: int = 0, actor_id: str = "admin") -> dict:
    if day < 0 or day > 30:
        raise BusinessError(400, "BAD_DAY", "剧本日需在 0..30")
    clock = scn_ts(day, hour, minute)
    with db.txn() as conn:
        b = _get_batch(conn, batch_id)
        conn.execute("UPDATE box_batches SET script_clock=?, updated_at=? WHERE id=?", (clock, clock, batch_id))
        _devent(conn, batch_id=batch_id, action="CLOCK_ADVANCE", ts=clock, day=day, actor_id=actor_id,
                detail={"day": day, "clock": clock})
    return batch_detail(batch_id)


# ---------------------------------------------------------------- 争点与案件

def _get_batch(conn: sqlite3.Connection, batch_id: str) -> dict:
    r = conn.execute("SELECT * FROM box_batches WHERE id=?", (batch_id,)).fetchone()
    if r is None:
        raise BusinessError(404, "BATCH_NOT_FOUND", f"争议批次不存在: {batch_id}")
    return dict(r)


def _get_unit(conn: sqlite3.Connection, unit_id: str) -> dict:
    r = conn.execute("SELECT * FROM box_units WHERE id=?", (unit_id,)).fetchone()
    if r is None:
        raise BusinessError(404, "UNIT_NOT_FOUND", f"批次具体件不存在: {unit_id}")
    return dict(r)


def _get_case(conn: sqlite3.Connection, case_id: str) -> dict:
    r = conn.execute("SELECT * FROM dispute_cases WHERE id=?", (case_id,)).fetchone()
    if r is None:
        raise BusinessError(404, "CASE_NOT_FOUND", f"争议案件不存在: {case_id}")
    return dict(r)


def register_case(*, case_id: str, batch_id: str, unit_id: str, customer_id: str,
                  original_inspector_id: str, locked_amount_fen: int, claim_summary: str,
                  issue: dict, ts: str | None = None, day: int | None = None,
                  run_id: str | None = None) -> dict[str, Any]:
    """建立「具体件 × 争议」案件并登记第一个争点（顾客就具体差异提出主张）。"""
    ts = _ts(ts, day)
    with db.txn() as conn:
        b = _get_batch(conn, batch_id)
        u = _get_unit(conn, unit_id)
        if u["batch_id"] != batch_id:
            raise BusinessError(400, "UNIT_BATCH_MISMATCH", "件不属于该批次")
        if locked_amount_fen > b["unit_price_fen"] or locked_amount_fen <= 0:
            raise BusinessError(400, "SCOPE_AMOUNT_BAD",
                                f"锁定争议金额须在 1..件单价 {b['unit_price_fen']} 分之间；裁定范围只锁本件")
        conn.execute(
            "INSERT INTO dispute_cases(id,batch_id,unit_id,unit_no,customer_id,original_inspector_id,"
            "adjudicator_id,status,locked_amount_fen,claim_summary,created_at,updated_at,run_id)"
            " VALUES(?,?,?,?,?,?,NULL,'OPEN',?,?,?,?,?)",
            (case_id, batch_id, unit_id, u["unit_no"], customer_id, original_inspector_id,
             locked_amount_fen, claim_summary, ts, ts, run_id),
        )
        _insert_issue(conn, case_id=case_id, seq=1, data=issue, actor_id=customer_id, ts=ts,
                      day=day or _day_of(ts, b["anchor_ts"]), run_id=run_id)
        _devent(conn, batch_id=batch_id, case_id=case_id, action="CASE_OPENED", ts=ts,
                day=day or _day_of(ts, b["anchor_ts"]), actor_id=customer_id, actor_role="customer",
                detail={"unit_no": u["unit_no"], "locked_amount_fen": locked_amount_fen,
                        "original_inspector_id": original_inspector_id, "claim": claim_summary}, run_id=run_id)
    return case_detail(case_id)


def _insert_issue(conn: sqlite3.Connection, *, case_id: str, seq: int, data: dict,
                  actor_id: str, ts: str, day: int | None, run_id: str | None) -> str:
    iid = data.get("id") or new_id("DI")
    face = data["face"]
    if face not in FACES:
        raise BusinessError(400, "BAD_FACE", f"未知可见面/部位: {face}")
    conn.execute(
        "INSERT INTO dispute_issues(id,case_id,seq,raised_day,raised_at,raised_by,face,defect,title,"
        "statement,status,created_at,run_id) VALUES(?,?,?,?,?,?,?,?,?,?,'RAISED',?,?)",
        (iid, case_id, seq, day if day is not None else 0, ts, actor_id, face, data["defect"],
         data["title"], data["statement"], ts, run_id),
    )
    _devent(conn, batch_id=conn.execute("SELECT batch_id FROM dispute_cases WHERE id=?", (case_id,)).fetchone()["batch_id"],
            case_id=case_id, action="ISSUE_RAISED", ts=ts, day=day, actor_id=actor_id, actor_role="customer",
            detail={"issue_id": iid, "seq": seq, "face": face, "defect": data["defect"], "title": data["title"]},
            run_id=run_id)
    return iid


def add_issue(case_id: str, *, face: str, defect: str, title: str, statement: str,
              actor_id: str, ts: str | None = None, day: int | None = None) -> dict[str, Any]:
    """顾客追加争点（如第3日底面裂纹）；仍锁定同一具体件与金额，不扩大到整单。"""
    with db.txn() as conn:
        case = _get_case(conn, case_id)
        if case["customer_id"] != actor_id:
            raise BusinessError(403, "NOT_OWNER", "只有本案顾客可以追加争点")
        b = _get_batch(conn, case["batch_id"])
        ts = _ts(ts, day, b)
        seq = conn.execute("SELECT COALESCE(MAX(seq),0)+1 s FROM dispute_issues WHERE case_id=?", (case_id,)).fetchone()["s"]
        iid = _insert_issue(conn, case_id=case_id, seq=seq,
                            data={"face": face, "defect": defect, "title": title, "statement": statement},
                            actor_id=actor_id, ts=ts, day=day or _day_of(ts, b["anchor_ts"]),
                            run_id=case["run_id"])
        conn.execute("UPDATE dispute_cases SET updated_at=? WHERE id=?", (ts, case_id))
    return case_detail(case_id)


def respond_issue(issue_id: str, *, text: str, actor_id: str, ts: str | None = None,
                  day: int | None = None) -> dict[str, Any]:
    """原仓检人对争点逐项回应；非原经办一律 403（职责身份硬校验）。"""
    if not text or not text.strip():
        raise BusinessError(400, "EMPTY_RESPONSE", "仓检回应内容不能为空")
    with db.txn() as conn:
        iss = conn.execute("SELECT * FROM dispute_issues WHERE id=?", (issue_id,)).fetchone()
        if iss is None:
            raise BusinessError(404, "ISSUE_NOT_FOUND", f"争点不存在: {issue_id}")
        case = _get_case(conn, iss["case_id"])
        if actor_id != case["original_inspector_id"]:
            raise BusinessError(403, "INSPECTOR_MISMATCH",
                                "必须由本案【原仓检人】逐项回应；其他仓管不能替代原经办回应")
        b = _get_batch(conn, case["batch_id"])
        ts = _ts(ts, day, b)
        conn.execute(
            "UPDATE dispute_issues SET response_text=?, responder_id=?, responded_at=?, status='ANSWERED' WHERE id=?",
            (text, actor_id, ts, issue_id),
        )
        _devent(conn, batch_id=case["batch_id"], case_id=case["id"], action="INSPECTOR_RESPOND", ts=ts,
                day=day or _day_of(ts, b["anchor_ts"]), actor_id=actor_id, actor_role="warehouse",
                detail={"issue_id": issue_id, "text": text}, run_id=case["run_id"])
    return case_detail(case["id"])


def challenge_issue(issue_id: str, *, challenger_id: str, text: str, ts: str | None = None) -> dict[str, Any]:
    with db.txn() as conn:
        iss = conn.execute("SELECT * FROM dispute_issues WHERE id=?", (issue_id,)).fetchone()
        if iss is None:
            raise BusinessError(404, "ISSUE_NOT_FOUND", f"争点不存在: {issue_id}")
        case = _get_case(conn, iss["case_id"])
        ts = ts or db.now_iso()
        conn.execute("UPDATE dispute_issues SET challenge_text=?, challenge_by=?, challenged_at=? WHERE id=?",
                     (text, challenger_id, ts, issue_id))
        _devent(conn, batch_id=case["batch_id"], case_id=case["id"], action="ISSUE_CHALLENGED", ts=ts,
                actor_id=challenger_id, detail={"issue_id": issue_id, "text": text}, run_id=case["run_id"])
    return case_detail(case["id"])


def challenge_evidence(evidence_id: str, *, challenger_id: str, text: str, ts: str | None = None) -> dict[str, Any]:
    with db.txn() as conn:
        ev = conn.execute("SELECT * FROM dispute_evidence WHERE id=?", (evidence_id,)).fetchone()
        if ev is None:
            raise BusinessError(404, "EVIDENCE_NOT_FOUND", f"材料不存在: {evidence_id}")
        ts = ts or db.now_iso()
        conn.execute(
            "UPDATE dispute_evidence SET status='CHALLENGED', challenge_note=?, challenge_by=?, challenged_at=? WHERE id=?",
            (text, challenger_id, ts, evidence_id),
        )
        _devent(conn, batch_id=ev["batch_id"], case_id=ev["case_id"], action="EVIDENCE_CHALLENGED", ts=ts,
                actor_id=challenger_id, detail={"evidence_id": evidence_id, "text": text},
                run_id=ev["run_id"])
    return batch_detail(ev["batch_id"])


# ---------------------------------------------------------------- 证据采集与哈希

def add_evidence(*, batch_id: str, unit_id: str, title: str, evidence_class: str, capturer_id: str,
                captured_at: str | None = None, day: int | None = None, case_id: str | None = None,
                issue_id: str | None = None, material_kind: str = "PHOTO", face: str | None = None,
                visible_faces: list[str] | None = None, unknown_parts: str = "", quality: str = "CLEAR",
                defect: str | None = None, blurry: bool = False, source_ref: str | None = None,
                evidence_id: str | None = None, copy_from_evidence_id: str | None = None,
                content_bytes: bytes | None = None, run_id: str | None = None,
                capturer_name: str | None = None, registered_at: str | None = None) -> dict[str, Any]:
    """登记一份材料：实际生成带件标记 SVG（或复制既有字节以复现同图跨件），计算哈希并落库。

    captured_at 是资料形成/拍摄时间（写入图面）；registered_at 是进入争议材料册的时间
    （用于「裁定时又收到新凭证」这类到达时点）；缺省两者相同。
    """
    if evidence_class not in EVIDENCE_CLASSES:
        raise BusinessError(400, "BAD_EVIDENCE_CLASS", f"未知证据分类: {evidence_class}")
    if quality not in QUALITY_LABEL:
        raise BusinessError(400, "BAD_QUALITY", f"未知质量标记: {quality}")
    eid = evidence_id or new_id("EV")
    with db.txn() as conn:
        b = _get_batch(conn, batch_id)
        u = _get_unit(conn, unit_id)
        if u["batch_id"] != batch_id:
            raise BusinessError(400, "UNIT_BATCH_MISMATCH", "件不属于该批次")
        cap_name = capturer_name or _name(conn, capturer_id)
        cap_ts = captured_at or _ts(None, day, b)
        reg_ts = registered_at or cap_ts
        d = day if day is not None else _day_of(cap_ts, b["anchor_ts"])
        if content_bytes is not None:
            data = content_bytes
        elif copy_from_evidence_id:
            src = conn.execute("SELECT file_path FROM dispute_evidence WHERE id=?", (copy_from_evidence_id,)).fetchone()
            if src is None or not src["file_path"] or not Path(src["file_path"]).exists():
                raise BusinessError(404, "SOURCE_ARTIFACT_MISSING", f"被复制的资料不存在: {copy_from_evidence_id}")
            data = Path(src["file_path"]).read_bytes()
        else:
            vis_labels = [FACES.get(f, {"label": f})["label"] for f in (visible_faces or ([face] if face else []))]
            cls_meta = EVIDENCE_CLASSES[evidence_class]
            data = render_material_svg(
                ev_id=eid, unit_no=u["unit_no"], title=title, class_label=cls_meta["label"],
                class_color=cls_meta["color"], capturer=f"{cap_name}（{capturer_id}）", captured_at=cap_ts,
                face_label=FACES.get(face, {"label": face or "未标注"})["label"] if face else "未标注部位",
                visible_labels=vis_labels, unknown=unknown_parts, quality=quality, defect=defect,
                blurry=blurry or quality == "BLURRY", source_ref=source_ref)
        path, digest = _write_artifact(eid, data)
        conn.execute(
            "INSERT INTO dispute_evidence(id,batch_id,case_id,unit_id,unit_no,issue_id,evidence_class,"
            "material_kind,title,capturer_id,capturer_name,captured_at,script_day,face,visible_faces,"
            "unknown_parts,quality,file_path,content_hash,hash_alg,source_ref,status,approved,"
            "cross_unit_duplicate,created_at,run_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'COLLECTED',0,0,?,?)",
            (eid, batch_id, case_id, unit_id, u["unit_no"], issue_id, evidence_class, material_kind, title,
             capturer_id, cap_name, cap_ts, d, face,
             json.dumps(visible_faces or ([face] if face else []), ensure_ascii=False), unknown_parts,
             quality, path, digest, "sha256", source_ref, reg_ts, run_id),
        )
        _devent(conn, batch_id=batch_id, case_id=case_id, action="EVIDENCE_COLLECTED", ts=reg_ts, day=d,
                actor_id=capturer_id,
                detail={"evidence_id": eid, "unit_no": u["unit_no"], "class": evidence_class, "face": face,
                        "quality": quality, "hash": digest[:16], "title": title,
                        "captured_at": cap_ts, "registered_at": reg_ts}, run_id=run_id)
        _flag_cross_unit(conn, batch_id)
    return get_evidence(eid)


def get_evidence(evidence_id: str) -> dict[str, Any]:
    with db.txn() as conn:
        r = conn.execute("SELECT * FROM dispute_evidence WHERE id=?", (evidence_id,)).fetchone()
        if r is None:
            raise BusinessError(404, "EVIDENCE_NOT_FOUND", f"材料不存在: {evidence_id}")
        d = dict(r)
        d["visible_faces_list"] = json.loads(d["visible_faces"] or "[]")
        return d


def _flag_cross_unit(conn: sqlite3.Connection, batch_id: str | None = None) -> list[dict]:
    """同哈希出现在 ≥2 个不同件号 → 标记跨件重复（哈希只证明同内容，不证明拍的是该件）。"""
    sql = ("SELECT content_hash, COUNT(DISTINCT unit_no) nu, GROUP_CONCAT(DISTINCT unit_no) units, "
           "GROUP_CONCAT(id) ids FROM dispute_evidence WHERE content_hash IS NOT NULL")
    args: list[Any] = []
    if batch_id:
        sql += " AND batch_id=?"
        args.append(batch_id)
    sql += " GROUP BY content_hash HAVING nu>1"
    groups = [dict(r) for r in conn.execute(sql, args).fetchall()]
    for g in groups:
        ids = g["ids"].split(",")
        placeholders = ",".join("?" for _ in ids)
        conn.execute(f"UPDATE dispute_evidence SET cross_unit_duplicate=1 WHERE id IN ({placeholders})", ids)
    return groups


def detect_cross_unit(batch_id: str, *, opened_by: str = "u_ver", ts: str | None = None,
                      day: int | None = None, auto_review: bool = True) -> dict[str, Any]:
    """核验岗独立核验：扫描同图跨件；发现归错件自动开 MATERIAL_MISASSIGN 复核。"""
    ts = ts or db.now_iso()
    opened: list[dict] = []
    with db.txn() as conn:
        b = _get_batch(conn, batch_id)
        groups = _flag_cross_unit(conn, batch_id)
        for g in groups:
            ev_rows = conn.execute(
                "SELECT id,case_id,unit_no,title FROM dispute_evidence WHERE content_hash=?",
                (g["content_hash"],)).fetchall()
            case_ids = {r["case_id"] for r in ev_rows if r["case_id"]}
            for cid in case_ids:
                exists = conn.execute(
                    "SELECT 1 FROM dispute_reviews WHERE case_id=? AND trigger='MATERIAL_MISASSIGN' AND status='OPEN'",
                    (cid,)).fetchone()
                if exists or not auto_review:
                    continue
                rid = new_id("DRV")
                reason = (f"核验发现同一内容哈希 {g['content_hash'][:16]}… 同时挂在件 {g['units']} 下"
                          f"（资料 {g['ids']}）。哈希相同只能证明文件内容相同，不能证明该图拍的是争议件；"
                          f"疑似材料归错件/同图跨件，须开复核并将该图移出裁定证据范围、重新独立拍录。")
                conn.execute(
                    "INSERT INTO dispute_reviews(id,case_id,batch_id,trigger,title,reason,opened_by,opened_at,"
                    "script_day,status,created_at,run_id) VALUES(?,?,?, 'MATERIAL_MISASSIGN','材料归错件/同图跨件复核',"
                    "?,? ,?,?,'OPEN',?,?)",
                    (rid, cid, batch_id, reason, opened_by, ts, day or _day_of(ts, b["anchor_ts"]), ts, b["run_id"]),
                )
                _devent(conn, batch_id=batch_id, case_id=cid, action="REVIEW_OPENED", ts=ts,
                        day=day, actor_id=opened_by, actor_role="verifier",
                        detail={"review_id": rid, "trigger": "MATERIAL_MISASSIGN", "hash": g["content_hash"][:16],
                                "units": g["units"]}, run_id=b["run_id"])
                opened.append({"review_id": rid, "case_id": cid, **g})
    return {"groups": groups, "reviews_opened": opened}


def submit_substitute_evidence(*, batch_id: str, unit_id: str, target_face: str,
                                copy_from_evidence_id: str, actor_id: str,
                                ts: str | None = None, day: int | None = None) -> dict[str, Any]:
    """明确的「拿别件资料补本件缺角度」企图：源哈希已属于另一件 → 409 CROSS_UNIT_HASH 拒绝。"""
    with db.txn() as conn:
        u = _get_unit(conn, unit_id)
        src = conn.execute("SELECT * FROM dispute_evidence WHERE id=?", (copy_from_evidence_id,)).fetchone()
        if src is None:
            raise BusinessError(404, "SOURCE_NOT_FOUND", "被借用的资料不存在")
        if src["unit_no"] != u["unit_no"]:
            raise BusinessError(409, "CROSS_UNIT_HASH",
                                f"拒绝以件 {src['unit_no']} 的资料冒充件 {u['unit_no']} 的{FACES.get(target_face,{}).get('label',target_face)}："
                                f"两内容哈希相同也只能证明同内容，不能证明拍的是本件；缺证须按约定列缺证由商家承担，禁止别件底图顶替",
                                {"source_unit_no": src["unit_no"], "target_unit_no": u["unit_no"],
                                 "content_hash": src["content_hash"]})
    return add_evidence(batch_id=batch_id, unit_id=unit_id, title=f"{FACES.get(target_face,{}).get('label',target_face)}补拍",
                        evidence_class="INDEPENDENT_VERIFY", capturer_id=actor_id, face=target_face,
                        copy_from_evidence_id=copy_from_evidence_id, ts=ts, day=day)


# ---------------------------------------------------------------- 两岗拍录/核验与封签

def log_custody(*, batch_id: str, unit_id: str, action: str, actor_id: str,
                post: str | None = None, work_minutes: int = 0, ts: str | None = None,
                day: int | None = None, note: str | None = None, detail: Any = None,
                to_location: str | None = None, run_id: str | None = None) -> dict[str, Any]:
    with db.txn() as conn:
        b = _get_batch(conn, batch_id)
        u = _get_unit(conn, unit_id)
        ts = _ts(ts, day, b)
        role = conn.execute("SELECT role FROM users WHERE id=?", (actor_id,)).fetchone()
        _cevent(conn, batch_id=batch_id, unit_id=unit_id, unit_no=u["unit_no"], action=action, ts=ts,
                day=day or _day_of(ts, b["anchor_ts"]), actor_id=actor_id,
                actor_role=role["role"] if role else None, post=post, work_minutes=work_minutes,
                to_location=to_location or u["location"], note=note, detail=detail, run_id=run_id or b["run_id"])
    return {"ok": True}


def verify_unit(*, batch_id: str, unit_id: str, verifier_id: str, ts: str | None = None,
                day: int | None = None, note: str = "核验岗核对件号标记、哈希、可见面与拍录项目完整性",
                work_minutes: int = 2, auto_cross_review: bool = True) -> dict[str, Any]:
    """核验岗对一件的拍录资料做独立核验；两岗依次操作，本件核完才置 check_complete。"""
    with db.txn() as conn:
        b = _get_batch(conn, batch_id)
        u = _get_unit(conn, unit_id)
        ts = _ts(ts, day, b)
        d = day or _day_of(ts, b["anchor_ts"])
        plan = json.loads(b["capture_plan"] or "[]")
        rows = conn.execute("SELECT DISTINCT face FROM dispute_evidence WHERE unit_id=? AND face IS NOT NULL",
                            (unit_id,)).fetchall()
        have = {r["face"] for r in rows}
        missing_plan = [f for f in plan if f not in have]
        blurry = conn.execute("SELECT COUNT(*) n FROM dispute_evidence WHERE unit_id=? AND quality='BLURRY'",
                              (unit_id,)).fetchone()["n"]
        cross = conn.execute("SELECT COUNT(*) n FROM dispute_evidence WHERE unit_id=? AND cross_unit_duplicate=1",
                             (unit_id,)).fetchone()["n"]
        conn.execute("UPDATE box_units SET check_complete=1, location=? WHERE id=?",
                     ("封存库位（待封签/已封签）" if b["protocol"] == PROTOCOL_SEAL else "证据包区", unit_id))
        _cevent(conn, batch_id=batch_id, unit_id=unit_id, unit_no=u["unit_no"], action="VERIFY", ts=ts, day=d,
                actor_id=verifier_id, actor_role="verifier", post="VERIFY_POST", work_minutes=work_minutes,
                note=note, detail={"plan": plan, "missing_plan_faces": missing_plan, "blurry_count": blurry,
                                   "cross_unit_count": cross}, run_id=b["run_id"])
        result = {"unit_no": u["unit_no"], "missing_plan_faces": missing_plan, "blurry": blurry,
                  "cross_unit": cross, "check_complete": True}
    cross_info = detect_cross_unit(batch_id, opened_by=verifier_id, ts=ts, day=day,
                                   auto_review=auto_cross_review)
    result["cross_groups"] = cross_info["groups"]
    result["reviews_opened"] = cross_info["reviews_opened"]
    return result


def confirm_package_unit(*, batch_id: str, unit_id: str, verifier_id: str,
                          ts: str | None = None, day: int | None = None,
                          work_minutes: int = 2) -> dict[str, Any]:
    """包协议：逐件证据包确认齐全（获批拍录项目全覆盖、无跨件哈希）后 package_ready=1。"""
    v = verify_unit(batch_id=batch_id, unit_id=unit_id, verifier_id=verifier_id, ts=ts, day=day,
                    work_minutes=work_minutes, auto_cross_review=True)
    if v["missing_plan_faces"]:
        raise BusinessError(409, "PACKAGE_INCOMPLETE",
                            f"件 {v['unit_no']} 证据包缺少获批拍录面: {v['missing_plan_faces']}，不能确认齐全")
    if v["cross_unit"]:
        raise BusinessError(409, "PACKAGE_CROSS_UNIT",
                            f"件 {v['unit_no']} 存在同图跨件标记，须先开复核处理，不能确认证据包齐全")
    with db.txn() as conn:
        b = _get_batch(conn, batch_id)
        u = _get_unit(conn, unit_id)
        ts = _ts(ts, day, b)
        conn.execute("UPDATE box_units SET package_ready=1, custody_status='PACKAGE_READY', location='证据包已确认·待转出' WHERE id=?",
                     (unit_id,))
        _cevent(conn, batch_id=batch_id, unit_id=unit_id, unit_no=u["unit_no"], action="PACKAGE_CONFIRM",
                ts=ts, day=day or _day_of(ts, b["anchor_ts"]), actor_id=verifier_id, actor_role="verifier",
                post="VERIFY_POST", note="证据包按获批拍录项目核对齐全、哈希/件号一致，确认可释放实物",
                run_id=b["run_id"])
    return {"unit_no": v["unit_no"], "package_ready": True}


def apply_seal(*, batch_id: str, unit_id: str, actor_id: str, ts: str | None = None,
               day: int | None = None, location: str = "封存库位 A-07（演练）") -> dict[str, Any]:
    """对一件实物加贴唯一封签并生成封签影像与哈希；封签号唯一。"""
    sid = new_id("SEALR")
    with db.txn() as conn:
        b = _get_batch(conn, batch_id)
        u = _get_unit(conn, unit_id)
        ts = _ts(ts, day, b)
        d = day if day is not None else _day_of(ts, b["anchor_ts"])
        cap_name = _name(conn, actor_id)
        seal_no = f"SEAL-{u['unit_no']}-{d if d is not None else 0:02d}"
        if conn.execute("SELECT 1 FROM dispute_seals WHERE seal_no=?", (seal_no,)).fetchone():
            seal_no = f"SEAL-{u['unit_no']}-{d if d is not None else 0:02d}-{sid[-4:]}"
        data = render_seal_svg(seal_no=seal_no, unit_no=u["unit_no"], seal_hash="", applied_by=cap_name,
                               applied_at=ts, location=location, status="INTACT")
        path, digest = _write_artifact(sid, data)
        # 用真实哈希重绘一次，使封签影像上的哈希与库内一致
        data2 = render_seal_svg(seal_no=seal_no, unit_no=u["unit_no"], seal_hash=digest, applied_by=cap_name,
                                applied_at=ts, location=location, status="INTACT")
        path2, digest2 = _write_artifact(sid, data2)
        conn.execute(
            "INSERT INTO dispute_seals(id,batch_id,unit_id,unit_no,seal_no,seal_hash,artifact_path,applied_by,"
            "applied_at,script_day,location,status,created_at,run_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,'INTACT',?,?)",
            (sid, batch_id, unit_id, u["unit_no"], seal_no, digest2, path2, actor_id, ts, d, location, ts, b["run_id"]),
        )
        conn.execute("UPDATE box_units SET custody_status='SEALED', location=? WHERE id=?", (location, unit_id))
        # 封签同时作为一份保全材料进入证据册（分类为实际仓检观察·封签影像）
        eid = f"EV-SEAL-{u['unit_no']}"
        conn.execute(
            "INSERT INTO dispute_evidence(id,batch_id,case_id,unit_id,unit_no,issue_id,evidence_class,material_kind,"
            "title,capturer_id,capturer_name,captured_at,script_day,face,visible_faces,unknown_parts,quality,"
            "file_path,content_hash,hash_alg,source_ref,status,approved,cross_unit_duplicate,created_at,run_id)"
            " VALUES(?,?,?, ?,?,?, 'WAREHOUSE_OBSERVATION','SEAL_PHOTO',?,?,?,?,?, 'SEAL','[\"SEAL\"]','封签整体影像；封签背面/封条内侧不可见','CLEAR',"
            "?,?, 'sha256','封签施封记录','COLLECTED',0,0,?,?)",
            (eid, batch_id, None, unit_id, u["unit_no"], None, f"封签影像 {seal_no}", actor_id, cap_name, ts, d,
             path2, digest2, ts, b["run_id"]))
        _cevent(conn, batch_id=batch_id, unit_id=unit_id, unit_no=u["unit_no"], action="SEAL_APPLY", ts=ts, day=d,
                actor_id=actor_id, actor_role="warehouse", from_location=u["location"], to_location=location,
                note=f"加贴封签 {seal_no}（哈希 {digest2[:16]}），原物封签留存、不得流转",
                detail={"seal_id": sid, "seal_no": seal_no, "hash": digest2}, run_id=b["run_id"])
    return get_seal(sid)


def get_seal(seal_id: str) -> dict[str, Any]:
    with db.txn() as conn:
        r = conn.execute("SELECT * FROM dispute_seals WHERE id=?", (seal_id,)).fetchone()
        if r is None:
            raise BusinessError(404, "SEAL_NOT_FOUND", f"封签不存在: {seal_id}")
        return dict(r)


# ---------------------------------------------------------------- 补核（授权开签 → 追加拍录 → 重新封签）

def approve_supplement(case_id: str, face: str, *, approver_id: str, reason: str,
                       ts: str | None = None, day: int | None = None) -> dict[str, Any]:
    """裁定/客服批准追加核验项目（如第3日底面）；未批准不得开签补拍。"""
    with db.txn() as conn:
        case = _get_case(conn, case_id)
        b = _get_batch(conn, case["batch_id"])
        ts = _ts(ts, day, b)
        d = day or _day_of(ts, b["anchor_ts"])
        if face not in FACES:
            raise BusinessError(400, "BAD_FACE", f"未知部位: {face}")
        _cevent(conn, batch_id=case["batch_id"], unit_id=case["unit_id"], unit_no=case["unit_no"],
                action="SUPPLEMENT_AUTHORIZE", ts=ts, day=d, actor_id=approver_id,
                actor_role=conn.execute("SELECT role FROM users WHERE id=?", (approver_id,)).fetchone()["role"],
                note=f"批准追加核验部位：{FACES[face]['label']}。事由：{reason}",
                detail={"case_id": case_id, "face": face, "reason": reason}, run_id=case["run_id"])
        _devent(conn, batch_id=case["batch_id"], case_id=case_id, action="SUPPLEMENT_APPROVED", ts=ts, day=d,
                actor_id=approver_id, detail={"face": face, "reason": reason}, run_id=case["run_id"])
    return case_detail(case_id)


def _supplement_authorized(conn: sqlite3.Connection, case_id: str, face: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM dispute_custody_events WHERE action='SUPPLEMENT_AUTHORIZE' AND detail LIKE ? LIMIT 1",
        (f'%"face": "{face}"%',)).fetchone()
    return row is not None


def execute_supplement(case_id: str, face: str, *, capturer_id: str, defect: str | None = None,
                      title: str | None = None, ts: str | None = None, day: int | None = None,
                      unknown_parts: str | None = None) -> dict[str, Any]:
    """核验岗执行已批准的补核：授权开签 → 独立拍录指定面（带件标记/哈希）→ 重新封签。"""
    with db.txn() as conn:
        case = _get_case(conn, case_id)
        b = _get_batch(conn, case["batch_id"])
        u = _get_unit(conn, case["unit_id"])
        ts = _ts(ts, day, b)
        d = day or _day_of(ts, b["anchor_ts"])
        if not _supplement_authorized(conn, case_id, face):
            raise BusinessError(409, "SUPPLEMENT_NOT_AUTHORIZED",
                                f"部位 {FACES.get(face,{}).get('label',face)} 的补核尚未获批，不得擅自开签拍录")
        seal = conn.execute("SELECT * FROM dispute_seals WHERE unit_id=? ORDER BY applied_at DESC LIMIT 1",
                            (u["id"],)).fetchone()
        # 1) 授权开签
        if seal is not None and seal["status"] in ("INTACT", "RESEALED"):
            conn.execute("UPDATE dispute_seals SET status='OPEN_AUTHORIZED', open_authorized_by=?, open_reason=?, open_at=? WHERE id=?",
                         (capturer_id, f"批准的 {FACES[face]['label']} 补核", ts, seal["id"]))
        conn.execute("UPDATE box_units SET custody_status='OPEN_AUTHORIZED' WHERE id=?", (u["id"],))
        _cevent(conn, batch_id=case["batch_id"], unit_id=u["id"], unit_no=u["unit_no"],
                action="AUTHORIZED_OPEN", ts=ts, day=d, actor_id=capturer_id, actor_role="verifier",
                from_location=u["location"], note=f"凭补核批准开签（{seal['seal_no'] if seal else '无封签'}）",
                detail={"face": face}, run_id=case["run_id"])
    # 2) 独立拍录（事务外写文件也行；add_evidence 自管事务）
    ev = add_evidence(batch_id=case["batch_id"], unit_id=u["id"], case_id=case_id,
                      issue_id=None, evidence_class="INDEPENDENT_VERIFY", material_kind="PHOTO",
                      title=title or f"补核·{FACES[face]['label']}独立拍录（核验岗）",
                      capturer_id=capturer_id, captured_at=ts, day=d, face=face,
                      visible_faces=[face],
                      unknown_parts=unknown_parts or f"仅拍录{FACES[face]['label']}；其余面与内部未在本次补核范围",
                      quality="CLEAR", defect=defect,
                      source_ref="补核授权项目", run_id=case["run_id"])
    # 把补核材料挂到对应争点（按 face 匹配该案件未裁定的同面争点）
    with db.txn() as conn:
        iss = conn.execute(
            "SELECT id FROM dispute_issues WHERE case_id=? AND face=? ORDER BY seq DESC LIMIT 1",
            (case_id, face)).fetchone()
        if iss:
            conn.execute("UPDATE dispute_evidence SET issue_id=? WHERE id=?", (iss["id"], ev["id"]))
        # 3) 重新封签
        reseal_no = f"SEAL-{u['unit_no']}-R2-D{d}"
        cap_name = _name(conn, capturer_id)
        data = render_seal_svg(seal_no=reseal_no, unit_no=u["unit_no"], seal_hash="", applied_by=cap_name,
                               applied_at=ts, location="封存库位 A-07（演练）", status="RESEALED")
        sid = new_id("SEALR")
        path, digest = _write_artifact(sid, data)
        data2 = render_seal_svg(seal_no=reseal_no, unit_no=u["unit_no"], seal_hash=digest,
                                applied_by=cap_name, applied_at=ts, location="封存库位 A-07（演练）", status="RESEALED")
        path2, digest2 = _write_artifact(sid, data2)
        if seal is not None:
            conn.execute(
                "UPDATE dispute_seals SET status='RESEALED', reseal_no=?, reseal_hash=?, reseal_path=?, "
                "reseal_at=?, reseal_by=? WHERE id=?",
                (reseal_no, digest2, path2, ts, capturer_id, seal["id"]))
        else:
            conn.execute(
                "INSERT INTO dispute_seals(id,batch_id,unit_id,unit_no,seal_no,seal_hash,artifact_path,applied_by,"
                "applied_at,script_day,location,status,reseal_no,reseal_hash,reseal_path,reseal_at,reseal_by,"
                "created_at,run_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,'RESEALED',?,?,?,?,?,?,?)",
                (sid, case["batch_id"], u["id"], u["unit_no"], reseal_no, digest2, path2, capturer_id, ts, d,
                 "封存库位 A-07（演练）", reseal_no, digest2, path2, ts, capturer_id, ts, case["run_id"]))
        conn.execute("UPDATE box_units SET custody_status='RESEALED', location='封存库位 A-07（补核后重新封签）' WHERE id=?",
                     (u["id"],))
        _cevent(conn, batch_id=case["batch_id"], unit_id=u["id"], unit_no=u["unit_no"], action="RESEAL", ts=ts, day=d,
                actor_id=capturer_id, actor_role="verifier",
                note=f"补核完成后重新封签 {reseal_no}（哈希 {digest2[:16]}）；封签链连续可查",
                detail={"reseal_no": reseal_no, "hash": digest2, "evidence_id": ev["id"]}, run_id=case["run_id"])
        _devent(conn, batch_id=case["batch_id"], case_id=case_id, action="SUPPLEMENT_DONE", ts=ts, day=d,
                actor_id=capturer_id, actor_role="verifier",
                detail={"face": face, "evidence_id": ev["id"], "hash": ev["content_hash"][:16]}, run_id=case["run_id"])
    return case_detail(case_id)


def tamper_open(unit_id: str, *, actor_id: str, detail: str, ts: str | None = None,
                day: int | None = None) -> dict[str, Any]:
    """演练演示「封存中擅自拆物」：如实记录擅拆动作、封签置 BROKEN 并自动开 SEAL_DAMAGE 复核。

    系统不阻止现实中的违规动作，但必须留痕、触发复核并说明对结论可复核范围的影响。
    """
    review_id = new_id("DRV")
    with db.txn() as conn:
        u = _get_unit(conn, unit_id)
        batch = _get_batch(conn, u["batch_id"])
        ts = _ts(ts, day, batch)
        d = day if day is not None else _day_of(ts, batch["anchor_ts"])
        seal = conn.execute("SELECT * FROM dispute_seals WHERE unit_id=? ORDER BY applied_at DESC LIMIT 1",
                            (unit_id,)).fetchone()
        if seal is not None:
            conn.execute(
                "UPDATE dispute_seals SET status='BROKEN', break_at=?, break_actor_id=?, break_detail=? WHERE id=?",
                (ts, actor_id, detail, seal["id"]))
        conn.execute("UPDATE box_units SET custody_status='BROKEN' WHERE id=?", (unit_id,))
        _cevent(conn, batch_id=batch["id"], unit_id=unit_id, unit_no=u["unit_no"], action="TAMPER_OPEN", ts=ts,
                day=d, actor_id=actor_id, actor_role=conn.execute("SELECT role FROM users WHERE id=?", (actor_id,)).fetchone()["role"],
                note="未经补核授权擅自拆封/接触封存物（违规演示动作，系统留痕并触发复核）",
                detail={"detail": detail, "seal_no": seal["seal_no"] if seal else None}, run_id=batch["run_id"])
        case = conn.execute("SELECT id FROM dispute_cases WHERE unit_id=? ORDER BY created_at LIMIT 1", (unit_id,)).fetchone()
        cid = case["id"] if case else None
        if cid:
            conn.execute(
                "INSERT INTO dispute_reviews(id,case_id,batch_id,trigger,title,reason,opened_by,opened_at,"
                "script_day,status,created_at,run_id) VALUES(?,?,?, 'SEAL_DAMAGE','封存中擅自拆物/封签损坏复核',"
                "?,?,?,?, 'OPEN',?,?)",
                (review_id, cid, batch["id"],
                 f"第{d}日 {actor_id} 未经授权拆开 {u['unit_no']} 封签（{seal['seal_no'] if seal else '无封签'}）：{detail}。"
                 f"封签完整性断裂，断封之后的观察不能单独证明封存原状；须评估对在案证据可采信范围与裁定的影响。",
                 actor_id, ts, d, ts, batch["run_id"]))
            _devent(conn, batch_id=batch["id"], case_id=cid, action="REVIEW_OPENED", ts=ts, day=d,
                    actor_id=actor_id, detail={"review_id": review_id, "trigger": "SEAL_DAMAGE"}, run_id=batch["run_id"])
    return {"tampered_unit": u["unit_no"], "review_id": review_id}


def seal_integrity_check(batch_id: str, *, actor_id: str = "u_ver", ts: str | None = None,
                         day: int | None = None) -> dict[str, Any]:
    with db.txn() as conn:
        b = _get_batch(conn, batch_id)
        ts = _ts(ts, day, b)
        seals = db.rows_to_dicts(conn.execute("SELECT * FROM dispute_seals WHERE batch_id=? ORDER BY unit_no",
                                              (batch_id,)).fetchall())
        broken = [s for s in seals if s["status"] == "BROKEN"]
        for s in broken:
            case = conn.execute("SELECT id FROM dispute_cases WHERE unit_id=? LIMIT 1", (s["unit_id"],)).fetchone()
            if case:
                exists = conn.execute(
                    "SELECT 1 FROM dispute_reviews WHERE case_id=? AND trigger='SEAL_DAMAGE' AND status='OPEN'",
                    (case["id"],)).fetchone()
                if not exists:
                    rid = new_id("DRV")
                    conn.execute(
                        "INSERT INTO dispute_reviews(id,case_id,batch_id,trigger,title,reason,opened_by,opened_at,"
                        "script_day,status,created_at,run_id) VALUES(?,?,?, 'SEAL_DAMAGE','封签损坏复核',?,?,?,'OPEN',?,?)",
                        (rid, case["id"], batch_id, f"封签 {s['seal_no']} 状态为 BROKEN（{s['break_detail']}）",
                         actor_id, ts, day, ts, b["run_id"]))
        _cevent(conn, batch_id=batch_id, action="SEAL_INTEGRITY_CHECK", ts=ts, day=day, actor_id=actor_id,
                note=f"封签完整性检查：{len(seals)} 枚封签，损坏 {len(broken)} 枚",
                detail={"broken": [s["seal_no"] for s in broken]}, run_id=b["run_id"])
        return {"seals": len(seals), "broken": [s["seal_no"] for s in broken]}


# ---------------------------------------------------------------- 转出与占用核算

def release_batch(batch_id: str, *, actor_id: str, release_to: str, ts: str | None = None,
                   day: int | None = None) -> dict[str, Any]:
    """整批转出/释放。硬守卫：包协议必须每件证据包确认齐全（未核完一件不能放走整批）；
    封签协议必须每件核完、案件均已裁定且无未结复核（留存到裁定及允许的补核结束）。"""
    with db.txn() as conn:
        b = _get_batch(conn, batch_id)
        if b["status"] == "CLOSED":
            return batch_detail(batch_id)
        units = db.rows_to_dicts(conn.execute("SELECT * FROM box_units WHERE batch_id=? ORDER BY seq", (batch_id,)).fetchall())
        ts = _ts(ts, day, b)
        d = day if day is not None else _day_of(ts, b["anchor_ts"])
        if b["protocol"] == PROTOCOL_PACKAGE:
            not_ready = [u["unit_no"] for u in units if not u["package_ready"]]
            if not_ready:
                raise BusinessError(409, "BATCH_NOT_FULLY_CHECKED",
                                     f"尚有 {len(not_ready)} 件未完成拍录+核验/证据包确认：{not_ready}；"
                                     f"未核完一件不能把整批先放走", {"pending_units": not_ready})
        else:
            not_checked = [u["unit_no"] for u in units if not u["check_complete"]]
            if not_checked:
                raise BusinessError(409, "BATCH_NOT_FULLY_CHECKED",
                                     f"尚有 {len(not_checked)} 件未完成两岗核验：{not_checked}")
            cases = conn.execute("SELECT id FROM dispute_cases WHERE batch_id=?", (batch_id,)).fetchall()
            for c in cases:
                if not conn.execute("SELECT 1 FROM dispute_rulings WHERE case_id=? LIMIT 1", (c["id"],)).fetchone():
                    raise BusinessError(409, "RULING_PENDING", f"案件 {c['id']} 尚未裁定，封签物不能释放")
                open_rev = conn.execute("SELECT COUNT(*) n FROM dispute_reviews WHERE case_id=? AND status='OPEN'",
                                         (c["id"],)).fetchone()["n"]
                if open_rev:
                    raise BusinessError(409, "REVIEW_OPEN", f"案件 {c['id']} 尚有 {open_rev} 个未结复核，封签物不能释放")
        for u in units:
            conn.execute("UPDATE box_units SET custody_status='RELEASED', released_day=?, release_to=?, location=? WHERE id=?",
                         (d, release_to, release_to, u["id"]))
            seal = conn.execute("SELECT id FROM dispute_seals WHERE unit_id=? ORDER BY applied_at DESC LIMIT 1",
                                (u["id"],)).fetchone()
            if seal:
                conn.execute("UPDATE dispute_seals SET status='RELEASED' WHERE id=?", (seal["id"],))
            _cevent(conn, batch_id=batch_id, unit_id=u["id"], unit_no=u["unit_no"], action="RELEASE_TRANSFER",
                    ts=ts, day=d, actor_id=actor_id,
                    from_location=u["location"], to_location=release_to,
                    note=f"保全结束，实物流转至获准处理方：{release_to}", run_id=b["run_id"])
        _cevent(conn, batch_id=batch_id, action="BATCH_RELEASE", ts=ts, day=d, actor_id=actor_id,
                to_location=release_to, detail={"unit_count": len(units), "release_day": d},
                note="整批流转（逐件均已满足释放前置）", run_id=b["run_id"])
        conn.execute("UPDATE box_batches SET status='CLOSED', updated_at=? WHERE id=?", (ts, batch_id))
        _devent(conn, batch_id=batch_id, action="BATCH_RELEASED", ts=ts, day=d, actor_id=actor_id,
                detail={"release_to": release_to}, run_id=b["run_id"])
    return batch_detail(batch_id)


def occupancy_conn(conn: sqlite3.Connection, batch_id: str) -> dict[str, Any]:
    """按真实流转动作核算每件占用件日与两岗工时（不使用预置汇总数）；须在已有事务连接内调用。"""
    b = _get_batch(conn, batch_id)
    units = db.rows_to_dicts(conn.execute("SELECT * FROM box_units WHERE batch_id=? ORDER BY seq", (batch_id,)).fetchall())
    per_unit = []
    total_days = 0.0
    total_work = 0
    for u in units:
        recv = conn.execute(
            "SELECT MIN(script_day) d FROM dispute_custody_events WHERE batch_id=? AND unit_id=? AND action='RECEIVE'",
            (batch_id, u["id"])).fetchone()["d"]
        rel = conn.execute(
            "SELECT MAX(script_day) d FROM dispute_custody_events WHERE batch_id=? AND unit_id=? AND action='RELEASE_TRANSFER'",
            (batch_id, u["id"])).fetchone()["d"]
        if rel is None:
            rel = conn.execute("SELECT MAX(script_day) d FROM dispute_custody_events WHERE batch_id=?",
                               (batch_id,)).fetchone()["d"]
        recv_d = recv if recv is not None else 0
        end_d = rel if rel is not None else 0
        days = max(0, end_d - recv_d)
        work = conn.execute(
            "SELECT COALESCE(SUM(work_minutes),0) w FROM dispute_custody_events WHERE batch_id=? AND unit_id=? "
            "AND post IN ('CAPTURE_POST','VERIFY_POST')", (batch_id, u["id"])).fetchone()["w"]
        extra = conn.execute(
            "SELECT COALESCE(SUM(work_minutes),0) w FROM dispute_custody_events WHERE batch_id=? AND unit_id=? "
            "AND action IN ('SUPPLEMENT_DONE')", (batch_id, u["id"])).fetchone()["w"]
        total_days += days
        total_work += work
        per_unit.append({"unit_no": u["unit_no"], "receive_day": recv_d, "release_day": end_d,
                         "item_days": days, "routine_work_minutes": work, "extra_work_minutes": extra,
                         "custody_status": u["custody_status"]})
    return {
        "batch_id": batch_id, "protocol": b["protocol"], "unit_count": len(units),
        "total_item_days": total_days, "total_routine_work_minutes": total_work,
        "per_unit": per_unit,
        "formula": "件日 = Σ(转出日 − 收到日)；常规两岗工时 = Σ拍录岗+核验岗 work_minutes（每件拍录3+核验2=5分钟）",
        "sample_expectation": PROTOCOL_META[b["protocol"]],
    }


def compute_occupancy(batch_id: str) -> dict[str, Any]:
    with db.txn() as conn:
        return occupancy_conn(conn, batch_id)


# ---------------------------------------------------------------- 复核

def open_review(case_id: str, trigger: str, title: str, reason: str, opened_by: str,
                ts: str | None = None, day: int | None = None, review_id: str | None = None) -> dict[str, Any]:
    if trigger not in REVIEW_TRIGGER_LABEL:
        raise BusinessError(400, "BAD_REVIEW_TRIGGER", f"未知复核触发: {trigger}")
    rid = review_id or new_id("DRV")
    with db.txn() as conn:
        case = _get_case(conn, case_id)
        b = _get_batch(conn, case["batch_id"])
        ts = _ts(ts, day, b)
        d = day or _day_of(ts, b["anchor_ts"])
        conn.execute(
            "INSERT INTO dispute_reviews(id,case_id,batch_id,trigger,title,reason,opened_by,opened_at,script_day,"
            "status,created_at,run_id) VALUES(?,?,?,?,?,?,?,?,?, 'OPEN',?,?)",
            (rid, case_id, case["batch_id"], trigger, title, reason, opened_by, ts, d, ts, case["run_id"]))
        _devent(conn, batch_id=case["batch_id"], case_id=case_id, action="REVIEW_OPENED", ts=ts, day=d,
                actor_id=opened_by, detail={"review_id": rid, "trigger": trigger, "reason": reason}, run_id=case["run_id"])
    return get_review(rid)


def resolve_review(review_id: str, *, reviewer_id: str, impact: str, resolution_note: str,
                   ts: str | None = None, day: int | None = None,
                   original_ruling_id: str | None = None, new_ruling_id: str | None = None) -> dict[str, Any]:
    if not impact or not impact.strip():
        raise BusinessError(400, "IMPACT_REQUIRED", "复核必须说明对结论与可复核范围的影响")
    with db.txn() as conn:
        rv = conn.execute("SELECT * FROM dispute_reviews WHERE id=?", (review_id,)).fetchone()
        if rv is None:
            raise BusinessError(404, "REVIEW_NOT_FOUND", f"复核单不存在: {review_id}")
        if rv["status"] != "OPEN":
            raise BusinessError(409, "REVIEW_ALREADY_RESOLVED", "复核单已处理")
        case = _get_case(conn, rv["case_id"])
        b = _get_batch(conn, rv["batch_id"])
        ts = _ts(ts, day, b)
        conn.execute(
            "UPDATE dispute_reviews SET status='RESOLVED', reviewer_id=?, resolved_at=?, impact=?, "
            "resolution_note=?, original_ruling_id=?, new_ruling_id=? WHERE id=?",
            (reviewer_id, ts, impact, resolution_note, original_ruling_id, new_ruling_id, review_id))
        _devent(conn, batch_id=rv["batch_id"], case_id=rv["case_id"], action="REVIEW_RESOLVED", ts=ts,
                day=day or _day_of(ts, b["anchor_ts"]), actor_id=reviewer_id,
                detail={"review_id": review_id, "trigger": rv["trigger"], "impact": impact,
                        "original_ruling_id": original_ruling_id, "new_ruling_id": new_ruling_id,
                        "principle": "复核不删除原裁定观点；新版本裁定保留版本链"}, run_id=case["run_id"])
    return get_review(review_id)


def get_review(review_id: str) -> dict[str, Any]:
    with db.txn() as conn:
        r = conn.execute("SELECT * FROM dispute_reviews WHERE id=?", (review_id,)).fetchone()
        if r is None:
            raise BusinessError(404, "REVIEW_NOT_FOUND", f"复核单不存在: {review_id}")
        return dict(r)


def request_recusal(case_id: str, *, actor_id: str, reason: str, ts: str | None = None,
                    day: int | None = None) -> dict[str, Any]:
    """原裁定员回避：顾客/裁定员/管理员提出，开 ADJUDICATOR_RECUSAL 复核。"""
    return open_review(case_id, "ADJUDICATOR_RECUSAL", "原裁定员回避复核", reason, actor_id, ts=ts, day=day)


def assign_adjudicator(case_id: str, adjudicator_id: str, *, ts: str | None = None) -> dict[str, Any]:
    with db.txn() as conn:
        case = _get_case(conn, case_id)
        ts = ts or db.now_iso()
        conn.execute("UPDATE dispute_cases SET adjudicator_id=?, updated_at=? WHERE id=?", (adjudicator_id, ts, case_id))
        _devent(conn, batch_id=case["batch_id"], case_id=case_id, action="ADJUDICATOR_ASSIGNED", ts=ts,
                actor_id="admin", detail={"adjudicator_id": adjudicator_id}, run_id=case["run_id"])
    return case_detail(case_id)


# ---------------------------------------------------------------- 独立裁定（有理由、范围锁定、版本留痕）

def adjudicate_case(case_id: str, *, adjudicator_id: str, decision: str, reason: str,
                     findings: list[dict[str, Any]], award_fen: int,
                     evidence_scope_ids: list[str] | None = None,
                     excluded_evidence_ids: list[str] | None = None,
                     missing_evidence: list[dict[str, Any]] | None = None,
                     late_handling: str | None = None, ts: str | None = None, day: int | None = None,
                     ruling_id: str | None = None, adjustment_proposal: dict | None = None) -> dict[str, Any]:
    if decision not in DECISION_LABEL:
        raise BusinessError(400, "BAD_DECISION", f"未知裁定结论: {decision}")
    if not reason or len(reason.strip()) < 10:
        raise BusinessError(400, "REASON_REQUIRED", "裁定必须给出有理由决定（不少于 10 字）")
    with db.txn() as conn:
        case = _get_case(conn, case_id)
        b = _get_batch(conn, case["batch_id"])
        # 独立性硬守卫：裁定员不得是原仓检经办人（原经办冒充独立员 → 403）
        if adjudicator_id == case["original_inspector_id"]:
            raise BusinessError(403, "ADJUDICATOR_CONFLICT",
                                f"裁定员 {adjudicator_id} 就是本案原仓检人；独立裁定必须由与原经办无关的裁定员作出")
        ts = _ts(ts, day, b)
        d = day if day is not None else _day_of(ts, b["anchor_ts"])
        if award_fen < 0 or award_fen > case["locked_amount_fen"]:
            raise BusinessError(400, "SCOPE_AMOUNT_LOCKED",
                                f"裁定给付 {award_fen} 超出锁定范围 {case['locked_amount_fen']} 分（仅限本件争议金额，不得自动扩到整单）")
        if decision in ("MERCHANT_LIABLE", "MISSING_EVIDENCE_MERCHANT_BEAR") and award_fen == 0:
            award_fen = case["locked_amount_fen"]
        version = conn.execute("SELECT COALESCE(MAX(version),0)+1 v FROM dispute_rulings WHERE case_id=?",
                               (case_id,)).fetchone()["v"]
        prev = conn.execute("SELECT id FROM dispute_rulings WHERE case_id=? ORDER BY version DESC LIMIT 1",
                            (case_id,)).fetchone()
        rid = ruling_id or new_id("DRUL")
        case_ev = db.rows_to_dicts(conn.execute("SELECT id,status,cross_unit_duplicate FROM dispute_evidence WHERE case_id=?",
                                                (case_id,)).fetchall())
        all_ids = [e["id"] for e in case_ev]
        excluded = list(excluded_evidence_ids or [])
        if evidence_scope_ids is None:
            scope = [e["id"] for e in case_ev if e["id"] not in excluded and not e["cross_unit_duplicate"]]
        else:
            scope = list(evidence_scope_ids)
        for eid in scope:
            if eid not in all_ids:
                raise BusinessError(400, "EVIDENCE_NOT_IN_CASE", f"获准证据不属于本案: {eid}")
        for eid in excluded:
            if eid not in all_ids:
                raise BusinessError(400, "EVIDENCE_NOT_IN_CASE", f"排除证据不属于本案: {eid}")
        # 逐争点事实认定回写
        for f in findings:
            iid = f["issue_id"]
            verdict = f.get("verdict", "UNPROVEN")
            if verdict not in VERDICT_LABEL:
                raise BusinessError(400, "BAD_VERDICT", f"未知事实认定: {verdict}")
            iss = conn.execute("SELECT id FROM dispute_issues WHERE id=? AND case_id=?", (iid, case_id)).fetchone()
            if not iss:
                raise BusinessError(400, "ISSUE_NOT_IN_CASE", f"争点不属于本案: {iid}")
            conn.execute("UPDATE dispute_issues SET finding=?, finding_reason=?, status='RULED' WHERE id=?",
                         (verdict, f.get("reason", ""), iid))
        # 获准/排除状态落库（双方各见获准证据）
        conn.execute("UPDATE dispute_evidence SET approved=0, status='COLLECTED' WHERE case_id=?", (case_id,))
        for eid in scope:
            conn.execute("UPDATE dispute_evidence SET approved=1, status='APPROVED' WHERE id=?", (eid,))
        for eid in excluded:
            conn.execute("UPDATE dispute_evidence SET approved=0, status='EXCLUDED' WHERE id=?", (eid,))
        proposal = adjustment_proposal or (
            {"kind": "DISPUTE_MONEY_ADJUST", "amount_fen": award_fen,
             "bearer": "MERCHANT" if award_fen > 0 else None,
             "clause": AGREEMENT_KEY + " §裁定范围与独立调整"} if award_fen > 0 else None)
        conn.execute(
            "INSERT INTO dispute_rulings(id,case_id,version,adjudicator_id,adjudicator_name,ts,script_day,decision,"
            "award_fen,scope_unit_no,scope_amount_fen,findings_json,evidence_scope_ids,excluded_evidence_ids,"
            "missing_evidence_json,late_handling,reason,adjustment_proposal_json,supersedes_id,created_at,run_id)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rid, case_id, version, adjudicator_id, _name(conn, adjudicator_id), ts, d, decision, award_fen,
             case["unit_no"], case["locked_amount_fen"], json.dumps(findings, ensure_ascii=False),
             json.dumps(scope, ensure_ascii=False), json.dumps(excluded, ensure_ascii=False),
             json.dumps(missing_evidence or [], ensure_ascii=False), late_handling, reason,
             json.dumps(proposal, ensure_ascii=False) if proposal else None,
             prev["id"] if prev else None, ts, case["run_id"]),
        )
        conn.execute("UPDATE dispute_cases SET status='ADJUDICATED', adjudicator_id=?, updated_at=? WHERE id=?",
                     (adjudicator_id, ts, case_id))
        _devent(conn, batch_id=case["batch_id"], case_id=case_id, action="RULING_ISSUED", ts=ts, day=d,
                actor_id=adjudicator_id, actor_role="adjudicator",
                detail={"ruling_id": rid, "version": version, "decision": decision, "award_fen": award_fen,
                        "scope_unit": case["unit_no"], "scope_amount": case["locked_amount_fen"],
                        "scope_evidence": len(scope), "excluded": excluded, "late_handling": bool(late_handling)},
                run_id=case["run_id"])
    return get_ruling(rid)


def get_ruling(ruling_id: str) -> dict[str, Any]:
    with db.txn() as conn:
        r = conn.execute("SELECT * FROM dispute_rulings WHERE id=?", (ruling_id,)).fetchone()
        if r is None:
            raise BusinessError(404, "RULING_NOT_FOUND", f"裁定不存在: {ruling_id}")
        d = dict(r)
        d["findings"] = json.loads(d.pop("findings_json") or "[]")
        d["evidence_scope_ids"] = json.loads(d.pop("evidence_scope_ids") or "[]")
        d["excluded_evidence_ids"] = json.loads(d.pop("excluded_evidence_ids") or "[]")
        d["missing_evidence"] = json.loads(d.pop("missing_evidence_json") or "[]")
        d["adjustment_proposal"] = json.loads(d.pop("adjustment_proposal_json") or "null")
        return d


def list_missing_faces(case_id: str) -> list[dict[str, Any]]:
    """对照每个已提出争点的部位，检查本案该件是否有实际材料覆盖；返回缺证清单。"""
    out: list[dict[str, Any]] = []
    with db.txn() as conn:
        case = _get_case(conn, case_id)
        for iss in conn.execute("SELECT * FROM dispute_issues WHERE case_id=? ORDER BY seq", (case_id,)).fetchall():
            covered = conn.execute(
                "SELECT COUNT(*) n FROM dispute_evidence WHERE unit_id=? AND (face=? OR visible_faces LIKE ?) "
                "AND status!='EXCLUDED' AND cross_unit_duplicate=0",
                (case["unit_id"], iss["face"], f'%"{iss["face"]}"%')).fetchone()["n"]
            if covered == 0:
                out.append({"issue_id": iss["id"], "face": iss["face"],
                            "face_label": FACES.get(iss["face"], {}).get("label", iss["face"]),
                            "defect": iss["defect"], "reason": "该争点部位没有任何获准、非跨件的在案资料"})
    return out


# ---------------------------------------------------------------- 顾客答复与独立钱款调整

def customer_reply(case_id: str, *, actor_id: str, reply: str, note: str | None = None,
                   ts: str | None = None) -> dict[str, Any]:
    if reply not in ("ACCEPT", "OBJECT", "ACK"):
        raise BusinessError(400, "BAD_REPLY", "答复必须为 ACCEPT/OBJECT/ACK")
    with db.txn() as conn:
        case = _get_case(conn, case_id)
        if case["customer_id"] != actor_id:
            raise BusinessError(403, "NOT_OWNER", "只有本案顾客可以答复裁定")
        ts = ts or db.now_iso()
        conn.execute("UPDATE dispute_cases SET customer_reply=?, customer_reply_note=?, customer_replied_at=?, updated_at=? WHERE id=?",
                     (reply, note, ts, ts, case_id))
        _devent(conn, batch_id=case["batch_id"], case_id=case_id, action="CUSTOMER_REPLY", ts=ts,
                actor_id=actor_id, actor_role="customer", detail={"reply": reply, "note": note}, run_id=case["run_id"])
    return case_detail(case_id)


def create_case_adjustment(case_id: str, *, actor_id: str, amount_fen: int | None = None,
                           reason: str | None = None) -> dict[str, Any]:
    """依裁定发起【独立调整单】：再退/追偿都走 adjustments 审批→执行，绝不改原支付成功记录。"""
    with db.txn() as conn:
        case = _get_case(conn, case_id)
        ruling = conn.execute("SELECT * FROM dispute_rulings WHERE case_id=? ORDER BY version DESC LIMIT 1",
                              (case_id,)).fetchone()
        if ruling is None:
            raise BusinessError(409, "NO_RULING", "案件尚未裁定，不能发起争议调整单")
        amount = amount_fen or ruling["award_fen"]
        if amount > case["locked_amount_fen"]:
            raise BusinessError(400, "SCOPE_AMOUNT_LOCKED", "调整金额不得超过裁定锁定的本件争议金额")
        if case["adjustment_id"]:
            raise BusinessError(409, "ADJUSTMENT_EXISTS", f"本案已有关联调整单 {case['adjustment_id']}，不得重复发起")
        payload = {"case_id": case_id, "batch_id": case["batch_id"], "unit_no": case["unit_no"],
                   "amount_fen": amount, "decision": ruling["decision"], "ruling_id": ruling["id"],
                   "reason": reason or ruling["reason"][:300]}
    adj = domain.propose_adjustment("DISPUTE_MONEY_ADJUST", payload, actor_id,
                                    reason or f"依裁定 {ruling['id']} 办理 {case['unit_no']} 争议款独立调整",
                                    run_id=case["run_id"], ref_type="dispute_case", ref_id=case_id)
    with db.txn() as conn:
        conn.execute("UPDATE dispute_cases SET adjustment_id=?, updated_at=? WHERE id=?",
                     (adj["id"], db.now_iso(), case_id))
        _devent(conn, batch_id=case["batch_id"], case_id=case_id, action="ADJUSTMENT_PROPOSED",
                ts=db.now_iso(), actor_id=actor_id, detail={"adjustment_id": adj["id"], "amount_fen": amount},
                run_id=case["run_id"])
    return {"adjustment": adj, "case": case_detail(case_id)}


def mark_case_adjustment_paid_conn(conn: sqlite3.Connection, case_id: str, adj_id: str,
                                   refund_id: str, ts: str) -> None:
    """由 domain.execute_adjustment 在同一事务内回调：调整款已真实出款 → 案件 SETTLED。"""
    case = conn.execute("SELECT * FROM dispute_cases WHERE id=?", (case_id,)).fetchone()
    if case is None:
        return
    conn.execute("UPDATE dispute_cases SET status='SETTLED', updated_at=? WHERE id=?", (ts, case_id))
    _devent(conn, batch_id=case["batch_id"], case_id=case_id, action="DISPUTE_ADJUSTMENT_PAID", ts=ts,
            actor_id="finance", actor_role="finance",
            detail={"adjustment_id": adj_id, "refund_id": refund_id}, run_id=case["run_id"])


# ---------------------------------------------------------------- 汇总读取

def case_detail(case_id: str, actor: Any | None = None) -> dict[str, Any]:
    with db.txn() as conn:
        case = _get_case(conn, case_id)
        if actor is not None:
            b = _get_batch(conn, case["batch_id"])
            authorize_batch_view(b, actor)
        case["issues"] = db.rows_to_dicts(conn.execute(
            "SELECT * FROM dispute_issues WHERE case_id=? ORDER BY seq", (case_id,)).fetchall())
        case["evidence"] = db.rows_to_dicts(conn.execute(
            "SELECT * FROM dispute_evidence WHERE case_id=? ORDER BY created_at, id", (case_id,)).fetchall())
        for e in case["evidence"]:
            e["visible_faces_list"] = json.loads(e.get("visible_faces") or "[]")
        case["rulings"] = []
        for r in conn.execute("SELECT * FROM dispute_rulings WHERE case_id=? ORDER BY version", (case_id,)).fetchall():
            d = dict(r)
            d["findings"] = json.loads(d.pop("findings_json") or "[]")
            d["evidence_scope_ids"] = json.loads(d.pop("evidence_scope_ids") or "[]")
            d["excluded_evidence_ids"] = json.loads(d.pop("excluded_evidence_ids") or "[]")
            d["missing_evidence"] = json.loads(d.pop("missing_evidence_json") or "[]")
            d["adjustment_proposal"] = json.loads(d.pop("adjustment_proposal_json") or "null")
            case["rulings"].append(d)
        case["reviews"] = db.rows_to_dicts(conn.execute(
            "SELECT * FROM dispute_reviews WHERE case_id=? ORDER BY created_at", (case_id,)).fetchall())
        case["events"] = db.rows_to_dicts(conn.execute(
            "SELECT * FROM dispute_events WHERE case_id=? ORDER BY id", (case_id,)).fetchall())
        case["adjustment"] = dict(conn.execute("SELECT * FROM adjustments WHERE id=?", (case["adjustment_id"],)).fetchone()) \
            if case["adjustment_id"] else None
        if case["adjustment"]:
            case["adjustment"]["refunds"] = db.rows_to_dicts(conn.execute(
                "SELECT * FROM refunds WHERE adjustment_id=?", (case["adjustment_id"],)).fetchall())
        batch = _get_batch(conn, case["batch_id"])
        case["batch"] = {"id": batch["id"], "protocol": batch["protocol"], "product_title": batch["product_title"],
                         "unit_price_fen": batch["unit_price_fen"], "anchor_ts": batch["anchor_ts"]}
        cust = conn.execute("SELECT id,username,name,role FROM users WHERE id=?", (case["customer_id"],)).fetchone()
        case["customer"] = dict(cust) if cust else {"id": case["customer_id"]}
        insp = conn.execute("SELECT id,username,name,role FROM users WHERE id=?", (case["original_inspector_id"],)).fetchone()
        case["original_inspector"] = dict(insp) if insp else {"id": case["original_inspector_id"]}
        return case


def batch_detail(batch_id: str, actor: Any | None = None) -> dict[str, Any]:
    with db.txn() as conn:
        b = _get_batch(conn, batch_id)
        if actor is not None:
            authorize_batch_view(b, actor)
        d = dict(b)
        d["capture_plan_list"] = json.loads(b["capture_plan"] or "[]")
        d["label"] = label_for_viewer(b["label_json"], actor)
        d["units"] = db.rows_to_dicts(conn.execute("SELECT * FROM box_units WHERE batch_id=? ORDER BY seq", (batch_id,)).fetchall())
        d["seals"] = db.rows_to_dicts(conn.execute("SELECT * FROM dispute_seals WHERE batch_id=? ORDER BY unit_no",
                                                   (batch_id,)).fetchall())
        evs = db.rows_to_dicts(conn.execute("SELECT * FROM dispute_evidence WHERE batch_id=? ORDER BY created_at, id",
                                            (batch_id,)).fetchall())
        for e in evs:
            e["visible_faces_list"] = json.loads(e.get("visible_faces") or "[]")
        d["evidence"] = evs
        d["custody_events"] = db.rows_to_dicts(conn.execute(
            "SELECT * FROM dispute_custody_events WHERE batch_id=? ORDER BY id", (batch_id,)).fetchall())
        d["events"] = db.rows_to_dicts(conn.execute(
            "SELECT * FROM dispute_events WHERE batch_id=? ORDER BY id", (batch_id,)).fetchall())
        cases = db.rows_to_dicts(conn.execute("SELECT * FROM dispute_cases WHERE batch_id=? ORDER BY created_at",
                                              (batch_id,)).fetchall())
        for c in cases:
            c["issue_count"] = conn.execute("SELECT COUNT(*) n FROM dispute_issues WHERE case_id=?", (c["id"],)).fetchone()["n"]
            c["ruling_count"] = conn.execute("SELECT COUNT(*) n FROM dispute_rulings WHERE case_id=?", (c["id"],)).fetchone()["n"]
            c["open_review_count"] = conn.execute(
                "SELECT COUNT(*) n FROM dispute_reviews WHERE case_id=? AND status='OPEN'", (c["id"],)).fetchone()["n"]
        d["cases"] = cases
        d["reviews"] = db.rows_to_dicts(conn.execute("SELECT * FROM dispute_reviews WHERE batch_id=? ORDER BY created_at",
                                                      (batch_id,)).fetchall())
        # 商业订单与钱账（原付款记录保留；普通退款/争议调整分别可查）
        order = conn.execute("SELECT * FROM orders WHERE id=?", (b["order_id"],)).fetchone()
        d["order"] = dict(order) if order else None
        if order:
            d["order_money"] = db.rows_to_dicts(conn.execute(
                "SELECT * FROM money_ledger WHERE ref_type='order' AND ref_id=? ORDER BY id", (order["id"],)).fetchall())
            d["order_rmas"] = db.rows_to_dicts(conn.execute(
                "SELECT id,r.status,r.type,r.customer_id FROM rmas r WHERE r.order_id=?",
                (order["id"],)).fetchall())
            rma_ids = [r["id"] for r in d["order_rmas"]]
            d["order_refunds"] = []
            if rma_ids:
                ph = ",".join("?" for _ in rma_ids)
                d["order_refunds"] = db.rows_to_dicts(conn.execute(
                    f"SELECT * FROM refunds WHERE rma_id IN ({ph}) ORDER BY created_at", rma_ids).fetchall())
            d["order_adjustments"] = db.rows_to_dicts(conn.execute(
                "SELECT * FROM adjustments WHERE ref_type='dispute_case' AND ref_id IN "
                "(SELECT id FROM dispute_cases WHERE batch_id=?) ORDER BY proposed_at", (batch_id,)).fetchall())
        d["occupancy"] = occupancy_conn(conn, batch_id)
        d["protocol_meta"] = PROTOCOL_META[b["protocol"]]
        return d


def list_batches(actor: Any | None = None) -> list[dict[str, Any]]:
    with db.txn() as conn:
        if actor is not None and actor.role == "customer":
            rows = conn.execute("SELECT * FROM box_batches WHERE customer_id=? ORDER BY created_at DESC",
                                (actor.id,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM box_batches ORDER BY created_at DESC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["case_count"] = conn.execute("SELECT COUNT(*) n FROM dispute_cases WHERE batch_id=?", (r["id"],)).fetchone()["n"]
            d["evidence_count"] = conn.execute("SELECT COUNT(*) n FROM dispute_evidence WHERE batch_id=?", (r["id"],)).fetchone()["n"]
            d["open_reviews"] = conn.execute(
                "SELECT COUNT(*) n FROM dispute_reviews rv JOIN dispute_cases c ON c.id=rv.case_id "
                "WHERE c.batch_id=? AND rv.status='OPEN'", (r["id"],)).fetchone()["n"]
            occ = occupancy_conn(conn, r["id"])
            d["total_item_days"] = occ["total_item_days"]
            d["work_minutes"] = occ["total_routine_work_minutes"]
            d["label"] = label_for_viewer(r["label_json"], actor)
            out.append(d)
        return out


def artifact_access_path(evidence_id: str, actor: Any) -> Path:
    with db.txn() as conn:
        ev = conn.execute("SELECT * FROM dispute_evidence WHERE id=?", (evidence_id,)).fetchone()
        if ev is None:
            raise BusinessError(404, "EVIDENCE_NOT_FOUND", f"材料不存在: {evidence_id}")
        b = _get_batch(conn, ev["batch_id"])
        authorize_batch_view(b, actor)
        path = Path(ev["file_path"] or artifact_path_for(evidence_id))
        if not path.exists():
            raise BusinessError(404, "ARTIFACT_MISSING", "资料文件未在演练材料库中找到")
        return path


def protocol_compare() -> dict[str, Any]:
    """两种保全组织在题目十日样例下的纯计算对照（不写库）；本平台实际落实封签留存。"""
    seal = PROTOCOL_META[PROTOCOL_SEAL]
    pkg = PROTOCOL_META[PROTOCOL_PACKAGE]
    return {
        "chosen_protocol": PROTOCOL_SEAL,
        "agreement": AGREEMENT_KEY,
        "note": "开发者选定并在交付页面落实 SEAL_RETAIN_V1；EVIDENCE_PACKAGE_V1 为商家同样认可的对照办法，"
                "由演练剧本 box-package-missing 用同一套领域服务真实演算缺证与商家承担风险。",
        "sample": {"unit_count": 10, "received_day": 0, "regular_ruling_day": 5,
                   "posts": "拍录岗与核验岗依次操作，每件两岗合计 5 分钟（拍录3+核验2）"},
        "seal_retain": {**seal, "occupancy_calc": "10 件 × (第5日 − 第0日) = 50 件日",
                        "work_calc": "10 件 × 5 分钟 = 50 分钟",
                        "day3_bottom": "封签留存可追加底面补核（授权开签→独立拍录→重新封签），证据可形成"},
        "evidence_package": {**pkg, "occupancy_calc": "10 件 × (第1日 − 第0日) = 10 件日",
                             "work_calc": "10 件 × 5 分钟 = 50 分钟（前置制作更多：逐件证据包+核验确认）",
                             "day3_bottom": "第0日获批项目未含底面且实物第1日已释放→底面缺证、不可追回；"
                                            "禁止拿别件底图顶替；按约定由商家承担该件争议款"},
        "shared_rule": "未核完一件不能把整批先放走；裁定范围锁定本件与争议金额；缺证风险由自行释放实物的商家承担。",
    }


def agreement_meta() -> dict[str, Any]:
    return {
        "agreement_key": AGREEMENT_KEY,
        "agreement_name": AGREEMENT_NAME,
        "chosen_protocol": PROTOCOL_SEAL,
        "protocols": PROTOCOL_META,
        "standard_plan": STANDARD_PLAN,
        "faces": FACES,
        "evidence_classes": EVIDENCE_CLASSES,
        "quality_labels": QUALITY_LABEL,
        "decision_labels": DECISION_LABEL,
        "verdict_labels": VERDICT_LABEL,
        "review_trigger_labels": REVIEW_TRIGGER_LABEL,
        "clauses": AGREEMENT_CLAUSES,
        "pii_rule": "寄件标签姓名/地址/电话仅本案顾客与履职岗位可见；财务等非必要岗位与无关用户看到脱敏或 403。",
    }
