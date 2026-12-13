"""Render the real Qt widgets offscreen with sample data.

From the repository root:
    .build/venv/Scripts/python.exe tests/style_preview.py OUTPUT_DIR
"""

import argparse
import ntpath
import os
from pathlib import Path
import sys
from unittest.mock import Mock, patch

os.environ['QT_QPA_PLATFORM'] = 'offscreen'
sys.dont_write_bytecode = True

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import QApplication, QListWidget, QWidget

from site_ui_smoke import FakeBackend, FakeSites, MainWindow, SiteSessionWindow
import history
import processpicker
import sitepanel
from dnsrefresh import DNSChange


PROGRAMS = [
    r'C:\Demo\Cirrus\cirrus.exe',
    r'C:\Demo\LumaShelf\lumashelf.exe',
    r'C:\Demo\NorthNote\northnote.exe',
    r'C:\Demo\PixelLoom\pixelloom.exe',
    r'C:\Demo\RippleDesk\rippledesk.exe',
    r'C:\Demo\SableCast\sablecast.exe',
]

SITES = {
    'atlas.example': ['192.0.2.24', '192.0.2.25'],
    'cloud.example': ['198.51.100.16'],
    'desk.example': ['203.0.113.54', '203.0.113.55'],
    'media.example': ['192.0.2.74'],
    '203.0.113.12': '',
    '198.51.100.128/25': '',
}


def sample_sites(mapping):
    sites = FakeSites(mapping)
    sites.routes = {}
    for key, addresses in mapping.items():
        if '/' in key:
            sites.routes[key] = ('unknown', 'Подсеть', 'Маршрут зависит от адреса внутри подсети.')
        else:
            detail = '\n'.join(f'{addr}: основной адаптер' for addr in addresses or [key])
            sites.routes[key] = ('ok', 'Напрямую', detail)
    return sites


def capture(widget, path):
    widget.show()
    QApplication.processEvents()
    QApplication.processEvents()
    focus = QApplication.focusWidget()
    if focus is not None:
        focus.clearFocus()
    for child in [widget, *widget.findChildren(QWidget)]:
        if child.underMouse():
            QApplication.sendEvent(child, QEvent(QEvent.Type.Leave))
            child.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, False)
    image = widget.grab()
    if image.isNull() or not image.save(str(path)):
        raise OSError(f'Could not save {path}')
    print(f'{path.name} {image.width()}x{image.height()}')


def capture_dialogs(window, output):
    running = [(ntpath.basename(path), path) for path in reversed(PROGRAMS)]
    with patch.object(processpicker, '_running_apps', return_value=running):
        picker = processpicker._ProcessPicker(window)
    for row in (1, 3):
        for column in range(picker._table.columnCount()):
            picker._table.item(row, column).setSelected(True)
    capture(picker, output / 'picker.png')
    picker.close()

    panel = window._site_panel
    previous = {**SITES, 'atlas.example': ['192.0.2.24'], 'help.example': ['192.0.2.80']}
    del previous['media.example']
    versions = [dict(list(SITES.items())[:count]) for count in (2, 3, 4, 5)] + [previous]
    entries = [history._Entry(1_796_211_000_000 + index * 93_600_000, b'', sites)
               for index, sites in enumerate(versions)]
    journal = history._HistoryDialog(panel, 'sites', SITES, entries)
    capture(journal, output / 'history.png')
    journal.close()

    changes = {
        'atlas.example': DNSChange(tuple(SITES['atlas.example']), ('192.0.2.25', '192.0.2.26')),
        'cloud.example': DNSChange(tuple(SITES['cloud.example']), ('198.51.100.16', '198.51.100.17')),
        'desk.example': DNSChange(tuple(SITES['desk.example']), ('203.0.113.58',)),
        'media.example': DNSChange(tuple(SITES['media.example']), ('192.0.2.76',)),
    }
    panel._show_dns_review(changes, SITES, panel._snapshot['revision'])
    review = panel._dns_dialog
    review.findChild(QListWidget).item(0).setCheckState(Qt.CheckState.Checked)
    capture(review, output / 'dns.png')
    review.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('output', type=Path, help='Directory for the PNG previews')
    output = parser.parse_args().output
    output.mkdir(parents=True, exist_ok=True)

    app = QApplication([])
    app.setApplicationName('Amnezia Live')
    app.setStyle('Fusion')
    # The Windows offscreen platform does not discover the desktop fonts.
    font_dir = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'Fonts'
    for filename in ('segoeui.ttf', 'segoeuib.ttf', 'seguisb.ttf', 'consola.ttf'):
        if QFontDatabase.addApplicationFont(str(font_dir / filename)) == -1:
            raise RuntimeError(f'Could not load preview font {filename}')
    app.setFont(QFont('Segoe UI', 9))

    backend = FakeBackend()
    backend.paths = PROGRAMS[:-1]
    settings = Mock()
    settings.value.side_effect = lambda _key, default, **_options: default
    with patch.object(sitepanel, 'QSettings', return_value=settings):
        window = MainWindow(backend, sample_sites(SITES))
        window.show()
        app.processEvents()
        window._stage_files(PROGRAMS[-1:])
        window._table.clearSelection()
        window._table.scrollToTop()
        capture(window, output / 'apps.png')
        window._reset_button.click()
        window._tabs.setCurrentIndex(1)
        capture(window, output / 'sites.png')
        capture_dialogs(window, output)

        window.resize(window.minimumSize())
        capture(window, output / 'sites-small.png')
        window._tabs.setCurrentIndex(0)
        capture(window, output / 'apps-small.png')
        window.close()

        session_sites = dict(SITES)
        del session_sites['media.example']
        session = SiteSessionWindow(sample_sites(session_sites))
        capture(session, output / 'session.png')
        session.close()


if __name__ == '__main__':
    main()
