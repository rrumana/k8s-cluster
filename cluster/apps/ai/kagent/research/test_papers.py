import datetime
import json
import unittest
import http.client
import threading
import concurrent.futures
from unittest.mock import patch
from zoneinfo import ZoneInfo
import papers
import public_fetch
import server

NOW = datetime.datetime(2026,11,10,22,0,tzinfo=ZoneInfo('America/Los_Angeles'))
def entry(identifier, published, updated='2026-11-10T00:00:00Z'):
    return f'<entry><id>http://arxiv.org/abs/{identifier}</id><title>Example primary paper</title><published>{published}</published><updated>{updated}</updated><summary>Primary abstract evidence.</summary><author><name>A. Researcher</name></author><category term="cs.LG"/></entry>'
def feed(*entries):
    return '<feed xmlns="http://www.w3.org/2005/Atom">'+''.join(entries)+'</feed>'

class PaperTools(unittest.TestCase):
    def setUp(self):
        self.clock=patch.object(papers,'now',return_value=NOW);self.clock.start()
        papers._CACHE.clear();papers._CACHE_BYTES=0;papers._LAST.clear();papers._COOLDOWNS.clear();papers._FAILURES.clear();papers._COOLDOWN_CODES.clear();papers._COOLDOWN_ENGINES.clear()
        server.ENGINE_BACKOFF.clear();server.ENGINE_FAILURES.clear();server.BACKEND_LAST_START=0
        public_fetch._NEGATIVE.clear()
    def tearDown(self):self.clock.stop()
    def test_six_calendar_months_and_leap_day(self):
        self.assertEqual(papers.recent_window(),(datetime.date(2026,5,10),datetime.date(2026,11,10)))
        with patch.object(papers,'now',return_value=datetime.datetime(2024,8,31,tzinfo=NOW.tzinfo)):
            self.assertEqual(papers.recent_window()[0],datetime.date(2024,2,29))
        self.assertEqual(server.call('research_context',{'topic_kind':'ml_papers'})['recent_papers_default']['months'],6)
    def test_original_date_excludes_old_paper_with_recent_revision(self):
        body=feed(entry('2501.12345v3','2025-01-01T00:00:00Z'),entry('2611.12345v1','2026-11-11T03:00:00Z'))
        with patch.object(papers,'fetch',return_value={'body':body}),patch.object(papers.time,'sleep'):
            result=server.call('search_papers',{'query':'cat:cs.LG'})
        self.assertEqual([x['canonical_id']for x in result['papers']],['2611.12345'])
        self.assertEqual(result['papers'][0]['reading_level'],'discovery_only')
        self.assertIn('submittedDate',result['source_url'])
    def test_primary_metadata_preserves_the_publisher_doi_alias(self):
        xml=entry('2611.12345v1','2026-11-10T01:00:00Z').replace('</entry>','<arxiv:doi xmlns:arxiv="http://arxiv.org/schemas/atom">10.1234/example</arxiv:doi></entry>')
        self.assertEqual(papers.parse_feed(feed(xml))[0]['doi'],'10.1234/example')
    def test_primary_batch_reports_missing_and_deduplicates(self):
        with patch.object(papers,'fetch',return_value={'body':feed(entry('2611.12345v1','2026-11-10T01:00:00Z'))}):
            value=papers.get_papers(['2611.12345','2611.12345','2611.99999'])
        self.assertEqual(value['unique_papers'],1);self.assertEqual(value['missing_ids'],['2611.99999'])
    def test_cache_suppresses_repeated_provider_request(self):
        with patch.object(papers,'fetch',return_value={'body':feed()}) as fetch:
            papers.get_papers(['2611.12345']);papers.get_papers(['2611.12345'])
            self.assertEqual(fetch.call_count,1)
    def test_identifiers_cannot_select_arbitrary_hosts(self):
        for identifier in ['http://vault.security.svc','../../etc/passwd','2611.12345?url=http://localhost','2611.12345/secret']:
            with self.subTest(identifier=identifier),self.assertRaises(ValueError):papers.get_papers([identifier])
    def test_date_validation(self):
        for after,before in [('2025-01-01','2026-11-11'),('2026-11-10','2026-01-01'),('20261101',None),(False,None)]:
            with self.assertRaises(ValueError):papers.dates(after,before)
    def test_reader_reports_excerpt_and_continuation(self):
        body='<nav>skip menu</nav><article>'+'Useful evidence. '*400+'</article>'
        with patch.object(papers,'fetch',return_value={'url':'https://arxiv.org/html/2611.12345v1','body':body}):
            result=papers.read_paper('2611.12345v1',max_chars=1000)
            tail=papers.read_paper('2611.12345v1',offset=result['next_offset'],max_chars=24000)
        self.assertFalse(result['coverage']['complete_document_returned'])
        self.assertNotIn('skip menu',result['untrusted_source_text'])
        self.assertIsNone(tail['next_offset']);self.assertEqual(result['content_sha256'],tail['content_sha256'])
    def test_feed_refuses_dtd_and_error_entries(self):
        for body in ['<!DOCTYPE feed><feed/>',feed(entry('error','2026-11-10T00:00:00Z')),'not XML']:
            with self.assertRaises(public_fetch.FetchError):papers.parse_feed(body)
    def test_hf_discovery_is_not_primary_verification(self):
        data=[{'paper':{'id':'2611.12345','title':'Candidate','summary':'Community summary'}}]
        with patch.object(papers,'fetch',return_value={'body':json.dumps(data)}):r=papers.trending_papers()
        self.assertEqual(r['papers'][0]['reading_level'],'discovery_only')
    def test_cache_byte_limit(self):
        with patch.object(papers,'CACHE_BYTES',2000),patch.object(papers.time,'sleep'):
            for i in range(6):papers.cached(str(i),100,'web',lambda:'x'*1000)
        self.assertLessEqual(papers._CACHE_BYTES,2000)
    def test_partial_search_results_remain_usable(self):
        class Response:
            status=200
            def read(self,_):return json.dumps({'results':[{'url':'https://arxiv.org/abs/2611.12345','title':'Paper'}],'unresponsive_engines':[['brave','too many requests']]}).encode()
        with patch.object(server.http.client,'HTTPConnection') as connection:
            connection.return_value.getresponse.return_value=Response();r=server.search('recent papers')
        self.assertEqual(r['status'],'partial');self.assertEqual(len(r['results']),1)

    def test_unavailable_search_is_retryable_and_does_not_become_empty(self):
        class Response:
            status = 200
            def read(self, _): return json.dumps({'results':[], 'unresponsive_engines':[['duckduckgo','rate limited'],['google cse','blocked'],['wikipedia','blocked']]}).encode()
        with patch.object(server.http.client, 'HTTPConnection') as connection, patch.object(papers.random, 'uniform', return_value=0):
            connection.return_value.getresponse.return_value = Response()
            with self.assertRaises(public_fetch.FetchError) as first: server.search('rare subject')
            with self.assertRaises(public_fetch.FetchError) as second: server.search('another query')
            self.assertEqual(connection.call_count, 1)
            for error in (first.exception, second.exception):
                self.assertEqual(error.code, 'SEARCH_UNAVAILABLE')
                self.assertGreater(error.retry_after, 0)
                self.assertEqual(error.detail()['unavailable_engines'], [{'name':'duckduckgo','reason':'rate limited'},{'name':'google cse','reason':'blocked'},{'name':'wikipedia','reason':'blocked'}])
                self.assertIn('do not guess URLs',error.detail()['advice'])
                self.assertGreaterEqual(error.retry_after,30)
    def test_search_backoff_grows_and_retains_bounded_reasons(self):
        clock=[100.0]
        class Response:
            status=200
            def read(self,_): return json.dumps({'results':[], 'unresponsive_engines':[['duckduckgo','CAPTCHA '+('x'*500)],['google cse','blocked'],['wikipedia','blocked']]}).encode()
        with patch.object(papers.time,'monotonic',side_effect=lambda:clock[0]), patch.object(papers.time,'sleep'), patch.object(papers.random,'uniform',return_value=0), patch.object(server.http.client,'HTTPConnection') as conn:
            conn.return_value.getresponse.return_value=Response()
            for expected in (30,60,120,240,480,900):
                with self.assertRaises(public_fetch.FetchError) as first: server.search('test query')
                self.assertEqual(first.exception.retry_after,expected)
                self.assertEqual(len(first.exception.detail()['unavailable_engines'][0]['reason']),160)
                with self.assertRaises(public_fetch.FetchError) as again: server.search('different query')
                self.assertGreaterEqual(again.exception.retry_after,expected)
                self.assertEqual(again.exception.detail()['unavailable_engines'],first.exception.detail()['unavailable_engines'])
                clock[0]+=expected+1
            self.assertEqual(conn.call_count,6)
    def test_empty_partial_does_not_globally_block_healthy_providers(self):
        class Response:
            status=200
            def read(self,_):return json.dumps({'results':[], 'unresponsive_engines':[['duckduckgo','parsing error']]}).encode()
        with patch.object(server.http.client,'HTTPConnection') as conn, patch.object(papers.time,'sleep'):
            conn.return_value.getresponse.return_value=Response()
            for query in ('narrow first query','different followup query'):
                result=server.search(query)
                self.assertEqual(result['status'],'partial')
                self.assertEqual(result['results'],[])
                self.assertTrue(any(item[0] == 'duckduckgo' for item in result['unavailable_engines']))
                self.assertIn('do not establish full search coverage',result['notice'])
            self.assertEqual(conn.call_count,2)
            requested = conn.return_value.request.call_args_list[1].args[1]
            self.assertIn('engines=google+cse%2Cwikipedia', requested)
            self.assertNotIn('categories=', requested)
    def test_search_bangs_cannot_override_engine_backoff(self):
        for query in ('safe !duckduckgo terms', '!!duckduckgo secret', 'terms <60 extra'):
            with self.subTest(query=query), self.assertRaises(ValueError):
                server.uncached_search(query)
    def test_retry_after_parsing_handles_dates_and_large_values(self):
        parse=public_fetch.retry_after_seconds
        self.assertEqual(parse('9'*10000),2**31-1)
        self.assertEqual(parse('0'*10000+'42'),42)
        self.assertEqual(parse('86400'),86400)
        future=datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(hours=3)
        self.assertGreater(parse(future.strftime('%a, %d %b %Y %H:%M:%S GMT')),10790)
        self.assertEqual(parse('0'),0)
        self.assertEqual(parse('Wed, 21 Oct 2015 07:28:00 GMT'),0)
        for invalid in ('not a date', '', None, 'Wed, 99 Oct 2015 07:28:00 GMT', 'Wed, 21 Oct 2015 07:28:00'):
            with self.subTest(invalid=invalid): self.assertIsNone(parse(invalid))
    def test_retry_after_and_successful_page_cache_survive_search_outage(self):
        class Response:
            status = 429
            def getheader(self, key, default=''): return '47' if key == 'Retry-After' else default
        papers.cached(('page','https://cached.example/page'),300,'web',lambda:{'text':'previously cached'})
        with patch.object(server.http.client, 'HTTPConnection') as conn, patch.object(papers.random,'uniform',return_value=0):
            conn.return_value.getresponse.return_value=Response()
            with self.assertRaises(public_fetch.FetchError) as first: server.search('query terms')
            self.assertGreaterEqual(first.exception.retry_after,47)
            with self.assertRaises(public_fetch.FetchError) as second: server.search('other terms')
            self.assertGreaterEqual(second.exception.retry_after,46)
            value=papers.cached(('page','https://example.com/path'),300,'web',lambda:{'text':'usable'})
            self.assertEqual(value['text'],'usable')
            self.assertEqual(papers.cached(('page','https://cached.example/page'),300,'web',lambda:self.fail('cache missed'))['text'],'previously cached')
    def test_search_honors_day_long_server_retry_after(self):
        class Response:
            status=429
            def getheader(self,key,default=''):return '86400' if key=='Retry-After' else default
        with patch.object(server.http.client,'HTTPConnection') as conn, patch.object(papers.random,'uniform',return_value=0):
            conn.return_value.getresponse.return_value=Response()
            with self.assertRaises(public_fetch.FetchError) as first: server.search('long cooldown')
            with self.assertRaises(public_fetch.FetchError) as second: server.search('another query')
            self.assertEqual(first.exception.retry_after,86400)
            self.assertGreaterEqual(second.exception.retry_after,86399)
            self.assertEqual(conn.call_count,1)
    def test_partial_result_remains_cached_for_full_lifetime(self):
        clock=[100.0]
        with patch.object(papers.time,'monotonic',side_effect=lambda:clock[0]), patch.object(papers.time,'sleep'):
            make=unittest.mock.Mock(return_value={'status':'partial','results':[{'source_url':'https://example.com'}]})
            self.assertEqual(papers.cached(('web','subject',5),300,'search',make)['status'],'partial')
            clock[0]+=299; papers.cached(('web','subject',5),300,'search',make)
            self.assertEqual(make.call_count,1)
            clock[0]+=2; papers.cached(('web','subject',5),300,'search',make)
            self.assertEqual(make.call_count,2)
    def test_duplicate_concurrent_search_is_coalesced(self):
        started=threading.Event();release=threading.Event();calls=[]
        def fetch():
            calls.append(1);started.set();release.wait(1);return {'status':'ok','results':[]}
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            first=pool.submit(papers.cached,('web','same',5),300,'search',fetch)
            self.assertTrue(started.wait(1))
            second=pool.submit(papers.cached,('web','same',5),300,'search',fetch)
            release.set(); self.assertEqual(first.result(),second.result())
        self.assertEqual(len(calls),1)

    def test_distinct_host_page_fetches_do_not_share_one_gate(self):
        hosts = [f'example{i}.org' for i in range(100)]
        first = hosts[0]
        first_stripe = papers.hashlib.sha256(first.encode()).digest()[0] % 16
        second = next(h for h in hosts[1:] if papers.hashlib.sha256(h.encode()).digest()[0] % 16 != first_stripe)
        started=threading.Event();release=threading.Event()
        def slow():
            started.set();release.wait(2);return 'first'
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            pending=pool.submit(papers.cached,('document','https://'+first+'/'),300,'web',slow)
            self.assertTrue(started.wait(1))
            other=pool.submit(papers.cached,('document','https://'+second+'/'),300,'web',lambda:'second')
            try: self.assertEqual(other.result(timeout=0.5),'second')
            finally: release.set()
            self.assertEqual(pending.result(),'first')

