"""共享 fixture：临时 SQLite 测试库逐用例重建、API 客户端、登录用户、
合成行情快照访问器。

模块划分（按领域，替代原先按修复批次零散命名的文件）：
  test_sandbox.py            AST 沙箱校验（纯单元）
  test_logger.py             日志控制台/文件 sink 编码一致性（纯单元）
  test_engine.py             回测引擎行为 + 绩效指标（纯单元）
  test_data_mcp.py           聚源 MCP 解析/重试 + 行情缓存
  test_accounts.py           账号体系（注册/登录/会话/隔离）
  test_shadow.py             影子账户
  test_data_accuracy.py      行情数据链路的内部一致性校验（快照驱动，离线）
  test_backtest_accuracy.py  行情驱动的撮合精算 + 绩效指标独立重算
  test_shadow_accuracy.py    影子盘增量等价性 / 游标 / 闸门 / 落库原子性
  test_generation_accuracy.py 策略生成契约 + 沙箱语料回归 + 寻优语义等价

外部依赖约定：
- 默认（`pytest tests/`）不出网，也不读取任何真实行情。需要行情的用例读
  tests/fixtures/market/ 的合成快照（由 `python tests/make_fixtures.py` 生成，
  种子与 sha256 见 manifest.json）。
- 只读写临时 SQLite 测试库（每次用例重建）；外部服务全部打桩。
"""
import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pandas as pd
import pytest

# 测试库固定落在临时目录，必须在导入 app 模块前设置（config 在导入时读取该变量）
TEST_DB_PATH = Path(tempfile.mkdtemp(prefix="vibe-trading-gaos-test-")) / "vibequant_test.db"
os.environ["VQ_DB_PATH"] = str(TEST_DB_PATH)

# ── 合成行情快照（tests/fixtures/market，由 make_fixtures.py 生成） ────────────
MARKET_DIR = Path(__file__).resolve().parent / "fixtures" / "market"
R_YEAR = ("20240101", "20241231")       # 242 个交易日：含除权除息与法定节假日
R_RECENT = ("20260801", "20261109")     # 65 个交易日：含最新交易日
BENCH = "000300.SH"                     # 与 config.BENCHMARK 一致

# 快照里各标的的板块归属（涨跌停档位）：主板 10 / 创业板·科创板 20 / 北交所 30 / ST 5
SNAPSHOT_CODES = ["000300.SH", "000001.SH", "600519.SH", "000001.SZ", "300750.SZ",
                  "688111.SH", "510300.SH", "002501.SZ", "920001.BJ"]
# 有独立行情（非指数）且生成了不复权+前复权两份的标的
STOCK_CODES = ["600519.SH", "000001.SZ", "300750.SZ", "688111.SH", "002501.SZ", "920001.BJ"]


def load_bars(code: str, rng: tuple = R_YEAR, tag: str = "raw") -> pd.DataFrame:
    """读合成行情快照 → DataFrame（date 为 str、按日升序、列名已标准化）。

    tag：raw=不复权 / qfq=前复权 / fingeneral=综合问数回退路径。
    快照缺失即 skip，不让「未生成」被误报成校验失败。
    """
    p = MARKET_DIR / f"{code}__{rng[0]}_{rng[1]}__{tag}.csv"
    if not p.exists():
        pytest.skip(f"缺快照 {p.name}：先跑 python tests/make_fixtures.py")
    return pd.read_csv(p, dtype={"date": str})


def bars_dict(codes, rng: tuple = R_YEAR, tag: str = "qfq") -> dict:
    """快照 → 引擎 bars 结构 {code: {date: row_dict}}。"""
    out = {}
    for c in codes:
        df = load_bars(c, rng, tag)
        out[c] = {r["date"]: r for r in df.to_dict("records")}
    return out


def bench_dict(rng: tuple = R_YEAR, code: str = BENCH) -> dict:
    """快照 → 引擎 bench 结构 {date: close}（基准兼交易日历）。"""
    df = load_bars(code, rng, "raw")
    return {r["date"]: r["close"] for r in df.to_dict("records")}


def trade_dates(rng: tuple = R_YEAR) -> list:
    return sorted(bench_dict(rng))


def _load_json(name: str):
    p = MARKET_DIR / name
    if not p.exists():
        pytest.skip(f"缺快照 {p.name}：先跑 python tests/make_fixtures.py")
    return json.loads(p.read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def market():
    """合成行情快照访问器（会话级只读，不碰库不出网）。"""
    return SimpleNamespace(
        dir=MARKET_DIR, R_YEAR=R_YEAR, R_RECENT=R_RECENT, BENCH=BENCH,
        codes=SNAPSHOT_CODES, stocks=STOCK_CODES,
        load=load_bars, bars=bars_dict, bench=bench_dict, dates=trade_dates,
        manifest=_load_json("manifest.json"),
        factors=_load_json("600519.SH__20260801_20261109__factors.json"),
        corpus=_load_json("strategy_corpus.json"),
    )


# 每个用例重建的表（reset_test_db 直接删库文件后重新建表）
def reset_test_db() -> None:
    """删除测试库文件并重建空库：每个用例拿到全新空库。"""
    from app import auth, data_service, db, store
    for suffix in ("", "-wal", "-shm"):
        f = Path(str(TEST_DB_PATH) + suffix)
        if f.exists():
            f.unlink()
    store._BOOTSTRAPPED = False
    auth.init_auth_tables()
    db.init_db()
    data_service._init_cache()


@pytest.fixture(scope="session", autouse=True)
def _sanitize_no_proxy():
    """NO_PROXY 里的 [::1] 会让 httpx 0.28 在构造客户端时抛 InvalidURL。

    httpx 用 `pattern.rsplit(":", 1)` 拆 host/port，`[::1]` 被拆成 host='[:' port=':1]'，
    于是 httpx.post / OpenAI() 只要构造客户端就直接失败——聚源 MCP、香农、LLM 全挂。
    这是宿主环境问题，不是被测代码问题，故在测试会话起点统一剔除带方括号的条目；
    产品侧的根治建议（mcp_client/agent 传 trust_env=False）见缺陷报告 E1。
    """
    import os
    saved = {}
    for key in ("NO_PROXY", "no_proxy"):
        val = os.environ.get(key)
        if val and "[" in val:
            saved[key] = val
            os.environ[key] = ",".join(p.strip() for p in val.split(",")
                                        if p.strip() and "[" not in p)
    yield
    for key, val in saved.items():
        os.environ[key] = val


@pytest.fixture
def test_db():
    """重建测试库并建好业务表 + 账号表；返回库文件路径。"""
    from app import admin, config
    reset_test_db()
    admin.init()
    return str(config.DB_PATH)


@pytest.fixture
def api(test_db):
    """已就绪的 FastAPI TestClient（startup 建表针对测试库完成）。"""
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as client:
        yield client


@pytest.fixture
def user(test_db):
    """预注册账号：返回 {token, user, uid, headers}。"""
    from app import auth
    out = auth.register("13800000001", "机构", "用户甲", "secret66")
    out["uid"] = out["user"]["id"]
    out["headers"] = {"X-Auth-Token": out["token"]}
    return out
