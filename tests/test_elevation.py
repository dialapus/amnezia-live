import ctypes
from hashlib import sha256
import json
import mmap
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import elevation as e


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.token = uuid4().hex
        self.data = ['snapshot', {'example.test': ['1.2.3.4']}]
        encoded = json.dumps(self.data).encode()
        self.digest = sha256(encoded).hexdigest()
        self.buf = self.enterContext(mmap.mmap(-1, e.CAPACITY, tagname='Local\\AmneziaLive-' + self.token))
        self.buf[1:1 + len(encoded)] = encoded
        self.admin = self.enterContext(patch.object(ctypes.windll.shell32, 'IsUserAnAdmin', return_value=True))
        self.commit = self.enterContext(patch.object(e, 'commit', return_value=('state', {'1.2.3.4'})))
        self.maintain = self.enterContext(patch.object(e, 'maintain'))

    def test_no_uac_grant(self):
        self.admin.return_value = False
        self.assertEqual(e.worker(self.token, self.digest), 1)
        self.commit.assert_not_called()

    def test_bad_digest(self):
        self.buf[1] = 42
        self.assertEqual(e.worker(self.token, self.digest), 1)
        self.commit.assert_not_called()

    def test_worker_signals_only_after_commit(self):
        self.maintain.side_effect = lambda *_: self.assertEqual(self.buf[0], 1)
        self.assertEqual(e.worker(self.token, self.digest), 0)
        self.commit.assert_called_once_with(*self.data, {})
        self.maintain.assert_called_once_with('state', {'1.2.3.4'}, {})

    def test_incomplete_is_distinct(self):
        self.commit.side_effect = e.Incomplete()
        self.assertEqual(e.worker(self.token, self.digest), 3)
        self.assertEqual(self.buf[0], 3)
        self.maintain.assert_not_called()

    def test_denial_does_not_keep_worker(self):
        self.commit.side_effect = RuntimeError()
        self.assertEqual(e.worker(self.token, self.digest), 2)
        self.assertEqual(self.buf[0], 2)
        self.maintain.assert_not_called()
