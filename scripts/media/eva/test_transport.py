"""Exercise the patched upstream scheduler's concurrent admission contract.

RFFMPEG_SOURCE points to the pinned upstream checkout with rffmpeg.patch applied.
"""
import importlib.machinery
import importlib.util
import multiprocessing as mp
import os
from pathlib import Path
import shlex
import sqlite3
import subprocess
import signal
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

SOURCE = os.environ['RFFMPEG_SOURCE']
worker_spec = importlib.util.spec_from_file_location('eva_worker_test', Path(__file__).with_name('worker.py'))
worker = importlib.util.module_from_spec(worker_spec)
worker_spec.loader.exec_module(worker)


def load():
    loader = importlib.machinery.SourceFileLoader('rffmpeg_test', SOURCE)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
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

    def test_signal_cleanup_unwinds_wait_and_kills_child(self):
        self._signal_contract(signal.SIGTERM)

    def test_killed_wrapper_does_not_leave_ssh_child_running(self):
        self._signal_contract(signal.SIGKILL)

    def _signal_contract(self, sig):
        pidfile = Path(self.directory) / 'child.pid'
        code = '''import importlib.machinery, signal, subprocess, sys
loader=importlib.machinery.SourceFileLoader('target',sys.argv[1])
m=loader.load_module()
signal.signal(signal.SIGTERM,m.terminate_command)
m.run_command([sys.executable,'-c',"import os,time;open("+repr(sys.argv[2])+",'w').write(str(os.getpid()));time.sleep(60)"],subprocess.DEVNULL,subprocess.DEVNULL,subprocess.DEVNULL)
'''
        wrapper = subprocess.Popen([sys.executable, '-c', code, SOURCE, str(pidfile)])
        try:
            for _ in range(100):
                if pidfile.exists() and pidfile.stat().st_size:
                    break
                time.sleep(0.02)
            else:
                self.fail('The child did not start')
            child_pid = int(pidfile.read_text())
            wrapper.send_signal(sig)
            wrapper.wait(timeout=8)
            for _ in range(100):
                status = Path(f'/proc/{child_pid}/status')
                if not status.exists() or 'State:\tZ' in status.read_text():
                    break
                time.sleep(0.02)
            else:
                self.fail('The command child survived its wrapper')
        finally:
            if wrapper.poll() is None:
                wrapper.kill()
                wrapper.wait()


class AttachmentDispatchTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'attachments'
        self.root.mkdir()
        root_patch = patch.object(worker, 'ATTACHMENTS', self.root)
        root_patch.start()
        self.addCleanup(root_patch.stop)
        self.binary = '/usr/lib/jellyfin-ffmpeg/ffmpeg'
        self.arguments = ['-dump_attachment:t', '', '-y', '-i', 'file:/tv/Episode with spaces.mkv', '-t', '0', '-f', 'null', 'null']

    def test_real_dispatch_round_trip_preserves_directory_and_empty_attachment_name(self):
        directory = self.root / "fonts with spaces; 'quoted' $(literal)"
        directory.mkdir()
        mod = load()
        config = fixture_config(self.temp.name)
        config['reserved'] = True
        with patch.object(mod.os, 'getcwd', return_value=str(directory)):
            result = mod.run_remote_command(config, 1, 'eva-0', 'eva-0', 'ffmpeg', self.arguments, mapped_cmd=self.binary)
        ssh = mod.generate_ssh_command(config, 'eva-0')
        command = ' '.join(result.args[len(ssh):])
        args, cwd = worker.parse_command(command)
        self.assertEqual(args, [self.binary] + self.arguments)
        self.assertEqual(cwd, directory)

    def test_rejects_unshared_traversed_symlinked_and_non_directory_targets(self):
        (self.root / 'escape').symlink_to(self.root.parent, target_is_directory=True)
        (self.root / 'file').touch()
        invalid = ['/', '/config', 'relative', str(self.root / '../attachments'), str(self.root / 'escape'), str(self.root / 'file'), str(self.root / 'missing')]
        for directory in invalid:
            with self.subTest(directory=directory), self.assertRaises((ValueError, OSError)):
                worker.parse_command(shlex.join([worker.CWD_PREFIX, directory, self.binary] + self.arguments))

    def test_envelope_never_enables_shells_or_unrelated_commands(self):
        for args in [['/bin/sh', '-c', 'true'], ['/usr/lib/jellyfin-ffmpeg/ffprobe', '-version'], [self.binary, '-version']]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                worker.parse_command(shlex.join([worker.CWD_PREFIX, str(self.root)] + args))
        args, cwd = worker.parse_command(shlex.join([self.binary, '-hwaccels']))
        self.assertEqual(args, [self.binary, '-hwaccels'])
        self.assertIsNone(cwd)


if __name__ == '__main__':
    unittest.main()
