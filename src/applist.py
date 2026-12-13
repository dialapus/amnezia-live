import ctypes
from ctypes import wintypes
import json
import ntpath
import os
from pathlib import PureWindowsPath
import re
import stat
import struct
import winreg


_REG_KEY = r"Software\AmneziaVPN.ORG\AmneziaVPN\Conf"
_REG_VALUE = "ExceptApps"
_VARIANT_PREFIX = "@Variant("
_JSON_ARRAY_TYPE = 0x90
_ENTRY_KEYS = {"appName", "appPath", "packageName"}
_MAX_APPS = 128
_MAX_PATH_UNITS = 255
_DRIVE_TYPES_LOCAL = {2, 3}  # DRIVE_REMOVABLE, DRIVE_FIXED
_INVALID_ATTRIBUTES = 0xFFFFFFFF
_DRIVE_LETTER = re.compile(r"[A-Za-z]:")
_INVALID_PATH_CHARS = re.compile(r'[\x00-\x1f<>:"|?*]')

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.GetDriveTypeW.argtypes = (wintypes.LPCWSTR,)
_kernel32.GetDriveTypeW.restype = wintypes.UINT
_kernel32.GetVolumeInformationW.argtypes = (
    wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD,
    wintypes.LPDWORD, wintypes.LPDWORD, wintypes.LPDWORD,
    wintypes.LPWSTR, wintypes.DWORD,
)
_kernel32.GetVolumeInformationW.restype = wintypes.BOOL
_kernel32.GetFileAttributesW.argtypes = (wintypes.LPCWSTR,)
_kernel32.GetFileAttributesW.restype = wintypes.DWORD
_kernel32.GetSystemWindowsDirectoryW.argtypes = (wintypes.LPWSTR, wintypes.UINT)
_kernel32.GetSystemWindowsDirectoryW.restype = wintypes.UINT


def _windows_path(path: str) -> str:
    if not isinstance(path, str):
        raise ValueError("Путь к приложению должен быть строкой.")

    path = path.replace("/", "\\")
    drive, tail = ntpath.splitdrive(path)
    if not _DRIVE_LETTER.fullmatch(drive) or not tail.startswith("\\"):
        raise ValueError(f"Укажите абсолютный путь на локальном диске: {path!r}.")

    parts = tail[1:].split("\\")
    if any(
        not part or part.endswith((".", " ")) or _INVALID_PATH_CHARS.search(part)
        or PureWindowsPath(part).is_reserved()
        for part in parts
    ):
        raise ValueError(f"Недопустимый компонент пути Windows: {path!r}.")
    if ntpath.splitext(parts[-1])[1].lower() != ".exe":
        raise ValueError(f"Укажите путь к файлу .exe: {path!r}.")
    return path


def _check_path_length(path: str) -> None:
    try:
        path_units = len(path.encode("utf-16-le")) // 2
    except UnicodeError as exc:
        raise ValueError(f"Некорректные символы Unicode в пути: {path!r}.") from exc
    if path_units > _MAX_PATH_UNITS:
        raise ValueError(f"Путь длиннее {_MAX_PATH_UNITS} знаков UTF-16: {path!r}.")


def _system_windows_directory() -> str:
    buffer = ctypes.create_unicode_buffer(32768)
    size = _kernel32.GetSystemWindowsDirectoryW(buffer, len(buffer))
    if not 0 < size < len(buffer):
        raise RuntimeError("Не удалось определить системный каталог Windows.")
    return ntpath.normcase(buffer.value)


def _check_system_path(path: str, system_dir: str) -> None:
    normalized = ntpath.normcase(path)
    if normalized == system_dir or normalized.startswith(system_dir + "\\"):
        raise ValueError(f"Файл находится в системном каталоге Windows: {path!r}.")


def _check_local_ntfs(root: str) -> None:
    if _kernel32.GetDriveTypeW(root) not in _DRIVE_TYPES_LOCAL:
        raise ValueError(f"Диск {root!r} должен быть локальным.")

    filesystem = ctypes.create_unicode_buffer(32)
    if not _kernel32.GetVolumeInformationW(root, None, 0, None, None, None, filesystem, len(filesystem)):
        raise ValueError(f"Не удалось проверить файловую систему диска {root!r}.")
    if filesystem.value != "NTFS":
        raise ValueError(f"Файловая система диска {root!r} должна быть NTFS.")


def _canonical_exe(path: str, system_dir: str) -> str:
    _check_path_length(path)
    _check_system_path(path, system_dir)
    root, rest = path[:3], path[3:]
    _check_local_ntfs(root)

    component = root
    for part in rest.split("\\"):
        component = ntpath.join(component, part)
        attributes = _kernel32.GetFileAttributesW(component)
        if attributes == _INVALID_ATTRIBUTES:
            raise ValueError(f"Путь недоступен или не существует: {component!r}.")
        if attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"Точка повторной обработки Windows запрещена: {component!r}.")

    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            raise ValueError(f"Путь должен указывать на обычный файл: {path!r}.")
        canonical = _windows_path(os.path.realpath(path, strict=True))
    except OSError as exc:
        raise ValueError(f"Не удалось проверить файл: {path!r}.") from exc

    _check_path_length(canonical)
    _check_system_path(canonical, system_dir)
    if ntpath.normcase(canonical[:3]) != ntpath.normcase(root):
        _check_local_ntfs(canonical[:3])
    return canonical


