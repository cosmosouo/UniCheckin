"""Public endpoint diagnostics for configured check-in sites (no credentials)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if __package__ in (None, ''):
	sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx

from utils.waf import BROWSER_ACCEPT_LANGUAGE, BROWSER_USER_AGENT, WafError, fetch_acw_cookies, fetch_waf_cookies

BROWSER_HEADERS = {
	'Accept': 'application/json, text/plain, */*',
	'Accept-Language': BROWSER_ACCEPT_LANGUAGE,
	'User-Agent': BROWSER_USER_AGENT,
}

SITES = (
	('agentrouter-org', 'https://agentrouter.org', '/api/status'),
	('agentrouter-direct', 'https://ps.air-outer.com', '/api/status'),
	('anyrouter', 'https://anyrouter.top', '/api/status'),
	('arcabox', 'https://arcabox.org', '/api/v1/settings/public'),
	('omniai', 'https://sub.omniai.cc', '/api/v1/settings/public'),
	('xingchi', 'https://xingchiapi.com', '/'),
)

WAF_TARGETS = (
	('agentrouter-org', 'https://agentrouter.org', '/login', ('acw_tc',), '/api/user/self'),
	('anyrouter', 'https://anyrouter.top', '/sign-in', ('acw_tc', 'cdn_sec_tc', 'acw_sc__v2'), '/api/user/self'),
)


def _diagnose_public() -> None:
	for name, domain, path in SITES:
		try:
			with httpx.Client(
				timeout=httpx.Timeout(15.0, connect=8.0), follow_redirects=False, trust_env=False
			) as client:
				response = client.get(domain + path, headers=BROWSER_HEADERS)
			media = response.headers.get('content-type', '').split(';', 1)[0].strip().lower()
			if 'html' in media and 'arg1' in response.text:
				try:
					cookies = fetch_acw_cookies(domain + path, ('acw_tc',), use_proxy=False)
				except WafError as error:
					print(f'[诊断] {name} ({domain}{path}): WAF 挑战，求解失败 ({error})')
					continue
				with httpx.Client(
					timeout=httpx.Timeout(15.0, connect=8.0), follow_redirects=False, trust_env=False
				) as client:
					client.cookies.update(cookies)
					response = client.get(domain + path, headers=BROWSER_HEADERS)
				media = response.headers.get('content-type', '').split(';', 1)[0].strip().lower()
			snippet = response.text[:600].replace('\n', ' ').strip()
			detail = ''
			if 'json' in media:
				try:
					payload = response.json()
					if isinstance(payload, dict) and isinstance(payload.get('data'), dict):
						data = payload['data']
						keys = {
							key: data[key]
							for key in (
								'system_name',
								'version',
								'checkin_enabled',
								'quota_per_unit',
								'turnstile_enabled',
								'totp_enabled',
								'registration_enabled',
							)
							if key in data
						}
						if keys:
							detail = ' ' + json.dumps(keys, ensure_ascii=False)
				except ValueError:
					pass
			print(f'[诊断] {name} ({domain}{path}): HTTP {response.status_code} {media}{detail}')
			if (response.status_code != 200 or 'html' in media) and snippet:
				print(f'  响应片段: {snippet}')
			if 'aliyun_waf_aa' in response.text or 'aliyunCaptcha' in response.text:
				print(
					'  提示: 检测到阿里云滑块验证；GitHub 托管 Runner 直连被拦截，请为 AgentRouter 配置代理 Secrets 或使用自托管 Runner。'
				)
		except httpx.RequestError as error:
			print(f'[诊断] {name} ({domain}{path}): 请求失败 ({type(error).__name__})')


def _diagnose_waf() -> None:
	for name, domain, login_path, cookie_names, check_path in WAF_TARGETS:
		try:
			cookies = fetch_waf_cookies(domain + login_path, cookie_names)
		except WafError as error:
			print(f'[WAF 诊断] {name}: {error}')
			continue
		print(f'[WAF 诊断] {name}: 已获取 {len(cookies)} 个 WAF Cookie（{", ".join(sorted(cookies))}）')
		try:
			with httpx.Client(
				timeout=httpx.Timeout(15.0, connect=8.0), follow_redirects=False, trust_env=False
			) as client:
				client.cookies.update(cookies)
				response = client.get(
					domain + check_path,
					headers={'Accept': 'application/json', 'Origin': domain, 'Referer': f'{domain}/'},
				)
			media = response.headers.get('content-type', '').split(';', 1)[0].strip().lower()
			print(f'[WAF 诊断] {name}: {check_path} -> HTTP {response.status_code} {media}')
			if 'json' in media:
				print(f'  响应片段: {response.text[:160]}')
		except httpx.RequestError as error:
			print(f'[WAF 诊断] {name}: 携带 Cookie 请求失败 ({type(error).__name__})')


def main(argv: list[str] | None = None) -> int:
	parser = argparse.ArgumentParser(description='目标签到站点公开接口与 WAF 诊断')
	parser.add_argument('--waf', action='store_true', help='额外测试 CloakBrowser 获取 WAF Cookie 后的访问效果')
	args = parser.parse_args(argv)
	_diagnose_public()
	if args.waf:
		_diagnose_waf()
	return 0


if __name__ == '__main__':
	raise SystemExit(main())
