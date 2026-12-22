# Telegram 签到通知

## 配置两项 Secret

在 [BotFather](https://t.me/BotFather) 中发送 `/newbot` 创建机器人；已有机器人可通过 BotFather 管理菜单获取 Token。

打开刚创建的机器人，点击 Start 或发送 `/start`。个人聊天必须先由你主动开始，机器人才能向你发送消息。

打开仓库 Settings → Secrets and variables → Actions → New repository secret，添加以下两项：

| 名称 | 内容 |
| --- | --- |
| `TELEGRAM_BOT_TOKEN` | BotFather 提供的 Token。 |
| `TELEGRAM_CHAT_ID` | 接收消息的聊天 ID，个人聊天为数字 ID，群组通常为负数；也可使用公开频道的 `@频道用户名`。 |

Token 只保存到 Secrets，不要写入仓库文件、Issues 或工作流输入框。

## 获取 Chat ID

已将 Token 保存到仓库 Secrets 时，可以在云端获取，无需再次输入 Token：

1. 给自己的机器人发送一段容易区分的文字。
2. 打开 Actions → **Telegram 通知测试** → Run workflow，操作选择 `get_chat_id`，将刚才的文字填入 `verification_text`。
3. 运行完成后，在任务摘要中查看匹配消息对应的 Chat ID，将它保存为 `TELEGRAM_CHAT_ID` Secret。
4. 操作选择 `send_test` 再运行一次，确认收到通知。

查询只显示聊天编号和类型，不显示消息正文、姓名或 Token。已有 webhook 的机器人应从原接收程序取得 Chat ID，查询任务会保留原配置。

给自己的机器人发送一条新消息后，可以通过 Telegram 官方 Bot API 的 `getUpdates` 获取该会话的 `message.chat.id`。例如在自己的电脑中运行以下 Python 代码，Token 将在输入时隐藏，输出只显示聊天 ID：

```python
from getpass import getpass
import json
from urllib.request import urlopen

token = getpass('Bot Token: ').strip()
try:
    with urlopen(f'https://api.telegram.org/bot{token}/getUpdates', timeout=30) as response:
        updates = json.load(response)
    for update in updates.get('result', []):
        message = update.get('message') or update.get('channel_post') or {}
        chat = message.get('chat') or {}
        if 'id' in chat:
            print(chat['id'])
except Exception:
    print('获取失败，请检查 Token、网络连接，以及机器人是否由其他程序管理。')
```

如果没有输出，请重新向机器人发一条消息后再获取。已有机器人若被其他程序通过 webhook 或轮询使用，应从该程序的会话配置取得 ID，避免干扰它的消息处理。群组接收需先添加机器人，频道接收需让机器人有发布权限。

## 测试与结果查看

1. 保存两个 Secret。
2. 打开 Actions → **Telegram 通知测试** → Run workflow。
3. 确认 Telegram 中收到“UniCheckin · 通知测试”。此任务不会运行任何站点的签到。
4. **多平台自动签到（星驰、AgentRouter、New API、One API）** 每次定时运行会将星驰与其余多平台账号的签到结果汇总为一条通知推送（超长时自动安全分段）。

签到通知会在有奖励时显示“签到奖励”，并在站点返回余额时追加“当前余额”；余额查询失败不会影响签到结果，也不会中断通知。

常见错误：Token 错误或已撤销；Chat ID 填成机器人用户名；未给机器人发送 `/start`；机器人被屏蔽；群组或频道没有相应权限。
