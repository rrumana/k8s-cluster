"""Local-only search telemetry tests; never contact public providers."""
import http.client
import json
import threading
import unittest
import concurrent.futures
import time
from unittest.mock import patch

import server


class MetricsTests(unittest.TestCase):
    def setUp(self):
        server.ENGINE_BACKOFF.clear(); server.ENGINE_FAILURES.clear(); server.BACKEND_LAST_START=0
        with server.METRICS_LOCK:
            server.ENGINE_EVENTS.clear(); server.SEARCH_RESULTS.clear(); server.BACKEND_BUCKETS.clear()
            server.BACKEND_COUNT = 0; server.BACKEND_SECONDS = 0
        import papers
        with papers._LOCK:
            papers._CACHE.clear(); papers._CACHE_BYTES = 0
        papers._LAST.clear(); papers._COOLDOWNS.clear(); papers._FAILURES.clear()
        papers._COOLDOWN_CODES.clear(); papers._COOLDOWN_ENGINES.clear()

    def test_backend_selection_failure_and_histogram_exclude_query_text(self):
        class Response:
            status = 200
            def read(self, _):
                return json.dumps({'results': [], 'unresponsive_engines': [['duckduckgo', 'parsing error: sensitive-provider-detail']]}).encode()
        with patch.object(server.http.client, 'HTTPConnection') as conn:
            conn.return_value.getresponse.return_value = Response()
            result = server.uncached_search('private-search-fixture')
            self.assertEqual(result['status'], 'partial')
            server.uncached_search('different-private-fixture')
            second_url = conn.return_value.request.call_args_list[1].args[1]
            self.assertNotIn('duckduckgo', second_url)
        output = server.metrics_text()
        self.assertIn('kagent_research_search_engine_events_total{engine="duckduckgo",event="reported_failure",reason="parsing"} 1', output)
        self.assertIn('kagent_research_search_engine_events_total{engine="duckduckgo",event="skipped_backoff",reason="none"} 1', output)
        self.assertIn('kagent_research_search_backend_seconds_count 2', output)
        self.assertIn('kagent_research_search_backend_seconds_bucket{le="+Inf"} 2', output)
        self.assertIn('# TYPE kagent_research_search_backend_seconds histogram', output)
        self.assertNotIn('private-search-fixture', output)
        self.assertNotIn('sensitive-provider-detail', output)

    def test_queued_request_observes_failure_before_its_dispatch(self):
        urls=[];lock=threading.Lock();first_started=threading.Event()
        class Response:
            status=200
            def __init__(self,first):self.first=first
            def read(self,_):
                if self.first:
                    time.sleep(.2)
                    return json.dumps({'results':[], 'unresponsive_engines':[['duckduckgo','CAPTCHA']]}).encode()
                return json.dumps({'results':[], 'unresponsive_engines':[]}).encode()
        class Connection:
            def __init__(self,*args,**kwargs):pass
            def request(self,method,url):
                with lock:
                    self.first=not urls;urls.append(url)
                    if self.first:first_started.set()
            def getresponse(self):return Response(self.first)
            def close(self):pass
        with patch.object(server.http.client,'HTTPConnection',Connection), concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            first=pool.submit(server.search,'first distinct subject')
            self.assertTrue(first_started.wait(2))
            second=pool.submit(server.search,'second distinct subject')
            self.assertEqual(first.result(timeout=3)['status'],'partial')
            self.assertEqual(second.result(timeout=3)['status'],'partial')
        self.assertIn('engines=duckduckgo%2Cgoogle+cse%2Cwikipedia',urls[0])
        self.assertIn('engines=google+cse%2Cwikipedia',urls[1])
        self.assertGreater(server.ENGINE_BACKOFF['duckduckgo'] - time.monotonic(), 86390)

    def test_older_inflight_success_cannot_clear_newer_engine_failure(self):
        urls=[];lock=threading.Lock();first_started=threading.Event()
        class Response:
            status=200
            def __init__(self,first):self.first=first
            def read(self,_):
                time.sleep(1.2 if self.first else .5)
                failures=[['duckduckgo','too many requests']] if self.first else []
                return json.dumps({'results':[], 'unresponsive_engines':failures}).encode()
        class Connection:
            def __init__(self,*args,**kwargs):pass
            def request(self,method,url):
                with lock:
                    self.first=not urls;urls.append(url)
                    if self.first:first_started.set()
            def getresponse(self):return Response(self.first)
            def close(self):pass
        with patch.object(server.http.client,'HTTPConnection',Connection), concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            first=pool.submit(server.search,'first overlap subject')
            self.assertTrue(first_started.wait(2))
            second=pool.submit(server.search,'second overlap subject')
            first.result(timeout=4);second.result(timeout=4)
        self.assertEqual(len(urls),2)
        self.assertIn('engines=duckduckgo%2Cgoogle+cse%2Cwikipedia',urls[1])
        self.assertGreater(server.ENGINE_BACKOFF['duckduckgo'] - time.monotonic(), 3590)

    def test_actual_backend_sends_remain_spaced_if_first_thread_is_delayed(self):
        starts=[]; lock=threading.Lock(); first=threading.Event()
        class Response:
            status=200
            def read(self,_):return b'{"results":[],"unresponsive_engines":[]}'
        class Connection:
            def __init__(self,*args,**kwargs):
                with lock:
                    delay=not first.is_set()
                    first.set()
                if delay:time.sleep(1.2)
            def request(self,method,url):
                with lock:starts.append(time.monotonic())
            def getresponse(self):return Response()
            def close(self):pass
        with patch.object(server.http.client,'HTTPConnection',Connection), concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            a=pool.submit(server.uncached_search,'first delayed request')
            self.assertTrue(first.wait(1))
            b=pool.submit(server.uncached_search,'second immediate request')
            a.result(timeout=4);b.result(timeout=4)
        self.assertEqual(len(starts),2)
        self.assertGreaterEqual(starts[1]-starts[0],.98)

    def test_slow_send_finishes_before_next_spacing_window(self):
        starts=[]; lock=threading.Lock(); first=threading.Event()
        class Response:
            status=200
            def read(self,_):return b'{"results":[],"unresponsive_engines":[]}'
        class Connection:
            def __init__(self,*args,**kwargs):pass
            def request(self,method,url):
                with lock:
                    starts.append(time.monotonic());is_first=len(starts)==1
                if is_first:
                    first.set();time.sleep(1.2)
            def getresponse(self):return Response()
            def close(self):pass
        with patch.object(server.http.client,'HTTPConnection',Connection), concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            a=pool.submit(server.uncached_search,'first slow send')
            self.assertTrue(first.wait(1))
            b=pool.submit(server.uncached_search,'second waiting send')
            a.result(timeout=5);b.result(timeout=5)
        self.assertEqual(len(starts),2)
        self.assertGreaterEqual(starts[1]-starts[0],2.18)

    def test_partial_and_error_are_distinct_result_counters(self):
        service=server.Server(('127.0.0.1',0),server.Handler)
        thread=threading.Thread(target=service.serve_forever,daemon=True);thread.start()
        def invoke():
            conn=http.client.HTTPConnection('127.0.0.1',service.server_port,timeout=3)
            body=json.dumps({'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':'search_public_web','arguments':{'query':'test query'}}})
            try:
                conn.request('POST','/mcp',body,{'Content-Type':'application/json'})
                response=conn.getresponse();response.read();self.assertEqual(response.status,200)
            finally:conn.close()
        try:
            with patch.object(server,'call',side_effect=[{'status':'partial','results':[]}, ValueError('invalid')]):
                invoke();invoke()
            output=server.metrics_text()
            self.assertIn('kagent_research_search_results_total{status="partial_empty"} 1',output)
            self.assertIn('kagent_research_search_results_total{status="error"} 1',output)
        finally:
            service.shutdown();service.server_close();thread.join(timeout=3)

    def test_shutdown_waits_for_an_accepted_reader(self):
        service=server.Server(('127.0.0.1',0),server.Handler)
        thread=threading.Thread(target=service.serve_forever,daemon=True);thread.start()
        entered=threading.Event();release=threading.Event()
        def held_call(name,args):
            entered.set();self.assertTrue(release.wait(3));return {'status':'ok'}
        def invoke():
            conn=http.client.HTTPConnection('127.0.0.1',service.server_port,timeout=4)
            body=json.dumps({'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':'read_document','arguments':{'document_id':'fixture'}}})
            try:
                conn.request('POST','/mcp',body,{'Content-Type':'application/json'})
                response=conn.getresponse();response.read();return response.status
            finally:conn.close()
        try:
            with patch.object(server,'call',side_effect=held_call), concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                request=pool.submit(invoke);self.assertTrue(entered.wait(2))
                service.begin_shutdown()
                self.assertFalse(service.wait_drained(.05))
                release.set();self.assertEqual(request.result(timeout=3),200)
                self.assertTrue(service.wait_drained(2))
        finally:
            release.set();thread.join(timeout=3);service.server_close()


if __name__ == '__main__': unittest.main()
