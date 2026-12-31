"""风险模型诊断 HTML 报告渲染：香农风险管理三场景（持仓诊断+市场风格+压力测试）→ 单文件中文报告。

规范要点（依据香农 skill 报告规范）：
- 深色封面 hero + AI 辅助生成提示（默认可见）+ 三句话看懂卡
- 红涨绿跌（正贡献红、负贡献绿）；暴露档位人话化；数字降精度
- 附：数据来源与统计方法折叠（打印自动展开）；免责声明不折叠
"""
import html as _html
from datetime import datetime

from . import config

_FONT_LINK = (f'<link href="{config.REPORT_FONTS_URL}" rel="stylesheet">'
              if config.REPORT_FONTS_URL else "")

# 因子人话短释（模型定义口径，只描述维度不臆断方向）
FACTOR_DESC = {
    "BETA": "对大盘涨跌的敏感度", "VALUE": "估值维度倾向", "GROWTH": "成长性维度倾向",
    "QUALITY": "盈利质量维度", "MOMENTUM_12M": "近一年涨势维度", "MOMENTUM_6M": "近半年涨势维度",
    "VOLATILITY": "股价波动水平维度", "LIQUIDITY": "交易活跃度维度", "SIZE": "公司规模维度",
    "LEVERAGE": "负债杠杆维度",
}
FACTOR_CN = {"BETA": "贝塔", "VALUE": "价值", "GROWTH": "成长", "QUALITY": "质量",
             "MOMENTUM_12M": "动量12M", "MOMENTUM_6M": "动量6M", "VOLATILITY": "波动率",
             "LIQUIDITY": "流动性", "SIZE": "规模", "LEVERAGE": "杠杆"}
POS_CN = {"overweight": "超配", "underweight": "低配", "neutral": "中性"}
SCENE_TYPE_CN = {"historical": "历史回放", "hypothetical": "假设冲击",
                 "covariance_stress": "协方差压力"}


def esc(x) -> str:
    return _html.escape("" if x is None else str(x), quote=True)


def fexp(x) -> str:
    """暴露：2 位小数带符号。"""
    if x is None:
        return "—"
    return f"{x:+.2f}σ" if x else "0.00σ"


def fscore(x) -> str:
    """风险分：1 位小数。"""
    return f"{x:.1f}" if x is not None else "—"


def ftier(x) -> str:
    """暴露档位人话（香农统一口径）。"""
    if x is None:
        return "—"
    a = abs(x)
    if a < 0.1:
        return "接近市场平均"
    word = "偏高" if x > 0 else "偏低"
    if a < 0.3:
        return f"略{word}"
    if a < 0.5:
        return ("轻度偏爱" if x > 0 else "轻度回避")
    if a <= 1.0:
        return ("明显偏爱" if x > 0 else "明显回避")
    return "强烈偏爱" if x > 0 else "强烈回避"


def fpct(x, digits=0, signed=False) -> str:
    """百分比：避免 +- 残留；占比近零显示 <1%。"""
    if x is None:
        return "—"
    v = x * 100
    if not signed and 0 < abs(v) < 0.5:
        return "<1%"
    return f"{v:+.{digits}f}%" if signed else f"{v:.{digits}f}%"


def contrib_span(x, digits=2) -> str:
    """风险/收益贡献：红正绿负，近零 ≈0。"""
    if x is None:
        return "—"
    if abs(x) < 0.005:
        return '<span style="color:#8b96ab">≈0</span>'
    color = "#e06455" if x > 0 else "#4dbd7d"
    return f'<span style="color:{color};font-weight:600">{x:+.{digits}f}</span>'


def _loss_color(x) -> str:
    """情景损益与对应档位共用的颜色。"""
    return "#8b96ab" if x == 0 else ("#e06455" if x > 0 else "#4dbd7d")


def loss_cell(x) -> str:
    """情景损益：A 股习惯红涨绿跌（正收益红、负亏损绿），零值取中性灰。"""
    if x is None:
        return "—"
    return f'<b style="color:{_loss_color(x)}">{x * 100:+.1f}%</b>'


def tier_of_loss(x) -> str:
    if x is None:
        return "—"
    if x <= -0.10:
        label, weight = "高危", 700
    elif x <= -0.05:
        label, weight = "中危", 600
    elif x < 0.05:
        label, weight = "温和", 400
    else:
        label, weight = "正收益", 400
    return f'<span style="color:{_loss_color(x)};font-weight:{weight}">{label}</span>'


