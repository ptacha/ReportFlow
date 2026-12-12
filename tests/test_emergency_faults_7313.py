from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

import main
from app.error_reporting import safe_exception_report, safe_exception_text

ROOT = Path(__file__).resolve().parents[1]

# Runs production main(), application class and all three Python exception hooks
# in an isolated, real Qt event loop. Only storage and the window constructor are
# replaced by a visible fault-injection QWidget. MessageBoxW is an interface
# bridge; its failure paths display and acknowledge a real Qt QMessageBox.
_CHILD = r'''
import ctypes
import importlib
import json
import os
from pathlib import Path
import sys
import threading
import time
import types

ROOT=Path(sys.argv[1])
sys.path.insert(0,str(ROOT))
CASE=sys.argv[3]
OUT=Path(sys.argv[2]) / 'trace.jsonl'
OUT.write_text('')
LOGDIR=Path(sys.argv[2]) / 'application'
LOGDIR.mkdir(exist_ok=True)
GUI_THREAD=threading.get_ident()
state={'heartbeats':0,'window':None,'notices':0,'exits':0,'shown':False}
def rec(kind,**more):
    row=dict(kind=kind,thread=threading.get_ident(),gui_thread=threading.get_ident()==GUI_THREAD,**more)
    with OUT.open('a') as f: f.write(json.dumps(row,ensure_ascii=True)+'\n')

import main
main.ensure_supported_python=lambda: rec('version_guard_bypassed',real_version=sys.version)
main.application_dir=lambda: LOGDIR
if CASE=='log_oserror':
    blocked=LOGDIR/'not_a_directory'
    blocked.write_text('blocked')
    main.startup_log_path=lambda: blocked/'startup_error.log'

from PySide6.QtCore import QCoreApplication,QEvent,QObject,Qt,QThread,QTimer
from PySide6.QtWidgets import QApplication,QWidget,QMessageBox
real_notify=QApplication.notify
real_exit=QApplication.exit
def traced_exit(self,code=0):
    state['exits']+=1
    rec('exit_requested',code=code,visible=state['shown'],notices=state['notices'])
    return real_exit(code)
QApplication.exit=traced_exit

def bridged_message_box(*args):
    state['notices']+=1
    rec('native_notification_bridge',message=args[1],visible=state['shown'],heartbeats=state['heartbeats'])
    if CASE in {'messagebox_error','messagebox_error_windowed','messagebox_error_background','startup_native_error'}: raise OSError('simulated native MessageBox failure')
    if CASE in {'messagebox_zero','messagebox_zero_background'}: return 0
    rec('native_notification_presented_bridge')
    if CASE=='concurrent':time.sleep(0.05)
    if CASE=='reentrant': main.trigger_emergency_shutdown(ValueError,ValueError('second fatal while displaying first'))
    return 1
ctypes.windll=types.SimpleNamespace(user32=types.SimpleNamespace(MessageBoxW=bridged_message_box))
main.os=types.SimpleNamespace(name='nt')
if CASE=='messagebox_error_windowed':
    sys.stdout=None
    sys.stderr=None

if CASE=='notify_super_error':
    def raising_notify(self,receiver,event):
        if receiver.objectName()=='force_notify_error' and event.type()==QEvent.Type.User:
            rec('notify_error_injected')
            raise RuntimeError('notify-super-fault')
        return real_notify(self,receiver,event)
    QApplication.notify=raising_notify

class BadStringError(Exception):
    def __str__(self):raise ValueError('broken __str__')

class ProbeWindow(QWidget):
    def __init__(self,**kw):
        if CASE=='startup_error':raise RuntimeError('startup-constructor-fault')
        if CASE=='startup_bad_string':raise BadStringError('bad-string-startup')
        if CASE=='startup_native_error':raise RuntimeError('startup-native-failure')
        super().__init__()
        state['window']=self
        self.setObjectName('force_notify_error')
        self.setWindowTitle('Fatal fault probe')
        self.resize(800,500)
        self.tick=QTimer(self)
        self.tick.timeout.connect(self.heartbeat)
        self.tick.start(10)
        QTimer.singleShot(120,self.inject)
        QTimer.singleShot(1800,self.timeout)
        app=QApplication.instance()
        app.emergencyExitRequested.connect(lambda:rec('emergency_signal_gui_delivery'),Qt.ConnectionType.QueuedConnection)
    def open_workspace(self):
        self.show()
        state['shown']=True
        rec('window_shown',visible=self.isVisible())
    def heartbeat(self):state['heartbeats']+=1
    def event(self,event):
        if CASE=='event_handler' and event.type()==QEvent.Type.User:
            rec('event_error_injected')
            raise RuntimeError('event-handler-fault')
        return super().event(event)
    def inject(self):
        rec('fault_injection',visible=self.isVisible(),heartbeats=state['heartbeats'],sys_hook=sys.excepthook.__name__,thread_hook=threading.excepthook.__name__,unraisable_hook=sys.unraisablehook.__name__)
        if CASE in {'event_handler','notify_super_error'}:
            QCoreApplication.postEvent(self,QEvent(QEvent.Type.User))
        elif CASE in {'background_thread','messagebox_error_background','messagebox_zero_background'}:
            def fail():raise RuntimeError('background-thread-fault')
            t=threading.Thread(target=fail,name='failing-thread'); t.start()
        elif CASE=='concurrent':
            barrier=threading.Barrier(3)
            def fail_concurrently():
                barrier.wait()
                raise RuntimeError('concurrent-thread-fault')
            for _ in range(2):threading.Thread(target=fail_concurrently).start()
            barrier.wait()
        elif CASE=='unraisable':
            class DelFails:
                def __del__(self):raise RuntimeError('destructor-fault')
            obj=DelFails();del obj
        elif CASE=='recoverable_worker':
            try:raise ValueError('recoverable task failure')
            except Exception as exc:rec('recoverable_caught',error=str(exc))
            QTimer.singleShot(150,lambda: QApplication.instance().exit(0))
        elif CASE=='bad_exception_string':raise BadStringError('intended failure')
        elif CASE=='unicode_log_error':raise RuntimeError('unpaired surrogate: \ud800')
        else:raise RuntimeError('timer-fault:'+CASE)
    def timeout(self):
        rec('watchdog',visible=self.isVisible(),heartbeats=state['heartbeats'])
        QApplication.instance().exit(90)

def observe_dialogs():
    for widget in QApplication.topLevelWidgets():
        if isinstance(widget,QMessageBox) and widget.isVisible() and not widget.property('observed'):
            widget.setProperty('observed',True)
            rec('qt_modal_visible',modal=widget.isModal(),visible=widget.isVisible(),text=widget.text())
            QTimer.singleShot(15,widget.accept)
original_apply_icon=main.apply_window_icon
def apply_icon_and_observer(app):
    original_apply_icon(app)
    app.dialog_observer=QTimer(app)
    app.dialog_observer.timeout.connect(observe_dialogs)
    app.dialog_observer.start(5)
main.apply_window_icon=apply_icon_and_observer

# Production main(), class, hooks, event loop and fatal functions are used; replace
# only app storage/window construction with a visible fault injection QWidget.
fake_ui=types.ModuleType('app.ui.main_window');fake_ui.MainWindow=ProbeWindow
sys.modules['app.ui.main_window']=fake_ui
fake_storage=types.ModuleType('app.storage');fake_storage.ScenarioRepository=lambda paths:None
sys.modules['app.storage']=fake_storage
from app.paths import AppPaths
workspace_data=LOGDIR / 'data'
workspace_data.mkdir()
AppPaths.create=lambda:types.SimpleNamespace(data_dir=workspace_data)
try:
    result=main.main()
    rec('main_return',code=result,notices=state['notices'],exits=state['exits'],heartbeats=state['heartbeats'])
    raise SystemExit(result)
except BaseException as e:
    if not isinstance(e,SystemExit):rec('escaped_exception',type=type(e).__name__,safe_report=main.safe_exception_report(e))
    raise

'''

