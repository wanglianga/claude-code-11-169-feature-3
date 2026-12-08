"""SQLite 数据层：连接、事务、Schema 与演示种子数据。

所有金额均以「整数分」存储；所有库存数量按 SKU（商品+规格的精确键）记账。
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DB_PATH = Path(os.environ.get("AFTERSALES_DB", str(PROJECT_ROOT / "data" / "aftersales.db")))
DB_PATH.parent.mkdir(parents=True, exist_ok=True)

CST = timezone(timedelta(hours=8))


def now_iso() -> str:
    return datetime.now(CST).isoformat(timespec="seconds")


def iso_days_ago(days: int, hour: int = 10) -> str:
    return (datetime.now(CST) - timedelta(days=days)).replace(hour=hour, minute=0, second=0, microsecond=0).isoformat(timespec="seconds")


def hash_password(pw: str) -> str:
    return hashlib.sha256(("aftersales-demo-salt::" + pw).encode("utf-8")).hexdigest()


SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    name TEXT NOT NULL,
    role TEXT NOT NULL,
    note TEXT
);

-- SKU = 商品型号 + 规格 的精确键；同型号不同规格是不同 SKU，库存绝不混用
CREATE TABLE IF NOT EXISTS products (
    sku_key TEXT PRIMARY KEY,
    product_id TEXT NOT NULL,
    model TEXT NOT NULL,
    title TEXT NOT NULL,
    spec_name TEXT NOT NULL,
    list_price_fen INTEGER NOT NULL,
    stock_on_hand INTEGER NOT NULL DEFAULT 0,   -- 可售新件在库（含已预留部分）
    stock_reserved INTEGER NOT NULL DEFAULT 0,   -- 已形成承诺的换货替换预留（未出库）
    stock_quarantine INTEGER NOT NULL DEFAULT 0,  -- 退回合格件隔离保管桶（不可直接售）
    run_id TEXT DEFAULT 'seed'
);

CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL,
    payer_user_id TEXT NOT NULL,                  -- 原付款人快照
    payment_no TEXT,
    status TEXT NOT NULL,                         -- WAIT_STOCK|PAID|DELIVERED|CANCELLED
    total_fen INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    paid_at TEXT,
    delivered_at TEXT,                            -- 未知交付日期时为 NULL（须补证，禁止用下单日替代）
    delivery_proof TEXT,
    run_id TEXT DEFAULT 'seed'
);

CREATE TABLE IF NOT EXISTS order_lines (
    id TEXT PRIMARY KEY,
    order_id TEXT NOT NULL,
    sku_key TEXT NOT NULL,
    product_title TEXT NOT NULL,
    model TEXT NOT NULL,
    spec_name TEXT NOT NULL,
    unit_price_fen INTEGER NOT NULL,             -- 整数分实付单价快照
    qty INTEGER NOT NULL,
    delivered_qty INTEGER NOT NULL DEFAULT 0,    -- 已交付量
    run_id TEXT DEFAULT 'seed'
);

-- 同一具体件（实物单件）；售后占用以 unit 为粒度
CREATE TABLE IF NOT EXISTS order_units (
    id TEXT PRIMARY KEY,
    line_id TEXT NOT NULL,
    order_id TEXT NOT NULL,
    sku_key TEXT NOT NULL,
    unit_no TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'DELIVERED',    -- DELIVERED|IN_RMA|RETURNED_QUARANTINE|PENDING_STOCK
    current_rma_id TEXT,
    run_id TEXT DEFAULT 'seed'
);

CREATE TABLE IF NOT EXISTS rmas (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    customer_id TEXT NOT NULL,
    order_id TEXT NOT NULL,
    payer_user_id TEXT NOT NULL,
    type TEXT NOT NULL,                          -- RETURN_REFUND | EXCHANGE
    reason TEXT,
    status TEXT NOT NULL,
    cs_actor_id TEXT,
    cs_decided_at TEXT,
    cs_note TEXT,
    delivery_known INTEGER DEFAULT 1,
    proof_text TEXT,
    proof_submitted_at TEXT,
    commitment_protocol TEXT DEFAULT 'APPROVE_RESERVE_V1',
    customer_decision TEXT,                       -- WAIT_RESTOCK | SWITCH_REFUND
    decision_at TEXT,
    converted_to_refund INTEGER DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    cancelled_at TEXT,
    cancel_actor_id TEXT,
    cancel_reason TEXT,
    closed_at TEXT
);

CREATE TABLE IF NOT EXISTS rma_items (
    id TEXT PRIMARY KEY,
    rma_id TEXT NOT NULL,
    unit_id TEXT NOT NULL,
    line_id TEXT NOT NULL,
    sku_key TEXT NOT NULL,
    unit_no TEXT NOT NULL,
    unit_price_fen INTEGER NOT NULL,
    inspect_status TEXT NOT NULL DEFAULT 'PENDING', -- PENDING|PASSED|WRONG_ITEM|MISSING|DAMAGED
    inspect_note TEXT,
    discrepancy_note TEXT,
    inspect_actor_id TEXT,
    inspected_at TEXT,
    refund_eligible INTEGER NOT NULL DEFAULT 0,
    review_status TEXT NOT NULL DEFAULT 'NONE',   -- NONE|PENDING|CONFIRMED|OVERTURNED
    reviewer_id TEXT,
    reviewed_at TEXT,
    review_note TEXT,
    run_id TEXT
);

CREATE TABLE IF NOT EXISTS rma_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rma_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    actor_id TEXT,
    role TEXT,
    action TEXT NOT NULL,
    detail TEXT,
    run_id TEXT
);

CREATE TABLE IF NOT EXISTS shipments (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    kind TEXT NOT NULL,                          -- RETURN | REPLACEMENT | SALE_DELIVERY
    rma_id TEXT,
    order_id TEXT,
    carrier TEXT NOT NULL DEFAULT '本地演练承运（无真实快递）',
    tracking_no TEXT UNIQUE,
    status TEXT NOT NULL,                        -- CREATED|HANDED_OVER|ARRIVED|DELIVERED|CANCELLED
    item_ids TEXT,                               -- JSON 数组
    qty INTEGER DEFAULT 1,
    created_at TEXT NOT NULL,
    handed_at TEXT,
    arrived_at TEXT,
    delivered_at TEXT,
    actor_id TEXT,
    note TEXT
);

CREATE TABLE IF NOT EXISTS reservations (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    rma_id TEXT NOT NULL,
    rma_item_id TEXT NOT NULL,
    sku_key TEXT NOT NULL,
    qty INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL,                        -- ACTIVE|WAITING|RELEASED|CONSUMED
    created_at TEXT NOT NULL,
    activated_at TEXT,
    released_at TEXT,
    consumed_at TEXT
);

CREATE TABLE IF NOT EXISTS stock_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    sku_key TEXT NOT NULL,
    delta_on_hand INTEGER NOT NULL DEFAULT 0,
    delta_reserved INTEGER NOT NULL DEFAULT 0,
    delta_quarantine INTEGER NOT NULL DEFAULT 0,
    balance_on_hand INTEGER NOT NULL,
    balance_reserved INTEGER NOT NULL,
    balance_quarantine INTEGER NOT NULL,
    reason TEXT NOT NULL,
    ref_type TEXT,
    ref_id TEXT,
    actor_id TEXT,
    note TEXT,
    run_id TEXT
);

CREATE TABLE IF NOT EXISTS waitlist (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    sku_key TEXT NOT NULL,
    kind TEXT NOT NULL,                          -- EXCHANGE | SALE
    ref_id TEXT NOT NULL,                        -- reservation.id 或 order.id
    rma_id TEXT,
    qty INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL,                        -- WAITING|ALLOCATED|CANCELLED
    created_at TEXT NOT NULL,
    allocated_at TEXT
);

CREATE TABLE IF NOT EXISTS refunds (
    id TEXT PRIMARY KEY,                        -- 退款号（支付结果未知时按此号查询）
    run_id TEXT,
    rma_id TEXT NOT NULL,
    adjustment_id TEXT,
    payer_user_id TEXT NOT NULL,                -- 始终退给原付款人
    amount_fen INTEGER NOT NULL,
    status TEXT NOT NULL,                       -- DRAFT|PAYING|SUCCESS|UNKNOWN|FAILED|CANCELLED
    idempotency_key TEXT UNIQUE NOT NULL,
    gateway_ref TEXT,
    pay_mode TEXT,
    created_at TEXT NOT NULL,
    submitted_at TEXT,
    paid_at TEXT,
    query_count INTEGER NOT NULL DEFAULT 0,
    last_query_at TEXT,
    note TEXT
);

CREATE TABLE IF NOT EXISTS money_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    direction TEXT NOT NULL,                    -- IN | OUT
    amount_fen INTEGER NOT NULL,
    kind TEXT NOT NULL,                         -- PURCHASE|REFUND|ADJUST_REFUND
    ref_type TEXT,
    ref_id TEXT,
    payer_user_id TEXT,
    actor_id TEXT,
    note TEXT,
    idempotency_key TEXT UNIQUE,
    run_id TEXT
);

-- 本地支付演练网关的「网关侧」交易记录：模拟回执丢失但网关已实际处理
CREATE TABLE IF NOT EXISTS sim_gateway_txn (
    ref_no TEXT PRIMARY KEY,
    amount_fen INTEGER NOT NULL,
    state TEXT NOT NULL,                        -- SUCCESS|FAILED|PENDING
    mode TEXT NOT NULL,                         -- SUCCESS|LOST|FAILED
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS review_cases (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    rma_id TEXT NOT NULL,
    rma_item_id TEXT NOT NULL,
    discrepancy_type TEXT NOT NULL,
    original_actor_id TEXT NOT NULL,            -- 原经办（复核人不得为同一人）
    status TEXT NOT NULL,                       -- PENDING|REVIEWED
    decision TEXT,                             -- CONFIRM|OVERTURN
    reviewer_id TEXT,
    note TEXT,
    created_at TEXT NOT NULL,
    reviewed_at TEXT
);

-- 获准调整：真实付款/出库/库存更正只能经由审批后的调整执行，不覆写历史
CREATE TABLE IF NOT EXISTS adjustments (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    kind TEXT NOT NULL,                         -- RESHELF|INVENTORY_CORRECTION|MONEY_ADJUST|MISCOUNT_BLOCKED_DEMO
    ref_type TEXT,
    ref_id TEXT,
    payload TEXT,                               -- JSON
    status TEXT NOT NULL,                       -- PROPOSED|APPROVED|REJECTED|EXECUTED|BLOCKED
    proposer_id TEXT,
    proposed_at TEXT,
    approver_id TEXT,
    approved_at TEXT,
    execute_actor_id TEXT,
    executed_at TEXT,
    note TEXT,
    result TEXT
);

CREATE TABLE IF NOT EXISTS drill_runs (
    id TEXT PRIMARY KEY,
    scenario_key TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    ok INTEGER NOT NULL DEFAULT 0,
    trace TEXT,
    checks TEXT,
    summary TEXT
);

-- ============================================================
-- 退货争议与材料保全（虚构收纳盒 · 明示商家约定 BOX_DISPUTE_AGREEMENT_V1）
-- 本平台选定保全协议 SEAL_RETAIN_V1（原物封签留存至裁定及允许的补核结束）；
-- EVIDENCE_PACKAGE_V1（逐件证据包后释放）仅由对照剧本与纯算对照演示，不作为页面组织方式。
-- ============================================================
CREATE TABLE IF NOT EXISTS box_batches (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    protocol TEXT NOT NULL,                         -- SEAL_RETAIN_V1 | EVIDENCE_PACKAGE_V1
    agreement_version TEXT NOT NULL DEFAULT 'BOX_DISPUTE_AGREEMENT_V1',
    customer_id TEXT NOT NULL,
    order_id TEXT,
    sku_key TEXT,
    product_title TEXT,
    unit_price_fen INTEGER NOT NULL,                -- 每件原实付（争议金额锁定基数）
    unit_count INTEGER NOT NULL DEFAULT 10,
    anchor_ts TEXT NOT NULL,                        -- 第0日锚点（剧本日历）
    script_clock TEXT,                              -- UI 可推进的剧本时钟
    capture_plan TEXT NOT NULL DEFAULT '["LID_TOP","LID_EDGE","FRONT","BACK","LEFT","RIGHT"]',
    label_json TEXT,                                -- 寄件标签（姓名/电话/地址，PII，按角色脱敏）
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS box_units (
    id TEXT PRIMARY KEY,                            -- 与 order_units.id 对齐（同一实物件）
    batch_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    unit_no TEXT NOT NULL,                          -- 件号：必须打在每件资料/封签上
    location TEXT,
    custody_status TEXT NOT NULL DEFAULT 'RECEIVED', -- RECEIVED|SEALED|OPEN_AUTHORIZED|RESEALED|BROKEN|PACKAGE_READY|RELEASED
    check_complete INTEGER NOT NULL DEFAULT 0,       -- 拍录岗+核验岗两岗是否核完本件
    package_ready INTEGER NOT NULL DEFAULT 0,       -- 证据包是否确认齐全（包协议释放前置）
    received_day INTEGER NOT NULL DEFAULT 0,
    released_day INTEGER,
    release_to TEXT,
    note TEXT,
    run_id TEXT
);

CREATE TABLE IF NOT EXISTS dispute_cases (
    id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL,
    unit_id TEXT NOT NULL,
    unit_no TEXT NOT NULL,
    customer_id TEXT NOT NULL,
    original_inspector_id TEXT NOT NULL,            -- 原仓检人（逐项回应义务人；裁定员不得与其同一）
    adjudicator_id TEXT,                            -- 独立裁定员
    status TEXT NOT NULL DEFAULT 'OPEN',            -- OPEN|ADJUDICATED|SETTLED
    locked_amount_fen INTEGER NOT NULL,             -- 裁定范围锁定：本件争议金额（≤该件原实付）
    claim_summary TEXT,
    customer_reply TEXT,                            -- ACCEPT|OBJECT|ACK
    customer_reply_note TEXT,
    customer_replied_at TEXT,
    adjustment_id TEXT,                             -- 独立调整单（不触碰原支付成功记录）
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    run_id TEXT
);

-- 争点：顾客就「具体件 + 具体差异」逐条提出；第3日底面裂纹为追加争点，不扩大裁定范围
CREATE TABLE IF NOT EXISTS dispute_issues (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    raised_day INTEGER NOT NULL,
    raised_at TEXT NOT NULL,
    raised_by TEXT NOT NULL,
    face TEXT NOT NULL,                             -- LID_TOP|LID_EDGE|BOTTOM|...
    defect TEXT NOT NULL,                           -- LID_CRACK|BOTTOM_CRACK|...
    title TEXT NOT NULL,
    statement TEXT NOT NULL,                        -- 双方自述（证据分类之一，非客观证据）
    status TEXT NOT NULL DEFAULT 'RAISED',          -- RAISED|ANSWERED|RULED
    response_text TEXT,                             -- 原仓检人逐项回应
    responder_id TEXT,
    responded_at TEXT,
    challenge_text TEXT,                            -- 对证据/主张的质疑
    challenge_by TEXT,
    challenged_at TEXT,
    finding TEXT,                                   -- SUPPORTED|REFUTED|UNPROVEN|MISSING
    finding_reason TEXT,
    created_at TEXT NOT NULL,
    run_id TEXT
);

-- 材料/证据：四分类 + 拍录者/时间/件号/可见面/未知部分/哈希
CREATE TABLE IF NOT EXISTS dispute_evidence (
    id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL,
    case_id TEXT,
    unit_id TEXT NOT NULL,
    unit_no TEXT NOT NULL,
    issue_id TEXT,
    evidence_class TEXT NOT NULL,                   -- PARTY_STATEMENT|PRE_SHIPMENT|WAREHOUSE_OBSERVATION|INDEPENDENT_VERIFY
    material_kind TEXT NOT NULL,                    -- PHOTO|VIDEO_STILL|DOC|SEAL_PHOTO|REPORT
    title TEXT NOT NULL,
    capturer_id TEXT NOT NULL,                      -- 拍录者
    capturer_name TEXT,
    captured_at TEXT NOT NULL,                      -- 时间
    script_day INTEGER,
    face TEXT,                                      -- 主可见面
    visible_faces TEXT,                             -- JSON 数组：实际可见面
    unknown_parts TEXT,                             -- 未知部分/未覆盖部位
    quality TEXT NOT NULL DEFAULT 'CLEAR',          -- CLEAR|BLURRY|PARTIAL
    file_path TEXT,                                 -- 实际生成的带件标记 SVG 资料
    content_hash TEXT,                              -- sha256(文件字节)；同哈希只证明同内容
    hash_alg TEXT DEFAULT 'sha256',
    source_ref TEXT,
    status TEXT NOT NULL DEFAULT 'COLLECTED',       -- COLLECTED|CHALLENGED|APPROVED|EXCLUDED
    approved INTEGER NOT NULL DEFAULT 0,            -- 是否经裁定获准向双方出示
    challenge_note TEXT,
    challenge_by TEXT,
    challenged_at TEXT,
    cross_unit_duplicate INTEGER NOT NULL DEFAULT 0,-- 同哈希出现在不同件（同图跨件）
    created_at TEXT NOT NULL,
    run_id TEXT
);

CREATE TABLE IF NOT EXISTS dispute_seals (
    id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL,
    unit_id TEXT NOT NULL,
    unit_no TEXT NOT NULL,
    seal_no TEXT UNIQUE NOT NULL,
    seal_hash TEXT NOT NULL,
    artifact_path TEXT,
    applied_by TEXT NOT NULL,
    applied_at TEXT NOT NULL,
    script_day INTEGER,
    location TEXT,
    status TEXT NOT NULL DEFAULT 'INTACT',           -- INTACT|OPEN_AUTHORIZED|BROKEN|RESEALED|RELEASED
    open_authorized_by TEXT, open_reason TEXT, open_at TEXT,
    break_at TEXT, break_actor_id TEXT, break_detail TEXT,
    reseal_no TEXT, reseal_hash TEXT, reseal_path TEXT, reseal_at TEXT, reseal_by TEXT,
    created_at TEXT NOT NULL,
    run_id TEXT
);

-- 保全流转动作（拍录/核验/封签/授权开签/补核/擅拆/转出），用于真实计算占用与工时
CREATE TABLE IF NOT EXISTS dispute_custody_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT NOT NULL,
    unit_id TEXT,
    unit_no TEXT,
    ts TEXT NOT NULL,
    script_day INTEGER,
    actor_id TEXT,
    actor_role TEXT,
    action TEXT NOT NULL,
    post TEXT,                                      -- CAPTURE_POST|VERIFY_POST|ADJUDICATOR|...
    work_minutes INTEGER NOT NULL DEFAULT 0,
    from_location TEXT,
    to_location TEXT,
    note TEXT,
    detail TEXT,
    run_id TEXT
);

-- 争议案件过程事件（主张/回应/质疑/补核/裁定/复核/答复/调整）
CREATE TABLE IF NOT EXISTS dispute_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id TEXT,
    batch_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    script_day INTEGER,
    actor_id TEXT,
    actor_role TEXT,
    action TEXT NOT NULL,
    detail TEXT,
    run_id TEXT
);

-- 复核单：原裁定员回避 / 物封签损坏 / 材料归错件；复核说明影响，不删除原裁定观点
CREATE TABLE IF NOT EXISTS dispute_reviews (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    batch_id TEXT NOT NULL,
    trigger TEXT NOT NULL,                          -- ADJUDICATOR_RECUSAL|SEAL_DAMAGE|MATERIAL_MISASSIGN
    title TEXT NOT NULL,
    reason TEXT NOT NULL,
    opened_by TEXT NOT NULL,
    opened_at TEXT NOT NULL,
    script_day INTEGER,
    status TEXT NOT NULL DEFAULT 'OPEN',           -- OPEN|RESOLVED
    reviewer_id TEXT,
    resolved_at TEXT,
    impact TEXT,
    resolution_note TEXT,
    original_ruling_id TEXT,
    new_ruling_id TEXT,
    created_at TEXT NOT NULL,
    run_id TEXT
);

-- 裁定版本（append-only；复核后新增版本，旧版本保留可复核）
CREATE TABLE IF NOT EXISTS dispute_rulings (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    adjudicator_id TEXT NOT NULL,
    adjudicator_name TEXT,
    ts TEXT NOT NULL,
    script_day INTEGER,
    decision TEXT NOT NULL,                         -- MERCHANT_LIABLE|CUSTOMER_RESPONSIBLE|PARTIAL|MISSING_EVIDENCE_MERCHANT_BEAR
    award_fen INTEGER NOT NULL DEFAULT 0,
    scope_unit_no TEXT NOT NULL,                    -- 裁定范围锁定本次件
    scope_amount_fen INTEGER NOT NULL,             -- 裁定范围锁定争议金额
    findings_json TEXT NOT NULL,                   -- 逐争点事实认定与证据依据
    evidence_scope_ids TEXT NOT NULL,               -- 获准证据清单（双方可见）
    excluded_evidence_ids TEXT,
    missing_evidence_json TEXT,                    -- 缺证清单（含承担方）
    late_handling TEXT,                             -- 裁定时新凭证的处理说明
    reason TEXT NOT NULL,                          -- 有理由决定
    adjustment_proposal_json TEXT,
    supersedes_id TEXT,
    created_at TEXT NOT NULL,
    run_id TEXT
);

CREATE INDEX IF NOT EXISTS idx_de_case ON dispute_events(case_id);
CREATE INDEX IF NOT EXISTS idx_dev_case ON dispute_evidence(case_id);
CREATE INDEX IF NOT EXISTS idx_dev_unit ON dispute_evidence(unit_id);
CREATE INDEX IF NOT EXISTS idx_dcust_batch ON dispute_custody_events(batch_id);
CREATE INDEX IF NOT EXISTS idx_drul_case ON dispute_rulings(case_id);
CREATE INDEX IF NOT EXISTS idx_drev_batch ON dispute_reviews(batch_id);

CREATE INDEX IF NOT EXISTS idx_rma_items_rma ON rma_items(rma_id);
CREATE INDEX IF NOT EXISTS idx_rma_items_unit ON rma_items(unit_id);
CREATE INDEX IF NOT EXISTS idx_events_rma ON rma_events(rma_id);
CREATE INDEX IF NOT EXISTS idx_ledger_sku ON stock_ledger(sku_key);
CREATE INDEX IF NOT EXISTS idx_waitlist_sku ON waitlist(sku_key, status);
CREATE INDEX IF NOT EXISTS idx_reservations_rma ON reservations(rma_id);
CREATE INDEX IF NOT EXISTS idx_refunds_rma ON refunds(rma_id);
"""


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), timeout=20, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=20000")
    return conn