CSS = """
*{box-sizing:border-box} body{margin:0;font-family:'Instrument Sans','Figtree','PingFang SC','Microsoft YaHei',system-ui,sans-serif;
color:#EFEAE2;background:#0C1220;line-height:1.65}
.wrap{max-width:960px;margin:0 auto;padding:0 20px 48px}
.hero{background:linear-gradient(170deg,#0a0f1c 0%,#0e1524 55%,#111a2e 100%);color:#fff;
padding:44px 20px 34px}
.hero .inner{max-width:960px;margin:0 auto;padding:0 20px}
.hero .brand{font-size:12px;letter-spacing:2px;opacity:.8;color:#EBA95C;margin-bottom:10px}
.hero h1{margin:0 0 10px;font-size:26px;line-height:1.35;font-weight:400;letter-spacing:-.02em}
.hero .meta{font-size:12.5px;opacity:.82;display:flex;flex-wrap:wrap;gap:8px 22px}
.ai-note{background:#141b2c;border:1px solid #232c40;border-radius:10px;padding:12px 16px;
font-size:12.5px;color:#a7b0c4;margin:18px 0}
.card{background:#141b2c;border:1px solid #232c40;border-radius:12px;padding:20px 22px;margin:16px 0;box-shadow:0 1px 0 oklch(100% 0 0/.05)}
.card h2{font-size:18px;margin:0 0 6px;font-weight:400;letter-spacing:-.02em}
.card h3{font-size:14.5px;margin:18px 0 8px;color:#333}
.sub{font-size:12.5px;color:#98a2b8;margin:0 0 14px}
.glance{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:12px;margin-top:14px}
.g-item{background:#0C1220;border:1px solid #1c2436;border-radius:10px;padding:12px 14px;font-size:13.5px}
.g-item .no{display:inline-block;background:#EBA95C;color:#fff;border-radius:50%;
width:20px;height:20px;text-align:center;line-height:20px;font-size:12px;margin-right:6px}
.g-item .cap{font-weight:700;margin-bottom:4px}
.g-foot{border-top:1px dashed #232c40;margin-top:14px;padding-top:10px;font-size:12px;color:#98a2b8}
table{width:100%;border-collapse:collapse;font-size:13px;margin:10px 0}
th{background:#101827;text-align:left;padding:8px 10px;font-weight:600;white-space:nowrap;
border-bottom:1px solid #232c40}
td{padding:8px 10px;border-bottom:1px solid #1c2436;vertical-align:top}
tr:hover td{background:#182136}
.bar-wrap{background:#edf0f5;border-radius:6px;height:10px;overflow:hidden;min-width:90px}
.bar{height:100%;border-radius:6px}
.split{display:flex;height:14px;border-radius:4px;overflow:hidden;margin:8px 0 4px}
.kv{display:flex;flex-wrap:wrap;gap:8px 18px;font-size:13px;margin:6px 0 12px}
.kv b{font-weight:600}
.tag{display:inline-block;background:oklch(82% .095 68/.14);color:#EBA95C;border-radius:6px;
padding:2px 8px;font-size:12px;margin:2px 4px 2px 0}
.tag.warn{background:oklch(70% .18 25/.15);color:#e06455}
details{margin:8px 0}
summary{cursor:pointer;font-size:13px;color:#EBA95C;font-weight:600}
.note{font-size:12.5px;color:#c9d2e2;background:#141b2c;border-radius:8px;padding:8px 12px;margin:8px 0}
.disc{font-size:12px;color:#98a2b8;background:#101827;border:1px solid #232c40;border-radius:12px;
padding:16px 22px;margin:16px 0}
@media print{.card,.disc{break-inside:avoid} body{background:#fff}}
"""


def _factor_name(code: str, factors: dict) -> str:
    return factors.get(code, FACTOR_CN.get(code, code))


def _risk_role(code: str, top_contrib: dict, rank_map: dict) -> str:
    c = top_contrib.get(code)
    if c is None:
        return "影响较小"
    r = rank_map.get(code)
    if c > 0 and r and r <= 3:
        return f"主要风险来源 第{r}位"
    if c > 0:
        return "有正风险贡献"
    return "负贡献（相对分散）"


