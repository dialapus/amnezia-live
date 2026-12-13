from contextlib import nullcontext
from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import patch

from PySide6.QtCore import QByteArray, QDataStream, QIODevice


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import sitelist


def numbers(*values):
    return struct.pack(f">{len(values)}I", *values)


def qstring(value):
    encoded = value.encode("utf-16-be")
    return numbers(len(encoded)) + encoded


def envelope(payload):
    return ("@Variant(" + payload.decode("latin1") + ")").encode("utf-16-le")


_EMPTY = envelope(numbers(8, 0))
_FIXTURE = envelope(numbers(8, 1) + qstring("example.test") + numbers(10) + qstring(""))
_NONCANONICAL = envelope(
    numbers(8, 2) + qstring("b") + numbers(10, 0) + qstring("a") + numbers(10, 0)
)


class CodecTests(unittest.TestCase):
    def qt_stream(self, data, mode=QIODevice.OpenModeFlag.ReadOnly):
        stream = QDataStream(data, mode)
        stream.setVersion(QDataStream.Version.Qt_4_0)
        return stream

    def test_matches_qt_variant_map(self):
        for sites in ({}, {"\ue000": "", "🚀": ["", "Тест)", "a\0b", "Тест)"], "": "legacy"}):
            with self.subTest(sites=sites):
                data = QByteArray()
                writer = self.qt_stream(data, QIODevice.OpenModeFlag.WriteOnly)
                writer.writeQVariant(sites)
                self.assertEqual(writer.status(), QDataStream.Status.Ok)
                raw = envelope(bytes(data))
                self.assertEqual(sitelist.decode_sites(raw), sites)
                self.assertEqual(sitelist.encode_sites(sites), raw)

    def test_qt_empty_qstringlist_preserves_type(self):
        data = QByteArray()
        writer = self.qt_stream(data, QIODevice.OpenModeFlag.WriteOnly)
        writer.writeUInt32(8)
        writer.writeUInt32(1)
        writer.writeQString("example.test")
        writer.writeUInt32(11)
        writer.writeQStringList([])
        self.assertEqual(writer.status(), QDataStream.Status.Ok)
        raw = envelope(bytes(data))
        sites = {"example.test": []}
        self.assertEqual(sitelist.decode_sites(raw), sites)
        self.assertEqual(sitelist.encode_sites(sites), raw)
        reader = self.qt_stream(data)
        self.assertEqual(reader.readQVariant(), sites)
        self.assertEqual(reader.status(), QDataStream.Status.Ok)
        self.assertTrue(reader.atEnd())

    def test_malformed_envelope(self):
        for raw in (_FIXTURE[:-1], _FIXTURE[2:], _FIXTURE + b"\0\0", "@Variant(Ж)".encode("utf-16-le"), None):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                sitelist.decode_sites(raw)

    def test_invalid_streams(self):
        single_entry = numbers(8, 1) + qstring("example.test")
        for payload in (
            b"", numbers(8), numbers(9, 0), numbers(8, 0, 0), numbers(8, 0xFFFFFFFF),
            single_entry + numbers(9, 0),  # QVariantList is a different type.
            single_entry + numbers(10, 0xFFFFFFFF),  # A null QString is distinct from an empty QString.
            single_entry + numbers(10, 1) + b"x",
            single_entry + numbers(10, 8) + b"\0x",
            single_entry + numbers(10, 2) + b"\xd8\0",
            single_entry + numbers(11, 0xFFFFFFFF),
            single_entry + numbers(11, 1, 8) + b"\0x",
            numbers(8, 2) + (qstring("x") + numbers(10, 0)) * 2,
        ):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                sitelist.decode_sites(envelope(payload))

    def test_invalid_encode_values(self):
        for sites in ([], {1: ""}, {"x": None}, {"x": 1}, {"x": ("",)}, {"x": [1]}, {"x": "\ud800"}):
            with self.subTest(sites=sites), self.assertRaises(ValueError):
                sitelist.encode_sites(sites)


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.key = object()
        registry_patches = (
            patch.object(sitelist.winreg, "OpenKey", return_value=nullcontext(self.key)),
            patch.object(sitelist.winreg, "QueryValueEx", return_value=(_FIXTURE, sitelist.winreg.REG_BINARY)),
            patch.object(sitelist.winreg, "SetValueEx"),
        )
        self.open, self.query, self.set = [self.enterContext(item) for item in registry_patches]

    def test_read_only_exact_location(self):
        self.assertEqual(sitelist.read_sites(), ({"example.test": ""}, _FIXTURE))
        self.open.assert_called_once_with(
            sitelist.winreg.HKEY_CURRENT_USER, r"Software\AmneziaVPN.ORG\AmneziaVPN\Conf", 0,
            sitelist.winreg.KEY_QUERY_VALUE,
        )
        self.query.assert_called_once_with(self.key, "ExceptSites")
        self.set.assert_not_called()

    def test_read_rejects_noncanonical_encoding(self):
        self.assertEqual(sitelist.decode_sites(_NONCANONICAL), {"a": "", "b": ""})
        self.query.return_value = (_NONCANONICAL, sitelist.winreg.REG_BINARY)
        with self.assertRaisesRegex(ValueError, "в точности"):
            sitelist.read_sites()

    def test_wrong_registry_type_and_absent_value_are_errors(self):
        self.query.return_value = ("value", sitelist.winreg.REG_SZ)
        with self.assertRaisesRegex(ValueError, "REG_BINARY"):
            sitelist.read_sites()
        self.query.side_effect = FileNotFoundError()
        with self.assertRaisesRegex(RuntimeError, "Не удалось прочитать"):
            sitelist.read_sites()
        self.set.assert_not_called()

    def test_matching_write_and_restore_each_read_back(self):
        for expected, updated in ((_FIXTURE, _EMPTY), (_EMPTY, _FIXTURE)):
            with self.subTest(expected=expected):
                self.set.reset_mock()
                self.query.reset_mock()
                self.query.side_effect = [(expected, sitelist.winreg.REG_BINARY), (updated, sitelist.winreg.REG_BINARY)]
                sitelist.replace_sites(expected, updated)
                self.set.assert_called_once_with(self.key, "ExceptSites", 0, sitelist.winreg.REG_BINARY, updated)
                self.assertEqual(self.query.call_count, 2)

    def test_restore_refuses_a_third_party_change(self):
        other = sitelist.encode_sites({"other.test": ["192.0.2.1"]})
        self.query.return_value = (other, sitelist.winreg.REG_BINARY)
        with self.assertRaisesRegex(RuntimeError, "уже изменился"):
            sitelist.replace_sites(_EMPTY, _FIXTURE)
        self.set.assert_not_called()

    def test_noop_requires_match_and_readonly_access(self):
        sitelist.replace_sites(_FIXTURE, _FIXTURE)
        self.assertEqual(self.open.call_args.args[-1], sitelist.winreg.KEY_QUERY_VALUE)
        with self.assertRaisesRegex(RuntimeError, "уже изменился"):
            sitelist.replace_sites(_EMPTY, _EMPTY)
        self.set.assert_not_called()

    def test_failed_readback_surfaces_error_without_retry(self):
        for verification in (
            (_FIXTURE, sitelist.winreg.REG_BINARY), ("value", sitelist.winreg.REG_SZ), PermissionError(),
        ):
            with self.subTest(verification=verification):
                self.set.reset_mock()
                self.query.side_effect = [(_FIXTURE, sitelist.winreg.REG_BINARY), verification]
                with self.assertRaisesRegex(RuntimeError, "после записи"):
                    sitelist.replace_sites(_FIXTURE, _EMPTY)
                self.set.assert_called_once()

    def test_unusable_encoding_never_reaches_registry(self):
        for expected, updated in ((_FIXTURE, _NONCANONICAL), (_NONCANONICAL, _FIXTURE), (_FIXTURE, b"")):
            with self.subTest(expected=expected, updated=updated), self.assertRaises(ValueError):
                sitelist.replace_sites(expected, updated)
        self.open.assert_not_called()
        self.set.assert_not_called()


if __name__ == "__main__":
    unittest.main()
