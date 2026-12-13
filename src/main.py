import os
from pathlib import Path
import sys
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication
from backend import Backend
from bridge import Connection
from network import session
from window import MainWindow, SiteSessionWindow
from sites import SiteBackend, protected
from elevation import worker, SiteSession, open_session, user_fingerprint
from PySide6.QtCore import QCoreApplication, QTimer
from routeclient import installed
from updates import VERSION
from theme import native_title_bars


def main():
    local_service = installed()
    if local_service and sys.argv[1:] not in ([], ['--check'], ['--sites-session']):
        return 6
    if len(sys.argv) == 4 and sys.argv[1] == '--route-worker':
        app = QCoreApplication([sys.argv[0]])
        return worker(*sys.argv[2:])
    args = sys.argv[1:]
    check = args == ['--check']
    check_session = args[:1] == ['--check-session']
    elevated = args[:1] == ['--sites-elevated']
    if args == ['--sites-session'] and not local_service:
        try:
            open_session()
            return 0
        except (RuntimeError, OSError):
            return 1
    if check_session or elevated:
        if len(args) != 2 or args[1] != user_fingerprint():
            return 5
    if check or check_session:
        os.environ['QT_QPA_PLATFORM'] = 'offscreen'
    app = QApplication([sys.argv[0]])
    app.setApplicationName('Amnezia Live')
    app.setApplicationVersion(VERSION)
    app.setStyle('Fusion')
    native_title_bars(app)
    app.setWindowIcon(QIcon(str(Path(__file__).with_name('app.ico'))))
    if elevated or check_session:
        editor = SiteSession()
        try:
            editor.check()
        except RuntimeError:
            return 2
        sites = SiteBackend(editor)
        window = SiteSessionWindow(sites)
        try:
            if check_session:
                panel = window._site_panel
                app.processEvents()
                initial = panel._snapshot
                if not initial or not initial['can_apply']:
                    return 3
                for _ in range(2):
                    editor.check()
                    protected()
                    snap = sites.snapshot()
                    if not snap['can_apply'] or snap['revision'] != initial['revision']:
                        return 4
                return 0
            window.show()
            return app.exec()
        finally:
            # The event loop is stopped. No more edits are accepted while
            # monitoring existing rules until removal or the end of this VPN.
            editor.finish()
    window = MainWindow(Backend(), SiteBackend(service=local_service),
                        open_session=None if local_service else open_session)
    if local_service and args == ['--sites-session']:
        QTimer.singleShot(0, window, lambda: window._tabs.setCurrentIndex(1))
    if check:
        protected()
        app.processEvents()
        window._tabs.setCurrentIndex(1)
        app.processEvents()
        panel = window._site_panel
        state = session()
        conn = Connection(state)
        ok = (window._snapshot and window._snapshot['can_apply'] and
              window._table.rowCount() == len(window._snapshot['paths']) and
              conn.rep.isReplicaValid() and session() == state and panel._snapshot and
              panel._snapshot['can_apply'] and panel._table.rowCount() == len(panel._snapshot['sites']))
        return 0 if ok else 1
    window.show()
    return app.exec()


if __name__ == '__main__':
    sys.exit(main())