def _missing_text(missing: list) -> str:
    """missing[] 兼容字符串或 {code/ts_code, reason/message} 字典。"""
    parts = []
    for m in missing or []:
        if isinstance(m, dict):
            label = m.get("code") or m.get("ts_code") or ""
            reason = m.get("reason") or m.get("message") or ""
            parts.append(f"{label}（{reason}）" if reason and label else (label or reason))
        else:
            parts.append(str(m))
    return "、".join(p for p in parts if p)


def render(bundle: dict, summary: dict) -> str:
    inp = bundle.get("input") or {}
    resp = bundle.get("responses") or {}
    cat = (resp.get("catalog") or {})
    diag = (resp.get("portfolio_diagnosis") or {})
    style = (resp.get("market_style") or {})
    stress = (resp.get("stress_test") or {})

    d = diag.get("data") or {}
    s_data = stress.get("data") or {}
    m_data = style.get("data") or {}
    c_data = cat.get("data") or {}

    factors = {f.get("code"): f.get("name") for f in (c_data.get("factors") or [])}
    uni_meta = next((u for u in (c_data.get("universes") or [])
                     if u.get("id") == inp.get("universe")), {})
    release = uni_meta.get("current_release_id") or "—"
    as_of = uni_meta.get("current_as_of") or "—"

    summ = d.get("summary") or {}
    ra = d.get("risk_attribution") or {}
    score = summ.get("portfolio_risk_score")
    profile = summ.get("style_profile") or []
    holdings = d.get("holdings") or []
    missing = d.get("missing") or []

    top_contrib = ra.get("top_stock_contributions") or {}
    rank_map = {code: i + 1 for i, (code, _) in enumerate(
        sorted(top_contrib.items(), key=lambda kv: -abs(kv[1])))}

    name = esc(summary.get("strategy_name") or "策略组合")
    diag_date = esc(summary.get("diagnosis_date") or inp.get("date") or "—")
    uni_label = {"all": "全市场", "hs300": "沪深300", "zz500": "中证500",
                 "zz1000": "中证1000"}.get(inp.get("universe"), inp.get("universe"))
    now = datetime.now().strftime("%Y-%m-%d %H:%M")

    # ── 三句话看懂 ────────────────────────────────────────────
    tags = summary.get("style_tags") or []
    tag_txt = "、".join(
        f"{esc(_factor_name(t.get('factor',''), factors))}"
        f"{POS_CN.get(t.get('positioning'), '')}（{fexp(t.get('exposure'))}）"
        for t in tags[:3]) or "风格特征不显著"
    rs = summary.get("risk_split") or {}
    mkt = summary.get("market_risk") or {}
    median = mkt.get("median")
    score_pos = ""
    if score is not None and median is not None:
        score_pos = "高于市场中位" if score > median else ("低于市场中位" if score < median else "接近市场中位")
    worst = summary.get("worst_scenario") or {}
    worst_line = "—"
    if worst:
        worst_line = f"{esc(worst.get('name'))} 情景下约 {fpct(worst.get('total_loss'), 1, signed=True)}"

    # ── 持仓速览表 ────────────────────────────────────────────
    holding_rows = []
    for h in holdings:
        code = h.get("ts_code") or ""
        exps = h.get("exposures") or {}
        top2 = sorted(exps.items(), key=lambda kv: -abs(kv[1] or 0))[:2]
        feat = "、".join(f"{esc(_factor_name(k, factors))} {fexp(v)}"
                         for k, v in top2) or "—"
        holding_rows.append(
            f"<tr><td><b>{esc(h.get('name') or code)}</b><br>"
            f"<span style='color:#8b96ab;font-size:12px'>{esc(code)}</span></td>"
            f"<td>{fpct(h.get('normalized_weight'), 1)}</td>"
            f"<td>{fscore(hs) if (hs := h.get('risk_score')) is not None else '—'}</td>"
            f"<td>{feat}</td>"
            f"<td>{esc(_risk_role(code, top_contrib, rank_map))}</td>"
            f"<td>{contrib_span(top_contrib.get(code))}</td></tr>")
    hold_tbl = ""
    if holding_rows:
        hold_tbl = ("<table><tr><th>标的</th><th>权重</th><th>个股风险分</th>"
                    "<th>最显著风格暴露</th><th>在组合中的角色</th><th>风险贡献</th></tr>"
                    + "".join(holding_rows) + "</table>")
    else:
        hold_tbl = "<p class='sub'>未返回个股明细。</p>"

    # ── 组合风格表 ────────────────────────────────────────────
    exposures = (d.get("exposures") or {})
    pf_exp = exposures.get("portfolio") or {}
    bench_missing = not exposures.get("benchmark")
    style_rows = []
    for p in profile:
        code = p.get("factor") or ""
        exp_val = pf_exp.get(code, p.get("exposure"))
        style_rows.append(
            f"<tr><td><b>{esc(_factor_name(code, factors))}</b> "
            f"<span style='color:#8b96ab;font-size:12px'>{esc(code)}</span><br>"
            f"<span style='color:#8b96ab;font-size:12px'>{esc(FACTOR_DESC.get(code, ''))}</span></td>"
            f"<td>{fexp(exp_val)}</td>"
            f"<td>{ftier(exp_val)}</td>"
            f"<td>{esc(POS_CN.get(p.get('positioning'), '—'))}</td></tr>")
    style_tbl = ("<table><tr><th>因子</th><th>组合暴露</th><th>档位（人话）</th>"
                 "<th>模型判定</th></tr>" + "".join(style_rows) + "</table>")
    if bench_missing:
        style_tbl += ("<p class='note'>基准暴露未返回，本表以 0（全市场平均）为参照口径。</p>")

    # ── 风险从哪来 ────────────────────────────────────────────
    total_r = ra.get("total_risk")
    fr, sr = ra.get("factor_risk"), ra.get("specific_risk")
    split_html = ""
    if total_r:
        # 方差可加口径：σ² 占比
        fr_pct = ((fr or 0) ** 2) / (total_r * total_r) * 100 if total_r else 0
        sr_pct = max(0.0, 100 - fr_pct)
        split_html = (
            f"<div class='kv'><span>总风险 <b>{total_r:.1f}</b></span>"
            f"<span>风格风险 <b style='color:#EBA95C'>{fr_pct:.0f}%</b>（押注方向带来的）</span>"
            f"<span>个股自身风险 <b style='color:#b03a2e'>{sr_pct:.0f}%</b></span></div>"
            f"<div class='split'>"
            f"<div class='bar' style='width:{fr_pct:.1f}%;background:#EBA95C'></div>"
            f"<div class='bar' style='width:{sr_pct:.1f}%;background:#EBA95C'></div></div>"
            f"<p class='sub'>琥珀＝风格风险（组合整体押注方向带来的波动），沙金＝个股自身风险（单家公司自身波动）。"
            f"口径：模型风险拆解（{esc((diag.get('meta') or {}).get('aggregation') or '标准聚合')}）。</p>")
    elif ra.get("status") == "unavailable":
        split_html = f"<p class='note'>快照风险拆解暂不可用：{esc(ra.get('reason'))}</p>"
    fc = ra.get("factor_contributions") or {}
    fc_rows = "".join(
        f"<tr><td>{esc(_factor_name(k, factors))}</td>"
        f"<td>{fexp(pf_exp.get(k))}</td><td>{contrib_span(v)}</td></tr>"
        for k, v in sorted(fc.items(), key=lambda kv: -abs(kv[1] or 0)))
    fc_tbl = (f"<table><tr><th>因子</th><th>组合暴露</th><th>风险贡献</th></tr>{fc_rows}</table>"
              if fc_rows else "")
    ts_rows = "".join(
        f"<tr><td>{esc(k)}</td><td>第 {rank_map.get(k, '—')} 位</td>"
        f"<td>{contrib_span(v)}</td></tr>"
        for k, v in sorted(top_contrib.items(), key=lambda kv: -abs(kv[1]))[:10])
    ts_tbl = (f"<table><tr><th>个股</th><th>贡献排名</th><th>风险贡献</th></tr>{ts_rows}</table>"
              if ts_rows else "")
    risk_body = (split_html
                 + (f"<details><summary>展开明细：因子风险贡献</summary>{fc_tbl}</details>" if fc_tbl else "")
                 + (f"<details><summary>展开明细：个股风险贡献 Top{min(len(top_contrib), 10)}</summary>{ts_tbl}</details>" if ts_tbl else ""))

    # ── 压力测试 ──────────────────────────────────────────────
    srows = []
    for x in (s_data.get("summary") or []):
        tl = x.get("total_loss")
        srows.append(
            f"<tr><td><b>{esc(x.get('name'))}</b><br>"
            f"<span style='color:#8b96ab;font-size:12px'>{esc(SCENE_TYPE_CN.get(x.get('type'), x.get('type') or ''))}</span></td>"
            f"<td>{loss_cell(tl)}</td><td>{fpct(x.get('max_drawdown'), 1, signed=True)}</td>"
            f"<td>{loss_cell(x.get('benchmark_total_loss'))}</td><td>{tier_of_loss(tl)}</td></tr>")
    stress_tbl = ("<table><tr><th>情景</th><th>情景损益</th><th>压力回撤</th>"
                  "<th>基准损益</th><th>档位</th></tr>" + "".join(srows) + "</table>"
                  if srows else "<p class='sub'>未返回情景数据。</p>")
    worst_kpi = ""
    if worst:
        bl = worst.get("benchmark_total_loss")
        worst_kpi = (
            "<div class='glance'>"
            f"<div class='g-item'><div class='cap'>最坏情景</div>{esc(worst.get('name'))}"
            "</div>"
            f"<div class='g-item'><div class='cap'>该情景下损益</div>{loss_cell(worst.get('total_loss'))}"
            f"（最大回撤 {fpct(worst.get('max_drawdown'), 1, signed=True)}）</div>"
            f"<div class='g-item'><div class='cap'>同一情景基准</div>{loss_cell(bl)}"
            f"{'，组合相对基准更脆弱' if (bl is not None and worst.get('total_loss') is not None and worst['total_loss'] < bl) else ''}</div>"
            "</div>")
    rng = summary.get("loss_range")
    range_line = (f"<p class='sub'>共 {summary.get('scenario_count', len(srows))} 个启用情景，"
                  f"损益区间 {fpct(rng[0], 1, signed=True)} ~ {fpct(rng[1], 1, signed=True)}。</p>"
                  if rng else "")
    methodology = s_data.get("methodology") or {}
    meth_txt = esc(methodology.get("stress_explanation")
                   or methodology.get("loss_explanation") or "")

    # ── 市场风险分布参照 ──────────────────────────────────────
    risk_dist = ((m_data.get("risk") or {}).get("distribution")) or []
    dist_line = "、".join(
        f"{esc(x.get('level'))}档 {fpct(x.get('ratio'), 1)}" for x in risk_dist[:3])

    # ── warnings / notes ─────────────────────────────────────
    notes = summary.get("notes") or []
    warns = summary.get("warnings") or []
    note_html = "".join(f"<p class='note'>{esc(n)}</p>" for n in notes)
    warn_html = ("".join(f"<p class='note'>⚠ {esc(w)}</p>" for w in warns[:6])
                 if warns else "")

    # ── 因子覆盖 ─────────────────────────────────────────────
    cov = summary.get("factor_coverage") or {}
    cov_line = "、".join(
        f"{esc(_factor_name(k, factors))} {fpct(v.get('ratio'), 1)}"
        for k, v in list(cov.items())[:10]) if cov else "—"

    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
{_FONT_LINK}
<title>风险模型诊断：{name}（{diag_date}）</title><style>{CSS}</style></head>
<body>
<div class="hero"><div class="inner">
  <div class="brand">VIBE-TRADING GAOS · 香农风险管理</div>
  <h1>风险模型诊断：{name}（{diag_date}）</h1>
  <div class="meta"><span>股票池：{esc(uni_label)}</span>
  <span>持仓 {len(holdings)} 只</span>
  <span>数据版本 {esc(release)}</span><span>截面日期 {esc(as_of)}</span>
  <span>生成于 {now}</span></div>
