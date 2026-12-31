"""账号体系：注册/登录/会话/数据隔离、快捷入口与 MCP 密钥配置。"""
import json
import time
from unittest import mock

import pytest

from app import auth, config, db, jobs, store

PHONE = "13800008888"


# ── 注册 / 登录 / 会话 ─────────────────────────────────────────
def test_register_login_flow(test_db):
    out = auth.register("13800000001", "恒生聚源", "张三", "secret66")
    assert out["token"]
    assert out["user"]["person_name"] == "张三"
    assert out["user"]["org_name"] == "恒生聚源"
    # 注册即登录：token 能换到用户
    me = auth.user_by_token(out["token"])
    assert me["phone"] == "13800000001"
    # 正常登录
    again = auth.login("13800000001", "secret66")
    assert again["token"]
    assert again["token"] != out["token"]
    with pytest.raises(ValueError):
        auth.login("13800000001", "wrong-password")
    with pytest.raises(ValueError):
        auth.login("13999999999", "secret66")


def test_login_unregistered_phone_prompts_reregister(test_db):
    """内测重置后老手机号来登录：明确提示重新注册，而非笼统「手机号或密码不正确」。"""
    with pytest.raises(ValueError, match="账号不存在，请先注册"):
        auth.login("13800009999", "secret66")


def test_login_unregistered_phone_api_detail(api):
    r = api.post("/api/auth/login", json={"phone": "13800009999", "password": "secret66"})
    assert r.status_code == 400
    assert r.json()["detail"] == "账号不存在，请先注册"


def test_login_by_phone_unregistered_prompts_reregister(test_db):
    with pytest.raises(ValueError, match="账号不存在，请先注册"):
        auth.login_by_phone("13800009999")


def test_login_wrong_password_keeps_credential_error(test_db):
    """已注册手机号密码错：仍是凭据错误，不能误报「系统已重置」。"""
    auth.register("13800000001", "机构", "用户甲", "secret66")
    with pytest.raises(ValueError, match="手机号或密码不正确"):
        auth.login("13800000001", "wrong-password")


def test_register_validation(test_db):
    for bad_phone in ("12345", "23800000001", "abc", ""):
        with pytest.raises(ValueError):
            auth.register(bad_phone, "机构", "姓名", "secret66")
    with pytest.raises(ValueError):     # 密码过短
        auth.register("13800000002", "机构", "姓名", "12345")
    with pytest.raises(ValueError):     # 机构为空
        auth.register("13800000002", "  ", "姓名", "secret66")
    with pytest.raises(ValueError):     # 姓名为空
        auth.register("13800000002", "机构", "", "secret66")


def test_duplicate_phone_rejected(test_db):
    auth.register("13800000003", "机构A", "李四", "secret66")
    with pytest.raises(ValueError):
        auth.register("13800000003", "机构B", "王五", "secret66")


def test_session_invalid_and_logout(test_db):
    assert auth.user_by_token("") is None
    assert auth.user_by_token("forged-token") is None
    out = auth.register("13800000004", "机构", "赵六", "secret66")
    auth.logout(out["token"])
    assert auth.user_by_token(out["token"]) is None


def test_password_hashing_is_salted_pbkdf2(test_db):
    """口令只存 salt$hash 且同口令两次哈希不同（随机盐）。"""
    auth.register("13800000005", "机构", "钱七", "secret66")
    with store.conn() as c:
        stored = c.execute("SELECT password FROM vq_user WHERE phone='13800000005'").fetchone()["password"]
    assert "secret66" not in stored
    assert "$" in stored
    assert auth.hash_password("secret66") != auth.hash_password("secret66")
    assert auth.verify_password("secret66", stored)


# ── 策略数据按账号隔离 ─────────────────────────────────────────
def test_strategy_isolation(test_db):
    a = auth.register("13800000011", "机构A", "用户A", "secret66")
    b = auth.register("13800000012", "机构B", "用户B", "secret66")
    db.create_strategy("A的策略", "desc", owner_id=a["user"]["id"])
    db.create_strategy("B的策略", "desc", owner_id=b["user"]["id"])
    assert [s["name"] for s in db.list_strategies(a["user"]["id"])] == ["A的策略"]
    assert [s["name"] for s in db.list_strategies(b["user"]["id"])] == ["B的策略"]


# ── HTTP 侧：登录墙 / 报告 iframe / job 归属 ───────────────────
def test_report_query_param_token_and_ownership(api, user):
    sid = db.create_strategy("策略", owner_id=user["uid"])
    v = db.save_version(sid, "pass", {})
    rid = db.create_run(v["version_id"], sid, "20250102", "20250103", 100000, {})
    db.set_diagnosis(rid, "done", {}, report_html="<html>ok</html>")
    # iframe 导航：仅能带查询参数
    r = api.get(f"/api/reports/risk_{rid}.html?auth_token={user['token']}")
    assert r.status_code == 200
    assert "ok" in r.text
    # 无任何凭据：401
    assert api.get(f"/api/reports/risk_{rid}.html").status_code == 401
    # 他人凭据：404（不暴露存在性）
    other = auth.register("13800000022", "机构B", "路人", "secret66")
    assert api.get(f"/api/reports/risk_{rid}.html",
                   headers={"X-Auth-Token": other["token"]}).status_code == 404


