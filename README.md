# UniCheckin

面向多站点的多账号自动签到工具，内置支持星驰、AgentRouter、AnyRouter、Star API、OpenAstra、方舟Ai 与自定义 New API / One API / Sub2API 站点。每日定时统一执行一次汇总签到，并将结果合并推送至 Telegram 及其他已配置通知渠道，同时生成可导出的运行明细报告。

## 核心特性

- **统一调度与单条通知**：单工作流 `agentrouter-signin.yml` 按北京时间 `00:00` 与 `12:00` 自动调度，统一运行星驰与全部多平台账号并合并发送一条汇总通知（Telegram 超长自动安全分段）。
- **签到奖励与余额同条展示**：签到成功后，New API / One API 读取 `/api/user/self` 的剩余额度，Sub2API（方舟Ai、星驰）读取 `/api/v1/auth/me` 的账户余额，AgentRouter 读取用户资料余额；通知中同时显示“签到奖励 / 当前余额”，余额查询失败不会影响签到结果。
- **多种协议与认证方式**：支持星驰面板令牌自动续期、AgentRouter 退出重登与新会话余额核对、New API v1 面板令牌 / `new_api_refresh` / `session` / 账密登录、One API 与 Sub2API 签到协议，以及自定义 `PROVIDERS`。
- **按需 WAF 绕过**：内置纯 Python `acw_sc__v2` 求解器（无需浏览器），可选配置 `CLOAKBROWSER_LICENSE_KEY` 启用 CloakBrowser 浏览器回退。
- **三层按需代理**：支持 `SoftEther VPN`、`Mihomo` 静态节点或订阅、`sing-box` 分享链接与本地 `CHECKIN_PROXY_URL`；仅对需要代理的站点生效，未配置代理时 fail-closed 报错而不静默直连。
- **加密会话与明细日志**：星驰令牌以 Fernet 密文缓存在 `.state/xingchi.enc` 并随 Actions Cache 轮换；每次运行（含失败及异常回退）均输出 `checkin_logs/checkin-report.json` / `.md`、Step Summary 与 30 天保留的 Actions Artifact。

## 已内置站点

| 站点 | 内置 `provider` | 协议类型 | 账号 Secret（任选其一） | 默认代理 | 说明 |
| --- | --- | --- | --- | --- | --- |
| `https://xingchiapi.com/` | `xingchi` | 星驰专有协议 | `XINGCHI_ACCOUNTS` + `XINGCHI_STATE_KEY` | 否 | 统一调度自动执行；支持 `auth_token` / `refresh_token` 续期与状态回读 |
| `https://ps.air-outer.com` | `agentrouter` | Profile（退出重登） | `AGENTROUTER_ACCOUNTS` 或 `ANYROUTER_ACCOUNTS` | 否 | 直连入口；支持账密退出重登确认或令牌 / `session` |
| `https://agentrouter.org` | `agentrouter-org` | Profile（退出重登） | `AGENTROUTER_ORG_ACCOUNTS` 或 `ANYROUTER_ACCOUNTS` | 是 | 默认走代理；GitHub 托管 Runner 直连会遇阿里云滑块验证 |
| `https://anyrouter.top` | `anyrouter` | New API v1 | `ANYROUTER_TOP_ACCOUNTS` 或 `ANYROUTER_ACCOUNTS` | 否 | 配合 `WAF_BYPASS_ENABLED=true` 自动通过 `acw_sc__v2` 挑战 |
| `https://api.hajiminbld.xyz/` | `hajiminbld` | New API v1 | `HAJIMINBLD_ACCOUNTS` 或 `ANYROUTER_ACCOUNTS` | 否 | 站点未开启签到时自动记为“跳过”，不计入失败 |
| `https://www.openastra.cloud/` | `openastra` | New API v1 | `OPENASTRA_ACCOUNTS` 或 `ANYROUTER_ACCOUNTS` | 否 | 需使用 `www.openastra.cloud`（裸域名 TLS 不可用） |
| `https://arcabox.org/` | `arcabox` | Sub2API | `ARCABOX_ACCOUNTS` 或 `ANYROUTER_ACCOUNTS` | 否 | 推荐邮箱+密码每次重登；需使用裸域名 `arcabox.org` |

