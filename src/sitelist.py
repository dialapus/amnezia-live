from collections.abc import Mapping
import struct
import winreg


_REG_KEY = r"Software\AmneziaVPN.ORG\AmneziaVPN\Conf"
_REG_VALUE = "ExceptSites"
_VARIANT_PREFIX = "@Variant("
_VARIANT_MAP = 8
_STRING = 10
_STRING_LIST = 11
_UINT32 = struct.Struct(">I")
_NULL_STRING = 0xFFFFFFFF


class _SiteStream:
    def __init__(self, payload: bytes):
        self.payload = payload
        self.offset = 0

    def take(self, size: int) -> bytes:
        end = self.offset + size
        if end > len(self.payload):
            raise ValueError("Данные списка сайтов AmneziaVPN обрезаны.")
        value = self.payload[self.offset:end]
        self.offset = end
        return value

    def number(self) -> int:
        return _UINT32.unpack(self.take(_UINT32.size))[0]

    def count(self, minimum_item_size: int) -> int:
        count = self.number()
        if count > (len(self.payload) - self.offset) // minimum_item_size:
            raise ValueError("Число элементов превышает размер списка сайтов AmneziaVPN.")
        return count

    def string(self) -> str:
        size = self.number()
        if size == _NULL_STRING or size % 2:
            raise ValueError("Некорректный размер строки списка сайтов AmneziaVPN.")
        try:
            return self.take(size).decode("utf-16-be")
        except UnicodeError as exc:
            raise ValueError("Некорректная строка UTF-16 в списке сайтов AmneziaVPN.") from exc


def decode_sites(raw: bytes) -> dict[str, str | list[str]]:
    if not isinstance(raw, bytes):
        raise ValueError("Для списка сайтов AmneziaVPN ожидались двоичные данные.")
    try:
        variant = raw.decode("utf-16-le")
        if not variant.startswith(_VARIANT_PREFIX) or not variant.endswith(")"):
            raise ValueError("Не распознана оболочка списка сайтов AmneziaVPN.")
        payload = variant[len(_VARIANT_PREFIX):-1].encode("latin1")
    except UnicodeError as exc:
        raise ValueError("Некорректная кодировка списка сайтов AmneziaVPN.") from exc

    stream = _SiteStream(payload)
    if stream.number() != _VARIANT_MAP:
        raise ValueError("Для списка сайтов AmneziaVPN ожидался QVariantMap.")
    sites: dict[str, str | list[str]] = {}
    # A map entry needs at least a key length, a type ID and a string length or list count.
    for _ in range(stream.count(12)):
        key = stream.string()
        if key in sites:
            raise ValueError("В списке сайтов AmneziaVPN повторяется ключ.")
        kind = stream.number()
        if kind == _STRING:
            sites[key] = stream.string()
        elif kind == _STRING_LIST:
            sites[key] = [stream.string() for _ in range(stream.count(4))]
        else:
            raise ValueError("Не распознан тип значения списка сайтов AmneziaVPN.")
    if stream.offset != len(payload):
        raise ValueError("После списка сайтов AmneziaVPN остались лишние данные.")
    return sites


def _string_bytes(value: str) -> bytes:
    if not isinstance(value, str):
        raise ValueError("В списке сайтов AmneziaVPN ожидалась строка.")
    try:
        return value.encode("utf-16-be")
    except UnicodeError as exc:
        raise ValueError("Некорректная строка UTF-16 в списке сайтов AmneziaVPN.") from exc


def _write_string(payload: bytearray, value: bytes) -> None:
    payload.extend(_UINT32.pack(len(value)))
    payload.extend(value)


def encode_sites(sites: Mapping[str, str | list[str]]) -> bytes:
    if not isinstance(sites, Mapping):
        raise ValueError("Для списка сайтов AmneziaVPN ожидалось отображение ключей в значения.")
    payload = bytearray(_UINT32.pack(_VARIANT_MAP) + _UINT32.pack(len(sites)))
    # QString keys in this stream are ordered by their UTF-16 code units.
    entries = sorted((_string_bytes(key), value) for key, value in sites.items())
    for key, value in entries:
        _write_string(payload, key)
        if isinstance(value, str):
            payload.extend(_UINT32.pack(_STRING))
            _write_string(payload, _string_bytes(value))
        elif isinstance(value, list):
            payload.extend(_UINT32.pack(_STRING_LIST))
            payload.extend(_UINT32.pack(len(value)))
            for item in value:
                _write_string(payload, _string_bytes(item))
        else:
            raise ValueError("В списке сайтов AmneziaVPN ожидалась строка или список строк.")
    return (_VARIANT_PREFIX + payload.decode("latin1") + ")").encode("utf-16-le")


def _decode_exact(raw: bytes) -> dict[str, str | list[str]]:
    sites = decode_sites(raw)
    if encode_sites(sites) != raw:
        raise ValueError("Не удалось в точности воспроизвести исходные данные списка сайтов AmneziaVPN.")
    return sites


def _query_sites(key) -> bytes:
    raw, kind = winreg.QueryValueEx(key, _REG_VALUE)
    if kind != winreg.REG_BINARY:
        raise ValueError("Тип параметра Conf/ExceptSites в реестре отличается от REG_BINARY.")
    return raw


def read_sites() -> tuple[dict[str, str | list[str]], bytes]:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _REG_KEY, 0, winreg.KEY_QUERY_VALUE) as key:
            raw = _query_sites(key)
    except OSError as exc:
        raise RuntimeError("Не удалось прочитать параметр Conf/ExceptSites в реестре.") from exc
    return _decode_exact(raw), raw


class WrittenUnconfirmed(RuntimeError):
    """SetValueEx succeeded but independent readback did not confirm the bytes."""


def replace_sites(expected: bytes, updated: bytes) -> None:
    """Compare and verify registry bytes. A caller may restore with the arguments reversed."""
    _decode_exact(expected)
    _decode_exact(updated)
    access = winreg.KEY_QUERY_VALUE
    if expected != updated:
        access |= winreg.KEY_SET_VALUE
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _REG_KEY, 0, access) as key:
            current = _query_sites(key)
            if current != expected:
                raise RuntimeError("Список сайтов AmneziaVPN уже изменился. Обновите список и повторите действие.")
            if current == updated:
                return

            winreg.SetValueEx(key, _REG_VALUE, 0, winreg.REG_BINARY, updated)
            try:
                confirmed = _query_sites(key)
            except (OSError, ValueError) as exc:
                raise WrittenUnconfirmed("Не удалось прочитать список сайтов AmneziaVPN после записи.") from exc
            if confirmed != updated:
                raise WrittenUnconfirmed("Прочитанный после записи список сайтов AmneziaVPN отличается от записанного.")
    except OSError as exc:
        raise RuntimeError("Не удалось изменить параметр Conf/ExceptSites в реестре.") from exc
