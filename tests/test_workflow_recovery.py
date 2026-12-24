"""Small regression cases for portable recovery and Cloud inspection."""
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from hcm import managed_backup as backup, managed_runtime as runtime, managed_service as service
from hcm.server import LocalServer
from workflow_client import WorkflowClient


class RecoveryTest(unittest.TestCase):
    def test_review_counts_excluded_descendants(self):
        rows = {"home": "exclude", "home/cache": "exclude", "home/cache/auth.json": "exclude",
                "project/auth.json": "exclude", "home.txt": "warn"}
        self.assertEqual(dict(backup.loss_summary(rows)),
                         {"home": {"excluded": 3}, "project/auth.json": "exclude"})

    def test_working_files(self):
        paths = ['project/config.json', 'scripts/build.py', 'skills/readme', 'hooks/post', 'auth.json']
        with patch.object(runtime, 'private_path_batch', return_value=[False]*len(paths)):
            for store in ('library', 'safe'):
                result = backup.portable_policy(store, paths)
                self.assertEqual(list(result.values()), ['warn'] * 4 + ['exclude'])
            for home in backup.HOMES:
                result = backup.portable_policy(home, paths)
                self.assertEqual(list(result.values()), ['warn'] * 3 + ['hold', 'exclude'])

    def test_usage_counter_only(self):
        def proof(count, token):
            auth = {'credential_pool': {'openrouter': [{'request_count': count, 'access_token': token}]}}
            return service.cloud_proof({'generation': 'a'*32}, 'default', {}, {'auth.json': json.dumps(auth).encode()})
        self.assertEqual(proof(0, 'first'), proof(1, 'first'))
        self.assertNotEqual(proof(0, 'first'), proof(1, 'other'))

    def test_result_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            with LocalServer(home, home/'state', 'Ubuntu fixture') as server:
                result = home/'result'
                server.popup = Mock(), result
                thread = threading.Thread(target=server.serve_forever)
                thread.start()
                try:
                    client = WorkflowClient('http://'+server.authority+'/#'+server.token)
                    row = dict(profile='default', raw='openrouter', selected='openrouter', state='configured')
                    for raw, expected in [(row,[row]), (dict(row, raw='private-value'),[]),
                                          (dict(row, token='secret'),[]), (None,[])]:
                        result.write_text(json.dumps(dict(status='verified', message='ok', providers=[raw])))
                        self.assertEqual(client.request('managed/result')['providers'], expected)
                finally:
                    server.shutdown()
                    thread.join()

    def test_link_not_followed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root/'store'
            target.mkdir(mode=0o700)
            (root/'outside').write_bytes(b'x'*512)
            link = target/'alias'
            link.symlink_to(root/'outside')
            self.assertEqual(backup.deletion_identity(target)['bytes'], link.lstat().st_size)

    def test_runtime_socket_is_scoped_to_quiescent_home(self):
        import socket
        with tempfile.TemporaryDirectory() as tmp, patch.object(runtime, 'AGENT', (os.getuid(), os.getgid())):
            root = Path(tmp)
            home = root / "home"
            home.mkdir()
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.bind(str(home / "gateway.sock"))
                with self.assertRaises(backup.BackupRejected):
                    backup.deletion_identity(root, home=home)
            with self.assertRaises(backup.BackupRejected):
                backup.deletion_identity(root)
            backup.deletion_identity(root, home=home)
            self.assertTrue((home / "gateway.sock").is_socket())

    def test_transfer_allows_stop_only(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(service, 'STATE', Path(tmp)), \
                patch.object(service, 'RETAINED', Path(tmp)/'retained'):
            callback = Mock()
            with service.file_access():
                service.session_action(callback, stopping=True)('cloud', 'reference')
                with self.assertRaises(service.protected_engine.EngineRefused):
                    service.session_action(callback)('cloud', 'reference')
            callback.assert_called_once_with('cloud', 'reference')

    def test_schedule_copy(self):
        jobs = [dict(id='once', state='scheduled', schedule={'kind':'once'}, enabled=True),
                dict(id='old', state='completed', schedule={'kind':'once'}, enabled=False)]
        saved = json.loads(backup.paused_schedules(json.dumps({'jobs': jobs}).encode()))
        first, last = saved['jobs']
        self.assertFalse(first['enabled'])
        self.assertEqual(first['state'], 'paused')
        self.assertTrue(first['skip_missed_on_resume'])
        self.assertEqual(last, jobs[1])
        with self.assertRaises(backup.BackupRejected):
            backup.paused_schedules(b'{"jobs":[{}]}')

    def test_other_user_can_only_make_claims(self):
        from hcm import models
        from unittest.mock import mock_open
        tcp = "0: 0100007F:2CAA 0 0A 0 0 0 0 0 456\n"
        row = {}
        with patch('builtins.open', mock_open(read_data=tcp)), patch.object(
                models, 'engine_listing', side_effect=[{'version':'1.2'}, {'models':[{'name':'tiny'}]}]):
            models.unverified_listener(row, 11434)
        self.assertEqual(row, dict(serving='listening', verified=False, detectionOnly=True,
                                   claimedVersion='1.2', claimedModels=['tiny']))
