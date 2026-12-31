# Vibe-Trading-GAOS

**English** | [简体中文](README.zh-CN.md)

> A conversational A-share strategy backtesting workbench that turns natural-language ideas into sandboxed, reproducible daily-bar strategies, with built-in risk diagnostics and paper trading.

Vibe-Trading-GAOS takes a prompt, generates a strategy, validates it in a sandbox, runs a subprocess backtest, and produces reports, risk diagnostics and a paper-trading shadow account. Strategies can be iterated inside a conversation, with every revision stored as an immutable version. The PC and mobile frontends share one backend and one account system.

> Disclaimer: this project is for strategy research and engineering demonstration. It is not investment advice, and backtested results do not guarantee future returns.

## Features

- **Conversational strategy generation**: works with any OpenAI-compatible model (DeepSeek, Qwen, Doubao, etc.); failed validation triggers up to three self-repair rounds
- **Safe execution**: AST allow-list, restricted builtins, reflection-escape blocking, subprocess isolation and hard timeouts
- **Reproducible backtests**: parameter snapshots are frozen with every run; fills model commission, stamp tax, slippage, round lots, T+1, price limits and suspensions
- **Strategy library**: immutable versions with rename, pin, delete, repair and neighbourhood parameter optimization
- **Risk diagnostics**: HTML portfolio risk report powered by the Shannon risk-management service
- **Shadow accounts**: incremental paper-trading runs, intraday valuations and CSI 300 overlay charts
- **Accounts and admin**: phone registration, password login, per-account data isolation and an admin console
- **Dual frontends**: a build-free PC single page (native JS + bundled ECharts) and a mobile app (Vite + Vue 3 + Pinia)
- **Local-first storage**: a single SQLite file; no database server to install

## Architecture

```text
┌─────────────┐   ┌──────────────┐   ┌──────────────────────────┐
│ static/ PC  │   │ mobile/ Vue3 │   │ any OpenAI-compatible LLM│
└──────┬──────┘   └──────┬───────┘   └────────────▲─────────────┘
       │  /              │ /m/                    │ generate / repair
       └───────┬─────────┘                        │ / advise
         ┌─────▼──────────────────────────────────┴─────┐
         │ FastAPI (app/main.py)                        │
         │  auth · generation jobs · backtest jobs      │
         │  shadow accounts                             │
         └───┬──────────┬──────────────┬────────────────┘
             │          │              │
    ┌────────▼───┐ ┌────▼─────────┐ ┌──▼──────────────┐
    │ Backtest    │ │ SQLite       │ │ External (opt.) │
    │ engine      │ │ business +   │ │ MCP             │
    │ app/engine  │ │ quote cache  │ │                 │
    └─────────────┘ └──────────────┘ └─────────────────┘
```

- Strategy code runs only in a child process; the parent handles data fetching, persistence and timeouts
- Quotes are cached locally on first fetch; cache hits never leave the host. Adjusted-price caches carry a TTL
- All external endpoints and credentials live in `config.toml`; the repository ships no secrets

## Quick start

### Get a Juyuan MCP key (required for market data)

Quotes, fundamentals and ETF constituents all come from the Juyuan (聚源) MCP gateway, which authenticates with a personal key:

1. Register at the Juyuan MCP portal: <https://ufe.gildata.com/allInDataTest/gildata-personal-center/#/register?channelId=289044432014896>
2. After signing in, create and copy your MCP key in the personal center
3. Put it into `config.toml` under `[data].mcp_token` (recommended), append `?token=` to each `[data]` endpoint, or paste it under "Data source" in the UI after the app starts. A UI-entered key takes precedence over the config file.

### Local run

Download or clone this repository, then:

```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
# 1) Edit config.toml (or create config.local.toml for private values)
# 2) At minimum set [data].mcp_url with your MCP key and the [llm] settings
python run.py                 # http://127.0.0.1:8899
```

Prerequisites:

1. **Python 3.11+**: storage is a local SQLite file created automatically on first start (default `data/vibequant.db`)
2. **Data-source MCP**: register at <https://ufe.gildata.com/allInDataTest/gildata-personal-center/#/register?channelId=289044432014896>, then set `[data].mcp_token` (or paste the key under "Data source" in the UI)
3. **LLM** (optional): without it you can still use the demo strategy, backtests, parameter optimization and shadow accounts, but not AI generation or repair

### Docker Compose

```bash
# edit config.toml first
docker compose up -d --build
```

- PC: <http://127.0.0.1:8899/>
- Mobile: <http://127.0.0.1:8899/m/>
- Data is persisted in `./data` (mounted into the container)
- On first start the service creates its tables and an admin account. The initial password is `[security].admin_password` (default `admin` — **change it immediately**)

## Usage

1. **Sign in**: open <http://127.0.0.1:8899/>, register with a phone number and password, then sign in. The built-in admin account is `admin` / `[security].admin_password` (change it immediately).
2. **Generate a strategy**: type a natural-language idea in the chat box (or click a sample card). The model writes strategy code, the AST sandbox validates it, and up to three self-repair rounds run automatically.
3. **Backtest**: click "运行回测", choose the date range, initial cash and benchmark. The engine fetches quotes through your MCP key, fills orders with A-share rules, and stores an immutable version plus the result.
4. **Iterate or optimize**: continue the conversation to create a new version, or click "⚡ 参数优化" to search neighbouring parameters and keep a version only if it actually improves.
5. **Risk diagnosis**: open a completed backtest and click "✦ 风险诊断" to generate a Shannon risk report (needs the MCP key with the `ShannonAnalyze` tool).
6. **Paper trading**: add a strategy to a shadow account; press "运行" to catch up to the latest trading day, and watch intraday valuations in the mobile or PC UI.
7. **Admin (optional)**: an account created with the built-in admin credentials can open the admin console to inspect users and activity logs.

