from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
import os
from PySide6.QtCore import QLockFile
from applist import read_apps, replace_apps, validate_paths, encode_apps
from network import session
from bridge import Connection, DeliveryUnknown


def revision(raw, state):
    return sha256(raw + repr(state).encode()).hexdigest()


@contextmanager
def locked():
    directory = Path(os.environ['LOCALAPPDATA']) / 'AmneziaLive'
    directory.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(directory / 'edit.lock'))
    if not lock.tryLock(0):
        raise RuntimeError('Список уже редактируется в другом окне.')
    try:
        yield directory
    finally:
        lock.unlock()


def check_state(state, old_raw):
    if session() != state or read_apps()[1] != old_raw:
        raise RuntimeError('Подключение или список изменились. Нажмите «Обновить».')


class Backend:
    def snapshot(self):
        paths, raw = read_apps()
        try:
            state = session()
            if not paths:
                raise RuntimeError('Сначала включите разделение с одним приложением в Amnezia.')
            validate_paths(paths)
            return dict(paths=paths, revision=revision(raw, state), online=True, can_apply=True,
                        message='Список из настроек AmneziaVPN.')
        except (OSError, RuntimeError, ValueError) as exc:
            return dict(paths=paths, revision='', online=False, can_apply=False, message=str(exc))

    def apply(self, expected, paths):
        with locked() as directory:
            old, raw = read_apps()
            state = session()
            if not expected or expected != revision(raw, state):
                raise RuntimeError('Список или сеанс изменился. Обновите данные перед применением.')
            validate_paths(old)
            desired = validate_paths(paths)
            updated = encode_apps(desired)
            conn = Connection(state)
            if raw != updated:
                temp = directory / 'previous.tmp'
                temp.write_bytes(raw)
                if temp.read_bytes() != raw:
                    raise RuntimeError('Не удалось проверить резервную копию.')
                temp.replace(directory / 'previous.bin')
            check_state(state, raw)
            try:
                conn.submit(desired)
            except DeliveryUnknown as exc:
                self._restore(state, raw, updated, old, exc, False)
            written = False
            try:
                check_state(state, raw)
                replace_apps(raw, updated)
                written = raw != updated
                check_state(state, updated)
            except Exception as exc:
                self._restore(state, raw, updated, old, exc, written)
            return dict(paths=desired, revision=revision(updated, state), online=True, can_apply=True,
                        message='Служба приняла список. Настройки сохранены. Маршрут каждого приложения отдельно не проверялся.')

    def _restore(self, state, raw, updated, old, cause, written):
        try:
            if session() != state:
                raise RuntimeError('Другой сеанс')
            current = read_apps()[1]
            if current != raw and not (written and current == updated):
                raise RuntimeError('Другой список')
            if current != raw:
                replace_apps(current, raw)
            restore_conn = Connection(state)
            check_state(state, raw)
            restore_conn.submit(old)
            check_state(state, raw)
        except Exception as failure:
            raise RuntimeError('Не удалось подтвердить откат. Обновите список и проверьте подключение Amnezia.') from failure
        hint = 'Нет подтверждения от службы.' if isinstance(cause, DeliveryUnknown) else 'Не удалось сохранить изменение.'
        raise RuntimeError(hint + ' Службе передан прежний список. Нажмите «Обновить».') from cause
