"""Xingchi panel authentication, encrypted sessions, and confirmed daily check-in."""

import argparse
import base64
import hashlib
import json
import math
import os
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

import httpx
from cryptography.fernet import Fernet, InvalidToken
from dotenv import load_dotenv

from utils.report import failure_export_hint, run_url_from_env, write_checkin_report

API_BASE = 'https://api.xingchiapi.com/api/v1'
API_ORIGIN = 'https://api.xingchiapi.com'
STATUS_PATH = '/user/checkin?timezone=Asia%2FShanghai'
PROFILE_PATH = '/auth/me'
ROOT = Path(__file__).resolve().parent


class XingchiError(Exception):
	def __init__(self, message, *, status=None, uncertain=False):
		super().__init__(message)
		self.status = status
		self.uncertain = uncertain


def normalize_token(value):
	if value in (None, ''):
		return ''
	if not isinstance(value, str):
		raise XingchiError('星驰登录令牌必须是字符串。')
	value = value.strip()
	if value.lower().startswith('bearer '):
		value = value[7:].strip()
	if (
		not value
		or len(value) > 16384
		or not value.isascii()
		or any(character.isspace() or ord(character) < 33 or ord(character) == 127 for character in value)
	):
		raise XingchiError('星驰登录令牌格式无效，请重新复制。')
	return value


def token_metadata(access):
	try:
		part = access.split('.')[1]
		payload = json.loads(base64.urlsafe_b64decode(part + '=' * (-len(part) % 4)))
		if not isinstance(payload, dict):
			return {}
		metadata: dict[str, str | float | int] = {'subject': str(payload.get('sub') or payload.get('user_id') or '')}
		expiry = payload.get('exp')
		if isinstance(expiry, (int, float)) and not isinstance(expiry, bool) and math.isfinite(expiry):
			metadata['expires_at'] = expiry
		return metadata
	except (ValueError, IndexError, TypeError, UnicodeError):
		return {}


def parse_accounts(raw):
	try:
		items = json.loads(raw)
	except (ValueError, TypeError):
		raise XingchiError('XINGCHI_ACCOUNTS 不是有效的 JSON 数组。') from None
	if not isinstance(items, list) or not 1 <= len(items) <= 100:
		raise XingchiError('XINGCHI_ACCOUNTS 必须是包含 1–100 个账号的 JSON 数组。')
	accounts = []
	seen_tokens: set[str] = set()
	for index, item in enumerate(items, 1):
		if not isinstance(item, dict):
			raise XingchiError(f'第 {index} 个星驰账号必须是对象。')
		access = normalize_token(item.get('auth_token') or item.get('access_token'))
		refresh = normalize_token(item.get('refresh_token'))
		if not access and not refresh:
			raise XingchiError(f'第 {index} 个星驰账号缺少 auth_token 或 refresh_token。')
		credentials = {value for value in (access, refresh) if value}
		if seen_tokens & credentials:
			raise XingchiError('星驰配置含重复凭据，请删除重复账号。')
		seen_tokens.update(credentials)
		name = item.get('name') or f'星驰账号{index}'
		if not isinstance(name, str):
			raise XingchiError(f'第 {index} 个星驰账号备注必须是字符串。')
		seed = hashlib.sha256((access + '\n' + refresh).encode()).hexdigest()
		accounts.append({'name': name, 'access': access, 'refresh': refresh, 'seed': seed})
	for account in accounts:
		name = account['name']
		for credential in sorted(seen_tokens, key=len, reverse=True):
			name = name.replace(credential, '[REDACTED]')
		account['name'] = ''.join(character for character in name if character.isprintable())[:100] or '星驰账号'
	return accounts


