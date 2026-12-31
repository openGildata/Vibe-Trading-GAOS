# Vibe-Trading-GAOS · 实现逻辑说明

> 本文档说明系统的**完整实现逻辑**:架构分层、数据模型、生成/回测/取数/引擎/指标/动态选股等核心流程、沙箱安全、前端交互、API 与配置。与当前代码保持一致。
> 面向:需要理解、维护或二次开发本项目的工程师。快速上手见 [README.md](../README.md)。

---

## 1. 设计哲学(三条不可动摇的底线)

1. **LLM 只产出代码,永不接触数字。** 行情、成交、净值、指标全部由确定性的 Python 引擎计算,大模型不参与任何数值生成,杜绝"幻觉出收益"。
2. **一切数据来自真实数据源。** 行情/基准/标的解析/选股/成分/因子全部经聚源 MCP——**只走细化数据集端点 `aidata-assistant-srv-api`(具名工具,列名稳定、更精准)**;2026-11-11 起取消综合问数 `aidata-assistant-srv-data`(`FinGeneralQuery`)回退(该端点对同一问法约半数返回实时快照表,形态不稳定),`FinGeneralQuery` 仅在 `mcp_client` 中保留为可选互验通道，当前仓库不调用。本地 SQLite 仅作缓存加速。取数失败即抛错、回测标记失败,**绝不静默伪造兜底数据**。
3. **版本不可变 + 结果可复现。** 策略每次修改生成新版本(不覆盖),每条回测记录绑定"版本代码哈希 + 参数快照",任何历史结果都能精确复现。

---

## 2. 技术栈与总体架构

- 后端:FastAPI + Uvicorn;数据:pandas;LLM:任意 OpenAI 兼容协议;外部数据:聚源 MCP(HTTP JSON-RPC,生产取数仅 `-api` 具名数据集端点;`-data` 综合问数保留为可选互验通道)。
- 持久化:本地 SQLite 单文件库(业务库与行情缓存同库,默认 `data/vibequant.db`,由 `config.toml` 的 `[storage].path` 配置)。
- 前端:单文件 `static/index.html`,原生 JS + ECharts(本地 `static/vendor/echarts.min.js`,离线可用),无构建。
- 隔离:回测与影子盘引擎执行均在**独立子进程**(`multiprocessing` spawn)中,带超时终止。
- 防线:**账号会话鉴权中间件**(`/api/*` 除放行名单外须带 `X-Auth-Token`,策略数据按 `owner_id` 隔离)+ 可选 `VQ_TOKEN` 接口鉴权中间件 + 生成/回测**并发信号量**(超额 429);启动时 `db.recover_zombies()` 把重启遗留的 running/pending 回测与诊断标记 failed。

```
                         ┌──────────────────────────────────────────┐
   浏览器 (index.html)   │              FastAPI (main.py)            │
  ┌──────────────────┐   │  路由 + 后台回测/生成线程调度             │
  │ 对话区 / 会话列表 │◄─┼─► /api/generate  /api/backtests  ...      │
  │ 产物面板 / 图表   │   │        │                 │               │
  └──────────────────┘   └────────┼─────────────────┼───────────────┘
                                  ▼                 ▼
                          ┌──────────────┐   ┌──────────────────┐
                          │  agent.py    │   │  runner.py       │
                          │ LLM 编排+自修复│   │ 子进程回测(spawn)│
                          └──────┬───────┘   └────────┬─────────┘
             resolve/screen/     │                    ▼
             constituents        │   ┌────────────────────────────┐
             (agent 工具)         │   │ engine/backtest·sdk·metrics│ 主循环/接口/指标
                                 │   └─────────────┬──────────────┘
                                 ▼                 ▼
                          ┌──────────────┐   ┌──────────────────┐
                          │ mcp_client.py│◄──┤ data_service.py  │ 取数+缓存(行情/因子)
                          │ 聚源 MCP 双端点│   └────────┬─────────┘
                          └──────────────┘            ▼
                          sandbox.py AST 校验   ┌──────────────┐
                                                │  db.py DAO   │→ SQLite
                                                └──────────────┘
```

---

## 3. 目录与模块职责

```
app/
  main.py          FastAPI 路由、请求模型(参数校验)、VQ_TOKEN 鉴权 + 账号会话鉴权中间件、并发闸、后台回测/生成线程调度、香农风险管理总览聚合、静态托管
  config.py        读取项目根 config.toml + 环境变量 VQ_* 覆盖
  auth.py          账号体系:手机号注册/密码登录、PBKDF2 口令、会话表、owner_id 数据隔离与无主历史策略认领
  admin.py         管理员控制台:内置 admin 账号(is_admin 标记+幂等创建)、使用记录 vq_activity(关键动作统一落库,写失败不阻断业务)、注册用户/使用记录查询(关键词/时间区间/动作筛选+分页)(见 §5.15)
  agent.py         LLM 编排:生成 generate / 迭代 refine / 修复 repair 共用 _code_loop;统一 LLM 出口 _chat 记录耗时与 token;沙箱校验失败报错回传自修复;工具 resolve_security/screen_stocks/index_constituents;选股类工具使用后 emit warn 口径提示(前视偏差披露)
  sandbox.py       AST 白名单校验(import 名单 / 危险内建 / 反射逃逸拦截 getattr·type·dir / dunder / with / 必要结构)
  runner.py        子进程回测:取数(行情+按需因子)→ 受限 exec → 引擎 → 指标;spawn + 超时 terminate(回测与影子盘共用,影子盘核心 run_shadow_core 也在其中)
  shadow.py        影子账户(模拟盘):主进程取数 + 复用 BacktestEngine 子进程执行(VQ_SHADOW_TIMEOUT 超时),账户级互斥、版本换绑同步、latest_trade_date 交易日对齐
  jobs.py          内存 job 存储:AI 生成/迭代异步任务的执行步骤/结果/错误(轮询进度用;仅保留最近 MAX_JOBS=50 个已完成 job)
  logger.py        统一日志:控制台 + 可选滚动文件(VQ_LOG_FILE,主进程滚动/子进程追加),两个 sink 统一 UTF-8(Windows 管道下控制台默认 GBK,按 UTF-8 解码的终端会乱码),绝不打印 token 与完整 prompt
  mcp_client.py    聚源 MCP 客户端:细化端点 call_api_tool(生产取数唯一出口)、综合问数 fin_query(可选互验,当前不调用)、超时重试、markdown 表解析、行情列名标准化、标的解析(语境路由+错码护栏)
  data_service.py  get_bars(缓存/出网,复权缓存带 TTL、短区间自动扩窗、缓存键 v2)、证券简称批量 get_stock_names(AShareLiveQuote 单请求批量 → CompanyBasicInfo 逐只兜底,secname 缓存)、基准与交易日历、get_valuation/get_financial_history/get_industry(因子)、screen_stocks/index_constituents(选股/成分)
  engine/
    backtest.py    日线回测引擎主循环、撮合、涨跌停(板块幅度+ST/停牌/T+1)、成本滑点、净值曲线、期末持仓快照
    sdk.py         策略唯一可见的运行时接口(Bar/Position/Portfolio/Context/order_*)
    metrics.py     绩效指标计算(全部由引擎真实数字推导)
  db.py            DAO(strategy / strategy_version / backtest_run / shadow_account / shadow_position / shadow_trade / shadow_curve)+ 旧库列迁移 + recover_zombies + list_strategy_risk(香农风险管理总览)
  shannon.py       香农风险管理 ShannonAnalyze MCP 客户端:catalog 探活/持仓诊断/市场风格/压力测试(catalog→校准诊断日→三场景→摘要)
  risk_report.py   风险诊断 HTML 报告渲染(深色封面/三句话看懂/持仓速览/风格/风险拆解/压力情景/数据溯源/免责)
  optimizer.py     策略参数寻优:数值参数邻域采样→逐候选子进程回测→评分择优(年化为主+回撤惩罚+夏普/卡玛+胜率偏移,成交/样本下限过滤);只改写 STRATEGY_PARAMS 字面量、不碰策略骨架,提升不足门槛保持原版本(见 §5.12)
  realtime.py      盘中实时:聚源实时行情(AShareLiveQuote)/个股与指数分时(AShareTickQuote·AStockIndexTickQuote)/指数快照(IndexLiveQuote),内存级短 TTL 缓存(实时 15s/分时 50s/交易日 300s),多客户端轮询不重复出网(见 §5.13)
static/index.html  单页前端(对话 + 会话管理 + 策略库 + 香农风险管理总览 + 影子账户 + 产物面板 + ECharts)
strategies/
  demo_dual_ma.py  演示模板(无 LLM 也能端到端;兼 Agent few-shot 校准样例)
```

---

## 4. 数据模型(`db.py`)

业务四表体现"版本不可变 + 结果可复现",影子盘四表支撑模拟账户:

| 表 | 关键字段 | 说明 |
|---|---|---|
| `strategy` | `id, name, description, pinned, created_at, gen_trace` | 一个策略会话。`name` 取 prompt 前 60 字,`description` 存**完整原始需求**(重开会话时回显为用户气泡);`gen_trace` 存生成/迭代/修复全过程步骤 JSON(**可追加**,历史会话回放决策过程;选股 warn 口径提示也在其中) |
| `strategy_version` | `id, strategy_id, ver, code, params_json, source(ai/human/template/fix/optimize), code_hash, created_at` | `UNIQUE(strategy_id, ver)`;修改/迭代/修复/寻优即 `ver+1` 新增,旧版本永不改动 |
| `backtest_run` | `id, version_id, strategy_id, status, start_dt, end_dt, init_cash, params_snapshot, metrics_json, equity_curve_json, trades_json, positions_json, diagnosis_status, diagnosis_json, report_html, error, duration_sec, created_at` | 回测记录挂**版本**并冻结**参数快照**(含 `code_hash`、`benchmark`),保证可复现;`positions_json` 为期末持仓快照(风险诊断输入),`trades_json` 成交与 `positions_json` 持仓元素均带 `name`(证券简称,前端展示用,旧记录无此字段降级只显代码),`diagnosis_*` 为香农风险管理诊断状态与摘要,`report_html` 为诊断报告全文(MEDIUMTEXT,约 20 KB/份;**存库不写容器磁盘**,重新打镜像部署不丢历史,删策略时随整行级联清理) |
| `shadow_account` | `id, name, strategy_id, version_id, cash, base_cash, status, last_run, created_at` | 影子账户:绑定创建时**版本快照**;`cash` 当前现金、`base_cash` 初始资金(收益率基准);`status=active/paused`;新建时 `last_run` 置为**前一交易日**(`latest_trade_date(prev=True)`),首次运行即用最新交易日行情完成建仓 |
| `shadow_position` / `shadow_trade` / `shadow_curve` | — | 账户当前持仓(含 `name` 证券简称与最新收盘价)、成交流水(含 `name`)、逐日净值曲线(曲线点带**当日真实 cash**) |

