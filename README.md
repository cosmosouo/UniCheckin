# APIauto-checkin

星驰（`xingchiapi.com`）、AgentRouter（`agentrouter.org`）、AnyRouter（`anyrouter.top`）、Star API（`api.hajiminbld.xyz`）、OpenAstra（`www.openastra.cloud`）与方舟Ai（`arcabox.org`）等多平台、多账号自动签到。支持每日两次自动调度（北京时间 12:00 和 00:00）、Telegram 及全渠道汇总通知、可选 WAF 绕过、三层按需代理与可导出失败明细日志。

## 已内置站点

| 站点 | 内置 Provider | 账号 Secret（任选其一） | 默认调度 |
| --- | --- | --- | --- |
| `https://xingchiapi.com/` | `xingchi`（`xingchi_checkin.py`） | `XINGCHI_ACCOUNTS` + `XINGCHI_STATE_KEY` | 北京时间 00:00 & 12:00 |
| `https://agentrouter.org` | `agentrouter-org` | `AGENTROUTER_ORG_ACCOUNTS`（或 `ANYROUTER_ACCOUNTS` 中 `"provider":"agentrouter-org"`） | 北京时间 00:00 & 12:00 |
| `https://anyrouter.top` | `anyrouter` | `ANYROUTER_TOP_ACCOUNTS`（或 `ANYROUTER_ACCOUNTS` 中 `"provider":"anyrouter"`） | 北京时间 00:00 & 12:00 |
| `https://api.hajiminbld.xyz/` | `hajiminbld` | `HAJIMINBLD_ACCOUNTS`（或 `ANYROUTER_ACCOUNTS` 中 `"provider":"hajiminbld"`） | 北京时间 00:00 & 12:00 |
| `https://www.openastra.cloud/` | `openastra` | `OPENASTRA_ACCOUNTS`（或 `ANYROUTER_ACCOUNTS` 中 `"provider":"openastra"`） | 北京时间 00:00 & 12:00 |
| `https://arcabox.org/` | `arcabox` | `ARCABOX_ACCOUNTS`（或 `ANYROUTER_ACCOUNTS` 中 `"provider":"arcabox"`） | 北京时间 00:00 & 12:00 |

> 注：`https://api.hajiminbld.xyz/`（Star API，New API v1.0）已在代码中内置支持；若站点管理后台暂未开启签到功能，会按“跳过”记录并提示“站点未启用签到功能”，不会导致工作流失败；站点开启后无需修改代码即可自动签到。

## 站点部署注意

- **星驰 `xingchiapi.com`**：`XINGCHI_ACCOUNTS` 与 `XINGCHI_STATE_KEY` 配置后由统一多平台工作流（`platform_checkin.py`）一并自动签到，与其余站点合并生成一条 Telegram 汇总通知与同一份明细报告（不再单独定时触发重复推送）。
- **AnyRouter `anyrouter.top`**：GitHub 托管 Runner 会收到 `acw_sc__v2` 挑战，工作流内置纯 Python 求解器已可自动通过（无需许可证）；配置 `ANYROUTER_TOP_ACCOUNTS`（推荐面板 PAT，也支持 `new_api_refresh` Cookie 或账号密码）后即可签到。站点当前 `checkin_enabled=true`。
- **AgentRouter `agentrouter.org` / `ps.air-outer.com`**：GitHub 托管 Runner 的出口 IP 会触发阿里云滑块验证，无法靠 HTTP 求解。请配置代理 Secret（`PROXY_MIHOMO_CONFIG`、`PROXY_SHARE_LINKS`、`PROXY_SUBSCRIPTION_URL` 或 `SOFTETHER_VPN_CONFIG` 任意一项），或通过 `MULTI_CHECKIN_RUNNER_LABEL` 使用自托管 Runner；`agentrouter-org` 默认走代理，`agentrouter` 可在 `PROVIDERS` 中设置 `{"agentrouter":{"use_proxy":true}}`。未配置代理时账号会以“需要代理”记录到失败明细。FlClash 带 `obfs` 的 SS 节点推荐将 `proxies:` 节点段保存为 `PROXY_MIHOMO_CONFIG`，无需开放订阅下载。
- **Star API `api.hajiminbld.xyz`**：公开接口当前返回 `checkin_enabled=false`（站点尚未开启签到功能）。配置 `HAJIMINBLD_ACCOUNTS` 后，站点开启签到即会自动执行；未开启期间会记录为“跳过（站点未启用签到功能）”，不计入失败，也不会使工作流失败。
- **OpenAstra `www.openastra.cloud`**：New API v1.0（当前 `v1.0.0-rc.52`），公开接口显示 `checkin_enabled=true` 且未启用 Turnstile，直连即可访问，无需代理或 WAF。注意裸域名 `openastra.cloud` 的 TLS 不可用，必须使用 `https://www.openastra.cloud`。配置 `OPENASTRA_ACCOUNTS`（推荐面板访问令牌，也支持 `new_api_refresh` Cookie 或账号密码）后即可自动签到。
- **方舟Ai `arcabox.org`**：Sub2API 站点，必须使用 `https://arcabox.org`（`www.arcabox.org` 的 TLS 握手不可用）。配置 `ARCABOX_ACCOUNTS`，推荐填写邮箱+密码（脚本每次运行重新登录，避免访问令牌过期和刷新令牌轮换问题）：`[{"name":"方舟Ai","email":"你的邮箱","password":"你的密码"}]`；也可填写当前有效的访问令牌 `token`。签到需要账号满足站点邀请 5 人或累计充值/兑换门槛；功能未开启或未满足资格会记录为“跳过”，不计入失败。站点当前未启用 Turnstile/2FA，但启用了风控且位于 Cloudflare 后；如 GitHub Actions 登录被风控，可在 `PROVIDERS` 中配置 `{"arcabox":{"use_proxy":true}}` 并配置代理 Secrets。若站点以后开启 2FA，密码自动登录会失败并给出明确提示。
- 账号凭据只放在仓库 Secrets 中；每次运行（含失败）都会生成 `checkin_logs/checkin-report.json` / `.md` 并上传 Artifact，Telegram 推送也会附带失败明细与 Artifact 名称。

