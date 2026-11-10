"""Offline safety/sequencing tests for the dated Ceph maintenance workflow."""
import copy
import importlib.util
import io
import os
import stat
from types import SimpleNamespace
import json
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'cluster/platform/base/storage/rook-ceph/maintenance/2026-11-10/maintenance.py'
spec = importlib.util.spec_from_file_location('maintenance', SCRIPT)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
SINCE = m.stamp('2026-11-10T00:00:00+0000')


def fixture():
    status = dict(fsid=m.FSID, health=dict(status='HEALTH_WARN', checks={'BLUESTORE_SLOW_OP_ALERT': {}}),
                  quorum=[0, 1, 2], mgrmap={'available': True}, pgmap={'pgs_by_state': []})
    pgs = [dict(pgid='1.0', state='active+clean', last_deep_scrub_stamp='2026-11-09T00:00:00+0000', stat_sum={}, acting_primary=0)]
    osdmap = dict(pools=[dict(pool_name='data', pg_num=32, pg_num_target=32, pg_placement_num=32, pg_placement_num_target=32)], flags='', osds=[dict(osd=i, up=1, **{'in': 1}, state=['up'], uuid='uuid-' + str(i)) for i in range(15)])
    return status, pgs, osdmap


def deployment():
    pod = {
        'nodeSelector': {'kubernetes.io/hostname': 'eva-1'},
        'containers': [{'name': 'osd', 'image': 'quay.io/ceph/ceph:v20.2.5', 'command': ['ceph-osd'], 'env': [
            {'name': 'ROOK_OSD_ID', 'value': '0'}, {'name': 'ROOK_OSD_UUID', 'value': 'uuid-0'}]}],
        'initContainers': [{
            'name': 'expand-bluefs', 'command': ['ceph-bluestore-tool'],
            'args': ['bluefs-bdev-expand', '--path', '/var/lib/ceph/osd/ceph-0'],
            'image': 'quay.io/ceph/ceph:v20.2.5', 'volumeMounts': [{'name': 'devices'}],
            'securityContext': {'privileged': True}}],
    }
    return {
        'metadata': {'uid': 'dep-uid', 'resourceVersion': '1', 'name': 'rook-ceph-osd-0', 'labels': {},
                     'ownerReferences': [{'kind': 'CephCluster', 'name': 'rook-ceph', 'controller': True}]},
        'spec': {'replicas': 1, 'strategy': {'type': 'Recreate'}, 'template': {'spec': pod}},
    }


