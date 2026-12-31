# Vibe-Trading-GAOS 移动端前端设计

日期：2026-11-16 · 分支：vibe_quant · 状态：已与用户确认

## 1. 目标与范围

为现有「对话式 A 股策略回测工作台」做一套**手机版独立前端**，复用现有 FastAPI 后端，**后端零改动**。

一期范围（与 PC 核心工作台对齐）：
- **策略生成**：一句话生成、对话式迭代（iterate）、失败 AI 修复（fix）、参数寻优（optimize）、演示模板（demo）。
- **回测**：发起回测、轮询进度、完整报告（指标 / 净值曲线 / 成交明细 / 期末持仓）。
- **影子盘**：与 PC 一致——列表实时卡片、加入（创建）、运行 / 补跑、详情（净值 / 持仓 / 成交）、同步版本 / 暂停 / 删除、**盘中实时分时**（realtime + intraday，30s 刷新）。
- **账号**：注册 / 登录 / 登出 / 当前用户。

**不在一期**：香农风险管理。报告页**预留扩展位**（置灰「即将上线」），后续 plug-in 式接入。

## 2. 技术栈（方案 B：手写组件，不用 Vant）

- Vite + Vue 3（`<script setup>`）+ **TypeScript**
- Vue Router（history 模式）+ Pinia
- **ECharts**（净值曲线 / 分时估值曲线）
- **手写轻量玻璃组件库**（液态玻璃风格，无第三方 UI 库）
- Vitest（API 层 / 轮询 / store 关键逻辑单测）
- 独立目录 `mobile/`，`vite build` 产出 `dist`，可独立部署。

## 3. 部署与接口约定

- 交付物：可独立部署的 `dist` 静态包 + 构建 / 部署说明。nginx / 容器集成由运维自理。
- API 默认走**相对 `/api`**（部署侧 nginx 反代到现有后端）；`VITE_API_BASE` 可配（跨域直连时填后端绝对地址）。`base` 由 `VITE_BASE` 配置（默认 `/`）。
- 鉴权两层，请求层统一注入：
  - 账号会话：`X-Auth-Token`（登录后存储于 localStorage）。
  - 网关 token：`X-VQ-Token`（`VITE_VQ_TOKEN` 配置时；对应后端 `VQ_TOKEN`）。
- 401 → 清会话跳登录页；`*_json` 字段（metrics/equity_curve/trades/positions/params_snapshot）统一 `JSON.parse`。
- 异步 job（generate/iterate/optimize）与回测 run 均**轮询**：3s 间隔、网络抖动容错（连续 3 次失败或「不存在」才抛），与桌面 `waitRun` 一致。

## 4. 信息架构与路由

底部 4 Tab：**生成 / 策略库 / 影子盘 / 我的**。桌面三栏工作台 → 单列钻取。

| 路由 | 页面 | 说明 |
|---|---|---|
| `/login` | 登录 / 注册 | 手机号 + 密码；注册需机构 + 姓名 + 密码 |
| `/`（生成） | 对话生成 | 消息流（用户气泡 + AI 步骤进度 + 结果卡）+ 底部输入栏 + 示例 chips；欢迎态示例卡片 |
| `/library` | 策略库 | 搜索 / 置顶 / 最近指标卡片；新建入口 |
| `/strategy/:sid` | 策略详情 | 代码 / 回测报告 两 tab + 版本切换器；运行回测 / 迭代 / 寻优 / 加入影子盘 |
| `/report/:rid` | 回测报告 | 指标格 + 净值曲线 + 成交 / 持仓；参数寻优 / 加入影子盘；失败→AI 修复重跑 |
| `/shadow` | 影子盘列表 | 实时卡片（30s 刷新）+ 落后版本提示 + 加入弹层 |
| `/shadow/:aid` | 影子盘详情 | KPI + 净值曲线 + 持仓 / 成交 + 运行补跑 / 同步 / 暂停 / 删除 |
| `/shadow/:aid/intraday` | 盘中分时 | 分时估值叠加沪深300 + 实时持仓 + 个股分时，30s 刷新 |
| `/mine` | 我的 | 账号信息 + 使用说明 + 管理控制台（admin）+ 退出 |

路由守卫：未登录访问受保护页 → `/login`。Tab 与扩展模块**配置驱动**，便于后续接入香农。

## 5. 设计语言：浅色 · iOS 液态玻璃（Liquid Glass）