def test_job_polling_isolation(api, user):
    """异步 job 轮询按归属隔离：不带 owner 的 job 任何人都查不到。"""
    b = auth.register("13800000032", "机构B", "用户B", "secret66")
    owned = jobs.create(owner=user["uid"])
    orphan = jobs.create()                              # 反例：漏传 owner（bug 现场）
    assert api.get(f"/api/generate/{owned}", headers=user["headers"]).status_code == 200
    assert api.get(f"/api/generate/{owned}",
                   headers={"X-Auth-Token": b["token"]}).status_code == 404
    # 无主 job 谁都轮询不到（创建侧必须传 owner，否则前端报「任务不存在」）
    assert api.get(f"/api/generate/{orphan}", headers=user["headers"]).status_code == 404


# ── HTTP 侧：移动端 /m 静态托管（history 深链回退） ─────────────
@pytest.fixture
def mobile_pkg():
    """移动端产物目录缺 index.html 时写最小占位包（新克隆可跑），用完只清自己写的；真实构建存在则原样用。"""
    from contextlib import suppress

    from app import main
    d = main._mobile
    wrote_dir = not d.exists()
    wrote = []
    if not (d / "index.html").exists():
        d.mkdir(parents=True, exist_ok=True)
        (d / "index.html").write_text("<!doctype html><title>vq-mobile-fixture</title>",
                                      encoding="utf-8")
        (d / "assets").mkdir(exist_ok=True)
        (d / "assets" / "fixture.js").write_text("// fixture", encoding="utf-8")
        wrote = [d / "assets" / "fixture.js", d / "index.html"]
    yield d
    for p in wrote:
        with suppress(OSError):
            p.unlink()
    if wrote:
        with suppress(OSError):
            (d / "assets").rmdir()
        if wrote_dir:
            with suppress(OSError):
                d.rmdir()


def test_mobile_served_under_m(api, mobile_pkg):
    r = api.get("/m/")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert api.get("/m").status_code == 200          # 无尾斜杠 → 重定向后仍可达
    pc = api.get("/")                                # PC 版 / 不受影响
    assert pc.status_code == 200
    assert "聚源 Vibe-trading" in pc.text
    assert r.text != pc.text


def test_mobile_deep_link_falls_back_to_index(api, mobile_pkg):
    """history 路由深链刷新（/m/report/xxx）必须回退 index.html，而不是 404。"""
    idx = api.get("/m/").text
    r = api.get("/m/report/abc123")
    assert r.status_code == 200
    assert r.text == idx
    assert api.get("/m/strategy/x/y").text == idx


def test_mobile_assets_served(api, mobile_pkg):
    asset = next(p for p in (mobile_pkg / "assets").iterdir() if p.is_file())
    r = api.get(f"/m/assets/{asset.name}")
    assert r.status_code == 200
    assert r.content == asset.read_bytes()