class StateStore:
	def __init__(self, path, key):
		self.path = Path(path)
		try:
			self.cipher = Fernet(key.encode('ascii') if isinstance(key, str) else key)
		except (ValueError, TypeError, UnicodeError):
			raise XingchiError('XINGCHI_STATE_KEY 无效，请使用 Fernet 密钥。') from None
		self.records = {}
		if self.path.exists():
			try:
				if self.path.stat().st_size > 1024 * 1024:
					raise ValueError
				payload = json.loads(self.cipher.decrypt(self.path.read_bytes()))
				if payload.get('version') != 1 or not isinstance(payload.get('accounts'), dict):
					raise ValueError
				self.records = payload['accounts']
			except (OSError, ValueError, InvalidToken, TypeError, AttributeError):
				raise XingchiError(
					'星驰会话缓存无法读取或解密；请核对密钥，或重新登录更新账号并重置会话缓存。'
				) from None

	def get(self, seed):
		return self.records.get(seed)

	def put(self, seed, state):
		self.records[seed] = dict(state)
		try:
			self.path.parent.mkdir(parents=True, exist_ok=True)
			temporary = self.path.with_suffix('.tmp')
			ciphertext = self.cipher.encrypt(json.dumps({'version': 1, 'accounts': self.records}).encode())
			with temporary.open('wb') as output:
				output.write(ciphertext)
				output.flush()
				os.fsync(output.fileno())
			temporary.chmod(0o600)
			os.replace(temporary, self.path)
		except OSError:
			raise XingchiError('无法保存星驰加密会话，已停止，请检查文件权限。') from None


def state_store():
	key: str | bytes = os.environ.get('XINGCHI_STATE_KEY', '').strip()
	if not key:
		if os.environ.get('GITHUB_ACTIONS'):
			raise XingchiError('请配置 XINGCHI_STATE_KEY 仓库密钥，以保存续期后的登录凭据。')
		key_file = ROOT / '.runtime' / 'xingchi-state.key'
		try:
			key_file.parent.mkdir(parents=True, exist_ok=True)
			if not key_file.exists():
				with key_file.open('xb') as output:
					output.write(Fernet.generate_key())
				key_file.chmod(0o600)
			key = key_file.read_bytes().strip()
		except OSError:
			raise XingchiError('无法读取或创建星驰本地会话加密密钥。') from None
	return StateStore(ROOT / '.state' / 'xingchi.enc', key)


