"""轻量日线回测引擎：T+1、涨跌停近似拦截、停牌跳过、佣金印花税滑点、基准对比。"""
from ..mcp_client import is_etf_code
from .sdk import Bar, Context, Portfolio, Position

COMMISSION = 0.00025      # 佣金 万2.5（双边）
STAMP_TAX = 0.0005        # 印花税 万5（仅卖出）
SLIPPAGE = 0.001          # 滑点 0.1%
BOARD_LIMIT = {"star": 20.0, "chinext": 20.0, "main": 10.0, "bj": 30.0, "st": 5.0}
TICK_STOCK = 0.01         # A 股最小价位（元）
TICK_FUND = 0.001         # 场内基金最小价位（元）

# Bar 标准列之外的字段视为因子（估值/财务等）
_STD_BAR_KEYS = {"code", "date", "open", "high", "low", "close",
                 "pre_close", "volume", "pct_chg", "suspended", "name"}


def _board_limit_pct(code: str, name: str = "") -> float:
    """板块涨跌停幅度（%）：ST 5 / 北交所 30 / 科创·创业板 20 / 主板 10。

    name 来自行情表「证券简称」（新缓存才有），缺失时按板块上限近似（不误杀，
    ST 拦截退化为板块口径）。注意 name 只有「当前」值，直接套到历史区间是
    前视偏差——调用方应把它当候选档位，由 BacktestEngine._day_limit_pct 甄别。
    """
    if "ST" in (name or "").upper():
        return BOARD_LIMIT["st"]
    if code.endswith(".BJ") or code[:2] in ("43", "83", "87", "88", "92"):
        return BOARD_LIMIT["bj"]
    if code.startswith("688") or code.startswith("689"):
        return BOARD_LIMIT["star"]
    if code.startswith("30"):
        return BOARD_LIMIT["chinext"]
    return BOARD_LIMIT["main"]


def _limit_tol_pct(pre_close: float, limit_pct: float, tick: float) -> float:
    """判定「收盘价即涨/跌停」允许的涨跌幅容差（百分点）。

    交易所涨跌停价 = round(前收盘 ×(1±幅度), tick)，四舍五入最多偏半个 tick；
    runner 取的是前复权序列，落库时又按同一 tick 取整一次，分子再引入半个 tick。
    两项折算成涨跌幅即 50·tick·(1+幅度/100)/前收盘。

    不能用固定容差：一分钱的相对影响随价格反向放大，¥1.02 的股票一分钱就是
    0.98%——002501.SZ 2024-04-17 前收 1.02、涨停价 1.12，真涨停只涨 +9.80%，
    旧的 0.15 固定容差（阈值 9.85%）判它「未涨停」放行了买入。
    """
    return 50.0 * tick * (1 + limit_pct / 100) / pre_close


