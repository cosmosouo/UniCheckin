"""Daily balance check-in through Sub2API user endpoints."""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Literal

import httpx

SUB2API_LOGIN_PATH = '/api/v1/auth/login'
SUB2API_CHECKIN_PATH = '/api/v1/user/checkin'
SUB2API_STATUS_PATH = '/api/v1/user/checkin?timezone=Asia%2FShanghai'
SUB2API_CALENDAR_CHECKIN_PATH = '/api/checkin'
SUB2API_CALENDAR_STATUS_PATH = '/api/checkin/status'
SUB2API_PROFILE_PATH = '/api/v1/auth/me'
SUB2API_UI_HEADER = 'X-User-UI-Request'


class Sub2ApiError(Exception):
	def __init__(self, message: str, *, status: int | None = None, uncertain: bool = False):
		super().__init__(message)
		self.status = status
		self.uncertain = uncertain


@dataclass(frozen=True)
class CheckinResult:
	state: Literal['awarded', 'already_checked', 'confirmed', 'skipped', 'failed']
	message: str

	@property
	def success(self) -> bool:
		return self.state != 'failed'


def _origin(domain: str) -> str:
	return str(httpx.URL(domain).copy_with(path='/', query=None, fragment=None)).rstrip('/')


def _message(payload: dict) -> str:
	for key in ('message', 'reason'):
		value = payload.get(key)
		if isinstance(value, str) and value.strip():
			return value.strip()
	return ''


def _uncertain(method: str, status: int) -> bool:
	return method == 'POST' and status not in (400, 401, 403, 404, 429)


def _call_api(
	client: httpx.Client,
	method: str,
	url: str,
	*,
	headers: dict[str, str],
	body: dict | None = None,
) -> tuple[int, dict]:
	try:
		response = client.request(method, url, headers=headers, json=body)
	except httpx.RequestError as error:
		raise Sub2ApiError(f'网络请求失败或超时 ({type(error).__name__})', uncertain=method == 'POST') from None
	status = response.status_code
	mime = response.headers.get('Content-Type', '').partition(';')[0].strip().lower()
	if status == 429:
		raise Sub2ApiError('HTTP 429: 请求过于频繁，请稍后重试', status=status)
	if 300 <= status < 400:
		raise Sub2ApiError(
			f'HTTP {status}: 接口返回重定向，请检查站点入口', status=status, uncertain=_uncertain(method, status)
		)
	if mime in ('text/html', 'application/xhtml+xml') or response.headers.get('cf-mitigated') == 'challenge':
		raise Sub2ApiError(
			f'HTTP {status}: 接口返回 HTML 或 Cloudflare 验证页，请稍后重试或改用代理',
			status=status,
			uncertain=_uncertain(method, status),
		)
	try:
		payload = response.json()
	except ValueError:
		raise Sub2ApiError(
			f'HTTP {status}: 接口未返回有效 JSON', status=status, uncertain=_uncertain(method, status)
		) from None
	if not isinstance(payload, dict):
		raise Sub2ApiError('接口返回格式异常', status=status, uncertain=_uncertain(method, status))
	return status, payload


def _api_data(status: int, payload: dict) -> tuple[bool, object]:
	if not 200 <= status < 300:
		return False, None
	code = payload.get('code')
	if code is not None and (type(code) is not int or code != 0):
		return False, None
	return True, payload.get('data', payload)


def _is_disabled_message(message: str) -> bool:
	lower = message.casefold()
	return any(term in lower for term in ('not enabled', 'check-in is paused', '未开启', '未启用', '已暂停'))


def login_sub2api(client: httpx.Client, domain: str, email: str, password: str) -> str:
	origin = _origin(domain)
	headers = {
		'Accept': 'application/json',
		'Content-Type': 'application/json',
		'Origin': origin,
		'Referer': f'{origin}/login',
	}
	status, payload = _call_api(
		client,
		'POST',
		domain + SUB2API_LOGIN_PATH,
		headers=headers,
		body={'email': email, 'password': password},
	)
	ok, data = _api_data(status, payload)
	if not ok:
		detail = _message(payload)
		if status == 401:
			raise Sub2ApiError(
				'登录失败：邮箱或密码错误，或该账号未设置密码（仅使用 GitHub OAuth 注册时请先在站点设置密码）。',
				status=status,
			)
		if status == 403:
			raise Sub2ApiError(f'登录失败：站点拒绝访问{("：" + detail) if detail else ""}。', status=status)
		raise Sub2ApiError(f'登录失败：{detail or f"HTTP {status}"}', status=status)
	if not isinstance(data, dict):
		raise Sub2ApiError('登录接口返回格式异常。')
	if data.get('requires_2fa') is True:
		raise Sub2ApiError('登录失败：账号启用了两步验证（2FA），暂不支持自动登录。')
	token = data.get('access_token')
	if not isinstance(token, str) or not token.strip():
		raise Sub2ApiError('登录接口未返回有效的访问令牌。')
	return token.strip()


