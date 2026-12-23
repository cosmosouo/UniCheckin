"""Multi-account check-in using each configured platform's dashboard API."""

import argparse
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit

import httpx
from dotenv import load_dotenv

import agentrouter_signin as agentrouter
import xingchi_checkin as xingchi
from utils.newapi import (
	NEW_API_AUTH_REFRESH_PATH,
	NEW_API_REFRESH_COOKIE_NAME,
	exchange_refresh_cookie,
	execute_new_api_checkin,
	read_quota_balance,
)
from utils.proxy import get_proxy_server
from utils.report import failure_export_hint, run_url_from_env, write_checkin_report
from utils.sub2api import (
	SUB2API_CALENDAR_CHECKIN_PATH,
	Sub2ApiError,
	execute_sub2api_calendar_checkin,
	execute_sub2api_checkin,
	login_sub2api,
	read_sub2api_balance,
)
from utils.waf import BROWSER_ACCEPT_LANGUAGE, BROWSER_USER_AGENT, WafError, fetch_waf_cookies

NEW_PATH = '/api/user/checkin'
SUB2API_NEW_PATH = '/api/v1/user/checkin'
AGENTROUTER_ORG_HOST = 'agentrouter.org'
BUILTIN_WAF_COOKIES: dict[str, tuple[str, ...]] = {
	'anyrouter': ('acw_tc', 'cdn_sec_tc', 'acw_sc__v2'),
	'agentrouter-org': ('acw_tc',),
	'agentrouter': ('acw_tc',),
}
BUILTINS: dict[str, dict[str, Any]] = {
	'anyrouter': {'domain': 'https://anyrouter.top', 'kind': 'newapi', 'login_path': '/sign-in'},
	'agentrouter': {'domain': agentrouter.SITE_ORIGIN, 'kind': 'profile', 'login_path': '/login'},
	'agentrouter-org': {
		'domain': f'https://{AGENTROUTER_ORG_HOST}',
		'kind': 'profile',
		'login_path': '/login',
		'use_proxy': True,
	},
	'arcabox': {'domain': 'https://arcabox.org', 'kind': 'sub2api', 'login_path': '/login'},
	'omniai': {
		'domain': 'https://sub.omniai.cc',
		'kind': 'sub2api',
		'sign_in_path': SUB2API_CALENDAR_CHECKIN_PATH,
		'login_path': '/login',
	},
}
DEDICATED_ACCOUNT_ENV: dict[str, str] = {
	'AGENTROUTER_ACCOUNTS': 'agentrouter',
	'AGENTROUTER_ORG_ACCOUNTS': 'agentrouter-org',
	'ANYROUTER_TOP_ACCOUNTS': 'anyrouter',
	'ARCABOX_ACCOUNTS': 'arcabox',
	'OMNIAI_ACCOUNTS': 'omniai',
}
ACCOUNT_ENV_ORDER: tuple[tuple[str, str], ...] = (
	('AGENTROUTER_ACCOUNTS', 'agentrouter'),
	('AGENTROUTER_ORG_ACCOUNTS', 'agentrouter-org'),
	('ANYROUTER_TOP_ACCOUNTS', 'anyrouter'),
	('ARCABOX_ACCOUNTS', 'arcabox'),
	('OMNIAI_ACCOUNTS', 'omniai'),
	('ANYROUTER_ACCOUNTS', 'anyrouter'),
)


class CheckinError(ValueError):
	pass


class CheckinSkipped(CheckinError):
	pass


def _waf_bypass_enabled() -> bool:
	return os.getenv('WAF_BYPASS_ENABLED', '').strip().lower() in {'1', 'true', 'yes', 'on'}


def endpoint(path):
	if not isinstance(path, str) or not path.startswith('/') or path.startswith('//') or '\\' in path:
		raise CheckinError('接口路径须为本站以 / 开头的路径。')
	if any(c.isspace() or not c.isprintable() for c in path) or '#' in path:
		raise CheckinError('接口路径格式无效。')
	return path


