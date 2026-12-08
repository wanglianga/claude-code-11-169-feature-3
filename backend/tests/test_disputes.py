"""退货争议与材料保全（BOX_DISPUTE_AGREEMENT_V1）专项测试。

覆盖：
- 两个新剧本的内置断言全部通过（封签五日 29 项 / 证据包缺证 9 项），关键数字与钱账；
- HTTP 角色登录与 /api/disputes 元信息、协议对照；
- 材料 SVG 产物的令牌访问与 PII/无关用户 403；
- 裁定端点角色分离（原仓管不能行使裁定权）。
"""
import pytest
from fastapi.testclient import TestClient

from app import scenarios
from app.main import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def _token(client: TestClient, username: str, password: str = "demo123") -> str:
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def _h(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def test_seal_scenario_full_chain_and_numbers():
    r = scenarios.run("box-dispute-seal")
    assert r["ok"], r.get("error") or [c for c in r["checks"] if not c["ok"]]
    f = r["final"]
    assert f["occupancy_item_days"] == 50          # 10 件 × 第0→第5日
    assert f["work_minutes"] == 50                  # 每件两岗 5 分钟 × 10
    assert f["dispute_award_fen"] == 7900          # 锁定本件，非整单 79000
    assert f["normal_refund_fen"] == 71100         # 其余 9 件正常退款
    assert f["rulings"] == ["DRUL-SEAL-V1", "DRUL-SEAL-V2"]  # 复核后版本链保留
    assert f["reconcile_ok"] is True
    # 五个演示点都在轨迹/断言中有真实依据
    names = " ".join(c["name"] for c in r["checks"])
    for keyword in ["同图跨件", "冒充", "擅自拆物", "新凭证", "回避", "模糊", "有利角度", "50 件日"]:
        assert keyword in names, keyword


def test_package_scenario_missing_bottom_merchant_bears():
    r = scenarios.run("box-package-missing")
    assert r["ok"], r.get("error") or [c for c in r["checks"] if not c["ok"]]
    f = r["final"]
    assert f["occupancy_item_days"] == 10           # 10 件 × 第0→第1日
    assert f["work_minutes"] == 50
    assert f["merchant_bear_fen"] == 7900
    assert f["missing_face"] == "BOTTOM"
    assert f["substitution_blocked"] is True        # 别件底图顶替被拒
    assert f["batch_release_guard_blocked"] is True # 未核完第10件不放行整批
    assert f["reconcile_ok"] is True


def test_dispute_meta_and_compare(client):
    t = _token(client, "admin")
    m = client.get("/api/disputes/meta", headers=_h(t)).json()
    assert m["agreement_key"] == "BOX_DISPUTE_AGREEMENT_V1"
    assert m["chosen_protocol"] == "SEAL_RETAIN_V1"
    assert "BOTTOM" in m["faces"] and "INDEPENDENT_VERIFY" in m["evidence_classes"]
    cmp = client.get("/api/disputes/protocol-compare", headers=_h(t)).json()
    assert cmp["seal_retain"]["sample_item_days"] == 50
    assert cmp["evidence_package"]["sample_item_days"] == 10


def test_new_roles_can_login(client):
    for username, role in [("jd01", "adjudicator"), ("jd02", "adjudicator"),
                           ("cap01", "capture"), ("ver01", "verifier")]:
        r = client.post("/api/auth/login", json={"username": username, "password": "demo123"})
        assert r.status_code == 200, r.text
        assert r.json()["user"]["role"] == role


def test_pii_and_artifact_access_control(client):
    # 确保封签剧本已落库（模块内其它测试可能已运行；显式再跑一次保证数据在）
    scenarios.run("box-dispute-seal")
    lin = _token(client, "lin")
    he = _token(client, "he")
    fin = _token(client, "fin01")

    r = client.get("/api/disputes/batches/DBX-SEAL-10", headers=_h(lin))
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["label"]["pii_full"] is True
    assert d["label"]["sender_phone"] == "13800138000"
    assert d["occupancy"]["total_item_days"] == 50

    # 无关顾客不能查看该批次
    r = client.get("/api/disputes/batches/DBX-SEAL-10", headers=_h(he))
    assert r.status_code == 403 and r.json()["code"] == "DISPUTE_FORBIDDEN"

    # 财务可见批次但标签脱敏
    r = client.get("/api/disputes/batches/DBX-SEAL-10", headers=_h(fin))
    assert r.status_code == 200
    lab = r.json()["label"]
    assert lab["pii_full"] is False and "****" in lab["sender_phone"]

    # 找到一份模糊材料与一份 SVG 产物，验证文件访问鉴权
    ev_blur = next(e for e in d["evidence"] if e["id"] == "EV-SEAL-WH-BLUR")
    url = f"/api/disputes/artifacts/{ev_blur['id']}/file"
    r = client.get(url)
    assert r.status_code == 401
    r = client.get(url, headers=_h(he))
    assert r.status_code == 403 and r.json()["code"] == "DISPUTE_FORBIDDEN"
    r = client.get(f"{url}?token={lin}")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")
    assert b"BX-2026-0007" in r.content and "模糊".encode("utf-8") in r.content


def test_adjudicate_endpoint_rejects_warehouse_role(client):
    scenarios.run("box-dispute-seal")
    wh = _token(client, "wh01")
    # 原仓管角色无权调用裁定端点（角色门）；身份冲突在领域层另有 ADJUDICATOR_CONFLICT 守卫
    r = client.post("/api/disputes/cases/DC-BOX-SEAL-07/adjudicate", headers=_h(wh), json={
        "decision": "MERCHANT_LIABLE", "reason": "尝试越权裁定" + "x" * 20,
        "findings": [], "award_fen": 7900})
    assert r.status_code == 403


def test_dispute_batches_list_scopes_customers(client):
    scenarios.run("box-dispute-seal")
    scenarios.run("box-package-missing")
    lin = _token(client, "lin")
    he = _token(client, "he")
    lin_batches = {b["id"] for b in client.get("/api/disputes/batches", headers=_h(lin)).json()}
    he_batches = {b["id"] for b in client.get("/api/disputes/batches", headers=_h(he)).json()}
    assert "DBX-SEAL-10" in lin_batches and "DBX-PKG-10" not in lin_batches
    assert "DBX-PKG-10" in he_batches and "DBX-SEAL-10" not in he_batches
