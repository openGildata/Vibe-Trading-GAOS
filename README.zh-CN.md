# Vibe-Trading-GAOS

[English](README.md) | **简体中文**

> 一个对话式 A 股策略回测工作台：把自然语言想法变成可沙箱执行、可复现的日线策略，并内置风险诊断与模拟盘。

Vibe-Trading-GAOS 接收一段自然语言提示，生成策略代码，经 AST 沙箱校验后在子进程中回测，产出报告、风险诊断和模拟盘影子账户。策略可以在对话中反复迭代，每次修改都保存为不可变版本。PC 端与移动端共用同一套后端和账号体系。

> 免责声明：本项目用于策略研究与工程演示，不构成投资建议；历史回测结果不代表未来收益。

## 功能

- **对话式策略生成**：支持任意 OpenAI 兼容模型（DeepSeek、Qwen、豆包等）；校验失败会自动修复，最多 3 轮
- **安全执行**：AST 白名单、受限 builtins、反射逃逸拦截、子进程隔离与硬超时
- **可复现回测**：每次运行冻结参数快照；撮合模拟佣金、印花税、滑点、整手、T+1、涨跌停与停牌
- **策略库**：不可变版本，支持重命名、置顶、删除、运行修复与邻域参数寻优
- **风险诊断**：由香农风险管理服务生成 HTML 组合风险报告
- **影子账户（模拟盘）**：增量补跑、盘中估值与沪深300 叠加曲线
- **账号与管理**：手机号注册、密码登录、按账号隔离数据、管理员控制台
- **双端界面**：免构建的 PC 单页（原生 JS + 内置 ECharts）与移动端（Vite + Vue 3 + Pinia）
- **本地优先存储**：单个 SQLite 文件，无需安装数据库服务

## 架构

```text
┌─────────────┐   ┌──────────────┐   ┌──────────────────────────┐
│ static/ PC  │   │ mobile/ Vue3 │   │ 任意 OpenAI 兼容模型      │
└──────┬──────┘   └──────┬───────┘   └────────────▲─────────────┘
       │  /              │ /m/                    │ 生成 / 修复 / 建议
       └───────┬─────────┘                        │
         ┌─────▼──────────────────────────────────┴─────┐
         │ FastAPI (app/main.py)                        │
         │  账号 · 生成任务 · 回测任务 · 影子账户        │
         └───┬──────────┬──────────────┬────────────────┘
             │          │              │
    ┌────────▼───┐ ┌────▼─────────┐ ┌──▼──────────────┐
    │ 回测引擎    │ │ SQLite       │ │ 外部服务（可选）│
    │ app/engine  │ │ 业务 + 行情缓存│ │ MCP             │
    └─────────────┘ └──────────────┘ └─────────────────┘
```

- 策略代码只在子进程中执行；父进程负责取数、持久化与超时控制
- 行情首次获取后缓存到本地，命中缓存不出网；复权缓存带 TTL
- 所有外部地址与凭据都在 `config.toml` 中，仓库不内置任何密钥

## 快速开始

### 1. 获取聚源 MCP 密钥（行情数据必需）

行情、财务与 ETF 成分数据都来自聚源 MCP 网关，使用个人密钥鉴权：

1. 打开聚源 MCP 注册地址：<https://ufe.gildata.com/allInDataTest/gildata-personal-center/#/register?channelId=289044432014896>
2. 登录后在个人中心创建并复制 MCP 密钥
3. 把密钥写入 `config.toml` 的 `[data].mcp_token`（推荐），或给 `[data]` 下的端点 URL 追加 `?token=`，或在应用启动后于页面「数据源」中粘贴；页面填写的密钥优先于配置文件

### 2. 本地运行

下载或克隆本仓库后：

```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
# 1) 编辑 config.toml（真实密钥建议写入 config.local.toml，已 gitignore）
# 2) 至少填写 [data].mcp_url（带密钥）与 [llm] 模型配置
python run.py                 # http://127.0.0.1:8899
```

前提条件：

1. **Python 3.11+**：首次启动自动创建 `data/vibequant.db` 与全部表
2. **数据源 MCP**：注册后把密钥写入 `[data].mcp_token`，或在页面「数据源」中填写
3. **大模型（可选）**：不配置也可使用演示策略、回测、参数寻优与影子盘，但不能 AI 生成或修复

### 3. Docker Compose

```bash
# 先编辑 config.toml
docker compose up -d --build
```

- PC：<http://127.0.0.1:8899/>
- 移动端：<http://127.0.0.1:8899/m/>
- 数据保存在宿主机 `./data`（挂载到容器 `/app/data`）
- 首次启动自动建表并创建管理员账号，初始口令为 `[security].admin_password`（默认 `admin`，**请立即修改**）

## 使用方法

1. **登录**：打开 <http://127.0.0.1:8899/>，用手机号 + 密码注册并登录。内置管理员用户名为 `admin`，初始口令见 `[security].admin_password`（请立即修改）。
2. **生成策略**：在对话框输入自然语言想法（或点击示例卡片）。模型生成策略代码，AST 沙箱校验，失败自动修复最多 3 轮。
3. **运行回测**：点击「运行回测」，选择区间、初始资金与基准。引擎通过你的 MCP 密钥取行情，按 A 股规则撮合，保存不可变版本与回测结果。
4. **迭代或寻优**：继续对话生成新版本；或在回测报告点击「⚡ 参数优化」，在邻域参数中择优，只有确实提升才保存新版本。
5. **风险诊断**：打开已完成回测，点击「✦ 风险诊断」生成香农风险报告（需要 `ShannonAnalyze` 工具权限）。
6. **模拟盘**：把策略加入影子账户，点击「运行」补跑到最新交易日；PC 与移动端都可查看盘中估值。
7. **管理控制台（可选）**：用内置管理员登录后，侧栏出现「管理控制台」，可查询注册用户与使用记录。