class Safety(unittest.TestCase):
    def test_real_ceph_compact_offset_timestamp(self):
        # This exact wire value failed in the image's Python 3.9.25 runtime.
        self.assertEqual(m.stamp('2026-11-09T07:18:51.462900+0000'), 1794208731.4629)

    def test_supported_timezone_formats_are_equivalent(self):
        values = ['2026-11-10T00:00:00+0000', '2026-11-10T00:00:00+00:00',
                  '2026-11-10T00:00:00Z', '2026-11-09T16:00:00-0800',
                  '2026-11-09T16:00:00-08:00', '2026-11-10T02:30:00+0230']
        self.assertTrue(all(m.stamp(value) == SINCE for value in values))

    def test_fractional_precision_and_epoch(self):
        for fraction in ['1', '123', '123456']:
            self.assertAlmostEqual(m.stamp('2026-11-10T00:00:00.' + fraction + '+0000') - SINCE,
                                   float('0.' + fraction), places=6)
        self.assertEqual(m.stamp('1970-01-01T00:00:00.000000+0000'), 0)

    def test_invalid_or_naive_timestamps_fail_closed(self):
        for value in ['2026-11-10T00:00:00', '2026-13-10T00:00:00+0000', 'not-a-timestamp']:
            with self.assertRaises(ValueError): m.stamp(value)

    def test_slow_bluestore_warning_does_not_prevent_queue(self):
        self.assertTrue(m.clean(*fixture()))

    def test_recovery_and_unavailable_pg_states_block(self):
        for state in ['active+remapped+backfilling', 'active+degraded', 'peering', 'active+clean+snaptrim']:
            s, p, o = fixture()
            p[0]['state'] = state
            self.assertFalse(m.clean(s, p, o), state)

    def test_pending_pg_merge_or_mapping_change_blocks_even_when_clean(self):
        for field in ['pg_num', 'pg_placement_num']:
            s, p, o = fixture(); o['pools'][0][field] = 40
            self.assertFalse(m.clean(s, p, o))

    def test_missing_or_down_osd_blocks(self):
        for key in ['up', 'in']:
            s, p, o = fixture(); o['osds'][0][key] = 0
            self.assertFalse(m.clean(s, p, o))
        s, p, o = fixture(); o['osds'].pop()
        self.assertFalse(m.clean(s, p, o))

    def test_quorum_and_manager_required(self):
        s, p, o = fixture(); s['quorum'].pop()
        self.assertFalse(m.clean(s, p, o))
        s, p, o = fixture(); s['mgrmap']['available'] = False
        self.assertFalse(m.clean(s, p, o))

    def test_integrity_errors_are_fatal(self):
        for key in ['num_scrub_errors', 'num_deep_scrub_errors', 'num_objects_unfound']:
            s, p, o = fixture(); p[0]['stat_sum'][key] = 1
            with self.assertRaises(RuntimeError): m.clean(s, p, o)
        s, p, o = fixture(); p[0]['state'] = 'active+clean+inconsistent'
        with self.assertRaises(RuntimeError): m.clean(s, p, o)

    def test_wrong_cluster_and_health_err_fatal(self):
        for change in ['fsid', 'health']:
            s, p, o = fixture()
            if change == 'fsid': s['fsid'] = 'another-cluster'
            else: s['health']['status'] = 'HEALTH_ERR'
            with self.assertRaises(RuntimeError): m.clean(s, p, o)

    def test_other_health_warning_blocks(self):
        s, p, o = fixture(); s['health']['checks']['DEVICE_HEALTH'] = {}
        self.assertFalse(m.clean(s, p, o))

    def test_scrub_completion_and_new_pgs(self):
        _, p, _ = fixture()
        self.assertEqual(len(m.remaining(p, SINCE)), 1)
        p[0]['last_deep_scrub_stamp'] = '2026-11-10T00:00:01.123456+0000'
        self.assertEqual(m.remaining(p, SINCE), [])
        new = copy.deepcopy(p[0]); new.update(pgid='1.1', last_deep_scrub_stamp='1970-01-01T00:00:00+0000')
        self.assertEqual([x['pgid'] for x in m.remaining(p + [new], SINCE)], ['1.1'])

    def test_scrubs_allowed_while_waiting_but_not_before_trim(self):
        s, p, o = fixture(); p[0]['state'] = 'active+clean+scrubbing+deep'
        self.assertTrue(m.clean(s, p, o))
        self.assertFalse(m.clean(s, p, o, idle=True))

    def test_preserve_operator_pause_flags(self):
        for flag in ['noscrub', 'nodeep-scrub', 'norecover', 'nobackfill', 'pausewr']:
            s, p, o = fixture(); o['flags'] = flag
            self.assertFalse(m.clean(s, p, o))

    def test_no_template_or_mount_changes_in_plan(self):
        d = deployment(); before = copy.deepcopy(d)
        plan = m.plan_init(d, 0, 'uuid-0')
        self.assertEqual(d, before)
        self.assertEqual(plan['volumeMounts'], d['spec']['template']['spec']['initContainers'][0]['volumeMounts'])
        self.assertEqual(plan['securityContext'], {'privileged': True})
        self.assertEqual(plan['name'], m.INIT)

    def test_foreign_uuid_or_existing_maintenance_rejected(self):
        with self.assertRaises(RuntimeError): m.plan_init(deployment(), 0, 'foreign')
        d = deployment(); d['metadata']['labels'][m.HOLD] = 'true'
        with self.assertRaises(RuntimeError): m.plan_init(d, 0, 'uuid-0')

    def test_rolling_update_and_scaled_osd_rejected(self):
        d = deployment(); d['spec']['strategy']['type'] = 'RollingUpdate'
        with self.assertRaises(RuntimeError): m.plan_init(d, 0, 'uuid-0')
        d = deployment(); d['spec']['replicas'] = 0
        with self.assertRaises(RuntimeError): m.plan_init(d, 0, 'uuid-0')

    def test_worker_syntax_and_critical_native_options(self):
        compile(m.WORKER, '<offline-worker>', 'exec')
        self.assertIn("tool('fsck')", m.WORKER)
        self.assertLess(m.WORKER.index("tool('fsck')"), m.WORKER.index("output = tool('trim'"))
        self.assertIn('--bdev-enable-discard=true', m.WORKER)
        self.assertIn('--bdev-async-discard-threads=0', m.WORKER)
        self.assertNotIn('blkdiscard', m.WORKER)
        self.assertNotIn('repair', m.WORKER)

    def test_resume_active_trim_before_clean_gate(self):
        # An OSD may still be offline when the coordinator restarts. Waiting for
        # all OSDs up before restoring/resuming that OSD would deadlock.
        r = object.__new__(m.Runtime)
        r.state = dict(phase='trim', active={'osd': 0, 'uuid': 'uuid-0'})
        events = []
        def trim(osd, uuid):
            events.append('trim')
            r.state.update(active=None, trimmed={str(i): {} for i in range(15)})
        def clean():
            events.append('clean')
            return fixture()
        r.trim_one = trim; r.wait_clean = clean; r.save = lambda: None
        with patch.object(m, 'event'): r.run()
        self.assertEqual(events, ['trim', 'clean'])
        self.assertEqual(r.state['phase'], 'complete')

    def test_completed_checkpoint_has_no_side_effects(self):
        r = object.__new__(m.Runtime); r.state = {'phase': 'complete'}
        r.snapshot = lambda: self.fail('completed run must not contact Ceph')
        with patch.object(m, 'event'): r.run()

    def test_failure_restores_and_requires_review(self):
        r = object.__new__(m.Runtime); r.state = dict(phase='trim', error='allocator error')
        calls = []; r.restore = lambda: calls.append('restore')
        with self.assertRaisesRegex(RuntimeError, 'requires review'): r.run()
        self.assertEqual(calls, ['restore'])

    def test_restore_patches_only_owned_init_and_label(self):
        r = object.__new__(m.Runtime)
        r.state = {'active': dict(osd=0, deployment_uid='dep-uid', noout_owned=True)}
        d = deployment(); d['metadata']['labels'][m.HOLD] = 'true'
        d['spec']['template']['spec']['initContainers'].append({'name': m.INIT})
        calls = []
        r.deployment = lambda _: d
        r.patch_deployment = lambda dep, ops: calls.append(ops)
        r.ceph = lambda *a, **k: calls.append(a)
        r.save = lambda: None
        with patch.object(m, 'event'): r.restore()
        self.assertEqual(calls[0], [dict(op='remove', path='/spec/template/spec/initContainers/1'),
            dict(op='remove', path='/metadata/labels/ceph.rook.io~1do-not-reconcile')])
        self.assertEqual(calls[1], ('osd', 'unset-group', 'noout', 'osd.0'))
        self.assertIsNone(r.state['active'])

    def test_preexisting_noout_is_not_removed(self):
        r = object.__new__(m.Runtime)
        r.state = {'active': dict(osd=0, deployment_uid='dep-uid', noout_owned=False)}
        r.deployment = lambda _: deployment()
        r.patch_deployment = lambda *a: self.fail('no owned deployment edits')
        r.ceph = lambda *a, **k: self.fail('preexisting noout must be retained')
        r.save = lambda: None
        r.restore()

    def test_restore_refuses_replaced_deployment(self):
        r = object.__new__(m.Runtime)
        r.state = {'active': dict(osd=0, deployment_uid='old-uid')}
        r.deployment = lambda _: deployment()
        with self.assertRaisesRegex(RuntimeError, 'replaced'): r.restore()
        self.assertIsNotNone(r.state['active'])