def append_balance(message: str, balance: str | None) -> str:
	if not balance:
		return message
	return f'{message.rstrip().rstrip("。.!！?？")}，当前余额 {balance}。'


@dataclass(frozen=True)
class Provider:
	name: str
	domain: str
	kind: str
	signin: str | None
	profile: str
	login: str
	user_header: str
	scheme: str
	use_proxy: bool = False
	bypass_method: str | None = None
	waf_cookie_names: tuple[str, ...] = ()
	login_page: str = '/login'


def provider_for(name, definitions):
	if not isinstance(name, str) or not re.fullmatch(r'[\w.-]{1,64}', name):
		raise CheckinError('provider 名称无效。')
	if name not in BUILTINS and name not in definitions:
		raise CheckinError('未在 PROVIDERS 中定义此站点。')
	override = definitions.get(name, {})
	if not isinstance(override, dict):
		raise CheckinError('站点配置须为 JSON 对象。')
	cfg = {**BUILTINS.get(name, {}), **override}
	domain = cfg.get('domain')
	if not isinstance(domain, str) or any(c.isspace() or not c.isprintable() or c == '\\' for c in domain):
		raise CheckinError('站点需要有效的 HTTPS 地址。')
	try:
		url = urlsplit(domain)
		valid = url.scheme == 'https' and url.hostname and url.username is None and not url.query and not url.fragment
		_ = url.port
	except ValueError:
		valid = False
	if not valid:
		raise CheckinError('站点需要无内嵌凭据的 HTTPS 地址。')
	domain = domain.rstrip('/')
	if name in BUILTINS and domain != BUILTINS[name]['domain']:
		raise CheckinError(f'{name} 固定使用 {BUILTINS[name]["domain"]}。请移除该域名覆盖并使用对应站点的凭据。')
	path = cfg.get('sign_in_path', NEW_PATH)
	kind = cfg.get(
		'kind',
		'profile'
		if path is None
		else 'newapi'
		if path == NEW_PATH
		else 'sub2api'
		if path == SUB2API_NEW_PATH
		else 'oneapi',
	)
	if kind not in ('newapi', 'oneapi', 'profile', 'sub2api'):
		raise CheckinError('kind 可选 newapi、oneapi、profile 或 sub2api。')
	path = cfg.get(
		'sign_in_path',
		{'newapi': NEW_PATH, 'oneapi': '/api/user/sign_in', 'sub2api': SUB2API_NEW_PATH, 'profile': None}[kind],
	)
	if (kind == 'profile') != (path is None):
		raise CheckinError('profile 使用空签到路径，其他模式需要签到路径。')
	header = cfg.get('api_user_key', 'New-API-User')
	if not isinstance(header, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9-]*', header):
		raise CheckinError('用户 ID 请求头名称无效。')
	if header.lower() in {
		'authorization',
		'proxy-authorization',
		'cookie',
		'host',
		'content-length',
		'transfer-encoding',
	}:
		raise CheckinError('用户 ID 请求头与 HTTP 协议头冲突。')
	scheme = cfg.get('token_scheme', 'raw' if kind == 'oneapi' else 'bearer')
	if scheme not in ('raw', 'bearer'):
		raise CheckinError('token_scheme 可选 raw 或 bearer。')

	host = (httpx.URL(domain).host or '').rstrip('.').lower()
	default_use_proxy = host == AGENTROUTER_ORG_HOST
	use_proxy = cfg.get('use_proxy', default_use_proxy)
	if not isinstance(use_proxy, bool):
		raise CheckinError('use_proxy 必须为布尔值。')

	if 'bypass_method' in cfg:
		bypass_method = cfg['bypass_method']
	elif _waf_bypass_enabled() and name in BUILTIN_WAF_COOKIES:
		bypass_method = 'waf_cookies'
	else:
		bypass_method = None
	if bypass_method not in (None, 'waf_cookies'):
		raise CheckinError('bypass_method 仅支持 waf_cookies 或 null。')

	waf_cookie_names: tuple[str, ...] = ()
	if bypass_method == 'waf_cookies':
		raw_waf_names = cfg.get('waf_cookie_names', BUILTIN_WAF_COOKIES.get(name, ()))
		if not isinstance(raw_waf_names, (list, tuple)):
			raise CheckinError('waf_cookie_names 必须为字符串列表。')
		cleaned: list[str] = []
		for item in raw_waf_names:
			if not isinstance(item, str) or not re.fullmatch(r'[A-Za-z0-9_.-]+', item.strip()):
				raise CheckinError('waf_cookie_names 包含无效的 Cookie 名称。')
			cookie_name = item.strip()
			if cookie_name not in cleaned:
				cleaned.append(cookie_name)
		if not cleaned:
			raise CheckinError('bypass_method 为 waf_cookies 时需要配置至少一个有效的 waf_cookie_names。')
		waf_cookie_names = tuple(cleaned)

	default_profile = '/api/v1/auth/me' if kind == 'sub2api' else '/api/user/self'
	default_login = '/api/v1/auth/login' if kind == 'sub2api' else '/api/user/login'
	return Provider(
		name,
		domain,
		kind,
		endpoint(path) if path is not None else None,
		endpoint(cfg.get('user_info_path', default_profile)),
		endpoint(cfg.get('login_api_path', default_login)),
		header,
		scheme,
		use_proxy=use_proxy,
		bypass_method=bypass_method,
		waf_cookie_names=waf_cookie_names,
		login_page=endpoint(cfg.get('login_path', '/login')),
	)


