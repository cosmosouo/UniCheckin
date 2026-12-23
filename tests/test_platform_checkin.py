import json

import httpx
import pytest

import platform_checkin as app


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
	for name in (
		'XINGCHI_ACCOUNTS',
		'XINGCHI_STATE_KEY',
		'CHECKIN_SCHEDULE_ENABLED',
		'ANYROUTER_ACCOUNTS',
		'AGENTROUTER_ACCOUNTS',
		'AGENTROUTER_ORG_ACCOUNTS',
		'ANYROUTER_TOP_ACCOUNTS',
		'ARCABOX_ACCOUNTS',
		'OMNIAI_ACCOUNTS',
		'PROVIDERS',
		'AGENTROUTER_SCHEDULE_ENABLED',
		'CHECKIN_PROXY_URL',
		'WAF_BYPASS_ENABLED',
		'GITHUB_REPOSITORY',
		'GITHUB_RUN_ID',
		'GITHUB_RUN_ATTEMPT',
		'GITHUB_SERVER_URL',
		'CHECKIN_LOG_DIR',
		'CHECKIN_ARTIFACT_NAME',
		'TELEGRAM_BOT_TOKEN',
		'TELEGRAM_CHAT_ID',
	):
		monkeypatch.delenv(name, raising=False)
	monkeypatch.setenv('CHECKIN_LOG_DIR', str(tmp_path / 'checkin_logs'))
	monkeypatch.setattr(app, 'load_dotenv', lambda: None)


def config(monkeypatch, accounts, providers=None):
	monkeypatch.setenv('ANYROUTER_ACCOUNTS', json.dumps(accounts))
	if providers is not None:
		monkeypatch.setenv('PROVIDERS', json.dumps(providers))


def ok(data):
	return httpx.Response(200, json={'success': True, 'data': data})


def sub2api_ok(data):
	return httpx.Response(200, json={'code': 0, 'message': 'success', 'data': data})


def status(done):
	return ok({'enabled': True, 'stats': {'checked_in_today': done}})


def test_multiple_accounts_use_separate_clients_and_domains(monkeypatch):
	config(
		monkeypatch,
		[
			{'token': 'first-pat'},
			{'cookies': 'session=second; unused=discard', 'api_user': 22},
			{'provider': 'custom', 'token': 'third'},
		],
		{'custom': {'domain': 'https://panel.example/dashboard', 'kind': 'oneapi', 'sign_in_path': '/daily'}},
	)
	calls = []

	def handle(request):
		calls.append((request.url.host, request.method, request.url.path))
		if request.url.path == '/api/status':
			return ok({'quota_per_unit': 1})
		if request.url.host == 'panel.example':
			assert request.headers['authorization'] == 'third' and 'cookie' not in request.headers
			return httpx.Response(200, json={'ret': 1})
		if request.url.path == '/api/user/self':
			if 'authorization' in request.headers:
				assert request.headers['authorization'] == 'Bearer first-pat'
				return ok({'quota': 42})
			return ok({'quota': 7})
		if 'authorization' in request.headers:
			assert request.headers['authorization'] == 'Bearer first-pat' and 'cookie' not in request.headers
			resp = status(False) if request.method == 'GET' else ok({'checkin_date': '2026-12-09', 'quota_awarded': 7})
			if request.method == 'POST':
				resp.headers['Set-Cookie'] = 'from_first=secret; Path=/'
			return resp
		assert request.headers['cookie'] == 'session=second'
		assert request.headers['new-api-user'] == '22'
		return status(True)

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle))
	assert not failed and len(lines) == 3 and '获得 7 额度' in lines[0] and '今日已签到' in lines[1]
	assert calls == [
		('anyrouter.top', 'GET', app.NEW_PATH),
		('anyrouter.top', 'POST', app.NEW_PATH),
		('anyrouter.top', 'GET', '/api/status'),
		('anyrouter.top', 'GET', '/api/user/self'),
		('anyrouter.top', 'GET', app.NEW_PATH),
		('anyrouter.top', 'GET', '/api/user/self'),
		('anyrouter.top', 'GET', '/api/status'),
		('panel.example', 'POST', '/dashboard/daily'),
		('panel.example', 'GET', '/dashboard/api/user/self'),
	]


def test_uncertain_post_only_rechecks_status(monkeypatch):
	config(monkeypatch, [{'token': 'pat'}])
	calls = []

	def handle(request):
		calls.append(request.method)
		if request.method == 'POST':
			raise httpx.ReadTimeout('fixture')
		return status(len(calls) == 3)

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle))
	assert calls == ['GET', 'POST', 'GET', 'GET'] and not failed and '已确认今日签到' in lines[0]


@pytest.mark.parametrize(
	'response',
	[
		httpx.Response(302, headers={'Location': 'https://elsewhere.example/'}),
		httpx.Response(403),
		httpx.Response(429),
		httpx.Response(200, text='<html>verify</html>'),
		ok({'enabled': True, 'stats': {}}),
		httpx.Response(200, json={'success': False, 'message': 'Turnstile required'}),
	],
)
def test_preflight_stops_before_a_write(monkeypatch, response):
	config(monkeypatch, [{'token': 'private-token'}])
	calls = []

	def handle(request):
		calls.append((request.method, request.url.host))
		return response

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle))
	assert failed and calls == [('GET', 'anyrouter.top')] and 'private-token' not in str(lines)


def test_disabled_newapi_site_is_skipped_before_a_write(monkeypatch):
	config(monkeypatch, [{'provider': 'anyrouter', 'token': 'secret-token'}])
	details: list[dict[str, str]] = []
	calls = []

	def handle(request):
		calls.append((request.method, request.url.host))
		return ok({'enabled': False})

	lines, failed = app.run_accounts(
		transport=httpx.MockTransport(handle),
		details_out=details,
	)
	assert not failed
	assert calls == [('GET', 'anyrouter.top')]
	assert len(lines) == 1 and lines[0].startswith('[跳过]')
	assert '站点未启用签到功能' in lines[0]
	assert details[0]['status'] == 'skipped'
	assert 'secret-token' not in str(lines)


def test_disabled_newapi_site_is_skipped_when_reported_by_post(monkeypatch):
	config(monkeypatch, [{'provider': 'anyrouter', 'token': 'secret-token'}])
	details: list[dict[str, str]] = []
	calls = []

	def handle(request):
		calls.append(request.method)
		if request.method == 'GET':
			return status(False)
		return httpx.Response(200, json={'success': False, 'message': 'check-in feature is not enabled'})

	lines, failed = app.run_accounts(
		transport=httpx.MockTransport(handle),
		details_out=details,
	)
	assert not failed
	assert calls == ['GET', 'POST']
	assert len(lines) == 1 and lines[0].startswith('[跳过]')
	assert '站点未启用签到功能' in lines[0]
	assert details[0]['status'] == 'skipped'
	assert 'secret-token' not in str(lines)