class WorkerBehavior(unittest.TestCase):
    def execute(self, scenario='success', files=None):
        base = '/var/lib/ceph/osd/ceph-0'
        values = files if files is not None else {
            base + '/whoami': '0', base + '/fsid': 'uuid-0', base + '/ceph_fsid': m.FSID,
            base + '/type': 'bluestore', '/sys/dev/block/259:0/queue/discard_max_bytes': '1048576'}
        calls, reads = [], []
        if scenario == 'identity': values[base + '/fsid'] = 'foreign-uuid'

        class File:
            def __init__(self, name): self.name = str(name)
            def __truediv__(self, part): return File(self.name + '/' + part)
            def __str__(self): return self.name
            def read_text(self):
                if self.name == '/sys/dev/block/259:0/stat':
                    delta = 0 if not reads or scenario == 'no-discard' else 10
                    reads.append(True)
                    v = [0] * 15; v[11] = 100 + delta; v[13] = 200 + delta
                    return ' '.join(map(str, v))
                return values[self.name]
            def write_text(self, value): values[self.name] = value
            def exists(self): return self.name in values
            def is_symlink(self): return False
            def resolve(self, strict=False): return File('/dev/nvme0n1')
            def stat(self): return SimpleNamespace(st_mode=stat.S_IFBLK, st_rdev=os.makedev(259, 0))
            def with_suffix(self, value): return File(self.name.rsplit('.', 1)[0] + value)
            def replace(self, other): values[str(other)] = values.pop(self.name)

        def native(command, **kwargs):
            action = 'fsck' if 'fsck' in command else 'trim'
            calls.append((action, command))
            if scenario == 'fsck-failure' and action == 'fsck':
                return SimpleNamespace(returncode=1, stdout='allocator inconsistent')
            output = 'device bdev-block trim done' if action == 'trim' else 'fsck successful'
            if scenario == 'io-error' and action == 'trim': output += '\n_discard 0x100 failed: Input/output error'
            return SimpleNamespace(returncode=0, stdout=output)

        args = ['worker', '0', 'uuid-0', m.FSID, m.RUN]
        if scenario == 'preflight-failure':
            values[base + '/type'] = 'foreign'
            args.append('preflight')
        with patch('pathlib.Path', File), patch('subprocess.run', native), patch('sys.argv', args), patch('sys.stdout', io.StringIO()):
            with self.assertRaises(SystemExit) as exited:
                exec(compile(m.WORKER, '<worker>', 'exec'), {})
        return values, calls, exited.exception.code

    def test_identity_failure_never_opens_native_store_and_allows_osd_start(self):
        files, calls, code = self.execute('identity')
        self.assertEqual(calls, [])
        self.assertEqual(code, 0)
        self.assertFalse(json.loads(files['/dev/termination-log'])['success'])

    def test_failed_offline_fsck_never_trims(self):
        files, calls, code = self.execute('fsck-failure')
        self.assertEqual([c[0] for c in calls], ['fsck'])
        self.assertFalse(json.loads(files['/dev/termination-log'])['success'])
        self.assertEqual(code, 0)

    def test_printed_success_without_actual_discard_is_failure(self):
        files, calls, code = self.execute('no-discard')
        result = json.loads(files['/dev/termination-log'])
        self.assertFalse(result['success'])
        self.assertIn('no discard', result['error'])
        self.assertEqual(code, 0)

    def test_partial_discard_with_native_io_error_is_failure(self):
        files, calls, code = self.execute('io-error')
        self.assertFalse(json.loads(files['/dev/termination-log'])['success'])
        self.assertEqual(code, 0)

    def test_successful_trim_receipt_and_restart_skip(self):
        files, calls, code = self.execute()
        result = json.loads(files['/dev/termination-log'])
        self.assertTrue(result['success'])
        self.assertTrue(result['fsck_ok'])
        self.assertEqual(result['discard_bytes'], 5120)
        self.assertEqual([c[0] for c in calls], ['fsck', 'trim'])
        self.assertIn('--bdev-enable-discard=true', calls[1][1])
        files, calls, code = self.execute(files=files)
        self.assertEqual(calls, [])
        self.assertTrue(json.loads(files['/dev/termination-log'])['cached'])

    def test_read_only_preflight_never_writes_failure_receipt(self):
        files, calls, code = self.execute('preflight-failure')
        self.assertEqual(code, 1)
        self.assertNotIn('/dev/termination-log', files)
        self.assertEqual(calls, [])