@dataclass(frozen=True, repr=False)
class Credentials:
	method: str
	secret: str
	username: str = ''
	api_user: str = ''


def _parse_cookie_mapping(cookies: Any) -> dict[str, Any]:
	if cookies is None:
		return {}
	if isinstance(cookies, dict):
		return cookies
	if isinstance(cookies, str):
		parsed: dict[str, str] = {}
		for item in cookies.split(';'):
			key, separator, value = item.strip().partition('=')
			if separator and key.strip():
				parsed[key.strip()] = value.strip()
		return parsed
	raise CheckinError('cookies 格式无效。')


def _validate_cookie_value(value: Any, label: str) -> str:
	if not isinstance(value, str) or not re.fullmatch(r'[\x21-\x7e]+', value) or ';' in value:
		raise CheckinError(f'{label} 格式无效。')
	return value


def credentials(row):
	identifier = '' if row.get('api_user') is None else str(row['api_user']).strip()
	if identifier and not re.fullmatch(r'[0-9]+', identifier):
		raise CheckinError('api_user 应为账号的数字 ID。')
	token = row.get('token') or row.get('access_token')
	if token:
		if not isinstance(token, str):
			raise CheckinError('token 格式无效。')
		token = re.sub(r'^Bearer +', '', token.strip(), flags=re.I)
		if not re.fullmatch(r'[\x21-\x7e]+', token):
			raise CheckinError('token 格式无效。')
		return Credentials('token', token, api_user=identifier)

	cookie_map = _parse_cookie_mapping(row.get('cookies'))
	raw_refresh = row.get(NEW_API_REFRESH_COOKIE_NAME)
	if raw_refresh is None:
		raw_refresh = cookie_map.get(NEW_API_REFRESH_COOKIE_NAME)
	if raw_refresh is not None:
		if not isinstance(raw_refresh, str):
			raise CheckinError(f'{NEW_API_REFRESH_COOKIE_NAME} 格式无效。')
		refresh_value = raw_refresh.strip()
		if refresh_value:
			_validate_cookie_value(refresh_value, NEW_API_REFRESH_COOKIE_NAME)
			return Credentials('refresh_cookie', refresh_value, api_user=identifier)

	session = row.get('session')
	if session is None:
		session = cookie_map.get('session')
	if session is not None and session != '':
		session_value = _validate_cookie_value(session, 'session')
		return Credentials('session', session_value, api_user=identifier)

	user, password = row.get('username') or row.get('email'), row.get('password')
	if isinstance(user, str) and user.strip() and isinstance(password, str) and password:
		return Credentials('password', password, user.strip(), identifier)
	raise CheckinError('请配置面板访问令牌、new_api_refresh、session 或网页登录账号和密码。')


