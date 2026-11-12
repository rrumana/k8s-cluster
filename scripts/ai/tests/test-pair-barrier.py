#!/usr/bin/env python3
"""Local-only tests for the generation-aware inference rank barrier."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import socket
import threading
import unittest


ROOT = Path(__file__).resolve().parents[3]
MODULE_PATH = ROOT / "cluster/apps/ai/tensorfold/pair_barrier.py"
SPEC = importlib.util.spec_from_file_location("pair_barrier", MODULE_PATH)
assert SPEC and SPEC.loader
pair_barrier = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pair_barrier)

HEAD = "127.0.0.1"
WORKER = "127.0.0.2"


def unused_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind((HEAD, 0))
        return listener.getsockname()[1]


def run_pair(head_generation: str, worker_generation: str, timeout: float = 1.0):
    port = unused_port()
    outcomes: dict[str, BaseException | None] = {}

    def run(name: str, rank: int, generation: str) -> None:
        try:
            pair_barrier.synchronize(
                rank, HEAD, WORKER, generation, timeout=timeout, port=port
            )
        except BaseException as exc:
            outcomes[name] = exc
        else:
            outcomes[name] = None

    head = threading.Thread(target=run, args=("head", 0, head_generation))
    worker = threading.Thread(target=run, args=("worker", 1, worker_generation))
    head.start()
    worker.start()
    head.join(timeout + 1)
    worker.join(timeout + 1)
    return head, worker, outcomes


class PairBarrierTests(unittest.TestCase):
    def test_paired_success(self):
        head, worker, outcomes = run_pair(
            "rollout-7dd9689d", "rollout-7dd9689d"
        )

        self.assertFalse(head.is_alive())
        self.assertFalse(worker.is_alive())
        self.assertIsNone(outcomes["head"])
        self.assertIsNone(outcomes["worker"])

    def test_generation_mismatch_is_rejected_and_bounded(self):
        head, worker, outcomes = run_pair(
            "new-generation", "old-generation", timeout=0.3
        )

        self.assertFalse(head.is_alive())
        self.assertFalse(worker.is_alive())
        self.assertIsInstance(outcomes["head"], TimeoutError)
        self.assertIsInstance(outcomes["worker"], TimeoutError)
        self.assertIn("generation mismatch", str(outcomes["head"]))
        self.assertIn("generation mismatch", str(outcomes["worker"]))

    def test_timeout_without_peer(self):
        with self.assertRaisesRegex(TimeoutError, "rank 0 timed out"):
            pair_barrier.synchronize(
                0,
                HEAD,
                WORKER,
                "unpaired-generation",
                timeout=0.15,
                port=unused_port(),
            )

    def test_matching_peer_can_replace_a_mismatched_peer(self):
        port = unused_port()
        outcomes: dict[str, BaseException | None] = {}

        def run(name: str, rank: int, generation: str, timeout: float) -> None:
            try:
                pair_barrier.synchronize(
                    rank, HEAD, WORKER, generation, timeout=timeout, port=port
                )
            except BaseException as exc:
                outcomes[name] = exc
            else:
                outcomes[name] = None

        head = threading.Thread(
            target=run, args=("head", 0, "current-generation", 1.0)
        )
        stale = threading.Thread(
            target=run, args=("stale", 1, "previous-generation", 0.2)
        )
        head.start()
        stale.start()
        stale.join(1)
        replacement = threading.Thread(
            target=run, args=("replacement", 1, "current-generation", 0.8)
        )
        replacement.start()
        head.join(2)
        replacement.join(2)

        self.assertFalse(head.is_alive())
        self.assertFalse(stale.is_alive())
        self.assertFalse(replacement.is_alive())
        self.assertIsInstance(outcomes["stale"], TimeoutError)
        self.assertIsNone(outcomes["head"])
        self.assertIsNone(outcomes["replacement"])


if __name__ == "__main__":
    unittest.main()
