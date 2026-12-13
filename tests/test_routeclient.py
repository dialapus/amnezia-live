import ctypes as ct
from hashlib import sha256
from pathlib import Path
import struct
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import routeclient


CURRENT = SimpleNamespace(state=SimpleNamespace(tunnel=42, vpn=10, physical=17), gateway='192.168.1.1')


class TestInstalled(unittest.TestCase):
    def test_requires_frozen_windows_app_in_known_folder(self):
        with patch.object(routeclient, '_program_files', return_value=Path(r'P:\Programs')) as known:
            with patch.object(sys, 'frozen', False, create=True):
                self.assertFalse(routeclient.installed())
            known.assert_not_called()
            with patch.object(sys, 'frozen', True, create=True):
                for executable, expected in (
                    (r'p:\programs\Amnezia Live\AmneziaLive.EXE', True),
                    (r'P:\Programs\Amnezia Live\Other.exe', False),
                    (r'P:\Programs\Other\AmneziaLive.exe', False),
                ):
                    with self.subTest(executable=executable), patch.object(sys, 'executable', executable):
                        self.assertEqual(routeclient.installed(), expected)


class TestConnection(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.api.CreateFileW.return_value = 101
        self.api.GetNamedPipeServerProcessId.side_effect = self.server_pid
        self.service = Mock()
        self.service.status.return_value = 'running'
        self.service.pid.return_value = 8484
        self.get_service = self.enterContext(patch.object(routeclient.psutil, 'win_service_get', return_value=self.service))
        self.enterContext(patch.object(routeclient, '_api', return_value=self.api))

    @staticmethod
    def server_pid(handle, out):
        out._obj.value = 8484
        return True

    def test_connect_checks_service_and_uses_message_read_mode(self):
        with routeclient.Pipe() as pipe:
            self.assertIsInstance(pipe, routeclient.Pipe)
            self.get_service.assert_called_once_with('AmneziaLiveRoutes')
            self.api.CreateFileW.assert_called_once_with(
                r'\\.\pipe\AmneziaLiveRoutes.v1', 0x00100183, 0, None, 3, 0x40110000, None)
            self.assertEqual(self.api.SetNamedPipeHandleState.call_args.args[1]._obj.value, 2)
        self.api.CloseHandle.assert_called_once_with(101)

    def test_refuses_other_server_before_writing(self):
        self.service.pid.return_value = 8485
        with self.assertRaisesRegex(RuntimeError, 'не принадлежит'), routeclient.Pipe() as pipe:
            pipe.ping()
        self.api.SetNamedPipeHandleState.assert_not_called()
        self.api.WriteFile.assert_not_called()
        self.api.CloseHandle.assert_called_once_with(101)

    def test_refuses_stopped_service_before_writing(self):
        self.service.status.return_value = 'stopped'
        with self.assertRaises(RuntimeError), routeclient.Pipe() as pipe:
            pipe.ping()
        self.api.WriteFile.assert_not_called()
        self.api.CloseHandle.assert_called_once_with(101)

    def test_busy_wait_happens_only_before_connection(self):
        self.api.CreateFileW.side_effect = [routeclient._INVALID_HANDLE, 101]
        with patch.object(ct, 'get_last_error', return_value=231), routeclient.Pipe():
            self.api.WaitNamedPipeW.assert_called_once_with(routeclient._PIPE, 5000)
        self.assertEqual(self.api.CreateFileW.call_count, 2)

    def test_ping_writes_one_message_reads_one_reply_and_acks(self):
        def read(handle, buffer, size, transferred, operation):
            self.assertGreaterEqual(size, 2)
            ct.memmove(buffer, b'OK', 2)
            return False

        sizes = iter((4, 2, 1))

        def complete(handle, operation, out, wait):
            self.assertFalse(wait)
            out._obj.value = next(sizes)
            return True

        self.api.CreateEventW.side_effect = [201, 202, 203]
        self.api.ReadFile.side_effect = read
        self.api.WaitForSingleObject.return_value = 0
        self.api.GetOverlappedResult.side_effect = complete
        with patch.object(ct, 'get_last_error', return_value=997), routeclient.Pipe() as pipe:
            pipe.ping()
        writes = self.api.WriteFile.call_args_list
        self.assertEqual([item.args[1].raw[:item.args[2]] for item in writes], [b'PING', b'X'])
        self.api.ReadFile.assert_called_once()
        self.api.WaitForSingleObject.assert_called_once_with(202, 5000)
        self.assertEqual(self.api.CloseHandle.call_args_list, [call(201), call(202), call(203), call(101)])

    def test_timeout_cancels_and_closes_without_resending(self):
        self.api.CreateEventW.return_value = 200
        self.api.WriteFile.return_value = False
        self.api.WaitForSingleObject.side_effect = [258, 0]
        with patch.object(ct, 'get_last_error', return_value=997), routeclient.Pipe() as pipe:
            with self.assertRaises(routeclient.Uncertain):
                pipe.commit()
        self.assertEqual(self.api.WaitForSingleObject.call_args_list, [call(200, 5000), call(200, 1000)])
        self.api.CancelIoEx.assert_called_once()
        self.api.WriteFile.assert_called_once()
        self.api.ReadFile.assert_not_called()
        self.assertEqual(self.api.CloseHandle.call_args_list, [call(200), call(101)])


class TestProtocol(unittest.TestCase):
    def setUp(self):
        self.pipe = routeclient.Pipe()
        self.write = self.enterContext(patch.object(self.pipe, '_write'))
        self.read = self.enterContext(patch.object(self.pipe, '_read'))

    def test_begin_commit_and_terminal_ack(self):
        self.read.side_effect = ['READY', 'OK']
        self.pipe.begin(CURRENT, {'8.8.8.8', '10.0.0.1'}, {'1.1.1.1'}, b'old', b'updated')
        expected = (b'ALR1' + struct.pack('<IIIIHH', 42, 10, 17, 0xC0A80101, 2, 1)
                    + sha256(b'old').digest() + sha256(b'updated').digest()
                    + bytes.fromhex('08 08 08 08 0a 00 00 01 01 01 01 01'))
        self.write.assert_called_once_with(expected)
        self.pipe.commit()
        self.assertEqual(self.write.call_args_list, [call(expected), call(b'COMMIT'), call(b'X')])

    def test_ping_and_abort_each_acknowledge_success(self):
        self.read.return_value = 'OK'
        self.pipe.ping()
        self.pipe.abort()
        self.assertEqual(self.write.call_args_list, [call(b'PING'), call(b'X'), call(b'ABORT'), call(b'X')])

    def test_begin_distinguishes_rejection_unknown_and_lost_reply(self):
        for response, error in [('REJECTED', RuntimeError), ('UNKNOWN', routeclient.Uncertain),
                                (OSError('pipe broken'), routeclient.Uncertain)]:
            with self.subTest(response=response):
                self.write.reset_mock()
                self.read.side_effect = [response]
                with self.assertRaises(error) as raised:
                    self.pipe.begin(CURRENT, {'1.1.1.1'}, set(), b'old', b'new')
                self.assertIs(type(raised.exception), error)
                if isinstance(response, str):
                    self.assertEqual(self.write.call_count, 2)
                    self.write.assert_called_with(b'X')
                else:
                    self.write.assert_called_once()

    def test_commit_rejection_confirms_rollback_and_is_acknowledged(self):
        self.read.return_value = 'REJECTED'
        with self.assertRaises(routeclient.RolledBack):
            self.pipe.commit()
        self.assertEqual(self.write.call_args_list, [call(b'COMMIT'), call(b'X')])

    def test_terminal_reply_is_authoritative_even_if_ack_fails(self):
        self.read.return_value = 'OK'
        self.write.side_effect = [None, OSError('pipe broken')]
        self.pipe.commit()
        self.assertEqual(self.write.call_args_list, [call(b'COMMIT'), call(b'X')])

    def test_invalid_address_or_count_fails_before_sending(self):
        with self.assertRaises(ValueError):
            self.pipe.begin(CURRENT, {'::1'}, set(), b'old', b'new')
        with self.assertRaises(ValueError):
            self.pipe.begin(CURRENT, {'1.2.3.4'}, {f'8.0.0.{i}' for i in range(128)}, b'old', b'new')
        self.write.assert_not_called()


if __name__ == '__main__':
    unittest.main()