def _read_status(client: httpx.Client, domain: str, token: str) -> dict:
	origin = _origin(domain)
	headers = {
		'Accept': 'application/json',
		'Authorization': f'Bearer {token}',
		SUB2API_UI_HEADER: '1',
		'Referer': f'{origin}/checkin',
	}
	status, payload = _call_api(client, 'GET', domain + SUB2API_STATUS_PATH, headers=headers)
	ok, data = _api_data(status, payload)
	if not ok:
		detail = _message(payload)
		if status == 401:
			raise Sub2ApiError('登录凭据无效或已过期，未发送签到请求。', status=status)
		if status == 403:
			raise Sub2ApiError(f'站点拒绝访问{("：" + detail) if detail else ""}，未发送签到请求。', status=status)
		raise Sub2ApiError(f'查询签到状态失败：{detail or f"HTTP {status}"}', status=status)
	if not isinstance(data, dict) or type(data.get('enabled')) is not bool:
		raise Sub2ApiError('签到状态格式异常，未发送签到请求。')
	if data['enabled'] and type(data.get('checked_in')) is not bool:
		raise Sub2ApiError('签到状态缺少今日签到标记，未发送签到请求。')
	if data['enabled'] and not data['checked_in'] and type(data.get('eligible')) is not bool:
		raise Sub2ApiError('签到状态缺少资格标记，未发送签到请求。')
	return data


def _format_reward(value: object) -> str:
	if isinstance(value, bool) or not isinstance(value, (int, float, str)):
		return ''
	try:
		reward = Decimal(str(value))
	except InvalidOperation:
		return ''
	if not reward.is_finite() or reward < 0:
		return ''
	text = format(reward, 'f')
	if '.' in text:
		text = text.rstrip('0')
		if text.endswith('.'):
			text += '00'
		elif len(text.split('.', 1)[1]) == 1:
			text += '0'
	else:
		text += '.00'
	return text


def read_sub2api_balance(client: httpx.Client, domain: str, token: str) -> str | None:
	"""Read the wallet balance without blocking check-in."""
	origin = _origin(domain)
	headers = {
		'Accept': 'application/json',
		'Authorization': f'Bearer {token}',
		SUB2API_UI_HEADER: '1',
		'Referer': f'{origin}/dashboard',
	}
	try:
		status, payload = _call_api(client, 'GET', domain + SUB2API_PROFILE_PATH, headers=headers)
	except Sub2ApiError:
		return None
	ok, data = _api_data(status, payload)
	if not ok or not isinstance(data, dict):
		return None
	balance = _format_reward(data.get('balance'))
	return balance or None


def _format_number(value: object) -> str:
	if isinstance(value, bool) or not isinstance(value, (int, float, str)):
		return ''
	try:
		number = Decimal(str(value))
	except InvalidOperation:
		return ''
	if not number.is_finite():
		return ''
	text = format(number, 'f')
	if '.' in text:
		text = text.rstrip('0').rstrip('.')
	return text


def _reward_for_date(status: dict) -> str:
	date = status.get('date')
	entries = status.get('entries')
	if not isinstance(date, str) or not isinstance(entries, list):
		return ''
	for entry in entries:
		if isinstance(entry, dict) and entry.get('date') == date:
			reward = _format_reward(entry.get('amount'))
			if reward:
				return reward
	return ''


def _calendar_reward(status: dict) -> str:
	period_key = status.get('period_key')
	history = status.get('history')
	if isinstance(period_key, str) and isinstance(history, list):
		for entry in history:
			if isinstance(entry, dict) and entry.get('date') == period_key:
				reward = _format_reward(entry.get('amount'))
				if reward:
					return reward
	return _format_reward(status.get('amount'))


