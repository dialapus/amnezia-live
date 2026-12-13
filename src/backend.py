from contextlib import contextmanager
from hashlib import sha256
import stat
import history
from PySide6.QtCore import QLockFile
from applist import read_apps, replace_apps, validate_paths, encode_apps
from network import session
from bridge import Connection, DeliveryUnknown


def revision(raw, state):
    return sha256(raw + repr(state).encode()).hexdigest()


@contextmanager
def locked():
    directory = history.directory(create=True)
    with history.pinned_directory(directory):
        path = directory / 'edit.lock'
        try:
            info = path.lstat()
        except FileNotFoundError:
            pass
        else:
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
                    info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                raise RuntimeError('Небезопасный путь к файлу блокировки.')
        lock = QLockFile(str(path))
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
            return dict(paths=paths, revision=revision(raw, state), profile=state.profile, online=True, can_apply=True,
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
                check_state(state, raw)
                history.remember(directory, 'apps', raw, state.profile)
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
            return dict(paths=desired, revision=revision(updated, state), profile=state.profile, online=True, can_apply=True,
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