账号三表(`auth.py` 建表,见 §5.14):

| 表 | 关键字段 | 说明 |
|---|---|---|
| `vq_user` | `id, phone(UNIQUE), password, org_name, person_name, is_admin, created_at` | 账号。`password` 为 PBKDF2-HMAC-SHA256(20 万轮 + 随机盐)的 `salt$hash`,**不落明文**;`is_admin` 管理员标记(存量库由 `admin.init` 自动补列) |
| `vq_session` | `token(PK), user_id, expires_at, created_at` | 登录会话:随机 48 hex token,7 天 TTL,换用户即校验 |
| `vq_activity` | `id, user_id, phone, action, detail, ip, created_at` | 系统使用记录(管理员查询,见 §5.15):注册/登录/登出/AI生成/迭代/AI修复/回测/风险诊断/优化/影子盘运行;`detail` 只存短摘要(prompt 前 40 字),不落口令;`user_id+phone` 双写 |

- `status` 状态机:`pending → running → done | failed | timeout`。
- `list_strategies()` 聚合出 `n_versions / n_runs / last_metrics`(最近一次 done 的指标),供侧栏展示;`list_shadow()` 附 `strategy_name / version_no / latest_ver / equity / n_pos`,前端按 `equity/base_cash` 算收益率、按 `latest_ver` 算"落后 n 版"角标。
- `list_strategy_risk()` 香农风险管理总观数据源:每个策略一行,取「优先已诊断 → 期末持仓更多 → 最近完成」的一条 done 回测(LEFT JOIN,未回测过的策略也出现、`run_id=NULL`),附 `n_runs / n_shadow`,供前端判断能否发起诊断。
- `strategy_detail()` 返回 `strategy + versions(按 ver 降序) + runs(最近 20)`,并附 `latest_code / latest_version_id`。
- **按账号隔离**:`strategy.owner_id` 判归属,`list_strategies(uid)` 只看自己的;报告读取与 job 轮询同判(他人凭据一律 404,不暴露存在性)。账号三表不进 `reset_data.py` 清理范围(清业务数据不清账号)。
- 旧库兼容:启动时自动 `ALTER TABLE` 补 `strategy.pinned / gen_trace / owner_id`、`backtest_run.positions_json / diagnosis_status / diagnosis_json / report_html`、`shadow_position.name / shadow_trade.name` 列;**带列名的 INSERT**(影子持仓/成交)保证迁移前后列序差异不影响写入。
- **僵尸恢复**:`recover_zombies()` 在 startup 把所有遗留 `running/pending` 的 `backtest_run.status` 与 `diagnosis_status` 标记 `failed`(error="服务重启中断"),避免前端永久轮询。

---

## 5. 核心流程

### 5.1 策略生成与对话式迭代(`agent.py` + `main.py:/api/generate | /api/strategies/{sid}/iterate` + `jobs.py`)

生成与迭代都是**异步 job**:前端 `POST` 立即拿到 `job_id`,后台线程边跑边把**执行步骤**写入内存 job 存储(`jobs.py`),前端轮询 `GET /api/generate/{job_id}` 实时渲染步骤(解析需求 → 模型生成第 N 轮 → 标的解析工具调用 → 沙箱校验/自修复 → 入库)。

```
POST /api/generate {prompt} → jobs.create() → 起线程 _gen_task → 返回 {job_id}
_gen_task:
  prompt
    │  system = SDK_DOC(引擎接口约定 + 硬性规则 + 双均线/Top-K 示例)
    ▼
  LLM(OpenAI 兼容) ──tool_calls──► resolve_security(中文名→聚源代码,走 MCP)  ── emit("tool", …)
    │  拿到真实代码后继续生成
    ▼
  _extract_code(从 ```python 代码块取代码)
    ▼
  sandbox.validate(code) ── 有问题 ──► 报错原文回传 LLM 自修复(≤3 轮)   ── emit("fix", …)
    │ 通过                                                              ── emit("check", …)
    ▼
  _extract_params(受限 ast.literal_eval 取 STRATEGY_PARAMS)
    ▼
  db.create_strategy(prompt[:40]) + db.save_version(code, params, source="ai")  ── emit("done", …)
    ▼
  jobs.finish(result={strategy_id, version_id, ver, code, rounds})
GET /api/generate/{job_id} → {status: running|done|failed, steps[], result?, error?}
```

要点:
- **模型工具**(第 1 轮开放 `tools`,后续轮次关闭):`resolve_security`(中文名→聚源代码);配置 `-api` 端点时额外提供 `screen_stocks(query, topk, board)`(多因子选股,`board` 客户端板块过滤)与 `index_constituents(index_name)`(指数成分)。候选池一律取真实代码。
- **轮次预算解耦**:工具调用(解析/选股/成分)**不计入** `AGENT_MAX_FIX_ROUNDS`,仅设总调用上限 `AGENT_MAX_FIX_ROUNDS+8` 防死循环;自修复(代码校验失败)最多 3 轮。返回的 `rounds` = 代码生成尝试次数。
- **自修复**:沙箱不通过时把问题列表原文作为 user 消息回传要求重出完整代码块。
- **统一 LLM 出口**:`_chat` 记录每次调用的耗时、模型与 token 用量(输入/输出),**不落 prompt 与代码正文**,便于成本观测与卡点定位;生成前还会把 `STRATEGY_PARAMS` 摘要成一行可读文本 emit 给前端。
- **对话式迭代(B2)**:`POST /api/strategies/{sid}/iterate {prompt}` 把**当前最新版本代码 + 原始需求 + 增量修改指令**交给 `agent.refine_strategy`(与 repair 共用 `_code_loop`),"在现有代码基础上修改",产物经沙箱校验后 `save_version` 为**同策略新版本**(原版本保留可对比)。前端在策略会话内发消息默认走迭代,新会话才走新建。
- **AI 修复(B 链路)**:`POST /api/strategies/{sid}/fix {run_id}` 读取失败回测的 error(含 traceback 尾部)回传 LLM 修代码,存为 `source="fix"` 新版本;修复步骤 `append_gen_trace` 追加进轨迹。
- **前视偏差披露(B1 一期)**:模型调用 `screen_stocks/index_constituents` 构建候选池后,`emit("warn", …)` 记录"候选池按生成日(YYYY-MM-DD)市场条件筛选,回测历史区间存在选择偏差"——进 `gen_trace` 可回放,前端以琥珀警示样式展示。
- **步骤上报**:`generate_strategy(prompt, emit=...)` 每步 `emit(kind, text)`,`kind ∈ {info, gen(每步推理), think(模型思路), tool(数据工具结果,已按轮合并), check(沙箱通过), fix(问题/自修复), warn(口径警示), done(入库)}`。
- **并发闸**:`/api/generate` 与 `/api/iterate` 共享 `_GEN_SEM`(默认 2),超额直接 429。
- 未配置 `VQ_LLM_API_KEY` 时 `POST /api/generate` 直接 400,前端自动回退到同步的 `/api/demo` 演示模板(见 §7)。

### 5.2 回测(`main.py:/api/backtests` + `runner.py`)

```
POST /api/backtests {version_id, start, end, cash, benchmark}
  │  校验(D3):start/end 须 YYYYMMDD 真实日期、start<end、cash>0(违规 422/400 中文文案)
  │  并发闸:_BT_SEM(默认 3)acquire 失败 → 429
  │  读版本 → 建 run(status=pending, 冻结 params_snapshot{params, code_hash, benchmark})
  │  起后台线程 _run_task(rid, code, ...) 立即返回 {run_id, status:"running"}(finally 释放信号量)
  ▼
_run_task → runner.run_in_subprocess(payload, timeout=BACKTEST_TIMEOUT_SEC)
  │  multiprocessing spawn 子进程执行 _worker → run_backtest
  ▼
run_backtest:
  1) _load_strategy: sandbox.validate → exec 到受限 ModuleType(注入 order_* 函数)
  2) universe = STRATEGY_PARAMS["universe"];空→报错;>MAX_UNIVERSE(30)→报错
  3) 取行情(并行, ThreadPoolExecutor=min(池大小, MCP_MAX_CONCURRENCY)):
       for code in universe: get_bars(前复权); 单只失败/表结构异常/无数据 → 记入 no_data / fetch_err(跳过, 不拖垮整轮);
       全部无数据 → 报错
     证券简称补全: 行情表缺「证券简称」列时(具名接口不含该列), get_stock_names 对缺名标的批量补 meta[code].name
     取因子(按需:-api 端点可用且策略代码引用了对应字段名才拉取, 见 §5.7):
       get_valuation 日频估值→并入当日 bar;  get_financial_history 财务→按"报告期+90天"滞后前向填充到日;
       get_industry → meta {code: 行业}
     bench_df = get_benchmark(start, end, code=benchmark)  # 基准日线(不复权)同时充当交易日历; dates = sorted(bench.keys())
  4) BacktestEngine(mod, universe, bars, bench, dates, cash, meta).run() → {trades, equity_curve, logs} 或 {error}
  5) metrics.compute(equity_curve, trades, cash);附 universe/benchmark/no_data_universe/fetch_errors
  │
  ▼  回主进程
