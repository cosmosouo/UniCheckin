import os

from utils.notify import NotificationKit


def main() -> int:
	kit = NotificationKit()
	if not kit.telegram_bot_token or not kit.telegram_chat_id:
		print('请先在仓库 Secrets 中设置 TELEGRAM_BOT_TOKEN 和 TELEGRAM_CHAT_ID。')
		return 2
	message = 'Telegram 通知已接通。UniCheckin 将推送签到结果。'
	repository = os.getenv('GITHUB_REPOSITORY', '').strip()
	run_id = os.getenv('GITHUB_RUN_ID', '').strip()
	if repository and run_id:
		message += f'\n测试详情：https://github.com/{repository}/actions/runs/{run_id}'
	try:
		kit.send_telegram('UniCheckin · 通知测试', message)
	except Exception as error:
		print(f'Telegram 测试失败（{type(error).__name__}）。请检查 Token、Chat ID，并先给机器人发送 /start。')
		return 1
	print('Telegram 测试消息发送成功。')
	return 0


if __name__ == '__main__':
	raise SystemExit(main())