</div></div>
<div class="wrap">

<div class="ai-note">本报告由 Vibe-Trading-GAOS 基于香农风险管理（ShannonAnalyze）接口数据自动生成，仅对持仓组合的既有风险特征做客观描述，
不构成任何投资建议、收益预测或调仓建议。历史压力情景不代表未来表现。</div>

<div class="card">
  <h2>三句话看懂</h2>
  <div class="glance">
    <div class="g-item"><span class="no">1</span><span class="cap">这个组合是什么脾气</span><br>
      {tag_txt}——即组合在对应风格维度上的相对倾向（模型口径，非操作建议）。</div>
    <div class="g-item"><span class="no">2</span><span class="cap">风险从哪来</span><br>
      组合风险分 <b>{fscore(score)}</b>（{esc(score_pos) if score_pos else '分值为模型相对分'}）；
      风格风险占 {fpct((rs.get('factor_pct') or 0) / 100, 0)}、个股自身占 {fpct((rs.get('specific_pct') or 0) / 100, 0)}。
      {'市场参照：' + esc(dist_line) if dist_line else ''}</div>
    <div class="g-item"><span class="no">3</span><span class="cap">极端行情下会怎样</span><br>
      {worst_line}。情景结果为模型估算，仅描述敏感性，不代表实际亏损。</div>
  </div>
  <div class="g-foot"><b>专业口径速览</b>｜风格：模型 {len(profile)} 因子截面暴露（σ）｜
  风险：快照风险拆解（风格 vs 特质）｜边界：仅描述既有特征，不构成投资建议。
  <details><summary>全部展开（因子释义）</summary>
  <table><tr><th>因子</th><th>含义（模型定义口径）</th></tr>
  {''.join(f"<tr><td>{esc(_factor_name(c, factors))}</td><td>{esc(FACTOR_DESC.get(c, ''))}</td></tr>" for c in factors)}</table>
  </details></div>