def _eligibility_message(status: dict) -> str:
	recharge_text = _format_number(status.get('recharge_required'))
	invited_text = _format_number(status.get('invited'))
	invitation_enabled = status.get('invitation_enabled') is not False
	requirements = []
	if invitation_enabled:
		requirements.append('成功邀请 5 人')
	if recharge_text and Decimal(recharge_text) > 0:
		requirements.append(f'累计充值/兑换满 {recharge_text}')
	if not requirements:
		return '未满足签到资格，请到站点签到页面查看开启条件。'
	detail = f'（当前已邀请 {invited_text} 人）' if invitation_enabled and invited_text else ''
	return '未满足签到资格：需' + '，或'.join(requirements) + f'{detail}。'


def _post_checkin(client: httpx.Client, domain: str, token: str) -> tuple[dict | None, str]:
	origin = _origin(domain)
	headers = {
		'Accept': 'application/json',
		'Content-Type': 'application/json',
		'Authorization': f'Bearer {token}',
		SUB2API_UI_HEADER: '1',
		'Origin': origin,
		'Referer': f'{origin}/checkin',
	}
	try:
		status, payload = _call_api(client, 'POST', domain + SUB2API_CHECKIN_PATH, headers=headers, body={})
	except Sub2ApiError as error:
		if error.uncertain:
			return None, str(error)
		raise
	ok, data = _api_data(status, payload)
	if not ok:
		detail = _message(payload)
		if status == 401:
			raise Sub2ApiError('登录凭据无效或已过期，未确认签到结果。', status=status)
		if status == 403:
			raise Sub2ApiError(f'站点拒绝签到请求{("：" + detail) if detail else ""}。', status=status)
		return None, f'签到接口返回失败：{detail or f"HTTP {status}"}'
	if not isinstance(data, dict) or type(data.get('enabled')) is not bool:
		return None, '签到接口返回格式异常'
	return data, ''


def _reconcile(client: httpx.Client, domain: str, token: str, reason: str) -> CheckinResult:
	reason = reason.rstrip('。') or '签到提交未确认'
	try:
		status = _read_status(client, domain, token)
	except Sub2ApiError as error:
		read_error = str(error).rstrip('。')
		return CheckinResult('failed', f'{reason}；复查失败，签到结果未知，请到网页核对。{read_error}。')
	if status['enabled'] is False:
		return CheckinResult('skipped', '站点未开启余额签到功能。')
	if status['checked_in'] is True:
		reward = _reward_for_date(status)
		if reward:
			return CheckinResult('confirmed', f'签到已确认，今日奖励 ${reward}。')
		return CheckinResult('confirmed', '签到已确认，今日已签到。')
	if status.get('eligible') is not True:
		return CheckinResult('skipped', _eligibility_message(status))
	return CheckinResult('failed', f'{reason}；复查显示今日尚未签到。')


def execute_sub2api_checkin(client: httpx.Client, domain: str, token: str) -> CheckinResult:
	try:
		status = _read_status(client, domain, token)
	except Sub2ApiError as error:
		if _is_disabled_message(str(error)):
			return CheckinResult('skipped', '站点未开启余额签到功能。')
		raise
	if status['enabled'] is False:
		return CheckinResult('skipped', '站点未开启余额签到功能。')
	if status['checked_in'] is True:
		reward = _reward_for_date(status)
		if reward:
			return CheckinResult('already_checked', f'今日已签到，今日奖励 ${reward}。')
		return CheckinResult('already_checked', '今日已签到。')
	if status.get('eligible') is not True:
		return CheckinResult('skipped', _eligibility_message(status))
	updated, reason = _post_checkin(client, domain, token)
	if updated is not None:
		if updated['enabled'] is False:
			return CheckinResult('skipped', '站点未开启余额签到功能。')
		if updated.get('checked_in') is True:
			reward = _reward_for_date(updated)
			if reward:
				return CheckinResult('awarded', f'签到成功，获得 ${reward} 余额。')
			return CheckinResult('confirmed', '签到成功，已确认今日签到。')
		reason = '签到提交未确认今日签到'
	return _reconcile(client, domain, token, reason or '签到提交未确认')