def legacy_checkin(client, url, headers):
	response = client.post(url, headers=headers)
	if response.status_code in (404, 405):
		raise CheckinError('站点未提供所配置的签到接口，请核对站点文档。')
	if response.status_code != 200:
		raise CheckinError(f'签到接口返回 HTTP {response.status_code}。')
	if (
		'html' in response.headers.get('content-type', '').lower()
		or response.headers.get('cf-mitigated') == 'challenge'
	):
		raise CheckinError('站点要求网页操作。')
	try:
		data = response.json()
	except ValueError:
		raise CheckinError('签到接口未返回 JSON。') from None
	if not isinstance(data, dict):
		raise CheckinError('签到响应格式异常。')
	msg = str(data.get('message') or data.get('msg') or '').casefold()
	already = (
		'今日已签到',
		'今天已签到',
		'已经签到',
		'已签到',
		'重复签到',
		'already checked in',
		'already signed in',
		'you have already checked in',
		'you have already signed in',
	)
	if msg.strip().startswith(already):
		return '今日已签到（站点返回）。'
	checks = []
	for key, expected in [('success', True), ('code', 0), ('ret', 1)]:
		if key in data:
			checks.append(type(data[key]) is type(expected) and data[key] == expected)
	if checks and all(checks):
		return '站点已确认签到。'
	raise CheckinError('站点未确认签到，请核对站点记录。')


def _extract_login_identity(profile: Any) -> tuple[str, str | None]:
	"""Extract (user_id, access_token) from legacy or New API v1.0 login payloads."""
	if isinstance(profile, dict) and profile.get('require_2fa') is True:
		agentrouter.user_id(profile, '面板登录')
	access_token: str | None = None
	user_obj = profile
	if isinstance(profile, dict):
		raw_token = profile.get('access_token')
		if isinstance(raw_token, str) and raw_token.strip():
			token = raw_token.strip()
			if not re.fullmatch(r'[\x21-\x7e]+', token):
				raise CheckinError('登录接口返回的 access_token 格式无效。')
			access_token = token
		nested_user = profile.get('user')
		if isinstance(nested_user, dict):
			user_obj = nested_user
	actual = agentrouter.user_id(user_obj, '面板登录')
	return actual, access_token


def check_sub2api_account(client, site, auth):
	try:
		if auth.method == 'password':
			token = login_sub2api(client, site.domain, auth.username, auth.secret)
		elif auth.method == 'token':
			token = auth.secret
		else:
			raise CheckinError('Sub2API 站点仅支持邮箱+密码登录或访问令牌，不支持 session/cookie。')
		if site.signin == SUB2API_CALENDAR_CHECKIN_PATH:
			result = execute_sub2api_calendar_checkin(client, site.domain, token)
		else:
			result = execute_sub2api_checkin(client, site.domain, token)
	except Sub2ApiError as error:
		raise CheckinError(str(error)) from None
	message = result.message
	if result.state != 'skipped' and result.success:
		balance = read_sub2api_balance(client, site.domain, token)
		message = append_balance(message, f'${balance}' if balance else None)
	if result.state == 'skipped':
		raise CheckinSkipped(message)
	if not result.success:
		raise CheckinError(message)
	return message


