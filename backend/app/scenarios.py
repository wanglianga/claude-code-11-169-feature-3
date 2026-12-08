"""本地演练剧本：每个场景都调用与 HTTP 端点相同的领域服务，按实际动作演算，
不预置任何完成日期/结果数据集。剧本时间通过 ts 注入（脚本日历），并发场景用真实线程竞争。
"""
from __future__ import annotations

import json
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from . import db, domain, disputes
from .auth import Actor
from .domain import BusinessError

# 剧本固定日历锚点见 domain.scn_ts（2026-12-01 起）

SCENARIO_KEYS = [
    "canonical-five-days",
    "short-pack",
    "wrong-extra",
    "duplicate-unit",
    "cancel-race",
    "last-unit-race",
    "payment-lost",
    "miscount-stock",
    "post-exchange-adjust",
    "stockout-choice",
    "box-dispute-seal",
    "box-package-missing",
]


class Script:
    def __init__(self, key: str, title: str, desc: str):
        self.key = key
        self.title = title
        self.desc = desc
        self.trace: list[dict[str, Any]] = []
        self.checks: list[dict[str, Any]] = []

    def log(self, ts: str, action: str, detail: Any = None, ok: bool = True) -> None:
        self.trace.append({"seq": len(self.trace) + 1, "ts": ts, "action": action,
                           "detail": detail if detail is not None else {}, "ok": ok})

    def check(self, name: str, ok: bool, detail: Any = None) -> None:
        self.checks.append({"name": name, "ok": bool(ok), "detail": detail if detail is not None else {}})

    def result(self, final: dict[str, Any], ok: bool | None = None) -> dict[str, Any]:
        all_ok = all(c["ok"] for c in self.checks) if self.checks else True
        return {"key": self.key, "title": self.title, "description": self.desc,
                "protocol": "APPROVE_RESERVE_V1", "trace": self.trace, "checks": self.checks,
                "final": final, "ok": all_ok if ok is None else (all_ok and ok)}


def purge_tag(tag: str) -> None:
    """重跑同一剧本前清理该 tag 的全部演算数据（确定性 ID + run_id 标记）。"""
    with db.txn() as conn:
        for table in ["rma_events", "rma_items", "review_cases", "shipments", "reservations",
                      "refunds", "money_ledger", "waitlist", "adjustments", "stock_ledger",
                      "order_units", "order_lines", "orders", "rmas", "products",
                      # 退货争议与材料保全新子系统
                      "dispute_rulings", "dispute_reviews", "dispute_events", "dispute_custody_events",
                      "dispute_seals", "dispute_evidence", "dispute_issues", "dispute_cases",
                      "box_units", "box_batches"]:
            col = "run_id"
            try:
                conn.execute(f"DELETE FROM {table} WHERE {col}=?", (tag,))
            except Exception:
                pass
        conn.execute("DELETE FROM drill_runs WHERE scenario_key=?", (tag,))


def ensure_users(ids: list[tuple[str, str, str]]) -> None:
    pw = db.hash_password("demo123")
    with db.txn() as conn:
        for uid, username, name in ids:
            conn.execute(
                "INSERT OR IGNORE INTO users(id,username,password_hash,name,role,note) VALUES(?,?,?,?, 'customer','剧本演员')",
                (uid, username, pw, name),
            )


def make_sku(tag: str, sku: str, title: str, spec: str, price_fen: int, stock: int,
             model: str = "演练型号") -> None:
    ts = domain.scn_ts(0, 8)
    with db.txn() as conn:
        conn.execute(
            "INSERT INTO products(sku_key,product_id,model,title,spec_name,list_price_fen,stock_on_hand,stock_reserved,stock_quarantine,run_id)"
            " VALUES(?,?,?,?,?,?,?,0,0,?)",
            (sku, "P-" + sku, model, title, spec, price_fen, stock, tag),
        )
        conn.execute(
            "INSERT INTO stock_ledger(ts,sku_key,delta_on_hand,delta_reserved,delta_quarantine,"
            "balance_on_hand,balance_reserved,balance_quarantine,reason,ref_type,ref_id,actor_id,note,run_id)"
            " VALUES(?,?,?,0,0,?,?,0,'OPENING_BALANCE','scenario',?,'drill','剧本初始可售库存',?)",
            (ts, sku, stock, stock, stock, tag + "-opening", tag),
        )


def make_delivered_order(tag: str, oid: str, customer: str, sku: str, unit_id: str, unit_no: str,
                         price_fen: int, delivered_ts: str, qty: int = 1,
                         units: list[tuple[str, str]] | None = None) -> str:
    created = domain.parse_ts(delivered_ts) - __import__("datetime").timedelta(days=2)
    created_s = created.isoformat(timespec="seconds")
    line_id = "L-" + oid
    if units is None:
        units = [(unit_id, unit_no)] if qty == 1 else [(f"{unit_id}-{i}", f"{unit_no}-{i}") for i in range(1, qty + 1)]
    with db.txn() as conn:
        conn.execute(
            "INSERT INTO orders(id,customer_id,payer_user_id,payment_no,status,total_fen,created_at,paid_at,delivered_at,delivery_proof,run_id)"
            " VALUES(?,?,?,?, 'DELIVERED',?,?,?,?,NULL,?)",
            (oid, customer, customer, "PAY-" + oid, price_fen * qty, created_s, created_s, delivered_ts, tag),
        )
        conn.execute(
            "INSERT INTO money_ledger(ts,direction,amount_fen,kind,ref_type,ref_id,payer_user_id,actor_id,note,idempotency_key,run_id)"
            " VALUES(?,'IN',?,'PURCHASE','order',?,?,?,'剧本订单实付（演练）',?,?)",
            (created_s, price_fen * qty, oid, customer, customer, f"MONEY:PURCHASE:{oid}", tag),
        )
        p = conn.execute("SELECT title,model,spec_name FROM products WHERE sku_key=?", (sku,)).fetchone()
        conn.execute(
            "INSERT INTO order_lines(id,order_id,sku_key,product_title,model,spec_name,unit_price_fen,qty,delivered_qty,run_id)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (line_id, oid, sku, p["title"], p["model"], p["spec_name"], price_fen, qty, qty, tag),
        )
        for uid, uno in units:
            conn.execute(
                "INSERT INTO order_units(id,line_id,order_id,sku_key,unit_no,status,current_rma_id,run_id)"
                " VALUES(?,?,?,?,?, 'DELIVERED',NULL,?)",
                (uid, line_id, oid, sku, uno, tag),
            )
    return line_id


def sku_balance(sku: str) -> dict[str, int]:
    with db.txn() as conn:
        p = conn.execute("SELECT stock_on_hand oh, stock_reserved rs, stock_quarantine q FROM products WHERE sku_key=?", (sku,)).fetchone()
        return {"on_hand": p["oh"], "reserved": p["rs"], "quarantine": p["q"], "available": p["oh"] - p["rs"]}


# ================================================================ 1. 经典五日样例（协议一）

def scenario_canonical() -> dict[str, Any]:
    tag = "canonical-five-days"
    purge_tag(tag)
    s = Script(tag, "经典五日样例：批准即预留协议",
               "同款可售2件；A/B 第0日获准换货（立即各预留1件）；B 未寄且第2日撤销（仅释放自己的预留）；"
               "C/D 第1日各买1件进入等待；C 在第2日 B 释放后取得一件；A 第3日退物合格并实际补发；D 等第5日补货。")
    SKU = "SCN-CANON-SKU"
    ensure_users([("scn_a", "actor_a", "顾客A"), ("scn_b", "actor_b", "顾客B"),
                  ("scn_c", "actor_c", "顾客C"), ("scn_d", "actor_d", "顾客D")])
    make_sku(tag, SKU, "经典样例同款商品", "标准款 · 黑色", 5000, 2, model="CanonModel")
    t0 = domain.scn_ts(0, 10)
    make_delivered_order(tag, "O-CANON-A", "scn_a", SKU, "U-CANON-A", "CANON-A-0001", 5000, domain.scn_ts(-10, 15))
    make_delivered_order(tag, "O-CANON-B", "scn_b", SKU, "U-CANON-B", "CANON-B-0001", 5000, domain.scn_ts(-9, 15))

    s.log(domain.scn_ts(0, 9), "初始库存", {"sku": SKU, "可售": 2, "在库": 2, "预留": 0})

    a = domain.apply_rma("scn_a", "O-CANON-A", ["U-CANON-A"], "EXCHANGE", "A 申请同款换货",
                        ts=domain.scn_ts(0, 9, 30), run_id=tag, rma_id="RMA-CANON-A")
    s.log(domain.scn_ts(0, 9, 30), "A 提交换货申请", {"rma": "RMA-CANON-A", "unit": "U-CANON-A"})
    b = domain.apply_rma("scn_b", "O-CANON-B", ["U-CANON-B"], "EXCHANGE", "B 申请同款换货",
                        ts=domain.scn_ts(0, 9, 40), run_id=tag, rma_id="RMA-CANON-B")
    s.log(domain.scn_ts(0, 9, 40), "B 提交换货申请", {"rma": "RMA-CANON-B", "unit": "U-CANON-B"})

    domain.cs_decide("RMA-CANON-A", "APPROVE", "u_chen", "资格与规格核对通过，批准并立即预留替换件", t0)
    s.log(t0, "客服批准 A → 同事务预留 RSV-A", sku_balance(SKU))
    domain.cs_decide("RMA-CANON-B", "APPROVE", "u_chen", "资格与规格核对通过，批准并立即预留替换件", domain.scn_ts(0, 10, 5))
    s.log(domain.scn_ts(0, 10, 5), "客服批准 B → 同事务预留 RSV-B（两件替换库存已被 A/B 占满）", sku_balance(SKU))
    bal = sku_balance(SKU)
    s.check("第0日 A/B 各占1件预留，可售为0", bal == {"on_hand": 2, "reserved": 2, "quarantine": 0, "available": 0}, bal)

    c = domain.create_purchase("scn_c", SKU, 1, ts=domain.scn_ts(1, 9), run_id=tag, order_id="O-CANON-C")
    d = domain.create_purchase("scn_d", SKU, 1, ts=domain.scn_ts(1, 9, 5), run_id=tag, order_id="O-CANON-D")
    s.log(domain.scn_ts(1, 9), "C 第1日依序购买1件 → 无现货，进入销售等待队列", c)
    s.log(domain.scn_ts(1, 9, 5), "D 第1日依序购买1件 → 无现货，进入销售等待队列", d)
    s.check("C/D 第1日均无现货可即时成交", c["allocated"] is False and d["allocated"] is False, {"C": c, "D": d})

    domain.register_return_handover("RMA-CANON-A", "RT-CANON-A", "scn_a", domain.scn_ts(0, 16))
    s.log(domain.scn_ts(0, 16), "A 将原物交本地承运（交寄记录）", {"tracking": "RT-CANON-A"})

    canc = domain.cancel_rma("RMA-CANON-B", "scn_b", "B 未寄回，改变主意撤销", domain.scn_ts(2, 11), actor_role="customer")
    s.log(domain.scn_ts(2, 11), "B 第2日撤销 → 仅释放 B 自己的预留；队列 FIFO 分配给 C",
          {"cancel_status": canc["status"], "allocations": canc.get("cancel_allocations"), "balance": sku_balance(SKU)})
    s.check("B 撤销后 RMA 为 CANCELLED", canc["status"] == "CANCELLED", {"status": canc["status"]})
    s.check("释放的1件按队列分给 C（C 第2日取得）",
            any(a.get("ref_id") == "O-CANON-C" for a in canc.get("cancel_allocations", [])),
            canc.get("cancel_allocations"))
    c_order = next(o for o in domain.list_orders() if o["id"] == "O-CANON-C")
    s.check("C 订单第2日已交付", c_order["status"] == "DELIVERED" and c_order["delivered_at"] == domain.scn_ts(2, 11),
            {"status": c_order["status"], "delivered_at": c_order["delivered_at"]})
    s.check("B 撤销后库存 = 在库1 / 预留1(A) / 可售0",
            sku_balance(SKU) == {"on_hand": 1, "reserved": 1, "quarantine": 0, "available": 0}, sku_balance(SKU))

    shp_a = domain.arrive_return_shipment(_shipment_id("RMA-CANON-A", "RT-CANON-A"),
                                          "u_wang", domain.scn_ts(3, 9, 30))
    s.log(domain.scn_ts(3, 9, 30), "A 退件包裹到场（仅记录到场，非验收）", {"shipment": shp_a["id"]})
    ra = domain.rma_detail("RMA-CANON-A")
    item_a = ra["items"][0]["id"]
    insp = domain.submit_inspection("RMA-CANON-A", [{"item_id": item_a, "result": "PASS", "note": "逐件验收合格，规格一致"}],
                                    "u_wang", domain.scn_ts(3, 10))
    s.log(domain.scn_ts(3, 10), "A 退物逐件验收合格 → 原物入隔离桶；A 进入待补发",
          {"status": insp["status"], "balance": sku_balance(SKU)})
    s.check("A 验收合格后状态 REPLACEMENT_READY（预留早已在第0日形成）", insp["status"] == "REPLACEMENT_READY", {"status": insp["status"]})
    s.check("A 退回原物入隔离桶且不计可售", sku_balance(SKU)["quarantine"] == 1, sku_balance(SKU))

    out_a = domain.ship_replacement("RMA-CANON-A", "u_zhao", ts=domain.scn_ts(3, 11), tracking_no="SF-CANON-A-OUT")
    s.log(domain.scn_ts(3, 11), "补发岗办理 A 的真实补发出库（扣在库+扣预留，预留转 CONSUMED）",
          {"tracking": out_a["tracking_no"], "balance": sku_balance(SKU)})
    domain.deliver_shipment(out_a["id"], "carrier-sim", domain.scn_ts(3, 16))
    ra = domain.rma_detail("RMA-CANON-A")
    s.log(domain.scn_ts(3, 16), "A 替换件承运妥投 → A 售后单 COMPLETED", {"status": ra["status"]})
    s.check("A 第3日实际补发并完成", ra["status"] == "COMPLETED" and any(sh["tracking_no"] == "SF-CANON-A-OUT" and sh["status"] == "DELIVERED" for sh in ra["shipments"]),
            {"status": ra["status"], "shipments": [(sh["tracking_no"], sh["kind"], sh["status"]) for sh in ra["shipments"]]})
    rsv_a = [r for r in ra["reservations"]][0]
    s.check("A 的预留已 CONSUMED（发出后不会又释放回可售）", rsv_a["status"] == "CONSUMED", rsv_a)

    rs = domain.restock(SKU, 2, actor_id="u_admin", ts=domain.scn_ts(5, 9), note="第5日补货2件到仓", run_id=tag)
    s.log(domain.scn_ts(5, 9), "第5日补货2件到仓 → FIFO 分配等待队列中的 D",
          {"balance": rs["balances"], "allocations": rs["allocations"]})
    d_order = next(o for o in domain.list_orders() if o["id"] == "O-CANON-D")
    s.check("D 第5日补货后取得1件并交付", d_order["status"] == "DELIVERED" and d_order["delivered_at"] == domain.scn_ts(5, 9),
            {"status": d_order["status"], "delivered_at": d_order["delivered_at"]})

    final_bal = sku_balance(SKU)
    s.check("最终账目：可售在库1（2-C售1-A出库1+补货2-D售1）、预留0、隔离1（A原物）",
            final_bal == {"on_hand": 1, "reserved": 0, "quarantine": 1, "available": 1}, final_bal)
    rb = domain.reconcile()
    s.check("全局对账通过", rb["ok"], {"failed": [c for c in rb["checks"] if not c["ok"]]})
    final = {"inventory": final_bal,
             "rma_A": domain.rma_detail("RMA-CANON-A")["status"],
             "rma_B": domain.rma_detail("RMA-CANON-B")["status"],
             "order_C": c_order["status"], "order_D": d_order["status"]}
    return s.result(final)


