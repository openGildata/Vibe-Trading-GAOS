"""策略 SDK：策略代码唯一可见的运行时接口。

约定（与 Agent Prompt 一致）：
- 策略必须定义 STRATEGY_PARAMS（dict，含 universe 候选股票池）
- 可选定义 initialize(context)，必须定义 handle_bar(context, data)
- data: {code: Bar}，当日有行情的候选标的；Bar 含 open/high/low/close/pre_close/pct_chg/volume/suspended
- ctx.universe：候选池全部代码；ctx.cross_section(field)：当日横截面，用于动态选股/排序
- 下单：order_target_percent / order_shares（收盘价撮合，T+1，涨跌停与停牌拦截）
"""
from dataclasses import dataclass, field


@dataclass
class Bar:
    code: str
    date: str
    open: float
    high: float
    low: float
    close: float
    pre_close: float
    volume: float
    pct_chg: float
    suspended: bool
    extra: dict = field(default_factory=dict)   # 因子/扩展字段（估值、财务等），供 cross_section 读取


@dataclass
class Position:
    shares: int = 0
    avg_cost: float = 0.0
    last_buy_date: str = ""


class Portfolio:
    def __init__(self, cash: float):
        self.cash = cash
        self.positions: dict[str, Position] = {}

    def value(self, prices: dict[str, float]) -> float:
        stock_value = sum(p.shares * prices.get(c, p.avg_cost)
                          for c, p in self.positions.items() if p.shares > 0)
        return self.cash + stock_value

    def holdings(self) -> dict[str, Position]:
        return {c: p for c, p in self.positions.items() if p.shares > 0}


class Context:
    """每个回测周期由引擎注入；策略通过它读数据、下订单。"""

    def __init__(self, portfolio: Portfolio, engine):
        self.portfolio = portfolio
        self._engine = engine

    @property
    def today(self) -> str:
        return self._engine.current_date

    @property
    def day_index(self) -> int:
        """当前是第几个交易日（0 起）。回测从区间首日起算，影子盘从账户建仓日起算
        且跨补跑连续。用它推导周期性调仓（`day_index % N == 0`）——不要用模块级
        自增计数器，那种写法在影子盘每次补跑都会归零。"""
        return self._engine.day_index

    @property
    def universe(self) -> list[str]:
        """候选股票池（策略声明的全部标的代码）。动态选股时在此范围内筛选。"""
        return list(self._engine.universe)

    def bar(self, code: str) -> Bar | None:
        return self._engine.day_bars.get(code)

    def history(self, code: str, n: int, field: str = "close") -> list[float]:
        """截至前一交易日的最近 n 个值（不含当日，防未来函数）。"""
        return self._engine.history(code, n, field)

    def cross_section(self, field: str = "close") -> dict[str, float]:
        """当日候选池横截面 {code: 字段值}，仅含有有效行情的标的。用于排序/选股。"""
        return self._engine.cross_section(field)

    def industry(self, code: str) -> str:
        """标的所属行业（申万一级，静态元数据），用于板块轮动/同行业比较；无则空串。"""
        return self._engine.meta.get(code, {}).get("industry", "")

    def meta(self, code: str) -> dict:
        return dict(self._engine.meta.get(code, {}))

    def log(self, msg: str):
        self._engine.logs.append(f"[{self.today}] {msg}")


# ── 订单 API（暴露给策略模块的直接函数） ────────────────────────
def order_target_percent(ctx: Context, code: str, pct: float) -> dict | None:
    return ctx._engine.order_target_percent(code, pct)


def order_shares(ctx: Context, code: str, shares: int) -> dict | None:
    return ctx._engine.order_shares(code, shares)
