"""管理员控制台：内置 admin 账号、权限隔离、注册用户/使用记录查询与筛选。

api fixture 的 startup 会跑 admin.init()（建表 + 内置管理员）。
"""
import json

import pytest

from app import admin, auth, db

PHONE = "13800007777"


def _admin_login(api):
    r = api.post("/api/auth/login", json={"phone": "admin", "password": "admin"})
    assert r.status_code == 200, r.text
    return {"X-Auth-Token": r.json()["token"]}


# ── 内置管理员账号 ─────────────────────────────────────────────
def test_builtin_admin_created_idempotent_and_protected(test_db):
    admin.init()
    out = auth.login("admin", "admin")              # 默认用户名=密码=admin
    assert out["user"]["is_admin"] is True
    assert out["user"]["person_name"] == "管理员"
    assert auth.user_by_token(out["token"])["is_admin"] is True
    admin.init()                                    # 幂等：不重建、口令不变
    assert auth.login("admin", "admin")["user"]["id"] == "admin"
    # 普通注册无法冒名 'admin'（注册路径校验手机号格式）
    with pytest.raises(ValueError):
        auth.register("admin", "机构", "冒名", "secret66")


def test_normal_users_are_not_admin(test_db, user):
    assert user["user"]["is_admin"] is False


# ── 权限隔离 ───────────────────────────────────────────────────
def test_admin_endpoints_permission(api, user):
    assert api.get("/api/admin/users").status_code == 401          # 未登录：登录墙
    assert api.get("/api/admin/users", headers=user["headers"]).status_code == 403
    assert api.get("/api/admin/activities",
                   headers=user["headers"]).status_code == 403
    assert api.get("/api/admin/users", headers=_admin_login(api)).status_code == 200


# ── 注册用户查询 ───────────────────────────────────────────────
def test_admin_lists_users_with_filters(api, user):
    H = _admin_login(api)
    db.create_strategy("甲的策略", owner_id=user["uid"])
    auth.register("13800009999", "机构乙", "王五", "secret66")

    j = api.get("/api/admin/users", headers=H).json()
    phones = {u["phone"] for u in j["items"]}
    assert {"admin", "13800000001", "13800009999"} <= phones
    row = next(u for u in j["items"] if u["phone"] == "13800000001")
    assert row["n_strategies"] == 1 and row["n_runs"] == 0
    assert row["last_login"]                                # 注册即建会话
    assert next(u for u in j["items"] if u["phone"] == "admin")["is_admin"] == 1

    # 关键词（手机号 / 姓名 / 机构 均可命中）
    assert api.get("/api/admin/users?q=13800009999", headers=H).json()["total"] == 1
    assert api.get("/api/admin/users?q=王五", headers=H).json()["total"] == 1
    assert api.get("/api/admin/users?q=机构乙", headers=H).json()["total"] == 1
    assert api.get("/api/admin/users?q=查无此人", headers=H).json()["total"] == 0
    # 注册时间区间 + 倒置报错 + 分页
    assert api.get("/api/admin/users?start=2099-01-01&end=2099-12-31",
                   headers=H).json()["total"] == 0
    assert api.get("/api/admin/users?start=2025-12-31&end=2025-01-01",
                   headers=H).status_code == 400
    j = api.get("/api/admin/users?page=1&size=2", headers=H).json()
    assert j["total"] >= 3 and len(j["items"]) == 2 and j["page"] == 1


# ── 使用记录：写入 + 筛选 ──────────────────────────────────────
def test_activities_recorded_and_filterable(api, user):
    H = _admin_login(api)                                    # → login 记录
    r = api.post("/api/auth/register", json={
        "phone": PHONE, "org_name": "机构甲", "person_name": "李四",
        "password": "secret66"})
    assert r.status_code == 200

    actions = {a["action"] for a in api.get("/api/admin/activities", headers=H).json()["items"]}
    assert {"login", "register"} <= actions

    j = api.get("/api/admin/activities?action=register", headers=H).json()
    assert j["total"] == 1
    assert j["items"][0]["phone"] == PHONE
    assert j["items"][0]["person_name"] == "李四"             # LEFT JOIN 带出用户信息

    assert api.get("/api/admin/activities?q=李四", headers=H).json()["total"] >= 1
    assert api.get("/api/admin/activities?action=login", headers=H).json()["items"][0]["ip"]
    assert api.get("/api/admin/activities?action=nope",
                   headers=H).status_code == 400              # 非法动作 400
    assert api.get("/api/admin/activities?start=2099-01-01&end=2099-01-02",
                   headers=H).json()["total"] == 0            # 时间区间过滤


def test_client_ip_from_proxy_headers(api, user):
    """使用记录 IP：优先 X-Forwarded-For 最左项 → X-Real-IP → 直连对端。"""
    H = {"X-Auth-Token": user["token"]}
    r = api.post("/api/auth/logout", headers={**H, "X-Forwarded-For": "203.0.113.4, 198.51.100.1"})
    assert r.status_code == 200
    r = api.post("/api/auth/login", json={"phone": "13800000001", "password": "secret66"},
                 headers={"X-Real-IP": "198.51.100.8"})
    assert r.status_code == 200
    r = api.post("/api/auth/logout", headers={"X-Auth-Token": r.json()["token"]})
    assert r.status_code == 200                                  # 无代理头：退直连对端（TestClient）

    j = api.get("/api/admin/activities?action=logout", headers=_admin_login(api)).json()
    ips = [a["ip"] for a in j["items"]]
    assert "203.0.113.4" in ips                                      # XFF 最左 = 客户端
    acts = api.get("/api/admin/activities?action=login",
                   headers=_admin_login(api)).json()["items"]
    assert any(a["ip"] == "198.51.100.8" for a in acts)               # X-Real-IP 兜底
    assert any(a["ip"] and a["ip"] != "198.51.100.8" for a in acts)   # 无头时直连对端非空


def test_business_actions_audited(api, user):
    """generate/backtest 等业务动作在使用记录中可见（回测走真实端点）。"""
    H = _admin_login(api)
    sid = db.create_strategy("审计策略", owner_id=user["uid"])
    v = db.save_version(sid, "STRATEGY_PARAMS={'short':5}\ndef handle_bar(ctx,data):\n    pass\n",
                        {"short": 5})
    r = api.post("/api/backtests", headers=user["headers"],
                 json={"version_id": v["version_id"], "start": "20250102",
                       "end": "20250103", "cash": 100000, "benchmark": "000300.SH"})
    assert r.status_code == 200
    j = api.get("/api/admin/activities?action=backtest", headers=H).json()
    assert j["total"] == 1
    assert "20250102~20250103" in j["items"][0]["detail"]
    assert j["items"][0]["person_name"] == "用户甲"


def test_admin_users_show_own_mcp_flag(api, user):
    """用户表带 own_mcp（是否自备聚源问数密钥）：便于看谁还在用通用 token。"""
    H = _admin_login(api)

    def flag():
        j = api.get("/api/admin/users", headers=H).json()
        return next(u for u in j["items"] if u["phone"] == "13800000001")["own_mcp"]

    assert flag() == 0
    api.put("/api/auth/mcp-token", headers=user["headers"], json={"token": "my_tok"})
    assert flag() == 1
    assert "my_tok" not in json.dumps(api.get("/api/admin/users", headers=H).json(), ensure_ascii=False)
