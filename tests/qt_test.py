from pathlib import Path
import os, subprocess, sys, time, uuid
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from PySide6.QtCore import QCoreApplication, QUrl, QObject, Slot, QTimer
from PySide6.QtRemoteObjects import QRemoteObjectHost, RepFile
from PySide6.QtNetwork import QHostAddress
import bridge
from network import Session

app = QCoreApplication(sys.argv)
test_paths = [r'C:\Temp\Демо.exe', r'C:\Another\also.exe']
state = Session(os.getpid(), 1, 17, 6, 'test', ())


contract = RepFile(Path(__file__).resolve().parents[1].joinpath('src/ipc_interface.rep').read_text())


class Dummy(contract.source['IpcInterface']):
    def enablePeerTraffic(self, obj):
        ok = obj == bridge.payload(state, test_paths)
        print('exact' if ok else 'bad-payload', flush=True)
        return ok


if len(sys.argv) == 2:
    name = sys.argv[1]
    host = QRemoteObjectHost(QUrl('local:' + name))
    obj = Dummy()
    assert host.enableRemoting(obj, 'IpcInterface')
    QTimer.singleShot(15000, app.quit)
    print(os.getpid(), flush=True)
    app.exec()
else:
    bridge.PIPE = 'AmneziaLiveTest-' + uuid.uuid4().hex
    proc = subprocess.Popen([sys.executable, __file__, bridge.PIPE], stdout=subprocess.PIPE, text=True)
    try:
        host_pid = int(proc.stdout.readline().strip())
        st = Session(host_pid, 1, 17, 6, 'test', ())
        client = bridge.Connection(st)
        meta = client.rep.metaObject()
        method = meta.method(meta.indexOfMethod('enablePeerTraffic(QJsonObject)'))
        print('method',method.typeName(), method.parameterTypes(), method.returnType(), flush=True)
        import gc
        for _ in range(25):
            client.submit(test_paths)
            assert proc.stdout.readline().strip() == 'exact'
            gc.collect()
        print('Mock QtRO accepted the exact payload 25 times.')
    finally:
        proc.terminate()
        proc.wait(5)