_FATAL_CASES = [
    "timer_exception", "event_handler", "notify_super_error", "background_thread",
    "unraisable", "reentrant", "concurrent", "log_oserror", "bad_exception_string",
    "unicode_log_error", "messagebox_error", "messagebox_error_windowed",
    "messagebox_zero", "messagebox_error_background", "messagebox_zero_background",
    "startup_error", "startup_bad_string", "startup_native_error",
]


@pytest.mark.parametrize("case", _FATAL_CASES)
def test_fatal_notification_precedes_nonzero_exit_in_real_qt(case, tmp_path):
    completed = subprocess.run(
        [sys.executable, "-c", _CHILD, str(ROOT), str(tmp_path), case],
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
        capture_output=True, text=True, timeout=15,
    )
    trace = [json.loads(line) for line in (tmp_path / "trace.jsonl").read_text().splitlines()]
    assert completed.returncode == 1, (trace, completed.stderr)
    assert not any(row["kind"] in {"watchdog", "escaped_exception"} for row in trace), trace
    returned = next(row for row in trace if row["kind"] == "main_return")
    assert returned["code"] == 1
    notifications = [row for row in trace if row["kind"] in {
        "native_notification_presented_bridge", "qt_modal_visible",
    }]
    assert len(notifications) == 1, trace
    if case.startswith("messagebox_") or case == "startup_native_error":
        assert notifications[0]["kind"] == "qt_modal_visible"
        assert notifications[0]["gui_thread"]
        assert notifications[0]["modal"] and notifications[0]["visible"]
    else:
        assert notifications[0]["kind"] == "native_notification_presented_bridge"
    if not case.startswith("startup_"):
        injection = next(row for row in trace if row["kind"] == "fault_injection")
        assert injection["heartbeats"] >= 2 and injection["visible"], trace
        assert injection["sys_hook"] == "handle_unhandled_exception"
        assert injection["thread_hook"] == "handle_thread_exception"
        assert injection["unraisable_hook"] == "handle_unraisable"
        exits = [row for row in trace if row["kind"] == "exit_requested"]
        assert len(exits) == 1
        assert exits[0]["gui_thread"] and exits[0]["code"] == 1
        assert trace.index(notifications[0]) < trace.index(exits[0])
    if case == "log_oserror":
        notification = next(row for row in trace if row["kind"] == "native_notification_bridge")
        assert "konnten nicht gespeichert" in notification["message"]
        assert "Details wurden gespeichert" not in notification["message"]
    if case == "unicode_log_error":
        log = tmp_path / "application" / "logs" / "startup_error.log"
        assert r"\ud800" in log.read_text("utf-8")


def test_exception_text_and_logging_survive_broken_formatter_and_unicode(tmp_path, monkeypatch):
    class BrokenError(Exception):
        def __str__(self):
            raise ValueError("formatter failed")

        def __repr__(self):
            raise ValueError("repr failed")

    error = BrokenError()
    assert safe_exception_text(error) == "<Fehlertext nicht darstellbar>"
    assert "BrokenError" in safe_exception_report(error)
    text = main.emergency_shutdown_message(BrokenError, error, None)
    assert "<Fehlertext nicht darstellbar>" in text
    assert "konnten nicht gespeichert" in text
    monkeypatch.setattr(main, "startup_log_path", lambda: tmp_path / "startup_error.log")
    assert main.write_startup_error("unpaired surrogate: \ud800") == tmp_path / "startup_error.log"
    assert r"\ud800" in (tmp_path / "startup_error.log").read_text("utf-8")