@pytest.mark.parametrize(
	('payload', 'success'),
	[
		({'code': 0}, True),
		({'success': True}, True),
		({'code': False}, False),
		({'success': False, 'code': 0}, False),
		({'success': 'false'}, False),
		({'success': False, 'message': '今日已签到'}, True),
		({'success': False, 'message': 'not already checked in'}, False),
	],
)
def test_fork_requires_a_business_result(monkeypatch, payload, success):
	config(
		monkeypatch,
		[{'provider': 'fork', 'token': 't'}],
		{'fork': {'domain': 'https://fork.example', 'kind': 'oneapi'}},
	)

	def handle(request):
		if request.method == 'GET' and request.url.path == '/api/user/self':
			return ok({})
		assert request.method == 'POST' and request.url.path == '/api/user/sign_in'
		return httpx.Response(200, json=payload)

	_, failed = app.run_accounts(transport=httpx.MockTransport(handle))
	assert failed is not success


def test_password_api_login_and_profile_on_custom_origin(monkeypatch):
	config(
		monkeypatch,
		[{'provider': 'panel', 'email': 'a@example.com', 'password': 'pw'}],
		{'panel': {'domain': 'https://panel.example', 'kind': 'profile'}},
	)
	calls = []

	def handle(request):
		assert request.url.host == 'panel.example'
		calls.append(request.url.path)
		if request.method == 'POST':
			assert json.loads(request.content) == {'username': 'a@example.com', 'password': 'pw'}
			return httpx.Response(
				200, json={'success': True, 'data': {'id': 7}}, headers={'Set-Cookie': 'session=logged; Path=/'}
			)
		assert request.headers['New-API-User'] == '7' and 'session=logged' in request.headers['Cookie']
		return ok({'id': 7, 'quota': 90})

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle))
	assert not failed and '奖励以站点记录为准' in lines[0] and calls == ['/api/user/login', '/api/user/self']


def test_legacy_secret_deduplicates_and_keeps_original_origin(monkeypatch):
	row = {'username': 'person', 'password': 'pw'}
	monkeypatch.setenv('AGENTROUTER_ACCOUNTS', json.dumps([row]))
	config(monkeypatch, [dict(row, provider='agentrouter'), {'token': 'other'}])
	calls = []

	def handle(request):
		if request.url.host == 'anyrouter.top':
			return status(True)
		assert request.url.host == 'ps.air-outer.com'
		calls.append(request.url.path)
		if request.url.path == '/api/status':
			return ok({'quota_per_unit': 100})
		if request.url.path == '/api/user/login':
			return httpx.Response(
				200, json={'success': True, 'data': {'id': 4}}, headers={'Set-Cookie': 'session=ok; Path=/'}
			)
		return ok({'id': 4, 'quota': 300})

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle))
	assert not failed and len(lines) == 3 and '重复账号' in lines[1]
	assert calls == ['/api/status', '/api/user/login', '/api/user/logout', '/api/user/login', '/api/user/self']


@pytest.mark.parametrize(
	'override',
	[
		{'domain': 'http://panel.example'},
		{'domain': 'https://u:p@panel.example'},
		{'sign_in_path': '//elsewhere.example/claim'},
		{'api_user_key': 'Authorization'},
	],
)
def test_invalid_site_isolated_from_following_accounts(monkeypatch, override):
	config(
		monkeypatch,
		[{'provider': 'bad', 'token': 'SECRET-ONE'}, {'token': 'SECRET-TWO'}],
		{'bad': {'domain': 'https://panel.example', **override}},
	)

	def handle(request):
		assert request.url.host == 'anyrouter.top' and request.headers['authorization'] == 'Bearer SECRET-TWO'
		return status(True)

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle))
	assert failed and len(lines) == 2 and '[完成]' in lines[1]
	assert 'SECRET' not in str(lines)


@pytest.mark.parametrize(
	('provider', 'other_domain'),
	[('agentrouter', 'https://agentrouter.org'), ('agentrouter-org', 'https://ps.air-outer.com')],
)
def test_existing_credentials_do_not_follow_domain_overrides(monkeypatch, provider, other_domain):
	config(
		monkeypatch,
		[{'provider': provider, 'token': 'hidden'}],
		{provider: {'domain': other_domain}},
	)
	_, failed = app.run_accounts(transport=httpx.MockTransport(lambda req: pytest.fail('unexpected request')))
	assert failed


@pytest.mark.parametrize(
	('provider', 'auth', 'providers'),
	[
		('agentrouter-org', {'token': 'org-secret'}, {}),
		('agentrouter-org', {'session': 'org-secret'}, {}),
		(
			'panel',
			{'username': 'user', 'password': 'org-secret'},
			{'panel': {'domain': 'https://AgentRouter.ORG.:443/panel'}},
		),
	],
)
def test_proxy_required_domain_fails_before_sending_credentials(monkeypatch, provider, auth, providers):
	blocked = {'provider': provider, **auth}
	active = {'provider': 'agentrouter', 'session': 'direct-session', 'api_user': '7'}
	config(monkeypatch, [blocked, active], providers)
	calls = []

	def handle(request):
		calls.append((request.method, str(request.url)))
		assert request.headers['cookie'] == 'session=direct-session' and 'authorization' not in request.headers
		return ok({'id': 7})

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle))
	assert calls == [('GET', 'https://ps.air-outer.com/api/user/self')]
	assert failed and len(lines) == 2 and lines[0].startswith('[失败]') and lines[1].startswith('[完成]')
	assert 'agentrouter.org 需要代理' in lines[0] and 'org-secret' not in str(lines)


def test_direct_agentrouter_does_not_follow_login_redirect(monkeypatch):
	config(monkeypatch, [{'provider': 'agentrouter', 'token': 'direct-token'}])
	calls = []

	def handle(request):
		calls.append(str(request.url))
		assert request.headers['authorization'] == 'Bearer direct-token'
		return httpx.Response(302, headers={'Location': 'https://elsewhere.example/login'})

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle))
	assert failed and 'HTTP 302' in lines[0] and calls == ['https://ps.air-outer.com/api/user/self']


def test_agentrouter_token_profile_reports_balance(monkeypatch):
	config(monkeypatch, [{'provider': 'agentrouter', 'token': 'pat'}])
	calls = []

	def handle(request):
		calls.append((request.url.path, request.headers.get('authorization')))
		if request.url.path == '/api/user/self':
			return ok({'id': 7, 'quota': 1_250_000})
		if request.url.path == '/api/status':
			return ok({'quota_per_unit': 500_000, 'turnstile_check': False})
		return httpx.Response(404)

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle))
	assert not failed and '当前余额 $2.50' in lines[0] and '奖励以站点记录为准' in lines[0]
	assert calls == [
		('/api/user/self', 'Bearer pat'),
		('/api/status', None),
	]


@pytest.mark.parametrize(
	('provider', 'manual_hosts'),
	[
		('agentrouter', ['ps.air-outer.com', 'anyrouter.top', 'anyrouter.top']),
		('agentrouter-org', ['anyrouter.top', 'anyrouter.top']),
	],
)
def test_scheduled_agent_switch_and_manual_run(monkeypatch, provider, manual_hosts):
	config(monkeypatch, [{'provider': provider, 'token': 'a'}, {'token': 'b'}])
	monkeypatch.setenv('AGENTROUTER_SCHEDULE_ENABLED', 'false')
	calls = []

	def handle(request):
		calls.append(request.url.host)
		return ok({'id': 1}) if request.url.path.endswith('/self') else status(True)

	transport = httpx.MockTransport(handle)
	assert not app.run_accounts(scheduled=True, transport=transport)[1] and calls == ['anyrouter.top', 'anyrouter.top']
	calls.clear()
	_, failed = app.run_accounts(transport=transport)
	assert calls == manual_hosts and failed == (provider == 'agentrouter-org')


