import argparse
import json
import os
from dataclasses import dataclass, field
from decimal import Decimal

import httpx
from dotenv import load_dotenv

from utils.waf import BROWSER_ACCEPT_LANGUAGE, BROWSER_USER_AGENT

SITE_ORIGIN = 'https://ps.air-outer.com'


class AgentRouterError(RuntimeError):
	"""AgentRouter did not confirm the requested operation."""


@dataclass(frozen=True)
class Account:
	name: str
	username: str = field(repr=False)
	password: str = field(repr=False)


def parse_accounts(raw: str, *, legacy: bool = False) -> list[Account]:
	try:
		entries = json.loads(raw or '[]')
	except ValueError as error:
		raise AgentRouterError('AgentRouter 账号配置需要使用有效的 JSON 数组。') from error
	if not isinstance(entries, list):
		raise AgentRouterError('AgentRouter 账号配置需要使用 JSON 数组。')
	accounts = []
	for index, entry in enumerate(entries, start=1):
		if legacy and (not isinstance(entry, dict) or entry.get('provider') != 'agentrouter'):
			continue
		if not isinstance(entry, dict) or entry.get('provider', 'agentrouter') != 'agentrouter':
			raise AgentRouterError(f'第 {index} 项需要填写 AgentRouter 账号。')
		username = entry.get('username') or entry.get('email')
		password = entry.get('password')
		if not isinstance(username, str) or not username.strip() or not isinstance(password, str) or not password:
			raise AgentRouterError(f'第 {index} 个 AgentRouter 账号需要填写 username（或 email）和 password。')
		name = entry.get('name')
		label = ' '.join(name.split())[:80] if isinstance(name, str) else ''
		accounts.append(Account(label or f'账号 {index}', username.strip(), password))
	if not accounts:
		raise AgentRouterError('请在 AGENTROUTER_ACCOUNTS 中配置 AgentRouter 账号。')
	return accounts


def create_client() -> httpx.Client:
	client = httpx.Client(
		base_url=SITE_ORIGIN,
		timeout=httpx.Timeout(25.0, connect=10.0),
		trust_env=False,
		follow_redirects=False,
		headers={
			'Accept': 'application/json',
			'Accept-Language': BROWSER_ACCEPT_LANGUAGE,
			'Origin': SITE_ORIGIN,
			'Referer': f'{SITE_ORIGIN}/login',
			'User-Agent': BROWSER_USER_AGENT,
		},
	)
	if os.getenv('WAF_BYPASS_ENABLED', '').strip().lower() in {'1', 'true', 'yes', 'on'}:
		try:
			from utils.waf import WafError, fetch_waf_cookies

			cookies = fetch_waf_cookies(f'{SITE_ORIGIN}/login', ('acw_tc',), use_proxy=False)
		except WafError:
			pass
		else:
			for name, value in cookies.items():
				client.cookies.set(name, value)
	return client


def request_data(client: httpx.Client, method: str, path: str, phase: str, **kwargs):
	try:
		response = client.request(method, path, **kwargs)
	except httpx.RequestError as error:
		raise AgentRouterError(f'{phase}连接失败（{type(error).__name__}）。') from error
	media = response.headers.get('content-type', '').partition(';')[0].strip().lower()
	challenged = response.headers.get('cf-mitigated', '').lower() == 'challenge'
	verification_page = media == 'text/html' and b'CF_APP_WAF' in response.content[:65536]
	slider_page = media == 'text/html' and (
		b'aliyun_waf_aa' in response.content[:65536] or b'aliyunCaptcha' in response.content[:65536]
	)
	if slider_page:
		raise AgentRouterError(
			f'{phase}遇到阿里云滑块验证（HTTP {response.status_code}），请配置代理 Secrets 或使用自托管 Runner。'
		)
	if challenged or verification_page:
		raise AgentRouterError(f'{phase}遇到站点访问校验（HTTP {response.status_code}）。')
	if response.status_code != 200:
		raise AgentRouterError(f'{phase}收到 HTTP {response.status_code}。')
	try:
		payload = response.json()
	except ValueError as error:
		raise AgentRouterError(f'{phase}未收到有效的站点 JSON 响应。') from error
	if not isinstance(payload, dict) or payload.get('success') is not True:
		raise AgentRouterError(f'{phase}未获站点确认。')
	return payload.get('data')


