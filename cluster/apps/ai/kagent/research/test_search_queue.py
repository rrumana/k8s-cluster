"""Local-only queue qualification. No public providers or external calls."""
import concurrent.futures
import http.client
import json
import threading
import time
import unittest
from unittest.mock import patch

import papers
import server
from public_fetch import FetchError
from search_queue import SearchQueue


class SearchQueueTests(unittest.TestCase):
    def setUp(self):
        with papers._LOCK:
            papers._CACHE.clear(); papers._CACHE_BYTES = 0
        papers._LAST.clear(); papers._COOLDOWNS.clear(); papers._FAILURES.clear()
        papers._COOLDOWN_CODES.clear(); papers._COOLDOWN_ENGINES.clear()

    def test_fourteen_distinct_simultaneous_requests_are_bounded_and_complete(self):
        queue = SearchQueue(capacity=14, wait_seconds=5)
        barrier = threading.Barrier(14)
        lock = threading.Lock(); active = 0; peak = 0; starts = []
        def client(i):
            barrier.wait()
            def upstream():
                nonlocal active, peak
                with lock:
                    active += 1; peak = max(peak, active); starts.append(i)
                time.sleep(.01)
                with lock: active -= 1
                return i
            return queue.run(i, upstream)
        with concurrent.futures.ThreadPoolExecutor(max_workers=14) as pool:
            results = list(pool.map(client, range(14)))
        self.assertEqual(sorted(results), list(range(14)))
        self.assertEqual(peak, 2)
        counts, depth, _ = queue.snapshot()
        self.assertEqual((counts['admitted'], counts['rejected'], depth), (14, 0, 0))
        self.assertEqual(len(starts), 14)

    def test_unique_jobs_follow_fifo_admission_order(self):
        queue=SearchQueue(capacity=14,wait_seconds=5,max_inflight=1); release=threading.Event();entered=threading.Event();order=[]
        def client(i):
            def upstream():
                order.append(i)
                if i==0: entered.set();self.assertTrue(release.wait(3))
                return i
            return queue.run(i,upstream)
        with concurrent.futures.ThreadPoolExecutor(max_workers=14) as pool:
            jobs=[pool.submit(client,0)];self.assertTrue(entered.wait(1))
            for i in range(1,14):
                jobs.append(pool.submit(client,i));deadline=time.monotonic()+1
                while queue.snapshot()[0]['admitted']<i+1 and time.monotonic()<deadline:time.sleep(.002)
                self.assertEqual(queue.snapshot()[0]['admitted'],i+1)
            release.set()
            self.assertEqual([job.result(timeout=3) for job in jobs],list(range(14)))
        self.assertEqual(order,list(range(14)))

    def test_search_outage_is_shared_and_propagates_provider_reasons(self):
        queue=SearchQueue(capacity=14,wait_seconds=5);barrier=threading.Barrier(14)
        calls=0;lock=threading.Lock()
        def unavailable():
            nonlocal calls
            with lock:calls+=1
            time.sleep(.02)
            error=FetchError('SEARCH_UNAVAILABLE','fixture outage',True)
            error.unavailable_engines=[{'name':'fixture','reason':'HTTP error'}]
            raise error
        def client(i):
            barrier.wait()
            try:queue.run(i,lambda:papers.cached(('web',f'outage {i}',5),300,'search',unavailable))
            except FetchError as error:return error.detail()
            raise AssertionError('expected outage')
        with patch.object(papers.random,'uniform',return_value=0),concurrent.futures.ThreadPoolExecutor(max_workers=14) as pool:
            results=list(pool.map(client,range(14)))
        self.assertEqual(calls,1)
        self.assertTrue(all(item['code']=='SEARCH_UNAVAILABLE' and item['retryable'] and item['retry_after_seconds']>0 and item['unavailable_engines']==[{'name':'fixture','reason':'HTTP error'}] for item in results))

    def test_duplicate_queries_share_one_inflight_operation(self):
        queue = SearchQueue(capacity=14, wait_seconds=5)
        entered = threading.Event(); release = threading.Event(); barrier = threading.Barrier(14)
        counter = 0; lock = threading.Lock()
        def client(_):
            barrier.wait()
            def upstream():
                nonlocal counter
                with lock: counter += 1
                entered.set(); self.assertTrue(release.wait(3)); return {'status':'ok'}
            return queue.run('same', upstream)
        with concurrent.futures.ThreadPoolExecutor(max_workers=14) as pool:
            futures = [pool.submit(client, i) for i in range(14)]
            self.assertTrue(entered.wait(2))
            deadline = time.monotonic() + 2
            while queue.snapshot()[0]['coalesced'] < 13 and time.monotonic() < deadline: time.sleep(.005)
            release.set()
            self.assertTrue(all(f.result(timeout=3)=={'status':'ok'} for f in futures))
        self.assertEqual(counter, 1)
        self.assertEqual(queue.snapshot()[0]['coalesced'], 13)

    def test_capacity_and_timeout_release_waiters_without_bypassing_the_head(self):
        queue = SearchQueue(capacity=2, wait_seconds=.15, max_inflight=1)
        entered=threading.Event();release=threading.Event()
        def held(): entered.set();release.wait(2);return 'done'
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            leader=pool.submit(queue.run,'leader',held);self.assertTrue(entered.wait(1))
            waiter=pool.submit(queue.run,'waiter',lambda:'unexpected')
            deadline=time.monotonic()+1
            while queue.snapshot()[0]['admitted']<2 and time.monotonic()<deadline:time.sleep(.005)
            with self.assertRaises(FetchError) as full:queue.run('overflow',lambda:'unexpected')
            self.assertEqual((full.exception.code,full.exception.retry_after),('SERVICE_BUSY',5))
            with self.assertRaises(FetchError) as timed:waiter.result(timeout=1)
            self.assertEqual(timed.exception.code,'SERVICE_BUSY')
            release.set();self.assertEqual(leader.result(timeout=1),'done')
        self.assertEqual(queue.run('after',lambda:'recovered'),'recovered')
        counts,depth,_=queue.snapshot();self.assertEqual((counts['rejected'],counts['timed_out'],depth),(1,1,0))

    def test_upstream_rate_limit_shares_cooldown_without_retries(self):
        queue=SearchQueue(capacity=14,wait_seconds=5);barrier=threading.Barrier(14)
        calls=0;lock=threading.Lock()
        def fail():
            nonlocal calls
            with lock:calls+=1
            time.sleep(.02)
            raise FetchError('RATE_LIMITED','fixture limit',True,30)
        def client(i):
            barrier.wait()
            try:queue.run(i,lambda:papers.cached(('web',f'query {i}',5),300,'search',fail))
            except FetchError as error:return error.code,error.retry_after
            raise AssertionError('expected rate limit')
        with patch.object(papers.random,'uniform',return_value=0),concurrent.futures.ThreadPoolExecutor(max_workers=14) as pool:
            results=list(pool.map(client,range(14)))
        self.assertEqual(calls,1)
        self.assertTrue(all(code=='RATE_LIMITED' and delay>0 for code,delay in results))

    def test_search_waiters_do_not_occupy_document_admission(self):
        queue=SearchQueue(capacity=14,wait_seconds=5);release=threading.Event()
        def fake_call(name,args):
            if name=='search_public_web':return queue.run(args['query'],lambda:(release.wait(3) and {'status':'ok'}))
            return {'document':'fixture'}
        service=server.Server(('127.0.0.1',0),server.Handler)
        thread=threading.Thread(target=service.serve_forever,daemon=True);thread.start()
        def invoke(name,args):
            conn=http.client.HTTPConnection('127.0.0.1',service.server_port,timeout=5)
            try:
                body=json.dumps({'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':name,'arguments':args}})
                conn.request('POST','/mcp',body,{'Content-Type':'application/json'})
                response=conn.getresponse();return response.status,json.loads(response.read())
            finally:conn.close()
        try:
            with patch.object(server,'call',side_effect=fake_call),concurrent.futures.ThreadPoolExecutor(max_workers=15) as pool:
                futures=[pool.submit(invoke,'search_public_web',{'query':f'fixture {i}'}) for i in range(14)]
                deadline=time.monotonic()+2
                while queue.snapshot()[0]['admitted']<14 and time.monotonic()<deadline:time.sleep(.01)
                self.assertEqual(queue.snapshot()[0]['admitted'],14)
                start=time.monotonic();status,result=invoke('read_document',{'document_id':'fixture'})
                self.assertEqual(status,200);self.assertFalse(result['result']['isError']);self.assertLess(time.monotonic()-start,1)
                release.set()
                self.assertTrue(all(f.result(timeout=5)[0]==200 for f in futures))
        finally:
            release.set();service.shutdown();service.server_close();thread.join(timeout=3)


if __name__=='__main__':unittest.main()
