#!/usr/bin/env python3
"""生成离线性回归测试所用的确定性合成快照（不包含任何厂商行情数据）。

为什么是合成数据：公开仓库不应分发付费行情或生产库导出的策略代码。这里用固定
种子构造一批形态受控的行情，刻意覆盖与回测引擎强相关的边界：

  * 242 个 2024 年交易日 / 65 个近期交易日，周末与法定节假日休市
  * 主板 10% / 创业板·科创板 20% / 北交所 30% / ST 5% 的涨跌停档位
  * 低价股的「一分钱涨跌停」、前复权取整导致的涨跌幅失真
  * 两次除权除息（前复权阶跃日）、长期停牌字段、指数/ETF 与个股的不同列结构
  * 综合问数路径「同一指数返回两个代码」的重复行缺陷样本

所有数值均为生成值，仅用于验证引擎与数据链路的**内部一致性**，不对应任何真实
证券的历史行情。重新生成：

    python tests/make_fixtures.py

生成结果写入 tests/fixtures/market/，测试通过 manifest.json 的 sha256 锁定内容。
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import random
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "fixtures" / "market"

R_YEAR = ("20240101", "20241231")
R_RECENT = ("20260801", "20261109")
BENCH = "000300.SH"
SEED = 20261110

STOCK_CODES = ["600519.SH", "000001.SZ", "300750.SZ", "688111.SH", "002501.SZ", "920001.BJ"]
INDEX_CODES = ["000300.SH", "000001.SH"]
ETF_CODES = ["510300.SH"]

NAMES = {
    "000300.SH": "沪深300",
    "000001.SH": "上证综指",
    "600519.SH": "贵州茅台",
    "000001.SZ": "平安银行",
    "300750.SZ": "宁德时代",
    "688111.SH": "金山办公",
    "510300.SH": "沪深300ETF",
    "002501.SZ": "*ST利源",
    "920001.BJ": "纬达光电",
}


# ── 日历 ────────────────────────────────────────────────────────
def _weekdays(start: str, end: str) -> list[str]:
    d = date(int(start[:4]), int(start[4:6]), int(start[6:]))
    last = date(int(end[:4]), int(end[4:6]), int(end[6:]))
    out = []
    while d <= last:
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
        d += timedelta(days=1)
    return out


# 2024：262 个工作日 − 20 个休市日 = 242 个交易日
_HOLIDAYS_2024 = {
    "20240101",
    "20240209", "20240212", "20240213", "20240214", "20240215", "20240216",
    "20240404", "20240405",
    "20240430", "20240501", "20240502", "20240503",
    "20240610",
    "20240916", "20240917",
    "20241001", "20241002", "20241003", "20241004",
}
# 2026 近期区间：71 个工作日 − 6 个休市日 = 65 个交易日
_HOLIDAYS_RECENT = {"20261001", "20261002", "20261005", "20261006", "20261007", "20261008"}

DATES_YEAR = [d for d in _weekdays(*R_YEAR) if d not in _HOLIDAYS_2024]
DATES_RECENT = [d for d in _weekdays(*R_RECENT) if d not in _HOLIDAYS_RECENT]


def _tick(code: str) -> int:
    return 3 if code in ETF_CODES else 2


def _r(x: float, tick: int) -> float:
    q = Decimal("1").scaleb(-tick)
    return float(Decimal(str(x)).quantize(q, rounding=ROUND_HALF_UP))


# ── 行情路径 ────────────────────────────────────────────────────
def _path(dates: list[str], anchors: dict[str, float], *, code: str,
          amp: float = 0.0, wave: int = 1, phase: float = 0.0) -> list[float]:
    """按锚点在对数空间插值，段内叠加正弦扰动（锚点处归零）。"""
    tick = _tick(code)
    idx = {d: i for i, d in enumerate(dates)}
    keys = sorted(anchors, key=idx.__getitem__)
    for k in keys:
        if k not in idx:
            raise ValueError(f"{code}: 锚点 {k} 不是交易日")
    out: list[float] = []
    for i, d in enumerate(dates):
        if d in anchors:
            out.append(_r(anchors[d], tick))
            continue
        prev = max((k for k in keys if idx[k] < i), key=idx.__getitem__, default=None)
        nxt = min((k for k in keys if idx[k] > i), key=idx.__getitem__, default=None)
        if prev is None and nxt is None:
            raise ValueError(f"{code}: {d} 不在任何锚点区间")
        if prev is None:
            p = anchors[nxt]
        elif nxt is None:
            p = anchors[prev]
        else:
            span = idx[nxt] - idx[prev]
            t = (i - idx[prev]) / span
            lp = (math.log(anchors[prev]) * (1 - t) + math.log(anchors[nxt]) * t)
            lp += amp * math.sin(2 * math.pi * wave * t + phase) * t * (1 - t)
            p = math.exp(lp)
        out.append(_r(p, tick))
    return out


YEAR_ANCHORS = {
    "600519.SH": {
        "20240102": 1685.00,
        "20240618": 1700.00,
        "20240619": 1674.50,      # 除权除息：raw −1.5%
        "20240626": 1495.00,
        "20240627": 1490.00,
        "20240628": 1467.39,
        # 末段 60 日刻意做成震荡，保证 5/20 均线多次交叉
        "20241008": 1450.00, "20241018": 1520.00, "20241028": 1440.00,
        "20241107": 1510.00, "20241115": 1460.00, "20241125": 1530.00,
        "20241205": 1470.00, "20241209": 1452.00, "20241213": 1540.00,
        "20241219": 1500.00,
        "20241220": 1477.50,      # 除权除息：raw −1.5%
        "20241231": 1524.00,
    },
    "000001.SZ": {
        "20240102": 9.20,
        "20240220": 9.82,
        "20240221": 10.80,        # 主板涨停 +9.98%
        "20240628": 10.15,
        "20240701": 10.13,        # 除权：raw −0.2%（qfq 连续）
        "20241231": 11.70,
    },
    "300750.SZ": {
        "20240102": 155.00,
        "20240628": 180.03,
        "20241231": 266.00,
    },
    "688111.SH": {
        "20240102": 205.00,
        "20240628": 227.50,
        "20240927": 222.00,
        "20240930": 266.40,       # 科创板涨停 +20%
        "20241231": 286.39,
    },
    "510300.SH": {
        "20240102": 3.320,
        "20240627": 3.482,
        "20240628": 3.487,
        "20241231": 4.022,
    },
    "002501.SZ": {
        "20240102": 1.20,
        "20240131": 1.30,
        "20240202": 1.09,
        "20240205": 0.98,         # 主板跌停 −10.09%
        # 连续 12 个交易日 ±6.5%，触发 ST 口径的因果甄别（>5% 板但未到 10% 板）
        "20240304": 1.0527, "20240305": 0.9900, "20240306": 1.0544,
        "20240307": 0.9912, "20240308": 1.0556, "20240311": 0.9923,
        "20240312": 1.0568, "20240313": 0.9934, "20240314": 1.0580,
        "20240315": 0.9945, "20240318": 1.0591, "20240319": 0.9956,
        "20240416": 1.02,
        "20240417": 1.12,         # 低价股涨停价 round(1.122,2)
        "20240522": 1.14,
        "20240523": 1.03,         # 低价股跌停价 round(1.026,2)
        "20240628": 1.04,
        "20241115": 1.63,
        "20241118": 1.79,         # 低价股涨停价 round(1.793,2)
        "20241231": 1.60,
    },
    "920001.BJ": {
        "20240102": 6.20,
        "20240628": 7.69,
        "20241018": 13.10,
        "20241021": 17.03,        # 北交所涨停 +30%
        "20241231": 16.77,
    },
    "000300.SH": {
        "20240102": 3350.00,
        "20240628": 3461.66,
        "20241230": 3999.05,
        "20241231": 3934.91,
    },
    "000001.SH": {
        "20240102": 2960.00,
        "20240628": 2967.40,
        "20241231": 3351.76,
    },
}

RECENT_ANCHORS = {
    "600519.SH": {"20260803": 1410.00, "20261109": 1436.20},
    "000001.SZ": {"20260803": 11.90, "20261109": 12.36},
    "300750.SZ": {"20260803": 255.00, "20261109": 271.50},
    "688111.SH": {"20260803": 300.00, "20261109": 318.40},
    "510300.SH": {"20260803": 4.180, "20261109": 4.265},
    "002501.SZ": {"20260803": 1.72, "20261109": 1.66},
    "920001.BJ": {"20260803": 18.20, "20261109": 19.05},
    "000300.SH": {"20260803": 4180.00, "20261106": 4054.28, "20261109": 4056.11},
    "000001.SH": {"20260803": 3520.00, "20261109": 3612.40},
}

# 前复权因子：按除权日分段，末日锚定为 1.0（ratio ≤ 1 且随时间单调不减）
QFQ_STEPS = {
    "600519.SH": [("20240619", 0.970), ("20241220", 0.985)],
    "000001.SZ": [("20240701", 0.9985)],
}


def _qfq_factor(d: str, steps: list[tuple[str, float]]) -> float:
    """返回 d 当日的前复权因子：取「最近一个尚未发生的除权日」的因子。"""
    for step_date, step_f in steps:
        if d < step_date:
            return step_f
    return 1.0


# ── 行构造 ──────────────────────────────────────────────────────
STOCK_COLS = ["name", "code", "date", "复权方式", "pre_close", "open", "high", "low",
              "close", "均价(元)", "涨跌(元)", "pct_chg", "振幅(%)", "volume",
              "成交笔数(笔)", "成交额(万元)", "换手率(%)", "量比", "suspended"]
INDEX_COLS = ["指数名称", "code", "date", "close", "pre_close", "open", "high", "low",
              "涨跌(点)", "pct_chg", "volume", "成交额(亿元)", "指数市值(亿元)",
              "suspended"]
ETF_COLS = ["code", "name", "date", "close", "pre_close", "open", "high", "low",
            "均价(元)", "涨跌(元)", "pct_chg", "振幅(%)", "成交额(万元)", "volume",
            "换手率(%)", "贴水率(%)", "折溢价率(%)", "suspended"]

_OHLC_OVERRIDE = {
    ("000300.SH", "20241231"): {"open": 3995.87, "high": 4004.35,
                                "low": 3934.91, "close": 3934.91},
}


def _rows(code: str, dates: list[str], closes: list[float]) -> list[dict]:
    tick = _tick(code)
    rows = []
    prev = closes[0]
    for i, (d, close) in enumerate(zip(dates, closes)):
        ov = _OHLC_OVERRIDE.get((code, d), {})
        close = ov.get("close", close)
        pre = prev if i else _r(prev * 0.998, tick)
        o = ov.get("open", _r(pre * (1 + 0.0015 * math.sin(i * 1.7) + 0.0003), tick))
        hi = ov.get("high", _r(max(o, close) * 1.004, tick))
        lo = ov.get("low", _r(min(o, close) * 0.996, tick))
        hi = max(hi, o, close)
        lo = min(lo, o, close)
        pct = _r((close / pre - 1) * 100, 2)
        vol = 5_000_000 + int(abs(math.sin(i * 0.37)) * 9_000_000)
        row = {
            "code": code,
            "date": d,
            "close": close,
            "pre_close": pre,
            "open": o,
            "high": hi,
            "low": lo,
            "pct_chg": pct,
            "volume": vol,
            "suspended": "未停牌" if code not in STOCK_CODES else "否",
        }
        if code in INDEX_CODES:
            row.update({
                "指数名称": NAMES[code],
                "涨跌(点)": _r(close - pre, 2),
                "成交额(亿元)": _r(vol / 1e6, 2),
                "指数市值(亿元)": _r(close * 12.5, 2),
            })
        elif code in ETF_CODES:
            row.update({
                "name": NAMES[code],
                "均价(元)": _r((hi + lo) / 2, tick),
                "涨跌(元)": _r(close - pre, tick),
                "振幅(%)": _r((hi - lo) / pre * 100, 2),
                "成交额(万元)": _r(vol * close / 1e4, 2),
                "换手率(%)": 1.25,
                "贴水率(%)": 0.02,
                "折溢价率(%)": 0.03,
            })
        else:
            row.update({
                "name": NAMES[code],
                "复权方式": "不复权",
                "均价(元)": _r((hi + lo) / 2, tick),
                "涨跌(元)": _r(close - pre, tick),
                "振幅(%)": _r((hi - lo) / pre * 100, 2),
                "成交笔数(笔)": vol // 120,
                "成交额(万元)": _r(vol * close / 1e4, 2),
                "换手率(%)": _r(0.8 + 0.4 * abs(math.sin(i * 0.21)), 2),
                "量比": _r(0.9 + 0.3 * abs(math.cos(i * 0.19)), 2),
            })
        rows.append(row)
        prev = close
    return rows


def _write_csv(path: Path, cols: list[str], rows: list[dict]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        # 固定 LF：git 的 text normalization 会统一换行，CRLF 会让 manifest 的 sha256 在克隆后失配
        w = csv.DictWriter(fh, fieldnames=cols, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def _qfq_rows(rows: list[dict], code: str, steps: list[tuple[str, float]]) -> list[dict]:
    tick = _tick(code)
    out = []
    prev_q = None
    for r in rows:
        f = _qfq_factor(r["date"], steps) if steps else 1.0
        q = dict(r)
        q["复权方式"] = "前复权"
        for fld in ("open", "high", "low", "close"):
            q[fld] = _r(r[fld] * f, tick)
        q["pre_close"] = prev_q if prev_q is not None else _r(r["pre_close"] * f, tick)
        q["涨跌(元)"] = _r(q["close"] - q["pre_close"], tick)
        q["振幅(%)"] = _r((q["high"] - q["low"]) / q["pre_close"] * 100, 2)
        # 涨跌幅沿用不复权口径（与真实数据源一致）
        out.append(q)
        prev_q = q["close"]
    return out


# ── 因子快照 ────────────────────────────────────────────────────
def _factors(valuation_dates: list[str]) -> dict:
    def eff(year: int, month: int, day: int) -> str:
        return (date(year, month, day) + timedelta(days=90)).strftime("%Y%m%d")

    periods = [
        (2023, 6, 30), (2023, 9, 30), (2023, 12, 31),
        (2024, 3, 31), (2024, 6, 30), (2024, 9, 30), (2024, 12, 31),
        (2025, 3, 31), (2025, 6, 30), (2025, 9, 30), (2025, 12, 31),
        (2026, 3, 31),
    ]
    roe_cycle = [-3.2, 5.4, 7.1, 6.2, 4.8, -1.7, 2.3, 8.1, -2.4, 3.6, 1.2, -5.5]
    fin = {}
    for (y, m, d), roe in zip(periods, roe_cycle):
        fin[eff(y, m, d)] = {
            "ni_yoy": round(12.5 - (y - 2023) * 1.8, 4),
            "rev_yoy": round(14.2 - (y - 2023) * 1.5, 4),
            "roe": roe,
        }
    valuation = {}
    for i, d in enumerate(valuation_dates):
        base = 17200.0 - i * 3.5 + 40 * math.sin(i / 5)
        valuation[d] = {
            "total_mv": round(base, 2),
            "float_mv": round(base, 2),
            "free_float_mv": round(base * 0.385, 2),
            "pe_ttm": round(20.5 + 2 * math.sin(i / 7), 2),
            "pb": round(6.2 + 0.3 * math.cos(i / 9), 2),
            "dividend_yield": 3.8,
            "pcf_ttm": 21.3,
            "peg": 260.0,
            "ps_ttm": 9.8,
        }
    return {
        "fin_lag_days": 90,
        "financial_history": fin,
        "financial_match_rules": [
            ["净资产收益率", "roe"], ["ROE", "roe"],
            ["营业收入-同比增长", "rev_yoy"], ["营业收入同比增长", "rev_yoy"],
            ["净利润-同比增长", "ni_yoy"], ["净利润同比增长", "ni_yoy"],
        ],
        "financial_metric_names": [
            "净资产收益率(摊薄)同比增长率",
            "净利润同比增长率",
            "营业收入同比增长率",
        ],
        "industry": "食品饮料",
        "valuation": valuation,
    }


# ── 策略语料（合成，不含生产代码）────────────────────────────────
_STRATEGY_TMPL = """import pandas as pd

