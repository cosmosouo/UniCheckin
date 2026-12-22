# 多平台多账号签到

工作流默认按北京时间每天 **00:00** 与 **12:00**（UTC `0 4,16 * * *`）自动执行两次，结果自动推送至 Telegram 及所有已配置的通知渠道，并在 `checkin_logs/` 导出可下载的明细日志与 Actions Artifact。

## 内置站点

| `provider` | 域名 | 默认代理 | 执行方式 |
| --- | --- | --- | --- |
| `anyrouter`（省略时的默认值） | `https://anyrouter.top` | 否 | 查询 New API 当日签到状态，尚未签到时提交一次 |
| `agentrouter` | `https://ps.air-outer.com` | 否 | 原有账号密码流程登录、退出、重登并核对账号；令牌或 session 读取已认证账号资料 |
| `agentrouter-org` | `https://agentrouter.org` | 是 | 通过代理访问站点并读取账号资料 / 执行登录签到（支持令牌、session 或账号密码）；未配置代理时跳过并报错 |
| `hajiminbld` | `https://api.hajiminbld.xyz` | 否 | 按 New API v1 协议查询 `/api/user/checkin` 状态并在未签到时提交一次；站点未启用签到时记录为跳过，不计为失败 |
| `openastra` | `https://www.openastra.cloud` | 否 | 按 New API v1 协议查询 `/api/user/checkin` 状态并在未签到时提交一次；必须使用 `www` 域名 |
| `arcabox` | `https://arcabox.org` | 否 | 按 Sub2API 协议使用邮箱+密码或访问令牌登录，查询 `/api/v1/user/checkin?timezone=Asia%2FShanghai` 状态并在未签到时提交一次；功能未开启或未满足邀请/充值资格时记录为跳过；必须使用裸域名 `arcabox.org` |

其他自定义站点可通过 `PROVIDERS` Secret 定义。

> 方舟Ai 当前直连可用，但站点启用了风控且位于 Cloudflare 后；若 GitHub Actions 登录被风控，可在 `PROVIDERS` 中设置 `{"arcabox":{"use_proxy":true}}` 并配置代理 Secrets。

## 账号 Secret 配置

支持为每个站点单独设置专用 Secret，也可通过 `ANYROUTER_ACCOUNTS` 统一配置并指定 `provider`：

| Secret 名称 | 默认绑定 `provider` | 示例 |
| --- | --- | --- |
| `AGENTROUTER_ORG_ACCOUNTS` | `agentrouter-org` | `[{"name":"AgentRouter Org","token":"面板令牌"}]` |
| `ANYROUTER_TOP_ACCOUNTS` | `anyrouter` | `[{"name":"AnyRouter","token":"面板令牌"}]` |
| `HAJIMINBLD_ACCOUNTS` | `hajiminbld` | `[{"name":"Star API","token":"面板令牌"}]` |
| `OPENASTRA_ACCOUNTS` | `openastra` | `[{"name":"OpenAstra","token":"面板令牌"}]` |
| `ARCABOX_ACCOUNTS` | `arcabox` | `[{"name":"方舟Ai","email":"登录邮箱","password":"登录密码"}]` |
| `AGENTROUTER_ACCOUNTS` | `agentrouter` | `[{"name":"AgentRouter","username":"登录名","password":"密码"}]` |
| `ANYROUTER_ACCOUNTS` | `anyrouter`（可自定义 `provider`） | 见下方综合示例 |

综合示例（`ANYROUTER_ACCOUNTS`）：

```json
[
  {"provider":"anyrouter","name":"AnyRouter 主号 PAT","token":"该站点的面板个人访问令牌"},
  {"provider":"anyrouter","name":"AnyRouter 刷新会话","cookies":{"new_api_refresh":"sid.secret"}},
  {"provider":"agentrouter-org","name":"AgentRouter Org","token":"该站点的面板个人访问令牌"},
  {"provider":"hajiminbld","name":"Star API","token":"该站点的面板个人访问令牌"},
  {"provider":"openastra","name":"OpenAstra","token":"该站点的面板个人访问令牌"},
  {"provider":"arcabox","name":"方舟Ai","email":"登录邮箱","password":"登录密码"}
]
```

