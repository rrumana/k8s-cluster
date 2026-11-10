import importlib.util
import pathlib
import unittest
from unittest import mock
import errno

spec=importlib.util.spec_from_file_location('policy',pathlib.Path(__file__).parents[1]/'lan-tcp-policy.py')
policy=importlib.util.module_from_spec(spec);spec.loader.exec_module(policy)

class SocketPolicy(unittest.TestCase):
    def test_managed_algorithms_and_rollback(self):
        states={1:'bbr',2:'cubic',3:'reno'}
        rows=[{'fd':i,'process':'ceph-osd'}for i in states]
        def access(row,desired=None):
            if desired:states[row['fd']]=desired
            return states[row['fd']]
        with mock.patch.object(policy,'targets',return_value=rows),mock.patch.object(policy,'access',side_effect=access):
            r=policy.reconcile('cubic',True)
            self.assertEqual(states,{1:'cubic',2:'cubic',3:'reno'})
            self.assertEqual(r['changed'],1)
            policy.reconcile('bbr',True)
            self.assertEqual(states,{1:'bbr',2:'bbr',3:'reno'})
    def test_audit_never_changes_sockets(self):
        with mock.patch.object(policy,'targets',return_value=[{'process':'radosgw'}]),mock.patch.object(policy,'access',return_value='bbr')as access:
            r=policy.reconcile('cubic',False)
            access.assert_called_once_with({'process':'radosgw'})
            self.assertEqual(r['changed'],0)
    def test_closed_socket_race_is_not_policy_failure(self):
        with mock.patch.object(policy,'targets',return_value=[{}]),mock.patch.object(policy,'access',side_effect=OSError(errno.EBADF,'closed')):
            self.assertEqual(policy.reconcile('cubic',True)['errors'],[])
    def test_permission_failure_is_not_hidden(self):
        with mock.patch.object(policy,'targets',return_value=[{}]),mock.patch.object(policy,'access',side_effect=OSError(errno.EPERM,'denied')):
            self.assertEqual(len(policy.reconcile('cubic',True)['errors']),1)
    def test_pid_reuse_prevents_fd_duplication(self):
        row={'pid':123,'pid_starttime':'original','fd':7,'inode':42}
        with mock.patch.object(policy,'starttime',return_value='new'),mock.patch.object(policy.os,'pidfd_open')as opened:
            with self.assertRaises(ProcessLookupError):policy.access(row,'cubic')
            opened.assert_not_called()
    def test_fd_reuse_prevents_socket_changes(self):
        row={'pid':123,'pid_starttime':'original','fd':7,'inode':42}
        with mock.patch.object(policy,'starttime',return_value='original'),mock.patch.object(policy.os,'pidfd_open',return_value=10),mock.patch.object(policy.libc,'syscall',return_value=11),mock.patch.object(policy.os,'fstat',return_value=mock.Mock(st_ino=43)),mock.patch.object(policy.os,'close')as closed,mock.patch.object(policy.socket,'socket')as socket:
            with self.assertRaises(FileNotFoundError):policy.access(row,'cubic')
            socket.assert_not_called();self.assertEqual(closed.call_count,2)

if __name__=='__main__':unittest.main()
