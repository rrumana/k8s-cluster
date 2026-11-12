"""Exercise the patched upstream scheduler's concurrent admission contract.

RFFMPEG_SOURCE points to the pinned upstream checkout with rffmpeg.patch applied.
"""
import importlib.machinery
import multiprocessing as mp
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest

SOURCE = os.environ['RFFMPEG_SOURCE']


def load():
    mod = importlib.machinery.SourceFileLoader('rffmpeg_test', SOURCE).load_module()
    mod.cmd_name = 'ffmpeg'
    mod.run_command = lambda *a, **kw: subprocess.CompletedProcess(a[0], 0, '', '')
    return mod


def reserve(directory, queue, release):
    mod = load()
    config = fixture_config(directory)
    queue.put(mod.reserve_target(config, ['-i', '/movies/input.mkv', '/cache/output.m3u8']))
    release.wait(10)


def fixture_config(directory):
    return dict(state_dir=directory, db_path=directory + '/rffmpeg.db', current_pid=os.getpid(),
                capacity_job=True, ssh_command='/usr/bin/ssh', remote_user='abc', remote_args=[],
                persist_time=0, ffmpeg_command='/usr/lib/jellyfin-ffmpeg/ffmpeg')


class AdmissionTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = self.temp.name
        self.db = self.directory + '/rffmpeg.db'
        with sqlite3.connect(self.db) as c:
            c.executescript('''CREATE TABLE hosts (id INTEGER PRIMARY KEY, servername TEXT,
                hostname TEXT, weight INTEGER, created TEXT);
                CREATE TABLE processes (id INTEGER PRIMARY KEY, host_id INTEGER,
                process_id INTEGER, cmd TEXT);
                CREATE TABLE states (id INTEGER PRIMARY KEY, host_id INTEGER,
                process_id INTEGER, state TEXT);''')
            for i in range(4):
                c.execute('INSERT INTO hosts VALUES (?, ?, ?, 1, "now")', (i+1, f'eva-{i}', f'eva-{i}'))

    def tearDown(self):
        self.temp.cleanup()

    def test_eight_simultaneous_jobs_reserve_two_per_worker(self):
        queue, release = mp.Queue(), mp.Event()
        processes = [mp.Process(target=reserve, args=(self.directory, queue, release)) for _ in range(8)]
        try:
            for p in processes:
                p.start()
            hosts = [queue.get(timeout=10)[1] for _ in processes]
            self.assertEqual({h: hosts.count(h) for h in set(hosts)}, {f'eva-{i}': 2 for i in range(4)})
            mod = load()
            self.assertIsNone(mod.get_target_host(fixture_config(self.directory))[1])
            config = fixture_config(self.directory)
            config['capacity_job'] = False
            self.assertIsNotNone(mod.get_target_host(config)[1])
        finally:
            release.set()
            for p in processes:
                p.join(10)
                self.assertEqual(p.exitcode, 0)

    def test_dead_reservations_are_reclaimed_before_selection(self):
        with sqlite3.connect(self.db) as c:
            for i in range(8):
                c.execute('INSERT INTO processes VALUES (?, ?, 99999999, "ffmpeg -i stale out")', (i+1, i//2+1))
        mod = load()
        selected = mod.reserve_target(fixture_config(self.directory), ['-i', 'new', 'out'])
        self.assertEqual(selected[1], 'eva-0')
        with sqlite3.connect(self.db) as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM processes').fetchone()[0], 1)

    def test_ssh_requires_host_verification_and_no_pty(self):
        cmd = load().generate_ssh_command(fixture_config(self.directory), 'eva-0')
        self.assertIn('StrictHostKeyChecking=yes', cmd)
        self.assertNotIn('UserKnownHostsFile=/dev/null', cmd)
        self.assertIn('-T', cmd)


if __name__ == '__main__':
    unittest.main()