def check_account(client, site, auth):
	if site.bypass_method == 'waf_cookies':
		try:
			waf_cookies = fetch_waf_cookies(
				site.domain + site.login_page,
				site.waf_cookie_names,
				use_proxy=site.use_proxy,
			)
		except WafError as error:
			raise CheckinError(str(error)) from None
		for cookie_name, cookie_value in waf_cookies.items():
			client.cookies.set(cookie_name, cookie_value)

	if site.kind == 'sub2api':
		return check_sub2api_account(client, site, auth)

	headers: dict[str, str] = {}
	identifier = auth.api_user
	bearer_token: str | None = None

	if auth.method == 'password':
		if (
			site.name in ('agentrouter', 'agentrouter-org')
			and site.kind == 'profile'
			and site.profile == '/api/user/self'
			and site.login == '/api/user/login'
			and site.user_header.lower() == 'new-api-user'
		):
			unit = agentrouter.site_quota_unit(client)
			return agentrouter.signin_account(
				client, agentrouter.Account('', auth.username, auth.secret), unit, expected_id=identifier
			)
		profile = agentrouter.request_data(
			client,
			'POST',
			site.domain + site.login,
			'面板登录',
			json={'username': auth.username, 'password': auth.secret},
		)
		actual, access_token = _extract_login_identity(profile)
		if identifier and identifier != actual:
			raise CheckinError('登录会话或账号 ID 未获确认，请检查账号与站点验证要求。')
		if access_token:
			bearer_token = access_token
		elif site.kind == 'newapi' and any(
			c.name == NEW_API_REFRESH_COOKIE_NAME and c.value for c in client.cookies.jar
		):
			refreshed_token, refresh_error = exchange_refresh_cookie(client, site.domain)
			if not refreshed_token:
				raise CheckinError(f'刷新会话令牌失败，未发送签到请求。{refresh_error}')
			bearer_token = refreshed_token
		elif not any(c.name == 'session' and c.value for c in client.cookies.jar):
			raise CheckinError('登录会话或账号 ID 未获确认，请检查账号与站点验证要求。')
		identifier = actual
		if bearer_token:
			headers['Authorization'] = f'Bearer {bearer_token}'
	elif auth.method == 'token':
		headers['Authorization'] = ('Bearer ' if site.scheme == 'bearer' else '') + auth.secret
		bearer_token = auth.secret
	elif auth.method == 'refresh_cookie':
		if site.kind != 'newapi':
			raise CheckinError('new_api_refresh 仅支持 New API 站点，请核对站点配置。')
		refresh_path = httpx.URL(f'{site.domain}{NEW_API_AUTH_REFRESH_PATH}').path
		client.cookies.set(NEW_API_REFRESH_COOKIE_NAME, auth.secret, path=refresh_path)
		refreshed_token, refresh_error = exchange_refresh_cookie(client, site.domain)
		if not refreshed_token:
			raise CheckinError(f'刷新会话令牌失败，未发送签到请求。{refresh_error}')
		bearer_token = refreshed_token
		headers['Authorization'] = f'Bearer {bearer_token}'
	else:
		client.cookies.set('session', auth.secret)

	if identifier and not (site.kind == 'newapi' and bearer_token):
		headers[site.user_header] = identifier

	if site.kind == 'profile':
		profile = agentrouter.request_data(client, 'GET', site.domain + site.profile, '账号资料', headers=headers)
		actual = agentrouter.user_id(profile, '账号资料')
		if identifier and identifier != actual:
			raise CheckinError('站点返回的账号与配置不符。')
		message = '站点已确认账号访问，奖励以站点记录为准。'
		if site.name in ('agentrouter', 'agentrouter-org'):
			quota = profile.get('quota') if isinstance(profile, dict) else None
			if type(quota) is int and quota >= 0:
				try:
					unit = agentrouter.site_quota_unit(client)
				except agentrouter.AgentRouterError:
					unit = None
				message = f'站点已确认账号访问，{agentrouter.format_balance(quota, unit)}，奖励以站点记录为准。'
		return message
	if site.signin is None:
		raise CheckinError('缺少签到接口路径。')
	url = site.domain + site.signin
	if site.kind == 'newapi':
		result = execute_new_api_checkin(client, url, headers)
		if result.state == 'skipped':
			raise CheckinSkipped(result.message)
		if not result.success:
			raise CheckinError(result.message)
		message = result.message
		unit = result.quota_per_unit
	else:
		message = legacy_checkin(client, url, headers)
		unit = None
	balance = read_quota_balance(client, site.domain, headers, quota_per_unit=unit)
	return append_balance(message, balance)