STRATEGY_PARAMS = {params}

_state = {{"rebalance": 0, "last": None}}


def handle_bar(ctx, data):
    code = STRATEGY_PARAMS["universe"][0]
    hist = ctx.history(code, 5)
    if len(hist) < 5:
        return
    _state["rebalance"] += 1
    _state["last"] = hist[-1]
"""

_STRATEGY_TMPL_NO_STATE = """import pandas as pd

STRATEGY_PARAMS = {params}


def handle_bar(ctx, data):
    code = STRATEGY_PARAMS["universe"][0]
    if len(ctx.history(code, 5)) < 5:
        return
"""


def _corpus() -> list[dict]:
    rng = random.Random(SEED + 11)
    pool = ([f"6000{i:02d}.SH" for i in range(1, 41)]
            + [f"0000{i:02d}.SZ" for i in range(1, 41)]
            + [f"3000{i:02d}.SZ" for i in range(1, 41)]
            + [f"6880{i:02d}.SH" for i in range(1, 31)]
            + [f"9200{i:02d}.BJ" for i in range(1, 31)])
    sources = ["ai"] * 72 + ["optimize"] * 16 + ["fix"]
    untradeable = ["H00922.CSI", "000922.CSI", "930955.CSI", "H00921.CSI",
                   "110043.SH", "113050.SH", "118025.SH"]
    rows = []
    for i, source in enumerate(sources):
        # 前 8 个版本是存量脏数据：universe 混入 .CSI 指数或可转债
        leak = []
        if i < 8:
            leak = [untradeable[i % 4]] if i < 5 else [untradeable[4 + i % 3]]
            if i in (0, 1, 2):                 # 凑够 13 处：10 个 CSI + 3 个转债
                leak.append(untradeable[(i + 1) % 3])
        uni = rng.sample(pool, 3)
        if leak:
            uni = uni[:2] + leak
        params = {"universe": uni, "lookback": 5 + i % 20}
        tmpl = _STRATEGY_TMPL if i < 108 else _STRATEGY_TMPL_NO_STATE
        code = tmpl.format(params=repr(params))
        rows.append({
            "id": hashlib.sha256(f"fixture-{i}".encode()).hexdigest()[:12],
            "ver": str(1 + i % 3),
            "source": source,
            "code": code,
            "params_json": json.dumps(params, ensure_ascii=False),
            "code_hash": hashlib.sha256(code.encode()).hexdigest()[:16],
            "created_at": f"{1794288100 + i}.0",
            "strategy_name": f"合成策略样本 {i:03d}（{source}）",
        })
    return rows


# ── 主流程 ──────────────────────────────────────────────────────
def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    for p in OUT.glob("*"):
        if p.is_file():
            p.unlink()

    rng = random.Random(SEED)
    ranges = [(R_YEAR, DATES_YEAR, YEAR_ANCHORS), (R_RECENT, DATES_RECENT, RECENT_ANCHORS)]
    written: dict[str, dict] = {}

    for (start, end), dates, anchors in ranges:
        for code in STOCK_CODES + INDEX_CODES + ETF_CODES:
            is_stock = code in STOCK_CODES
            is_etf = code in ETF_CODES
            amp = 0.012 if is_stock else 0.004
            closes = _path(dates, anchors[code], code=code, amp=amp,
                           wave=3 if code == "600519.SH" else 1,
                           phase=rng.random() * 0.5)
            rows = _rows(code, dates, closes)
            cols = ETF_COLS if is_etf else (INDEX_COLS if code in INDEX_CODES else STOCK_COLS)
            name = f"{code}__{start}_{end}__raw.csv"
            _write_csv(OUT / name, cols, rows)
            written[name] = {"rows": len(rows)}

            if is_stock:
                q = _qfq_rows(rows, code, QFQ_STEPS.get(code, []))
                qname = f"{code}__{start}_{end}__qfq.csv"
                _write_csv(OUT / qname, STOCK_COLS, q)
                written[qname] = {"rows": len(q)}

    # 跨接口互验：具名接口与综合问数返回同一张表
    for code in ("000300.SH", "600519.SH"):
        raw = f"{code}__{R_YEAR[0]}_{R_YEAR[1]}__raw.csv"
        fg = f"{code}__{R_YEAR[0]}_{R_YEAR[1]}__fingeneral.csv"
        (OUT / fg).write_bytes((OUT / raw).read_bytes())
        written[fg] = {"rows": len(DATES_YEAR)}

    # 空白问数返回（只有表头）——线上确实出现过
    empty_cols = ["name", "code", "date", "交易状态", "close", "open", "涨跌(元)", "pct_chg",
                  "振幅(%)", "high", "low", "均价(元)", "pre_close", "总成交量(万手)",
                  "现手(手)", "成交额", "换手率(%)", "量比", "外盘(万手)", "内盘(万手)",
                  "委比(%)", "委差(手)", "委买档位", "委卖档位", "涨停价(元)", "跌停价(元)",
                  "总股本(亿股)", "流通股(亿股)", "总市值(亿元)", "流通市值(亿元)", "市净率",
                  "市盈率PE(LYR)", "市盈率PE(TTM)", "滚动股息率", "市净率PB(LF)",
                  "市现率PCF(静)", "市现率PCF(TTM)", "市销率PS(静)", "市销率PS(TTM)",
                  "股息率", "suspended"]
    empty_name = "600519.SH__20260801_20261109__fingeneral.csv"
    _write_csv(OUT / empty_name, empty_cols, [])
    written[empty_name] = {"rows": 0}

    # 双代码重复行缺陷样本：同一指数按 000300.SH / 399300.SZ 各返回一份
    dual = OUT / "000300.SH__20260801_20261109__raw.csv"
    dual_rows = list(csv.DictReader(dual.open(encoding="utf-8")))
    dup_rows = []
    for r in dual_rows:
        dup_rows.append(dict(r))
        alt = dict(r)
        alt["code"] = "399300.SZ"
        dup_rows.append(alt)
    retained_name = "000300.SH__20260801_20261109__fingeneral.csv"
    _write_csv(OUT / retained_name, INDEX_COLS, dup_rows)

    factors_name = "600519.SH__20260801_20261109__factors.json"
    (OUT / factors_name).write_text(
        json.dumps(_factors(DATES_RECENT), ensure_ascii=False, indent=1), encoding="utf-8",
        newline="\n")
    written[factors_name] = {"rows": len(DATES_RECENT)}

    corpus_name = "strategy_corpus.json"
    corpus = _corpus()
    (OUT / corpus_name).write_text(
        json.dumps(corpus, ensure_ascii=False, indent=1), encoding="utf-8",
        newline="\n")
    written[corpus_name] = {"rows": len(corpus)}

    # manifest：测试只消费 sha256 与文件名；其余字段供人阅读
    def entry(p: Path, rows: int | None) -> dict:
        return {"sha256": hashlib.sha256(p.read_bytes()).hexdigest(), "rows": rows}

    files = {name: entry(OUT / name, meta["rows"]) for name, meta in written.items()}
    retained = {retained_name: entry(OUT / retained_name, len(dup_rows))}
    manifest = {
        "recorded_at_bj": "2026-12-30 12:00:00+0800",
        "source": "合成快照，由 tests/make_fixtures.py 生成（不含任何厂商行情）",
        "seed": SEED,
        "ranges": [list(R_YEAR), list(R_RECENT)],
        "codes": [{"code": c, "name": NAMES[c]} for c in
                  INDEX_CODES + ETF_CODES + STOCK_CODES],
        "files": files,
        "retained_artifacts": retained,
        "record_errors": {retained_name: "双代码重复行缺陷样本（D1 回归用）"},
    }
    (OUT / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8",
        newline="\n")

    print(f"已生成 {len(files)} 个文件 → {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