## 快速部署（GitHub Actions）

1. **配置账号与通知 Secrets**（**Settings → Secrets and variables → Actions → Secrets**）
   - **星驰**：`XINGCHI_ACCOUNTS`（JSON 数组）与 `XINGCHI_STATE_KEY`（Fernet 密钥）。详见 [星驰配置说明](docs/xingchi.md)。
   - **多平台账号**：按站点填写 `AGENTROUTER_ACCOUNTS`、`AGENTROUTER_ORG_ACCOUNTS`、`ANYROUTER_TOP_ACCOUNTS`、`HAJIMINBLD_ACCOUNTS`、`OPENASTRA_ACCOUNTS`、`ARCABOX_ACCOUNTS`，或统一写入 `ANYROUTER_ACCOUNTS` 并指定 `provider`；自定义站点通过 `PROVIDERS` 配置。详见 [多平台配置说明](docs/platforms.md)。
   - **通知渠道**：推荐配置 `TELEGRAM_BOT_TOKEN` 与 `TELEGRAM_CHAT_ID`（[Telegram 配置说明](docs/telegram.md)）；同时支持以下全部 9 种渠道并行推送：
     - Telegram：`TELEGRAM_BOT_TOKEN`、`TELEGRAM_CHAT_ID`
     - Email：`EMAIL_USER`、`EMAIL_PASS`、`EMAIL_TO`（可选 `EMAIL_SENDER`、`CUSTOM_SMTP_SERVER`）
     - 钉钉 / 飞书 / 企微：`DINGDING_WEBHOOK`、`FEISHU_WEBHOOK`、`WEIXIN_WEBHOOK`
     - PushPlus / Server 酱 / Gotify / Bark：`PUSHPLUS_TOKEN`、`SERVERPUSHKEY`、`GOTIFY_URL` + `GOTIFY_TOKEN`（可选 `GOTIFY_PRIORITY`）、`BARK_KEY`（可选 `BARK_SERVER`）
   - **按需代理**（启用 `agentrouter-org` 或自定义 `use_proxy: true` 时按优先级择一配置）：`SOFTETHER_VPN_CONFIG` > `PROXY_MIHOMO_CONFIG` > `PROXY_SUBSCRIPTION_URL` > `PROXY_SHARE_LINKS`（FlClash 带 `obfs` 节点推荐用 `PROXY_MIHOMO_CONFIG`）。详见 [AgentRouter 说明](docs/agentrouter.md)。
   - **可选浏览器 WAF 回退**：`CLOAKBROWSER_LICENSE_KEY`（未配置时默认只用内置纯 Python HTTP 求解）。

2. **确认运行 Variables**（**Settings → Secrets and variables → Actions → Variables**）
   - `MULTI_CHECKIN_SCHEDULE_ENABLED`：统一调度总开关，设为 `false` 可暂停定时（默认开启）。
   - `CHECKIN_SCHEDULE_ENABLED`：统一调度中的星驰开关，设为 `false` 可仅跳过星驰（默认开启）。
   - `AGENTROUTER_SCHEDULE_ENABLED`：统一调度中的 AgentRouter 开关，设为 `false` 可仅跳过 `agentrouter` / `agentrouter-org`。
   - `WAF_BYPASS_ENABLED`：设为 `true` 为内置 `anyrouter`、`agentrouter-org`、`agentrouter` 启用 WAF Cookie 求解。
   - `PROXY_TEST_URL`（可选，默认 `https://agentrouter.org/api/status`）、`XINGCHI_STATE_GENERATION`（可选，重置星驰缓存空间时递增）、`MULTI_CHECKIN_RUNNER_LABEL`（可选，切换自托管 Runner）。