class XingchiClient:
	def __init__(self, account, store, http, *, now=time.time):
		self.account = account
		self.store = store
		self.http = http
		self.now = now
		self.refreshed = False
		saved = store.get(account['seed'])
		if saved is not None:
			if not isinstance(saved, dict) or saved.get('refresh_pending') or saved.get('invalid'):
				raise XingchiError('星驰上次续期未确认或会话已失效，请重新登录并更新 XINGCHI_ACCOUNTS。')
			self.state = dict(saved)
			self.state['access'] = normalize_token(saved.get('access'))
			self.state['refresh'] = normalize_token(saved.get('refresh'))
		else:
			self.state = {
				'access': account['access'],
				'refresh': account['refresh'],
				**token_metadata(account['access']),
			}

	def request(self, method, endpoint, *, authenticated=True, body=None):
		headers = {'Accept': 'application/json', 'Accept-Language': 'zh', 'X-User-UI-Request': '1'}
		if authenticated and self.state.get('access'):
			headers['Authorization'] = 'Bearer ' + self.state['access']
		arguments = {'headers': headers, 'follow_redirects': False}
		if body is not None:
			arguments['json'] = body
		try:
			self.http.cookies.clear()
			response = self.http.request(method, API_BASE + endpoint, **arguments)
		except httpx.HTTPError:
			raise XingchiError('星驰网络请求失败或超时，请稍后核对。', uncertain=method == 'POST') from None
		finally:
			self.http.cookies.clear()
		try:
			payload = response.json()
		except ValueError:
			payload = None
		status = response.status_code
		if (
			not 200 <= status < 300
			or not isinstance(payload, dict)
			or type(payload.get('code')) is not int
			or payload['code'] != 0
		):
			messages = {
				401: '星驰登录认证失效，请重新登录并更新凭据。',
				403: '星驰拒绝访问，请先在网页完成验证。',
				429: '星驰请求过于频繁，请稍后重试。',
			}
			message = messages.get(status, '星驰接口返回失败或格式异常，未确认签到结果。')
			raise XingchiError(
				message, status=status, uncertain=method == 'POST' and status not in (400, 401, 403, 429)
			)
		return payload.get('data')

	def refresh(self):
		if self.refreshed or not self.state.get('refresh'):
			raise XingchiError('星驰访问令牌已失效，缺少可用的刷新令牌，请更新账号配置。')
		self.refreshed = True
		previous_state = dict(self.state)
		self.store.put(self.account['seed'], {**previous_state, 'refresh_pending': True})
		try:
			data = self.request(
				'POST', '/auth/refresh', authenticated=False, body={'refresh_token': self.state['refresh']}
			)
		except XingchiError as error:
			if error.status == 429:
				self.store.put(self.account['seed'], previous_state)
			raise XingchiError('星驰令牌续期未完成；如再次运行仍失败，请重新登录并更新 XINGCHI_ACCOUNTS。') from None
		access = normalize_token(data.get('access_token')) if isinstance(data, dict) else ''
		refresh = normalize_token(data.get('refresh_token')) if isinstance(data, dict) else ''
		metadata = token_metadata(access)
		if (
			not access
			or not refresh
			or (self.state.get('subject') and metadata.get('subject') and self.state['subject'] != metadata['subject'])
		):
			raise XingchiError('星驰续期响应不完整或账号不匹配，请重新登录并更新凭据。')
		new_state = {'access': access, 'refresh': refresh, **metadata}
		lifetime = data.get('expires_in')
		if type(lifetime) in (int, float) and math.isfinite(lifetime) and lifetime > 0:
			new_state['expires_at'] = self.now() + lifetime
		self.store.put(self.account['seed'], new_state)
		self.state = new_state

	def authorized_request(self, method, endpoint):
		try:
			return self.request(method, endpoint)
		except XingchiError as error:
			if error.status != 401 or self.refreshed or not self.state.get('refresh'):
				raise
			self.refresh()
			return self.request(method, endpoint)

	def status(self):
		status = self.authorized_request('GET', STATUS_PATH)
		if not isinstance(status, dict) or type(status.get('enabled')) is not bool:
			raise XingchiError('星驰签到状态格式异常，未发送领取请求。')
		if status['enabled'] and type(status.get('claimed_today')) is not bool:
			raise XingchiError('星驰今日领取状态不明确，未确认签到结果。')
		return status

	def balance(self):
		try:
			profile = self.authorized_request('GET', PROFILE_PATH)
		except XingchiError:
			return ''
		value = profile.get('balance') if isinstance(profile, dict) else None
		if isinstance(value, bool) or not isinstance(value, (int, float, str)):
			return ''
		try:
			balance = Decimal(str(value))
		except InvalidOperation:
			return ''
		if not balance.is_finite() or balance < 0:
			return ''
		return f'${balance:.2f}'

	def attach_balance(self, result):
		if result['status'] not in ('success', 'query'):
			return result
		balance = self.balance()
		if not balance:
			return result
		message = result['message'].rstrip().rstrip('。.!！?？')
		result['message'] = f'{message}，当前余额 {balance}。'
		return result

	def checkin(self, *, query_only=False):
		expiry = self.state.get('expires_at', 0)
		if not self.state.get('access') or (expiry and expiry <= self.now() + 120):
			if self.state.get('refresh'):
				self.refresh()
			elif not self.state.get('access') or expiry <= self.now():
				raise XingchiError('星驰访问令牌已过期，请更新 auth_token 或补充 refresh_token。')
		status = self.status()
		result = {'name': self.account['name'], 'status': 'success', 'message': '今日已签到（服务端确认）'}
		if not status['enabled']:
			result.update(status='skipped', message='星驰当前未开启每日签到活动。')
		elif not status['claimed_today']:
			if query_only:
				result.update(status='query', message='今日尚未签到（仅查询，未提交领取）。')
				return self.attach_balance(result)
			claimed = None
			claim_error = None
			try:
				claimed = self.authorized_request('POST', '/user/checkin')
			except XingchiError as error:
				if not error.uncertain:
					raise
				claim_error = error
			try:
				status = self.status()
			except XingchiError:
				raise XingchiError('领取后无法回读星驰状态，未确认签到；请先到网页核对，不自动重复领取。') from None
			if not status['enabled'] or status.get('claimed_today') is not True:
				raise XingchiError('星驰尚未确认今日已领取，请先到网页核对，不自动重复领取。')
			result['message'] = '签到完成，回读已确认今日领取。' if claim_error else '签到成功，回读已确认今日领取。'
			amount = claimed.get('amount') if isinstance(claimed, dict) else None
			try:
				reward = Decimal(str(amount)) if not isinstance(amount, bool) else Decimal('NaN')
				if reward.is_finite() and 0 <= reward < Decimal('1e12'):
					result['message'] += f' 奖励 ${reward:.2f}。'
			except InvalidOperation:
				pass
		if result['status'] == 'success' and not self.state.get('refresh'):
			result['message'] += ' 未配置刷新令牌，访问令牌过期后需手动更新。'
		return self.attach_balance(result)


