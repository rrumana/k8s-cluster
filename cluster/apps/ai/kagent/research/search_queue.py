"""Bounded FIFO admission and single-flight sharing for public web searches.

This is process-local and deliberately does not identify or prioritize users.
It never retries provider calls and does not increase their permitted rate.
"""
from collections import deque
from dataclasses import dataclass, field
import threading
import time

from public_fetch import FetchError


@dataclass
class _Job:
    key: object
    users: int = 0
    running: bool = False
    done: bool = False
    result: object = None
    error: BaseException | None = None


class SearchQueue:
    def __init__(self, capacity=14, wait_seconds=35.0, max_inflight=2):
        if capacity < 1 or wait_seconds <= 0 or not 1 <= max_inflight <= capacity:
            raise ValueError('Invalid search queue limits')
        self.capacity = capacity
        self.wait_seconds = wait_seconds
        self.max_inflight = max_inflight
        self._cv = threading.Condition()
        self._queue = deque()
        self._jobs = {}
        self._running = 0
        self._counts = {'admitted': 0, 'coalesced': 0, 'rejected': 0, 'timed_out': 0, 'cache_hit': 0}
        self._wait_seconds = 0.0

    def cache_hit(self):
        with self._cv:
            self._counts['cache_hit'] += 1

    def snapshot(self):
        with self._cv:
            return dict(self._counts), len(self._queue), self._wait_seconds

    def _leave(self, job):
        job.users -= 1
        if job.users == 0:
            if not job.running and not job.done:
                self._queue.remove(job)
            if self._jobs.get(job.key) is job:
                del self._jobs[job.key]
            self._cv.notify_all()

    def run(self, key, factory):
        started = time.monotonic()
        deadline = started + self.wait_seconds
        with self._cv:
            job = self._jobs.get(key)
            if job is None:
                if len(self._jobs) >= self.capacity:
                    self._counts['rejected'] += 1
                    raise FetchError('SERVICE_BUSY', 'Search queue is full; resume after the retry interval', True, 5)
                job = _Job(key)
                self._jobs[key] = job
                self._queue.append(job)
                self._counts['admitted'] += 1
            else:
                self._counts['coalesced'] += 1
            job.users += 1
            while True:
                if job.done:
                    self._wait_seconds += time.monotonic() - started
                    error, result = job.error, job.result
                    self._leave(job)
                    if error is not None:
                        raise error
                    return result
                if not job.running and self._running < self.max_inflight and self._queue[0] is job:
                    self._queue.popleft()
                    self._running += 1
                    job.running = True
                    self._wait_seconds += time.monotonic() - started
                    self._cv.notify_all()
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._counts['timed_out'] += 1
                    self._wait_seconds += time.monotonic() - started
                    self._leave(job)
                    raise FetchError('SERVICE_BUSY', 'Search queue wait expired; resume after the retry interval', True, 5)
                self._cv.wait(remaining)
        try:
            result, error = factory(), None
        except BaseException as exc:
            result, error = None, exc
        with self._cv:
            job.result, job.error, job.done = result, error, True
            job.running = False
            self._running -= 1
            self._leave(job)
            self._cv.notify_all()
        if error is not None:
            raise error
        return result