## GitHub Actions 部署

1. 在仓库 **Settings → Secrets and variables → Actions → Secrets** 中配置：
   - 星驰：`XINGCHI_ACCOUNTS`、`XINGCHI_STATE_KEY`。[星驰配置说明](docs/xingchi.md)
   - 站点账号：`AGENTROUTER_ORG_ACCOUNTS`、`ANYROUTER_TOP_ACCOUNTS`、`HAJIMINBLD_ACCOUNTS`、`OPENASTRA_ACCOUNTS`、`ARCABOX_ACCOUNTS`（或统一写入 `ANYROUTER_ACCOUNTS` 并指定 `provider`）。[多平台配置说明](docs/platforms.md)
   - Telegram 通知：`TELEGRAM_BOT_TOKEN`、`TELEGRAM_CHAT_ID`（也支持 SMTP 邮箱、钉钉、飞书、企微、PushPlus、Server 酱、Gotify、Bark 全部 9 种渠道）。[Telegram 配置说明](docs/telegram.md)
2. 在 **Settings → Secrets and variables → Actions → Variables** 中确认：
   - `CHECKIN_SCHEDULE_ENABLED=true`（星驰在统一调度中的开关；设为 `false` 可仅跳过星驰）
   - `MULTI_CHECKIN_SCHEDULE_ENABLED=true`（多平台定时开关）
   - `WAF_BYPASS_ENABLED=true`（为 `anyrouter.top`、`agentrouter.org`、`ps.air-outer.com` 启用 WAF Cookie 自动求解：优先使用内置纯 Python `acw_sc__v2` 求解，无需浏览器或许可证；如需浏览器回退，可额外配置 `CLOAKBROWSER_LICENSE_KEY` Secret）
   - 如启用 `agentrouter-org` 需要代理，在 Secrets 中配置 `PROXY_MIHOMO_CONFIG`、`PROXY_SHARE_LINKS`、`PROXY_SUBSCRIPTION_URL` 或 `SOFTETHER_VPN_CONFIG` 任意一项。
3. 统一工作流（`agentrouter-signin.yml`）按北京时间 **12:00（UTC 04:00）** 和 **00:00（UTC 16:00）** 自动调度（`cron: '0 4,16 * * *'`），汇总星驰与全部多平台账号后推送一条通知；`checkin.yml` 仅保留手动 `workflow_dispatch` 用于单独验证或临时单跑星驰，也可在 **Actions** 页面手动运行 `workflow_dispatch`（勾选 `validate_only` 仅做离线测试与公开接口诊断）。

## 失败日志导出明细

- 每次运行都会在 `checkin_logs/` 下生成：
  - `checkin-report.json`（结构化结果，包含时间、站点、域名、脱敏账号、状态、错误信息、运行链接）
  - `checkin-report.md`（可直接阅读的 Markdown 报告，含失败明细）
- GitHub Actions 会在每次运行后自动上传 Artifact（保留 30 天）：
  - 统一签到：`checkin-logs-multi-<run_id>-<run_attempt>`
  - 仅手动单跑星驰：`checkin-logs-xingchi-<run_id>-<run_attempt>`
- 运行摘要页（Step Summary）会直接展示 `checkin-report.md` 内容；Telegram 推送在有失败时会附带失败明细日志路径与 Artifact 名称。

## 本地运行

参考 `.env.example` 将账号配置填入 `.env`，再运行：

```bash
uv sync --frozen
uv run python platform_checkin.py
```

内置 WAF 求解无需额外安装；如需 CloakBrowser 浏览器回退：

```bash
uv sync --frozen --extra waf
uv run --extra waf python -m cloakbrowser install
export CLOAKBROWSER_LICENSE_KEY=cb_xxxxxxxx
uv run --extra waf python platform_checkin.py
```

使用 `uv run python xingchi_checkin.py --query --no-notify` 可仅查询星驰状态并关闭通知。[会话与本地运行说明](docs/xingchi.md)

项目源自 [millylee/anyrouter-check-in](https://github.com/millylee/anyrouter-check-in)，按仓库中的许可证分发。[许可证](LICENSE)