def validate_paths(paths: list[str]) -> list[str]:
    if not 1 <= len(paths) <= _MAX_APPS:
        raise ValueError(f"Укажите от 1 до {_MAX_APPS} приложений.")

    system_dir = _system_windows_directory()
    result = []
    seen = set()
    for path in paths:
        canonical = _canonical_exe(_windows_path(path), system_dir)
        normalized = ntpath.normcase(canonical)
        if normalized in seen:
            raise ValueError(f"Приложение указано несколько раз: {canonical!r}.")
        seen.add(normalized)
        result.append(canonical)
    return result


def encode_apps(paths: list[str]) -> bytes:
    if not 1 <= len(paths) <= _MAX_APPS:
        raise ValueError(f"Укажите от 1 до {_MAX_APPS} приложений.")

    entries = []
    for path in paths:
        path = _windows_path(path)
        _check_path_length(path)
        entries.append({"appName": ntpath.basename(path), "appPath": path.replace("\\", "/"), "packageName": ""})

    data = json.dumps(entries, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    payload = struct.pack(">II", _JSON_ARRAY_TYPE, len(data)) + data
    return (_VARIANT_PREFIX + payload.decode("latin1") + ")").encode("utf-16-le")


def _unique_json_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("В записи списка исключений повторяются поля JSON.")
    return fields


def decode_apps(raw: bytes) -> list[str]:
    if not isinstance(raw, bytes):
        raise ValueError("Для списка исключений ожидались двоичные данные.")
    try:
        variant = raw.decode("utf-16-le")
    except UnicodeError as exc:
        raise ValueError("Некорректная кодировка списка исключений AmneziaVPN.") from exc
    if not variant.startswith(_VARIANT_PREFIX) or not variant.endswith(")"):
        raise ValueError("Не распознана оболочка списка исключений AmneziaVPN.")

    try:
        payload = variant[len(_VARIANT_PREFIX):-1].encode("latin1")
    except UnicodeError as exc:
        raise ValueError("Некорректное содержимое списка исключений AmneziaVPN.") from exc
    if len(payload) < 8:
        raise ValueError("Отсутствует заголовок списка исключений AmneziaVPN.")
    type_id, data_size = struct.unpack_from(">II", payload)
    data = payload[8:]
    if type_id != _JSON_ARRAY_TYPE or data_size != len(data):
        raise ValueError("Не совпадает тип или размер списка исключений AmneziaVPN.")

    try:
        entries = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_json_fields)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("Не удалось разобрать JSON списка исключений AmneziaVPN.") from exc
    if not isinstance(entries, list):
        raise ValueError("Ожидался JSON-массив списка исключений AmneziaVPN.")

    paths = []
    for index, entry in enumerate(entries, 1):
        if not isinstance(entry, dict) or entry.keys() != _ENTRY_KEYS or entry["packageName"] != "":
            raise ValueError(f"Не распознаны поля записи {index} списка исключений AmneziaVPN.")
        path = _windows_path(entry["appPath"])
        if entry["appName"] != ntpath.basename(path):
            raise ValueError(f"В записи {index} списка исключений AmneziaVPN указано особое имя приложения.")
        paths.append(path)
    return paths


def _query_apps(key) -> bytes:
    raw, kind = winreg.QueryValueEx(key, _REG_VALUE)
    if kind != winreg.REG_BINARY:
        raise ValueError("Тип параметра Conf/ExceptApps в реестре отличается от REG_BINARY.")
    return raw


def read_apps() -> tuple[list[str], bytes]:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _REG_KEY, 0, winreg.KEY_QUERY_VALUE) as key:
            raw = _query_apps(key)
    except OSError as exc:
        raise RuntimeError("Не удалось прочитать параметр Conf/ExceptApps в реестре.") from exc
    return decode_apps(raw), raw


def replace_apps(expected: bytes, desired: bytes) -> None:
    decode_apps(expected)
    decode_apps(desired)
    access = winreg.KEY_QUERY_VALUE
    if expected != desired:
        access |= winreg.KEY_SET_VALUE
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _REG_KEY, 0, access) as key:
            current = _query_apps(key)
            if current != expected:
                raise RuntimeError("Список исключений AmneziaVPN уже изменился. Обновите список и повторите действие.")
            if current == desired:
                return

            winreg.SetValueEx(key, _REG_VALUE, 0, winreg.REG_BINARY, desired)
            try:
                confirmed = _query_apps(key)
            except (OSError, ValueError) as exc:
                raise RuntimeError("Не удалось прочитать список исключений AmneziaVPN после записи.") from exc
            if confirmed != desired:
                raise RuntimeError("Прочитанный после записи список исключений AmneziaVPN отличается от записанного.")
    except OSError as exc:
        raise RuntimeError("Не удалось изменить параметр Conf/ExceptApps в реестре.") from exc