def test_empty_configuration_and_cli_failure(monkeypatch, capsys):
	assert app.main(['--scheduled', '--no-notify']) == 0
	assert app.main(['--no-notify']) == 1
	monkeypatch.setenv('ANYROUTER_ACCOUNTS', 'sensitive malformed content')
	assert app.main(['--no-notify']) == 1 and 'sensitive' not in capsys.readouterr().out


def test_stock_one_api_missing_route_fails_without_trying_other_paths(monkeypatch):
	config(
		monkeypatch,
		[{'provider': 'stock', 'token': 'private'}],
		{'stock': {'domain': 'https://one.example', 'kind': 'oneapi'}},
	)
	calls = []

	def handle(request):
		calls.append((request.method, request.url.path))
		return httpx.Response(404, text='page not found')

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle))
	assert failed and calls == [('POST', '/api/user/sign_in')] and '未提供' in lines[0]


def test_login_with_second_factor_never_reaches_claim(monkeypatch):
	config(monkeypatch, [{'username': 'name', 'password': 'sensitive'}])
	calls = []

	def handle(request):
		calls.append(request.url.path)
		return ok({'require_2fa': True})

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle))
	assert failed and calls == ['/api/user/login'] and 'sensitive' not in str(lines)


def test_invalid_dedicated_secret_does_not_skip_other_platforms(monkeypatch):
	monkeypatch.setenv('AGENTROUTER_ACCOUNTS', 'invalid-sensitive-value')
	config(monkeypatch, [{'name': 'A', 'token': 'b', 'api_user': None}])
	lines, failed = app.run_accounts(transport=httpx.MockTransport(lambda req: status(True)))
	assert failed and len(lines) == 2 and '[完成]' in lines[1] and 'invalid-sensitive-value' not in str(lines)


@pytest.mark.parametrize(
	'account',
	[
		{'cookies': {'new_api_refresh': 'sid.secret'}},
		{'cookies': 'other=1; new_api_refresh=sid.secret'},
		{'new_api_refresh': 'sid.secret'},
	],
)
def test_new_api_refresh_cookie_exchanges_for_bearer_and_omits_user_header(monkeypatch, account):
	config(monkeypatch, [{**account, 'api_user': '99'}])
	calls = []

	def handle(request):
		calls.append((request.method, request.url.path))
		if request.url.path == '/api/user/auth/refresh':
			assert request.method == 'POST'
			assert request.headers['origin'] == 'https://anyrouter.top'
			assert request.headers['referer'] == 'https://anyrouter.top/'
			assert 'new_api_refresh=sid.secret' in request.headers.get('cookie', '')
			return ok({'access_token': 'jwt_refreshed', 'user': {'id': 99}})
		if request.url.path == '/api/user/self':
			assert request.headers['authorization'] == 'Bearer jwt_refreshed'
			assert 'new-api-user' not in request.headers
			return ok({'quota': 50})
		if request.url.path == '/api/status':
			return ok({'quota_per_unit': 1})
		assert request.url.path == app.NEW_PATH
		assert request.headers['authorization'] == 'Bearer jwt_refreshed'
		assert 'new-api-user' not in request.headers
		assert 'new_api_refresh' not in request.headers.get('cookie', '')
		return status(True)

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle))
	assert not failed and '今日已签到' in lines[0]
	assert calls == [
		('POST', '/api/user/auth/refresh'),
		('GET', app.NEW_PATH),
		('GET', '/api/user/self'),
		('GET', '/api/status'),
	]


@pytest.mark.parametrize(
	'bad_status,payload',
	[(401, {'success': False}), (200, {'success': True, 'data': {}})],
)
def test_new_api_refresh_failure_stops_before_checkin(monkeypatch, bad_status, payload):
	config(monkeypatch, [{'cookies': {'new_api_refresh': 'expired.secret'}}])
	calls = []

	def handle(request):
		calls.append((request.method, request.url.path))
		return httpx.Response(bad_status, json=payload)

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle))
	assert failed and '刷新会话令牌失败' in lines[0]
	assert 'expired.secret' not in str(lines)
	assert calls == [('POST', '/api/user/auth/refresh')]


@pytest.mark.parametrize('cookies', ['new_api_refresh=', 'other_new_api_refresh=value', {'new_api_refresh': ' '}])
def test_blank_or_unrelated_refresh_cookie_is_rejected(monkeypatch, cookies):
	config(monkeypatch, [{'cookies': cookies}])
	lines, failed = app.run_accounts(transport=httpx.MockTransport(lambda req: pytest.fail('unexpected request')))
	assert failed and lines[0].startswith('[失败]')


def test_new_api_refresh_cookie_rejected_on_non_newapi_provider(monkeypatch):
	config(
		monkeypatch,
		[{'provider': 'fork', 'cookies': {'new_api_refresh': 'secret.value'}}],
		{'fork': {'domain': 'https://fork.example', 'kind': 'oneapi'}},
	)
	lines, failed = app.run_accounts(transport=httpx.MockTransport(lambda req: pytest.fail('unexpected request')))
	assert failed and '仅支持 New API' in lines[0] and 'secret.value' not in str(lines)


def test_new_api_pat_omits_redundant_api_user_header(monkeypatch):
	config(monkeypatch, [{'token': 'pat_test', 'api_user': '42'}])

	def handle(request):
		assert request.headers['authorization'] == 'Bearer pat_test'
		assert 'new-api-user' not in request.headers
		return status(True)

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle))
	assert not failed and '今日已签到' in lines[0]


def test_new_api_v1_password_login_uses_access_token_and_nested_user(monkeypatch):
	config(monkeypatch, [{'email': 'alice@example.com', 'password': 'pw', 'api_user': '99'}])
	calls = []

	def handle(request):
		calls.append((request.method, request.url.path))
		if request.url.path == '/api/user/login':
			assert json.loads(request.content) == {'username': 'alice@example.com', 'password': 'pw'}
			return ok({'access_token': 'jwt_from_login', 'user': {'id': 99, 'username': 'alice'}})
		if request.url.path == '/api/user/self':
			assert request.headers['authorization'] == 'Bearer jwt_from_login'
			return ok({})
		assert request.url.path == app.NEW_PATH
		assert request.headers['authorization'] == 'Bearer jwt_from_login'
		assert 'new-api-user' not in request.headers
		return status(True)

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle))
	assert not failed and '今日已签到' in lines[0]
	assert calls == [('POST', '/api/user/login'), ('GET', app.NEW_PATH), ('GET', '/api/user/self')]


