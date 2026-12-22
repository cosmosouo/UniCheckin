import base64
import json

import httpx
import pytest
from cryptography.fernet import Fernet

import xingchi_checkin as xc

NOW = 2000000000


def jwt(subject='7', expires=NOW + 3600):
	payload = base64.urlsafe_b64encode(json.dumps({'sub': subject, 'exp': expires}).encode()).decode().rstrip('=')
	return 'fake.' + payload + '.signature'


def status(claimed=False, enabled=True):
	return {'enabled': enabled, 'claimed_today': claimed, 'total_count': 3}


def response(data=None, *, status_code=200, code=0):
	return httpx.Response(status_code, json={'code': code, 'data': data, 'message': 'PRIVATE_SERVER_TOKEN'})


@pytest.fixture
def account():
	return xc.parse_accounts(json.dumps([{'name': '主号', 'auth_token': jwt(), 'refresh_token': 'FAKE_REFRESH'}]))[0]


@pytest.fixture
def store(tmp_path):
	return xc.StateStore(tmp_path / 'state.enc', Fernet.generate_key())


def client_for(account, store, *responses, balance=None):
	calls = []
	remaining = list(responses)

	def handler(request):
		calls.append(request)
		if request.url.path == '/api/v1/auth/me':
			return response({'balance': balance} if balance is not None else {})
		if not remaining:
			raise AssertionError('Unexpected request')
		value = remaining.pop(0)
		if isinstance(value, Exception):
			raise value
		return value

	http = httpx.Client(transport=httpx.MockTransport(handler))
	return xc.XingchiClient(account, store, http, now=lambda: NOW), calls


@pytest.mark.parametrize('raw', ['PRIVATE_TOKEN', '{}', '[]', 'null', '[1]', '[{}]'])
def test_invalid_configuration_does_not_echo_input(raw):
	with pytest.raises(xc.XingchiError) as error:
		xc.parse_accounts(raw)
	assert 'PRIVATE_TOKEN' not in str(error.value)


@pytest.mark.parametrize('value', [17, 'fake\r\nAuthorization:private', 'token with spaces', '中文'])
def test_invalid_header_token_rejected(value):
	with pytest.raises(xc.XingchiError):
		xc.normalize_token(value)


def test_alias_and_bearer_prefix_supported():
	parsed = xc.parse_accounts('[{"access_token":"Bearer fake-access"}]')
	assert parsed[0]['access'] == 'fake-access'


def test_duplicate_tokens_rejected():
	with pytest.raises(xc.XingchiError):
		xc.parse_accounts('[{"auth_token":"duplicate"},{"auth_token":"duplicate"}]')


def test_names_cannot_print_other_accounts_tokens():
	parsed = xc.parse_accounts('[{"auth_token":"first-token","name":"second-token\\n"},{"auth_token":"second-token"}]')
	assert parsed[0]['name'] == '[REDACTED]'


def test_already_claimed_never_posts(account, store):
	client, calls = client_for(account, store, response(status(True)))
	assert client.checkin()['status'] == 'success'
	assert [request.method for request in calls] == ['GET', 'GET']


def test_success_reports_current_balance(account, store):
	client, _ = client_for(account, store, response(status(True)), balance=12.34)
	result = client.checkin()
	assert result['status'] == 'success'
	assert '当前余额 $12.34' in result['message']


def test_disabled_is_skipped_without_claim(account, store):
	client, calls = client_for(account, store, response({'enabled': False}))
	assert client.checkin()['status'] == 'skipped'
	assert len(calls) == 1


def test_query_does_not_claim(account, store):
	client, calls = client_for(account, store, response(status()))
	assert client.checkin(query_only=True)['status'] == 'query'
	assert [request.method for request in calls] == ['GET', 'GET']