db.set_run_status(rid, "done", metrics, curve, trades, duration)  # 失败则 failed/timeout + error
```

前端拿到 `run_id` 后**每 3 秒轮询** `GET /api/backtests/{rid}`,直到 `status ∈ {done, failed, timeout}`(上限 240 次,约 12 分钟,匹配长区间首取)。

> 为什么子进程:策略代码是用户/LLM 提供的任意 Python,即使过沙箱仍需进程级隔离 + 超时兜底,防止死循环/异常拖垮服务。Windows spawn 要求顶层函数可 pickle,故 `app.main` 顶层无副作用。
> 失败留痕:error 字段存"首行异常 + traceback 尾部 1600 字",首行给前端展示、尾部供 AI 修复(`/api/strategies/{sid}/fix`)定位。

### 5.3 数据获取(`data_service.py` + `mcp_client.py`)

**端点**:`config.MCP_API_URL`(`-api` 具名数据集,**生产取数唯一端点**;默认由 `MCP_URL` 改写服务名自动派生,可 `VQ_MCP_API_URL` 覆盖,显式置空则取数直接抛错)。`config.MCP_URL`(`-data` 综合问数 `FinGeneralQuery`)不再用于生产取数,仅作为派生 `-api`/香农端点的基址与可选互验通道(2026-11-11 取消回退:该端点对同一问法约半数返回实时快照表,回退只是把失败拖成更晚的失败)。`mcp_client.api_available()` 判定 `-api` 是否启用(因子拉取与选股类 Agent 工具据此开关)。请求经 `ThreadPoolExecutor` 并行 + `_sem` 并发限流 + **超时指数退避重试(3 次)**;兼容 SSE `data:` 包装;`content[0].text` → 业务 `code!=0` 抛错 → `results[*].table_markdown` → `_markdown_to_df`。

- `get_bars(code, start, end, adjust="前复权")`:
  1. **短区间自动扩窗**:请求区间不足 14 天时,起始日自动前移 14 天(`req_start`)——避免聚源对超短区间返回实时快照表(影子盘逐日补跑场景依赖);缓存键用扩展后的 `v2|code|adjust|req_start|end`(**v2**:行情缓存键升级,旧缓存无「证券简称」列直接失效重取)。
  2. 精确键命中 `bars_cache` 且**未过期**(`fetched_at` 在 TTL 内)→ 直接返回(不出网);过期视为未命中重新出网。
  3. **同尾扩展命中**:精确键未命中时,查找"同 code|adjust、结束日相同、起始更早"的宽区间缓存(≤24 条,取起始最接近 `req_start` 的一条且未过期),命中则切片复用——影子盘等逐日增长场景不会因 end 变化反复出网。
  4. 未命中 → `_fetch_daily`:只走具名行情(**股票 `StockDailyQuote` / 指数 `IndexDailyQuote` / 场内基金 `FundIntradayDailyQuote`**);未配置 `-api` 或接口失败**直接抛 `MCPError`**(runner 记为取数异常并披露),不回退综合问数。
  5. `normalize_bars` 标准化列名(`证券简称` 列映射为 `name`,具名接口路径无该列、由证券简称批量补全)→ 过滤到 `[start,end]` → 写回 `bars_cache`(带 `fetched_at`)。
- `normalize_bars`:聚源列名带单位且全/半角括号不统一(如 `收盘价(元)` vs `收盘价（元）`),用 `_canon` 归一 + `_PREFIX_MAP` 前缀匹配映射到标准列 `date/open/high/low/close/pre_close/volume/pct_chg/suspended/code`;数值列 `to_numeric`;缺 `date/close` 报错。
- `get_benchmark(start, end, code=000300.SH)`:基准指数日线(`不复权`),支持上证综指/沪深300 等,**同时充当交易日历**。
- `resolve_security(name)`:名称→聚源代码,**按语境路由具名接口**(2026-11-11 起不再走综合问数):常用指数/指数ETF 先本地别名表确定性命中;含 ETF/基金 → 只走 `FundShareLiveQuote`(全表扫描取**成交额最大**候选,过滤「暂无数据」占位行——实测返回顺序与流动性无关);指数语境(含「指」或 中证/国证/上证/深证/沪深/指数 族前缀) → `IndexLiveQuote` 优先、失败再走股票链(指南针类含「指」的股票);其余 → `AShareLiveQuote`→`CompanyBasicInfo`。**错码护栏**:基金语境结果必须是场内基金代码、指数族名称结果必须是指数代码,否则拒绝(实测股票链会把「黄金ETF」模糊匹配成中金黄金股票,静默错码比失败更危险)。返回 `{code, candidates, kind}`。
- `screen_stocks / index_constituents / get_valuation / get_financial_history / get_industry`:见 §5.6/§5.7,结果缓存于 `data_cache(kind,key,json_text)` 表;**空结果不缓存**(下次可重试)。
- `get_stock_names(codes)`(证券简称批量):缓存(`data_cache kind=secname`)命中不出网;未命中的走 **`AShareLiveQuote` 实时行情一次批量**(单请求返回聚源代码+股票名称列,任意多只约 3s);批量缺失的(退市股等)逐只 `CompanyBasicInfo` 兜底。runner(回测)/shadow(影子盘)在取数后调用,补全 `meta[code].name`——用于前端持仓/成交展示与 ST 涨跌停识别。

> 缓存:`bars_cache`(行情 CSV,带 `fetched_at`)+ `data_cache`(因子/成分/行业 JSON)。**复权数据带 TTL**(`_CACHE_TTL_DAYS`:前复权/后复权 7 天、不复权 30 天)——前复权序列在除权除息后整体重算,过期必须重取,否则重跑历史区间会用到过期复权价(D1 修复);不复权历史日线不变,放宽减少无谓出网。精确键未命中时先尝试同尾扩展命中;候选池越大/区间越长首次取数越慢,靠并行、超时上限与缓存缓解。

### 5.4 回测引擎(`engine/backtest.py` + `engine/sdk.py`)

**运行时对象**(`sdk.py`):
- `Bar`:某标的某交易日 OHLC/前收/量/涨跌幅/是否停牌;`extra`(dict)携带并入的**因子字段**(估值/财务),供 `cross_section` 读取。
- `Position`:`shares / avg_cost / last_buy_date`。
- `Portfolio`:`cash + positions`,`value(prices)` 估值,`holdings()` 当前持仓。
- `Context`:策略入口。`today`、`bar(code)`、`history(code,n,field)`(field 可为因子名)、`cross_section(field)`(标准列或因子,自动回退 `bar.extra`)、`industry(code)`/`meta(code)`(读引擎注入的静态元数据)、`universe`、`log()`。

**主循环**(`run()`,按基准日历逐交易日):
1. 组装 `day_bars`:遍历 universe,取当日有有效行情(非 NaN)的标的构造 `Bar`,并 append 到 `_hist[code]`。
2. 调 `handle_bar(ctx, day_bars)`;策略异常即终止并保留已生成曲线(返回 `error`)。
3. 计算当日 `equity = portfolio.value(收盘价)`,基准归一到初始资金,写入 `equity_curve`。

**防未来函数**:`history()` 取 `_hist[code][:-1]`,**不含当日**,只用截至昨日的历史。

**撮合规则**(收盘价撮合):
- 成本常量:`COMMISSION=万2.5(双边)`、`STAMP_TAX=万5(仅卖出)`、`SLIPPAGE=0.1%`。
- 买入:价 = `close*(1+slippage)`,成本含佣金;资金不足自动按手(100 股)缩量。
- 卖出:价 = `close*(1-slippage)`,扣佣金+印花税;记 `pnl_sign`(相对均价盈亏)。
- 拦截:停牌/无行情、**涨跌停**(B8 修复后口径:`_board_limit_pct` 按板块取幅度——ST 5% / 北交所 30% / 科创·创业板 20% / 主板 10%,ST 由 `meta` 简称识别——证券简称批量补全(`get_stock_names`)或行情 `name` 列透传;涨跌判定主算 `close/pre_close` 比值,不受数据源 pct_chg 单位影响,`pct_chg` 兜底且**小数制自适应**;缺涨跌依据的交易日计数进 logs 提示,涨停拒买、跌停拒卖)、**T+1**(当日买入不可卖)、非候选池标的。
- `order_target_percent(code,pct)`:按 `总值*pct` 与当前市值之差换算股数(不足一手忽略);`order_shares(code,±n)`:按手取整买卖。

### 5.5 指标计算(`engine/metrics.py`)

全部由 `equity_curve` / `trades` 真实数字推导:
`total_return / annual_return(252 日年化) / max_drawdown / sharpe(日收益均值/标准差×√252) / sortino(下行偏差) / calmar(年化/最大回撤) / n_trades / n_days / final_equity / bench_return / bench_annual(基准年化) / win_rate(卖出中盈利占比) / excess_return(总收益−基准收益)`。基准缺失时相应项为 `None`。

### 5.6 动态选股(候选池 + 横截面)

- **候选池**:`STRATEGY_PARAMS["universe"]` 可放 1~30 只(`MAX_UNIVERSE=30`)。引擎对**全部候选**取数并维护历史。
- **选股接口**:`ctx.universe`(候选全集)、`ctx.cross_section(field)`(当日横截面 `{code: 值}`,仅含有行情标的)。策略在候选池内按信号排序,选中的 `order_target_percent` 到目标权重,落选且持仓的清到 0。
- **周期接口**:`ctx.day_index`(当前是第几个交易日,0 起)。回测从区间首日起算;影子盘从账户建仓日起算,由库里的 `shadow_account.day_index` 保证**跨补跑连续**。周期性调仓一律写 `ctx.day_index % N == 0`。
- **典型模式**(提示词内置 Top-K 动量轮动示例):用 `ctx.day_index % rebalance_days == 0` 定调仓日,`ctx.history(code, lookback)` 算动量,`sorted` 选最强 K 只等权。
- **健壮性**:某候选在区间内无行情/取数失败 → 记入 `no_data_universe` / `fetch_errors`(前端标红)并跳过,不拖垮整轮;全部无数据 → 明确报错。
- **候选池来源**:生成期由模型调用 `index_constituents(指数)` 取成分股、或 `screen_stocks(条件)` 多因子筛选,得到**真实代码**再(截 ≤30)写进 `universe`;回测中候选固定,运行时"取最小 N 只/轮动"靠 `cross_section` 因子排序完成。
- **边界**:`universe` 仍在回测开始前固定(≤`MAX_UNIVERSE=30`);每日全市场级动态扩容(非静态池)与成分股**幸存者偏差/历史成分还原**未纳入。

### 5.7 策略常用因子数据(`data_service.py` 取数 → `runner` 并入 bar/meta → `engine` 暴露)

除日线 OHLCV 外,接入三类量化常用数据,经 `-api` 具名接口取回,并由 `runner` 按需用统一机制并入引擎:

| 因子类 | 来源工具 | 频率/口径 | 标准字段 | 并入方式 |
|---|---|---|---|---|
| 估值/规模 | `StockValueAnalysis` | **日频**(交易日快照) | `total_mv 总市值 · float_mv 流通市值 · free_float_mv 自由流通市值 · pe_ttm · pb · ps_ttm · pcf_ttm · dividend_yield 股息率 · peg` | 直接按交易日并入当日 `bar.extra` |
| 财务成长/质量 | `FinancialAnalysis` | 报告期(长表:指标名×报告期,日期在"时间"列) | `roe 净资产收益率 · rev_yoy 营收同比 · ni_yoy 净利同比` | 透视后按**生效日 = 报告期 + `FIN_LAG_DAYS(90)`** 前向填充到每个交易日 |
| 行业归属 | `StockBelongIndustry` | 静态(申万一/二/三级) | 一级行业名称 | 存入 `meta {code: {industry}}`,经 `ctx.industry(code)` |

**关键设计**:
- **防未来函数**:财务用"报告期 + 90 天披露滞后"作为生效日再前向填充(近似真实可得时点);估值是历史交易日快照;`ctx.history` 一律只用截至昨日值。
- **零侵入复用引擎**:因子字段并入 bar 的 `extra`,`ctx.history(code,n,"pe_ttm")`、`ctx.cross_section("total_mv")` 等**天然可用**(标准 OHLCV 与因子走同一接口);行业走 `ctx.industry`。
- **按需拉取(省开销)**:`runner` 先扫策略代码是否引用对应字段名(`data_service.VAL_FIELDS/FIN_FIELDS`、`"industry"`),**只在被引用时才取该类因子**,老策略零额外调用;前提是 `-api` 细化端点可用(`mcp_client.api_available()`),未配置时三类因子全部跳过、策略侧按缺失处理。
- **取数容错**:每类因子各自 `try/except`,失败返回空并**不缓存空值**(下次重试),某因子缺失只影响引用它的策略。
- **独立缓存**:`data_cache(kind,val|fin|ind, key, json_text)`(行情仍用 `bars_cache`)。

> 覆盖:日线(股/指)、成分股、多因子选股、估值/财务/行业因子。暂未接:分钟/tick、资金流向、技术指标(引擎可由价量自算)、研报/舆情等。

---

### 5.8 风险模型诊断(`main.py:/api/backtests/{rid}/diagnose` + `shannon.py` + `risk_report.py`)

回测完成后,基于**期末持仓快照**(引擎输出的 `final_positions`,停牌无行情用成本价近似)调用聚源网关 `ShannonAnalyze` 工具(香农风险管理)做三场景诊断,手动按钮触发、异步线程执行、前端轮询:

```
POST /api/backtests/{rid}/diagnose {universe:"all"}
  → 校验(回测 done / 期末有持仓 / 无进行中诊断) → diagnosis_status=running → 起线程