3. **验证与运行**
   - 在 **Actions** 中先运行 `Telegram 通知测试`（支持 `get_chat_id` 与 `send_test`）确认通知畅通。
   - 统一工作流 **多平台自动签到（星驰、AgentRouter、New API、One API）** 每天北京时间 `00:00` 与 `12:00`（UTC `0 4,16 * * *`）自动执行；手动触发时默认勾选 `validate_only`（运行离线测试与公开接口诊断），取消勾选即可立即执行真实签到。

## 工作流与文件结构

- `.github/workflows/agentrouter-signin.yml`：主签到工作流（统一调度 `platform_checkin.py`，含离线验证、`diagnose_waf`、代理启动/清理、星驰缓存恢复/保存、兜底失败报告与 Artifact 上传）。
- `.github/workflows/checkin.yml`：星驰单独手动入口（仅保留 `workflow_dispatch`，不再定时触发，避免重复推送与 `refresh_token` 轮换冲突）。
- `.github/workflows/telegram-test.yml`：Telegram Chat ID 查询与通知测试工作流。
- `.github/workflows/pr-check.yml`：PR 质量检查（Ruff、MyPy、Bandit、Pytest 覆盖率）。
- `platform_checkin.py`：统一签到主入口，依次执行星驰与全部多平台账号、输出 `checkin_logs/` 报告并推送汇总通知。
- `xingchi_checkin.py` / `agentrouter_signin.py`：星驰专用模块与 AgentRouter 退出重登核心逻辑（均支持单独命令行调试或诊断）。
- `utils/`：`notify.py`（9 渠道通知与 Telegram 安全分段）、`newapi.py`、`sub2api.py`、`waf.py`、`report.py`、`proxy.py`、`softether.py`、`singbox.py`。
- `scripts/`：代理启停脚本、公开接口诊断（`diagnose_sites.py`）、Telegram 辅助脚本与工作流兜底报告（`write_fallback_report.py`）。

## 本地运行与调试

复制 `.env.example` 为 `.env` 并填入所需配置后执行：

```bash
uv sync --frozen
uv run python platform_checkin.py
```

常用调试命令：

```bash
# 仅查询星驰今日状态并关闭通知（token 过期时仍会尝试续期）
uv run python xingchi_checkin.py --query --no-notify

# 诊断内置站点公开接口与 WAF 情况（不读取账号凭据）
uv run python agentrouter_signin.py --diagnose
uv run python scripts/diagnose_sites.py

# 本地执行多平台签到但关闭消息推送
uv run python platform_checkin.py --no-notify

# 如需 CloakBrowser 浏览器 WAF 回退
uv sync --frozen --extra waf
uv run --extra waf python -m cloakbrowser install
export CLOAKBROWSER_LICENSE_KEY=cb_xxxxxxxx
uv run --extra waf python platform_checkin.py
```

## 导出明细与开发检查

- **运行报告**：每次运行都会生成 `checkin_logs/checkin-report.md` 和 `checkin_logs/checkin-report.json`，包含生成时间、各站点脱敏状态与 Run URL；GitHub Actions 会将其写入 Step Summary 并上传 Artifact（`checkin-logs-multi-<run_id>-<run_attempt>`，保留 30 天），出现失败时通知消息也会附带日志路径与 Artifact 名称。
- **开发检查与测试**：

```bash
uv sync --dev --frozen
uv run ruff check .
uv run ruff format --check .
uv run bandit -r . -c pyproject.toml
uv run pytest tests/ --no-cov -q
```

## 延伸文档与许可证

- [星驰专用模块说明](docs/xingchi.md) · [多平台与自定义站点配置](docs/platforms.md) · [AgentRouter 说明](docs/agentrouter.md) · [Telegram 通知配置](docs/telegram.md) · [贡献指南](CONTRIBUTING.md)
- 项目源自 [millylee/anyrouter-check-in](https://github.com/millylee/anyrouter-check-in)，遵循仓库 [BSD 2-Clause 许可证](LICENSE)。