def test_claim_always_reads_status_after_post(account, store):
	client, calls = client_for(
		account, store, response(status()), response({'amount': 0.1, 'status': status(True)}), response(status(True))
	)
	result = client.checkin()
	assert result['status'] == 'success'
	assert '$0.10' in result['message']
	assert [request.method for request in calls] == ['GET', 'POST', 'GET', 'GET']
	assert calls[1].content == b''


def test_post_success_without_confirmed_readback_fails(account, store):
	client, calls = client_for(
		account, store, response(status()), response({'status': status(True)}), response(status())
	)
	with pytest.raises(xc.XingchiError):
		client.checkin()
	assert sum(request.method == 'POST' for request in calls) == 1


def test_timeout_after_claim_reads_status_without_reposting(account, store):
	client, calls = client_for(
		account, store, response(status()), httpx.ReadTimeout('PRIVATE_TOKEN'), response(status(True))
	)
	assert client.checkin()['status'] == 'success'
	assert [request.method for request in calls] == ['GET', 'POST', 'GET', 'GET']


def test_unconfirmed_timeout_fails_without_echoing_error(account, store):
	client, calls = client_for(
		account, store, response(status()), httpx.ReadTimeout('PRIVATE_TOKEN'), response(status())
	)
	with pytest.raises(xc.XingchiError) as error:
		client.checkin()
	assert 'PRIVATE_TOKEN' not in str(error.value)
	assert len(calls) == 3


def test_duplicate_claim_requires_readback(account, store):
	client, calls = client_for(
		account,
		store,
		response(status()),
		response(status_code=409, code='CHECKIN_ALREADY_CLAIMED'),
		response(status(True)),
	)
	assert client.checkin()['status'] == 'success'
	assert len(calls) == 4


def test_failed_readback_does_not_repeat_claim(account, store):
	client, calls = client_for(account, store, response(status()), response({}), response(status_code=503))
	with pytest.raises(xc.XingchiError, match='回读'):
		client.checkin()
	assert sum(request.method == 'POST' for request in calls) == 1


@pytest.mark.parametrize('code', [False, 0.0, '0', None, 1])
def test_strict_business_success_code(account, store, code):
	client, calls = client_for(account, store, response(status(True), code=code))
	with pytest.raises(xc.XingchiError):
		client.checkin()
	assert len(calls) == 1


def test_http_error_cannot_masquerade_as_success(account, store):
	client, calls = client_for(account, store, response(status(True), status_code=403))
	with pytest.raises(xc.XingchiError):
		client.checkin()
	assert len(calls) == 1


@pytest.mark.parametrize(
	'payload', [{'enabled': True}, {'enabled': 'true', 'claimed_today': True}, {'enabled': True, 'claimed_today': 1}]
)
def test_unknown_status_never_claims(account, store, payload):
	client, calls = client_for(account, store, response(payload))
	with pytest.raises(xc.XingchiError):
		client.checkin()
	assert [request.method for request in calls] == ['GET']


def test_expired_access_refreshes_before_status(account, store):
	account = dict(account, access=jwt(expires=NOW - 1))
	client, calls = client_for(
		account,
		store,
		response({'access_token': jwt(expires=NOW + 7200), 'refresh_token': 'ROTATED_REFRESH', 'expires_in': 7200}),
		response(status(True)),
	)
	assert client.checkin()['status'] == 'success'
	assert calls[0].url.path.endswith('/auth/refresh')
	assert 'Authorization' not in calls[0].headers
	assert json.loads(calls[0].content) == {'refresh_token': 'FAKE_REFRESH'}


def test_refresh_only_configuration(store):
	account = xc.parse_accounts('[{"refresh_token":"FAKE_REFRESH"}]')[0]
	client, calls = client_for(
		account, store, response({'access_token': jwt(), 'refresh_token': 'ROTATED_REFRESH'}), response(status(True))
	)
	assert client.checkin()['status'] == 'success'
	assert len(calls) == 3


def test_401_refreshes_once(account, store):
	client, calls = client_for(
		account,
		store,
		response(status_code=401),
		response({'access_token': jwt(expires=NOW + 7200), 'refresh_token': 'ROTATED_REFRESH'}),
		response(status(True)),
	)
	assert client.checkin()['status'] == 'success'
	assert calls[0].headers['Authorization'] != calls[2].headers['Authorization']