</div>

<div class="card">
  <h2>一、持仓速览</h2>
  <p class="sub">这张表告诉你：每只股票在组合里占多大权重、自身风险多高、最突出的风格特征，以及它对组合整体风险的贡献方向。</p>
  {hold_tbl}
  {'<p class="note">以下持仓未进入风险模型截面（数据缺失或已退市），未参与诊断：' + esc(_missing_text(missing)) + '</p>' if missing else ''}
</div>

<div class="card">
  <h2>二、组合风格</h2>
  <p class="sub">这张表告诉你：组合当前押注了哪些风格方向。档位词按模型统一口径给出，括号里的原口径为暴露值（σ）。</p>
  {style_tbl}
</div>

<div class="card">
  <h2>三、风险从哪来</h2>
  <p class="sub">把组合的整体波动拆成两部分：押注风格方向带来的（风格风险）和单家公司自身波动带来的（个股自身风险）。</p>
  {risk_body}
</div>

<div class="card">
  <h2>四、极端行情压力测试</h2>
  <p class="sub">把历史股灾、假设冲击等极端情景套用到当前持仓上，估算组合可能的表现。档位：≤-10% 高危｜-10%~-5% 中危｜-5%~+5% 温和｜≥+5% 正收益。</p>
  {worst_kpi}
  {stress_tbl}
  {range_line}
  {'<p class="sub">口径说明：' + meth_txt + '</p>' if meth_txt else ''}