def format_xingchi_lines(results, *, prefix=''):
	status_labels = {'success': '完成', 'skipped': '跳过', 'failed': '失败', 'query': '查询'}
	lines = []
	for index, result in enumerate(results, 1):
		status_text = status_labels.get(result['status'], result['status'])
		if prefix:
			label = (
				f'{prefix} · {result["name"]}'
				if result['name'] == '星驰配置'
				else f'{prefix}[{index}] · {result["name"]}'
			)
		else:
			label = result['name']
		lines.append(f'[{status_text}] {label}：{result["message"]}')
	return lines


def run_accounts(accounts, store, *, query_only=False, http_factory=None):
	results = []
	for account in accounts:
		try:
			factory = http_factory or (lambda: httpx.Client(timeout=httpx.Timeout(30, connect=10), trust_env=False))
			with factory() as http:
				result = XingchiClient(account, store, http).checkin(query_only=query_only)
		except XingchiError as error:
			result = {'name': account['name'], 'status': 'failed', 'message': str(error)}
		except Exception:
			result = {
				'name': account['name'],
				'status': 'failed',
				'message': '星驰执行异常，未确认签到，请检查配置和站点状态。',
			}
		results.append(result)
	return results


def run_configured_accounts(*, query_only=False, http_factory=None):
	raw = os.environ.get('XINGCHI_ACCOUNTS', '').strip()
	if not raw:
		return []
	try:
		accounts = parse_accounts(raw)
		return run_accounts(accounts, state_store(), query_only=query_only, http_factory=http_factory)
	except XingchiError as error:
		return [{'name': '星驰配置', 'status': 'failed', 'message': str(error)}]
	except Exception:
		return [{'name': '星驰配置', 'status': 'failed', 'message': '星驰执行异常，未确认签到，请检查配置和站点状态。'}]


def main(argv=None):
	parser = argparse.ArgumentParser(description='星驰专用签到，使用网页面板登录令牌。')
	parser.add_argument('--query', action='store_true', help='仅查询，不提交签到；必要时仍会续期登录。')
	parser.add_argument('--no-notify', action='store_true', help='不发送通知。')
	arguments = parser.parse_args(argv)
	load_dotenv()
	try:
		accounts = parse_accounts(os.environ.get('XINGCHI_ACCOUNTS', ''))
		results = run_accounts(accounts, state_store(), query_only=arguments.query)
	except XingchiError as error:
		results = [{'name': '星驰配置', 'status': 'failed', 'message': str(error)}]
	lines = [f'星驰签到 · {datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")}']
	lines.extend(f'[{result["status"]}] {result["name"]}: {result["message"]}' for result in results)
	run_url = run_url_from_env()
	if run_url:
		lines.append(f'运行详情：{run_url}')
	details = [
		{
			'provider': 'xingchi',
			'domain': API_ORIGIN,
			'account': result['name'],
			'status': result['status'],
			'message': result['message'],
		}
		for result in results
	]
	report_paths = write_checkin_report('星驰 API 签到', details, run_url=run_url)
	export_hint = failure_export_hint(details, report_paths=report_paths, default_prefix='checkin-logs-xingchi')
	if export_hint:
		lines.append(export_hint)
	lines.append(f'明细报告：{report_paths["markdown"]}（JSON: {report_paths["json"]}）')
	message = '\n'.join(lines)
	print(message)
	if not arguments.no_notify:
		from utils.notify import notify

		notify.push_message('星驰 API 签到', message, msg_type='text')
	return int(any(result['status'] == 'failed' for result in results))


if __name__ == '__main__':
	raise SystemExit(main())
