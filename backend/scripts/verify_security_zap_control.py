"""Fast regression checks for ZAP failures, credential redaction and lease fencing."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import httpx
from app.config import settings
from app.security_testing import zap
from app.security_testing.credentials import ScanCredentials, cookie_pairs
from pydantic import ValidationError


class API:
    def __init__(self): self.calls = []
    def action(self, component, action, **params):
        self.calls.append((component, action, params))
        return {'scan': '1'}
    def view(self, component, action, **params):
        if action == 'urls': return {'urls': ['https://fixture.test/a', 'https://outside.test/']}
        if action == 'alerts':
            return {'alerts': [{'pluginId': '40012', 'risk': 'High', 'alert': 'XSS', 'url': 'https://fixture.test/a',
                'evidence': '<script>alert(1)</script>', 'solution': '<p>Encode output</p>'}]}
        if action == 'numberOfMessages': return {'numberOfMessages': '4'}
        return {'status': '0'}


class ControlTests(unittest.TestCase):
    def test_optional_header_preserves_user_value(self):
        self.assertEqual(ScanCredentials().headers(), {})
        self.assertEqual(ScanCredentials(auth_header_key='Authorization',auth_header_value='plain-value').headers(), {'Authorization':'plain-value'})
        self.assertEqual(ScanCredentials(auth_header_key='X-Custom-Key',auth_header_value='custom-value').headers(), {'X-Custom-Key':'custom-value'})
        self.assertEqual(ScanCredentials(auth_header_key='Cookie',auth_header_value='session=a').browser_cookies(), [('session','a')])
        for value in [{'auth_header_key':'Authorization'}, {'auth_header_value':'secret'}, {'auth_header_key':'Host','auth_header_value':'secret'}, {'auth_header_key':'Authorization','auth_header_value':'a\nb'}]:
            with self.assertRaises(ValidationError): ScanCredentials(**value)
    def test_cookie_and_token_normalization(self):
        self.assertEqual(cookie_pairs('Cookie: session=abc=123; other=two'), [('session','abc=123'),('other','two')])
        self.assertEqual(ScanCredentials(token='abc').headers(), {'Authorization':'Bearer abc'})
        self.assertEqual(ScanCredentials(token='Bearer abc').headers(), {'Authorization':'Bearer abc'})
        self.assertEqual(ScanCredentials(token='Authorization: Bearer abc').headers(), {'Authorization':'Bearer abc'})
        self.assertEqual(ScanCredentials(token='abc',token_header='access-token').headers(), {'access-token':'abc'})
        self.assertNotIn('private-cookie', repr(ScanCredentials(cookie='session=private-cookie',token='private-token')))
        for supplied in [{'cookie':'session=a\r\nX-Test: bad'}, {'cookie':'session=a; session=b'}, {'token':'a\nb'},
                         {'token_header':'Host'}, {'local_storage':{'token':123}}]:
            with self.assertRaises(ValidationError): ScanCredentials(**supplied)
    def test_localhost_targets_use_host_gateway(self):
        with patch.object(settings, 'security_localhost_host', 'host.docker.internal'):
            for host in ('localhost', '127.0.0.1', '[::1]'):
                self.assertEqual(zap.resolve_target(f'http://{host}:5173/app?a=1#/home'), 'http://host.docker.internal:5173/app?a=1#/home')
            self.assertEqual(zap.resolve_target('https://example.test/app'), 'https://example.test/app')
            scan = zap.ZapScan(API(), 1, 'http://host.docker.internal:5173/app', lambda **_: None, display_target='http://127.0.0.1:5173/app')
            self.assertEqual(scan.safe_url('http://host.docker.internal:5173/next'), 'http://127.0.0.1:5173/next')
    def test_post_api_auth_and_error(self):
        with patch.object(settings, 'security_zap_api_key', 'fixture-api-key'):
            api = zap.ZapAPI()
            def handler(request):
                self.assertEqual(request.headers['x-zap-api-key'], 'fixture-api-key')
                self.assertEqual(request.headers['content-type'], 'application/x-www-form-urlencoded')
                self.assertEqual(request.method, 'POST')
                return httpx.Response(400, json={'code': 'does_not_exist', 'message': 'private details'})
            api.client.close()
            api.client = httpx.Client(base_url='http://zap', transport=httpx.MockTransport(handler), headers={'X-ZAP-API-Key': 'fixture-api-key'})
            with self.assertRaisesRegex(zap.ZapError, 'does_not_exist'):
                api.action('clientSpider', 'scan')
            api.close()

    def test_scope_risk_mapping_and_evidence(self):
        scan = zap.ZapScan(API(), 1, 'https://fixture.test/login', lambda **_: None)
        scan.exclude = r'https://fixture.test/logout.*'
        scan.secrets.add('fixture-secret-credential')
        scan.collect()
        result = scan.report()
        self.assertEqual(result['counts']['high'], 1)
        self.assertEqual(result['pages'], ['https://fixture.test/a'])
        self.assertEqual(result['findings'][0]['evidence'], '<script>alert(1)</script>')
        self.assertEqual(result['findings'][0]['suggestion'].strip(), 'Encode output')
        self.assertNotIn('fixture-secret-credential', scan.safe_url('https://fixture.test/fixture-secret-credential?token=fixture-secret-credential'))
        self.assertNotIn('fixture-secret-credential', scan.clean_text('Bearer fixture-secret-credential', markup=False))

    def test_timeout_is_not_success(self):
        scan = zap.ZapScan(API(), 1, 'https://fixture.test/', lambda **_: None)
        with self.assertRaisesRegex(zap.ZapError, '时间上限'):
            scan._wait('spider', '1', 0, {'label': 'crawl'})

    def test_dynamic_browser_failure_marks_partial(self):
        class BrokenBrowserAPI(API):
            def view(self, component, action, **params):
                if action == 'status': return {'status': '100'}
                if action == 'globalVar': return {'globalVar': 'pending'}
                if action == 'recordsToScan': return {'recordsToScan': '0'}
                return super().view(component, action, **params)
        api = BrokenBrowserAPI()
        scan = zap.ZapScan(api, 1, 'https://fixture.test/', lambda **_: None)
        scan.context_id = '1'; scan.exclude = 'logout'; scan.verification_urls = []
        with patch.object(scan, 'transfer_session'), patch.object(scan, '_policy'):
            result = scan.run(SimpleNamespace(url='https://fixture.test/app'), {})
        self.assertTrue(result['partial'])
        self.assertEqual(result['stages'][1]['status'], 'failed')
        self.assertIn('动态爬虫', result['stages'][1]['error'])

    def test_lost_lease_cannot_clear_another_session(self):
        api = API()
        def heartbeat(**_): pass
        heartbeat.refresh = lambda: False
        scan = zap.ZapScan(api, 1, 'https://fixture.test/', heartbeat)
        scan.close()
        self.assertEqual(api.calls, [])


if __name__ == '__main__': unittest.main(verbosity=2)
