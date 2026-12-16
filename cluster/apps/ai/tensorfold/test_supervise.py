import unittest

from supervise import MemoryGuard, shard_fits


class MemoryGuardTest(unittest.TestCase):
    def test_sharded_owner_parts_include_round_padding(self):
        self.assertFalse(shard_fits(1048576, 2097152))
        self.assertTrue(shard_fits(1048576, 2101248))
        self.assertTrue(shard_fits(1048576, 4202496))
        self.assertFalse(shard_fits(524288, 1048576))

    def test_emergency_floor_only(self):
        guard = MemoryGuard(floor=1)
        for free, now in [(2.58, 0), (1.01, 5), (1, 10), (.99, 11), (1, 11.25), (.99, 12)]:
            self.assertFalse(guard.sample(free, now))
        self.assertTrue(guard.sample(.99, 12.25))

    def test_recovers_from_prefill_transient(self):
        guard = MemoryGuard()
        self.assertFalse(guard.sample(2.0, 0))
        self.assertFalse(guard.sample(2.0, 3.9))
        self.assertFalse(guard.sample(3.0, 4))
        self.assertFalse(guard.sample(2.0, 5))
        self.assertFalse(guard.sample(2.0, 8.9))
        self.assertTrue(guard.sample(2.0, 9))

    def test_sustained_soft_floor(self):
        guard = MemoryGuard()
        self.assertFalse(guard.sample(2.4, 100))
        self.assertFalse(guard.sample(2.4, 103.99))
        self.assertTrue(guard.sample(2.4, 104))

    def test_two_hard_samples_kill_early(self):
        guard = MemoryGuard()
        self.assertFalse(guard.sample(0.9, 100))
        self.assertTrue(guard.sample(0.9, 100.25))

    def test_hard_sample_must_repeat_consecutively(self):
        guard = MemoryGuard()
        for free, now in [(0.9, 0), (1.1, .25), (.9, .5), (3, .75), (.9, 1)]:
            self.assertFalse(guard.sample(free, now))


if __name__ == '__main__':
    unittest.main()
