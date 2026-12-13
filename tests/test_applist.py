from contextlib import nullcontext
import json
from pathlib import Path
import stat
import struct
import sys
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import applist


def qt_array(data: bytes, kind: int = 0x90, size: int | None = None) -> bytes:
    header = struct.pack(">II", kind, len(data) if size is None else size)
    return b"@\0V\0a\0r\0i\0a\0n\0t\0(\0" + b"".join(bytes((byte, 0)) for byte in header + data) + b")\0"


_FIXTURE_PATHS = [r"C:\Apps\Тест🚀.exe", r"D:\Program Files\A (B)\Run.EXE"]
_FIXTURE = qt_array(
    '[{"appName":"Тест🚀.exe","appPath":"C:/Apps/Тест🚀.exe","packageName":""},'
    '{"appName":"Run.EXE","appPath":"D:/Program Files/A (B)/Run.EXE","packageName":""}]'.encode()
)


class CodecTests(unittest.TestCase):
    def test_fixture_roundtrip(self):
        self.assertEqual(applist.decode_apps(_FIXTURE), _FIXTURE_PATHS)
        self.assertEqual(applist.encode_apps(_FIXTURE_PATHS), _FIXTURE)

    def test_empty_existing_array_is_readable(self):
        self.assertEqual(applist.decode_apps(qt_array(b"[]")), [])
        with self.assertRaises(ValueError):
            applist.encode_apps([])

    def test_invalid_variant(self):
        for raw in (
            _FIXTURE + b"\0", _FIXTURE[:-2], _FIXTURE + b"\0\0", qt_array(b"[]", kind=10),
            qt_array(b"[]", size=1), qt_array(b"null"), qt_array(b"[\xff]"), qt_array(b"[")
        ):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                applist.decode_apps(raw)

    def test_unknown_metadata_is_refused(self):
        base = {"appName": "app.exe", "appPath": "C:/Apps/app.exe", "packageName": ""}
        for change in ({"appName": "Custom label"}, {"packageName": "some.package"}, {"unknown": 1}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                applist.decode_apps(qt_array(json.dumps([base | change]).encode()))
        repeated = b'[{"appName":"x","appName":"app.exe","appPath":"C:/Apps/app.exe","packageName":""}]'
        with self.assertRaisesRegex(ValueError, "повторяются поля"):
            applist.decode_apps(qt_array(repeated))


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.key = object()
        registry_patches = (
            patch.object(applist.winreg, "OpenKey", return_value=nullcontext(self.key)),
            patch.object(applist.winreg, "QueryValueEx", return_value=(_FIXTURE, applist.winreg.REG_BINARY)),
            patch.object(applist.winreg, "SetValueEx"),
        )
        self.open, self.query, self.set = [self.enterContext(item) for item in registry_patches]
        self.new = applist.encode_apps(_FIXTURE_PATHS[:1])

    def test_read_only_exact_location(self):
        self.assertEqual(applist.read_apps(), (_FIXTURE_PATHS, _FIXTURE))
        self.open.assert_called_once_with(
            applist.winreg.HKEY_CURRENT_USER, r"Software\AmneziaVPN.ORG\AmneziaVPN\Conf", 0,
            applist.winreg.KEY_QUERY_VALUE,
        )
        self.query.assert_called_once_with(self.key, "ExceptApps")
        self.set.assert_not_called()

    def test_wrong_registry_type_and_absent_key_are_errors(self):
        self.query.return_value = ("value", applist.winreg.REG_SZ)
        with self.assertRaisesRegex(ValueError, "REG_BINARY"):
            applist.read_apps()
        self.open.side_effect = FileNotFoundError()
        with self.assertRaisesRegex(RuntimeError, "Не удалось прочитать"):
            applist.read_apps()
        self.set.assert_not_called()

    def test_matching_write_reads_back(self):
        self.query.side_effect = [(_FIXTURE, applist.winreg.REG_BINARY), (self.new, applist.winreg.REG_BINARY)]
        applist.replace_apps(_FIXTURE, self.new)
        self.set.assert_called_once_with(self.key, "ExceptApps", 0, applist.winreg.REG_BINARY, self.new)
        self.assertEqual(self.query.call_count, 2)

    def test_conflict_never_writes(self):
        with self.assertRaisesRegex(RuntimeError, "уже изменился"):
            applist.replace_apps(self.new, _FIXTURE)
        self.set.assert_not_called()

    def test_noop_requires_match_and_readonly_access(self):
        applist.replace_apps(_FIXTURE, _FIXTURE)
        self.assertEqual(self.open.call_args.args[-1], applist.winreg.KEY_QUERY_VALUE)
        with self.assertRaisesRegex(RuntimeError, "уже изменился"):
            applist.replace_apps(self.new, self.new)
        self.set.assert_not_called()

    def test_failed_readback_does_not_retry_write(self):
        for verification in ((_FIXTURE, applist.winreg.REG_BINARY), PermissionError()):
            with self.subTest(verification=verification):
                self.set.reset_mock()
                self.query.side_effect = [(_FIXTURE, applist.winreg.REG_BINARY), verification]
                with self.assertRaisesRegex(RuntimeError, "после записи"):
                    applist.replace_apps(_FIXTURE, self.new)
                self.set.assert_called_once()

    def test_invalid_desired_format_is_never_written(self):
        with self.assertRaises(ValueError):
            applist.replace_apps(_FIXTURE, qt_array(b"{}"))
        self.set.assert_not_called()


class PathTests(unittest.TestCase):
    def test_validate_real_local_exe(self):
        exe = sys.executable
        self.assertEqual(applist.validate_paths([exe.replace("\\", "/")]), [str(Path(exe).resolve())])

    def test_invalid_windows_paths(self):
        for path in (
            r"\folder\app.exe", r"D:app.exe", r"\\server\share\app.exe", r"\\?\C:\app.exe",
            r"C:\Apps\app.exe:alt.exe", r"C:\Apps\NUL.exe", r"C:\Apps\..\app.exe", r"C:\app.txt",
            "C:\\" + "😀" * 125 + ".exe",
        ):
            with self.subTest(path=path), self.assertRaises(ValueError):
                applist.validate_paths([path])

    def test_count_limits(self):
        for paths in ([], [sys.executable] * 129):
            with self.subTest(count=len(paths)), self.assertRaisesRegex(ValueError, "от 1 до 128"):
                applist.validate_paths(paths)

    def test_duplicates(self):
        with self.assertRaisesRegex(ValueError, "несколько раз"):
            applist.validate_paths([sys.executable, sys.executable.swapcase()])

    def test_system_directory(self):
        path = applist._system_windows_directory() + r"\System32\cmd.exe"
        with self.assertRaisesRegex(ValueError, "системном каталоге"):
            applist.validate_paths([path])

    def test_stops_at_reparse_point(self):
        with (
            patch.object(applist, "_check_local_ntfs"),
            patch.object(applist._kernel32, "GetFileAttributesW", return_value=stat.FILE_ATTRIBUTE_REPARSE_POINT) as attr,
        ):
            with self.assertRaisesRegex(ValueError, "повторной обработки"):
                applist.validate_paths([r"C:\junction\app.exe"])
            attr.assert_called_once_with(r"C:\junction")

    def test_mapped_remote_disk_is_rejected_before_file_access(self):
        with (
            patch.object(applist._kernel32, "GetDriveTypeW", return_value=4),
            patch.object(applist._kernel32, "GetFileAttributesW") as attr,
        ):
            with self.assertRaisesRegex(ValueError, "должен быть локальным"):
                applist.validate_paths([r"Z:\remote\app.exe"])
            attr.assert_not_called()


if __name__ == "__main__":
    unittest.main()
