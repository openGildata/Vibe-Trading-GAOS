# Changelog

本项目遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循 [Semantic Versioning](https://semver.org/lang/zh-CN/)。

## [Unreleased]

### 变更

- 移除西蒙斯十维评价（GSSA）前后端功能及其依赖的独立评价服务
- 移除短信验证码与验证码免密登录，账号改为手机号 + 密码
- 存储由外部 MySQL 改为本地 SQLite 单文件库，下载后配置 MCP 与模型即可运行
- 所有地址、凭据与限额集中到 `config.toml`；真实密钥可写入 `config.local.toml`（已 gitignore）
- 数据源、细化数据集、香农风险管理三个 MCP 端点在配置文件中显式配置，不再自动推导
- 新增中文 README（`README.zh-CN.md`）与中英文切换
- 新增 GitHub Actions CI、Issue/PR 模板；清理未使用的评价/短信代码、mock 脚手架与缓存目录

## [0.1.0] - 2026-12-30

首个开源版本。

### 功能

- 对话式 A 股日线策略回测：自然语言生成策略 → AST 沙箱校验 → 子进程回测 → 报告与风险诊断
- 策略库与不可变版本：对话迭代、失败自修复、参数邻域寻优
- 影子账户（模拟盘）：盘中实时估值、增量补跑、状态续接
- 香农风险管理诊断
- 账号体系：手机号注册、密码登录、数据按账号隔离、管理员控制台
- PC 单页前端 + 移动端（Vue 3）双端界面

### 开源整理

- 新增 Apache License 2.0、NOTICE、贡献指南、行为准则与安全策略
- 移除仓库内的所有生产凭据与内网地址；改为全部从 `config.toml`（或 `VQ_*` 环境变量）注入
- 移除真实行情快照与生产策略语料，改为 `tests/make_fixtures.py` 生成的确定性合成数据
- 新增 `config.toml`、`docker-compose.yml`、多阶段 Docker 构建与 GitHub Actions CI
- 文档重组为 `docs/product.md`、`docs/architecture.md`、`docs/deployment.md` 与设计稿目录
