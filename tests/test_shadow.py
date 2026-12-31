"""影子账户：会话闸门、交易日历兜底、单事务落库。"""
from datetime import date as _d, timedelta

import pandas as pd
import pytest

from app import data_service, db, shadow


def test_past_dates_runnable_future_not():
    today = _d.today()
    assert shadow._session_complete((today - timedelta(days=1)).strftime("%Y%m%d"))
    assert not shadow._session_complete((today + timedelta(days=1)).strftime("%Y%m%d"))


def test_latest_trade_date_raises_on_empty_calendar():
    """基准日历为空时显式报错（不再兜底返回今天建出死账户）。"""
    original = data_service.get_benchmark
    data_service.get_benchmark = lambda *a, **k: pd.DataFrame(columns=["date", "close"])
    try:
        with pytest.raises(ValueError):
            shadow.latest_trade_date(prev=True)
    finally:
        data_service.get_benchmark = original


def test_save_shadow_run_atomic_write(test_db):
    """曲线/成交/持仓/现金/游标单事务写入。"""
    sid = db.create_strategy("s")
    vid = db.save_version(sid, "code", {"universe": []})["version_id"]
    aid = db.create_shadow("acc", sid, vid, 1_000_000.0, "20260101")
    db.save_shadow_run(
        aid,
        [{"date": "20260102", "equity": 1_010_000.0, "cash": 500_000.0},
         {"date": "20260105", "equity": 1_020_000.0, "cash": 480_000.0}],
        [{"date": "20260102", "code": "600000.SH", "side": "buy",
          "shares": 100, "price": 10.0, "value": 1000.0}],
        [{"code": "600000.SH", "shares": 100, "avg_cost": 10.0, "price": 10.2}],
        480_000.0, "20260105")
    acc = db.get_shadow(aid)
    assert (acc["cash"], acc["last_run"]) == (480_000.0, "20260105")
    assert len(db.list_shadow_curve(aid)) == 2
    assert len(db.list_shadow_trades(aid)) == 1
    assert db.get_shadow_positions(aid)[0]["code"] == "600000.SH"
