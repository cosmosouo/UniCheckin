import json

from utils.report import artifact_name_from_env, failure_export_hint, run_url_from_env, write_checkin_report


def test_run_url_and_artifact_name_from_env(monkeypatch):
	monkeypatch.setenv('GITHUB_SERVER_URL', 'https://github.com')
	monkeypatch.setenv('GITHUB_REPOSITORY', 'cosmosouo/APIauto-checkin')
	monkeypatch.setenv('GITHUB_RUN_ID', '777')
	monkeypatch.setenv('GITHUB_RUN_ATTEMPT', '1')
	monkeypatch.setenv('CHECKIN_ARTIFACT_NAME', 'checkin-logs-multi')
	assert run_url_from_env() == 'https://github.com/cosmosouo/APIauto-checkin/actions/runs/777'
	assert artifact_name_from_env() == 'checkin-logs-multi-777-1'


def test_write_checkin_report_outputs_json_and_markdown(tmp_path):
	entries = [
		{
			'provider': 'anyrouter',
			'domain': 'https://anyrouter.top',
			'account': '主号',
			'status': 'success',
			'message': '今日已签到',
		},
		{
			'provider': 'omniai',
			'domain': 'https://sub.omniai.cc',
			'account': '备用',
			'status': 'failed',
			'message': '站点未启用签到功能',
		},
	]
	paths = write_checkin_report('多平台签到', entries, run_url='https://example.test/run/1', output_dir=tmp_path)
	payload = json.loads((tmp_path / 'checkin-report.json').read_text(encoding='utf-8'))
	markdown = (tmp_path / 'checkin-report.md').read_text(encoding='utf-8')
	assert payload['total'] == 2 and payload['failed'] == 1
	assert payload['entries'][1]['provider'] == 'omniai'
	assert '失败明细' in markdown and '站点未启用签到功能' in markdown
	assert paths['json'].endswith('checkin-report.json')
	hint = failure_export_hint(entries, report_paths=paths)
	assert 'checkin-report.md' in hint
	assert failure_export_hint([entries[0]], report_paths=paths) == ''


def test_fallback_report_script_writes_report_only_when_missing(tmp_path, monkeypatch):
	from scripts import write_fallback_report

	logs = tmp_path / 'logs'
	monkeypatch.setenv('CHECKIN_LOG_DIR', str(logs))
	monkeypatch.setenv('GITHUB_REPOSITORY', 'cosmosouo/APIauto-checkin')
	monkeypatch.setenv('GITHUB_RUN_ID', '888')
	assert write_fallback_report.main(['--title', '多平台签到', '--status', 'failure', '--step', '多平台签到']) == 0
	payload = json.loads((logs / 'checkin-report.json').read_text(encoding='utf-8'))
	assert payload['failed'] == 1 and payload['entries'][0]['provider'] == 'workflow'
	assert '未完成' in payload['entries'][0]['message']
	assert '失败明细' in (logs / 'checkin-report.md').read_text(encoding='utf-8')

	(logs / 'checkin-report.json').write_text('{"keep": true}', encoding='utf-8')
	assert write_fallback_report.main(['--title', '多平台签到', '--status', 'failure']) == 0
	assert json.loads((logs / 'checkin-report.json').read_text(encoding='utf-8')) == {'keep': True}