认证方式按优先级自动选择：
1. **面板访问令牌（推荐）**：填写 `token` 或 `access_token`。New API 站点走 `Authorization: Bearer`，并自动省略冗余 `New-API-User` 请求头。
2. **New API v1.0 刷新 Cookie**：`cookies`（JSON 对象或 Cookie 字符串）中包含 `new_api_refresh`，可省略 `api_user`；脚本先调 `POST /api/user/auth/refresh` 换取短期 Bearer 令牌，失败即停止。
3. **旧版会话 Cookie**：填写 `session` 或 `cookies: {"session":"…"}`，按站点要求填写 `api_user`。
4. **账号密码 API 登录**：填写 `username` 或 `email` 搭配 `password`，兼容 New API v1.0 与旧版登录响应。

方舟Ai（`arcabox`）使用 Sub2API 协议，仅支持邮箱+密码登录（`email` 或 `username` + `password`）或直接填写当前有效的访问令牌 `token`/`access_token`，不支持 session/cookie。推荐使用邮箱+密码：访问令牌默认约 24 小时过期，刷新令牌会轮换，脚本每次运行都会重新登录获取新令牌。

专用 Secret（`AGENTROUTER_ORG_ACCOUNTS`、`ANYROUTER_TOP_ACCOUNTS`、`HAJIMINBLD_ACCOUNTS`、`OPENASTRA_ACCOUNTS`、`ARCABOX_ACCOUNTS`、`AGENTROUTER_ACCOUNTS`）仅接受对应内置 `provider`；`ANYROUTER_ACCOUNTS` 可混合多个站点并自动去重。

## 自定义站点 Secret（`PROVIDERS`）

```json
{
  "my-newapi": {"domain":"https://newapi.example.com","kind":"newapi"},
  "my-oneapi": {
    "domain":"https://oneapi.example.com",
    "kind":"oneapi",
    "sign_in_path":"/api/user/sign_in",
    "token_scheme":"raw"
  },
  "anyrouter": {"bypass_method":"waf_cookies"},
  "agentrouter-org": {"use_proxy":true}
}
```

- `kind` 可选 `newapi`、`oneapi`、`profile`、`sub2api`；`user_info_path`、`login_api_path`、`login_path`、`api_user_key` 可按站点覆写。`sub2api` 默认使用 `/api/v1/user/checkin`、`/api/v1/auth/login` 与 `/api/v1/auth/me`。
- `use_proxy`（默认 `false`，`agentrouter-org` 默认 `true`）：开启后请求与 WAF 浏览器均走 `CHECKIN_PROXY_URL`；未配置代理时跳过并报错，不静默直连。
- `bypass_method: "waf_cookies"` 与 `waf_cookie_names`：按需启动可选 CloakBrowser 获取 WAF Cookie。内置 `anyrouter` 默认 `["acw_tc","cdn_sec_tc","acw_sc__v2"]`，`agentrouter-org` 默认 `["acw_tc"]`。

## 代理配置（可选）

多平台工作流通过 `scripts/setup_proxy.sh` 统一管理代理，按优先级单选第一个非空 Secret（命中后不降级），结束后执行 `scripts/stop_proxy.sh` 清理：

1. `SOFTETHER_VPN_CONFIG`：SoftEther 导出的完整 `.vpn` 原文（独立 network namespace fail-closed 隔离）。
2. `PROXY_MIHOMO_CONFIG`：FlClash/Clash 配置中的顶层 `proxies:` 节点列表原文，用 Mihomo 直接启动，**不会请求订阅链接**，支持 `obfs` 等 Mihomo 节点插件。
3. `PROXY_SUBSCRIPTION_URL`：Clash/Mihomo 订阅链接，每次运行都需要下载订阅。
4. `PROXY_SHARE_LINKS`：节点分享链接（`vless://`、`vmess://`、`trojan://`、`ss://`、`hy2://`、`hysteria2://`、`socks://`、`http://`、`https://`），由 `sing-box` `urltest` 自动选节点；带 `obfs` 等插件的 SS 节点请改用 `PROXY_MIHOMO_CONFIG`。
5. 本地可直接设置 `CHECKIN_PROXY_URL=http://127.0.0.1:7890`。

