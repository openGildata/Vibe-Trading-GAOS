# 贡献指南

感谢参与 Vibe-Trading-GAOS。提交代码前请先开 issue 描述问题或方案，较大改动建议先讨论。

## 开发环境

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt -r requirements-dev.txt
```

测试使用临时目录中的 SQLite 库，不需要安装任何数据库服务，也不会触碰运行中的数据。

移动端：

```bash
cd mobile && npm install
npm run dev        # 5173，/api 代理到 8899
npm test
npm run typecheck
```

## 目录约定

| 目录 | 职责 |
|---|---|
| `app/` | FastAPI 应用：路由、账号、LLM 编排、沙箱、回测/影子盘、数据服务 |
| `app/engine/` | 回测引擎、策略 SDK、绩效指标（不依赖数据库） |
| `static/` | PC 单页前端（原生 JS + ECharts，无构建） |
| `mobile/` | 移动端（Vite + Vue 3 + Pinia） |
| `strategies/` | 演示策略（同时作为 Agent few-shot 样例） |
| `tests/` | pytest 回归；`tests/fixtures/market/` 为合成行情快照 |
| `docs/` | 产品、架构与部署文档 |

## 测试数据

所有行情快照都是**合成数据**，不包含任何厂商行情。修改引擎行为或新增边界用例时，
请同步修改 `tests/make_fixtures.py` 并重新生成：

```bash
python tests/make_fixtures.py
pytest -q
```

`tests/fixtures/market/manifest.json` 记录了每个文件的 sha256，生成器改动后必须一并更新
（脚本会自动重写 manifest）。

需要真实外部服务的用例标记为 `live`，默认不跑；CI 与本地默认都只跑离线套件。

## 代码风格

- Python 3.11+，行宽 120；提交前运行 `ruff check .`
- 不引入新的重量级依赖；数据类逻辑优先复用 `app/engine/`
- 前端沿用现有无构建 PC 版与 Vite 移动端的结构，不混用两套状态管理
- 提交信息使用祈使句，说明“做了什么/为什么”；不要把密钥、内网地址或用户数据写进提交

## 安全

- 任何凭据（LLM、数据源）只能通过 `config.local.toml`（已 gitignore）或 `VQ_*` 环境变量注入，
  禁止写死进代码、`config.toml`、Dockerfile 默认值或测试夹具。
- 策略代码在 AST 白名单 + 受限 builtins + 子进程隔离中执行；修改 `app/sandbox.py` 或
  `app/runner.py` 时请补充对应的逃逸/超时回归用例。
- 发现安全问题请不要公开提 issue，按 [SECURITY.md](SECURITY.md) 私下报告。

## Pull Request 检查清单

- [ ] 新增/修改的行为有对应测试，`pytest -q` 通过
- [ ] `ruff check .` 通过
- [ ] 移动端改动通过 `npm run typecheck && npm test`
- [ ] 没有提交密钥、内网地址、真实用户数据或厂商行情
- [ ] 文档（README / docs）已同步