class QueueBehavior(unittest.TestCase):
    def test_all_pg_completion_required_before_trim_phase(self):
        r = object.__new__(m.Runtime); r.state = {'phase': 'waiting-recovery'}
        old = fixture()
        old[1][:] = [dict(copy.deepcopy(old[1][0]), pgid='1.' + str(i)) for i in range(12)]
        second = copy.deepcopy(old)
        for pg in second[1][:4]: pg['last_deep_scrub_stamp'] = '2026-11-10T00:00:01+0000'
        done = copy.deepcopy(second)
        for pg in done[1]: pg['last_deep_scrub_stamp'] = '2026-11-10T00:00:02+0000'
        snapshots = iter([old, second, done])
        calls, saves = [], []
        r.snapshot = lambda: next(snapshots)
        r.wait_clean = lambda: done
        r.save = lambda: saves.append(copy.deepcopy(r.state))
        r.ceph = lambda *a, **k: calls.append(a)
        with patch.object(m.time, 'time', return_value=SINCE), patch.object(m.time, 'sleep'), patch.object(m, 'event'):
            r.scrub()
        self.assertEqual(calls, [('tell', 'osd.0', 'schedule-deep-scrub', '1.' + str(i)) for i in range(12)])
        self.assertEqual(max(len(s.get('pending', {})) for s in saves), 12)
        self.assertEqual(r.state['phase'], 'trim')
        self.assertEqual(r.state['scrub_progress']['remaining'], 0)

    def test_active_scrubs_do_not_limit_enqueueing_and_pending_is_not_requeued(self):
        r = object.__new__(m.Runtime); r.state = {'phase': 'deep-scrub', 'scrub_since': SINCE, 'pending': {}}
        old = fixture()
        old[1][:] = [dict(copy.deepcopy(old[1][0]), pgid='1.' + str(i)) for i in range(8)]
        for pg in old[1][:2]: pg['state'] = 'active+clean+scrubbing+deep'
        done = copy.deepcopy(old)
        for pg in done[1]: pg.update(state='active+clean', last_deep_scrub_stamp='2026-11-10T00:00:02+0000')
        snapshots = iter([old, old, done])
        calls = []
        r.snapshot = lambda: next(snapshots); r.wait_clean = lambda: done
        r.save = lambda: None; r.ceph = lambda *a, **k: calls.append(a)
        with patch.object(m.time, 'time', return_value=SINCE + 4000), patch.object(m.time, 'sleep'), patch.object(m, 'event'):
            r.scrub()
        self.assertEqual(calls, [('tell', 'osd.0', 'schedule-deep-scrub', '1.' + str(i)) for i in range(2,8)])

    def test_handoff_waits_until_previous_job_and_pods_are_gone(self):
        r = object.__new__(m.Runtime); r.jobs = '/jobs/'; r.ns = '/ns/'
        old = {'metadata': {'uid': 'old-uid'}, 'spec': {}}
        pod = {'metadata': {'ownerReferences': [{'uid': 'old-uid'}]}, 'status': {'phase': 'Running'}}
        replies = iter([old, {'items': [pod]}, None, {'items': []}])
        def http(method, path):
            reply = next(replies)
            if reply is None: raise m.urllib.error.HTTPError(path,404,'NotFound',None,None)
            return reply
        r.http = http
        env = {'PREVIOUS_COORDINATOR_JOB':'old-job','PREVIOUS_COORDINATOR_UID':'old-uid'}
        with patch.dict(os.environ,env), patch.object(m.time,'sleep') as sleep, patch.object(m,'event'):
            r.wait_previous_coordinator()
        sleep.assert_called_once()

    def test_handoff_keeps_cutoff_and_acknowledges_only_expected_stop(self):
        r = object.__new__(m.Runtime)
        r.state = dict(phase='deep-scrub', scrub_since=SINCE, pending={'1.0':SINCE},
                       error='maintenance interrupted by signal 15')
        r.save = lambda: None
        r.scrub = lambda: r.state.update(phase='trim', trimmed={str(i):{} for i in range(15)})
        r.wait_clean = fixture
        env={'PREVIOUS_COORDINATOR_JOB':'old-job','PREVIOUS_COORDINATOR_UID':'old-uid'}
        with patch.dict(os.environ,env), patch.object(m,'event'): r.run()
        self.assertEqual(r.state['scrub_since'],SINCE)
        self.assertEqual(r.state['pending'],{'1.0':SINCE})
        self.assertEqual(r.state['native_scheduler_handoff']['previous_error'],'maintenance interrupted by signal 15')
        self.assertNotIn('error',r.state)

    def test_handoff_refuses_to_clear_integrity_error(self):
        r = object.__new__(m.Runtime)
        r.state = dict(phase='deep-scrub', error='PG data-integrity error: 1.0')
        env={'PREVIOUS_COORDINATOR_JOB':'old-job','PREVIOUS_COORDINATOR_UID':'old-uid'}
        with patch.dict(os.environ,env):
            with self.assertRaisesRegex(RuntimeError,'unrelated failure'): r.run()
        self.assertEqual(r.state['error'],'PG data-integrity error: 1.0')

    def test_checkpoint_cas_rejects_a_second_writer(self):
        r = object.__new__(m.Runtime)
        r.state = {'phase': 'deep-scrub'}; r.checkpoint_raw = 'original'; r.ns = '/ns/'
        calls = []
        def http(method, *args):
            calls.append(method)
            return {'data': {'state.json': 'other writer'}, 'metadata': {'resourceVersion': '42'}}
        r.http = http
        with self.assertRaisesRegex(RuntimeError, 'another writer'): r.save()
        self.assertEqual(calls, ['GET'])


if __name__ == '__main__':
    unittest.main()