`PROXY_MIHOMO_CONFIG` 只接受 `proxies:` 及其节点列表，不要粘贴订阅 URL、FlClash 应用设置或其他顶层配置。例如：

```yaml
proxies:
  - {name: "香港节点", server: "node.example.com", port: 10011, type: ss, cipher: aes-128-gcm, password: "替换为节点密码", plugin: obfs, plugin-opts: {mode: http, host: "替换为插件主机"}, udp: false}
```

## WAF Cookie 自动获取（按需启用）

遇到 ESA/Tengine WAF 返回包含 `arg1` 的 HTML 挑战页时：
- 仓库变量 `WAF_BYPASS_ENABLED=true`：自动为内置 `anyrouter`、`agentrouter-org` 与 `agentrouter`（`ps.air-outer.com`）启用 `waf_cookies`。
- 默认使用内置纯 Python 求解器计算 `acw_sc__v2` Cookie，无需浏览器、无需许可证，GitHub 托管 Runner 可直接运行。
- 如站点升级验证方式且 HTTP 求解失败，可配置仓库 Secret `CLOAKBROWSER_LICENSE_KEY`，工作流会自动安装可选 `cloakbrowser`（`uv sync --frozen --extra waf`）并缓存浏览器作为回退。
- 也可在 `PROVIDERS` 中给指定站点设置 `"bypass_method":"waf_cookies"` 与 `waf_cookie_names`。
- `agentrouter.org` 与 `ps.air-outer.com` 对 GitHub 托管 Runner 的出口 IP 会返回阿里云滑块验证页（`aliyun_waf_aa`），无法用 HTTP Cookie 求解；请配置上述代理 Secrets，或通过 `MULTI_CHECKIN_RUNNER_LABEL` 使用自托管 Runner。

## 定时调度、通知与失败日志导出

- 定时：`agentrouter-signin.yml` 配置 `cron: '0 4,16 * * *'`（北京时间 12:00 与 00:00），统一执行星驰（若已配置 `XINGCHI_ACCOUNTS`）与全部多平台站点；`checkin.yml` 仅保留手动 `workflow_dispatch` 入口，避免重复定时触发和并发推送两条消息。
- 通知：配置 `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID` 即可推送 Telegram；其余 8 种渠道（SMTP 邮件、PushPlus、Server 酱、钉钉、飞书、企业微信、Gotify、Bark）配置后并行推送。Telegram 超长消息自动安全分段。
- 余额：成功签到后会附带当前余额。New API / One API 读取 `/api/user/self` 的 `quota`，Sub2API（方舟Ai）读取 `/api/v1/auth/me` 的 `balance`，AgentRouter 读取 `/api/user/self` 的 `quota`；余额查询失败不会影响签到结果，通知中会省略余额。
- 失败日志导出明细：每次运行生成 `checkin_logs/checkin-report.md` 和 `checkin_logs/checkin-report.json`（记录时间、站点、域名、脱敏账号、状态、错误详情与 Run URL，不包含任何凭据），并由 GitHub Actions 上传 Artifact（`checkin-logs-multi-<run_id>-<run_attempt>`，保留 30 天），同时写入 Actions Step Summary 与通知消息。

New API 签到/刷新协议与三层代理模块源自参考项目，沿用仓库 BSD-2-Clause 许可证。[参考项目](https://github.com/millylee/anyrouter-check-in/tree/3b4dfc6bbd701d3e23054c7aeae381215beab508) · [许可证](../LICENSE)
