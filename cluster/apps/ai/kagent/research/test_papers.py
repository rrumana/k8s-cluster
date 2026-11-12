import datetime
import json
import unittest
import http.client
import threading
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
        papers._CACHE.clear();papers._CACHE_BYTES=0;papers._LAST.clear()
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

class FetchDiagnostics(unittest.TestCase):
    def test_distinct_failure_codes(self):
        for status,expected in [(404,'NOT_FOUND'),(429,'RATE_LIMITED'),(403,'ACCESS_DENIED')]:
            class Response:
                def getheader(self,key,default=''):return '12' if key=='Retry-After'else default
            r=Response();r.status=status
            with patch.object(public_fetch,'resolve_public',return_value='8.8.8.8'),patch.object(public_fetch.PinnedHTTP,'request'),patch.object(public_fetch.PinnedHTTP,'getresponse',return_value=r):
                with self.assertRaises(public_fetch.FetchError) as e:public_fetch.fetch('https://example.com')
                self.assertEqual(e.exception.code,expected)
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
