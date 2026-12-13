"""User-initiated release check. Never download or execute an installer."""
import re
from PySide6.QtCore import QObject, QUrl, Signal
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkRequest, QNetworkReply

VERSION = '1.4.0'
RELEASES = 'https://github.com/dialapus/amnezia-live/releases'
LATEST = RELEASES + '/latest'


def release_info(location):
    match = re.fullmatch(re.escape(RELEASES) + r'/tag/v([0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5})', location)
    if not match:
        raise ValueError('Не удалось проверить адрес релиза на GitHub.')
    version = match.group(1)
    newer = tuple(map(int, version.split('.'))) > tuple(map(int, VERSION.split('.')))
    return version, newer


class UpdateCheck(QObject):
    finished = Signal(str, bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.manager = QNetworkAccessManager(self)
        self.reply = None

    def start(self):
        if self.reply is not None:
            return
        request = QNetworkRequest(QUrl(LATEST))
        request.setTransferTimeout(12000)
        request.setAttribute(QNetworkRequest.RedirectPolicyAttribute, QNetworkRequest.ManualRedirectPolicy)
        request.setRawHeader(b'User-Agent', b'AmneziaLive-UpdateCheck')
        self.reply = self.manager.head(request)
        self.reply.finished.connect(self._result)

    def _result(self):
        reply, self.reply = self.reply, None
        try:
            status = reply.attribute(QNetworkRequest.HttpStatusCodeAttribute)
            if reply.error() != QNetworkReply.NoError or status not in (301, 302, 303, 307, 308):
                raise ValueError('Не удалось проверить версию на GitHub. Проверьте подключение и попробуйте снова.')
            location = QUrl(LATEST).resolved(reply.attribute(QNetworkRequest.RedirectionTargetAttribute)).toString()
            version, newer = release_info(location)
            text = (f'Доступна версия {version}. Ваша версия — {VERSION}.' if newer
                    else f'Обновлений нет. Ваша версия — {VERSION}, на GitHub — {version}.')
        except (TypeError, ValueError) as exc:
            text, newer = str(exc), False
        finally:
            reply.deleteLater()
        self.finished.emit(text, newer)
