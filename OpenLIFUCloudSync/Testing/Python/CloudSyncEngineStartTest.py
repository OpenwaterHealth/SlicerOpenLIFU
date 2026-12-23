"""Check that the cloud sync engine is started with a real Python interpreter, and is
started again if it stops by itself."""

from contextlib import ExitStack
import sys
import unittest
from unittest.mock import patch

import qt
import slicer


class FakeProcess:
    """Stands in for QProcess so that no real sync engine is started."""

    NotRunning = qt.QProcess.NotRunning
    MergedChannels = qt.QProcess.MergedChannels
    started = []

    def __init__(self):
        self.readyReadStandardOutput = FakeSignal()
        self.finished = FakeSignal()
        self.deleted = False

    def setProcessEnvironment(self, environment):
        pass

    def setProcessChannelMode(self, mode):
        pass

    def start(self, program, arguments):
        FakeProcess.started.append((program, list(arguments)))

    def state(self):
        return qt.QProcess.Running

    def terminate(self):
        pass

    def waitForFinished(self, timeout):
        return True

    def kill(self):
        pass

    def deleteLater(self):
        self.deleted = True


class FakeSignal:
    def __init__(self):
        self.callbacks = []

    def connect(self, callback):
        self.callbacks.append(callback)

    def disconnect(self, callback):
        self.callbacks.remove(callback)


class FakeSettings:
    values = {"OpenLIFU/databaseDirectory": "C:/db", "OpenLIFU/CloudRefreshToken": "refresh"}

    def value(self, key, default=None):
        return self.values.get(key, default)


class CloudSyncEngineStartTest(unittest.TestCase):
    def setUp(self):
        import OpenLIFUCloudSync

        widget = slicer.util.getModuleWidget("OpenLIFUCloudSync")
        self.module = sys.modules[type(widget).__module__]
        self.assertIs(self.module.OpenLIFUCloudSyncLogic, OpenLIFUCloudSync.OpenLIFUCloudSyncLogic)
        self.logic = self.module.OpenLIFUCloudSyncLogic()
        self.addCleanup(self.logic.cleanup)
        self.logic.startupTimer.stop() # heartbeats are driven by the test
        FakeProcess.started = []
        self.patches = ExitStack()
        self.addCleanup(self.patches.close)
        self.patches.enter_context(patch.object(self.module.qt, "QProcess", FakeProcess))
        self.patches.enter_context(patch.object(self.module.qt, "QSettings", FakeSettings))
        self.patches.enter_context(patch.object(self.module.os.path, "exists", return_value=True))
        self.patches.enter_context(patch.object(self.logic, "getValidToken", return_value="token"))
        self.patches.enter_context(patch.object(self.logic, "apiKey", "key", create=True))
        self.which = self.patches.enter_context(patch("shutil.which", return_value="C:/app/bin/PythonSlicer.exe"))

    def _engine_stops_by_itself(self):
        process = self.logic.syncProcess
        for callback in list(process.finished.callbacks):
            callback(1)
        return process

    def test_interpreter_is_python_slicer_not_the_application(self):
        with patch.object(sys, "executable", "C:/app/bin/OpenLIFUApp-real.exe"):
            self.assertEqual("C:/app/bin/PythonSlicer.exe", self.module.sync_engine_python_executable())
            self.which.return_value = None
            self.assertIsNone(self.module.sync_engine_python_executable())
        with patch.object(sys, "executable", "C:/app/bin/python-real.exe"):
            self.assertEqual("C:/app/bin/python-real.exe", self.module.sync_engine_python_executable())

    def test_engine_is_started_with_the_interpreter(self):
        with patch.object(sys, "executable", "C:/app/bin/OpenLIFUApp-real.exe"):
            self.logic.heartbeat()
        self.assertEqual(1, len(FakeProcess.started))
        program, arguments = FakeProcess.started[0]
        self.assertEqual("C:/app/bin/PythonSlicer.exe", program)
        self.assertTrue(arguments[0].endswith("OpenLIFUCloudSyncCLI.py"))

    def test_start_is_postponed_while_no_interpreter_is_available(self):
        self.which.return_value = None
        with patch.object(sys, "executable", "C:/app/bin/OpenLIFUApp-real.exe"):
            self.logic.heartbeat()
            self.assertEqual([], FakeProcess.started)
            self.assertIsNone(self.logic.syncProcess)
            self.which.return_value = "C:/app/bin/PythonSlicer.exe"
            self.logic.heartbeat()
        self.assertEqual(1, len(FakeProcess.started))

    def test_engine_that_stops_by_itself_is_started_again(self):
        self.logic.heartbeat()
        stopped = self._engine_stops_by_itself()
        self.assertIsNone(self.logic.syncProcess)
        self.assertTrue(stopped.deleted)
        self.logic.heartbeat()
        self.assertEqual(2, len(FakeProcess.started))
        self.logic.heartbeat() # already running: nothing more to start
        self.assertEqual(2, len(FakeProcess.started))

    def test_repeated_failures_stop_the_retries_until_the_engine_works_again(self):
        limit = self.module.MAX_SYNC_ENGINE_RESTARTS
        for _ in range(limit + 3):
            self.logic.heartbeat()
            if self.logic.syncProcess is not None:
                self._engine_stops_by_itself()
        self.assertEqual(limit + 1, len(FakeProcess.started))
        self.logic._syncEngineFailures = 0 # as a successful login does
        self.logic.heartbeat()
        self.assertEqual(limit + 2, len(FakeProcess.started))

    def test_a_completed_sync_clears_the_failure_count(self):
        self.logic.heartbeat()
        self._engine_stops_by_itself()
        self.assertEqual(1, self.logic._syncEngineFailures)
        self.logic.heartbeat()
        process = self.logic.syncProcess
        process.readAllStandardOutput = lambda: qt.QByteArray(b"SYNC_COMPLETED_AT:12:00:00\n")
        self.logic.onProcessOutput()
        self.assertEqual(0, self.logic._syncEngineFailures)