@contextmanager
def txn(conn: sqlite3.Connection | None = None) -> Iterator[sqlite3.Connection]:
    own = conn is None
    c = conn or connect()
    try:
        c.execute("BEGIN IMMEDIATE")
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        if own:
            c.close()


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c = connect()
    try:
        c.executescript(SCHEMA)
        c.commit()
        if c.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"] == 0:
            seed(c)
            c.commit()
    finally:
        c.close()


def reset_database() -> None:
    """删除全部表并重新播种（管理员重置演练环境）。"""
    c = connect()
    try:
        c.execute("PRAGMA journal_mode=DELETE")
        tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
        for t in tables:
            if t == "sqlite_sequence":
                continue
            c.execute(f"DROP TABLE IF EXISTS {t}")
        c.commit()
        c.executescript(SCHEMA)
        seed(c)
        c.commit()
    finally:
        c.close()


def seed(c: sqlite3.Connection) -> None:
    """主演示数据集：账号、规格 SKU、已交付订单与具体件。"""
    ts = now_iso()
    pw = hash_password("demo123")
    users = [
        ("u_lin", "lin", pw, "林晓", "customer", "主顾客 / 原付款人"),
        ("u_he", "he", pw, "何雨", "customer", "第二位顾客"),
        ("u_chen", "cs01", pw, "陈静", "cs", "客服：核资格与约定"),
        ("u_wang", "wh01", pw, "王仓", "warehouse", "仓管：逐件验收（原经办）"),
        ("u_li", "wh02", pw, "李复核", "warehouse", "仓检争议复核（非原经办）"),
        ("u_qian", "fin01", pw, "钱进", "finance", "财务：退款"),
        ("u_zhao", "dp01", pw, "赵发", "dispatch", "补发岗：真实发货"),
        ("u_jd1", "jd01", pw, "周正", "adjudicator", "独立裁定员（退货争议，与原经办无关）"),
        ("u_jd2", "jd02", pw, "吴衡", "adjudicator", "备用独立裁定员（回避改派）"),
        ("u_cap", "cap01", pw, "赵拍", "capture", "拍录岗：各面资料拍录（件号/可见面）"),
        ("u_ver", "ver01", pw, "孙验", "verifier", "核验岗：哈希/件号/可见面独立核验与补核"),
        ("u_admin", "admin", pw, "管理员", "admin", "演练管理 / 重置"),
    ]
    c.executemany("INSERT INTO users(id,username,password_hash,name,role,note) VALUES(?,?,?,?,?,?)", users)

    skus = [
        ("P-EP-X1-BLK", "P-EP-X1", "SoundPro X1", "SoundPro X1 真无线耳机", "曜石黑 · 标准版", 39900, 6),
        ("P-EP-X1-WHT", "P-EP-X1", "SoundPro X1", "SoundPro X1 真无线耳机", "珍珠白 · 标准版", 39900, 4),
        ("P-KB-K87-BLU", "P-KB-K87", "K87", "键界 K87 机械键盘", "87键 · 青轴 · 蓝光", 25900, 8),
        ("P-KB-K87-RED", "P-KB-K87", "K87", "键界 K87 机械键盘", "87键 · 红轴 · 白光", 25900, 5),
        ("P-MC-M2-BLK", "P-MC-M2", "M2", "微动 M2 无线鼠标", "石墨黑 · 2.4G", 12900, 10),
    ]
    for sku, pid, model, title, spec, price, stock in skus:
        c.execute(
            "INSERT INTO products(sku_key,product_id,model,title,spec_name,list_price_fen,stock_on_hand,stock_reserved,stock_quarantine,run_id)"
            " VALUES(?,?,?,?,?,?,?,0,0,'seed')",
            (sku, pid, model, title, spec, price, stock),
        )
        c.execute(
            "INSERT INTO stock_ledger(ts,sku_key,delta_on_hand,delta_reserved,delta_quarantine,"
            "balance_on_hand,balance_reserved,balance_quarantine,reason,ref_type,ref_id,actor_id,note,run_id)"
            " VALUES(?,?,?,0,0,?,?,0,'OPENING_BALANCE','seed',?,'system','期初可售库存','seed')",
            (ts, sku, stock, stock, stock, "seed:" + sku),
        )

    def order(oid, uid, payment_no, created, paid, delivered, proof, lines):
        total = sum(price * qty for _, _, price, qty, _ in lines)
        c.execute(
            "INSERT INTO orders(id,customer_id,payer_user_id,payment_no,status,total_fen,created_at,paid_at,delivered_at,delivery_proof,run_id)"
            " VALUES(?,?,?,?, 'DELIVERED',?,?,?,?,?,'seed')",
            (oid, uid, uid, payment_no, total, created, paid, delivered, proof),
        )
        c.execute(
            "INSERT INTO money_ledger(ts,direction,amount_fen,kind,ref_type,ref_id,payer_user_id,actor_id,note,idempotency_key,run_id)"
            " VALUES(?, 'IN', ?, 'PURCHASE','order',?,?,'system','订单实付（本地演练支付）',?,'seed')",
            (paid or created, total, oid, uid, "money:seed:" + oid),
        )
        for line_id, sku, price, qty, unit_prefix in lines:
            p = c.execute("SELECT title,model,spec_name FROM products WHERE sku_key=?", (sku,)).fetchone()
            c.execute(
                "INSERT INTO order_lines(id,order_id,sku_key,product_title,model,spec_name,unit_price_fen,qty,delivered_qty,run_id)"
                " VALUES(?,?,?,?,?,?,?,?,?,'seed')",
                (line_id, oid, sku, p["title"], p["model"], p["spec_name"], price, qty, qty),
            )
            for i in range(1, qty + 1):
                uid_unit = f"U-{line_id}-{i}"
                c.execute(
                    "INSERT INTO order_units(id,line_id,order_id,sku_key,unit_no,status,current_rma_id,run_id)"
                    " VALUES(?,?,?,?,?, 'DELIVERED',NULL,'seed')",
                    (uid_unit, line_id, oid, sku, f"{unit_prefix}-{i:04d}"),
                )

    order(
        "O-SEED-001", "u_lin", "PAY-SEED-001", iso_days_ago(14, 9), iso_days_ago(14, 9), iso_days_ago(12, 15), None,
        [("L-SEED-001", "P-EP-X1-BLK", 39900, 2, "EPX1BK")],
    )
    order(
        "O-SEED-002", "u_lin", "PAY-SEED-002", iso_days_ago(27, 9), iso_days_ago(27, 9), iso_days_ago(25, 11), None,
        [("L-SEED-002", "P-KB-K87-BLU", 25900, 1, "K87BLU")],
    )
    order(
        "O-SEED-003", "u_lin", "PAY-SEED-003", iso_days_ago(47, 9), iso_days_ago(47, 9), iso_days_ago(45, 10), None,
        [("L-SEED-003", "P-KB-K87-RED", 25900, 2, "K87RED")],
    )
    # 未知交付日期：delivered_at 为空，且尚无补证 —— 申请时必须补证
    order(
        "O-SEED-004", "u_lin", "PAY-SEED-004", iso_days_ago(20, 9), iso_days_ago(20, 9), None, None,
        [("L-SEED-004", "P-EP-X1-WHT", 39900, 1, "EPX1WHT")],
    )
    order(
        "O-SEED-005", "u_he", "PAY-SEED-005", iso_days_ago(8, 9), iso_days_ago(8, 9), iso_days_ago(5, 16), None,
        [("L-SEED-005", "P-MC-M2-BLK", 12900, 1, "M2BLK")],
    )


def row_to_dict(r: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(r) if r is not None else None


def rows_to_dicts(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(r) for r in rows]