_run_diagnosis:
  1) catalog 探活:取 universe 的 current_as_of;若回测截止晚于最新截面
     → 诊断日校准为 as_of(权重沿用期末快照,notes 披露)
  2) 权重归一化(仅股票部分) → 组装单期快照 [{date, holdings:[{code,weight}]}]
  3) 三场景:portfolio_diagnosis(因子暴露/风险分/风险拆解)
           + market_style(诊断日前约 30 自然日,因子环境/市场风险分布)
           + stress_test(全部启用极端情景)
  4) summarize():提取前端摘要(风险分/风格 Top3 标签/方差口径风险拆解/最坏情景)
  5) risk_report.render():渲染单文件中文 HTML 报告 → 返回 (摘要, HTML),不落容器磁盘
  6) set_diagnosis(done, 摘要含 report_url, report_html=HTML):状态/摘要/报告同一条 UPDATE 入库;
     失败则 failed+错误信息(前端可重试),running/failed 一律清空 report_html,不留孤儿报告
```

- **内部护栏**:单情景 `|损益|>50%` 或与基准背离 >30pp 时在摘要中记录核验标志，报告和页面摘要不显示提示。
- **口径**:风险拆解按方差可加(σ² 占比);暴露档位人话化(接近平均/略偏高/轻度偏爱/明显偏爱/强烈偏爱);红涨绿跌。
- **前端交互**(对话流 + 独立 tab):产物面板「策略代码 / 回测报告」旁有金色高亮的「✦ 风险诊断」平级 tab——未诊断显示功能引导卡,诊断中显示进度,完成后 KPI 摘要 + **iframe 内嵌报告全文**(自适应高度,无需下载);对话流中回测结果卡有「✦ 风险诊断」金色入口,触发后在对话里出现"诊断进行中"消息,完成后追加风险体检结果卡(迷你 KPI + 跳转按钮);欢迎页有香农风险管理能力横幅。
- **边界**:用期末单期快照近似整个持有期(非逐次调仓快照);诊断对象是回测组合的历史截面,不构成投资建议。

### 5.9 影子账户（模拟盘,`shadow.py` + `/api/shadow*`)

把策略库策略加入实盘行情,用虚拟资金逐日模拟运行。侧栏「Vibe-trading / 策略库 / 香农风险管理 / 影子盘」四视图平级:

- **账户模型**:创建时绑定策略**当前版本快照**(`shadow_account.version_id`,策略后续更新不自动影响影子盘)、初始资金(`base_cash`,收益率基准);`last_run` 记录最后运行交易日,**新建账户自动置为前一交易日**(`shadow.latest_trade_date(prev=True)`,以沪深300 日历为准)——首次点「运行」即可用最新交易日行情完成建仓。
- **版本同步(B14)**:`list_shadow()` 返回账户绑定版本与策略 `latest_ver`,前端卡片显示「落后 n 版」角标 + 「同步到最新版本」按钮(`POST /api/shadow/{aid}/sync`,confirmBox 二次确认);同步仅**换绑 version_id**,资金/持仓/净值曲线全部保留;账户运行中拦截同步。
- **运行逻辑**(手动「运行」按钮,可随时补跑;B15 修复后**引擎执行进子进程**):
  1) 主进程只做数据准备:以「last_run 之后」的交易日为待跑区间(最长补 120 自然日),一次拉齐「历史 240 自然日 + 待跑区间」行情(长区间走历史日线接口,避免超短区间被聚源返回实时快照表);universe 读**版本参数快照**(不在主进程 exec 策略代码);
  2) `runner.run_in_subprocess` 子进程内执行 `run_shadow_core`:复用回测引擎 `BacktestEngine`——注入账户现金/持仓、预填 `_hist` 历史(策略 `history()` 防未来函数)、因子按需并入、逐日撮合(T+1/涨跌停/停牌/成本与回测同一套规则);
  3) 超时 `VQ_SHADOW_TIMEOUT`(默认 300s)终止,死循环策略不再卡死服务线程;账户级 `_running` 互斥锁在 finally 释放;
  4) 落库:现金、持仓(含最新收盘价)、成交流水、逐日净值曲线(曲线点带**当日真实 cash**,B17 顺带修复)、策略模块级状态 `state_json` 与交易日序号 `day_index`。
- **并发闸**:影子运行与回测共享 `_BT_SEM`,超额 429。
- **模块级状态跨补跑续接**:`runner._load_strategy` 每次补跑都新建模块重新 `exec`,状态若不落库就会归零——提示词示例曾教的 `_state["day"] += 1` 配 `day % 5 == 1` 调仓,逐日补跑时 `day` 恒为 1、**5 日调仓退化成每日调仓**(实测 15 个交易日调仓 15 次而非 3 次),而生产库里 110 个版本有 70 个是这种写法。现在:
  - `sandbox.module_state_names(code)` 按 AST 取模块体被赋值的名字(排除 `STRATEGY_PARAMS`、函数、import、注入的下单函数);
  - 补跑前 `restore_state` 还原、补跑后 `snapshot_state` 快照,`set`/`tuple` 打标编解码,逐字段做 JSON round-trip 校验;
  - `state_json`/`day_index` 与 `last_run` **同事务**写入(`db.save_shadow_run`),崩溃一起回滚,计数器不会重复前进;
  - 存不下的字段(如 DataFrame、整数键 dict)剔除并写 WARNING,同时进 `caveats` 一路披露到接口返回,不静默背离;
  - 换绑版本(`db.set_shadow_version`)清空 `state_json`(新旧版本状态结构不同)但**保留 `day_index`**(它是账户日历位置,与绑哪个版本无关)。
- **已知边界**:回测的 `day_index` 原点是区间首日、影子盘是账户建仓日,两者**相位不同**(各自内部确定且连续,不保证与某次回测逐位对齐);运行以数据源最新收盘日为界,盘中不产生当日成交;超 120 天需分段多次补跑。
- **前端**:账户卡(净值/收益/持仓/现金/运行/暂停/删除)点击展开——KPI(总资产=现金+市值、收益率按 `equity/base_cash`、初始资金) + 净值曲线(ECharts) + 最近成交 + 当前持仓盈亏;「添加策略」模态从策略库选择并设定初始资金。`GET /api/shadow/{aid}` 详情附 `market_value`(持仓市值)。
- **盘中实时**:卡片数据源为实时快照(实时净值/今日盈亏/总收益),点击卡片打开盘中详情弹窗(分时估值曲线叠加基准、个股分时切换、30 秒自动刷新),详见 §5.13。

### 5.10 香农风险管理总览视图(`main.py:/api/shannon/overview` + `db.list_strategy_risk`)

把散落在各回测记录里的风险诊断聚合成**策略级报告列表**,前端侧栏第四个平级视图「香农风险管理」:

```
GET /api/shannon/overview
  → db.list_strategy_risk()   # 每策略一条代表回测(优先已诊断→持仓多→最近完成)
  → _shannon_item(row)        # 诊断状态归一:running/failed 之外的空摘要按持仓情况映射
                              #   ready(可发起,有期末持仓) / no_position(空仓) / no_backtest(从未回测)
  → _shannon_stats(items)     # 跨策略汇总 KPI:已诊断数/进行中/失败/待诊断、平均与最高风险分、
                              #   市场风险中位数、最坏情景亏损、带影子盘的策略数
  ← {available, service, stats, items[]}
