import http.client
import ipaddress
import unittest
from unittest.mock import patch
import public_fetch as f
import server

class ResearchBoundary(unittest.TestCase):
    def test_private_and_reserved_addresses(self):
        for ip in ['127.0.0.1', '10.96.0.1', '10.44.0.1', '192.168.1.16', '169.254.169.254', '100.64.0.1', '224.0.0.1', '240.0.0.1', '0.0.0.0', '::1', '::ffff:8.8.8.8']:
            with self.subTest(ip=ip), self.assertRaises(ValueError): f.resolve_public(ip, 443)
    def test_mixed_dns_answer_denied(self):
        records = [(2,1,6,'',('93.184.216.34',443)), (2,1,6,'',('127.0.0.1',443))]
        with patch.object(f.socket, 'getaddrinfo', return_value=records), self.assertRaises(ValueError): f.resolve_public('public.example', 443)
    def test_url_validation(self):
        for url in ['https://vault.security.svc', 'https://auth.rcrumana.xyz', 'https://RCRUMANA.XYZ.', 'http://localhost', 'file:///etc/passwd', 'https://user:pass@example.com', 'https://example.com:8443', 'https://example.com/\nheader']:
            with self.subTest(url=url), self.assertRaises(ValueError): f.validate_url(url)
    def test_pin_not_second_dns_lookup(self):
        with patch.object(f.socket, 'create_connection') as create:
            c=f.PinnedHTTP('public.example',80,'93.184.216.34',False)
            c.connect()
            create.assert_called_once_with(('93.184.216.34',80),timeout=6)
    def test_redirect_rechecks_private_destination(self):
        class Response:
            status=302
            def getheader(self, name): return 'http://127.0.0.1/secret'
        with patch.object(f.PinnedHTTP,'request'), patch.object(f.PinnedHTTP,'getresponse',return_value=Response()), patch.object(f,'resolve_public', wraps=f.resolve_public) as resolve:
            with self.assertRaises(ValueError): f.fetch('http://8.8.8.8/')
            self.assertEqual(resolve.call_count, 2)
    def test_no_active_content(self):
        with patch.object(f, 'fetch', return_value={'url':'https://example.com','content_type':'text/html','body':'<title>Title</title><script>secret</script><p>evidence</p>'}):
            value=f.read_public_url('https://example.com')
            self.assertNotIn('secret', value['untrusted_source_text'])
            self.assertIn('evidence', value['untrusted_source_text'])
    def test_tool_allowlist(self):
        for name,args in [('exec',{}),('read_public_url',{'url':'https://example.com','headers':{'Authorization':'x'}}),('search_public_web',{'query':'test','url':'http://vault'})]:
            with self.assertRaises(ValueError):server.call(name,args)
        for args in [{'query':'ok'}, {'query':'normal','limit':True}, {'query':'normal','limit':100}]:
            with self.assertRaises(ValueError):server.search(**args)
    def test_article_body_precedes_navigation(self):
        body='<nav>' + 'navigation ' * 5000 + '</nav><main><p>actual article</p></main>'
        with patch.object(f, 'fetch', return_value={'url':'https://example.com','content_type':'text/html','body':body}):
            value=f.read_public_url('https://example.com')
            self.assertEqual(value['untrusted_source_text'], 'actual article')
            self.assertFalse(value['truncated'])

if __name__=='__main__':unittest.main()