def _shipment_id(rma_id: str, tracking: str) -> str:
    d = domain.rma_detail(rma_id)
    for sh in d["shipments"]:
        if sh["tracking_no"] == tracking:
            return sh["id"]
    raise RuntimeError(f"shipment {tracking} not found for {rma_id}")


# ================================================================ 2. 拆包少件（两件各50，只退合格1件→50）

def scenario_short_pack() -> dict[str, Any]:
    tag = "short-pack"
    purge_tag(tag)
    s = Script(tag, "拆包少件：两件实付各50，合格退1件只退50",
               "顾客退回2件同款（各实付5000分），仓管拆包逐件验收：1件合格、1件少件未见；"
               "少件差异由非原经办复核确认；退款严格按合格1件的原实付5000分付给原付款人。")
    SKU = "SCN-SHORT-SKU"
    ensure_users([("scn_short", "actor_short", "顾客·少件")])
    make_sku(tag, SKU, "短袖T恤（演练）", "M码 · 白色", 5000, 5, model="TeeDemo")
    make_delivered_order(tag, "O-SHORT-1", "scn_short", SKU, "U-SHORT-1", "SHORT-0001", 5000,
                         domain.scn_ts(-4, 12), qty=2,
                         units=[("U-SHORT-1", "SHORT-0001"), ("U-SHORT-2", "SHORT-0002")])

    rma = domain.apply_rma("scn_short", "O-SHORT-1", ["U-SHORT-1", "U-SHORT-2"], "RETURN_REFUND",
                           "拆包后申请退两件", ts=domain.scn_ts(0, 10), run_id=tag, rma_id="RMA-SHORT-1")
    s.log(domain.scn_ts(0, 10), "顾客对2个具体件提交退货退款", {"rma": "RMA-SHORT-1"})
    domain.cs_decide("RMA-SHORT-1", "APPROVE", "u_chen", "资格通过", domain.scn_ts(0, 11))
    domain.register_return_handover("RMA-SHORT-1", "RT-SHORT-1", "scn_short", domain.scn_ts(1, 10))
    shp = _shipment_id("RMA-SHORT-1", "RT-SHORT-1")
    domain.arrive_return_shipment(shp, "u_wang", domain.scn_ts(2, 10))
    s.log(domain.scn_ts(2, 10), "包裹到场，仓管准备拆包逐件清点")

    items = {i["unit_no"]: i["id"] for i in rma["items"]}
    insp = domain.submit_inspection(
        "RMA-SHORT-1",
        [{"item_id": items["SHORT-0001"], "result": "PASS", "note": "件1齐全且合格"},
         {"item_id": items["SHORT-0002"], "result": "MISSING", "note": "拆包清点：包裹内仅1件，第二件未见（少件）"}],
        "u_wang", domain.scn_ts(3, 14))
    s.log(domain.scn_ts(3, 14), "逐件验收：SHORT-0001 合格；SHORT-0002 少件，生成争议复核单",
          {"status": insp["status"], "reviews": [(r["id"], r["discrepancy_type"], r["status"]) for r in insp["reviews"]]})
    case_missing = next(r["id"] for r in insp["reviews"] if r["discrepancy_type"] == "MISSING")

    blocked = None
    try:
        domain.review_dispute(case_missing, "CONFIRM", "u_wang", "原经办试图自审", domain.scn_ts(3, 15))
    except domain.BusinessError as e:
        blocked = {"code": e.code, "message": e.message}
    s.check("原经办 u_wang 不能复核自己的验收差异（403）", blocked is not None and blocked["code"] == "REVIEWER_CONFLICT", blocked)

    domain.review_dispute(case_missing, "CONFIRM", "u_li", "复核称重与拆包录像：确认少寄1件，该件不予退款", domain.scn_ts(4, 9))
    rma = domain.rma_detail("RMA-SHORT-1")
    s.log(domain.scn_ts(4, 9), "非原经办 u_li 复核确认少件", {"status": rma["status"]})
    rf = rma["refunds"][0]
    s.check("退款单金额仅5000分（合格1件×50），不是整单10000", rf["amount_fen"] == 5000, rf)

    paid = domain.submit_refund(rf["id"], "u_qian", "SUCCESS", domain.scn_ts(4, 10))
    s.log(domain.scn_ts(4, 10), "财务按原退款号发起退款并成功", {"refund": paid["refund"]["id"], "amount": paid["refund"]["amount_fen"]})
    rma = domain.rma_detail("RMA-SHORT-1")
    money = _money_for_refund(rf["id"])
    s.check("退款状态 SUCCESS 且钱账唯一一笔5000，付给原付款人 scn_short",
            paid["refund"]["status"] == "SUCCESS" and money == [{"amount": 5000, "payer": "scn_short"}], money)
    s.check("售后单办结 COMPLETED", rma["status"] == "COMPLETED", {"status": rma["status"]})
    bal = sku_balance(SKU)
    s.check("仅合格1件进入隔离桶（少件无实物入账）", bal["quarantine"] == 1, bal)
    rb = domain.reconcile()
    s.check("全局对账通过", rb["ok"], [c for c in rb["checks"] if not c["ok"]])
    return s.result({"refund_amount_fen": 5000, "refund_id": rf["id"], "inventory": bal, "rma_status": rma["status"]})


def _money_for_refund(refund_id: str) -> list[dict[str, Any]]:
    with db.txn() as conn:
        rows = conn.execute("SELECT amount_fen, payer_user_id FROM money_ledger WHERE idempotency_key=?",
                            (f"MONEY:REFUND:{refund_id}",)).fetchall()
        return [{"amount": r["amount_fen"], "payer": r["payer_user_id"]} for r in rows]


# ================================================================ 3. 错物 + 多塞一件

def scenario_wrong_extra() -> dict[str, Any]:
    tag = "wrong-extra"
    purge_tag(tag)
    s = Script(tag, "错物与多塞一件：独立核查，不按整单退款",
               "退回2件：1件实为不同型号（错物，不混入本规格库存）；另1件合格但包裹多塞1件无主物（登记保管、不入库不退款）。")
    SKU = "SCN-WRONG-SKU"
    ensure_users([("scn_wrong", "actor_wrong", "顾客·错物")])
    make_sku(tag, SKU, "键界 K87 机械键盘", "87键 · 青轴 · 蓝光", 25900, 3, model="K87")
    make_delivered_order(tag, "O-WRONG-1", "scn_wrong", SKU, "U-W1", "K87-BLU-0001", 25900, domain.scn_ts(-6, 11), qty=2,
                         units=[("U-W1", "K87-BLU-0001"), ("U-W2", "K87-BLU-0002")])
    rma = domain.apply_rma("scn_wrong", "O-WRONG-1", ["U-W1", "U-W2"], "RETURN_REFUND", "退回两把键盘",
                           ts=domain.scn_ts(0, 10), run_id=tag, rma_id="RMA-WRONG-1")
    domain.cs_decide("RMA-WRONG-1", "APPROVE", "u_chen", "通过", domain.scn_ts(0, 11))
    domain.register_return_handover("RMA-WRONG-1", "RT-WRONG-1", "scn_wrong", domain.scn_ts(1, 10))
    domain.arrive_return_shipment(_shipment_id("RMA-WRONG-1", "RT-WRONG-1"), "u_wang", domain.scn_ts(2, 10))
    items = {i["unit_no"]: i["id"] for i in rma["items"]}
    insp = domain.submit_inspection(
        "RMA-WRONG-1",
        [{"item_id": items["K87-BLU-0001"], "result": "WRONG_ITEM",
          "note": "拆包发现该件实为 M2 无线鼠标（石墨黑），与申请规格 K87青轴 完全不符，不得按同型号名混用"},
         {"item_id": items["K87-BLU-0002"], "result": "PASS",
          "note": "本规格键盘合格；包裹内另多出1件无主鼠标（多塞一件），已登记差异保管，不入库存、不退款"}],
        "u_wang", domain.scn_ts(3, 15))
    case_wrong = next(r["id"] for r in insp["reviews"] if r["discrepancy_type"] == "WRONG_ITEM")
    domain.review_dispute(case_wrong, "CONFIRM", "u_li", "复核确认错物：错物单独保管并联系顾客取回，不计入 K87 任何库存桶", domain.scn_ts(4, 10))
    rma = domain.rma_detail("RMA-WRONG-1")
    rf = rma["refunds"][0]
    domain.submit_refund(rf["id"], "u_qian", "SUCCESS", domain.scn_ts(4, 11))
    s.log(domain.scn_ts(4, 11), "仅对合格的 K87-BLU-0002 退款 25900；错物与多塞物均未入可售/隔离账",
          {"refund": rf["amount_fen"], "inventory": sku_balance(SKU)})
    s.check("退款仅 25900（1件合格），非整单 51800", rf["amount_fen"] == 25900, rf)
    bal = sku_balance(SKU)
    s.check("本 SKU 隔离桶仅 +1（合格键盘）；错物/多塞物未混入", bal["quarantine"] == 1 and bal["on_hand"] == 3, bal)
    # 错物描述留在事件/差异记录中可追溯
    ev_notes = " ".join(e.get("detail") or "" for e in rma["events"])
    s.check("错物与多塞一件均有独立核查记录", "WRONG_ITEM" in ev_notes and "多塞" in ev_notes, {"events": len(rma["events"])})
    rb = domain.reconcile()
    s.check("全局对账通过", rb["ok"], [c for c in rb["checks"] if not c["ok"]])
    return s.result({"refund_amount_fen": 25900, "inventory": bal})


# ================================================================ 4. 跨申请重复退同一具体件

def scenario_duplicate_unit() -> dict[str, Any]:
    tag = "duplicate-unit"
    purge_tag(tag)
    s = Script(tag, "跨申请重复退同一具体件被拦截",
               "同一实物件 U-DUP-1 在 RMA-DUP-1 未结束时尝试再次申请，系统以具体件唯一占用拒绝；撤销释放后才可再次申请。")
    SKU = "SCN-DUP-SKU"
    ensure_users([("scn_dup", "actor_dup", "顾客·重复退")])
    make_sku(tag, SKU, "降噪耳机（演练）", "标准版 · 米白", 19900, 4)
    make_delivered_order(tag, "O-DUP-1", "scn_dup", SKU, "U-DUP-1", "DUP-0001", 19900, domain.scn_ts(-2, 10))
    r1 = domain.apply_rma("scn_dup", "O-DUP-1", ["U-DUP-1"], "EXCHANGE", "第一次申请换货",
                          ts=domain.scn_ts(0, 9), run_id=tag, rma_id="RMA-DUP-1")
    domain.cs_decide("RMA-DUP-1", "APPROVE", "u_chen", "批准并预留", domain.scn_ts(0, 10))
    s.log(domain.scn_ts(0, 10), "RMA-DUP-1 批准，U-DUP-1 处于 IN_RMA 占用，替换件预留 ACTIVE", sku_balance(SKU))

    blocked = None
    try:
        domain.apply_rma("scn_dup", "O-DUP-1", ["U-DUP-1"], "RETURN_REFUND", "试图就同一件再申请退款",
                         ts=domain.scn_ts(0, 11), run_id=tag, rma_id="RMA-DUP-2-BAD")
    except domain.BusinessError as e:
        blocked = {"code": e.code, "message": e.message, "extra": e.extra}
    s.log(domain.scn_ts(0, 11), "第二次申请同一具体件 → 被拒绝", blocked, ok=blocked is not None and blocked["code"] == "UNIT_OCCUPIED")
    s.check("跨申请重复退同物被 UNIT_OCCUPIED 拦截", blocked is not None and blocked["code"] == "UNIT_OCCUPIED"
            and blocked["extra"].get("rma_id") == "RMA-DUP-1", blocked)
    s.check("被拒申请没有产生 RMA 数据",
            _count_rma("RMA-DUP-2-BAD") == 0, {"count": _count_rma("RMA-DUP-2-BAD")})

    domain.cancel_rma("RMA-DUP-1", "scn_dup", "误操作，撤销第一单", domain.scn_ts(1, 9))
    s.log(domain.scn_ts(1, 9), "撤销 RMA-DUP-1：具体件释放、预留释放", {"unit": _unit_state("U-DUP-1"), "balance": sku_balance(SKU)})
    r2 = domain.apply_rma("scn_dup", "O-DUP-1", ["U-DUP-1"], "EXCHANGE", "释放后重新申请换货",
                          ts=domain.scn_ts(1, 10), run_id=tag, rma_id="RMA-DUP-2")
    domain.cs_decide("RMA-DUP-2", "APPROVE", "u_chen", "重新批准并预留", domain.scn_ts(1, 11))
    s.check("释放后同一具体件可在新申请 RMA-DUP-2 中使用", r2["id"] == "RMA-DUP-2" and _unit_state("U-DUP-1") == "IN_RMA",
            {"unit": _unit_state("U-DUP-1")})
    s.check("任意时刻该件只关联一张未结束申请", _dup_unit_count() == 0, {"dup": _dup_unit_count()})
    rb = domain.reconcile()
    s.check("全局对账通过", rb["ok"], [c for c in rb["checks"] if not c["ok"]])
    return s.result({"second_rma": "RMA-DUP-2", "balance": sku_balance(SKU)})


def _count_rma(rma_id: str) -> int:
    with db.txn() as conn:
        return conn.execute("SELECT COUNT(*) n FROM rmas WHERE id=?", (rma_id,)).fetchone()["n"]


def _unit_state(uid: str) -> str:
    with db.txn() as conn:
        return conn.execute("SELECT status, current_rma_id FROM order_units WHERE id=?", (uid,)).fetchone()["status"]