def test_repeated_401_stops_without_loop(account, store):
	client, calls = client_for(
		account,
		store,
		response(status_code=401),
		response({'access_token': jwt(), 'refresh_token': 'ROTATED_REFRESH'}),
		response(status_code=401),
	)
	with pytest.raises(xc.XingchiError):
		client.checkin()
	assert len(calls) == 3


def test_rotated_credentials_survive_next_run(account, tmp_path):
	key = Fernet.generate_key()
	store = xc.StateStore(tmp_path / 'state.enc', key)
	client, _ = client_for(
		account,
		store,
		response(status_code=401),
		response({'access_token': jwt(), 'refresh_token': 'ROTATED_REFRESH'}),
		response(status(True)),
	)
	client.checkin()
	restored = xc.StateStore(store.path, key)
	next_client, _ = client_for(account, restored)
	assert next_client.state['refresh'] == 'ROTATED_REFRESH'


def test_rotated_state_saved_even_when_later_query_fails(account, store):
	client, _ = client_for(
		account,
		store,
		response(status_code=401),
		response({'access_token': jwt(), 'refresh_token': 'ROTATED_REFRESH'}),
		response(status_code=503),
	)
	with pytest.raises(xc.XingchiError):
		client.checkin()
	assert store.get(account['seed'])['refresh'] == 'ROTATED_REFRESH'


def test_uncertain_refresh_is_not_retried_next_run(account, store):
	client, calls = client_for(account, store, response(status_code=401), httpx.ReadTimeout('PRIVATE_TOKEN'))
	with pytest.raises(xc.XingchiError):
		client.checkin()
	assert store.get(account['seed'])['refresh_pending'] is True
	with pytest.raises(xc.XingchiError, match='上次续期'):
		client_for(account, store)
	assert len(calls) == 2


def test_refresh_mismatched_account_is_rejected(account, store):
	client, _ = client_for(
		account,
		store,
		response(status_code=401),
		response({'access_token': jwt(subject='999'), 'refresh_token': 'ROTATED_REFRESH'}),
	)
	with pytest.raises(xc.XingchiError, match='账号不匹配'):
		client.checkin()


def test_incomplete_refresh_does_not_fall_back_to_old_token(account, store):
	client, _ = client_for(account, store, response(status_code=401), response({'access_token': jwt()}))
	with pytest.raises(xc.XingchiError):
		client.checkin()
	assert store.get(account['seed'])['refresh_pending'] is True


def test_expired_access_without_refresh_never_requests(account, store):
	client, calls = client_for(dict(account, access=jwt(expires=NOW - 1), refresh=''), store)
	with pytest.raises(xc.XingchiError):
		client.checkin()
	assert not calls


def test_state_is_encrypted_and_can_be_reopened(tmp_path):
	key = Fernet.generate_key()
	store = xc.StateStore(tmp_path / 'state.enc', key)
	store.put('seed', {'access': 'FAKE_PRIVATE_ACCESS', 'refresh': 'FAKE_PRIVATE_REFRESH'})
	assert b'FAKE_PRIVATE' not in store.path.read_bytes()
	assert xc.StateStore(store.path, key).get('seed')['refresh'] == 'FAKE_PRIVATE_REFRESH'
	store.path.write_bytes(store.path.read_bytes()[:-10] + b'corrupted')
	with pytest.raises(xc.XingchiError):
		xc.StateStore(store.path, key)


def test_no_network_after_state_cannot_be_saved(account, store, monkeypatch):
	def fail(*args):
		raise xc.XingchiError('无法保存')

	monkeypatch.setattr(store, 'put', fail)
	client, calls = client_for(dict(account, access=''), store)
	with pytest.raises(xc.XingchiError):
		client.checkin()
	assert not calls