def test_mobile_missing_dir_returns_404_not_500(tmp_path):
    """未构建移动端（目录缺失）时 /m 必须 404：starlette 默认会抛 RuntimeError 变 500。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.main import _MobileSPA
    sub = FastAPI()
    sub.mount("/m", _MobileSPA(directory=tmp_path / "nope", html=True, check_dir=False))
    with TestClient(sub) as c:
        assert c.get("/m/").status_code == 404
        assert c.get("/m/login").status_code == 404


# ── 免登录快捷入口 ───────────────────────────────────────────
def test_entry_creates_f1_user_and_logs_in(test_db):
    """新号码：按 F1 建号并直接发会话；自动建号的密码是随机值，不能用于密码登录。"""
    out = auth.entry_login("13800007777")
    assert out["token"] and out["created"] is True
    assert out["user"]["org_name"] == "F1"
    assert out["user"]["person_name"].startswith("F1用户")
    me = auth.user_by_token(out["token"])
    assert me["phone"] == "13800007777"
    with pytest.raises(ValueError):
        auth.login("13800007777", "wrong-pass")


def test_entry_existing_user_direct_login_keeps_password(test_db):
    """已有号码：直登原账号且不重复建号，原密码不被改写。"""
    reg = auth.register("13800007771", "老机构", "老用户", "secret66")
    out = auth.entry_login("13800007771")
    assert out["created"] is False
    assert out["user"]["id"] == reg["user"]["id"]
    assert out["user"]["org_name"] == "老机构"
    assert auth.login("13800007771", "secret66")["token"]
    with pytest.raises(ValueError):
        auth.login("13800007771", "wrong-pass")
    # 重复进入沿用同一账号
    assert auth.entry_login("13800007771")["user"]["id"] == reg["user"]["id"]


def test_entry_rejects_bad_phone(test_db):
    for bad in ("12345", "admin", "", "23800007777"):
        with pytest.raises(ValueError):
            auth.entry_login(bad)


def test_entry_api_public_and_token_usable(api, monkeypatch):
    """显式开启后接口免登录可调；返回 token 立刻能用，活动记录落库。"""
    monkeypatch.setattr(config, "ENTRY_ENABLED", True)
    r = api.post("/api/auth/entry", json={"phone": "13800007772"})
    assert r.status_code == 200
    j = r.json()
    assert j["user"]["org_name"] == "F1" and j["token"]
    me = api.get("/api/auth/me", headers={"X-Auth-Token": j["token"]})
    assert me.status_code == 200 and me.json()["phone"] == "13800007772"


def test_entry_api_bad_phone_400(api, monkeypatch):
    monkeypatch.setattr(config, "ENTRY_ENABLED", True)
    assert api.post("/api/auth/entry", json={"phone": "12345"}).status_code == 400


def test_entry_api_disabled_by_default(api):
    """开源版本默认关闭快捷入口：只凭手机号即可登入的口子不得默认暴露。"""
    assert api.post("/api/auth/entry", json={"phone": "13800007773"}).status_code == 404


# ── 聚源问数 MCP 密钥：按用户自备，未配置时按 VQ_MCP_URL 原样出网 ──────────
def test_mcp_token_set_get_clear(test_db, user):
    uid = user["uid"]
    assert auth.get_mcp_token(uid) == ""                       # 默认未配置
    assert auth.user_by_token(user["token"])["has_mcp_token"] is False
    auth.set_mcp_token(uid, "  my_tok \n")                     # 去首尾空白后落库
    assert auth.get_mcp_token(uid) == "my_tok"
    me = auth.user_by_token(user["token"])
    assert me["has_mcp_token"] is True and "my_tok" not in json.dumps(me)   # 公开视图不含密钥
    auth.set_mcp_token(uid, "")
    assert auth.get_mcp_token(uid) == ""
    assert auth.user_by_token(user["token"])["has_mcp_token"] is False


def test_set_mcp_token_rejects_bad_values(test_db, user):
    for bad in ("a b", "a\tb", "x" * 129):
        with pytest.raises(ValueError):
            auth.set_mcp_token(user["uid"], bad)
    assert auth.get_mcp_token(user["uid"]) == ""



def test_mcp_token_api_set_clear_and_me(api, user):
    r = api.put("/api/auth/mcp-token", headers=user["headers"], json={"token": "my_tok"})
    assert r.status_code == 200, r.text
    assert r.json() == {"has_mcp_token": True, "masked": "****_tok"}
    me = api.get("/api/auth/me", headers=user["headers"])
    assert me.json()["has_mcp_token"] is True
    assert "my_tok" not in me.text                                 # 任何接口都不回传密钥

    r = api.put("/api/auth/mcp-token", headers=user["headers"], json={"token": "   "})
    assert r.status_code == 200
    assert r.json() == {"has_mcp_token": False, "masked": ""}
    assert api.get("/api/auth/me", headers=user["headers"]).json()["has_mcp_token"] is False


def test_mcp_token_api_validation_and_login_required(api, user):
    assert api.put("/api/auth/mcp-token", json={"token": "t"}).status_code == 401
    assert api.put("/api/auth/mcp-token", headers=user["headers"],
                   json={"token": "a b"}).status_code == 400
    assert api.put("/api/auth/mcp-token", headers=user["headers"],
                   json={"token": "x" * 129}).status_code == 400
    assert auth.get_mcp_token(user["uid"]) == ""


def test_mcp_token_change_audited_without_secret(api, user):
    api.put("/api/auth/mcp-token", headers=user["headers"], json={"token": "s3cret_tok"})
    api.put("/api/auth/mcp-token", headers=user["headers"], json={"token": ""})
    H = {"X-Auth-Token": api.post("/api/auth/login",
                                  json={"phone": "admin", "password": "admin"}).json()["token"]}
    j = api.get("/api/admin/activities?action=mcp_token", headers=H).json()
    assert j["total"] == 2
    assert j["items"][0]["detail"] == "清除" and j["items"][1]["detail"] == "配置"
    assert "s3cret_tok" not in json.dumps(j)                        # 审计明细不含密钥


def test_login_middleware_injects_user_mcp_token(api, user):
    """登录中间件按会话用户把自备密钥注入取数上下文（同步端点线程内可见），改完即生效。"""
    from fastapi import Request

    from app import mcp_client
    from app.main import app

    def probe(request: Request):
        return {"ctx": mcp_client.current_token(), "state": request.state.mcp_token}

    app.post("/api/_mcp_probe")(probe)
    P = "/api/_mcp_probe"

    assert api.post(P, headers=user["headers"]).json() == {"ctx": "", "state": ""}
    api.put("/api/auth/mcp-token", headers=user["headers"], json={"token": "my_tok"})
    assert api.post(P, headers=user["headers"]).json() == {"ctx": "my_tok", "state": "my_tok"}
    api.put("/api/auth/mcp-token", headers=user["headers"], json={"token": ""})
    assert api.post(P, headers=user["headers"]).json() == {"ctx": "", "state": ""}