def read_config(key, expected):
	raw = os.getenv(key, '').strip()
	if not raw:
		return expected()
	try:
		value = json.loads(raw)
	except ValueError:
		raise CheckinError(f'{key} 不是有效 JSON。') from None
	if not isinstance(value, expected):
		raise CheckinError(f'{key} 的 JSON 类型不正确。')
	return value


def run_accounts(*, scheduled=False, transport=None, details_out: list[dict[str, Any]] | None = None):
	def record(provider: str, domain: str, account: str, status: str, message: str) -> None:
		if details_out is not None:
			details_out.append(
				{'provider': provider, 'domain': domain, 'account': account, 'status': status, 'message': message}
			)

	lines, seen = [], set()
	failed = False
	if os.getenv('XINGCHI_ACCOUNTS', '').strip():
		if scheduled and os.getenv('CHECKIN_SCHEDULE_ENABLED', '').strip().lower() == 'false':
			lines.append('[跳过] xingchi · XINGCHI_ACCOUNTS：该站点已暂停定时运行。')
			record('xingchi', xingchi.API_ORIGIN, '', 'skipped', '该站点已暂停定时运行。')
		else:
			http_factory = (
				(lambda: httpx.Client(transport=transport, timeout=httpx.Timeout(30, connect=10), trust_env=False))
				if transport is not None
				else None
			)
			xingchi_results = xingchi.run_configured_accounts(http_factory=http_factory)
			lines.extend(xingchi.format_xingchi_lines(xingchi_results, prefix='xingchi · XINGCHI_ACCOUNTS'))
			for result in xingchi_results:
				if result['status'] == 'failed':
					failed = True
				record('xingchi', xingchi.API_ORIGIN, result['name'], result['status'], result['message'])
	try:
		definitions = read_config('PROVIDERS', dict)
	except CheckinError as error:
		record('config', '', 'PROVIDERS', 'failed', str(error))
		return [str(error)], True
	for key, default in ACCOUNT_ENV_ORDER:
		try:
			accounts = read_config(key, list)
		except CheckinError as error:
			lines.append(str(error))
			record('config', '', key, 'failed', str(error))
			failed = True
			continue
		for index, row in enumerate(accounts, 1):
			label = f'{key}[{index}]'
			site_name = default
			site_domain = ''
			account_name = ''
			try:
				if not isinstance(row, dict):
					raise CheckinError('账号必须为 JSON 对象。')
				name = row.get('provider', default)
				if key in DEDICATED_ACCOUNT_ENV and name != DEDICATED_ACCOUNT_ENV[key]:
					raise CheckinError(f'专用账号配置只接受 {DEDICATED_ACCOUNT_ENV[key]}。')
				site_name = name
				site = provider_for(name, definitions)
				site_domain = site.domain
				label = f'{site.name} · {key}[{index}]'
				if (
					scheduled
					and name in ('agentrouter', 'agentrouter-org')
					and os.getenv('AGENTROUTER_SCHEDULE_ENABLED', '').lower() == 'false'
				):
					lines.append(f'[跳过] {label}：该站点已暂停定时运行。')
					record(site.name, site.domain, '', 'skipped', '该站点已暂停定时运行。')
					continue
				proxy_url = get_proxy_server(use_proxy=site.use_proxy)
				if site.use_proxy and not proxy_url:
					host = (httpx.URL(site.domain).host or '').rstrip('.')
					message = f'{host} 需要代理，未配置 CHECKIN_PROXY_URL。'
					lines.append(f'[失败] {label}：{message}')
					record(site.name, site.domain, '', 'failed', message)
					failed = True
					continue
				auth = credentials(row)
				display = row.get('name')
				if isinstance(display, str) and display.strip():
					display = display.replace(auth.secret, '***')
					label += ' · ' + ' '.join(''.join(c if c.isprintable() else ' ' for c in display).split())[:64]
					account_name = ' '.join(''.join(c if c.isprintable() else ' ' for c in display).split())[:64]
				identity = (
					site.domain,
					site.signin or site.profile,
					auth.api_user or (auth.method, auth.username or auth.secret),
				)
				if identity in seen:
					lines.append(f'[跳过] {label}：重复账号配置。')
					record(site.name, site.domain, account_name, 'skipped', '重复账号配置。')
					continue
				seen.add(identity)
				client_kwargs: dict[str, Any] = {
					'base_url': site.domain,
					'headers': {
						'Accept': 'application/json',
						'Accept-Language': BROWSER_ACCEPT_LANGUAGE,
						'Origin': str(httpx.URL(site.domain).copy_with(path='/')).rstrip('/'),
						'User-Agent': BROWSER_USER_AGENT,
					},
					'timeout': httpx.Timeout(20.0, connect=8.0),
					'follow_redirects': False,
					'trust_env': False,
				}
				if transport is not None:
					client_kwargs['transport'] = transport
				elif proxy_url:
					client_kwargs['proxy'] = proxy_url
				with httpx.Client(**client_kwargs) as client:
					message = check_account(client, site, auth)
				lines.append(f'[完成] {label}：{message}')
				record(site.name, site.domain, account_name, 'success', message)
			except CheckinSkipped as error:
				lines.append(f'[跳过] {label}：{error}')
				record(site_name, site_domain, account_name, 'skipped', str(error))
			except (CheckinError, agentrouter.AgentRouterError) as error:
				failed = True
				lines.append(f'[失败] {label}：{error}')
				record(site_name, site_domain, account_name, 'failed', str(error))
			except (httpx.HTTPError, httpx.InvalidURL, UnicodeError):
				failed = True
				message = '网络或请求格式异常，请核对站点记录。'
				lines.append(f'[失败] {label}：{message}')
				record(site_name, site_domain, account_name, 'failed', message)
	return lines, failed