</div>

<div class="card">
  <h2>附：数据来源与统计方法</h2>
  <div class="kv">
    <span>分析服务：<b>香农风险管理（ShannonAnalyze）</b></span>
    <span>数据版本：<b>{esc(release)}</b></span>
    <span>截面日期：<b>{esc(as_of)}</b></span>
    <span>诊断日：<b>{diag_date}</b></span>
    <span>请求股票池：<b>{esc(inp.get('universe'))}</b></span>
  </div>
  <p class="sub">因子数据齐全度：{cov_line}。市场风格观察区间为诊断日前约 20 个交易日。
  风险拆解口径：{esc((diag.get('meta') or {}).get('specific_risk_method') or '模型默认')}；
  风险窗口：{esc((diag.get('meta') or {}).get('risk_window_days') or '—')} 个交易日。</p>
  <details><summary>展开：接口原始警告与说明</summary>
  {''.join(f"<p style='font-size:12.5px;color:#98a2b8'>· {esc(w)}</p>" for w in warns) or '<p class="sub">无警告。</p>'}
  <p class="sub">本报告字段路径与数值均取自服务端原始响应（bundle 已随报告同目录保存供溯源），未做人工修改。</p>
  </details>
</div>

<div class="disc">
  <b>免责声明</b><br>
  本报告由系统自动生成，所依据的因子暴露、风险拆解与情景损益均为风险模型的估算结果，存在模型与数据局限。
  报告内容仅描述组合的既有风险特征与历史/假设情景下的敏感性，不构成证券买卖建议、调仓方案、收益承诺或对未来表现的预测；
  正/负贡献仅表示对历史区间或模型情景的影响方向，不得外推。历史压力情景不代表未来实际亏损上限。
  如需个性化投资建议，请咨询具备相应资质的投资顾问。
</div>
</div>
<script>window.addEventListener('beforeprint',()=>document.querySelectorAll('details').forEach(d=>d.open=true));</script>
</body></html>"""