PC 端左下角有「使用说明」弹窗；移动端由同一后端挂在 `/m/`。

## 配置

所有地址、凭据与限额都在 [`config.toml`](config.toml) 中。真实密钥建议写入 `config.local.toml`（已被 gitignore，会按 section 深合并覆盖 `config.toml`），或使用 `VQ_*` 环境变量（优先级最高）。不要把真实密钥提交到 `config.toml`。

| 配置段 | 键 | 说明 |
|---|---|---|
| `[server]` | `host` / `port` / `log_level` / `log_file` | 监听地址、端口与日志 |
| `[storage]` | `path` | 本地 SQLite 库文件路径 |
| `[data]` | `mcp_url` | 聚源数据源 MCP 端点（可内嵌 `?token=`） |
| | `mcp_api_url` | 细化数据集端点（行情/财务实际取数） |
| | `mcp_token` / `shannon_token` | 数据端点 / 风险诊断端点的个人密钥 |
| | `shannon_url` / `shannon_tool` | 香农风险管理 MCP 端点 / 工具名 |
| | `mcp_concurrency` / `max_universe` | MCP 并发线程数 / 候选池上限 |
| `[llm]` | `base_url` / `api_key` / `model` | OpenAI 兼容模型服务 |
| | `thinking` | 编排阶段是否显式开启思考模式 |
| `[security]` | `admin_password` | 内置管理员初始口令 |
| | `entry_enabled` | 免登录快捷入口 `/?phone=`，仅演示用 |
| | `api_token` | 非空时所有 `/api/*` 需带 `X-VQ-Token` 或 `?token=` |
| `[limits]` | `max_concurrent_gen` / `max_concurrent_bt` | 生成 / 回测并发上限（超额 429） |
| | `backtest_timeout` / `shadow_timeout` | 回测 / 影子盘超时（秒） |
| `[report]` | `fonts_url` | 风险报告外部字体样式表，留空则只用系统字体 |

> 项目用到的三个 MCP 端点（数据源、细化数据集、香农风险管理）都在 `[data]` 中显式配置，代码内不再改写或推导服务名。

部署细节见 [docs/deployment.md](docs/deployment.md)。

## 测试

回归套件默认离线运行，不读取任何真实行情。行情与策略语料来自确定性合成快照，每个用例使用临时目录中的独立 SQLite 库：

```bash
python tests/make_fixtures.py     # 重新生成 tests/fixtures/market/
pytest -q                          # 无需数据库服务
```

- 纯单元测试（不依赖存储）：`pytest tests/test_sandbox.py tests/test_engine.py tests/test_logger.py -q`
- 需要外部服务的用例标记为 `live`，默认跳过；用 `pytest -m live` 显式运行
- 合成快照覆盖：242/65 个交易日、四类涨跌停、低价股一分钱涨跌停、两次除权除息、指数/ETF/股票不同列布局与双代码重复行缺陷样本
- 每个快照的 SHA-256 记录在 `tests/fixtures/market/manifest.json`，由生成脚本自动更新

## 目录结构

```text
app/                 FastAPI 应用
  main.py            路由、中间件、后台任务调度
  engine/            回测引擎 / 策略 SDK / 绩效指标（不依赖存储）
  agent.py           LLM 编排：生成、迭代、修复
  sandbox.py         AST 白名单与受限 builtins
  runner.py          回测子进程
  data_service.py    取数与本地行情缓存
  mcp_client.py      数据源 MCP 客户端
  auth.py            账号与会话
  admin.py           管理控制台
  store.py           本地 SQLite 存储层
  config.py          config.toml 加载（VQ_* 环境变量覆盖）
config.toml          全部端点、凭据与限额
static/              PC 单页前端（原生 JS + ECharts）
mobile/              移动端（Vite + Vue 3）
strategies/          演示策略（同时作为 Agent few-shot 样例）
tests/               pytest 回归套件与合成快照生成器
docs/                产品、架构、部署与设计文档
scripts/deploy.sh    镜像部署脚本
```

## 文档

- [产品说明](docs/product.md)
- [实现说明](docs/architecture.md)
- [部署指南](docs/deployment.md)
- [移动端设计](docs/design/mobile-frontend.md)
- [更新日志](CHANGELOG.md)

## 已知限制

- 涨跌停按板块规则与收盘/昨收比近似，不使用交易所逐笔涨跌停价
- 生成期用选股工具构建候选池可能存在前视偏差，报告中会给出提示
- 默认按当日收盘价成交（信号只使用截至昨日的数据），没有次日开盘口径开关
- 财务因子采用「报告期 + 90 天披露滞后」近似
- Windows 下子进程没有内存上限；Linux 可补 `resource.setrlimit`
- 对话历史保存在前端内存，刷新页面会清空对话，但策略与回测结果已持久化

## 贡献与安全

- 提交 PR 前请阅读 [CONTRIBUTING.md](CONTRIBUTING.md)
- 漏洞请按 [SECURITY.md](SECURITY.md) 私下报告
- 社区规范：[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)

## 许可证

以 [Apache License 2.0](LICENSE) 发布，版权与第三方声明见 [NOTICE](NOTICE)。
本仓库不包含任何厂商行情数据，所有测试快照均为合成数据。文中提及的公司与产品名称归各自所有者所有。
