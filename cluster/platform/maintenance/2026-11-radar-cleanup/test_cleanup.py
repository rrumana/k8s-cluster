import copy
from datetime import datetime, timezone
import unittest

from cleanup import check_cache, check_failed_job, check_unreferenced, API, PVC


class RetirementGuards(unittest.TestCase):
    def test_local_execution_is_read_only(self):
        import os
        from unittest.mock import patch
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(RuntimeError, 'only inside'):
                API(execute=True)

    def test_secret_with_live_consumer_is_retained(self):
        active = {'kind': 'Deployment', 'metadata': {'name': 'app', 'namespace': 'web'},
                  'spec': {'template': {'spec': {'volumes': [{'secret': {'secretName': 'old-tls'}}]}}}}
        with self.assertRaisesRegex(RuntimeError, 'still referenced'):
            check_unreferenced([active], 'web', 'old-tls')
        check_unreferenced([active], 'other', 'old-tls')

    def test_failed_job_requires_a_newer_success_from_same_owner(self):
        job = {'metadata': {'ownerReferences': [{'kind': 'CronJob', 'uid': 'owner'}]},
               'status': {'conditions': [{'type': 'Failed', 'status': 'True',
                                         'lastTransitionTime': '2026-11-09T00:00:00Z'}]}}
        cron = {'metadata': {'uid': 'owner'}, 'status': {'lastSuccessfulTime': '2026-11-08T00:00:00Z'}}
        with self.assertRaisesRegex(RuntimeError, 'not recovered'):
            check_failed_job(job, cron)
        cron['status']['lastSuccessfulTime'] = '2026-11-10T00:00:00Z'
        check_failed_job(job, cron)
        cron['metadata']['uid'] = 'replacement'
        with self.assertRaisesRegex(RuntimeError, 'identity changed'):
            check_failed_job(job, cron)

    def test_bound_or_in_use_cache_claim_is_never_removed(self):
        pvc = {'metadata': {'ownerReferences': [{'kind': 'ReplicationSource', 'uid': 'owner'}]},
               'spec': {'accessModes': ['ReadWriteMany'], 'storageClassName': 'ceph-block-app-replicated'},
               'status': {'phase': 'Pending'}}
        source = {'metadata': {'uid': 'owner'}, 'spec': {'paused': True, 'restic': {'cacheAccessModes': ['ReadWriteOnce']}}}
        check_cache(pvc, source, [])
        bound = copy.deepcopy(pvc)
        bound['spec']['volumeName'] = 'real-data'
        with self.assertRaisesRegex(RuntimeError, 'unbound Pending'):
            check_cache(bound, source, [])
        consumer = {'kind': 'Pod', 'metadata': {'namespace': 'development', 'name': 'mover'},
                    'spec': {'volumes': [{'persistentVolumeClaim': {'claimName': PVC}}]}}
        with self.assertRaisesRegex(RuntimeError, 'still referenced'):
            check_cache(pvc, source, [consumer])
        source['spec']['paused'] = False
        with self.assertRaisesRegex(RuntimeError, 'paused ReplicationSource'):
            check_cache(pvc, source, [])


if __name__ == '__main__':
    unittest.main()