```

- **items 条目**:策略名/描述/最新版本、代表回测的区间与指标(总收益/夏普/最大回撤)、诊断摘要(风险分 `risk_score`、风格 Top3 标签、因子/特质风险占比、最坏情景与损益区间、市场风险参照、`report_url`、notes/warnings/missing)。
- **前端交互**:顶部 KPI 卡 + 名称搜索 + 状态筛选段(全部/已诊断/待诊断/诊断中/失败);每行按状态渲染——已诊断展示迷你 KPI 与「查看报告」,待诊断(ready)直接给「✦ 一键体检」按钮(复用 §5.8 诊断链路,`sgWatch` 轮询完成后刷新);未配置 `VQ_SHANNON_URL` 时显示配置引导横幅。
- **价值**:无需逐个打开策略会话即可总览全部策略的风险画像,是「先看谁风险高、再决定查谁」的工作台入口。

### 5.12 策略参数寻优(`optimizer.py` + `main.py:POST /api/strategies/{sid}/optimize`)

对既有版本做**确定性邻域参数寻优**:保持区间/资金/基准不变,只扰动 `STRATEGY_PARAMS` 中的数值标量,逐候选重跑回测并择优。零 LLM 依赖——未配置大模型的部署同样可用;确定性、可复现,每个候选的提升与否都可量化对比。

```
POST /api/strategies/{sid}/optimize {version_id?, run_id?, max_trials?}
  → 校验:存在可调数值参数(否则 400,提示改用「迭代」调整结构);单轮寻优互斥 _OPT_SEM(进行中 429)
  → 基线回测 _baseline_run(优先指定 run_id,否则该策略最近一次 done;基线指标须能算出评分)
  → jobs.create() 起后台线程 _opt_task,返回 {job_id}(前端沿用生成/迭代的轮询通道)
optimizer.optimize():
  1) variants():数值参数邻域采样(±1/±2、×0.75/×1.5、减半/翻倍;int 保 int;
     同后缀组如 short_window/long_window 保持原有大小关系),逐参数轮转出候选(≤MAX_TRIALS_CAP=10)
  2) 逐候选:apply_params 只改写 STRATEGY_PARAMS 字面量(括号配对、保缩进,其余代码原样保留)
     → sandbox.validate → runner 子进程回测(单候选超时 TRIAL_TIMEOUT_SEC≤180s,
       整轮时间预算 OPT_BUDGET_SEC=600s,到点按已完成候选择优)
  3) score():年化为主 + 回撤惩罚(0.8×) + 夏普/卡玛风险调整(6×/3×) + 胜率偏移(0.2×);
     成交 <MIN_TRADES(5) 笔或样本 <MIN_DAYS(20) 日不计入择优(防「买入不动/整段空仓」画出假好曲线)
  4) 择优:胜出候选须超基线 + IMPROVE_MARGIN(0.5)才算有效提升;
     不足则不落库、原版本与基线回测保持不动,前端如实显示「已是邻域最优」
落库(仅有效提升时):save_version(source="optimize") 新版本 + 复用胜出候选那次回测结果直接落 run 行
  (params_snapshot 带 optimized_from 指向基线回测,不重复回测);全过程步骤进 job steps 与 gen_trace
