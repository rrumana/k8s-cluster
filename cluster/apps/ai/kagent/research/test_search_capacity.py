"""Reproducible 14-client local burst against a fake, paced search backend.

This measures admission mechanics only, never real provider quota or throughput.
"""
import concurrent.futures
import statistics
import threading
import time
import unittest
from unittest.mock import patch

import papers
import server
from search_queue import SearchQueue


class SearchCapacityTests(unittest.TestCase):
    def test_fourteen_uncached_simultaneous_clients_with_one_second_pacing(self):
        with papers._LOCK:
            papers._CACHE.clear();papers._CACHE_BYTES=0
        papers._LAST.clear();papers._COOLDOWNS.clear();papers._FAILURES.clear()
        papers._COOLDOWN_CODES.clear();papers._COOLDOWN_ENGINES.clear()
        queue=SearchQueue(capacity=14,wait_seconds=35)
        barrier=threading.Barrier(14);lock=threading.Lock();started=[];active=0;peak=0
        def upstream(query,limit):
            nonlocal active,peak
            with lock:
                active+=1;peak=max(peak,active);started.append(time.monotonic())
            time.sleep(.12)
            with lock:active-=1
            return {'status':'ok','results':[{'source_url':'https://example.org/fixture'}]}
        def client(i):
            barrier.wait();begin=time.monotonic()
            result=server.search(f'isolated fixture {i}',5)
            return time.monotonic()-begin,result
        with patch.object(server,'SEARCH_QUEUE',queue),patch.object(server,'uncached_search',side_effect=upstream),concurrent.futures.ThreadPoolExecutor(max_workers=14) as pool:
            values=list(pool.map(client,range(14)))
        latency=[x[0] for x in values];intervals=[b-a for a,b in zip(started,started[1:])]
        counts,depth,_=queue.snapshot()
        self.assertEqual(len(started),14);self.assertEqual(peak,1)
        self.assertEqual((counts['rejected'],counts['timed_out'],depth),(0,0,0))
        self.assertTrue(all(result['status']=='ok' for _,result in values))
        self.assertTrue(all(interval>=.98 for interval in intervals))
        self.assertLess(max(latency),25)
        print(f'LOCAL FAKE BACKEND: 14 requests, start spacing min={min(intervals):.3f}s, max in-flight={peak}, response mean={statistics.mean(latency):.3f}s, max={max(latency):.3f}s, rejected=0',flush=True)


if __name__=='__main__':unittest.main()
