# Vibe-Trading-GAOS 移动端（mobile/）

独立可部署的手机版前端：Vite + Vue 3（`<script setup>` + TypeScript）+ Vue Router + Pinia + ECharts（按需）+ 手写液态玻璃组件（不用 Vant）。复用现有 FastAPI 后端，**后端零改动**。

一期范围：策略生成（生成 / 迭代 / 修复 / 寻优）、回测报告（并入策略详情页「回测报告」tab：多记录 chips 切换、提交后原地显示运行中并自动出报告；旧 `/report/:rid` 链接自动跳转）、影子盘（列表实时 / 详情 / 盘中分时）、账号登录注册。推荐策略卡片与 PC 版一致。策略详情页提供香农风险诊断入口。

## 开发

```bash
cd mobile
npm install
npm run dev          # http://localhost:5173
```

dev 默认把 `/api` 代理到 `VITE_PROXY_TARGET`（默认 `http://127.0.0.1:8899`，即本机后端）。

- 连真实后端：先起后端（仓库根 `python run.py`），保持默认代理即可。
- 无后端纯前端调试：可自行在 `.env.local` 设 `VITE_PROXY_TARGET` 指向任意 mock 服务；仓库不再内置 mock 脚手架。

## 构建与部署

```bash
npm run build        # 产出 dist/
npm run preview      # 本地预览构建产物
```

### 随主镜像部署（默认交付方式）

主镜像已内置移动端：Dockerfile 是多阶段构建，会在 Node 阶段自动执行 `npm ci && npm run build`
（`VITE_BASE=/m/`），再把产物放到 `/app/mobile_dist`，后端同源挂在 `/m/`
（history 深链自动回退 index.html），接口走相对 `/api` 直达同一后端，**无需 nginx、也无需手工预构建**。

访问 `http://<主机>:8899/m/`。开发机不起镜像也能验证：后端优先读 `mobile_dist`（镜像内），
没有则读 `mobile/dist`，`python run.py` 后直接访问 `/m/`。若部署开启 `VQ_TOKEN`，构建镜像时须传入
`--build-arg VITE_VQ_TOKEN=<同值>`，否则手机端接口 401。详见 [../docs/deployment.md](../docs/deployment.md)。

### 独立静态部署

`dist/` 为纯静态包，可独立部署（nginx / 对象存储 / 任意静态托管）。**接口走相对 `/api`**，部署侧需把 `/api` 反代到现有后端，例如 nginx：

```nginx
location /api/ {
    proxy_pass http://<后端地址>:8899;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Real-IP $remote_addr;
}
location / {
    root /path/to/dist;
    try_files $uri $uri/ /index.html;   # history 路由回退
}
```

## 环境变量（`.env.local`，参考 `mobile/.env.example`）

| 变量 | 默认 | 说明 |
|---|---|---|
| `VITE_BASE` | `/` | 部署 base 路径；子路径部署（如 `/m/`）时修改 |
| `VITE_API_BASE` | 空 | 空=相对 `/api`（反代）；跨域直连填后端绝对地址 |
| `VITE_VQ_TOKEN` | 空 | 网关 token（对应后端 `VQ_TOKEN`），配置后注入 `X-VQ-Token` |
| `VITE_PROXY_TARGET` | `http://127.0.0.1:8899` | 仅 dev 代理目标 |

会话 token 存 localStorage，请求自动注入 `X-Auth-Token`；401 自动清会话跳登录。

## 测试与检查

```bash
npm test             # Vitest：格式化/JSON 解析/轮询容错/客户端鉴权/auth store
npm run typecheck    # vue-tsc
```

## 设计

浅色 iOS 液态玻璃：极光渐变底 + 半透明玻璃单元 + 镜面高光/亮边；按钮全玻璃无蓝色填充；Tab/选中态强调色为黑；品牌金仅 logo/徽标；涨跌红涨绿跌。响应系统 `prefers-reduced-transparency` 自动降级（关模糊、提不透明度），无用户侧开关。详见 `../docs/design/mobile-frontend.md`。