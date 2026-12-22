# 星驰专用模块

星驰网页为 `https://xingchiapi.com/`。签到模块使用网页面板令牌，请求 `https://api.xingchiapi.com/api/v1`。

## 1. 获取网页登录令牌

1. 在浏览器登录星驰网页。
2. 按 F12，选择 **Application（应用）→ Local Storage（本地存储）→ https://xingchiapi.com**。
3. 复制 `auth_token` 和 `refresh_token` 两项的值。

这两项是**网页面板登录令牌**，不是用来调用模型的 `sk-...` API Key。令牌不要提交到代码库或发送到聊天。模块不需要网页登录密码，不会自动处理网页登录验证码。

## 2. 配置仓库 Secrets

打开 **Settings → Secrets and variables → Actions → Secrets → New repository secret**。

### `XINGCHI_ACCOUNTS`

填写 JSON 数组，可放多个账号：

```json
[
  {
    "name": "星驰主号",
    "auth_token": "替换为网页中的auth_token",
    "refresh_token": "替换为网页中的refresh_token"
  },
  {
    "name": "星驰副号",
    "auth_token": "替换为副号的auth_token",
    "refresh_token": "替换为副号的refresh_token"
  }
]
```

只有一个账号时删除第二个对象即可。`access_token` 是 `auth_token` 的兼容别名。仅填写 `auth_token` 也能运行，但过期后需要手动更新；仅填写有效的 `refresh_token` 时会先续期。

### `XINGCHI_STATE_KEY`

这是加密会话缓存的 Fernet 密钥，与星驰账号密码、API Key 均无关。配置一次后应保持不变；如果仓库里已经存在，请保留。

在已安装项目依赖的本地环境中，可通过以下命令生成，然后填入 GitHub Secret：

```bash
uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

模块续期后会立即加密保存新的访问/刷新令牌，后续执行优先使用缓存。GitHub Actions 只缓存 `.state/xingchi.enc` 密文，不会把令牌写回仓库或 Secret，也不上传明文会话附件。不同账号逐一执行，一个账号失败后会继续处理其他账号。

## 3. 手动验证与通知

日常定时签到由 **Actions → 多平台自动签到（星驰、AgentRouter、New API、One API）** 统一执行，并将星驰与其余站点汇总到同一条 Telegram 通知中。如需单独手动触发或验证星驰模块，可打开 **Actions → 星驰自动签到（仅手动） → Run workflow**，保持 `validate_only` 不勾选。

勾选 `validate_only` 只安装依赖并运行离线测试，不读取账号 Secrets、不续期、不发送签到请求或通知。部署测试通过不代表真实账号签到通过。

模块先读取今日状态，仅在活动开启且尚未领取时提交。提交成功、重复领取、超时或服务端错误后，都会尝试再次查询；只有回读 `claimed_today=true` 才报告成功。不根据 HTTP 200、余额变化或 POST 响应中的状态推断成功。

签到成功后，模块会额外读取 `/api/v1/auth/me` 的 `balance`，在通知中显示当前余额；余额读取失败不会影响签到结果，也不会阻止其他账号运行。

若活动关闭，报告跳过；若领取结果无法确认，报告失败并停止，不自动重复提交该领取请求。认证明确返回 401 时，最多进行一次续期重试。

## 4. 开启定时任务

手动确认真实签到成功后，打开 **Settings → Secrets and variables → Actions → Variables**，确认 `MULTI_CHECKIN_SCHEDULE_ENABLED` 与 `CHECKIN_SCHEDULE_ENABLED` 均为 `true`（或未设为 `false`）。

统一工作流每天在北京时间 00:00 和 12:00 调度。已领取时只查询。将 `CHECKIN_SCHEDULE_ENABLED` 设为 `false` 可在统一调度中仅跳过星驰，手动运行仍可使用。

## 会话失效与缓存重置

- 看到“认证失效”“上次续期未确认”或“刷新令牌失效”时，在星驰网页重新登录，更新 `XINGCHI_ACCOUNTS` 中对应账号的两项令牌。
- 续期请求超时后，模块无法确认服务器是否已轮换令牌，因此不会在下一次执行中盲目复用旧刷新令牌，需要重新登录更新凭据。
- GitHub 缓存可能被清理，网页重新登录/退出也可能使自动任务使用的会话失效。自动续期依赖服务器接受现有刷新令牌及缓存仍可用，不保证永久免维护。建议使用专门的浏览器配置文件获取自动任务的登录令牌。
- 如果更换了 `XINGCHI_STATE_KEY`，或缓存无法解密，请先重新登录并更新 `XINGCHI_ACCOUNTS`，再将仓库变量 `XINGCHI_STATE_GENERATION` 改为一个新值，如 `2`，让任务使用新的缓存空间。
- 不要把 `.runtime/` 中的本地密钥或 `.state/` 中的会话文件提交到 Git。两处已加入忽略规则。

## 本地运行

将账号 JSON 放进本地 `.env` 的 `XINGCHI_ACCOUNTS`，运行：

```bash
uv sync --frozen
uv run python xingchi_checkin.py --query --no-notify
uv run python xingchi_checkin.py
```

`--query` 不提交签到，但访问令牌过期时仍会尝试续期。`--no-notify` 关闭通知。未设置本地 `XINGCHI_STATE_KEY` 时，会自动在 `.runtime/xingchi-state.key` 创建本地密钥。

## 协议参考

- 星驰官网公开前端：API 域名、`auth_token`/`refresh_token` 和 `/auth/refresh` 协议。
- [L0NE-6/Xingchi-Daily](https://github.com/L0NE-6/Xingchi-Daily)：GET/POST/GET 状态回读流程参考。

本模块使用当前项目已有的 HTTP 和通知结构，新增 Fernet 加密依赖。公开参考项目的源码未整包导入，原项目许可证保持不变。