def site_quota_unit(client: httpx.Client) -> int | None:
	info = request_data(client, 'GET', '/api/status', '公开接口')
	if not isinstance(info, dict):
		raise AgentRouterError('公开接口未返回站点状态。')
	if info.get('turnstile_check') is True:
		raise AgentRouterError('站点要求交互验证，请使用站点支持的登录方式。')
	unit = info.get('quota_per_unit')
	return unit if type(unit) is int and unit > 0 else None


def user_id(profile, phase: str) -> str:
	if isinstance(profile, dict) and profile.get('require_2fa') is True:
		raise AgentRouterError(f'{phase}需要在站点完成双因素验证。')
	value = str(profile.get('id', '')) if isinstance(profile, dict) else ''
	if not value.isascii() or not value.isdecimal():
		raise AgentRouterError(f'{phase}未返回有效用户标识。')
	return value


def format_balance(quota: int, quota_unit: int | None) -> str:
	if quota_unit is None:
		return f'当前额度 {quota}'
	return f'当前余额 ${Decimal(quota) / quota_unit:.2f}'


def login(client: httpx.Client, account: Account, phase: str) -> str:
	profile = request_data(
		client, 'POST', '/api/user/login', phase, json={'username': account.username, 'password': account.password}
	)
	identifier = user_id(profile, phase)
	if not any(cookie.name == 'session' and cookie.value for cookie in client.cookies.jar):
		raise AgentRouterError(f'{phase}未建立有效会话。')
	return identifier


def signin_account(client: httpx.Client, account: Account, quota_unit: int | None, *, expected_id: str = '') -> str:
	identifier = login(client, account, '首次登录')
	if expected_id and expected_id != identifier:
		raise AgentRouterError('站点返回的账号与配置不符。')
	headers = {'New-API-User': identifier}
	request_data(client, 'GET', '/api/user/logout', '退出登录', headers=headers)
	client.cookies.clear()
	if login(client, account, '重新登录') != identifier:
		raise AgentRouterError('重登返回的账号与首次登录不一致。')
	profile = request_data(client, 'GET', '/api/user/self', '新会话校验', headers=headers)
	if user_id(profile, '新会话校验') != identifier:
		raise AgentRouterError('重登会话返回了不同的账号。')
	quota = profile.get('quota')
	if type(quota) is not int:
		return '已完成退出重登并确认新会话，站点未返回余额。'
	return f'已完成退出重登并确认新会话，{format_balance(quota, quota_unit)}。'


def main(argv=None) -> int:
	parser = argparse.ArgumentParser(description='AgentRouter 直连签到。')
	parser.add_argument('--diagnose', action='store_true', help='仅查询公开接口。')
	parser.add_argument('--no-notify', action='store_true', help='关闭通知。')
	args = parser.parse_args(argv)
	if not args.diagnose:
		load_dotenv()

	operation = '公开接口诊断' if args.diagnose else '签到'
	lines = [f'AgentRouter {operation}（{SITE_ORIGIN}）']
	failed = False
	try:
		with create_client() as public_client:
			quota_unit = site_quota_unit(public_client)
		if args.diagnose:
			print(f'AgentRouter 公开接口正常（{SITE_ORIGIN}）。')
			return 0
		dedicated = os.getenv('AGENTROUTER_ACCOUNTS', '').strip()
		accounts = parse_accounts(dedicated or os.getenv('ANYROUTER_ACCOUNTS', ''), legacy=not dedicated)
		for account in accounts:
			try:
				with create_client() as client:
					result = signin_account(client, account, quota_unit)
			except AgentRouterError as error:
				failed = True
				lines.append(f'[失败] {account.name}：{error}')
			else:
				lines.append(f'[完成] {account.name}：{result}')
	except AgentRouterError as error:
		failed = True
		lines.append(f'[失败] {error}')

	repository = os.getenv('GITHUB_REPOSITORY', '')
	run_id = os.getenv('GITHUB_RUN_ID', '')
	if repository and run_id:
		lines.append(f'运行详情：https://github.com/{repository}/actions/runs/{run_id}')
	message = '\n'.join(lines)
	print(message)
	if not args.diagnose and not args.no_notify:
		from utils.notify import notify

		notify.push_message('AgentRouter 签到', message, msg_type='text')
	return int(failed)


if __name__ == '__main__':
	raise SystemExit(main())