参照 iOS 27 取向：收紧透明度上限、强化边缘轮廓与高光、独立「玻璃单元」。

- **背景**：柔和极光渐变（蓝 / 绿 / 金 / 薰衣草低饱和色块）+ 近白底，给玻璃提供折射内容；真实页面比 demo 更克制以保可读性。
- **玻璃材质**：半透明白（`rgba(255,255,255,.44~.66)`）+ `backdrop-filter: blur(18px) saturate(175%)` + 亮边 `1px rgba(255,255,255,.72)` + 顶部镜面高光（inset highlight + 对角 sheen）+ 柔和投影与边缘暗角。
- **按钮全玻璃，无蓝色填充**：
  - 主按钮 = 中性高透玻璃（`.95→.7`）+ 墨色亮边 + 黑字 + 强高光。
  - 次按钮 = 清玻璃 + 次级字色。
  - 危险操作 = 红调玻璃（语义色）。
- **强调色 = 黑（墨色 `#1B2230`）**：Tab 选中、版本分段、页签、筛选 chip、动作图标（发送 / 新建 / FAB）一律黑色 + 玻璃透镜 + 墨色亮边，**不用金色**。
- **品牌金 `#C8912F` 仅装饰**：登录 logo、置顶 / 管理员徽标、AI 小点。
- **涨跌配色：A 股红涨绿跌**——涨 `#E5484D`、跌 `#18A058`。
- 圆角：卡片 22px、控件 14px、胶囊 999px；悬浮玻璃 TabBar（底部 floating pill）。
- 字体：system-ui / PingFang SC / Microsoft YaHei。

### 性能与可读性（液态玻璃的代价，必须处理）
- `backdrop-filter` 吃 GPU：限制同屏模糊层数，只对导航 / TabBar / 卡片做模糊，列表行不逐行模糊；低端机降级。
- 响应系统 `prefers-reduced-transparency`：自动降级为更高不透明度、关模糊的「染色玻璃」，保证文字对比度达 WCAG AA（2026-11-16 评审后移除用户侧「显示与通透度」开关，仅保留系统级降级）。
- 文字密集面用更高不透明度玻璃；绝不在花哨背景上放浅色字。

## 6. 组件清单（手写玻璃基元）

`GlassCard / GlassButton / GlassChip / GlassNavBar / GlassTabBar(悬浮) / GlassSegmented / GlassInput / GlassSheet(弹层) / GlassPicker(日期/基准) / GlassToast / GlassDialog / PullRefresh / GlassTabs`。
业务组件：`MetricGrid / EquityChart(ECharts) / IntradayChart / TradeList / PositionList / VersionSwitcher / CodeView / ChatMessage / StepTrace / RunResultCard / OptimizeResultCard / ShadowCard / ShadowCreateSheet / BacktestForm`。

## 7. 状态与数据流（Pinia）

- `auth`：token / user / 登录登出 / me 校验。
- `config`：`/api/config`（has_llm / shannon_available）。
- `strategies`：列表 / 详情 / 版本。
- `conversation`：当前会话消息、生成 / 迭代 job 轮询、gen_trace 回放。
- `backtest`：run 轮询、报告解析。
- `shadow`：列表 realtime 轮询、详情、intraday 轮询、运行 / 同步 / 暂停。
- `ui`：toast。

API 层 `src/api/`：`client.ts`（axios 实例 + 拦截器）、`auth.ts / strategy.ts / backtest.ts / shadow.ts / types.ts`，轮询 helper `poll.ts`。

## 8. 测试与验证

- Vitest：API 拦截器（token 注入 / 401 处理）、`*_json` parse、轮询容错、auth store、关键格式化（涨跌色 / 百分比）。
- `vite build` 通过；本地起服务 + 浏览器实测核心闭环（登录→生成→回测→报告→加入影子盘→运行→分时）。
- 出网真实接口实测（沿用项目 live 验证口径）。

## 9. 交付

- `mobile/` 源码 + `dist` 构建产物 + 构建 / 部署说明（反代约定、`VITE_API_BASE` / `VITE_BASE` / `VITE_VQ_TOKEN`）。
- 不改动后端与现有 `static/index.html` 桌面端。

## 10. 扩展性

- 路由 / Tab / 「我的」模块入口配置驱动；香农以独立 feature 模块 + 路由懒加载后续接入，不动现有结构。
- 报告页与「我的」已留置灰入口与占位。