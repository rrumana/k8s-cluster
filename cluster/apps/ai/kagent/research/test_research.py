import http.client
import ipaddress
import socket
import unittest
from unittest.mock import patch
import public_fetch as f
import server

class ResearchBoundary(unittest.TestCase):
    def setUp(self):
        with f._NEGATIVE_LOCK: f._NEGATIVE.clear()

    def tearDown(self):
        with f._NEGATIVE_LOCK: f._NEGATIVE.clear()

    def test_no_ipv4_is_cached_across_scheme_and_path_then_recovers(self):
        clock=[1000.0]
        missing=socket.gaierror(socket.EAI_NONAME, 'resolver detail must not leak')
        records=[(socket.AF_INET,socket.SOCK_STREAM,6,'',('93.184.216.34',443))]
        class Response:
            status=200
            def __init__(self):self.chunks=[b'evidence',b'']
            def getheader(self,name,default=None):return 'text/plain' if name=='Content-Type' else default
            def read1(self,_):return self.chunks.pop(0)
        with patch.object(f.time,'monotonic',side_effect=lambda:clock[0]), patch.object(f.random,'uniform',return_value=0), patch.object(f.socket,'getaddrinfo',side_effect=[missing,records]) as resolve, patch.object(f.PinnedHTTP,'request'), patch.object(f.PinnedHTTP,'getresponse',side_effect=lambda:Response()), patch.object(f.PinnedHTTP,'abort'):
            with self.assertRaises(f.FetchError) as first:f.fetch('http://example.com/one')
            with self.assertRaises(f.FetchError) as cached:f.fetch('https://EXAMPLE.com./other')
            self.assertEqual(resolve.call_count,1)
            self.assertEqual(first.exception.code,'DNS_NO_IPV4')
            self.assertEqual(cached.exception.code,'DNS_NO_IPV4')
            self.assertTrue(cached.exception.retryable)
            self.assertEqual(cached.exception.retry_after,120)
            detail=cached.exception.detail()
            self.assertIn('no IPv4 address',detail['message'])
            self.assertIn('another observed source',detail['advice'])
            self.assertNotIn('resolver detail',str(detail))
            clock[0]+=121
            self.assertEqual(f.fetch('https://example.com/other')['body'],'evidence')
            self.assertEqual(resolve.call_count,2)

    def test_empty_or_nodata_dns_results_have_specific_error(self):
        errors=[[],socket.gaierror(getattr(socket,'EAI_NODATA',socket.EAI_NONAME),'no address')]
        for result in errors:
            with self.subTest(kind=type(result).__name__):
                with f._NEGATIVE_LOCK:f._NEGATIVE.clear()
                resolver=patch.object(f.socket,'getaddrinfo',side_effect=result if isinstance(result,Exception) else None,return_value=result if isinstance(result,list) else None)
                with resolver, self.assertRaises(f.FetchError) as error:f.fetch('https://missing.example/a')
                self.assertEqual(error.exception.code,'DNS_NO_IPV4')

    def test_temporary_dns_failure_is_not_cached_across_schemes(self):
        with patch.object(f.socket,'getaddrinfo',side_effect=socket.gaierror(socket.EAI_AGAIN,'temporary')) as resolve:
            for url in ('http://example.com/a','https://example.com/b'):
                with self.assertRaises(f.FetchError) as error:f.fetch(url)
                self.assertEqual(error.exception.code,'NETWORK_ERROR')
            self.assertEqual(resolve.call_count,2)

    def test_negative_hostname_cache_does_not_hide_unrelated_or_private_hosts(self):
        def lookup(host,port,*_):
            if host=='missing.example.':raise socket.gaierror(socket.EAI_NONAME,'missing')
            return [(socket.AF_INET,socket.SOCK_STREAM,6,'',('127.0.0.1',port))]
        with patch.object(f.socket,'getaddrinfo',side_effect=lookup) as resolve:
            with self.assertRaises(f.FetchError):f.fetch('http://missing.example/a')
            with self.assertRaisesRegex(ValueError,'private or reserved'):f.fetch('https://other.example/')
            with self.assertRaises(ValueError):f.fetch('https://user:password@missing.example/')
            self.assertEqual(resolve.call_count,2)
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