def _dup_unit_count() -> int:
    with db.txn() as conn:
        return conn.execute(
            "SELECT COUNT(*) n FROM (SELECT unit_id FROM rma_items ri JOIN rmas r ON r.id=ri.rma_id "
            "WHERE r.status NOT IN ('CANCELLED','CS_REJECTED') GROUP BY unit_id HAVING COUNT(DISTINCT rma_id)>1)").fetchone()["n"]


# ================================================================ 5. 撤销与收货同刻（真实线程竞争，多轮）

def scenario_cancel_race() -> dict[str, Any]:
    tag = "cancel-race"
    purge_tag(tag)
    s = Script(tag, "撤销与收货同刻：条件状态机 + 写锁保证只有一个结果",
               "每轮构造一张已批准已预留、退件已到场的换货单，两个线程在同一时刻分别执行「顾客撤销」与「仓管验收合格」；"
               "SQLite 写事务串行化 + 状态条件守卫，保证恰有一个动作生效、另一个得到冲突，且钱物账始终一致。")
    SKU = "SCN-CANCELRACE-SKU"
    ROUNDS = 8
    ensure_users([("scn_race", "actor_race", "顾客·同刻")])
    make_sku(tag, SKU, "竞争演练同款", "标准规格", 5000, ROUNDS * 3)
    outcomes: list[dict[str, Any]] = []
    for i in range(1, ROUNDS + 1):
        rid = f"RMA-RACE-{i}"
        uid = f"U-RACE-{i}"
        oid = f"O-RACE-{i}"
        make_delivered_order(tag, oid, "scn_race", SKU, uid, f"RACE-{i:04d}", 5000, domain.scn_ts(-3, 10))
        domain.apply_rma("scn_race", oid, [uid], "EXCHANGE", f"第{i}轮竞争单", ts=domain.scn_ts(6, 9), run_id=tag, rma_id=rid)
        domain.cs_decide(rid, "APPROVE", "u_chen", "批准预留", domain.scn_ts(6, 10))
        domain.register_return_handover(rid, f"RT-RACE-{i}", "scn_race", domain.scn_ts(6, 15))
        domain.arrive_return_shipment(_shipment_id(rid, f"RT-RACE-{i}"), "u_wang", domain.scn_ts(7, 9))
        item_id = domain.rma_detail(rid)["items"][0]["id"]
        barrier = threading.Barrier(2)
        race_ts = domain.scn_ts(7, 12)

        def do_cancel() -> dict[str, Any]:
            barrier.wait()
            try:
                d = domain.cancel_rma(rid, "scn_race", "同刻撤销", race_ts)
                return {"actor": "cancel", "ok": True, "status": d["status"]}
            except domain.BusinessError as e:
                return {"actor": "cancel", "ok": False, "code": e.code, "message": e.message}

        def do_inspect() -> dict[str, Any]:
            barrier.wait()
            try:
                d = domain.submit_inspection(rid, [{"item_id": item_id, "result": "PASS"}], "u_wang", race_ts)
                return {"actor": "inspect", "ok": True, "status": d["status"]}
            except domain.BusinessError as e:
                return {"actor": "inspect", "ok": False, "code": e.code, "message": e.message}

        with ThreadPoolExecutor(max_workers=2) as ex:
            futs = [ex.submit(do_cancel), ex.submit(do_inspect)]
            res = [f.result() for f in futs]
        cancel_res = next(r for r in res if r["actor"] == "cancel")
        inspect_res = next(r for r in res if r["actor"] == "inspect")
        final = domain.rma_detail(rid)
        winner = "cancel" if final["status"] == "CANCELLED" else "inspect"
        round_ok = True
        detail: dict[str, Any] = {"cancel": cancel_res, "inspect": inspect_res, "final_status": final["status"], "winner": winner}
        if winner == "cancel":
            round_ok = (cancel_res["ok"] and not inspect_res["ok"] and inspect_res.get("code") == "BAD_STATE"
                        and final["reservations"][0]["status"] == "RELEASED" and _unit_state(uid) == "DELIVERED")
        else:
            round_ok = (inspect_res["ok"] and not cancel_res["ok"] and cancel_res.get("code") == "CANCEL_STATE"
                        and final["status"] == "REPLACEMENT_READY" and final["reservations"][0]["status"] == "ACTIVE"
                        and _unit_state(uid) == "RETURNED_QUARANTINE")
        outcomes.append({"round": i, **detail, "consistent": round_ok})
        s.log(race_ts, f"第{i}轮同刻竞争结果：{winner} 生效", detail, ok=round_ok)
        s.check(f"第{i}轮恰有一个结果且账目一致", round_ok, detail)
    wins_cancel = sum(1 for o in outcomes if o["winner"] == "cancel")
    s.log(domain.scn_ts(7, 13), f"8轮竞争完成：撤销胜 {wins_cancel} 轮，验收胜 {ROUNDS - wins_cancel} 轮（两种串行结果均合法，关键是唯一生效）",
          {"cancel_wins": wins_cancel, "inspect_wins": ROUNDS - wins_cancel})
    rb = domain.reconcile()
    s.check("竞争后全局对账通过", rb["ok"], [c for c in rb["checks"] if not c["ok"]])
    return s.result({"rounds": ROUNDS, "cancel_wins": wins_cancel, "inspect_wins": ROUNDS - wins_cancel, "outcomes": outcomes})


# ================================================================ 6. 旧库存页抢末件（真实并发购买）

def scenario_last_unit_race() -> dict[str, Any]:
    tag = "last-unit-race"
    purge_tag(tag)
    s = Script(tag, "旧库存页抢最后一件：原子占用只许一人成功",
               "两个浏览器页都看到可售1件（旧快照）并同时提交购买；后端写锁串行 + 可售守卫，仅一人取得有效出库，另一人进入等待。")
    SKU = "SCN-LASTUNIT-SKU"
    ensure_users([("scn_buy1", "actor_buy1", "买家甲"), ("scn_buy2", "actor_buy2", "买家乙")])
    make_sku(tag, SKU, "末件竞争商品", "唯一规格", 9900, 1)
    stale = sku_balance(SKU)
    s.log(domain.scn_ts(8, 9), "两个旧库存页快照均显示可售 1 件", {"stale_page_view": stale, "tabs": ["页面甲", "页面乙"]})
    barrier = threading.Barrier(2)
    ts = domain.scn_ts(8, 10)

    def buy(cid: str, oid: str) -> dict[str, Any]:
        barrier.wait()
        try:
            r = domain.create_purchase(cid, SKU, 1, ts=ts, run_id=tag, order_id=oid)
            return {"customer": cid, "ok": True, "allocated": r["allocated"], "status": r["status"], "order_id": oid}
        except domain.BusinessError as e:
            return {"customer": cid, "ok": False, "code": e.code, "message": e.message}

    with ThreadPoolExecutor(max_workers=2) as ex:
        futs = [ex.submit(buy, "scn_buy1", "O-LAST-1"), ex.submit(buy, "scn_buy2", "O-LAST-2")]
        results = [f.result() for f in futs]
    winners = [r for r in results if r.get("allocated") is True]
    losers = [r for r in results if r.get("allocated") is False]
    s.log(ts, "两个并发购买请求完成", {"results": results, "final_balance": sku_balance(SKU)})
    s.check("恰有一人取得最后一件有效出库", len(winners) == 1, {"winners": winners})
    s.check("另一人无货并进入等待队列（不产生负库存）", len(losers) == 1, {"losers": losers})
    bal = sku_balance(SKU)
    s.check("最终在库0、预留0（正常销售直接出库）", bal == {"on_hand": 0, "reserved": 0, "quarantine": 0, "available": 0}, bal)
    rb = domain.reconcile()
    s.check("全局对账通过", rb["ok"], [c for c in rb["checks"] if not c["ok"]])
    return s.result({"results": results, "balance": bal})


# ================================================================ 7. 支付回执丢失（按原退款号查询，不另退）

def scenario_payment_lost() -> dict[str, Any]:
    tag = "payment-lost"
    purge_tag(tag)
    s = Script(tag, "支付回执丢失：按原退款号查询确认，绝不另退一次",
               "合格退件1件（5000分）生成退款；财务发起时演练网关回执丢失（网关侧已成功）→ 退款 UNKNOWN；"
               "重复发起被拒；按原退款号查询得到 SUCCESS 并幂等补记唯一一笔钱账。")
    SKU = "SCN-PAYLOST-SKU"
    ensure_users([("scn_pay", "actor_pay", "顾客·回执丢失")])
    make_sku(tag, SKU, "退款演练商品", "标准规格", 5000, 3)
    make_delivered_order(tag, "O-PAY-1", "scn_pay", SKU, "U-PAY-1", "PAY-0001", 5000, domain.scn_ts(-2, 10))
    domain.apply_rma("scn_pay", "O-PAY-1", ["U-PAY-1"], "RETURN_REFUND", "退货退款",
                     ts=domain.scn_ts(0, 10), run_id=tag, rma_id="RMA-PAY-1")
    domain.cs_decide("RMA-PAY-1", "APPROVE", "u_chen", "通过", domain.scn_ts(0, 11))
    domain.register_return_handover("RMA-PAY-1", "RT-PAY-1", "scn_pay", domain.scn_ts(1, 10))
    domain.arrive_return_shipment(_shipment_id("RMA-PAY-1", "RT-PAY-1"), "u_wang", domain.scn_ts(2, 10))
    item_id = domain.rma_detail("RMA-PAY-1")["items"][0]["id"]
    domain.submit_inspection("RMA-PAY-1", [{"item_id": item_id, "result": "PASS"}], "u_wang", domain.scn_ts(3, 10))
    rma = domain.rma_detail("RMA-PAY-1")
    rf_id = rma["refunds"][0]["id"]
    s.log(domain.scn_ts(3, 11), "验收合格，生成退款单（退款号即原退款号）", {"refund_id": rf_id, "amount": 5000})

    lost = domain.submit_refund(rf_id, "u_qian", "LOST", domain.scn_ts(3, 12))
    s.log(domain.scn_ts(3, 12), "发起退款：支付回执丢失 → 退款 UNKNOWN（网关侧实为 SUCCESS）", lost)
    s.check("退款状态为 UNKNOWN 且尚未记出钱账", lost["refund"]["status"] == "UNKNOWN" and _money_for_refund(rf_id) == [],
            {"refund_status": lost["refund"]["status"], "money": _money_for_refund(rf_id)})

    blocked = None
    try:
        domain.submit_refund(rf_id, "u_qian", "SUCCESS", domain.scn_ts(3, 13))
    except domain.BusinessError as e:
        blocked = {"code": e.code, "message": e.message}
    s.check("UNKNOWN 状态禁止再次发起退款（提示按原号查询）", blocked is not None and blocked["code"] == "PAY_UNKNOWN_QUERY", blocked)

    q1 = domain.query_refund(rf_id, "u_qian", domain.scn_ts(4, 9))
    s.log(domain.scn_ts(4, 9), "财务按原退款号查询 → 网关返回 SUCCESS，幂等补记出款", q1)
    money1 = _money_for_refund(rf_id)
    s.check("查询后退款 SUCCESS，钱账恰有一笔 5000", q1["refund"]["status"] == "SUCCESS" and money1 == [{"amount": 5000, "payer": "scn_pay"}],
            {"status": q1["refund"]["status"], "money": money1})
    q2 = domain.query_refund(rf_id, "u_qian", domain.scn_ts(4, 10))
    money2 = _money_for_refund(rf_id)
    s.check("再次查询不重复入账（幂等）", len(money2) == 1, {"money": money2, "query_count": q2["refund"]["query_count"]})
    rma = domain.rma_detail("RMA-PAY-1")
    s.check("退款确认后售后单 COMPLETED", rma["status"] == "COMPLETED", {"status": rma["status"]})
    rb = domain.reconcile()
    s.check("全局对账通过", rb["ok"], [c for c in rb["checks"] if not c["ok"]])
    return s.result({"refund_id": rf_id, "final_status": q2["refund"]["status"], "money_rows": money2})


# ================================================================ 8. 换货后原物被误计销售库存

def scenario_miscount() -> dict[str, Any]:
    tag = "miscount-stock"
    purge_tag(tag)
    s = Script(tag, "换货退回原物被误计销售库存：错误调整被拦截，正确再上架须获批",
               "完成一单同款换货后，退回原物在隔离桶；仓管试图用调整把它直接计入可售（重复销售风险）被系统拒绝；"
               "经质检与获准的 RESHELF 调整才允许隔离桶→可售，全程留痕。")
    SKU = "SCN-MISC-SKU"
    ensure_users([("scn_misc", "actor_misc", "顾客·误计")])
    make_sku(tag, SKU, "库存误计演练商品", "标准规格", 5000, 2)
    make_delivered_order(tag, "O-MISC-1", "scn_misc", SKU, "U-MISC-1", "MISC-0001", 5000, domain.scn_ts(-2, 10))
    domain.apply_rma("scn_misc", "O-MISC-1", ["U-MISC-1"], "EXCHANGE", "换货", ts=domain.scn_ts(0, 9), run_id=tag, rma_id="RMA-MISC-1")
    domain.cs_decide("RMA-MISC-1", "APPROVE", "u_chen", "批准预留", domain.scn_ts(0, 10))
    domain.register_return_handover("RMA-MISC-1", "RT-MISC-1", "scn_misc", domain.scn_ts(0, 15))
    domain.arrive_return_shipment(_shipment_id("RMA-MISC-1", "RT-MISC-1"), "u_wang", domain.scn_ts(1, 10))
    item_id = domain.rma_detail("RMA-MISC-1")["items"][0]["id"]
    domain.submit_inspection("RMA-MISC-1", [{"item_id": item_id, "result": "PASS"}], "u_wang", domain.scn_ts(1, 14))
    out = domain.ship_replacement("RMA-MISC-1", "u_zhao", ts=domain.scn_ts(2, 10), tracking_no="SF-MISC-OUT")
    domain.deliver_shipment(out["id"], "carrier-sim", domain.scn_ts(2, 16))
    s.log(domain.scn_ts(2, 16), "换货全流程完成：替换件已出库，退回原物在隔离桶", sku_balance(SKU))
    s.check("换货完成后账目：在库1 / 预留0 / 隔离1", sku_balance(SKU) == {"on_hand": 1, "reserved": 0, "quarantine": 1, "available": 1},
            sku_balance(SKU))

    bad_adj = domain.propose_adjustment("INVENTORY_CORRECTION",
                                        {"sku_key": SKU, "d_on_hand": 1, "d_quarantine": -1,
                                         "note": "误把换货退回原物直接计入可售（未走再上架质检）"},
                                        "u_wang", "仓管误操作：退件想直接计入销售库存", run_id=tag,
                                        ref_type="rma", ref_id="RMA-MISC-1")
    domain.review_adjustment(bad_adj["id"], "APPROVE", "u_admin",
                             "审批虽通过，执行层库存协议仍拦截：隔离桶转可售必须走 RESHELF", domain.scn_ts(3, 8))
    blocked = None
    try:
        domain.execute_adjustment(bad_adj["id"], "u_admin", domain.scn_ts(3, 9))
    except domain.BusinessError as e:
        blocked = {"code": e.code, "message": e.message}
    s.log(domain.scn_ts(3, 9), "执行「退件直接转可售」的更正调整 → 执行层拦截（422）", blocked, ok=blocked is not None)
    s.check("错误误计调整返回 422 ADJUSTMENT_REJECTED", blocked is not None and blocked["code"] == "ADJUSTMENT_REJECTED", blocked)
    s.check("拦截后库存桶未被改动（仍为 1/0/1）", sku_balance(SKU) == {"on_hand": 1, "reserved": 0, "quarantine": 1, "available": 1},
            sku_balance(SKU))
    ledger_reasons = _ledger_reasons(SKU)
    s.check("没有产生错误更正台账（历史不被覆写）", "ADJUST_CORRECTION" not in ledger_reasons, ledger_reasons)

    good_adj = domain.propose_adjustment("RESHELF", {"sku_key": SKU, "qty": 1}, "u_wang",
                                         "退回原物经质检合格，申请再上架为可售", run_id=tag)
    domain.review_adjustment(good_adj["id"], "APPROVE", "u_admin", "质检记录齐全，批准再上架", domain.scn_ts(3, 10))
    executed = domain.execute_adjustment(good_adj["id"], "u_admin", domain.scn_ts(3, 11))
    s.log(domain.scn_ts(3, 11), "获准的 RESHELF 调整执行：隔离桶 -1 → 可售 +1", {"result": executed["result"], "balance": sku_balance(SKU)})
    s.check("正确再上架后：在库2 / 隔离0，台账留痕 ADJUST_RESHELF",
            sku_balance(SKU) == {"on_hand": 2, "reserved": 0, "quarantine": 0, "available": 2}
            and "ADJUST_RESHELF" in _ledger_reasons(SKU), sku_balance(SKU))
    rb = domain.reconcile()
    s.check("全局对账通过", rb["ok"], [c for c in rb["checks"] if not c["ok"]])
    return s.result({"after": sku_balance(SKU), "blocked_adjustment": bad_adj["id"], "reshelf_adjustment": good_adj["id"]})