def main(argv=None):
	parser = argparse.ArgumentParser(description='AgentRouter、New API 和 One API 多平台签到')
	parser.add_argument('--scheduled', action='store_true', help='应用定时任务开关')
	parser.add_argument('--no-notify', action='store_true', help='关闭通知')
	args = parser.parse_args(argv)
	load_dotenv()
	details: list[dict[str, Any]] = []
	lines, failed = run_accounts(scheduled=args.scheduled, details_out=details)
	run_url = run_url_from_env()
	if not lines:
		message = (
			'未配置账号，请设置 XINGCHI_ACCOUNTS、ANYROUTER_ACCOUNTS、AGENTROUTER_ACCOUNTS、AGENTROUTER_ORG_ACCOUNTS、'
			'ANYROUTER_TOP_ACCOUNTS、ARCABOX_ACCOUNTS 或 OMNIAI_ACCOUNTS。'
		)
		print(message)
		details.append(
			{
				'provider': 'config',
				'domain': '',
				'account': '',
				'status': 'skipped' if args.scheduled else 'failed',
				'message': message,
			}
		)
		report_paths = write_checkin_report('多平台签到', details, run_url=run_url)
		print(f'明细报告已导出：{report_paths["markdown"]}（JSON: {report_paths["json"]}）')
		return int(not args.scheduled)
	timestamp = datetime.now(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M:%S')
	output_lines = [f'多平台签到 · {timestamp}', *lines]
	if run_url:
		output_lines.append(f'运行详情：{run_url}')
	report_paths = write_checkin_report('多平台签到', details, run_url=run_url)
	export_hint = failure_export_hint(details, report_paths=report_paths, default_prefix='checkin-logs-multi')
	if export_hint:
		output_lines.append(export_hint)
	output_lines.append(f'明细报告：{report_paths["markdown"]}（JSON: {report_paths["json"]}）')
	message = '\n'.join(output_lines)
	print(message)
	if not args.no_notify:
		try:
			from utils.notify import notify

			notify.push_message('多平台签到', message, msg_type='text')
		except Exception:
			print('通知未送达，请检查通知配置。')
	return int(failed)


if __name__ == '__main__':
	raise SystemExit(main())