def test_new_api_v1_password_login_exchanges_refresh_cookie_when_token_omitted(monkeypatch):
	config(monkeypatch, [{'username': 'bob', 'password': 'pw'}])
	calls = []

	def handle(request):
		calls.append((request.method, request.url.path))
		if request.url.path == '/api/user/login':
			return httpx.Response(
				200,
				json={'success': True, 'data': {'user': {'id': 15}}},
				headers={'Set-Cookie': 'new_api_refresh=sid.v1; Path=/api/user/auth/refresh; HttpOnly'},
			)
		if request.url.path == '/api/user/auth/refresh':
			assert 'new_api_refresh=sid.v1' in request.headers.get('cookie', '')
			return ok({'access_token': 'jwt_after_login'})
		if request.url.path == '/api/user/self':
			assert request.headers['authorization'] == 'Bearer jwt_after_login'
			return ok({})
		assert request.headers['authorization'] == 'Bearer jwt_after_login'
		assert 'new-api-user' not in request.headers
		return status(True)

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle))
	assert not failed and calls == [
		('POST', '/api/user/login'),
		('POST', '/api/user/auth/refresh'),
		('GET', app.NEW_PATH),
		('GET', '/api/user/self'),
	]


def test_new_api_v1_password_login_rejects_mismatched_user_id_and_nested_2fa(monkeypatch):
	config(monkeypatch, [{'username': 'bob', 'password': 'pw', 'api_user': '7'}])
	lines, failed = app.run_accounts(
		transport=httpx.MockTransport(lambda req: ok({'access_token': 'jwt', 'user': {'id': 8}}))
	)
	assert failed and '账号 ID 未获确认' in lines[0]

	config(monkeypatch, [{'username': 'bob', 'password': 'pw'}])
	lines, failed = app.run_accounts(transport=httpx.MockTransport(lambda req: ok({'user': {'require_2fa': True}})))
	assert failed and '双因素验证' in lines[0]


def test_agentrouter_org_unlocked_when_proxy_is_configured(monkeypatch):
	monkeypatch.setenv('CHECKIN_PROXY_URL', 'http://127.0.0.1:7890')
	config(
		monkeypatch,
		[
			{'provider': 'agentrouter-org', 'session': 'org-session', 'api_user': '7'},
			{'provider': 'anyrouter', 'token': 'direct-token'},
		],
	)
	seen_clients = []
	real_client = httpx.Client

	def fake_client(**kwargs):
		seen_clients.append((kwargs.get('base_url'), kwargs.get('proxy'), kwargs.get('trust_env')))
		kwargs.pop('proxy', None)

		def handle(request):
			if request.url.host == 'agentrouter.org':
				assert request.headers['cookie'] == 'session=org-session'
				assert request.headers['new-api-user'] == '7'
				return ok({'id': 7})
			return status(True)

		return real_client(**kwargs, transport=httpx.MockTransport(handle))

	monkeypatch.setattr(app.httpx, 'Client', fake_client)
	lines, failed = app.run_accounts()
	assert not failed and len(lines) == 2 and all(line.startswith('[完成]') for line in lines)
	assert seen_clients == [
		('https://agentrouter.org', 'http://127.0.0.1:7890', False),
		('https://anyrouter.top', None, False),
	]


def test_optional_waf_cookies_injected_before_requests(monkeypatch):
	monkeypatch.setenv('WAF_BYPASS_ENABLED', 'true')
	config(monkeypatch, [{'token': 'pat_waf'}])
	waf_calls = []

	def fake_waf(login_url, cookie_names, *, use_proxy=False, timeout_ms=30_000):
		waf_calls.append((login_url, tuple(cookie_names), use_proxy))
		return {'acw_tc': 'waf1', 'cdn_sec_tc': 'waf2', 'acw_sc__v2': 'waf3'}

	monkeypatch.setattr(app, 'fetch_waf_cookies', fake_waf)

	def handle(request):
		cookie_header = request.headers.get('cookie', '')
		assert 'acw_tc=waf1' in cookie_header and 'acw_sc__v2=waf3' in cookie_header
		assert request.headers['authorization'] == 'Bearer pat_waf'
		return status(True)

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle))
	assert not failed and '今日已签到' in lines[0]
	assert waf_calls == [('https://anyrouter.top/sign-in', ('acw_tc', 'cdn_sec_tc', 'acw_sc__v2'), False)]


def test_optional_waf_cookies_apply_to_direct_agentrouter(monkeypatch):
	monkeypatch.setenv('WAF_BYPASS_ENABLED', 'true')
	config(monkeypatch, [{'provider': 'agentrouter', 'token': 'pat_agentrouter'}])
	waf_calls = []

	def fake_waf(login_url, cookie_names, *, use_proxy=False, timeout_ms=30_000):
		waf_calls.append((login_url, tuple(cookie_names), use_proxy))
		return {'acw_tc': 'waf1'}

	monkeypatch.setattr(app, 'fetch_waf_cookies', fake_waf)

	def handle(request):
		assert request.url.host == 'ps.air-outer.com'
		assert 'acw_tc=waf1' in request.headers.get('cookie', '')
		assert request.headers['authorization'] == 'Bearer pat_agentrouter'
		return ok({'id': 7})

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle))
	assert not failed and '站点已确认账号访问' in lines[0]
	assert waf_calls == [('https://ps.air-outer.com/login', ('acw_tc',), False)]


def test_waf_error_isolates_failing_account(monkeypatch):
	config(
		monkeypatch,
		[{'provider': 'waf-site', 'token': 'a'}, {'provider': 'anyrouter', 'token': 'b'}],
		{
			'waf-site': {
				'domain': 'https://waf.example',
				'kind': 'newapi',
				'bypass_method': 'waf_cookies',
				'waf_cookie_names': ['acw_tc'],
			}
		},
	)
	monkeypatch.setattr(app, 'fetch_waf_cookies', lambda *a, **kw: (_ for _ in ()).throw(app.WafError('缺少 waf 依赖')))
	lines, failed = app.run_accounts(transport=httpx.MockTransport(lambda req: status(True)))
	assert failed and len(lines) == 2
	assert lines[0].startswith('[失败]') and '缺少 waf 依赖' in lines[0]
	assert lines[1].startswith('[完成]')


def test_main_uses_full_channel_notification_and_appends_run_url(monkeypatch):
	from utils.notify import notify

	sent = []
	monkeypatch.setenv('GITHUB_REPOSITORY', 'cosmosouo/APIauto-checkin')
	monkeypatch.setenv('GITHUB_RUN_ID', '98765')
	monkeypatch.setattr(
		app, 'run_accounts', lambda **kwargs: (['[完成] anyrouter · ANYROUTER_ACCOUNTS[1]：今日已签到'], False)
	)
	monkeypatch.setattr(
		notify, 'push_message', lambda title, content, msg_type='text': sent.append((title, content, msg_type))
	)

	assert app.main([]) == 0
	assert len(sent) == 1
	title, content, msg_type = sent[0]
	assert title == '多平台签到' and msg_type == 'text'
	assert '今日已签到' in content
	assert 'https://github.com/cosmosouo/APIauto-checkin/actions/runs/98765' in content