```

- **与「迭代」的分工**:寻优只调参数数值、不碰策略结构;加条件/换信号等结构性调整仍走 LLM 迭代(`source=ai/refine/fix`)。
- **前端**:回测报告操作行「⚡ 参数优化」(对话结果卡与产物面板两处入口,标题注明「保持区间/资金/基准不变,调优策略参数重跑回测,择优生成新版本」),对话流内逐步展示基线评分与逐候选评分对比;完成后结果卡给出基线 vs 胜出候选变化明细与「⟳ 再优化一轮」(以当前最优为起点扩大邻域再跑一轮)。
- **边界**:寻优在同一历史区间内择优,本质是单区间参数敏感性搜索,结果仍需样本外验证(对应「防过拟合」的通用原则);浮点参数按 6 位小数回写,`universe`/布尔/字符串参数不参与。

### 5.13 影子盘盘中实时(`realtime.py` + `main.py:GET /api/shadow/realtime | /api/shadow/{aid}/intraday`)

在日频模拟盘之上叠加盘中视角。数据全部来自聚源具名端点,经**内存级短 TTL 缓存**(实时 15s / 分时 50s / 最新交易日 300s)——多客户端轮询不重复出网;非交易时段聚源返回最近快照,前端展示报价时间即可。分时交易日以指数实时快照的交易时间为准(盘中=当日,非交易日=最近交易日),失败退回日线日历。

- **列表实时化**(`GET /api/shadow/realtime`,须在 `/api/shadow/{aid}` 之前注册):影子盘视图数据源——全账户批量取实时行情后,每账户返回实时净值 `equity_rt`、今日盈亏 `pnl_today(/pct)`(按昨收累计)、总收益 `ret_total_rt` 与实时持仓明细(实时价/涨跌幅/持仓盈亏);个股缺实时价(停牌/接口异常)降级最近运行价并置 `rt=false`,任一持仓缺昨收则今日盈亏置空,前端按口径提示。响应附基准指数实时快照与报价时间,视图顶部展示「实时 HH:MM」。
- **账户详情弹窗**(`GET /api/shadow/{aid}/intraday`):按当前持仓逐分钟估值组装分时净值曲线(分钟网格取全部个股分时时刻并集,估值用「≤t 最近价」前向填充),叠加沪深300 分时涨跌幅对齐同一分钟网格;附个股/指数分时序列、实时持仓与成交流水;今日盈亏基准取分时日之前最后一条日频净值。前端弹窗 30 秒自动刷新,支持「账户组合 vs 沪深300」与单只个股切换。
- **降级链路**:实时接口整体失败时列表退回 `GET /api/shadow` 库表基础数据,视图仍可用;空仓账户分时退化为基准自身网格。

### 5.14 账号体系（`auth.py` + `main.py:/api/auth/*`）

**注册/登录门**：未登录访问 `/api/*`（除放行名单 `/api/auth/login|register|logout|entry`、`/api/config`）由 `_login_auth` 中间件拦截，前端弹出全屏登录门；会话经 `X-Auth-Token` 头（报告 iframe 等 `?auth_token=` 查询参数兜底）。

**注册**（`POST /api/auth/register`）：手机号（1 开头 11 位）+ 机构/公司名 + 姓名 + 密码（≥6 位，PBKDF2 存储）→ 建号即发会话；手机号重复 400。

**登录**（`POST /api/auth/login`）：手机号 + 密码。登录路径不校验手机号格式，`phone` 直接按 `vq_user.phone` 精确匹配，因此内置管理员可在手机号框输 `admin`；普通用户注册受格式校验保护，无法占用该用户名。

**免登录快捷入口**（`POST /api/auth/entry` `{phone}`，免登录调用）：`/?phone=138xxxxxxxx` 打开即按号换会话——号码已存在**直接登录**（原密码不变）；不存在则自动建号（机构 `F1`、姓名 `F1用户`+4 位随机数、密码为随机值，即建即入）。并发同号由 `phone` UNIQUE 兜底，输的一方回读已有账号直登。前端以 `sessionStorage.vqQuick` 标记**按标签页**的精简形态（`html[data-quick]`）：隐藏侧栏账号块（含退出登录）、外观切换、侧栏「模型」行、输入框模型 chip 与管理控制台入口；带 `?phone=` 打开**每次都先清本地会话缓存（vqAuth）再重新换会话**，不复用旧登录态；**会话绑定该 URL 参数**——重刷时 `?phone=` 丢失即清会话（并调 logout 作废服务端会话）退回登录门。**该入口只凭手机号发会话、不校验任何凭据，仅内测演示用；默认关闭，需显式开启 `[security].entry_enabled`（或 `VQ_ENTRY_ENABLED=1`），生产环境不得开启。**

**按用户自备聚源问数 MCP 密钥（可选，未配置时按 `[data].mcp_url` 原样出网）**（`PUT /api/auth/mcp-token` `{token}`，需登录）：`vq_user.mcp_token`（空串=未配置）。用户只填 token 值（去首尾空白、禁空白字符、≤128 位；空串即清除）。`mcp_client._post` 出口：当前上下文有密钥时把端点 URL 的 `token=` 替换为用户值（`_apply_token`，数据/细化数据集两端点同步）；没有用户密钥时使用配置中的 `[data].mcp_token`，**两者皆空则 URL 原样出网（仓库不内置 token）**；**香农端点依次使用当前用户密钥、`[data].shannon_token`**（按 URL 中的 `token=` 替换/追加）。密钥被服务端拒绝（HTTP 401/403）且是用户自备密钥时报「你配置的聚源 MCP 密钥被服务端拒绝…请在「数据源」里检查并更新」。当前上下文 token 用 contextvar 承载：`_login_auth` 中间件经 `auth.session_context` 一次查询取到密钥后注入；后台 job 线程经 `_start_job(mcp_token, target)` 显式恢复（生成/回测/迭代/寻优/诊断）；回测子进程由 `runner.run_in_subprocess` 自动把当前 token 塞进 payload；线程池工作线程同样不继承 contextvar，所有 `ex.submit/ex.map` 一律经 `mcp_client.in_ctx(fn)`。审计动作 `mcp_token`（detail 只记配置/清除）；管理控制台用户表附 `own_mcp`（自备/未配置）。前端：桌面侧栏「数据源 · 聚源 MCP」徽标显示 已配置/未配置，聊天欢迎区常驻提示条，生成/回测/新建影子盘入口 `mcpKeyGuard()` 只提醒不拦截；弹窗含「去注册 / 获取密钥」按钮与三步引导；移动端「我的」页同一表单。

### 5.15 管理员控制台(`admin.py` + `main.py:/api/admin/*`)

**内置管理员**:`admin.init()`(startup,幂等)确保 `vq_user` 存在 `phone='admin'`、`is_admin=1` 的账号,初始口令取 `VQ_ADMIN_PASSWORD`(默认 `admin`,PBKDF2 存储;生产部署必须覆盖)。登录走密码通道:登录路径不校验手机号格式,`phone` 直接按 `vq_user.phone` 精确匹配,故登录门手机号框输 `admin` 即可;注册路径有手机号格式校验,普通用户无法冒名。`is_admin` 随 `_public` 进会话与 `/api/auth/me`,前端据此显隐侧栏入口。

**使用记录**(`vq_activity`,§4):关键动作经 `admin.log_activity`/`main._audit` 统一落库——register/login/logout/generate/iterate/fix/backtest/diagnose/optimize(参数寻优)/shadow_run;记录 `user_id+phone` 快照、短摘要 `detail`、来源 IP。写入 try/except 包裹,**审计失败只告警不阻断业务**。客户端 IP 取法(`_client_ip`):**X-Forwarded-For 最左项 → X-Real-IP → 直连对端**——隔网关/反向代理部署时依赖网关追加转发头,未配置时应用层只能看到网关 IP(网关需加 `proxy_set_header X-Forwarded-For $remote_addr`);XFF 可被直连客户端伪造,可信度取决于部署拓扑。

**查询接口**(均需 `is_admin`,否则 403;未登录 401):
- `GET /api/admin/users?q&start&end&page&size`:关键词模糊匹配 手机号/姓名/机构 + 注册时间区间;附每用户策略数/回测数(子查询经 owner_id)/最近登录(vq_session 最大 created_at);管理员置顶,分页返回 `{items,total,page,size}`。
- `GET /api/admin/activities?action&q&start&end&page&size`:动作精确 + 关键词(手机号/姓名/机构)+ 时间区间,LEFT JOIN `vq_user` 带出姓名/机构,按 id 倒序分页;非法动作/日期倒置 400。

**前端**(`#adminView`):管理员登录后侧栏出现「管理控制台」;两 tab——注册用户(8 列表格 + 关键词/注册日期筛选)与使用记录(动作下拉 + 关键词 + 日期区间);所有用户内容经 `esc()` 转义,分页条上/下一页。`reset_data.py` 不清理账号与使用记录表(属账号域,非业务数据)。

## 6. 沙箱安全(`sandbox.py`)

AST 静态校验,返回问题列表(空=通过):
- **import 白名单**:仅 `pandas/numpy/math/datetime/collections/itertools/functools/statistics/decimal`。
- **禁危险内建名**:`open/eval/exec/compile/__import__/input/breakpoint/globals/locals/vars/memoryview` + 反射逃逸面 `type/dir/__build_class__/__loader__`(S1 修复;类型判断引导用 `isinstance`)。
- **反射三件套精准拦截**:`getattr/setattr/delattr` 仅允许**直接调用 + 静态字符串属性名 + 非 dunder**——`getattr(bar,"suspended",False)` 这类合法防御写法放行;`'__cla'+'ss__'` 拼接、动态属性名、别名传递(`f=getattr` 再 `f(...)`)全部报错(修复轮会把报错原文回传给 LLM 自动纠正)。
- **禁 dunder 属性访问**、禁 `os/sys/subprocess/socket/...` 等模块属性、**禁 `with`**(防文件/网络 IO)。
- **必要结构**:必须定义 `handle_bar`、必须有 `STRATEGY_PARAMS`。

> 沙箱是"轻拦截",真正的隔离靠子进程 + 超时;二者互补。收紧后已用历史版本代码全量跑 validate 回归(30 个版本零误伤)。

---

## 7. 前端交互逻辑(`static/index.html`)

> 视觉系统:采用 [Hallmark Ribbon](https://github.com/nutlope/hallmark) 主题「two-in-the-morning」色系——蓝黑夜色纸面(oklch 13-27% 258)、琥珀为唯一点亮色、深色 machined 面板/按钮(顶部内高光 + 黑阴影)、hairline 细线分区、Instrument Sans/Figtree/JetBrains Mono 字体(系统字体自动回退)、展示字重 400/500、数字 tabular。风险诊断报告(`risk_report.py`)同色系:深蓝黑封面 + 琥珀 accent。

单页应用,左侧为**导航侧栏**(品牌 + 「Vibe-trading / 策略库 / 香农风险管理 / 影子盘」深色胶囊导航 + 上下文区 + 底部「使用说明」与数据源/模型信息),右侧主区在四个视图间切换:`#content` 内含 `#chat`(对话工作台:会话 + 输入 + 右侧产物面板)、`#library`(策略库卡片网格)、`#shadowView`(影子盘)与 `#shannonView`(香农风险管理总览),`body.view-*` 控制显隐。

**登录门**(`#authGate`,见 §5.14):启动时探 `/api/auth/me`(`localStorage` 存 `vqAuth`),未登录弹全屏遮罩;登录/注册两个 tab,注册含机构/姓名字段;登录为手机号+密码,手机号框同时接受用户名(内置管理员 `admin`)。登录/注册成功整页 `location.reload()`,保证内存里只有当前账号的会话与策略状态。侧栏底部账号块显示姓名/机构/手机号与退出登录;`me.is_admin` 为真时侧栏显示「管理控制台」入口(`#adminView`,见 §5.15)。

**五视图与策略库**:
- `switchView('chat'|'library'|'shannon'|'shadow'|'admin')` 切换;策略库/香农风险管理/影子盘/管理控制台视图隐藏产物面板并各自重渲染。
- `renderLibrary()` 拉 `/api/strategies` 渲染卡片(名称、描述、最近一次回测的总收益/夏普/最大回撤、版本数/回测次数/日期),支持按名称搜索(`#libSearch`)。
- **对话生成的策略自动进入策略库**:生成/回测后 `loadList()` 在库视图下联动刷新;卡片「打开对话」经 `openFromLib(id)` 切回对话视图并 `openStrategy(id)` 载入代码与报告。
- **香农风险管理视图**:`renderShannon()` 拉 `/api/shannon/overview` 渲染 KPI 汇总 + 策略诊断列表(搜索 `#sgSearch` + 状态筛选 `sgFilter`),详见 §5.10。

**使用说明**:侧栏底部 `#side-foot` 的「使用说明」按钮打开 `#helpModal`,集中说明五个模块的用途、推荐流程与关键提示;支持 ✕、Esc、点击遮罩关闭,`switchView` 时自动收起。

**会话管理(内存级 per-session 历史)**:
- 会话键:`DRAFT`(草稿) / `PENDING`(待创建新策略) / 具体 `strategy_id`;`sessionMsgs{}` 存每个键的对话 HTML。
- `persist()` 归档当前 `#msgs`,`showKey()` 切换并恢复目标会话日志 → **切换策略时对话互相隔离、来回切换不丢失**。
- `newChat()`:完整重置 `curStrategy/curVersion/curCode/curRun/chart` + 清空产物面板。
- `openStrategy(id)`:归档→恢复/初始化该会话→拉详情→渲染代码与最近一次 done 回测;首次进入把 `description`(完整原始需求)回显为**用户气泡**,再补一条"已载入"摘要。
- **生成/回测进行中可自由切换会话**:导航(`newChat/openStrategy/switchView`)不再被 `busy` 拦截。进行中的生成把消息渲染到**独立会话容器**(`gen.root`,脱离当前视图仍安全累积,切回时自动回挂),完成后把该会话日志迁移到其 `strategy_id` 键并入列;回测消息按归属会话守卫,不会落错视图。`busy` 仅用于阻止重复发送/并发任务。

**生成与回测**:
- `doGenerate()`:**新会话**发消息走 `POST /api/generate`(建策略);**已打开策略的会话**内发消息默认走 `POST /api/strategies/{sid}/iterate`(同策略出新版本)。发送即开新会话(`PENDING` 干净日志)→ 成功后把日志迁移到 `curStrategy` 键;失败退回草稿并复位(失败提示词回填输入框,历史**追加**不覆盖)。无 LLM(`has_llm=false`)时自动调用同步的 `/api/demo` 载入演示模板。
- **实时执行步骤**:LLM 路径下 `POST /api/generate` 拿 `job_id` → 每 1.5s 轮询 `GET /api/generate/{job_id}`,把新步骤增量渲染进对话气泡内的**两级可折叠轨迹**(原生 `<details>`):外层「执行步骤(N)」整体可折叠,每个「模型推理第 N 步」为一个可折叠分组,其下的数据工具/模型思路/校验/自修复为子步骤;`kind` 决定图标(· 解析 / ▾ 推理步 / ❝ 模型思路 / ⌕ 数据工具 / ✓ 校验 / ↻ 自修复 / ★ 入库 / ✕ 错误)。运行中自动展开、完成后自动折叠。布局上 `#app` 行用 `minmax(0,1fr)` + `#chatScroll{min-height:0}` 保证步骤再长也只内部滚动、不顶出底部输入框。
- 进度消息用 `.proc-text` 类 + 各自消息容器作用域定位,**避免多条进度共用 id 互相覆盖**。
- **运行回测参数模态**(`#btModal`):日期选择器(开始/结束)+ 快捷区间胶囊 + **基准指数下拉**(上证综指 000001.SH / 沪深300 000300.SH)+ 初始资金;提交才真正 `POST /api/backtests`。
- `runBacktest()` → 轮询 `waitRun` → 结果卡片 + 产物面板报告。
- **欢迎页**:4 张示例策略模板卡(茅台双均线/宁德 RSI/五粮液唐奇安突破/平安月度定投,一键填入输入框)+ 聚源数据横幅 + 香农风险管理能力横幅;产物面板左缘有拖拽调宽手柄(`#aResizer`)。

**会话操作(对齐 PandaAI 风格)**:
- 每个会话项 hover 出现「⋯」更多菜单:**置顶 / 重命名 / 删除**;置顶项在列表顶部并显示 ● 标记(按 `pinned DESC, created_at DESC` 排序)。
- 后端:`PATCH /api/strategies/{id}`(重命名)、`POST /api/strategies/{id}/pin`(置顶)、`DELETE /api/strategies/{id}`(级联删除版本、回测记录(含诊断报告)与影子账户)。`strategy` 表新增 `pinned` 列(旧库启动时自动 `ALTER TABLE` 迁移)。删除当前策略时自动 `newChat()`。

**产物面板(策略详情 / 回测报告,对齐 PandaAI 风格)**:
- 头部:策略名称 + ✎ 重命名 + 市场标签(A股);下方胶囊式分段标签「策略代码 / 回测报告」(深色为激活)。
- 回测报告含:**历史回测运行选择器**(多次 done 回测下拉切换,`selectRun` 拉取对应 run 重渲染)、操作行(重新运行 / ⚡ 参数优化(§5.12,`optimizeStrategy` 走 `/optimize` 异步 job,完成后展示基线 vs 各候选评分并可直接落新版本)/ 复制代码)、**双列指标网格**(总收益/年化/最大回撤/夏普/索提诺/卡玛/超额/基准收益/基准年化/交易次数/胜率/最终权益,多项带 ? 说明)、**成交明细表**(最近 20 笔,「股票」列为证券简称加粗+代码小字,`stockCell` 渲染,旧记录无简称降级只显代码)、**期末持仓表**(名称/股数/现价/市值/权重,取自 `positions_json`)。
- 指标新增(均由真实净值序列计算):`sortino`(下行偏差)、`calmar`(年化/最大回撤)、`bench_annual`(基准年化)。
- 图表实例复用安全:重渲染时 `echarts.getInstanceByDom(el) || echarts.init(el)` 复用既有实例,避免重复 init 泄漏。
- 基准名从 run.params_snapshot.benchmark 解析(benchOf),不再写死"沪深300"。
- 所有拼入 HTML 的用户内容(策略名/错误信息)经 `esc()` 转义(**含双引号**,防属性逃逸);toast 默认 `textContent` 渲染;iframe 报告 URL 走协议白名单(`reportUrlSafe`,非 http(s)/相对路径 → about:blank)——S2/S3 修复。

**异步与稳定性防线(P0/P1)**:
- **fetch 超时 + busy 复位**:统一封装,GET 20s / POST 30s(影子 run 300s、fix 240s),`AbortSignal.timeout` + `doGenerate/runBacktest/fixRun` 的 `try/finally` 保证 busy 必复位,后端挂起不再永久锁死前端;`_httpErr` 统一提取 422/400/429 中文文案展示。
- **竞态防护**:`openSeq/selectSeq` 模块级序号,`openStrategy/selectRun/fixRun` 每个 await 后校验序号,陈旧响应直接丢弃;fixRun 不释放 busy、`curVersion` 写入前校验策略归属——快速切换策略不会串会话(F3/F4)。
- **IME 守卫**:输入框 Enter 发送前判 `!e.isComposing`,中文选词回车不误发(F2)。
- **轮询熔断**:`pollDiagnosis` 上限 5 分钟 + 连续 4 次失败熔断,独立 `diagPollTimer` 句柄与面板渲染互不踩踏;生成轮询与 `waitRun` 单次失败容错重试 3 次,catch 分支也刷新列表(防"前端说失败、后端已建成")(F5/F6)。
- **token 透传**:配置 `VQ_TOKEN` 后前端从 URL `?token=` 自动捕获存 sessionStorage,所有 API 请求带 `X-VQ-Token` 头、iframe 报告 URL 自动拼 token。
- **顶栏对齐**:对话区与产物面板顶栏共享 `--head-h:52px`(flex 垂直居中 + 同色发丝线),「◂ 收起/产物面板 ▸」按钮 `flex:none + nowrap` 不被长策略名挤压换行,策略名超宽自动 ellipsis。

---

## 8. API 一览(`main.py`)

> 鉴权(两道,均 401):① 配置 `VQ_TOKEN` 后所有 `/api/*` 需带 `X-VQ-Token` 头或 `?token=`;② 账号会话鉴权——`/api/*` 除放行名单(`/api/auth/login|register|logout|entry`、`/api/config`)外须带 `X-Auth-Token` 头(报告 iframe 用 `?auth_token=` 兜底),否则「请先登录」;数据接口按 `owner_id` 隔离,他人资源一律 404。
> 并发:生成/迭代共享 `_GEN_SEM`(429),回测/影子运行共享 `_BT_SEM`(429),策略寻优独占 `_OPT_SEM`(429)。

| 方法 | 路径 | 入参 | 返回 |
|---|---|---|---|
| GET | `/api/config` | — | `{model, has_llm, shannon_available}` |
| POST | `/api/auth/register` | `{phone, org_name, person_name, password}` | `{token, user}`(手机号重复/校验失败 400) |
| POST | `/api/auth/login` | `{phone, password}` | `{token, user}`(凭据不匹配 400) |
| PUT | `/api/auth/mcp-token` | `{token}`(自备聚源问数 MCP 密钥,可选;空串=清除,回落 `VQ_MCP_URL` 原样出网) | `{has_mcp_token, masked}`(只回尾 4 位掩码;超长/含空白 400) |
| POST | `/api/auth/logout` | 头 `X-Auth-Token` | `{ok}`(会话即焚) |
| GET | `/api/auth/me` | 头 `X-Auth-Token` | 当前用户 `{id, phone, org_name, person_name, is_admin}` |
| GET | `/api/admin/users` | `?q&start&end&page&size`(仅 is_admin,否则 403) | `{items[], total, page, size}`(注册用户查询,见 §5.15) |
| GET | `/api/admin/activities` | `?action&q&start&end&page&size`(仅 is_admin) | `{items[], total, page, size}`(使用记录查询;非法动作/日期倒置 400) |
| POST | `/api/generate` | `{prompt}`(≤4000 字) | `{job_id, status:"running"}`(异步;无 LLM 400;并发满 429) |
| GET | `/api/generate/{job_id}` | — | `{status, steps[], result?, error?}`(轮询执行步骤/结果;迭代 job 同用) |
| POST | `/api/strategies/{sid}/iterate` | `{prompt}`(≤2000 字) | `{job_id, status:"running"}`(对话式迭代,产物为同策略新版本) |
| POST | `/api/strategies/{sid}/fix` | `{run_id}` | `{ok, version_id, ver, rounds}`(AI 修复失败回测,同步;存 `source="fix"` 新版本并追加轨迹) |
| POST | `/api/demo` | `{start, end}`(YYYYMMDD 校验) | `{strategy_id, version_id, ver, code}`(无 LLM 演示) |
| GET | `/api/strategies` | — | 策略列表(含 n_versions/n_runs/last_metrics) |
| GET | `/api/strategies/{sid}` | — | `{strategy, versions, runs, latest_code, latest_version_id, params}` |
| PATCH | `/api/strategies/{sid}` | `{name}` | `{ok, name}`(重命名) |
| POST | `/api/strategies/{sid}/pin` | `{pinned}` | `{ok, pinned}`(置顶/取消) |
| DELETE | `/api/strategies/{sid}` | — | `{ok}`(级联删除版本、回测(含诊断报告)与影子账户;影子账户运行中 400) |
| POST | `/api/strategies/{sid}/optimize` | `{version_id?, run_id?, max_trials?}`(均可选;无可调数值参数 400,寻优进行中 429) | `{job_id, status:"running"}`(邻域参数寻优异步 job,见 §5.12;有效提升才落新版本与回测记录) |
| POST | `/api/backtests` | `{version_id, start, end, cash, benchmark}`(日期 YYYYMMDD、start<end、cash>0 校验;基准可选 000001.SH/000300.SH) | `{run_id, status:"running"}` |
| GET | `/api/backtests/{rid}` | — | `backtest_run` 行(轮询用;剔除 `position_snapshots_json` 与 `report_html` 两个大字段) |
| POST | `/api/backtests/{rid}/diagnose` | `{universe?}`(默认 all) | `{status:"running"}`(异步香农风险管理诊断;回测未完成/期末空仓 400) |
| GET | `/api/backtests/{rid}/diagnosis` | — | `{status, run_status, diagnosis?, n_positions, end_dt}`(轮询;done 含摘要+report_url) |
| GET | `/api/shannon/overview` | — | `{available, service, stats, items[]}`(香农风险管理总览:策略级诊断列表 + 汇总 KPI,见 §5.10) |
| GET | `/api/reports/{name}` | — | 风险诊断 HTML 报告(取自 `backtest_run.report_html`,单文件;路径穿越拦截;无正文 404 提示重新诊断) |
| GET | `/api/shadow` | — | 影子账户列表(strategy_name/version_no/latest_ver/equity/n_pos;实时接口失败时的降级数据源) |
| GET | `/api/shadow/realtime` | — | 全账户实时快照(实时净值/今日盈亏/持仓明细 + 基准指数快照与报价时间,见 §5.13;须在 `/api/shadow/{aid}` 之前注册) |
| POST | `/api/shadow` | `{strategy_id, name?, cash?}` | `{account_id, name}`(绑定策略最新版本快照;last_run 置为前一交易日) |
| GET | `/api/shadow/{aid}` | — | 账户详情(持仓/成交/净值曲线/权益/market_value) |
| GET | `/api/shadow/{aid}/intraday` | — | 单账户盘中视图(分时估值曲线叠加基准/个股分时/实时持仓,见 §5.13) |
| POST | `/api/shadow/{aid}/run` | — | 补跑到最新交易日(同步,子进程执行;返回 ran/from/to/trades/equity) |
| POST | `/api/shadow/{aid}/sync` | — | `{ok, changed, ver}`(换绑最新版本,资金/持仓/曲线保留;运行中 400) |
| POST | `/api/shadow/{aid}/pause` | `{active?}` | 暂停/恢复 |
| DELETE | `/api/shadow/{aid}` | — | 删除(级联持仓/成交/曲线) |
| GET | `/` | — | 前端 `index.html` |

---

## 9. 配置与环境变量(`config.py`)

| 变量 | 说明 | 默认 |
|---|---|---|
| `VQ_MCP_URL` | 聚源综合问数 MCP 地址(端点基址;token 由用户自备或随 URL 提供) | 仓库不内置 token |
| `VQ_MCP_API_URL` | 细化数据集端点(**生产取数必需**,具名工具) | 空则**由 `VQ_MCP_URL` 改写服务名自动派生**;显式置空则取数直接抛错(2026-11-11 起不再退回综合问数) |
| `VQ_LLM_BASE_URL` / `VQ_LLM_API_KEY` / `VQ_LLM_MODEL` | LLM 三件套 | DeepSeek 兼容 / 空 / deepseek-chat |
| `VQ_SHANNON_URL` / `VQ_SHANNON_TOOL` | 香农风险管理 ShannonAnalyze MCP 地址(含 token)与工具名 | 由 `VQ_MCP_URL` 改写服务名派生(aidata-assistant-srv-tool)/ ShannonAnalyze |
| `VQ_TOKEN` | 非空时启用 `/api/*` 鉴权(`X-VQ-Token` 头或 `?token=`) | 空(不鉴权) |
| `VQ_MAX_GEN` / `VQ_MAX_BT` | 生成·迭代 / 回测·影子盘并发上限(超额 429) | 2 / 3 |
| `VQ_BT_TIMEOUT` | 单次回测超时(秒) | 600(大池+长区间首取留足) |
| `VQ_SHADOW_TIMEOUT` | 影子盘引擎执行超时(秒,子进程) | 300 |
| `VQ_MCP_CONC` | MCP 并发 / 并行取数线程数 | 6 |
| `VQ_MAX_UNIVERSE` | 候选股票池上限 | 30 |
| `VQ_HOST` / `VQ_PORT` | 监听地址/端口(run.py) | 127.0.0.1 / 8899 |
| `VQ_DB_PATH` | 本地 SQLite 库文件(业务库、行情缓存与账号表同库) | `data/vibequant.db` |
| `VQ_LOG_LEVEL` | 日志级别(DEBUG 可见缓存命中等细节) | INFO |
| `VQ_LOG_FILE` / `VQ_LOG_MAX_MB` / `VQ_LOG_BACKUP` | 日志文件路径与滚动策略(主进程滚动、子进程追加;不设则仅控制台) | 空 / 10MB × 5 份 |
| 常量 | `AGENT_MAX_FIX_ROUNDS=3`、`FIN_LAG_DAYS=90`(财务披露滞后)、`_CACHE_TTL_DAYS`(前/后复权 7 天、不复权 30 天)、`BENCHMARK`、`DEFAULT_CASH=1e6` | 代码内 |

凭据托管:`app/config.py` 导入时读取项目根 `config.toml`(仓库内只放空值),环境变量 `VQ_*` 优先;仓库与镜像内不保存任何密钥。详见 [README](../README.md#configuration) 与 [部署指南](deployment.md)。

启动:`python run.py`(http://127.0.0.1:8899);带 LLM 时在 `config.toml` 的 `[llm]` 中填写模型配置即可。

---

## 10. 关键设计权衡与已知边界

- **近似涨跌停**:按板块幅度(ST5/北交30/创业科创20/主板10)以 `close/pre_close` 比值判定,非逐笔真实涨跌停价;缺依据交易日有计数提示。
- **交易成本为常量假设**(佣金/印花税/滑点),非按券商实际;无流动性约束(任意量成交)。
- **成交时点**:信号用截至昨日数据、按当日收盘价撮合(偏乐观),无"次日开盘"口径开关(P2 待排)。
- **缓存**:复权数据带 TTL(前/后复权 7 天)防除权失真;精确键 + 同尾扩展命中,短区间(<14 天)自动扩窗防实时快照表,仍不做通用区间合并。
- **子进程无内存限额**(Windows);Linux 可在 runner 补 `resource.setrlimit`。
- **未来函数**:价量策略由 `history` 截断规避;财务因子以"报告期 + `FIN_LAG_DAYS=90` 天滞后"前向填充近似可得时点(仍非精确公告日);估值为历史交易日快照。**生成期选股/成分构建候选池存在前视偏差**(按生成日条件选、回历史区间),一期已做口径披露(warn 步进轨迹 + 前端警示),运行时 point-in-time 动态选股为二期。
- **对话历史为内存级**,刷新页面重置(符合 MVP;策略/版本/回测/生成轨迹均已持久化,重开会话可回显与回放)。
- **动态选股限于固定候选池**(可由成分/选股工具取真实标的填充,≤30);指数成分的幸存者偏差与历史成分还原、全市场逐日扩容为后续项。
- **长区间 + 大池首次取数慢**:30 只 × 多年日线经 MCP 即便 6 路并行仍可能逼近 `VQ_BT_TIMEOUT`;已缓存(TTL 内)后秒级。
- **无参数敏感性/walk-forward 等稳健性检验**;跨版本对比、AI 结果解读等为 P2 待排。

---

## 11. 端到端验证(当前实现)

- **P0+P1 批次回归(2026-10-28,15 项)**:缓存 TTL 边界单测(6/8、20/40 天);XSS 三链路浏览器实测(双引号转义/`javascript:` → about:blank/toast 纯文本);僵尸 running 重启恢复实测;422 中文文案、IME 守卫、沙箱 30 个历史版本 validate 零误伤 + 三类逃逸样本全拦;对话式迭代端到端("RSI 阈值改 35/65"→ 20s 出 v2、v1 保留);影子盘"落后角标→同步→按新逻辑运行"实测;死循环策略子进程 15s 被终止、账户锁自释放;涨跌停板块单测 6 项 + 涨停拒买实测;401/200/query 三路径鉴权 + 第 4 个并发请求 429。详见 [CHANGELOG](../CHANGELOG.md) 与提交记录。
- 动态选股(离线,缓存真实数据):4 只候选 Top-K 轮动,844 交易日 265 笔、4 只均被轮动交易;上限 31 只被拦截;空数据安全跳过;动态代码通过沙箱。
- 实时链路:LLM 生成 5 只动量轮动策略 → 2023 全年回测 74 笔、5 只全部轮动、报告面板正确展示候选池与净值曲线。
- 生成执行步骤:实测步骤随时间增量渲染(解析需求 → 模型生成第 1 轮 → 标的解析「贵州茅台」→600519.SH → 第 2 轮 → 沙箱校验通过 → 入库 v1),控制台无报错。
- 前端:会话隔离/恢复、新建会话重置、图表实例复用、报告按钮、基准名解析、无 LLM 回退演示模板,均通过浏览器实测且控制台无报错。
- `-api` 数据端点:日线(`StockDailyQuote`/`IndexDailyQuote`)、指数成分(`IndexConstituentStocks`,上证50→50 只真实成分)、多因子选股(`StockMultipleFactorFilter` + `board` 板块过滤,无越板泄漏)均实测可用;~~综合问数保留为自动回退~~ 2026-11-11 起回退取消,综合问数仅在 mcp_client 中保留为可选互验通道，当前仓库不调用。`call_api_tool` 对「code=0 但 0 条结果」(聚源 NL 瞬时解析失败,同问法重试即命中)自动原样重试一次,业务错误(code!=0)不重试(`tests/test_data_mcp.py` 回归)。
- 策略常用因子:离线跑 `total_mv/roe/industry` 联合策略,引擎日志 `pick 000002.SZ min_mv=827亿 roe=[-47.96] ind=房地产`,证实估值/财务(滞后填充)/行业三路透达策略;实时 app 端到端:LLM 生成"上证50 按 PE(TTM) 最低 5 只月度轮动"(模型先后调用 `index_constituents→50` 与 `screen_stocks→30`)→ 2024H1 回测 117 交易日、`no_data 0/fetch_err 0`,控制台无报错。
- **取消综合问数回退 + 名称解析语境路由(2026-11-11,出网实测)**:同一批 23 个名称对照——股票 11/11 正确(含科创板/北交所/ST);指数/ETF 在仅股票链时 0 正确(中证白酒→古井贡酒、黄金ETF→中金黄金等静默错码),语境路由+护栏修复后指数 4/4 命中、ETF 5/6 命中且均为成交额最大候选(证券 512880/医疗 512170/黄金 518880/芯片 159995/中证800 515800);指南针(含「指」的股票)经股票链兜住 300803.SZ。遗留:「红利ETF」措辞端点返回「暂无数据」,需说「上证红利ETF」;中证全指 000985.SH/399985.SZ 为同名双代码,均可取数。详见测试报告 D3 补记与 5.2。