class BacktestEngine:
    def __init__(self, strategy_mod, universe: list[str], bars: dict[str, dict],
                 bench: dict[str, float], dates: list[str], init_cash: float, meta: dict | None = None,
                 extra_codes: list[str] | None = None):
        """bars: {code: {date: row_dict}}；bench: {date: close}；dates: 基准交易日历；meta: {code: 静态属性}。

        extra_codes：账户已持有但不在候选池的标的（影子盘版本同步后遗留的存量持仓）。
        仅参与行情加载/估值/卖出（可清仓不可新买），不进入 cross_section 与 ctx.universe，
        保持策略候选池语义不变。
        """
        self.strategy = strategy_mod
        self.universe = universe
        self._universe_set = set(universe)
        self.extra_codes = [c for c in (extra_codes or []) if c not in self._universe_set]
        self._session_codes = list(universe) + self.extra_codes
        self.bars = bars
        self.bench = bench
        self.dates = dates
        self.meta = meta or {}
        self.portfolio = Portfolio(init_cash)
        self.init_cash = init_cash
        self.current_date = ""
        # 当前是本次运行区间的第几个交易日（0 起）。影子盘由 runner 设 day_index_base，
        # 使序号跨补跑连续——策略据此推导调仓日，替代模块级自增计数器（每次补跑归零）。
        self.day_index = 0
        self.day_index_base = 0
        self.day_bars: dict[str, Bar] = {}
        self.logs: list[str] = []
        self.trades: list[dict] = []
        self.equity_curve: list[dict] = []
        self.position_snapshots: list[dict] = []
        self._hist: dict[str, list[dict]] = {c: [] for c in self._session_codes}
        self._last_close: dict[str, float] = {}   # 各标的最近一根有效 bar 的收盘价
        self._no_pct_days = 0        # 缺涨跌停判断依据的标的日计数（run 尾提示）
        self._st_overridden: dict[str, int] = {}   # 简称含 ST 但当日波动证伪 5% 板的下单决策数

    # ── 涨跌停依据 ─────────────────────────────────────────────
    def _day_pct(self, bar) -> float | None:
        """当日涨跌幅（%），优先采用数据源的 pct_chg 列。

        为什么不直接用 close/pre_close 自算：runner 取的是前复权序列，复权价落库时
        按 0.01 取整，比值随之失真——000001.SZ 2024-02-21 真实 9.82→10.80（+9.98%，
        正好涨停），复权后是 8.07→8.87，自算只有 +9.9133%，足以让真涨停漏判。
        数据源的 pct_chg 按不复权价计算，不受复权取整影响。

        单位自校准：pct_chg 可能是百分数（9.8）也可能是小数（0.098），取与自算比值
        更接近的那个解释；两者差得离谱说明该列口径不可信，退回自算比值。
        """
        ratio = None
        try:
            if bar.pre_close and bar.pre_close > 0 and bar.close == bar.close:
                ratio = (bar.close / bar.pre_close - 1) * 100
        except (TypeError, ZeroDivisionError):
            pass
        pc = bar.pct_chg
        if pc is None or pc != pc:
            return ratio
        if ratio is None:
            return pc * 100 if abs(pc) <= 1.5 else pc
        src = min((pc, pc * 100), key=lambda v: abs(v - ratio))
        return src if abs(src - ratio) <= 0.5 else ratio

    def _ref_price(self, bar) -> float:
        """容差计算用的价格水位：优先昨收，昨收缺失时退到当日收盘。"""
        return bar.pre_close if (bar.pre_close and bar.pre_close > 0) else bar.close

    def _limit_candidates(self, code: str) -> list[float]:
        """该标的可能的涨跌停档位，由小到大。

        证券简称只有「当前」值（get_stock_names 走实时行情/公司基本资料），
        拿它无差别套到整个历史区间就是前视偏差：002501.SZ 现名 *ST利源，
        但 2024 年它按主板 10% 交易（快照里有 11 天 |涨跌幅| > 10%，
        5% 板下不可能发生）。所以 ST 只作为候选之一，交给 _day_limit_pct 甄别。
        """
        board = _board_limit_pct(code, "")
        name = ((self.meta.get(code) or {}).get("name") or "").upper()
        return sorted({BOARD_LIMIT["st"], board}) if "ST" in name else [board]

    def _day_limit_pct(self, code: str, bar, pct: float) -> float:
        """当日实际生效的涨跌停档位：取能容纳当日真实涨跌幅的最小候选档位。

        完全因果——只用当日已发生的涨跌幅，既不看未来，也不假设证券简称
        在历史上同样成立。当日涨了 9.8%，就不可能处在 5% 的 ST 板上。
        """
        tick = TICK_FUND if is_etf_code(code) else TICK_STOCK
        pc = self._ref_price(bar)
        cands = self._limit_candidates(code)
        for limit in cands:
            if abs(pct) <= limit + _limit_tol_pct(pc, limit, tick):
                if len(cands) > 1 and limit > cands[0]:
                    self._st_overridden[code] = self._st_overridden.get(code, 0) + 1
                return limit
        return cands[-1]

    def _limit_hit(self, code: str, bar, side: int) -> bool:
        """收盘是否已触及涨停（side>0）/跌停（side<0）。

        缺涨跌幅依据时返回 False 并计数，沿用原「放行 + run 尾统一披露」的口径。
        """
        pct = self._day_pct(bar)
        if pct is None:
            self._no_pct_days += 1
            return False
        limit = self._day_limit_pct(code, bar, pct)
        thr = limit - _limit_tol_pct(self._ref_price(bar), limit,
                                     TICK_FUND if is_etf_code(code) else TICK_STOCK)
        return pct >= thr if side > 0 else pct <= -thr

    # ── 数据访问 ───────────────────────────────────────────────
    def history(self, code: str, n: int, field: str) -> list[float]:
        rows = self._hist.get(code, [])
        if code in self.day_bars:                     # 仅当日确有新 bar 入队时才截掉，防未来函数
            rows = rows[:-1]
        return [r.get(field) for r in rows[-n:] if r.get(field) == r.get(field)]

    def cross_section(self, field: str = "close") -> dict[str, float]:
        """当日候选池横截面：{code: 字段值}，仅含有有效行情的标的。标准列或并入的因子字段均可取。"""
        out: dict[str, float] = {}
        for code, bar in self.day_bars.items():
            if code not in self._universe_set:
                continue            # 注入的存量持仓不进入横截面（保持候选池语义）
            v = getattr(bar, field, None)
            if v is None:
                v = bar.extra.get(field)
            if v is not None and v == v:                     # 非 None / 非 NaN
                out[code] = v
        return out

    def _prices(self) -> dict[str, float]:
        """估值口径：当日有行情用当日收盘；停牌/退市用最近一根有效收盘价。

        退回成本价会让停牌股永久冻结在买入价、退市股永不减记，净值虚高，
        且虚高的总资产会污染 order_target_percent 的仓位口径。
        """
        px = {}
        for code in self._session_codes:
            if code in self._last_close:
                px[code] = self._last_close[code]
            else:
                p = self.portfolio.positions.get(code)
                px[code] = p.avg_cost if p and p.shares > 0 else 0.0
        return px

    def last_price(self, code: str) -> float | None:
        """最近一根有效 bar 的收盘价；从未有过有效行情则 None。"""
        return self._last_close.get(code)

    # ── 撮合 ───────────────────────────────────────────────────
    def order_shares(self, code: str, shares: int) -> dict | None:
        if code not in self._universe_set:
            # 非候选池标的仅放行「清仓存量持仓」：影子盘换绑版本后旧持仓要能卖出
            held = self.portfolio.positions.get(code)
            if shares >= 0 or not held or held.shares <= 0:
                return self._reject(code, shares, "标的不在股票池")
        bar = self.day_bars.get(code)
        if not bar or bar.suspended:
            return self._reject(code, shares, "停牌/无行情")
        if shares > 0:
            if self._limit_hit(code, bar, +1):                # 收盘即涨停，买不到
                return self._reject(code, shares, "涨停不可买")
            requested = shares
            price = round(bar.close * (1 + SLIPPAGE), 4)
            cost = shares * price * (1 + COMMISSION)
            if cost > self.portfolio.cash:
                shares = int(self.portfolio.cash / (price * (1 + COMMISSION)) // 100) * 100
                if shares <= 0:
                    return self._reject(code, shares, "资金不足")
                cost = shares * price * (1 + COMMISSION)
            pos = self.portfolio.positions.setdefault(code, Position())
            total = pos.shares + shares
            pos.avg_cost = (pos.avg_cost * pos.shares + cost) / total if total else 0.0
            pos.shares = total
            pos.last_buy_date = self.current_date
            self.portfolio.cash -= cost
            return self._fill(code, "buy", shares, price, requested, bar.close)
        elif shares < 0:
            if self._limit_hit(code, bar, -1):                # 收盘即跌停，卖不掉
                return self._reject(code, shares, "跌停不可卖")
            pos = self.portfolio.positions.get(code)
            if not pos or pos.shares <= 0:
                return self._reject(code, shares, "无持仓")
            if pos.last_buy_date == self.current_date:         # T+1
                return self._reject(code, shares, "T+1 限制")
            sell = min(-shares, pos.shares)
            price = round(bar.close * (1 - SLIPPAGE), 4)
            # 场内基金（ETF/LOF）卖出免印花税，股票照收
            fee = COMMISSION if is_etf_code(code) else COMMISSION + STAMP_TAX
            proceeds = sell * price * (1 - fee)
            win = price > pos.avg_cost
            pos.shares -= sell
            self.portfolio.cash += proceeds
            trade = self._fill(code, "sell", sell, price, -shares, bar.close)
            trade["pnl_sign"] = "win" if win else "loss"
            return trade
        return None

    def order_target_percent(self, code: str, pct: float) -> dict | None:
        pct = max(0.0, min(1.0, pct))
        total = self.portfolio.value(self._prices())
        target_value = total * pct
        pos = self.portfolio.positions.get(code)
        cur_value = (pos.shares * self.day_bars[code].close) if (pos and code in self.day_bars) else 0.0
        bar = self.day_bars.get(code)
        if not bar:
            return self._reject(code, 0, "停牌/无行情")
        diff_value = target_value - cur_value
        if abs(diff_value) < bar.close * 100:                   # 不足一手，忽略
            return None
        shares = int(abs(diff_value) / bar.close // 100) * 100
        return self.order_shares(code, shares if diff_value > 0 else -shares)

    def _fill(self, code, side, shares, price, order_qty, decision_price):
        t = {"date": self.current_date, "code": code,
             "name": (self.meta.get(code) or {}).get("name", ""),
             "side": side, "price": price, "shares": shares,
             "value": round(shares * price, 2),
             "order_qty": order_qty, "decision_price": decision_price,
             "order_id": f"{self.current_date}-{len(self.trades) + 1}"}
        self.trades.append(t)
        return t

    def _reject(self, code, shares, reason):
        self.logs.append(f"订单拒绝 {code} x{shares}: {reason}")
        return None

    # ── 主循环 ─────────────────────────────────────────────────
    def run(self) -> dict:
        ctx = Context(self.portfolio, self)
        if hasattr(self.strategy, "initialize"):
            self.strategy.initialize(ctx)
        handler = self.strategy.handle_bar

        bench0 = self.bench.get(self.dates[0]) or 1.0
        for i, date in enumerate(self.dates):
            self.current_date = date
            self.day_index = self.day_index_base + i
            self.day_bars = {}
            for code in self._session_codes:
                row = self.bars.get(code, {}).get(date)
                if row is not None and row.get("close") == row.get("close"):  # 非 NaN
                    pc = row.get("pre_close")
                    if pc is None or pc != pc:
                        self._no_pct_days += 1               # 昨收缺失：涨跌停判定退化放行
                    self.day_bars[code] = Bar(
                        code=code, date=date,
                        open=row.get("open"), high=row.get("high"),
                        low=row.get("low"), close=row["close"],
                        pre_close=pc if (pc is not None and pc == pc and pc > 0) else row["close"],
                        volume=row.get("volume") or 0.0,
                        pct_chg=row.get("pct_chg") if row.get("pct_chg") == row.get("pct_chg") else 0.0,
                        # 股票表 是/否，场内基金表 停牌/未停牌
                        suspended=str(row.get("suspended", "否")) in ("是", "True", "1", "停牌"),
                        extra={k: v for k, v in row.items()
                               if k not in _STD_BAR_KEYS},          # 估值/财务等因子字段
                    )
                    self._hist[code].append(row)
                    self._last_close[code] = row["close"]
            try:
                handler(ctx, self.day_bars)
            except Exception as e:                              # 策略异常即终止，保留曲线
                return {"error": f"策略运行异常 @ {date}: {e!r}", "logs": self.logs}
            equity = self.portfolio.value(self._prices())
            bench_px = self.bench.get(date)
            self.equity_curve.append({
                "date": date, "equity": round(equity, 2),
                "cash": round(self.portfolio.cash, 2),      # 当日现金（影子盘逐日落库用）
                "bench": round(bench_px / bench0 * self.init_cash, 2) if bench_px else None,
            })
            prices = self._prices()
            self.position_snapshots.append({
                "date": date,
                "positions": [
                    {"ts_code": code, "weight": p.shares * prices[code] / equity}
                    for code, p in self.portfolio.positions.items()
                    if p.shares > 0 and equity > 0 and prices.get(code, 0) > 0
                ],
            })
        final_positions = self._final_positions(equity)
        if self._no_pct_days:
            self.logs.append(f"提示：{self._no_pct_days} 个标的日缺昨收/涨跌幅依据，"
                             f"这些交易日的涨跌停拦截未生效（已放行）")
        if self._st_overridden:
            total = sum(self._st_overridden.values())
            detail = "、".join(f"{c}×{n}" for c, n in
                              sorted(self._st_overridden.items(), key=lambda kv: -kv[1])[:5])
            self.logs.append(
                f"提示：{len(self._st_overridden)} 只标的证券简称含 ST，但有 {total} 次下单决策"
                f"当日涨跌幅超过 5% 板（{detail}），这些交易日已按板块口径判定涨跌停——"
                f"证券简称是**当前**值，历史区间内 ST 身份可能不同；其余交易日涨跌幅落在 5% 板"
                f"可容纳范围内、无法证伪，仍按 5% 近似拦截")
        return {"trades": self.trades, "equity_curve": self.equity_curve,
                "position_snapshots": self.position_snapshots,
                "logs": self.logs, "final_positions": final_positions}

    def _final_positions(self, total_equity: float) -> list[dict]:
        """期末持仓快照（风险诊断输入）：code/name/shares/price/value/weight。
        停牌/退市无当日行情时按最近有效收盘价（从未有过行情才退回成本价）。"""
        out: list[dict] = []
        for code, p in self.portfolio.positions.items():
            if p.shares <= 0:
                continue
            last = self._last_close.get(code)
            price = last if last is not None else p.avg_cost
            value = round(p.shares * price, 2)
            out.append({"code": code,
                        "name": (self.meta.get(code) or {}).get("name", ""),
                        "shares": p.shares, "price": price,
                        "value": value,
                        "weight": round(value / total_equity, 4) if total_equity else 0.0})
        out.sort(key=lambda x: -x["value"])
        return out