def _ledger_reasons(sku: str) -> list[str]:
    with db.txn() as conn:
        return [r["reason"] for r in conn.execute("SELECT reason FROM stock_ledger WHERE sku_key=?", (sku,)).fetchall()]


# ================================================================ 9. 换货已发后又请求退钱 → 另核调整

def scenario_post_exchange_adjust() -> dict[str, Any]:
    tag = "post-exchange-adjust"
    purge_tag(tag)
    s = Script(tag, "换货已发后又请求退钱：直接退款被拒，走获准调整",
               "换货替换件已真实补发妥投后，顾客又提出退钱；系统拒绝在原换货单上直接退款（避免双履约），"
               "顾客提交「换货后退款调整」→ 客服另核批准 → 财务经调整单单独付款，原换货履约不被覆写。")
    SKU = "SCN-ADJ-SKU"
    ensure_users([("scn_adj", "actor_adj", "顾客·换货后退款")])
    make_sku(tag, SKU, "换货后调整演练商品", "标准规格", 5000, 2)
    make_delivered_order(tag, "O-ADJ-1", "scn_adj", SKU, "U-ADJ-1", "ADJ-0001", 5000, domain.scn_ts(-2, 10))
    domain.apply_rma("scn_adj", "O-ADJ-1", ["U-ADJ-1"], "EXCHANGE", "换货", ts=domain.scn_ts(0, 9), run_id=tag, rma_id="RMA-ADJ-1")
    domain.cs_decide("RMA-ADJ-1", "APPROVE", "u_chen", "批准", domain.scn_ts(0, 10))
    domain.register_return_handover("RMA-ADJ-1", "RT-ADJ-1", "scn_adj", domain.scn_ts(0, 15))
    domain.arrive_return_shipment(_shipment_id("RMA-ADJ-1", "RT-ADJ-1"), "u_wang", domain.scn_ts(1, 10))
    item_id = domain.rma_detail("RMA-ADJ-1")["items"][0]["id"]
    domain.submit_inspection("RMA-ADJ-1", [{"item_id": item_id, "result": "PASS"}], "u_wang", domain.scn_ts(1, 14))
    out = domain.ship_replacement("RMA-ADJ-1", "u_zhao", ts=domain.scn_ts(2, 10), tracking_no="SF-ADJ-OUT")
    domain.deliver_shipment(out["id"], "carrier-sim", domain.scn_ts(2, 16))

    blocked = None
    try:
        domain.customer_request_refund("RMA-ADJ-1", "scn_adj", domain.scn_ts(3, 9))
    except domain.BusinessError as e:
        blocked = {"code": e.code, "message": e.message}
    s.log(domain.scn_ts(3, 9), "换货妥投后顾客直接请求退原款 → 被拒绝（须另核调整）", blocked, ok=blocked is not None)
    s.check("直接退款返回 EXCHANGE_FULFILLED", blocked is not None and blocked["code"] == "EXCHANGE_FULFILLED", blocked)

    adj = domain.propose_adjustment("MONEY_ADJUST",
                                    {"rma_id": "RMA-ADJ-1", "amount_fen": 5000, "condition": "顾客同意退回替换件/按协商方案处理"},
                                    "scn_adj", "换货已收到但仍申请退钱，附协商说明", run_id=tag,
                                    ref_type="rma", ref_id="RMA-ADJ-1")
    domain.review_adjustment(adj["id"], "APPROVE", "u_chen", "客服另核：符合调整情形，批准按原实付5000分调整退款", domain.scn_ts(3, 11))
    executed = domain.execute_adjustment(adj["id"], "u_qian", domain.scn_ts(3, 12))
    s.log(domain.scn_ts(3, 12), "财务执行获准调整 → 生成独立调整退款并真实出款", executed["result"])

    rma = domain.rma_detail("RMA-ADJ-1")
    normal_refunds = [r for r in rma["refunds"] if not r["adjustment_id"]]
    adj_refund = [r for r in rma["refunds"] if r["adjustment_id"] == adj["id"]]
    money = _money_for_adjustment(adj["id"])
    s.check("原换货单没有普通退款（未双履约）", normal_refunds == [], {"normal": len(normal_refunds)})
    s.check("存在且仅存在一笔调整退款 5000 且 SUCCESS",
            len(adj_refund) == 1 and adj_refund[0]["amount_fen"] == 5000 and adj_refund[0]["status"] == "SUCCESS",
            adj_refund)
    s.check("调整钱账唯一一笔5000，替换发货仍为 DELIVERED（历史未覆写）",
            money == [{"amount": 5000, "payer": "scn_adj"}]
            and any(sh["tracking_no"] == "SF-ADJ-OUT" and sh["status"] == "DELIVERED" for sh in rma["shipments"]),
            {"money": money, "shipments": [(sh["tracking_no"], sh["status"]) for sh in rma["shipments"]]})
    s.check("原换货单仍 COMPLETED，调整以独立单据挂接", rma["status"] == "COMPLETED", {"status": rma["status"]})
    rb = domain.reconcile()
    s.check("全局对账通过", rb["ok"], [c for c in rb["checks"] if not c["ok"]])
    return s.result({"adjustment_id": adj["id"], "adjustment_refund": adj_refund[0]["id"] if adj_refund else None, "money": money})


def _money_for_adjustment(adj_id: str) -> list[dict[str, Any]]:
    with db.txn() as conn:
        rows = conn.execute("SELECT amount_fen, payer_user_id FROM money_ledger WHERE idempotency_key=?",
                            (f"MONEY:ADJUST:{adj_id}",)).fetchall()
        return [{"amount": r["amount_fen"], "payer": r["payer_user_id"]} for r in rows]


# ================================================================ 10. 缺货选择：继续等 vs 明确改退款

def scenario_stockout_choice() -> dict[str, Any]:
    tag = "stockout-choice"
    purge_tag(tag)
    s = Script(tag, "无库存时批准/验收：承诺未形成，顾客明确等补货或改退款",
               "SKU 初始可售0：E/F 第0日获准换货但只能登记 WAITING；第3日两人退物均合格仍无替换件；"
               "E 明确选择继续等待，第5日补货1件按队列形成预留并发货；F 明确选择改退款，财务按5000退原付款人。")
    SKU = "SCN-CHOICE-SKU"
    ensure_users([("scn_e", "actor_e", "顾客E·等待"), ("scn_f", "actor_f", "顾客F·改退款")])
    make_sku(tag, SKU, "缺货选择演练商品", "标准规格", 5000, 0)
    make_delivered_order(tag, "O-CHOICE-E", "scn_e", SKU, "U-CHOICE-E", "CHOICE-E-0001", 5000, domain.scn_ts(-3, 10))
    make_delivered_order(tag, "O-CHOICE-F", "scn_f", SKU, "U-CHOICE-F", "CHOICE-F-0001", 5000, domain.scn_ts(-3, 11))

    re = domain.apply_rma("scn_e", "O-CHOICE-E", ["U-CHOICE-E"], "EXCHANGE", "E 换货",
                          ts=domain.scn_ts(0, 9), run_id=tag, rma_id="RMA-CHOICE-E")
    rf_ = domain.apply_rma("scn_f", "O-CHOICE-F", ["U-CHOICE-F"], "EXCHANGE", "F 换货",
                           ts=domain.scn_ts(0, 9, 5), run_id=tag, rma_id="RMA-CHOICE-F")
    ce = domain.cs_decide("RMA-CHOICE-E", "APPROVE", "u_chen", "资格通过但当前0库存，登记等待", domain.scn_ts(0, 10))
    cf = domain.cs_decide("RMA-CHOICE-F", "APPROVE", "u_chen", "资格通过但当前0库存，登记等待", domain.scn_ts(0, 10, 5))
    s.log(domain.scn_ts(0, 10), "E/F 批准：无可用库存 → WAITING 预留 + 等待队列，明确不构成现货承诺",
          {"E_status": ce["status"], "F_status": cf["status"], "balance": sku_balance(SKU)})
    s.check("批准时无库存，两单均为 WAIT_REPLACEMENT_STOCK 且预留 WAITING",
            ce["status"] == "WAIT_REPLACEMENT_STOCK" and cf["status"] == "WAIT_REPLACEMENT_STOCK"
            and ce["reservations"][0]["status"] == "WAITING", {"E": ce["status"], "F": cf["status"]})

    for rid, who, track in [("RMA-CHOICE-E", "scn_e", "RT-CHOICE-E"), ("RMA-CHOICE-F", "scn_f", "RT-CHOICE-F")]:
        domain.register_return_handover(rid, track, who, domain.scn_ts(1, 10))
        domain.arrive_return_shipment(_shipment_id(rid, track), "u_wang", domain.scn_ts(2, 10))
        iid = domain.rma_detail(rid)["items"][0]["id"]
        domain.submit_inspection(rid, [{"item_id": iid, "result": "PASS"}], "u_wang", domain.scn_ts(3, 10))
    s.log(domain.scn_ts(3, 10), "E/F 退物均验收合格入隔离桶，但替换库存仍为0 → 继续等待/改退款必须顾客明确选择",
          {"balance": sku_balance(SKU), "E": domain.rma_detail("RMA-CHOICE-E")["status"],
           "F": domain.rma_detail("RMA-CHOICE-F")["status"]})

    domain.customer_decision("RMA-CHOICE-E", "WAIT_RESTOCK", "scn_e", domain.scn_ts(3, 11))
    df = domain.customer_decision("RMA-CHOICE-F", "SWITCH_REFUND", "scn_f", domain.scn_ts(3, 11, 30))
    s.log(domain.scn_ts(3, 11), "E 选择继续等补货；F 明确同意改退款（WAITING 预留/队列取消）",
          {"E_decision": "WAIT_RESTOCK", "F_status": df["status"], "F_refund": df["refunds"][0]["id"] if df["refunds"] else None})
    s.check("F 改退款后状态 REFUND_PENDING 且生成5000退款单",
            df["status"] == "REFUND_PENDING" and df["refunds"] and df["refunds"][0]["amount_fen"] == 5000,
            {"status": df["status"], "refunds": df["refunds"]})
    f_rf = df["refunds"][0]["id"]
    domain.submit_refund(f_rf, "u_qian", "SUCCESS", domain.scn_ts(3, 12))
    f_done = domain.rma_detail("RMA-CHOICE-F")
    s.check("F 退款5000到原付款人 scn_f 且办结", f_done["status"] == "COMPLETED" and _money_for_refund(f_rf) == [{"amount": 5000, "payer": "scn_f"}],
            {"status": f_done["status"], "money": _money_for_refund(f_rf)})

    rs = domain.restock(SKU, 1, actor_id="u_admin", ts=domain.scn_ts(5, 9), note="补货1件（仅够E）", run_id=tag)
    s.log(domain.scn_ts(5, 9), "第5日补货1件 → 队列中仅剩 E（F 已改退款退出）→ E 预留激活并待发", rs["allocations"])
    e = domain.rma_detail("RMA-CHOICE-E")
    s.check("补货后 E 的 WAITING 预留转为 ACTIVE 且状态 REPLACEMENT_READY",
            e["reservations"][0]["status"] == "ACTIVE" and e["status"] == "REPLACEMENT_READY",
            {"rsv": e["reservations"][0]["status"], "status": e["status"]})
    out = domain.ship_replacement("RMA-CHOICE-E", "u_zhao", ts=domain.scn_ts(5, 10), tracking_no="SF-CHOICE-E")
    domain.deliver_shipment(out["id"], "carrier-sim", domain.scn_ts(5, 15))
    e_done = domain.rma_detail("RMA-CHOICE-E")
    bal = sku_balance(SKU)
    s.check("E 第5日实际补发完成", e_done["status"] == "COMPLETED", {"status": e_done["status"]})
    s.check("最终库存：在库0（补货1已出库）/预留0/隔离2（E、F原物均合格退回保管）",
            bal == {"on_hand": 0, "reserved": 0, "quarantine": 2, "available": 0}, bal)
    rb = domain.reconcile()
    s.check("全局对账通过", rb["ok"], [c for c in rb["checks"] if not c["ok"]])
    return s.result({"E": "COMPLETED_VIA_RESTOCK", "F": "REFUNDED_5000", "inventory": bal})


# ================================================================ 协议二纯算对照（不建第二库存引擎）

