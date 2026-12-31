# 部署指南

Vibe-Trading-GAOS 是单服务应用：后端（FastAPI）、PC 前端（`static/`）与移动端
（`mobile/`，构建为静态资源挂载在 `/m/`）由同一个进程提供；业务数据与行情缓存
存放在本地 SQLite 单文件库（默认 `data/vibequant.db`），无需外部数据库服务。
仓库不内置任何凭据，所有地址与密钥集中在 `config.toml`，也可用 `VQ_*` 环境变量覆盖。

## 1. 前置要求

- Python 3.11+（本地运行）或 Docker 20+（容器部署，构建阶段需要 Node 22 镜像）
- 一个 OpenAI 兼容的大模型服务（可选；未配置时只能使用演示策略，无法 AI 生成）
- 数据源 MCP 端点与个人 token（可选；不配置则无法取数）
- 磁盘可写目录（存放 SQLite 库文件）

## 2. Docker Compose（推荐）

仓库根目录提供 `docker-compose.yml`，只有一个应用容器：

```bash
# 先按需编辑 config.toml：数据源 MCP、LLM、管理员口令
docker compose up -d --build
```

- PC：http://127.0.0.1:8899/
- 移动端：http://127.0.0.1:8899/m/
- 健康检查：`GET /api/config`
- 日志：`docker compose logs -f app`

`docker-compose.yml` 将宿主机 `./data` 挂载到容器 `/app/data`，SQLite 数据保存在这里，
删除容器不会清空业务数据；升级应用只需 `docker compose up -d --build`。
`config.toml` 以只读方式挂载进容器，修改后重启容器生效。

## 3. 仅构建/运行镜像

Dockerfile 是多阶段构建：先用 Node 构建移动端，再把产物放进 Python 运行时镜像，
因此**不需要在宿主机预构建 `mobile/dist`**。

```bash
docker build -t vibe-quant-gaos .
docker run -d --name vibe-quant-gaos \
  -v "$PWD/config.toml:/app/config.toml:ro" \
  -v "$PWD/data:/app/data" \
  -p 8899:8899 \
  --restart unless-stopped \
  vibe-quant-gaos
```

镜像内**不保存任何密钥**；地址与凭据来自挂载的 `config.toml`，也可在运行时用 `VQ_*`
环境变量覆盖。若部署环境无法访问外网，可先在可联网机器上 `docker save` 再传到目标机
`docker load`：

```bash
docker save vibe-quant-gaos:latest -o vibe-quant-gaos.tar
# 目标机
docker load -i vibe-quant-gaos.tar
bash scripts/deploy.sh vibe-quant-gaos.tar
```

`scripts/deploy.sh` 会加载镜像、删除旧容器、按统一参数启动并做健康检查；默认读取
脚本上级目录的 `config.toml` 与 `data/`，并支持 `PORT`（对外端口，默认 8899）。

## 4. 本地开发

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt -r requirements-dev.txt
python run.py                                        # http://127.0.0.1:8899
```

首次启动会自动创建 `data/vibequant.db` 与全部表。注册/登录使用手机号 + 密码。
只想体验回测链路时，在页面上创建演示策略即可，不需要 LLM 与数据源
密钥（演示策略仍需要行情数据）。

移动端独立开发：

```bash
cd mobile
npm install
npm run dev          # http://localhost:5173，/api 默认代理到 127.0.0.1:8899
```

## 5. 配置

完整配置见仓库根目录 [`config.toml`](../config.toml)，真实密钥建议写入 `config.local.toml`（已 gitignore，按 section 深合并覆盖），环境变量 `VQ_*` 优先级最高。最常用的几项：

| 配置项 | 作用 |
|---|---|
| `[storage].path` | SQLite 库文件路径（默认 `data/vibequant.db`） |
| `[llm].base_url` / `api_key` / `model` | OpenAI 兼容模型服务 |
| `[data].mcp_url` / `mcp_api_url` | 数据源 MCP 端点（可含个人 token） |
| `[data].shannon_url` | 香农风险管理 MCP 端点（留空由 `mcp_url` 派生） |
| `[security].admin_password` | 内置管理员初始口令；生产环境务必覆盖 |
| `[security].api_token` | 非空时给所有 `/api/*` 增加一层共享令牌校验 |

## 6. 反向代理与 HTTPS

生产环境建议在前置 Nginx/网关终止 TLS，并保留以下转发头：

```nginx
location / {
    proxy_pass http://127.0.0.1:8899;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_read_timeout 900s;      # 回测是长任务
}
```

应用会根据 `X-Forwarded-For` 记录登录的客户端 IP，请只信任可信代理写入的
该请求头。

## 7. 运维要点

- **数据备份**：业务表与行情缓存都在单个 SQLite 文件里，备份 `data/vibequant.db`
  （连同 `-wal`/`-shm` 或先停服）即可；`python reset_data.py` 可清空业务数据，
  `--cache` 额外清行情缓存。
- **升级**：镜像无状态，替换容器即可；表结构由服务启动时幂等创建。
- **健康检查**：镜像自带 `HEALTHCHECK`，也可用 `curl -f http://127.0.0.1:8899/api/config`。
- **并发限制**：`[limits].max_concurrent_gen` / `max_concurrent_bt` 控制 AI 生成与回测并发，超出返回 429。
- **日志**：默认输出到控制台，可用 `[server].log_file` 写文件；`log_level = "DEBUG"` 提升详细度。