def test_main_reports_disabled_site_as_skipped_without_failure(monkeypatch, tmp_path):
	monkeypatch.setenv('CHECKIN_LOG_DIR', str(tmp_path / 'logs'))
	monkeypatch.setenv('ANYROUTER_TOP_ACCOUNTS', json.dumps([{'name': 'AnyRouter', 'token': 'secret-token'}]))
	real_client = httpx.Client
	monkeypatch.setattr(
		app.httpx,
		'Client',
		lambda **kwargs: real_client(transport=httpx.MockTransport(lambda request: ok({'enabled': False}))),
	)
	from utils.notify import notify

	sent = []
	monkeypatch.setattr(notify, 'push_message', lambda title, content, msg_type='text': sent.append((title, content)))

	assert app.main([]) == 0
	payload = json.loads((tmp_path / 'logs' / 'checkin-report.json').read_text(encoding='utf-8'))
	assert payload['total'] == 1 and payload['failed'] == 0
	assert payload['entries'][0]['status'] == 'skipped'
	assert '站点未启用签到功能' in payload['entries'][0]['message']
	markdown = (tmp_path / 'logs' / 'checkin-report.md').read_text(encoding='utf-8')
	assert '站点未启用签到功能' in markdown and '失败明细' not in markdown
	assert len(sent) == 1 and '失败明细日志' not in sent[0][1]
	assert 'secret-token' not in sent[0][1]


@pytest.mark.parametrize('removed', ['hajiminbld', 'openastra'])
def test_removed_builtin_providers_require_custom_definition(removed):
	with pytest.raises(app.CheckinError, match='未在 PROVIDERS 中定义此站点'):
		app.provider_for(removed, {})


def test_builtin_omniai_provider_configuration():
	provider = app.provider_for('omniai', {})
	assert provider.domain == 'https://sub.omniai.cc'
	assert provider.kind == 'sub2api'
	assert provider.signin == '/api/checkin'
	assert provider.profile == '/api/v1/auth/me'
	assert provider.login == '/api/v1/auth/login'
	assert provider.use_proxy is False
	assert provider.bypass_method is None


def test_builtin_arcabox_provider_configuration():
	provider = app.provider_for('arcabox', {})
	assert provider.domain == 'https://arcabox.org'
	assert provider.kind == 'sub2api'
	assert provider.signin == '/api/v1/user/checkin'
	assert provider.profile == '/api/v1/auth/me'
	assert provider.login == '/api/v1/auth/login'
	assert provider.use_proxy is False
	assert provider.bypass_method is None


def test_custom_sub2api_provider_uses_sub2api_defaults():
	provider = app.provider_for(
		'custom-sub2api',
		{'custom-sub2api': {'domain': 'https://panel.example', 'kind': 'sub2api'}},
	)
	assert provider.kind == 'sub2api'
	assert provider.signin == '/api/v1/user/checkin'
	assert provider.profile == '/api/v1/auth/me'
	assert provider.login == '/api/v1/auth/login'


def test_newapi_dashboard_quota_unit_and_balance(monkeypatch):
	monkeypatch.setenv('ANYROUTER_TOP_ACCOUNTS', json.dumps([{'name': 'AnyRouter', 'token': 'pat'}]))
	calls = []

	def handle(request):
		calls.append((request.url.host, request.method, request.url.path, request.headers.get('authorization')))
		if request.url.path == '/api/status':
			return ok({'quota_per_unit': 500_000})
		if request.url.path == '/api/user/self':
			assert request.headers['authorization'] == 'Bearer pat'
			return ok({'quota': 1_000_000})
		if request.method == 'GET':
			return status(False)
		return ok({'checkin_date': '2026-12-18', 'quota_awarded': 438596})

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle))
	assert not failed and lines[0].startswith('[完成]') and '获得 0.877192 额度' in lines[0]
	assert calls == [
		('anyrouter.top', 'GET', '/api/user/checkin', 'Bearer pat'),
		('anyrouter.top', 'POST', '/api/user/checkin', 'Bearer pat'),
		('anyrouter.top', 'GET', '/api/status', None),
		('anyrouter.top', 'GET', '/api/user/self', 'Bearer pat'),
	]
	assert '当前余额 2' in lines[0]


def test_newapi_status_failure_keeps_raw_quota_fallback(monkeypatch):
	config(monkeypatch, [{'token': 'pat'}])

	def handle(request):
		if request.url.path == '/api/status':
			return httpx.Response(403)
		if request.method == 'GET':
			return status(False)
		return ok({'checkin_date': '2026-12-18', 'quota_awarded': 1000})

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle))
	assert not failed
	assert '获得 0.002 额度' in lines[0]


def test_arcabox_password_login_checks_in(monkeypatch):
	monkeypatch.setenv(
		'ARCABOX_ACCOUNTS',
		json.dumps([{'name': '方舟Ai', 'email': 'user@example.com', 'password': 'secret-password'}]),
	)
	calls = []

	def handle(request):
		calls.append((request.url.host, request.method, request.url.path, request.url.params.get('timezone')))
		assert request.url.host == 'arcabox.org'
		if request.url.path == '/api/v1/auth/login':
			assert request.method == 'POST'
			assert json.loads(request.content) == {'email': 'user@example.com', 'password': 'secret-password'}
			assert 'authorization' not in request.headers
			return sub2api_ok({'access_token': 'arc-token', 'token_type': 'Bearer'})
		if request.url.path == '/api/v1/auth/me':
			assert request.headers['authorization'] == 'Bearer arc-token'
			return sub2api_ok({'balance': 12.5})
		assert request.headers['authorization'] == 'Bearer arc-token'
		assert request.headers['x-user-ui-request'] == '1'
		if request.method == 'GET':
			assert request.url.params['timezone'] == 'Asia/Shanghai'
			return sub2api_ok(
				{
					'enabled': True,
					'checked_in': False,
					'eligible': True,
					'date': '2026-12-18',
					'entries': [],
				}
			)
		assert request.method == 'POST' and json.loads(request.content) == {}
		return sub2api_ok(
			{
				'enabled': True,
				'checked_in': True,
				'eligible': True,
				'date': '2026-12-18',
				'entries': [{'date': '2026-12-18', 'amount': 1.5}],
			}
		)

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle))
	assert not failed and len(lines) == 1
	assert lines[0].startswith('[完成]') and '$1.50' in lines[0] and '当前余额 $12.50' in lines[0]
	assert 'secret-password' not in lines[0]
	assert calls == [
		('arcabox.org', 'POST', '/api/v1/auth/login', None),
		('arcabox.org', 'GET', '/api/v1/user/checkin', 'Asia/Shanghai'),
		('arcabox.org', 'POST', '/api/v1/user/checkin', None),
		('arcabox.org', 'GET', '/api/v1/auth/me', None),
	]


