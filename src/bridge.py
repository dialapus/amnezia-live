"""AmneziaVPN 5.1.1.10 local Qt Remote Objects interface. No service installation."""
import ctypes
from ctypes import wintypes as wt
import shiboken6
import PySide6
from PySide6.QtNetwork import QLocalSocket
from PySide6.QtRemoteObjects import QRemoteObjectNode, QRemoteObjectPendingCall
from PySide6.QtCore import QJsonDocument, QMetaObject, Q_ARG, Q_RETURN_ARG, Qt


PIPE = 'local:AmneziaVpnIpcInterface'


class DeliveryUnknown(RuntimeError):
    pass


def payload(state, paths):
    if not paths or state.vpn <= 0 or state.physical <= 0 or state.vpn == state.physical:
        raise ValueError('Не определены приложения или адаптеры.')
    return {
        'vpnAdapterIndex': state.vpn,
        'inetAdapterIndex': state.physical,
        'splitTunnelType': 2,
        'splitTunnelApps': [p.replace('\\', '/') for p in paths],
    }


def pipe_owner(sock):
    get_pid = ctypes.WinDLL('kernel32', use_last_error=True).GetNamedPipeServerProcessId
    get_pid.argtypes = (wt.HANDLE, wt.LPDWORD)
    get_pid.restype = wt.BOOL
    pid = wt.DWORD()
    if not get_pid(int(sock.socketDescriptor()), ctypes.byref(pid)):
        raise RuntimeError('Не удалось проверить владельца канала AmneziaVPN.')
    return pid.value


class Connection:
    def __init__(self, state):
        if PySide6.__version__ != '6.11.1':
            raise RuntimeError('Для этой версии редактора требуется PySide6 6.11.1.')
        self.state = state
        self.node = QRemoteObjectNode()
        self.sock = QLocalSocket()
        self.sock.connectToServer(PIPE)
        if not self.sock.waitForConnected(2500):
            raise RuntimeError('Не удалось подключиться к локальной службе AmneziaVPN.')
        if pipe_owner(self.sock) != state.service:
            self.sock.abort()
            raise RuntimeError('Канал не принадлежит работающей службе AmneziaVPN.')
        self.node.addClientSideConnection(self.sock)
        self.rep = self.node.acquireDynamic('IpcInterface')
        if not self.rep.waitForSource(3500) or not self.rep.isReplicaValid():
            raise RuntimeError('Служба AmneziaVPN не предоставила интерфейс.')
        meta = self.rep.metaObject()
        index = meta.indexOfMethod('enablePeerTraffic(QJsonObject)')
        if index < 0 or meta.method(index).typeName() != 'QRemoteObjectPendingCall':
            raise RuntimeError('Версия интерфейса AmneziaVPN не совпала.')

    def submit(self, paths):
        if not self.rep.isReplicaValid() or pipe_owner(self.sock) != self.state.service:
            raise RuntimeError('Соединение со службой изменилось.')
        data = payload(self.state, paths)
        obj = QJsonDocument.fromVariant(data).object()
        if obj != data:
            raise RuntimeError('Ошибка преобразования списка для Qt.')
        # PySide 6.11.1 converts a plain dict to QVariantMap and loses the JSON object.
        # Keep the Qt holder alive and copy its actual pending call before waiting.
        arg = Q_ARG('QJsonObject', obj)
        holder = Q_RETURN_ARG('QRemoteObjectPendingCall')
        try:
            returned = QMetaObject.invokeMethod(self.rep, 'enablePeerTraffic', Qt.DirectConnection, holder, arg)
            if not isinstance(returned, QRemoteObjectPendingCall):
                raise DeliveryUnknown('Неожиданный тип ответа службы.')
            saved = shiboken6.wrapInstance(int(holder.data()), QRemoteObjectPendingCall)
            call = QRemoteObjectPendingCall(saved)
            if not call.waitForFinished(5000) or call.error() != QRemoteObjectPendingCall.Error.NoError or call.returnValue() is not True:
                raise DeliveryUnknown('Нет подтверждения от службы.')
        except Exception as exc:
            raise DeliveryUnknown('Служба не подтвердила приём списка.') from exc
