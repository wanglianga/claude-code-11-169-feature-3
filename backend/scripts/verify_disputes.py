#!/usr/bin/env python3
"""退货争议与材料保全子系统的真实 HTTP 验证。

前置：后端已启动（默认 http://127.0.0.1:8000），例如：
    cd backend && .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
然后：
    .venv/bin/python scripts/verify_disputes.py [BASE_URL]

覆盖：两个争议剧本经 HTTP 运行后的最终状态、批次/案件/裁定/复核/材料数据、
SVG 产物令牌访问、PII 标签脱敏与无关用户 403、角色分离、独立调整单钱款。
"""
import sys

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
PW = "demo123"
failures: list[str] = []


def check(name: str, ok: bool, detail=""):
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {'' if ok else detail}")
    if not ok:
        failures.append(f"{name}: {detail}")


def login(c: httpx.Client, username: str) -> str:
    r = c.post(f"{BASE}/api/auth/login", json={"username": username, "password": PW})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def H(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def main() -> int:
    with httpx.Client(timeout=120) as c:
        admin = H(login(c, "admin"))
        lin = H(login(c, "lin"))
        he = H(login(c, "he"))
        fin = H(login(c, "fin01"))
        wh = H(login(c, "wh01"))
        jd = H(login(c, "jd02"))
        cap = H(login(c, "cap01"))
        ver = H(login(c, "ver01"))

        r = c.get(f"{BASE}/api/disputes/meta", headers=admin)
        meta = r.json()
        check("争议元信息 200 且约定/四分类/选定协议齐全",
              r.status_code == 200 and meta["agreement_key"] == "BOX_DISPUTE_AGREEMENT_V1"
              and meta["chosen_protocol"] == "SEAL_RETAIN_V1"
              and set(meta["evidence_classes"]) == {"PARTY_STATEMENT", "PRE_SHIPMENT",
                                                    "WAREHOUSE_OBSERVATION", "INDEPENDENT_VERIFY"},
              r.text[:200])
        cmp = c.get(f"{BASE}/api/disputes/protocol-compare", headers=admin).json()
        check("协议对照数字 封签50件日/包10件日/工时50",
              cmp["seal_retain"]["sample_item_days"] == 50
              and cmp["evidence_package"]["sample_item_days"] == 10
              and cmp["seal_retain"]["sample_work_minutes"] == 50, str(cmp)[:200])

        # 经 HTTP 运行两个争议剧本（与演练中心同一端点）
        for key in ("box-dispute-seal", "box-package-missing"):
            r = c.post(f"{BASE}/api/drill/run/{key}", headers=admin)
            body = r.json()
            check(f"HTTP 运行剧本 {key} 全部断言通过", r.status_code == 200 and body.get("ok") is True,
                  body.get("error") or str([x for x in body.get("checks", []) if not x["ok"]])[:400])

        # 批次列表的顾客隔离
        lin_batches = {b["id"]: b for b in c.get(f"{BASE}/api/disputes/batches", headers=lin).json()}
        he_batches = {b["id"]: b for b in c.get(f"{BASE}/api/disputes/batches", headers=he).json()}
        check("顾客批次隔离：lin 见封签批次、he 见包批次",
              "DBX-SEAL-10" in lin_batches and "DBX-PKG-10" not in lin_batches
              and "DBX-PKG-10" in he_batches and "DBX-SEAL-10" not in he_batches,
              f"lin={list(lin_batches)} he={list(he_batches)}")
        check("列表占用汇总：封签 50 件日/50 分钟",
              lin_batches["DBX-SEAL-10"]["total_item_days"] == 50
              and lin_batches["DBX-SEAL-10"]["work_minutes"] == 50, str(lin_batches["DBX-SEAL-10"]))

        # 封签批次详情 + PII
        r = c.get(f"{BASE}/api/disputes/batches/DBX-SEAL-10", headers=lin)
        bd = r.json()
        check("lin 查看封签批次 200，10 件/10 封签/占用50",
              r.status_code == 200 and len(bd["units"]) == 10 and len(bd["seals"]) == 10
              and bd["occupancy"]["total_item_days"] == 50
              and bd["status"] == "CLOSED", r.text[:300])
        check("本人可见完整寄件标签", bd["label"]["pii_full"] is True
              and bd["label"]["sender_phone"] == "13800138000"
              and "浦东新区" in bd["label"]["sender_address"], str(bd["label"]))
        r = c.get(f"{BASE}/api/disputes/batches/DBX-SEAL-10", headers=he)
        check("无关顾客 he 查看批次 403 DISPUTE_FORBIDDEN",
              r.status_code == 403 and r.json().get("code") == "DISPUTE_FORBIDDEN", r.text[:200])
        r = c.get(f"{BASE}/api/disputes/batches/DBX-SEAL-10", headers=fin)
        lab = r.json()["label"]
        check("财务看标签脱敏（电话/地址 ****，pii_full=False）",
              r.status_code == 200 and lab["pii_full"] is False and "****" in lab["sender_phone"]
              and "****" in lab["sender_address"], str(lab))

        # 案件：两争点、两裁定版本、三复核、调整单
        r = c.get(f"{BASE}/api/disputes/cases/DC-BOX-SEAL-07", headers=lin)
        case = r.json()
        check("封签案件：2 争点 / 2 裁定版本 / 3 复核 / SETTLED",
              r.status_code == 200 and len(case["issues"]) == 2 and len(case["rulings"]) == 2
              and len(case["reviews"]) == 3 and case["status"] == "SETTLED"
              and case["customer_reply"] == "ACCEPT",
              f"issues={len(case['issues'])} rulings={len(case['rulings'])} reviews={len(case['reviews'])} status={case['status']}")
        v2 = case["rulings"][-1]
        check("V2 裁定锁定本件 7900、理由充分、获准证据含新凭证",
              v2["id"] == "DRUL-SEAL-V2" and v2["award_fen"] == 7900
              and v2["scope_unit_no"] == "BX-2026-0007" and len(v2["reason"]) > 100
              and "EV-SEAL-LATE-VIDEO" in v2["evidence_scope_ids"]
              and "EV-SEAL-WH-CROSS" in v2["excluded_evidence_ids"], str(v2)[:300])
        triggers = {rv["trigger"]: rv["status"] for rv in case["reviews"]}
        check("三类复核齐备且均 resolved（回避/封签损坏/归错件）",
              triggers == {"MATERIAL_MISASSIGN": "RESOLVED", "SEAL_DAMAGE": "RESOLVED",
                           "ADJUDICATOR_RECUSAL": "RESOLVED"}, str(triggers))
        check("案件关联独立调整单 EXECUTED 且退款 7900 SUCCESS",
              case["adjustment"] and case["adjustment"]["status"] == "EXECUTED"
              and case["adjustment"]["refunds"][0]["amount_fen"] == 7900
              and case["adjustment"]["refunds"][0]["status"] == "SUCCESS", str(case.get("adjustment"))[:300])

        # 包协议案件：缺证裁定 + 商家承担
        pkg = c.get(f"{BASE}/api/disputes/cases/DC-PKG-07", headers=he).json()
        check("包案件：MISSING_EVIDENCE_MERCHANT_BEAR 7900、缺底面清单、SETTLED",
              pkg["rulings"][-1]["decision"] == "MISSING_EVIDENCE_MERCHANT_BEAR"
              and pkg["rulings"][-1]["award_fen"] == 7900
              and pkg["rulings"][-1]["missing_evidence"][0]["face"] == "BOTTOM"
              and pkg["status"] == "SETTLED", str(pkg["rulings"][-1])[:300])

        # SVG 材料文件鉴权与内容
        blur = next(e for e in bd["evidence"] if e["id"] == "EV-SEAL-WH-BLUR")
        url = f"{BASE}/api/disputes/artifacts/{blur['id']}/file"
        r = c.get(url)
        check("材料文件无令牌 401", r.status_code == 401, str(r.status_code))
        r = c.get(url, headers=H(he and login(c, "he")))
        check("材料文件对无关顾客 403", r.status_code == 403 and r.json().get("code") == "DISPUTE_FORBIDDEN",
              f"{r.status_code} {r.text[:120]}")
        r = c.get(f"{url}?token={lin['Authorization'].split(' ',1)[1]}")
        check("材料文件凭 query token 200 返回 SVG 且带件号/模糊标记",
              r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")
              and b"BX-2026-0007" in r.content and "模糊".encode() in r.content,
              f"{r.status_code} ctype={r.headers.get('content-type')} len={len(r.content)}")
        # 同图跨件材料哈希一致
        cross = next(e for e in bd["evidence"] if e["id"] == "EV-SEAL-WH-CROSS")
        src03 = next(e for e in bd["evidence"] if e["id"] == "EV-SEAL-03-LID_EDGE")
        check("同图跨件哈希相同且均被标记",
              cross["content_hash"] == src03["content_hash"]
              and cross["cross_unit_duplicate"] == 1 and src03["cross_unit_duplicate"] == 1)

        # 角色分离：原仓管不能裁定；顾客不能拍录；拍录岗可访问元信息（写动作在剧本已覆盖）
        r = c.post(f"{BASE}/api/disputes/cases/DC-BOX-SEAL-07/adjudicate", headers=wh, json={
            "decision": "MERCHANT_LIABLE", "reason": "越权" + "x" * 20, "findings": [], "award_fen": 7900})
        check("wh01 调用裁定端点 403（角色分离）", r.status_code == 403, str(r.status_code))
        r = c.post(f"{BASE}/api/disputes/units/U-DBX-SEAL-01/capture", headers=lin, json={"face": "FRONT"})
        check("顾客调用拍录端点 403", r.status_code == 403, str(r.status_code))
        r = c.get(f"{BASE}/api/disputes/batches/DBX-SEAL-10", headers=cap)
        check("拍录岗 cap01 可查看批次材料", r.status_code == 200, str(r.status_code))
        r = c.get(f"{BASE}/api/disputes/batches/DBX-SEAL-10", headers=ver)
        check("核验岗 ver01 可查看批次材料", r.status_code == 200, str(r.status_code))
        r = c.get(f"{BASE}/api/disputes/batches/DBX-SEAL-10", headers=jd)
        check("裁定员 jd02 可查看批次材料", r.status_code == 200, str(r.status_code))

        # 全局对账
        rep = c.get(f"{BASE}/api/ops/reconcile", headers=admin).json()
        check("全局对账通过", rep.get("ok") is True,
              str([x for x in rep.get("checks", []) if not x["ok"]])[:400])

    print("\n" + "=" * 60)
    if failures:
        print(f"DISPUTE_VERIFY_FAILED: {len(failures)} 项失败")
        for f in failures:
            print(" -", f)
        return 1
    print("DISPUTE_VERIFY_OK: 退货争议与材料保全 HTTP 验证全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