def test_arcabox_token_already_checked_reports_reward(monkeypatch):
	monkeypatch.setenv('ARCABOX_ACCOUNTS', json.dumps([{'name': '方舟Ai', 'token': 'arc-token'}]))
	calls = []

	def handle(request):
		calls.append((request.method, request.url.path))
		if request.url.path == '/api/v1/auth/me':
			return sub2api_ok({'balance': 12.5})
		return sub2api_ok(
			{
				'enabled': True,
				'checked_in': True,
				'eligible': True,
				'date': '2026-12-18',
				'entries': [{'date': '2026-12-18', 'amount': 1.5}],
			}
		)

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle))
	assert not failed and len(lines) == 1
	assert (
		lines[0].startswith('[完成]')
		and '今日已签到' in lines[0]
		and '$1.50' in lines[0]
		and '当前余额 $12.50' in lines[0]
	)
	assert calls == [('GET', '/api/v1/user/checkin'), ('GET', '/api/v1/auth/me')]


@pytest.mark.parametrize(
	('status_data', 'expected_parts'),
	[
		({'enabled': False}, ('站点未开启余额签到功能',)),
		(
			{
				'enabled': True,
				'checked_in': False,
				'eligible': False,
				'date': '2026-12-18',
				'entries': [],
				'invited': 2,
				'recharge_required': 10,
				'invitation_enabled': True,
			},
			('未满足签到资格', '成功邀请 5 人', '累计充值/兑换满 10', '当前已邀请 2 人'),
		),
	],
)
def test_arcabox_disabled_or_ineligible_site_is_skipped(monkeypatch, status_data, expected_parts):
	monkeypatch.setenv('ARCABOX_ACCOUNTS', json.dumps([{'token': 'arc-token'}]))
	details: list[dict[str, str]] = []
	calls = []

	def handle(request):
		calls.append(request.method)
		return sub2api_ok(status_data)

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle), details_out=details)
	assert not failed and calls == ['GET']
	assert len(lines) == 1 and lines[0].startswith('[跳过]')
	assert details[0]['status'] == 'skipped'
	assert all(part in lines[0] for part in expected_parts)
	assert 'arc-token' not in str(lines)


def test_arcabox_login_failure_does_not_send_checkin_request(monkeypatch):
	monkeypatch.setenv(
		'ARCABOX_ACCOUNTS',
		json.dumps([{'email': 'user@example.com', 'password': 'wrong-password'}]),
	)
	calls = []

	def handle(request):
		calls.append((request.method, request.url.path))
		return httpx.Response(
			401,
			json={'code': 401, 'message': 'invalid email or password', 'reason': 'INVALID_CREDENTIALS'},
		)

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle))
	assert failed and calls == [('POST', '/api/v1/auth/login')]
	assert lines[0].startswith('[失败]') and '邮箱或密码错误' in lines[0]
	assert 'wrong-password' not in str(lines)


def test_arcabox_login_requires_2fa_is_reported(monkeypatch):
	monkeypatch.setenv(
		'ARCABOX_ACCOUNTS',
		json.dumps([{'email': 'user@example.com', 'password': 'secret-password'}]),
	)

	def handle(request):
		return sub2api_ok({'requires_2fa': True})

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle))
	assert failed and lines[0].startswith('[失败]') and '两步验证' in lines[0]
	assert 'secret-password' not in str(lines)


def test_arcabox_uncertain_post_rechecks_status(monkeypatch):
	monkeypatch.setenv('ARCABOX_ACCOUNTS', json.dumps([{'token': 'arc-token'}]))
	calls = []

	def handle(request):
		calls.append(request.method)
		if request.url.path == '/api/v1/auth/me':
			return sub2api_ok({'balance': 12.5})
		if request.method == 'POST':
			raise httpx.ReadTimeout('fixture')
		checked_in = len(calls) == 3
		return sub2api_ok(
			{
				'enabled': True,
				'checked_in': checked_in,
				'eligible': True,
				'date': '2026-12-18',
				'entries': [{'date': '2026-12-18', 'amount': 1.5}] if checked_in else [],
			}
		)

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle))
	assert not failed and calls == ['GET', 'POST', 'GET', 'GET']
	assert (
		lines[0].startswith('[完成]')
		and '签到已确认' in lines[0]
		and '$1.50' in lines[0]
		and '当前余额 $12.50' in lines[0]
	)


def test_omniai_password_login_checks_in_and_reports_balance(monkeypatch):
	monkeypatch.setenv(
		'OMNIAI_ACCOUNTS',
		json.dumps([{'name': 'OmniAi', 'email': 'user@example.com', 'password': 'secret-password'}]),
	)
	calls = []

	def handle(request):
		calls.append((request.url.host, request.method, request.url.path))
		assert request.url.host == 'sub.omniai.cc'
		if request.url.path == '/api/v1/auth/login':
			assert request.method == 'POST'
			assert json.loads(request.content) == {'email': 'user@example.com', 'password': 'secret-password'}
			assert 'authorization' not in request.headers
			return sub2api_ok({'access_token': 'omni-token', 'token_type': 'Bearer'})
		assert request.headers['authorization'] == 'Bearer omni-token'
		if request.url.path == '/api/checkin/status':
			assert request.method == 'GET'
			return sub2api_ok(
				{
					'enabled': True,
					'checked_in': False,
					'can_checkin': True,
					'amount': 20,
					'period_key': '2026-12-21',
					'history': [],
				}
			)
		if request.url.path == '/api/checkin':
			assert request.method == 'POST' and request.content == b''
			return sub2api_ok({'amount': 20})
		assert request.url.path == '/api/v1/auth/me'
		return sub2api_ok({'balance': 85.5})

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle))
	assert not failed and len(lines) == 1
	assert lines[0].startswith('[完成]') and '$20.00' in lines[0] and '当前余额 $85.50' in lines[0]
	assert 'secret-password' not in lines[0]
	assert calls == [
		('sub.omniai.cc', 'POST', '/api/v1/auth/login'),
		('sub.omniai.cc', 'GET', '/api/checkin/status'),
		('sub.omniai.cc', 'POST', '/api/checkin'),
		('sub.omniai.cc', 'GET', '/api/v1/auth/me'),
	]


def test_omniai_token_already_checked_reports_reward_and_balance(monkeypatch):
	monkeypatch.setenv('OMNIAI_ACCOUNTS', json.dumps([{'name': 'OmniAi', 'token': 'omni-token'}]))
	calls = []

	def handle(request):
		calls.append((request.method, request.url.path))
		if request.url.path == '/api/v1/auth/me':
			return sub2api_ok({'balance': 42})
		return sub2api_ok(
			{
				'enabled': True,
				'checked_in': True,
				'can_checkin': False,
				'amount': 10,
				'period_key': '2026-12-21',
				'history': [{'date': '2026-12-21', 'amount': 30, 'at': '2026-12-21T01:00:00Z'}],
			}
		)

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle))
	assert not failed and len(lines) == 1
	assert (
		lines[0].startswith('[完成]')
		and '今日已签到' in lines[0]
		and '$30.00' in lines[0]
		and '当前余额 $42.00' in lines[0]
	)
	assert calls == [('GET', '/api/checkin/status'), ('GET', '/api/v1/auth/me')]