def _read_calendar_status(client: httpx.Client, domain: str, token: str) -> dict:
	origin = _origin(domain)
	headers = {
		'Accept': 'application/json',
		'Authorization': f'Bearer {token}',
		'Referer': f'{origin}/checkin/',
	}
	status, payload = _call_api(client, 'GET', domain + SUB2API_CALENDAR_STATUS_PATH, headers=headers)
	ok, data = _api_data(status, payload)
	if not ok:
		detail = _message(payload)
		if status == 401:
			raise Sub2ApiError('登录凭据无效或已过期，未发送签到请求。', status=status)
		if status == 403:
			raise Sub2ApiError(f'站点拒绝访问{("：" + detail) if detail else ""}，未发送签到请求。', status=status)
		raise Sub2ApiError(f'查询签到状态失败：{detail or f"HTTP {status}"}', status=status)
	if not isinstance(data, dict) or type(data.get('enabled')) is not bool:
		raise Sub2ApiError('签到状态格式异常，未发送签到请求。')
	if data['enabled'] and type(data.get('checked_in')) is not bool:
		raise Sub2ApiError('签到状态缺少今日签到标记，未发送签到请求。')
	return data


def _post_calendar_checkin(client: httpx.Client, domain: str, token: str) -> tuple[dict | None, str]:
	origin = _origin(domain)
	headers = {
		'Accept': 'application/json',
		'Authorization': f'Bearer {token}',
		'Origin': origin,
		'Referer': f'{origin}/checkin/',
	}
	try:
		status, payload = _call_api(client, 'POST', domain + SUB2API_CALENDAR_CHECKIN_PATH, headers=headers)
	except Sub2ApiError as error:
		if error.uncertain:
			return None, str(error)
		raise
	ok, data = _api_data(status, payload)
	if not ok:
		detail = _message(payload)
		if status == 401:
			raise Sub2ApiError('登录凭据无效或已过期，未确认签到结果。', status=status)
		if status == 403:
			if _is_disabled_message(detail):
				return {'enabled': False}, ''
			raise Sub2ApiError(f'站点拒绝签到请求{("：" + detail) if detail else ""}。', status=status)
		return None, f'签到接口返回失败：{detail or f"HTTP {status}"}'
	if not isinstance(data, dict):
		return None, '签到接口返回格式异常'
	return data, ''


def _reconcile_calendar(client: httpx.Client, domain: str, token: str, reason: str) -> CheckinResult:
	reason = reason.rstrip('。') or '签到提交未确认'
	try:
		status = _read_calendar_status(client, domain, token)
	except Sub2ApiError as error:
		if _is_disabled_message(str(error)):
			return CheckinResult('skipped', '站点未开启每日签到功能。')
		read_error = str(error).rstrip('。')
		return CheckinResult('failed', f'{reason}；复查失败，签到结果未知，请到网页核对。{read_error}。')
	if status['enabled'] is False:
		return CheckinResult('skipped', '站点未开启每日签到功能。')
	if status['checked_in'] is True:
		reward = _calendar_reward(status)
		if reward:
			return CheckinResult('confirmed', f'签到已确认，今日奖励 ${reward}。')
		return CheckinResult('confirmed', '签到已确认，今日已签到。')
	if status.get('can_checkin') is False:
		return CheckinResult('skipped', '当前暂不满足签到条件，请到站点签到页面查看。')
	return CheckinResult('failed', f'{reason}；复查显示今日尚未签到。')


def execute_sub2api_calendar_checkin(client: httpx.Client, domain: str, token: str) -> CheckinResult:
	try:
		status = _read_calendar_status(client, domain, token)
	except Sub2ApiError as error:
		if _is_disabled_message(str(error)):
			return CheckinResult('skipped', '站点未开启每日签到功能。')
		raise
	if status['enabled'] is False:
		return CheckinResult('skipped', '站点未开启每日签到功能。')
	if status['checked_in'] is True:
		reward = _calendar_reward(status)
		if reward:
			return CheckinResult('already_checked', f'今日已签到，今日奖励 ${reward}。')
		return CheckinResult('already_checked', '今日已签到。')
	if status.get('can_checkin') is False:
		return CheckinResult('skipped', '当前暂不满足签到条件，请到站点签到页面查看。')
	updated, reason = _post_calendar_checkin(client, domain, token)
	if updated is not None:
		if updated.get('enabled') is False:
			return CheckinResult('skipped', '站点未开启每日签到功能。')
		reward = _format_reward(updated.get('amount'))
		if reward:
			return CheckinResult('awarded', f'签到成功，获得 ${reward} 余额。')
		reason = '签到提交响应缺少奖励金额'
	return _reconcile_calendar(client, domain, token, reason or '签到提交未确认')