def protocol_b_whatif() -> dict[str, Any]:
    """按题目给定的「验收入仓后才预留」承诺，对同一五日样例做纯演算对照（不写库）。"""
    steps: list[dict[str, Any]] = []
    sellable = 2

    def st(day: str, action: str, **kw):
        steps.append({"day": day, "action": action, "sellable": sellable, **kw})

    st("第0日", "A、B 申请并经客服批准换货：仅核资格，不形成库存承诺、不预留", reserved=0, promise="未形成")
    st("第1日", "C 买1件 → 即时成交出库", sold="C", sellable_after=1)
    sellable -= 1
    st("第1日", "D 依序买1件 → 即时成交出库（两件可售被 C/D 买走）", sold="D", sellable_after=0)
    sellable -= 1
    st("第2日", "B 未寄且撤销：本协议下 B 从未占用库存，无预留可释放", effect="无库存动作")
    st("第3日", "A 退物逐件验收合格入仓 → 尝试为 A 预留替换件，但可售=0", reserve_result="失败",
       options=["继续等第5日补货", "明确同意改退款"])
    branch_wait = [
        {"day": "第5日", "action": "补货到达，按等待队列优先为 A 预留1件并真实补发", "a_outcome": "A 第5日收到替换件"},
    ]
    branch_refund = [
        {"day": "第3日后", "action": "A 明确选择改退款，按合格原实付退给原付款人", "a_outcome": "A 退款办结（不发货）"},
    ]
    return {
        "protocol": "AFTER_ACCEPTANCE_RESERVE_V2",
        "note": "纯计算对照：商家认可的第二种承诺时点。本应用实际落实的是 APPROVE_RESERVE_V1（批准即预留），"
                "此对照仅用于承诺说明页向顾客解释两种协议的差异，不产生任何库存/钱款写入。",
        "initial_sellable": 2, "steps": steps, "branch_wait": branch_wait, "branch_refund": branch_refund,
        "key_difference": "协议二下 C/D 第1日直接买走2件；A 验收合格时无替换件，必须等待补货或明确改退款，"
                          "客服批准本身不保证现货。",
    }


# ================================================================ 11. 收纳盒退货争议 · 封签留存五日完整推演（选定保全协议）