@pytest.mark.parametrize(
	('response', 'expected'),
	[
		(sub2api_ok({'enabled': False}), '站点未开启每日签到功能'),
		(
			httpx.Response(403, json={'code': 403, 'message': '每日签到已暂停'}),
			'站点未开启每日签到功能',
		),
		(
			sub2api_ok({'enabled': True, 'checked_in': False, 'can_checkin': False}),
			'暂不满足签到条件',
		),
	],
)
def test_omniai_disabled_or_unavailable_is_skipped(monkeypatch, response, expected):
	monkeypatch.setenv('OMNIAI_ACCOUNTS', json.dumps([{'token': 'omni-token'}]))
	details: list[dict[str, str]] = []
	calls = []

	def handle(request):
		calls.append((request.method, request.url.path))
		return response

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle), details_out=details)
	assert not failed and calls == [('GET', '/api/checkin/status')]
	assert len(lines) == 1 and lines[0].startswith('[跳过]') and expected in lines[0]
	assert details[0]['status'] == 'skipped'
	assert 'omni-token' not in str(lines)


@pytest.mark.parametrize('post_outcome', ['timeout', 'conflict'])
def test_omniai_uncertain_or_conflict_post_rechecks_status(monkeypatch, post_outcome):
	monkeypatch.setenv('OMNIAI_ACCOUNTS', json.dumps([{'token': 'omni-token'}]))
	calls = []

	def handle(request):
		calls.append((request.method, request.url.path))
		if request.url.path == '/api/v1/auth/me':
			return sub2api_ok({'balance': 50})
		if request.method == 'POST':
			if post_outcome == 'timeout':
				raise httpx.ReadTimeout('fixture')
			return httpx.Response(409, json={'code': 409, 'message': '今日已签到'})
		checked_in = len(calls) == 3
		return sub2api_ok(
			{
				'enabled': True,
				'checked_in': checked_in,
				'can_checkin': not checked_in,
				'amount': 10,
				'period_key': '2026-12-21',
				'history': [{'date': '2026-12-21', 'amount': 10}] if checked_in else [],
			}
		)

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle))
	assert not failed
	assert calls == [
		('GET', '/api/checkin/status'),
		('POST', '/api/checkin'),
		('GET', '/api/checkin/status'),
		('GET', '/api/v1/auth/me'),
	]
	assert (
		lines[0].startswith('[完成]')
		and '签到已确认' in lines[0]
		and '$10.00' in lines[0]
		and '当前余额 $50.00' in lines[0]
	)


@pytest.mark.parametrize(
	('env_key', 'domain', 'auth'),
	[
		('AGENTROUTER_ORG_ACCOUNTS', 'agentrouter.org', {'token': 't1'}),
		('ANYROUTER_TOP_ACCOUNTS', 'anyrouter.top', {'token': 't2'}),
		('ARCABOX_ACCOUNTS', 'arcabox.org', {'token': 't3'}),
		('OMNIAI_ACCOUNTS', 'sub.omniai.cc', {'token': 't4'}),
	],
)
def test_dedicated_site_account_secrets(monkeypatch, env_key, domain, auth):
	monkeypatch.setenv('CHECKIN_PROXY_URL', 'http://127.0.0.1:7890')
	monkeypatch.setenv(env_key, json.dumps([auth]))
	calls = []

	def handle(request):
		calls.append((request.url.host, request.url.path, request.headers.get('authorization')))
		if request.url.host == 'agentrouter.org':
			return ok({'id': 7})
		if request.url.host == 'arcabox.org':
			return sub2api_ok(
				{
					'enabled': True,
					'checked_in': True,
					'eligible': True,
					'date': '2026-12-18',
					'entries': [],
				}
			)
		if request.url.host == 'sub.omniai.cc':
			if request.url.path == '/api/v1/auth/me':
				return sub2api_ok({'balance': 10})
			return sub2api_ok({'enabled': True, 'checked_in': True, 'can_checkin': False, 'amount': 10})
		return status(True)

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle))
	assert not failed and len(lines) == 1 and lines[0].startswith('[完成]')
	assert all(call[0] == domain for call in calls)
	assert all(call[2] == f'Bearer {auth["token"]}' for call in calls)


@pytest.mark.parametrize(
	'env_key',
	[
		'AGENTROUTER_ORG_ACCOUNTS',
		'ANYROUTER_TOP_ACCOUNTS',
		'ARCABOX_ACCOUNTS',
		'OMNIAI_ACCOUNTS',
	],
)
def test_dedicated_site_secrets_reject_wrong_provider(monkeypatch, env_key):
	monkeypatch.setenv(env_key, json.dumps([{'provider': 'agentrouter', 'token': 'secret-token'}]))
	lines, failed = app.run_accounts(transport=httpx.MockTransport(lambda req: pytest.fail('unexpected request')))
	assert failed and '专用账号配置只接受' in lines[0] and 'secret-token' not in str(lines)


def test_agentrouter_org_password_login_uses_relogin_flow(monkeypatch):
	monkeypatch.setenv('CHECKIN_PROXY_URL', 'http://127.0.0.1:7890')
	monkeypatch.setenv('AGENTROUTER_ORG_ACCOUNTS', json.dumps([{'username': 'u', 'password': 'p'}]))
	calls = []
	sessions = iter(('initial', 'renewed'))

	def handle(request):
		calls.append((request.url.host, request.method, request.url.path))
		assert request.url.host == 'agentrouter.org'
		if request.url.path == '/api/status':
			return ok({'quota_per_unit': 500_000, 'turnstile_check': False})
		if request.url.path == '/api/user/login':
			return httpx.Response(
				200,
				json={'success': True, 'data': {'id': 9, 'checked_in': True}},
				headers={'Set-Cookie': f'session={next(sessions)}; Path=/; Secure; HttpOnly'},
			)
		if request.url.path == '/api/user/logout':
			return httpx.Response(200, json={'success': True})
		assert request.url.path == '/api/user/self'
		return ok({'id': 9, 'quota': 1_000_000})

	lines, failed = app.run_accounts(transport=httpx.MockTransport(handle))
	assert not failed and '已完成退出重登并确认新会话' in lines[0]
	assert calls == [
		('agentrouter.org', 'GET', '/api/status'),
		('agentrouter.org', 'POST', '/api/user/login'),
		('agentrouter.org', 'GET', '/api/user/logout'),
		('agentrouter.org', 'POST', '/api/user/login'),
		('agentrouter.org', 'GET', '/api/user/self'),
	]