There is also a "使用说明" (help) dialog in the bottom-left of the PC UI. Mobile is served at `/m/` from the same backend.

## Configuration

All addresses, credentials and limits live in [`config.toml`](config.toml). Put real keys in `config.local.toml` (git-ignored, deep-merged over `config.toml`) or in `VQ_*` environment variables; environment variables win. Never commit a real key to `config.toml`.

| Section | Key | Description |
|---|---|---|
| `[server]` | `host` / `port` / `log_level` / `log_file` | Bind address, port and logging |
| `[storage]` | `path` | Local SQLite database file |
| `[data]` | `mcp_url` | Data-source MCP endpoint (may include `?token=`) |
| | `mcp_api_url` | Refined dataset endpoint used for quotes/fundamentals |
| | `mcp_token` / `shannon_token` | Personal MCP keys for data endpoints / risk-diagnosis endpoint |
| | `shannon_url` / `shannon_tool` | Risk-management MCP endpoint / tool name |
| | `mcp_concurrency` / `max_universe` | Parallel fetch threads / candidate-pool limit |
| `[llm]` | `base_url` / `api_key` / `model` | OpenAI-compatible model service |
| | `thinking` | Explicit thinking mode during orchestration |
| `[security]` | `admin_password` | Initial password for the built-in admin |
| | `entry_enabled` | Passwordless quick entry `/?phone=`, demo only |
| | `api_token` | When non-empty, every `/api/*` request needs `X-VQ-Token` or `?token=` |
| `[limits]` | `max_concurrent_gen` / `max_concurrent_bt` | Concurrent generation / backtest limits (429 when exceeded) |
| | `backtest_timeout` / `shadow_timeout` | Backtest / shadow-run timeouts (seconds) |
| `[report]` | `fonts_url` | External font stylesheet for risk reports; empty = system fonts |

See [docs/deployment.md](docs/deployment.md) for deployment details.

## Testing

The regression suite is offline by default and reads **no real market data**. Quotes and strategy corpora come from deterministic synthetic fixtures, and each test uses a throw-away SQLite database in a temp directory:

```bash
python tests/make_fixtures.py     # regenerate tests/fixtures/market/
pytest -q                          # no database server needed
```

- Pure unit tests (no storage): `pytest tests/test_sandbox.py tests/test_engine.py tests/test_logger.py -q`
- Tests that need external services are marked `live` and skipped by default; run them with `pytest -m live`
- Synthetic fixtures cover: 242/65 trading days, four price-limit regimes, one-cent limit prices on low-priced stocks, two ex-dividend steps, distinct index/ETF/stock column layouts and a dual-code duplicate-row defect sample
- SHA-256 hashes of every fixture are recorded in `tests/fixtures/market/manifest.json` and regenerated by the fixture script

## Project layout

```text
app/                 FastAPI application
  main.py            routes, middleware, background job dispatch
  engine/            backtest engine / strategy SDK / metrics (no DB dependency)
  agent.py           LLM orchestration: generate, iterate, repair
  sandbox.py         AST allow-list and restricted builtins
  runner.py          subprocess backtest runner
  data_service.py    data fetching + local quote cache
  mcp_client.py      data-source MCP client
  auth.py            accounts and sessions
  admin.py           admin console
  store.py           local SQLite storage layer
  config.py          config.toml loader (VQ_* env overrides)
config.toml          all endpoints, credentials and limits
static/              PC single-page frontend (native JS + ECharts)
mobile/              mobile frontend (Vite + Vue 3)
strategies/          demo strategy (also used as an Agent few-shot sample)
tests/               pytest regression suite + synthetic fixture generator
docs/                product, architecture, deployment and design docs
scripts/deploy.sh    image deployment helper
```

## Documentation

- [Product overview](docs/product.md) (Chinese)
- [Implementation notes](docs/architecture.md) (Chinese)
- [Deployment guide](docs/deployment.md) (Chinese)
- [Mobile design](docs/design/mobile-frontend.md) (Chinese)
- [Changelog](CHANGELOG.md)

## Known limitations

- Price limits are approximated from board rules and close/pre-close ratios, not from exchange tick-by-tick limit prices
- Candidate pools built at generation time with screening tools can suffer from look-ahead bias; reports include a warning
- Orders fill at the daily close by default (signals use data through the previous day); no next-open switch
- Fundamental factors use a "report period + 90-day disclosure lag" approximation
- Child processes have no memory cap on Windows; Linux can add `resource.setrlimit`
- Conversation history is kept in frontend memory; refreshing the page resets the chat, while strategies and results remain persisted

## Contributing and security

- Read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request
- Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md)
- Community guidelines: [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)

## License

Released under the [Apache License 2.0](LICENSE). Copyright and third-party notices are in [NOTICE](NOTICE).
This repository contains no vendor market data; all test fixtures are synthetic. Company and product names mentioned here belong to their respective owners.