def scenario_box_dispute_seal() -> dict[str, Any]:
    tag = "box-seal"
    purge_tag(tag)
    s = Script(tag, "收纳盒退货争议：封签留存十日批次·五日裁定全链路",
                "10 件虚构收纳盒第0日收到（每件79元）；BX-2026-0007 盒盖裂纹各执一词，"
                "顾客就具体件/差异主张、原仓检人逐项回应；演示只交有利角度、模糊图、同图跨件、"
                "原经办冒充独立员被拒、第3日底面追加补核、第4日封签被擅拆、第5日裁定前新凭证、"
                "回避改派、复核留痕、有理由裁定、顾客答复与独立调整单付款；占用真实计算为 50 件日 + 50 分钟工时。")
    BATCH = "DBX-SEAL-10"
    ORDER = "O-BOX-SEAL-10"
    SKU = "P-BOX-SEAL-10"
    PRICE = 7900
    U7 = f"U-{BATCH}-07"
    CASE = "DC-BOX-SEAL-07"
    I1 = "DI-SEAL-I1-LID"
    I2 = "DI-SEAL-I2-BOTTOM"
    RMA9 = "RMA-BOX-SEAL-9"
    label = {"sender_name": "林晓", "sender_phone": "13800138000",
             "sender_address": "上海市浦东新区演练路88号3栋502室"}
    t0 = domain.scn_ts(0, 9)

    batch = disputes.create_box_batch(
        batch_id=BATCH, protocol=disputes.PROTOCOL_SEAL, customer_id="u_lin", label=label,
        price_fen=PRICE, unit_count=10, anchor_ts=t0, received_ts=t0, order_id=ORDER,
        sku_key=SKU, run_id=tag)
    s.log(t0, "第0日 10 件收纳盒全部到场并登记件号，建立封签留存批次",
          {"batch": BATCH, "protocol": disputes.PROTOCOL_SEAL, "units": batch["unit_count"],
           "order_total_fen": batch["order"]["total_fen"]})
    s.check("批次为 10 件、每件锁定单价 7900 分，订单实付 79000 分且支付记录保留",
            batch["unit_count"] == 10 and batch["unit_price_fen"] == PRICE
            and batch["order"]["total_fen"] == 79000 and batch["order_money"][0]["direction"] == "IN",
            {"total": batch["order"]["total_fen"]})

    # 9 件无争议件走既有退货退款链路（原退款保留），争议只锁定第 7 件
    nine = [f"U-{BATCH}-{i:02d}" for i in (1, 2, 3, 4, 5, 6, 8, 9, 10)]
    rma = domain.apply_rma("u_lin", ORDER, nine, "RETURN_REFUND", "10件收纳盒退货，其中9件无争议",
                           ts=domain.scn_ts(0, 9, 30), run_id=tag, rma_id=RMA9)
    domain.cs_decide(RMA9, "APPROVE", "u_chen", "9 件资格与规格核对通过", domain.scn_ts(0, 10))
    domain.register_return_handover(RMA9, "RT-BOX-SEAL-10", "u_lin", domain.scn_ts(0, 10, 30))
    shp9 = _shipment_id(RMA9, "RT-BOX-SEAL-10")
    domain.arrive_return_shipment(shp9, "u_wang", domain.scn_ts(0, 11))
    item_by_unit = {it["unit_id"]: it["id"] for it in rma["items"]}
    domain.submit_inspection(
        RMA9,
        [{"item_id": item_by_unit[u], "result": "PASS", "note": f"{u} 逐件验收合格、规格一致"} for u in nine],
        "u_wang", domain.scn_ts(0, 12, 30))
    rma9d = domain.rma_detail(RMA9)
    rf9 = rma9d["refunds"][0]
    domain.submit_refund(rf9["id"], "u_qian", "SUCCESS", domain.scn_ts(0, 17, 30))
    rma9d = domain.rma_detail(RMA9)
    money9 = _money_for_refund(rf9["id"])
    s.log(domain.scn_ts(0, 17, 30), "9 件无争议盒按原实付退款 71100 分（与争议件独立）",
          {"refund": rf9["id"], "amount": rf9["amount_fen"], "status": rma9d["status"]})
    s.check("9 件普通退款=9×7900=71100 且钱账唯一，RMA 办结",
            rf9["amount_fen"] == 71100 and money9 == [{"amount": 71100, "payer": "u_lin"}]
            and rma9d["status"] == "COMPLETED", {"refund": rf9["amount_fen"], "money": money9})

    # ---- 案件与第一争点：BX-0007 盒盖裂纹 ----
    case = disputes.register_case(
        case_id=CASE, batch_id=BATCH, unit_id=U7, customer_id="u_lin",
        original_inspector_id="u_wang", locked_amount_fen=PRICE,
        claim_summary="BX-2026-0007 盒盖裂纹：仓检称王仓判断顾客掰坏；顾客称收到时已有裂纹",
        issue={"id": I1, "face": "LID_EDGE", "defect": "LID_CRACK",
               "title": "盒盖沿裂纹：交寄前已存在还是顾客掰坏？",
               "statement": "我收到这只收纳盒时盒盖沿就有一道裂纹，交寄前拍照可见；王仓说是我掰坏的，我不认可。"},
        ts=domain.scn_ts(0, 9, 15), run_id=tag)
    s.check("案件范围锁定 BX-2026-0007 与 7900 分（不是整单 79000）",
            case["unit_no"] == "BX-2026-0007" and case["locked_amount_fen"] == PRICE
            and case["original_inspector_id"] == "u_wang", case)

    # 顾客交寄前资料（形成于第 -1 日，登记于第0日）
    pre1 = disputes.add_evidence(
        batch_id=BATCH, unit_id=U7, evidence_id="EV-SEAL-PRE-LID-1", case_id=CASE, issue_id=I1,
        evidence_class="PRE_SHIPMENT", title="交寄前盒盖裂纹照片①（顾客手机）", capturer_id="u_lin",
        capturer_name="林晓", captured_at=domain.scn_ts(-1, 20, 10), face="LID_EDGE",
        visible_faces=["LID_EDGE", "LID_TOP"],
        unknown_parts="盒盖内侧与扣位背面未拍摄；裂纹长度未量测", quality="CLEAR", defect="LID_CRACK",
        source_ref="顾客交承运前一晚手机相册", run_id=tag)
    pre2 = disputes.add_evidence(
        batch_id=BATCH, unit_id=U7, evidence_id="EV-SEAL-PRE-LID-2", case_id=CASE, issue_id=I1,
        evidence_class="PRE_SHIPMENT", title="交寄前盒盖裂纹照片②（侧角度）", capturer_id="u_lin",
        capturer_name="林晓", captured_at=domain.scn_ts(-1, 20, 14), face="LID_EDGE",
        visible_faces=["LID_EDGE"], unknown_parts="裂纹全貌与盖内未覆盖", quality="CLEAR",
        defect="LID_CRACK", source_ref="顾客交承运前一晚手机相册", run_id=tag)
    svg_ok = disputes.artifact_path_for(pre1["id"]).exists() and "BX-2026-0007".encode() in disputes.artifact_path_for(pre1["id"]).read_bytes()
    s.check("交寄前两份资料为实际生成的带件标记 SVG，哈希唯一且文件含件号",
            pre1["content_hash"] != pre2["content_hash"] and len(pre1["content_hash"]) == 64 and svg_ok,
            {"h1": pre1["content_hash"][:16], "h2": pre2["content_hash"][:16], "svg_marks_unit": svg_ok})

    # ---- 第0日拍录岗对 10 件逐件拍获批六面（60 份带件标记资料）+ 每件 3 分钟拍录工时 ----
    for i in range(1, 11):
        uid = f"U-{BATCH}-{i:02d}"
        uno = f"BX-2026-{i:04d}"
        for fi, face in enumerate(disputes.STANDARD_PLAN):
            disputes.add_evidence(
                batch_id=BATCH, unit_id=uid, evidence_id=f"EV-SEAL-{i:02d}-{face}",
                evidence_class="WAREHOUSE_OBSERVATION",
                title=f"第0日仓检拍录 {uno} · {disputes.FACES[face]['label']}", capturer_id="u_cap",
                capturer_name="赵拍", captured_at=domain.scn_ts(0, 13 + fi // 3, fi % 3 * 12 + i),
                day=0, face=face, visible_faces=[face],
                unknown_parts="仅拍获批六面；未预料部位（如底面）不在本批拍录项目", quality="CLEAR", run_id=tag)
        disputes.log_custody(batch_id=BATCH, unit_id=uid, action="CAPTURE", actor_id="u_cap",
                            post="CAPTURE_POST", work_minutes=3, ts=domain.scn_ts(0, 14), day=0,
                            note="拍录岗逐件完成六面拍录（3分钟/件）", run_id=tag)
    s.log(domain.scn_ts(0, 14), "拍录岗完成 10 件 × 6 面 = 60 份带件标记资料，拍录工时 30 分钟")
    s.check("第0日生成 60 份六面资料（每件6面、件件带件号）",
            sum(1 for e in disputes.batch_detail(BATCH)["evidence"]
                if e["id"].startswith("EV-SEAL-") and len(e["id"].split("-")) == 4
                and e["id"].split("-")[2].isdigit()) == 60,
            {"routine_faces": 60})

    # ---- 仓检对 BX-0007 的三份「问题材料」：模糊图 / 只交有利角度 / 同图跨件 ----
    ev_blur = disputes.add_evidence(
        batch_id=BATCH, unit_id=U7, evidence_id="EV-SEAL-WH-BLUR", case_id=CASE, issue_id=I1,
        evidence_class="WAREHOUSE_OBSERVATION", title="盒盖裂纹特写（仓检拍录·画面模糊）",
        capturer_id="u_wang", capturer_name="王仓", captured_at=domain.scn_ts(0, 15, 20), day=0,
        face="LID_EDGE", visible_faces=["LID_EDGE"],
        unknown_parts="图像模糊，裂纹起止、新旧与应力痕无法辨认", quality="BLURRY", blurry=True,
        defect="LID_CRACK", source_ref="仓检现场拍录", run_id=tag)
    ev_top = disputes.add_evidence(
        batch_id=BATCH, unit_id=U7, evidence_id="EV-SEAL-WH-TOP", case_id=CASE, issue_id=I1,
        evidence_class="WAREHOUSE_OBSERVATION", title="盒盖顶面角度（仓检拍录·仅有利角度）",
        capturer_id="u_wang", capturer_name="王仓", captured_at=domain.scn_ts(0, 15, 22), day=0,
        face="LID_TOP", visible_faces=["LID_TOP"],
        unknown_parts="裂纹所在盖沿侧面未入镜（只交有利角度）", quality="CLEAR",
        source_ref="仓检现场拍录", run_id=tag)
    ev_cross = disputes.add_evidence(
        batch_id=BATCH, unit_id=U7, evidence_id="EV-SEAL-WH-CROSS", case_id=CASE, issue_id=I1,
        evidence_class="WAREHOUSE_OBSERVATION", title="盒盖裂纹佐证图（仓检转用他件图片）",
        capturer_id="u_wang", capturer_name="王仓", captured_at=domain.scn_ts(0, 15, 25), day=0,
        face="LID_EDGE", visible_faces=["LID_EDGE"],
        unknown_parts="来源件号与本件不一致，待核", quality="CLEAR",
        copy_from_evidence_id="EV-SEAL-03-LID_EDGE", run_id=tag)
    src03 = disputes.get_evidence("EV-SEAL-03-LID_EDGE")
    s.check("同图跨件：EV-SEAL-WH-CROSS 与 BX-2026-0003 的盖沿图哈希完全相同并被双双标记",
            ev_cross["content_hash"] == src03["content_hash"]
            and ev_cross["cross_unit_duplicate"] == 1 and src03["cross_unit_duplicate"] == 1,
            {"hash": ev_cross["content_hash"][:20], "units": ["BX-2026-0007", "BX-2026-0003"]})
    s.log(domain.scn_ts(0, 15, 25), "演示点③同图跨件：仓检把 BX-2026-0003 的盖沿图挂到 BX-2026-0007",
          {"hash_equal": ev_cross["content_hash"] == src03["content_hash"],
           "rule": "哈希相同只能证明同内容，不能证明拍的是该物"})
    s.check("演示点①只交有利角度：仓检顶面图仅拍盒盖顶面、裂纹所在盖沿未入镜（未知部分自认）",
            ev_top["face"] == "LID_TOP" and ev_top["visible_faces_list"] == ["LID_TOP"]
            and "未入镜" in ev_top["unknown_parts"], ev_top)
    s.check("模糊图被显式标记 quality=BLURRY 并注明无法辨认，不得单独据此把商家判胜诉",
            ev_blur["quality"] == "BLURRY" and "模糊" in ev_blur["title"]
            and ev_blur["cross_unit_duplicate"] == 0,
            {"quality": ev_blur["quality"], "title": ev_blur["title"]})

    # ---- 原仓检人逐项回应（非原经办替代回应被拒）----
    resp = disputes.respond_issue(
        I1, text="逐项回应 BX-2026-0007：裂纹在盖沿扣位受力处，边缘有新鲜发白应力痕，形态为外力掰裂；"
                 "第0日仓检拍录见此特征，判断为顾客退货前掰坏，非收货时已有；盒盖顶面完好角度可佐证主体无损。",
        actor_id="u_wang", ts=domain.scn_ts(0, 16))
    blocked_resp = None
    try:
        disputes.respond_issue(I1, text="李复核代回应", actor_id="u_li", ts=domain.scn_ts(0, 16, 5))
    except BusinessError as e:
        blocked_resp = {"code": e.code, "message": e.message}
    s.check("仓检回应必须由原仓检人 u_wang 作出；他人替代被 INSPECTOR_MISMATCH 拒绝",
            blocked_resp is not None and blocked_resp["code"] == "INSPECTOR_MISMATCH"
            and resp["issues"][0]["responder_id"] == "u_wang", blocked_resp)

    # ---- 顾客质疑模糊图与有利角度 ----
    disputes.challenge_evidence(ev_blur["id"], challenger_id="u_lin",
                                text="模糊图无法辨认裂纹新旧与位置，不能把一张模糊图标成商家胜诉",
                                ts=domain.scn_ts(0, 17))
    disputes.challenge_evidence(ev_top["id"], challenger_id="u_lin",
                                text="只拍完好顶面、避开裂纹所在盖沿，属于只交有利角度，不能覆盖争议部位",
                                ts=domain.scn_ts(0, 17, 5))
    disputes.challenge_issue(I1, challenger_id="u_lin",
                             text="仓检『顾客掰坏』是单方推断；其跨件图件号不符、模糊图不可辨",
                             ts=domain.scn_ts(0, 17, 10))
    s.log(domain.scn_ts(0, 17), "顾客对模糊图、只交有利角度资料与仓检推断逐项提出质疑")

    # ---- 10 件全部加贴封签（实际生成封签 SVG + 哈希 + 流转动作）----
    for i in range(1, 11):
        disputes.apply_seal(batch_id=BATCH, unit_id=f"U-{BATCH}-{i:02d}", actor_id="u_wang",
                            ts=domain.scn_ts(0, 16, 30 + i), day=0, location="封存库位 A-07 货架")
    bd = disputes.batch_detail(BATCH)
    s.check("10 枚封签全部生成且状态 INTACT，封签影像文件落盘",
            len(bd["seals"]) == 10 and all(x["status"] == "INTACT" for x in bd["seals"])
            and all(Path(x["artifact_path"]).exists() for x in bd["seals"]),
            {"seal_nos": [x["seal_no"] for x in bd["seals"][:3]]})

    # ---- 第1日：核验岗对 10 件逐件独立核验（每件2分钟），发现同图跨件并自动开复核 ----
    for i in range(1, 11):
        disputes.verify_unit(batch_id=BATCH, unit_id=f"U-{BATCH}-{i:02d}", verifier_id="u_ver",
                             ts=domain.scn_ts(1, 10, i), day=1, work_minutes=2)
    cd = disputes.case_detail(CASE)
    drv_mis = next(r for r in cd["reviews"] if r["trigger"] == "MATERIAL_MISASSIGN" and r["status"] == "OPEN")
    occ_day1 = disputes.compute_occupancy(BATCH)
    s.check("两岗依次完成：10 件 check_complete；常规工时合计 50 分钟（拍录3×10+核验2×10）",
            all(u["check_complete"] == 1 for u in disputes.batch_detail(BATCH)["units"])
            and occ_day1["total_routine_work_minutes"] == 50,
            {"work_minutes": occ_day1["total_routine_work_minutes"]})
    s.check("核验发现同图跨件 → 自动开立 MATERIAL_MISASSIGN 复核",
            drv_mis is not None and "BX-2026-0003" in drv_mis["reason"], drv_mis)
    disputes.resolve_review(
        drv_mis["id"], reviewer_id="u_li",
        impact="同哈希图跨 BX-2026-0003/BX-2026-0007：哈希相同仅证明内容相同，不能证明拍的是 BX-2026-0007；"
               "EV-SEAL-WH-CROSS 移出本案裁定证据范围（置 EXCLUDED，原始记录保留不删）；"
               "BX-2026-0007 盖沿裂纹的独立重拍并入第3日补核。",
        resolution_note="李复核（非原经办）核对哈希组与件号标记，认可影响说明并安排补核。",
        ts=domain.scn_ts(1, 11, 30))
    s.log(domain.scn_ts(1, 11, 30), "材料归错件复核办结：跨件图剔除，盖沿重拍并入第3日补核（原记录不删除）")

    # ---- 第3日：顾客追加底面裂纹；封签留存可追加检查 ----
    disputes.add_issue(
        CASE, face="BOTTOM", defect="BOTTOM_CRACK",
        title="底面裂纹（第3日追加的具体差异）",
        statement="第3日我重新核对退货前资料，发现盒底也有一道裂纹，收货时即存在；第0日拍录项目只有六个面、"
                  "没拍底面，现申请对封存实物追加底面检查。",
        actor_id="u_lin", ts=domain.scn_ts(3, 10), day=3)
    cd = disputes.case_detail(CASE)
    i2 = next(i["id"] for i in cd["issues"] if i["face"] == "BOTTOM")
    disputes.approve_supplement(CASE, "BOTTOM", approver_id="u_chen",
                                reason="顾客第3日追加底面裂纹；封签留存协议允许追加检查未预料部位，批准授权开签补拍底面",
                                ts=domain.scn_ts(3, 10, 30), day=3)
    disputes.approve_supplement(CASE, "LID_EDGE", approver_id="u_chen",
                                reason="材料归错件复核要求对 BX-2026-0007 盒盖沿重新独立拍录",
                                ts=domain.scn_ts(3, 10, 40), day=3)
    blocked_sup = None
    try:
        disputes.execute_supplement(CASE, "INTERIOR", capturer_id="u_ver",
                                    ts=domain.scn_ts(3, 10, 50), day=3)
    except BusinessError as e:
        blocked_sup = {"code": e.code}
    s.check("未获批部位（内部）补核被 SUPPLEMENT_NOT_AUTHORIZED 拦截",
            blocked_sup is not None and blocked_sup["code"] == "SUPPLEMENT_NOT_AUTHORIZED", blocked_sup)
    disputes.execute_supplement(CASE, "BOTTOM", capturer_id="u_ver", defect="BOTTOM_CRACK",
                                title="补核·底面独立拍录（第3日授权开签）",
                                unknown_parts="仅拍底面；底面与盒壁衔接处部分可见",
                                ts=domain.scn_ts(3, 11), day=3)
    disputes.execute_supplement(CASE, "LID_EDGE", capturer_id="u_ver", defect="LID_CRACK",
                                title="补核·盒盖沿独立重拍（归错件复核要求）",
                                unknown_parts="盖沿内外侧可见；形成时间须结合交寄前资料与封签链认定",
                                ts=domain.scn_ts(3, 11, 20), day=3)
    cd = disputes.case_detail(CASE)
    sup_bottom = next(e for e in cd["evidence"] if e["face"] == "BOTTOM"
                      and e["evidence_class"] == "INDEPENDENT_VERIFY")
    sup_lid = next(e for e in cd["evidence"] if e["face"] == "LID_EDGE"
                   and e["evidence_class"] == "INDEPENDENT_VERIFY")
    s.check("第3日补核真实形成底面+盖沿两份独立核验资料（清晰、带件号、新哈希），并完成授权开签→重新封签",
            sup_bottom["quality"] == "CLEAR" and sup_lid["content_hash"] != ev_cross["content_hash"]
            and sup_bottom["cross_unit_duplicate"] == 0
            and any(x["action"] == "AUTHORIZED_OPEN" for x in disputes.batch_detail(BATCH)["custody_events"])
            and any(x["action"] == "RESEAL" for x in disputes.batch_detail(BATCH)["custody_events"]),
            {"bottom_hash": sup_bottom["content_hash"][:16], "lid_hash": sup_lid["content_hash"][:16]})
    disputes.respond_issue(
        i2, text="逐项回应底面争点：底面不在第0日获批六面项目内，仓检当日未观察底面；第3日经授权开签由核验岗"
                 "独立拍得底面裂纹，仓检不否认照片所见；裂纹形成时间请裁定员结合封签链与交寄前资料认定。",
        actor_id="u_wang", ts=domain.scn_ts(3, 14), day=3)
    s.log(domain.scn_ts(3, 14), "演示关键分叉：封签留存协议下第3日底面可追加检查并形成独立证据")

    # ---- 第4日：封存中擅自拆物 → 封签 BROKEN + 自动开 SEAL_DAMAGE 复核 ----
    tam = disputes.tamper_open(
        U7, actor_id="u_wang",
        detail="王仓担心盖沿判断对自己不利，第4日15:20 持钥匙擅自拆开 BX-2026-0007 补封封签查看，未走补核授权",
        ts=domain.scn_ts(4, 15, 20), day=4)
    drv_seal = tam["review_id"]
    seal07 = next(x for x in disputes.batch_detail(BATCH)["seals"] if x["unit_no"] == "BX-2026-0007")
    s.check("演示点④封存中擅自拆物：封签置 BROKEN、记录擅拆动作并自动开立 SEAL_DAMAGE 复核",
            seal07["status"] == "BROKEN" and seal07["break_actor_id"] == "u_wang"
            and disputes.get_review(drv_seal)["trigger"] == "SEAL_DAMAGE"
            and disputes.get_review(drv_seal)["status"] == "OPEN",
            {"seal": seal07["seal_no"], "review": drv_seal})
    disputes.seal_integrity_check(BATCH, actor_id="u_ver", ts=domain.scn_ts(5, 8, 30), day=5)

    # ---- 第5日：原经办冒充独立裁定员被拒 → 指派 jd01 → 顾客申请回避 → 改派 jd02 ----
    blocked_imp = None
    try:
        disputes.adjudicate_case(
            CASE, adjudicator_id="u_wang", decision="MERCHANT_LIABLE",
            reason="原仓检人试图直接以裁定员身份下结论（应被独立性守卫拒绝）",
            findings=[], award_fen=PRICE, ts=domain.scn_ts(5, 9), day=5, ruling_id="DRUL-BAD")
    except BusinessError as e:
        blocked_imp = {"code": e.code, "message": e.message}
    s.check("演示点②原经办冒充独立员：u_wang 裁定被 ADJUDICATOR_CONFLICT 403 拒绝且无裁定落库",
            blocked_imp is not None and blocked_imp["code"] == "ADJUDICATOR_CONFLICT"
            and not any(r["id"] == "DRUL-BAD" for r in disputes.case_detail(CASE)["rulings"]), blocked_imp)
    disputes.assign_adjudicator(CASE, "u_jd1", ts=domain.scn_ts(5, 9, 5))
    drv_rec = disputes.request_recusal(
        CASE, actor_id="u_lin",
        reason="演练设定：裁定员周正(jd01)与原仓检人王仓同属仓检班组、曾共同参与该批排班，顾客质疑其独立性，申请回避",
        ts=domain.scn_ts(5, 9, 10), day=5)["id"]
    disputes.resolve_review(
        drv_rec, reviewer_id="u_admin",
        impact="回避成立：jd01 尚未对本案作出任何裁定，不存在需保留或删除的原观点；改派与原经办无关联的裁定员吴衡(jd02)；"
               "在案证据、双方可复核范围与第5日常规裁定日不受影响。",
        resolution_note="管理员核对回避事由后批准回避并改派 jd02。",
        ts=domain.scn_ts(5, 9, 15))
    disputes.assign_adjudicator(CASE, "u_jd2", ts=domain.scn_ts(5, 9, 20))
    s.check("演示点之回避：ADJUDICATOR_RECUSAL 复核已 resolved 且说明影响，案件改派 jd02",
            disputes.get_review(drv_rec)["status"] == "RESOLVED"
            and disputes.case_detail(CASE)["adjudicator_id"] == "u_jd2")

    # ---- 第5日裁定前 15 分钟又收到新凭证（视频截帧，形成于交寄前）----
    ev_late = disputes.add_evidence(
        batch_id=BATCH, unit_id=U7, evidence_id="EV-SEAL-LATE-VIDEO", case_id=CASE, issue_id=I1,
        evidence_class="PRE_SHIPMENT", material_kind="VIDEO_STILL",
        title="交寄前盒盖裂纹视频截帧（裁定前新到凭证）", capturer_id="u_lin", capturer_name="林晓",
        captured_at=domain.scn_ts(-1, 20, 30), registered_at=domain.scn_ts(5, 9, 25),
        face="LID_EDGE", visible_faces=["LID_EDGE"], unknown_parts="视频仅截帧；完整视频未提交",
        quality="CLEAR", defect="LID_CRACK", source_ref="顾客交寄前视频", run_id=tag)
    s.check("演示点⑤裁定时新凭证：资料形成于第-1日但登记到达于第5日 09:25（裁定前）",
            ev_late["captured_at"] == domain.scn_ts(-1, 20, 30)
            and ev_late["created_at"] == domain.scn_ts(5, 9, 25),
            {"captured": ev_late["captured_at"], "registered": ev_late["created_at"]})

    scope = [pre1["id"], pre2["id"], ev_blur["id"], ev_top["id"], sup_lid["id"], sup_bottom["id"], ev_late["id"]]
    findings = [
        {"issue_id": I1, "verdict": "SUPPORTED",
         "reason": "交寄前两张带件号标记、哈希唯一且拍摄于交寄前的清晰资料已显示盖沿裂纹；第3日核验岗经授权独立重拍盖沿印证位置；"
                   "仓检模糊特写质量 BLURRY 不能证明裂纹为新鲜外力掰裂，顶面图只交有利角度、未覆盖裂纹部位；跨件同图已剔除。"
                   "顾客『收到时已有裂纹』主张有证据支持；仓检『顾客掰坏』仅为单方推断。",
         "evidence_ids": [pre1["id"], pre2["id"], sup_lid["id"]]},
        {"issue_id": i2, "verdict": "SUPPORTED",
         "reason": "第3日经批准授权开签、核验岗独立拍得底面裂纹，资料带件号/时间/可见面/哈希，且形成于第4日擅拆之前、封签链当时连续；"
                   "原仓检人回应未否认照片所见。第4日擅拆断封只影响断封后观察的证明力，不推翻第3日补核资料。",
         "evidence_ids": [sup_bottom["id"]]},
    ]
    late_handling = ("新凭证 EV-SEAL-LATE-VIDEO（交寄前视频截帧）于第5日裁定作出前到达登记；已登记并列入获准证据范围、"
                     "向原仓检人开放查阅；其内容与交寄前照片相互印证，予以采信；原仓检人如有相反材料可在复核/答复环节提出。")
    ruling_reason = (
        "依 BOX_DISPUTE_AGREEMENT_V1 对 BX-2026-0007（件号锁定）本次盒盖、底面两项争点作出裁定："
        "1) 证据分四类审查——双方自述不单独定事实；交寄前资料（PRE_SHIPMENT）与独立核验（INDEPENDENT_VERIFY）"
        "形成时间与件号链完整；仓检观察中的模糊图不能把裂纹认定为顾客掰坏，只交有利角度的顶面图不能覆盖争议部位，"
        "同图跨件材料哈希相同仅证明同内容、不能证明拍的是该件，已移出范围。"
        "2) 第3日底面追加主张仍在同一件、同一锁定金额内，不扩大到整单 10 件 79000 分。"
        "3) 第4日封签被原仓检人擅自拆毁，已开 SEAL_DAMAGE 复核并评估影响：断封前补核资料可采。"
        "4) 裁定给付以本件原实付 7900 分为限，经独立调整单办理；原订单 79000 分支付成功记录保留不改写。")
    ruling1 = disputes.adjudicate_case(
        CASE, adjudicator_id="u_jd2", decision="MERCHANT_LIABLE", reason=ruling_reason, findings=findings,
        award_fen=PRICE, evidence_scope_ids=scope, excluded_evidence_ids=[ev_cross["id"]],
        missing_evidence=[], late_handling=late_handling, ts=domain.scn_ts(5, 9, 40), day=5,
        ruling_id="DRUL-SEAL-V1",
        adjustment_proposal={"kind": "DISPUTE_MONEY_ADJUST", "amount_fen": PRICE,
                             "bearer": "MERCHANT", "clause": disputes.AGREEMENT_KEY})
    blocked_scope = None
    try:
        disputes.adjudicate_case(
            CASE, adjudicator_id="u_jd2", decision="MERCHANT_LIABLE", reason="超范围给付尝试" + "x" * 20,
            findings=findings, award_fen=PRICE + 1, evidence_scope_ids=scope,
            ts=domain.scn_ts(5, 9, 45), day=5, ruling_id="DRUL-BAD-SCOPE")
    except BusinessError as e:
        blocked_scope = {"code": e.code}
    cd = disputes.case_detail(CASE)
    cross_row = next(e for e in cd["evidence"] if e["id"] == ev_cross["id"])
    s.check("第5日裁定 V1：商家承担本件 7900 分；范围锁定件/金额；跨件图 EXCLUDED、获准资料 APPROVED",
            ruling1["version"] == 1 and ruling1["award_fen"] == 7900
            and ruling1["scope_unit_no"] == "BX-2026-0007" and ruling1["scope_amount_fen"] == 7900
            and cross_row["status"] == "EXCLUDED"
            and all(next(e for e in cd["evidence"] if e["id"] == eid)["approved"] == 1 for eid in scope),
            {"decision": ruling1["decision"], "award": ruling1["award_fen"]})
    s.check("超锁定金额（7901）裁定被 SCOPE_AMOUNT_LOCKED 拒绝，杜绝后问一项退整单",
            blocked_scope is not None and blocked_scope["code"] == "SCOPE_AMOUNT_LOCKED", blocked_scope)

    # 封签损坏复核的影响评估 + 裁定 V2（不删除 V1 原观点）
    ruling2 = disputes.adjudicate_case(
        CASE, adjudicator_id="u_jd2", decision="MERCHANT_LIABLE",
        reason=ruling_reason + " 复核补充：SEAL_DAMAGE 复核确认第4日擅拆发生在第3日补核之后，"
                               "V1 对封签链影响的认定成立；本 V2 维持结论与金额，完整保留 V1 观点与版本链。",
        findings=findings, award_fen=PRICE, evidence_scope_ids=scope,
        excluded_evidence_ids=[ev_cross["id"]], late_handling=late_handling,
        ts=domain.scn_ts(5, 10), day=5, ruling_id="DRUL-SEAL-V2")
    disputes.resolve_review(
        drv_seal, reviewer_id="u_jd2",
        impact="第4日擅自拆封使 BX-2026-0007 封签断裂：第4日后的未经授权观察不能单独证明封存原状；"
               "但第3日底面/盖沿补核形成于断封之前，哈希与事件链完整，V1 已据此认定；复核不删除 V1，"
               "另出 V2 说明影响，结论与 7900 分金额不变。",
        resolution_note="裁定员结合封签事件链与补核时间线完成复核。",
        ts=domain.scn_ts(5, 10, 10), original_ruling_id="DRUL-SEAL-V1", new_ruling_id="DRUL-SEAL-V2")
    cd = disputes.case_detail(CASE)
    seal_review = next(r for r in cd["reviews"] if r["id"] == drv_seal)
    s.check("复核不删除原观点：裁定保留 V1、V2 两版本（V2 supersedes V1），封签复核已关联两版本",
            [r["id"] for r in cd["rulings"]] == ["DRUL-SEAL-V1", "DRUL-SEAL-V2"]
            and cd["rulings"][1]["supersedes_id"] == "DRUL-SEAL-V1"
            and seal_review["status"] == "RESOLVED"
            and seal_review["original_ruling_id"] == "DRUL-SEAL-V1"
            and seal_review["new_ruling_id"] == "DRUL-SEAL-V2",
            {"ruling_versions": [(r["id"], r["version"]) for r in cd["rulings"]],
             "seal_review": {k: seal_review[k] for k in ("status", "original_ruling_id", "new_ruling_id")}})

    # ---- 顾客答复 ----
    disputes.customer_reply(CASE, actor_id="u_lin", reply="ACCEPT",
                           note="接受裁定：盒盖与底面裂纹获认定，同意本件 79 元争议款经独立调整退还。",
                           ts=domain.scn_ts(5, 10, 30))
    blocked_reply = None
    try:
        disputes.customer_reply(CASE, actor_id="u_he", reply="ACCEPT", ts=domain.scn_ts(5, 10, 31))
    except BusinessError as e:
        blocked_reply = {"code": e.code}
    s.check("顾客答复由本人作出；无关顾客 u_he 代答复被 NOT_OWNER 拒绝",
            blocked_reply is not None and blocked_reply["code"] == "NOT_OWNER", blocked_reply)
    cd = disputes.case_detail(CASE)
    s.check("顾客已答复 ACCEPT 并附意见", cd["customer_reply"] == "ACCEPT" and cd["customer_reply_note"],
            {"reply": cd["customer_reply"]})

    # ---- 独立调整单：客服批准 → 财务执行真实出款（不碰原支付记录）----
    adj_pack = disputes.create_case_adjustment(
        CASE, actor_id="u_jd2", reason="依 DRUL-SEAL-V2 裁定办理 BX-2026-0007 争议款 7900 分")
    adj_id = adj_pack["adjustment"]["id"]
    domain.review_adjustment(adj_id, "APPROVE", "u_chen",
                             "客服核对裁定范围与获准证据，批准独立争议调整 7900 分", domain.scn_ts(5, 13))
    execd = domain.execute_adjustment(adj_id, "u_qian", domain.scn_ts(5, 14))
    cd = disputes.case_detail(CASE)
    adj_refund = [r for r in cd["adjustment"]["refunds"]]
    money_adj = _money_for_adjustment(adj_id)
    purchase_rows = _money_rows_for_key(f"MONEY:PURCHASE:{ORDER}")
    s.check("独立调整单审批→执行：生成 7900 分调整退款且 SUCCESS，钱账唯一付给 u_lin，案件 SETTLED",
            cd["adjustment"]["status"] == "EXECUTED" and len(adj_refund) == 1
            and adj_refund[0]["amount_fen"] == 7900 and adj_refund[0]["status"] == "SUCCESS"
            and money_adj == [{"amount": 7900, "payer": "u_lin"}] and cd["status"] == "SETTLED",
            {"adjustment": adj_id, "result": execd["result"], "money": money_adj})
    s.check("原订单支付成功记录原样保留：PURCHASE 钱账仍只有一笔 79000 分 IN，未被改写/冲销",
            purchase_rows == [{"direction": "IN", "amount": 79000}], purchase_rows)
    out_rows = _money_rows_for_keys([f"MONEY:REFUND:{rf9['id']}", f"MONEY:ADJUST:{adj_id}"])
    total_out = sum(r["amount"] for r in out_rows)
    s.check("10 件订单钱账闭环：普通退款 71100 + 争议调整 7900 = 79000（=原实付），且不自动退整单争议额",
            out_rows == [{"direction": "OUT", "amount": 71100}, {"direction": "OUT", "amount": 7900}]
            and total_out == 79000, {"out_rows": out_rows, "total_out": total_out})

    # ---- 裁定与复核全部结束后，封签批次第5日释放；占用真实核算 = 50 件日 ----
    rel = disputes.release_batch(BATCH, actor_id="u_li",
                                 release_to="获准处理方（演练：收纳盒合规处置与再利用）",
                                 ts=domain.scn_ts(5, 15), day=5)
    occ = rel["occupancy"]
    s.check("选定封签协议占用核算：10 件 × (第5日−第0日) = 50 件日；每件 5 件日",
            occ["total_item_days"] == 50 and all(u["item_days"] == 5 for u in occ["per_unit"]),
            {"total_item_days": occ["total_item_days"], "per_unit": [(u["unit_no"], u["item_days"]) for u in occ["per_unit"]]})
    s.check("释放后批次 CLOSED、10 件均 RELEASED、10 枚封签 RELEASED",
            rel["status"] == "CLOSED" and all(u["custody_status"] == "RELEASED" for u in rel["units"])
            and all(x["status"] == "RELEASED" for x in rel["seals"]), {"status": rel["status"]})

    # ---- PII 与访问控制：无关顾客 403；财务看脱敏标签；本人看全量 ----
    he_actor = Actor(id="u_he", username="he", name="何雨", role="customer")
    forbidden = None
    try:
        disputes.batch_detail(BATCH, he_actor)
    except BusinessError as e:
        forbidden = e.code
    fin_view = disputes.batch_detail(BATCH, Actor(id="u_qian", username="fin01", name="钱进", role="finance"))
    lin_view = disputes.batch_detail(BATCH, Actor(id="u_lin", username="lin", name="林晓", role="customer"))
    art_forbidden = None
    try:
        disputes.artifact_access_path(ev_blur["id"], he_actor)
    except BusinessError as e:
        art_forbidden = e.code
    art_ok = disputes.artifact_access_path(ev_blur["id"],
                                           Actor(id="u_lin", username="lin", name="林晓", role="customer"))
    s.check("寄件标签 PII：无关顾客 u_he 看批次/材料均 DISPUTE_FORBIDDEN(403)",
            forbidden == "DISPUTE_FORBIDDEN" and art_forbidden == "DISPUTE_FORBIDDEN",
            {"batch": forbidden, "artifact": art_forbidden})
    s.check("标签按角色脱敏：财务只见掩码电话/地址且 pii_full=False；本案顾客林晓见全量",
            fin_view["label"]["pii_full"] is False and "****" in fin_view["label"]["sender_phone"]
            and "****" in fin_view["label"]["sender_address"]
            and lin_view["label"]["pii_full"] is True and lin_view["label"]["sender_phone"] == "13800138000"
            and art_ok.exists(), {"finance_label": fin_view["label"], "lin_full": lin_view["label"]["pii_full"]})

    rb = domain.reconcile()
    s.check("全剧本结束后全局对账通过", rb["ok"], [c for c in rb["checks"] if not c["ok"]][:5])
    final = {"batch": BATCH, "protocol": disputes.PROTOCOL_SEAL, "case": CASE,
             "rulings": ["DRUL-SEAL-V1", "DRUL-SEAL-V2"], "adjustment_id": adj_id,
             "dispute_award_fen": PRICE, "normal_refund_fen": 71100,
             "occupancy_item_days": occ["total_item_days"], "work_minutes": occ["total_routine_work_minutes"],
             "reviews": {"misassign": drv_mis["id"], "seal_damage": drv_seal, "recusal": drv_rec},
             "evidence_count": len(rel["evidence"]), "reconcile_ok": rb["ok"]}
    s.log(domain.scn_ts(5, 16), "封签留存五日推演完成：结论、可复核范围与商家缺证/责任承担均有真实材料与钱账依据", final)
    return s.result(final)


def _money_rows_for_key(key: str) -> list[dict[str, Any]]:
    with db.txn() as conn:
        rows = conn.execute("SELECT direction, amount_fen FROM money_ledger WHERE idempotency_key=?", (key,)).fetchall()
        return [{"direction": r["direction"], "amount": r["amount_fen"]} for r in rows]


def _money_rows_for_keys(keys: list[str]) -> list[dict[str, Any]]:
    if not keys:
        return []
    ph = ",".join("?" for _ in keys)
    with db.txn() as conn:
        rows = conn.execute(
            f"SELECT direction, amount_fen FROM money_ledger WHERE idempotency_key IN ({ph}) ORDER BY id", keys).fetchall()
        return [{"direction": r["direction"], "amount": r["amount_fen"]} for r in rows]


# ================================================================ 12. 收纳盒争议 · 证据包协议缺底面（对照办法，商家承担缺证风险）

def scenario_box_package_missing() -> dict[str, Any]:
    tag = "box-package"
    purge_tag(tag)
    s = Script(tag, "收纳盒争议对照：证据包第1日释放后第3日发现底面缺证，商家按约承担",
                "同一十日样例改用商家认可的第二种保全办法 EVIDENCE_PACKAGE_V1：拍录岗/核验岗逐件依次操作、"
                "每件两岗5分钟（合计50分钟），按获批六面制作证据包；第1日未核完第10件时整批释放被拦截，"
                "齐全后当日转出（占10件日）。第3日顾客提出底面裂纹，当时拍录项目无底面且实物已不可追回；"
                "拿别件图顶替被同图哈希守卫拒绝；列缺证并按约定由商家承担 7900 分，走独立调整单付款。")
    BATCH = "DBX-PKG-10"
    ORDER = "O-BOX-PKG-10"
    SKU = "P-BOX-PKG-10"
    PRICE = 7900
    U7 = f"U-{BATCH}-07"
    CASE = "DC-PKG-07"
    I1 = "DI-PKG-I1-BOTTOM"
    label = {"sender_name": "何雨", "sender_phone": "13900139000",
             "sender_address": "杭州市西湖区演练路99号2栋101室"}
    t0 = domain.scn_ts(0, 9)

    disputes.create_box_batch(
        batch_id=BATCH, protocol=disputes.PROTOCOL_PACKAGE, customer_id="u_he", label=label,
        price_fen=PRICE, unit_count=10, anchor_ts=t0, received_ts=t0, order_id=ORDER,
        sku_key=SKU, run_id=tag)
    s.log(t0, "第0日 10 件收到，采用证据包保全协议（获批拍录项目为标准六面，不含底面）")

    # 第0日拍录岗逐件六面 + 3 分钟/件拍录工时
    for i in range(1, 11):
        uid = f"U-{BATCH}-{i:02d}"
        uno = f"PKG-BX-{i:04d}"
        for fi, face in enumerate(disputes.STANDARD_PLAN):
            disputes.add_evidence(
                batch_id=BATCH, unit_id=uid, evidence_id=f"EV-PKG-{i:02d}-{face}",
                evidence_class="WAREHOUSE_OBSERVATION",
                title=f"证据包拍录 {uno} · {disputes.FACES[face]['label']}", capturer_id="u_cap",
                capturer_name="赵拍", captured_at=domain.scn_ts(0, 13 + fi // 3, fi % 3 * 12 + i),
                day=0, face=face, visible_faces=[face],
                unknown_parts="证据包仅覆盖获批六面；底面为未预料部位", quality="CLEAR", run_id=tag)
        disputes.log_custody(batch_id=BATCH, unit_id=uid, action="CAPTURE", actor_id="u_cap",
                            post="CAPTURE_POST", work_minutes=3, ts=domain.scn_ts(0, 14), day=0,
                            note="拍录岗逐件拍录（3分钟/件）", run_id=tag)

    # 第1日核验岗逐件确认证据包；先只确认 1..9，第10件未核
    for i in range(1, 10):
        disputes.confirm_package_unit(batch_id=BATCH, unit_id=f"U-{BATCH}-{i:02d}", verifier_id="u_ver",
                                     ts=domain.scn_ts(1, 9, i), day=1)
    blocked_release = None
    try:
        disputes.release_batch(BATCH, actor_id="u_wang",
                               release_to="获准处理方（演练：退货处置合作方）",
                               ts=domain.scn_ts(1, 9, 40), day=1)
    except BusinessError as e:
        blocked_release = {"code": e.code, "extra": e.extra}
    s.check("未核完一件不能把整批先放走：第10件未确认时整批释放被 BATCH_NOT_FULLY_CHECKED 拦截",
            blocked_release is not None and blocked_release["code"] == "BATCH_NOT_FULLY_CHECKED"
            and "PKG-BX-0010" in str(blocked_release.get("extra")), blocked_release)
    disputes.confirm_package_unit(batch_id=BATCH, unit_id=f"U-{BATCH}-10", verifier_id="u_ver",
                                 ts=domain.scn_ts(1, 10), day=1)
    rel = disputes.release_batch(BATCH, actor_id="u_wang",
                                 release_to="获准处理方（演练：退货处置合作方）",
                                 ts=domain.scn_ts(1, 10, 30), day=1)
    occ = rel["occupancy"]
    s.check("证据包协议占用核算：10 件 × (第1日−第0日) = 10 件日；两岗工时合计 50 分钟",
            occ["total_item_days"] == 10 and occ["total_routine_work_minutes"] == 50
            and all(u["custody_status"] == "RELEASED" and u["released_day"] == 1 for u in rel["units"]),
            {"item_days": occ["total_item_days"], "work_minutes": occ["total_routine_work_minutes"]})
    s.log(domain.scn_ts(1, 10, 30), "证据包齐全确认后实物第1日获准转出；积压降低，但未拍角度已无法补")

    # 第3日顾客提出底面裂纹 → 列缺证
    disputes.register_case(
        case_id=CASE, batch_id=BATCH, unit_id=U7, customer_id="u_he",
        original_inspector_id="u_wang", locked_amount_fen=PRICE,
        claim_summary="PKG-BX-0007 第3日提出底面裂纹；证据包无底面且实物已释放不可追回",
        issue={"id": I1, "face": "BOTTOM", "defect": "BOTTOM_CRACK",
               "title": "底面裂纹：证据包当时未拍底面",
               "statement": "第3日我发现盒底有裂纹、收货时就有；第0日获批拍录只有六个面没有底面，"
                            "证据包确认齐全后实物第1日已转给处理方，我无法再让你们补拍底面。"},
        ts=domain.scn_ts(3, 9), day=3, run_id=tag)
    missing = disputes.list_missing_faces(CASE)
    s.check("系统列出底面缺证：该件无任何获准/非跨件底面资料",
            any(m["face"] == "BOTTOM" for m in missing), missing)

    # 拿别件（PKG-BX-0002 的背面图）冒充本件底面 → 同图哈希守卫拒绝
    blocked_sub = None
    try:
        disputes.submit_substitute_evidence(
            batch_id=BATCH, unit_id=U7, target_face="BOTTOM",
            copy_from_evidence_id="EV-PKG-02-BACK", actor_id="u_wang",
            ts=domain.scn_ts(3, 9, 20), day=3)
    except BusinessError as e:
        blocked_sub = {"code": e.code, "message": e.message}
    bottom_rows = [e for e in disputes.batch_detail(BATCH)["evidence"]
                   if e["unit_id"] == U7 and e["face"] == "BOTTOM"]
    s.check("禁止拿别件底图/资料补缺证：跨件复制被 CROSS_UNIT_HASH 拒绝且未产生新资料",
            blocked_sub is not None and blocked_sub["code"] == "CROSS_UNIT_HASH" and len(bottom_rows) == 0,
            blocked_sub)

    # 原仓检人逐项回应（如实说明包范围与释放事实）
    disputes.respond_issue(
        I1, text="逐项回应底面争点：第0日证据包按获批六面制作，确实未包含底面；核验确认齐全后实物已于第1日"
                 "按流程释放到获准处理方，现无法追回补拍底面；仓检不拿别件图片顶替。",
        actor_id="u_wang", ts=domain.scn_ts(3, 9, 40), day=3)

    # 独立裁定：缺证风险依约定由自行释放实物的商家承担
    ruling = disputes.adjudicate_case(
        CASE, adjudicator_id="u_jd2", decision="MISSING_EVIDENCE_MERCHANT_BEAR",
        reason="依 BOX_DISPUTE_AGREEMENT_V1 与商家明示约定：本批次采用证据包保全办法，获批拍录项目未含底面，"
               "商家在逐件确认齐全后于第1日自行把 PKG-BX-0007 实物释放至获准处理方；第3日顾客提出底面裂纹时，"
               "底面资料缺失且实物不可追回，属于商家选择保全组织与释放行为造成的举证不能。哈希守卫已拒绝以别件资料顶替；"
               "不强迫顾客证明其客观上不可能取得的证据。裁定在锁定件 PKG-BX-0007、锁定金额 7900 分内由商家承担，"
               "经独立调整单付款；不因此自动退整单 79000 分，原支付记录保留。",
        findings=[{"issue_id": I1, "verdict": "MISSING",
                   "reason": "底面无在案资料且实物已释放不可补核；缺证责任依约定归于释放实物的商家"}],
        award_fen=PRICE, evidence_scope_ids=[], excluded_evidence_ids=[],
        missing_evidence=[{"issue_id": I1, "face": "BOTTOM", "face_label": "底面",
                           "reason": "获批拍录项目未含底面 + 实物第1日已释放不可追回", "bearer": "MERCHANT",
                           "basis": disputes.AGREEMENT_KEY + " 保全协议缺证风险条款"}],
        ts=domain.scn_ts(3, 10), day=3, ruling_id="DRUL-PKG-V1",
        adjustment_proposal={"kind": "DISPUTE_MONEY_ADJUST", "amount_fen": PRICE, "bearer": "MERCHANT"})
    s.check("包协议裁定为 MISSING_EVIDENCE_MERCHANT_BEAR，金额锁定 7900（非整单 79000）",
            ruling["decision"] == "MISSING_EVIDENCE_MERCHANT_BEAR" and ruling["award_fen"] == 7900
            and ruling["missing_evidence"][0]["bearer"] == "MERCHANT", ruling)

    adj_pack = disputes.create_case_adjustment(CASE, actor_id="u_jd2",
                                               reason="依 DRUL-PKG-V1 缺证约定承担 PKG-BX-0007 争议款 7900")
    adj_id = adj_pack["adjustment"]["id"]
    domain.review_adjustment(adj_id, "APPROVE", "u_chen", "缺证责任与金额符合明示约定，批准调整",
                             domain.scn_ts(3, 11))
    domain.execute_adjustment(adj_id, "u_qian", domain.scn_ts(3, 11, 30))
    disputes.customer_reply(CASE, actor_id="u_he", reply="ACCEPT",
                            note="理解证据包已释放无法补拍，接受按约定由商家承担本件 79 元。",
                            ts=domain.scn_ts(3, 12))
    cd = disputes.case_detail(CASE)
    money_adj = _money_for_adjustment(adj_id)
    purchase = _money_rows_for_key(f"MONEY:PURCHASE:{ORDER}")
    s.check("缺证商家承担落地：调整退款 7900 SUCCESS 付给 u_he、钱账唯一、案件 SETTLED、顾客已答复",
            cd["status"] == "SETTLED" and cd["customer_reply"] == "ACCEPT"
            and money_adj == [{"amount": 7900, "payer": "u_he"}]
            and cd["adjustment"]["refunds"][0]["status"] == "SUCCESS",
            {"money": money_adj, "status": cd["status"]})
    s.check("原订单 79000 支付成功记录保留；本案仅就锁定件调整 7900，未自动退整单",
            purchase == [{"direction": "IN", "amount": 79000}])

    cmp = disputes.protocol_compare()
    s.check("两种保全协议对照数字与题目样例一致：封签 50 件日 / 证据包 10 件日，工时均 50 分钟",
            cmp["seal_retain"]["sample_item_days"] == 50 and cmp["evidence_package"]["sample_item_days"] == 10
            and cmp["seal_retain"]["sample_work_minutes"] == 50
            and cmp["chosen_protocol"] == disputes.PROTOCOL_SEAL,
            {"seal_days": cmp["seal_retain"]["sample_item_days"], "pkg_days": cmp["evidence_package"]["sample_item_days"]})
    rb = domain.reconcile()
    s.check("对照剧本结束后全局对账通过", rb["ok"], [c for c in rb["checks"] if not c["ok"]][:5])
    final = {"batch": BATCH, "protocol": disputes.PROTOCOL_PACKAGE, "case": CASE,
             "ruling": "DRUL-PKG-V1", "adjustment_id": adj_id, "merchant_bear_fen": PRICE,
             "occupancy_item_days": occ["total_item_days"], "work_minutes": occ["total_routine_work_minutes"],
             "missing_face": "BOTTOM", "substitution_blocked": blocked_sub is not None,
             "batch_release_guard_blocked": blocked_release is not None, "reconcile_ok": rb["ok"]}
    s.log(domain.scn_ts(3, 12), "证据包对照推演完成：缺证清单、跨件顶替拦截与商家承担风险均有真实依据", final)
    return s.result(final)


RUNNERS: dict[str, Callable[[], dict[str, Any]]] = {
    "canonical-five-days": scenario_canonical,
    "short-pack": scenario_short_pack,
    "wrong-extra": scenario_wrong_extra,
    "duplicate-unit": scenario_duplicate_unit,
    "cancel-race": scenario_cancel_race,
    "last-unit-race": scenario_last_unit_race,
    "payment-lost": scenario_payment_lost,
    "miscount-stock": scenario_miscount,
    "post-exchange-adjust": scenario_post_exchange_adjust,
    "stockout-choice": scenario_stockout_choice,
    "box-dispute-seal": scenario_box_dispute_seal,
    "box-package-missing": scenario_box_package_missing,
}

META = {
    "canonical-five-days": ("经典五日样例（批准即预留）", "A/B/C/D 五日时间线完整演算"),
    "short-pack": ("拆包少件 · 合格只退50", "两件各50，少1件，非原经办复核"),
    "wrong-extra": ("错物 / 多塞一件独立核查", "规格不符不混库存，额外物不退款"),
    "duplicate-unit": ("跨申请重复退同物", "具体件唯一占用 + 释放后恢复"),
    "cancel-race": ("撤销与收货同刻竞争", "8 轮真实线程并发，唯一生效"),
    "last-unit-race": ("旧库存页抢末件", "并发购买只有一人取得"),
    "payment-lost": ("支付回执丢失", "按原退款号查询，幂等不重退"),
    "miscount-stock": ("退件误计销售库存", "错误调整拦截 + 获批再上架"),
    "post-exchange-adjust": ("换货后又请求退钱", "直接退款被拒，获准调整付款"),
    "stockout-choice": ("缺货：等补货或改退款", "顾客明确选择的两条路径"),
    "box-dispute-seal": ("收纳盒争议·封签留存五日全链路",
                         "10件50件日+50分钟；有利角度/模糊图/同图跨件/冒充裁定/擅拆/裁定前新凭证/回避/补核/裁定/答复/调整款"),
    "box-package-missing": ("收纳盒争议·证据包缺底面商家承担",
                            "包协议10件日+50分钟；整批未核完不放行；第3日底面缺证、跨件顶替被拒、按约商家承担79元"),
}


def run(key: str) -> dict[str, Any]:
    if key not in RUNNERS:
        raise KeyError(f"未知剧本: {key}")
    started = db.now_iso()
    try:
        result = RUNNERS[key]()
        ok = bool(result.get("ok"))
        error = None
    except Exception as exc:  # 剧本失败也要落库并把 traceback 带回，便于演练页/验证定位
        ok = False
        error = f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}"
        result = {"key": key, "title": META[key][0], "ok": False, "trace": [], "checks": [], "final": {}, "error": error}
    finished = db.now_iso()
    with db.txn() as conn:
        conn.execute(
            "INSERT INTO drill_runs(id,scenario_key,started_at,finished_at,ok,trace,checks,summary)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (db.new_id("DR") if hasattr(db, "new_id") else domain.new_id("DR"), key, started, finished, 1 if ok else 0,
             json.dumps(result.get("trace", []), ensure_ascii=False),
             json.dumps(result.get("checks", []), ensure_ascii=False),
             json.dumps({"final": result.get("final", {}), "error": result.get("error")}, ensure_ascii=False)),
        )
    return result


def run_all() -> list[dict[str, Any]]:
    summaries = []
    for key in SCENARIO_KEYS:
        r = run(key)
        summaries.append({"key": key, "title": META[key][0], "ok": r.get("ok"),
                          "checks_passed": sum(1 for c in r.get("checks", []) if c["ok"]),
                          "checks_total": len(r.get("checks", [])), "error": r.get("error")})
    return summaries


def list_runs(limit: int = 20) -> list[dict[str, Any]]:
    with db.txn() as conn:
        rows = conn.execute("SELECT id,scenario_key,started_at,finished_at,ok,summary FROM drill_runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return db.rows_to_dicts(rows)