def test_run_accounts_records_structured_details_and_main_exports_failure_report(monkeypatch, tmp_path):
	monkeypatch.setenv('CHECKIN_LOG_DIR', str(tmp_path / 'logs'))
	monkeypatch.setenv('CHECKIN_ARTIFACT_NAME', 'checkin-logs-multi')
	monkeypatch.setenv('GITHUB_REPOSITORY', 'cosmosouo/APIauto-checkin')
	monkeypatch.setenv('GITHUB_RUN_ID', '555')
	monkeypatch.setenv('GITHUB_RUN_ATTEMPT', '2')
	monkeypatch.setenv('OMNIAI_ACCOUNTS', json.dumps([{'name': 'omni', 'token': 'bad-token'}]))
	monkeypatch.setenv('ANYROUTER_TOP_ACCOUNTS', json.dumps([{'name': 'main', 'token': 'good-token'}]))

	def handle(request):
		if request.url.host == 'sub.omniai.cc':
			return httpx.Response(403, json={'code': 403, 'message': 'ACCESS_DENIED'})
		return status(True)

	real_client = httpx.Client
	monkeypatch.setattr(app.httpx, 'Client', lambda **kwargs: real_client(transport=httpx.MockTransport(handle)))
	from utils.notify import notify

	sent = []
	monkeypatch.setattr(notify, 'push_message', lambda title, content, msg_type='text': sent.append((title, content)))

	assert app.main([]) == 1
	report_json = tmp_path / 'logs' / 'checkin-report.json'
	report_md = tmp_path / 'logs' / 'checkin-report.md'
	assert report_json.exists() and report_md.exists()
	payload = json.loads(report_json.read_text(encoding='utf-8'))
	assert payload['total'] == 2 and payload['failed'] == 1
	assert payload['run_url'] == 'https://github.com/cosmosouo/APIauto-checkin/actions/runs/555'
	by_provider = {entry['provider']: entry for entry in payload['entries']}
	assert by_provider['omniai']['status'] == 'failed'
	assert by_provider['anyrouter']['status'] == 'success'
	md = report_md.read_text(encoding='utf-8')
	assert '失败明细' in md and 'sub.omniai.cc' in md and 'bad-token' not in md
	assert len(sent) == 1
	assert '失败明细日志' in sent[0][1]
	assert 'checkin-logs-multi-555-2' in sent[0][1]


def test_xingchi_included_in_unified_checkin_and_single_notification(monkeypatch, tmp_path):
	from cryptography.fernet import Fernet

	import xingchi_checkin as xingchi
	from utils.notify import notify

	key = Fernet.generate_key().decode()
	store = xingchi.StateStore(tmp_path / 'xingchi.enc', key)
	monkeypatch.setattr(xingchi, 'state_store', lambda: store)
	monkeypatch.setenv('XINGCHI_ACCOUNTS', json.dumps([{'name': '星驰主号', 'auth_token': 'xc-token'}]))
	monkeypatch.setenv('ANYROUTER_TOP_ACCOUNTS', json.dumps([{'name': 'AnyRouter', 'token': 'ar-token'}]))
	monkeypatch.setenv('CHECKIN_LOG_DIR', str(tmp_path / 'logs'))
	monkeypatch.setenv('GITHUB_REPOSITORY', 'cosmosouo/APIauto-checkin')
	monkeypatch.setenv('GITHUB_RUN_ID', '666')
	calls = []

	def xingchi_handle(request):
		calls.append((request.method, request.url.host))
		if request.url.host == 'api.xingchiapi.com':
			assert request.headers['authorization'] == 'Bearer xc-token'
			if request.method == 'GET':
				claimed = ('POST', 'api.xingchiapi.com') in calls
				return httpx.Response(200, json={'code': 0, 'data': {'enabled': True, 'claimed_today': claimed}})
			return httpx.Response(200, json={'code': 0, 'data': {'amount': 300}})
		return status(True)

	real_client = httpx.Client
	monkeypatch.setattr(
		app.httpx, 'Client', lambda **kwargs: real_client(transport=httpx.MockTransport(xingchi_handle))
	)
	sent = []
	monkeypatch.setattr(notify, 'push_message', lambda title, content, msg_type='text': sent.append((title, content)))

	assert app.main([]) == 0
	assert len(sent) == 1
	title, content = sent[0]
	assert title == '多平台签到'
	assert '[完成] xingchi · XINGCHI_ACCOUNTS[1] · 星驰主号：' in content
	assert '$300.00' in content
	assert '[完成] anyrouter · ANYROUTER_TOP_ACCOUNTS[1] · AnyRouter：今日已签到' in content
	payload = json.loads((tmp_path / 'logs' / 'checkin-report.json').read_text(encoding='utf-8'))
	assert payload['total'] == 2 and payload['failed'] == 0
	assert [entry['provider'] for entry in payload['entries']] == ['xingchi', 'anyrouter']


def test_xingchi_failure_isolated_and_schedule_switch_respected(monkeypatch, tmp_path):
	from cryptography.fernet import Fernet

	import xingchi_checkin as xingchi

	store = xingchi.StateStore(tmp_path / 'xingchi.enc', Fernet.generate_key().decode())
	monkeypatch.setattr(xingchi, 'state_store', lambda: store)
	monkeypatch.setenv('XINGCHI_ACCOUNTS', 'invalid-json')
	monkeypatch.setenv('ANYROUTER_TOP_ACCOUNTS', json.dumps([{'name': 'AnyRouter', 'token': 'ar-token'}]))

	details: list[dict[str, str]] = []
	lines, failed = app.run_accounts(transport=httpx.MockTransport(lambda req: status(True)), details_out=details)
	assert failed is True
	assert len(lines) == 2
	assert lines[0].startswith('[失败] xingchi · XINGCHI_ACCOUNTS · 星驰配置：')
	assert lines[1].startswith('[完成] anyrouter · ANYROUTER_TOP_ACCOUNTS[1] · AnyRouter：')
	assert [entry['status'] for entry in details] == ['failed', 'success']

	monkeypatch.setenv('CHECKIN_SCHEDULE_ENABLED', 'false')
	details.clear()
	lines, failed = app.run_accounts(
		scheduled=True, transport=httpx.MockTransport(lambda req: status(True)), details_out=details
	)
	assert failed is False
	assert lines[0].startswith('[跳过] xingchi · XINGCHI_ACCOUNTS：')
	assert lines[1].startswith('[完成] anyrouter · ANYROUTER_TOP_ACCOUNTS[1] · AnyRouter：')
	assert [entry['status'] for entry in details] == ['skipped', 'success']


def test_xingchi_runs_in_platform_checkin_without_proxy(monkeypatch, tmp_path):
	from cryptography.fernet import Fernet

	import xingchi_checkin as xingchi

	monkeypatch.setenv('CHECKIN_PROXY_URL', 'http://127.0.0.1:7890')
	monkeypatch.setenv(
		'XINGCHI_ACCOUNTS',
		json.dumps([{'name': '星驰主号', 'auth_token': 'xc-token', 'refresh_token': 'xc-refresh'}]),
	)
	store = xingchi.StateStore(tmp_path / 'xingchi.enc', Fernet.generate_key().decode())
	monkeypatch.setattr(xingchi, 'state_store', lambda: store)
	seen_kwargs = []
	real_client = httpx.Client

	def fake_client(**kwargs):
		seen_kwargs.append(kwargs)
		return real_client(
			transport=httpx.MockTransport(
				lambda req: httpx.Response(200, json={'code': 0, 'data': {'enabled': True, 'claimed_today': True}})
			)
		)

	monkeypatch.setattr(xingchi.httpx, 'Client', fake_client)
	lines, failed = app.run_accounts()
	assert not failed
	assert lines == ['[完成] xingchi · XINGCHI_ACCOUNTS[1] · 星驰主号：今日已签到（服务端确认）']
	assert len(seen_kwargs) == 1
	assert seen_kwargs[0]['trust_env'] is False
	assert 'proxy' not in seen_kwargs[0]