def test_requests_use_only_api_origin_and_no_cookies(account, store):
	client, calls = client_for(account, store, response(status(True)))
	client.http.cookies.set('session', 'PRIVATE_SESSION')
	client.checkin()
	assert calls[0].url.host == 'api.xingchiapi.com'
	assert calls[0].url.params['timezone'] == 'Asia/Shanghai'
	assert calls[0].headers['Authorization'] == 'Bearer ' + account['access']
	assert 'Cookie' not in calls[0].headers


def test_redirect_is_not_followed(account, store):
	client, calls = client_for(account, store, httpx.Response(302, headers={'Location': 'https://example.com'}))
	with pytest.raises(xc.XingchiError):
		client.checkin()
	assert len(calls) == 1


def test_account_failure_does_not_stop_other_accounts(store):
	accounts = xc.parse_accounts(
		'[{"name":"失败账号","auth_token":"bad-token"},{"name":"成功账号","auth_token":"good-token"}]'
	)

	def handler(request):
		return (
			response(status(True))
			if request.headers['Authorization'].endswith('good-token')
			else response(status_code=403)
		)

	results = xc.run_accounts(
		accounts, store, http_factory=lambda: httpx.Client(transport=httpx.MockTransport(handler))
	)
	assert [result['status'] for result in results] == ['failed', 'success']
	assert 'PRIVATE_SERVER_TOKEN' not in json.dumps(results)


def test_cloud_requires_state_key(monkeypatch):
	monkeypatch.setenv('GITHUB_ACTIONS', 'true')
	monkeypatch.delenv('XINGCHI_STATE_KEY', raising=False)
	with pytest.raises(xc.XingchiError, match='XINGCHI_STATE_KEY'):
		xc.state_store()


def test_cli_failure_has_nonzero_exit_and_safe_output(monkeypatch, capsys, tmp_path):
	monkeypatch.setattr(xc, 'load_dotenv', lambda: None)
	monkeypatch.setenv('XINGCHI_ACCOUNTS', 'PRIVATE_CONFIGURATION')
	monkeypatch.setenv('CHECKIN_LOG_DIR', str(tmp_path / 'logs'))
	monkeypatch.setenv('GITHUB_REPOSITORY', 'owner/checkin')
	monkeypatch.setenv('GITHUB_RUN_ID', '12345')
	assert xc.main(['--no-notify']) == 1
	output = capsys.readouterr().out
	assert 'PRIVATE_CONFIGURATION' not in output
	assert (tmp_path / 'logs' / 'checkin-report.json').exists()
	assert (tmp_path / 'logs' / 'checkin-report.md').exists()
	assert '失败明细日志' in output
	assert 'checkin-logs-xingchi-12345' in output


def test_cli_uses_existing_notification_channel(monkeypatch, store, account, tmp_path):
	from utils.notify import notify

	sent = []
	monkeypatch.setattr(xc, 'load_dotenv', lambda: None)
	monkeypatch.setenv('XINGCHI_ACCOUNTS', '[{"auth_token":"example"}]')
	monkeypatch.setenv('GITHUB_REPOSITORY', 'owner/checkin')
	monkeypatch.setenv('GITHUB_RUN_ID', '12345')
	monkeypatch.setenv('CHECKIN_LOG_DIR', str(tmp_path / 'logs'))
	monkeypatch.setattr(xc, 'state_store', lambda: store)
	monkeypatch.setattr(
		xc,
		'run_accounts',
		lambda *args, **kwargs: [{'name': account['name'], 'status': 'success', 'message': '已确认'}],
	)
	monkeypatch.setattr(notify, 'push_message', lambda *args, **kwargs: sent.append(args))
	assert xc.main([]) == 0
	assert sent[0][0] == '星驰 API 签到'
	assert 'https://github.com/owner/checkin/actions/runs/12345' in sent[0][1]
	assert (tmp_path / 'logs' / 'checkin-report.json').exists()
	assert '失败明细日志' not in sent[0][1]