class FetchDiagnostics(unittest.TestCase):
    def setUp(self): public_fetch._NEGATIVE.clear()
    def test_distinct_failure_codes(self):
        for status,expected in [(404,'NOT_FOUND'),(429,'RATE_LIMITED'),(403,'ACCESS_DENIED')]:
            public_fetch._NEGATIVE.clear()
            class Response:
                def getheader(self,key,default=''):return '12' if key=='Retry-After'else default
            r=Response();r.status=status
            with patch.object(public_fetch,'resolve_public',return_value='8.8.8.8'),patch.object(public_fetch.PinnedHTTP,'request'),patch.object(public_fetch.PinnedHTTP,'getresponse',return_value=r):
                with self.assertRaises(public_fetch.FetchError) as e:public_fetch.fetch('https://example.com')
                self.assertEqual(e.exception.code,expected)
    def test_missing_page_is_cached_only_for_exact_url(self):
        class Response:
            status=404
            def getheader(self,key,default=''): return default
        with patch.object(public_fetch,'resolve_public',return_value='8.8.8.8'), patch.object(public_fetch.PinnedHTTP,'request') as send, patch.object(public_fetch.PinnedHTTP,'getresponse',return_value=Response()), patch.object(public_fetch.random,'uniform',return_value=0):
            for _ in range(2):
                with self.assertRaises(public_fetch.FetchError) as error: public_fetch.fetch('https://example.com/missing')
                self.assertEqual(error.exception.code,'NOT_FOUND')
                self.assertIn('do not guess',error.exception.detail()['advice'])
                self.assertGreater(error.exception.retry_after,0)
            self.assertEqual(send.call_count,1)
            with self.assertRaises(public_fetch.FetchError): public_fetch.fetch('https://example.com/other')
            self.assertEqual(send.call_count,2)
    def test_rate_limit_is_bounded_to_origin_and_honors_retry_after(self):
        class Response:
            status=429
            def getheader(self,key,default=''): return '86400' if key == 'Retry-After' else default
        with patch.object(public_fetch,'resolve_public',return_value='8.8.8.8'), patch.object(public_fetch.PinnedHTTP,'request') as send, patch.object(public_fetch.PinnedHTTP,'getresponse',return_value=Response()), patch.object(public_fetch.random,'uniform',return_value=0):
            with self.assertRaises(public_fetch.FetchError) as first: public_fetch.fetch('https://example.com/a')
            with self.assertRaises(public_fetch.FetchError) as second: public_fetch.fetch('https://example.com/b')
            self.assertEqual(first.exception.retry_after,86400); self.assertGreaterEqual(second.exception.retry_after,86399)
            self.assertEqual(send.call_count,1)
            with self.assertRaises(public_fetch.FetchError): public_fetch.fetch('https://another.example/b')
            self.assertEqual(send.call_count,2)
    def test_network_failure_is_bounded_and_expires(self):
        clock=[100.0]
        with patch.object(public_fetch.time,'monotonic',side_effect=lambda:clock[0]), patch.object(public_fetch.random,'uniform',return_value=0), patch.object(public_fetch,'resolve_public',side_effect=OSError('dns failed')) as lookup:
            with self.assertRaises(public_fetch.FetchError) as first: public_fetch.fetch('https://example.com/a')
            with self.assertRaises(public_fetch.FetchError) as second: public_fetch.fetch('https://example.com/b')
            self.assertEqual(first.exception.code,'NETWORK_ERROR')
            self.assertEqual(second.exception.code,'NETWORK_ERROR')
            self.assertEqual(lookup.call_count,1)
            clock[0]+=11
            with self.assertRaises(public_fetch.FetchError): public_fetch.fetch('https://example.com/a')
            self.assertEqual(lookup.call_count,2)
    def test_body_limit_has_distinct_error(self):
        class Response:
            status=200
            def getheader(self,key,default=''):return 'text/plain' if key=='Content-Type'else default
            def read1(self,n):return b'x'*n
        with patch.object(public_fetch,'resolve_public',return_value='8.8.8.8'),patch.object(public_fetch.PinnedHTTP,'request'),patch.object(public_fetch.PinnedHTTP,'getresponse',return_value=Response()):
            with self.assertRaises(public_fetch.FetchError) as e:public_fetch.fetch('https://example.com',max_bytes=10)
            self.assertEqual(e.exception.code,'BODY_TOO_LARGE')

class MCPDiagnostics(unittest.TestCase):
    def test_error_code_survives_mcp_wire_response(self):
        service=server.Server(('127.0.0.1',0),server.Handler)
        thread=threading.Thread(target=service.serve_forever,daemon=True);thread.start()
        try:
            with patch.object(server,'call',side_effect=public_fetch.FetchError('BODY_TOO_LARGE','Use the provider API',False)):
                conn=http.client.HTTPConnection('127.0.0.1',service.server_port,timeout=3)
                conn.request('POST','/mcp',json.dumps({'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':'read_public_url','arguments':{'url':'https://example.com'}}}),{'Content-Type':'application/json'})
                response=conn.getresponse();body=json.loads(response.read());conn.close()
                self.assertTrue(body['result']['isError'])
                self.assertEqual(body['result']['structuredContent']['error']['code'],'BODY_TOO_LARGE')
                self.assertFalse(body['result']['structuredContent']['error']['retryable'])
        finally:
            service.shutdown();service.server_close();thread.join(timeout=3)

if __name__=='__main__':unittest.main()
