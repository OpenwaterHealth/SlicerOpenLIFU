import qt
import slicer
import time
import os
import signal
import json
import logging
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from OpenLIFULib import ensure_python_requirements_for_module_enter
from OpenLIFULib.util import disconnect_signal_connections, display_errors
from slicer.ScriptedLoadableModule import *
from slicer.i18n import tr as _
from slicer.i18n import translate
logger = logging.getLogger('OpenLIFU.CloudSync')

# Global logic singleton
_sharedLogicInstance = None


def getCloudSyncLogic():
    global _sharedLogicInstance
    if _sharedLogicInstance is None or _sharedLogicInstance._closed:
        _sharedLogicInstance = OpenLIFUCloudSyncLogic()
    return _sharedLogicInstance

# --- Signal Bridge for Thread-Safe UI Updates ---


class CloudStatusHelper(qt.QObject):
    # Signal carries: (statusMessage, timestamp)
    statusChanged = qt.Signal(str, str)

    def __init__(self):
        super().__init__()


class OpenLIFUCloudSync(ScriptedLoadableModule):
    def __init__(self, parent):
        ScriptedLoadableModule.__init__(self, parent)
        self.parent.title = _("OpenLIFU Cloud Sync")
        self.parent.categories = [
            translate("qSlicerAbstractCoreModule", "OpenLIFU")]
        self.parent.dependencies = ["OpenLIFUHome"]


class OpenLIFUCloudSyncWidget(ScriptedLoadableModuleWidget):
    def setup(self):
        ScriptedLoadableModuleWidget.setup(self)
        self._cleaned_up = False
        self._status_connections = []
        self.logic = getCloudSyncLogic()

        uiPath = os.path.join(os.path.dirname(__file__),
                              'Resources', 'UI', 'OpenLIFUCloudSync.ui')
        if not os.path.exists(uiPath):
            uiPath = self.resourcePath('UI/OpenLIFUCloudSync.ui')

        self.uiWidget = slicer.util.loadUI(uiPath)
        self.layout.addWidget(self.uiWidget)
        self.ui = slicer.util.childWidgetVariables(self.uiWidget)

        # Connect UI signals
        self.ui.backButton.clicked.connect(self.onBack)
        self.ui.loginButton.clicked.connect(self.onLoginToggle)

        if hasattr(self.ui, 'syncButton'):
            self.ui.syncButton.hide()

        self._status_connections.append((self.logic.statusHelper.statusChanged, self.onCloudStatusChanged))
        self.logic.statusHelper.statusChanged.connect(self.onCloudStatusChanged)

        self.updateGUI()

    def cleanup(self):
        if self._cleaned_up:
            return
        self._cleaned_up = True
        disconnect_signal_connections(self._status_connections)
        self.logic.cleanup()
        self.logic = None

    def enter(self):
        ensure_python_requirements_for_module_enter()
        self.updateGUI()

    def onCloudStatusChanged(self, message, timestamp):
        """Thread-safe update of UI labels from background cloud events."""
        if self._cleaned_up:
            return
        slicer.util.showStatusMessage(f"Cloud: {message}", 3000)
        if hasattr(self.ui, 'lastSyncLabel'):
            self.ui.lastSyncLabel.text = timestamp

    def updateGUI(self):
        token = self.logic.getValidToken()
        isLoggedIn = token is not None
        self.ui.statusLabel.text = _(
            "Logged In") if isLoggedIn else _("Not Logged In")
        self.ui.loginButton.text = _(
            "Logout") if isLoggedIn else _("Login to Cloud")

    def onBack(self, checked=False):
        prev_module = slicer.util.mainWindow().property("OpenLIFU_PreviousModule")
        slicer.util.selectModule(
            prev_module if prev_module else "OpenLIFUHome")

    def onLoginToggle(self, checked=False):
        if self.logic.getValidToken():
            self.logic.logout()
        else:
            from OpenLIFULogin import UsernamePasswordDialog
            dlg = UsernamePasswordDialog()
            res, user, pw = dlg.customexec_()
            if res == qt.QDialog.Accepted:
                success, msg = self.logic.login(user, pw)
                if not success:
                    slicer.util.errorDisplay(f"Login failed: {msg}")
        self.updateGUI()


# What the sign-in service reports, mapped to what the user should be told.
_CLOUD_LOGIN_ERROR_MESSAGES = {
    "INVALID_LOGIN_CREDENTIALS": "The email or password is incorrect.",
    "INVALID_PASSWORD": "The email or password is incorrect.",
    "EMAIL_NOT_FOUND": "The email or password is incorrect.",
    "INVALID_EMAIL": "That is not a valid email address.",
    "MISSING_EMAIL": "Enter the email address of your cloud account.",
    "MISSING_PASSWORD": "Enter the password of your cloud account.",
    "USER_DISABLED": "This cloud account has been disabled.",
    "TOO_MANY_ATTEMPTS_TRY_LATER": "Too many failed attempts. Wait a few minutes and try again.",
}


def describe_cloud_login_error(error: Exception) -> str:
    """Say why a cloud sign-in failed, in terms the user can act on.

    The text of the underlying exception is never used: it contains the request
    address, which includes the service API key.
    """
    import requests

    if isinstance(error, requests.exceptions.HTTPError) and error.response is not None:
        code = ""
        try:
            code = str(error.response.json()["error"]["message"])
        except Exception: # the body is not the expected error report
            pass
        code = code.split(":")[0].strip() # e.g. "TOO_MANY_ATTEMPTS_TRY_LATER : details"
        if code in _CLOUD_LOGIN_ERROR_MESSAGES:
            return _CLOUD_LOGIN_ERROR_MESSAGES[code]
        return f"The sign-in service refused the request (HTTP {error.response.status_code})."
    if isinstance(error, requests.exceptions.Timeout):
        return "The sign-in service did not respond in time. Check the internet connection and try again."
    if isinstance(error, requests.exceptions.ConnectionError):
        return "Could not reach the sign-in service. Check the internet connection and try again."
    return f"Unexpected error ({type(error).__name__})."


class OpenLIFUCloudSyncLogic(ScriptedLoadableModuleLogic):
    def __init__(self):
        ScriptedLoadableModuleLogic.__init__(self)
        self.syncProcess = None
        self.apiKey = "AIzaSyBzPH2T6Cf17_KGeOSnncauJY2t1Lz4ndY"
        self._cloudTokens = None
        self._isServiceRunning = False
        self._active_runner = None
        self._closed = False
        self._process_connections = []
        # Instantiate signal bridge
        self.statusHelper = CloudStatusHelper()

        self.monitorTimer = qt.QTimer()
        self.monitorTimer.setInterval(50000)
        self.startupTimer = qt.QTimer()
        self.startupTimer.setSingleShot(True)
        self.startupTimer.setInterval(1000)
        self.heartbeatRequestTimer = qt.QTimer()
        self.heartbeatRequestTimer.setSingleShot(True)
        self.heartbeatRequestTimer.setInterval(100)
        self._timer_connections = [
            (self.monitorTimer.timeout, self.heartbeat),
            (self.startupTimer.timeout, self.startHeartbeat),
            (self.heartbeatRequestTimer.timeout, self.heartbeat),
        ]
        for timer_signal, callback in self._timer_connections:
            timer_signal.connect(callback)

        self._shutdown_connections = [(slicer.app.aboutToQuit, self.cleanup)]
        slicer.app.aboutToQuit.connect(self.cleanup)
        self._previous_sigint_handler = signal.signal(signal.SIGINT, self._handleTerminalInterrupt)
        self.startupTimer.start()

    def _handleTerminalInterrupt(self, signum, frame):
        """Ensures cleanup runs even if Ctrl+C is pressed in terminal."""
        logger.info("Terminal interrupt detected (Ctrl+C). Cleaning up...")
        self.cleanup()
        slicer.app.quit()

    def startHeartbeat(self):
        if self._closed:
            return
        self.monitorTimer.start()
        self.heartbeat()

    def heartbeat(self):
        if self._closed:
            return
        logger.info("Heartbeat: Checking Cloud Sync status...")
        token = self.getValidToken()
        if not self.syncProcess and token:
            self.attemptAutoStartSync()

    def _safeStatusUpdate(self, status):
        """Thread-safe bridge to emit UI updates from background threads."""
        if self._closed:
            return
        timestamp = time.strftime("%H:%M:%S")
        self.statusHelper.statusChanged.emit(status, timestamp)

    def attemptAutoStartSync(self):
        """Launches the background sync engine via QProcess."""
        import sys
        if self._closed:
            return
        if self.syncProcess and self.syncProcess.state() != qt.QProcess.NotRunning:
            return

        db_dir = qt.QSettings().value("OpenLIFU/databaseDirectory")
        refresh_token = qt.QSettings().value("OpenLIFU/CloudRefreshToken")
        token = self.getValidToken()

        if not token or not refresh_token or not db_dir:
            logger.warning("Sync failed: Missing token or database directory.")
            return

        moduleDir = os.path.dirname(__file__)
        scriptPath = os.path.abspath(os.path.join(
            moduleDir, "..", "bin", "OpenLIFUCloudSyncCLI.py"))

        if not os.path.exists(scriptPath):
            logging.error(f"Sync Engine not found at: {scriptPath}")
            return

        env = qt.QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONPATH", os.pathsep.join(sys.path))

        self._stopSyncProcess()
        self.syncProcess = qt.QProcess()
        self.syncProcess.setProcessEnvironment(env)
        # Combine stdout and stderr for easier logging
        self.syncProcess.setProcessChannelMode(qt.QProcess.MergedChannels)

        self._process_connections = [
            (self.syncProcess.readyReadStandardOutput, self.onProcessOutput),
            (self.syncProcess.finished, self.onProcessFinished),
        ]
        for process_signal, callback in self._process_connections:
            process_signal.connect(callback)

        args = [scriptPath, "--db_path", db_dir, "--api_key",
                self.apiKey, "--refresh_token", refresh_token]
        self.syncProcess.start(sys.executable, args)
        logger.info("Cloud Sync Engine started via QProcess.")

    def onProcessOutput(self):
        """Captures real-time prints and logs from the child process."""
        if not self._closed and self.syncProcess:
            raw_data = self.syncProcess.readAllStandardOutput().data().decode()
            for line in raw_data.splitlines():
                line = line.strip()

                print(f"[CloudSync Engine]: {line}")

                if line.startswith("NEW_ID_TOKEN:"):
                    token = line.split(":", 1)[1]
                    if not self._cloudTokens:
                        self._cloudTokens = {}
                    if self._cloudTokens:
                        self._cloudTokens["idToken"] = token
                    logger.info("Logic memory updated with fresh ID token.")

                elif line.startswith("NEW_EXPIRY:"):
                    expiry = line.split(":", 1)[1]
                    if not self._cloudTokens:
                        self._cloudTokens = {}
                    self._cloudTokens["expiresAt"] = float(expiry)
                    logger.info(
                        f"Logic memory updated with new expiry: {expiry}")

                elif line.startswith("SYNC_COMPLETED_AT:"):
                    timestamp = line.split(":", 1)[1]
                    self.statusHelper.statusChanged.emit("Idle", timestamp)

    def onProcessFinished(self, exitStatus):
        if self._closed:
            return
        logger.info(f"Sync Engine stopped. Exit code: {exitStatus}")
        self._safeStatusUpdate("Sync Stopped")

    def _stopSyncProcess(self):
        """Stop syncing without disabling future login or heartbeat activity."""
        disconnect_signal_connections(self._process_connections)
        process = self.syncProcess
        self.syncProcess = None
        if process is None:
            return
        try:
            if process.state() != qt.QProcess.NotRunning:
                logger.info("Stopping background sync engine...")
                process.terminate()
                if not process.waitForFinished(2000):
                    process.kill()
                    if not process.waitForFinished(2000):
                        logger.warning("Cloud sync process did not stop after being killed.")
        finally:
            process.deleteLater()

    def cleanup(self):
        """Release the shared service before Python finalization or module reload."""
        global _sharedLogicInstance
        if self._closed:
            return
        self._closed = True
        for timer in (self.startupTimer, self.monitorTimer, self.heartbeatRequestTimer):
            timer.stop()
        disconnect_signal_connections(self._timer_connections)
        self.startupTimer = self.monitorTimer = self.heartbeatRequestTimer = None
        try:
            self._stopSyncProcess()
        except Exception:
            logger.warning("Could not stop cloud sync during cleanup", exc_info=True)
        finally:
            disconnect_signal_connections(self._shutdown_connections)
            if signal.getsignal(signal.SIGINT) == self._handleTerminalInterrupt:
                signal.signal(signal.SIGINT, self._previous_sigint_handler)
            self._previous_sigint_handler = None
            self.statusHelper = None
            if _sharedLogicInstance is self:
                _sharedLogicInstance = None

    def getValidToken(self):
        if not self._cloudTokens:
            savedRef = qt.QSettings().value("OpenLIFU/CloudRefreshToken")
            if not savedRef:
                return None
            self._cloudTokens = {"refreshToken": savedRef, "expiresAt": 0}

        if time.time() > (self._cloudTokens.get("expiresAt", 0) - 300):
            self.refreshCloudToken()

        return self._cloudTokens.get("idToken") if self._cloudTokens else None

    def _api_key_headers(self) -> dict:
        """The service API key, as a request header. Sent in the request address instead,
        it is written to the application log by the network library and appears in the
        text of request errors."""
        return {"X-Goog-Api-Key": self.apiKey}

    def refreshCloudToken(self):
        import requests

        url = "https://securetoken.googleapis.com/v1/token"
        try:
            r = requests.post(url, headers=self._api_key_headers(), data={
                "grant_type": "refresh_token",
                "refresh_token": self._cloudTokens['refreshToken']
            }, timeout=5)
            r.raise_for_status()
            data = r.json()

            self._cloudTokens["idToken"] = data['id_token']
            self._cloudTokens["expiresAt"] = time.time() + \
                int(data['expires_in'])
        except Exception as e:
            logger.error(f"Token refresh failed: {e}")
            self._cloudTokens = None

    def login(self, email, password):
        """Authenticates user and saves refresh token."""
        if self._closed:
            raise RuntimeError("Cloud Sync logic has been cleaned up.")
        import requests

        url = "https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword"
        try:
            r = requests.post(url, headers=self._api_key_headers(), json={
                              "email": email, "password": password, "returnSecureToken": True}, timeout=5)
            r.raise_for_status()
            data = r.json()
            self._cloudTokens = {
                "idToken": data['idToken'],
                "refreshToken": data['refreshToken'],
                "expiresAt": time.time() + int(data['expiresIn'])
            }
            qt.QSettings().setValue(
                "OpenLIFU/CloudRefreshToken", data['refreshToken'])
            self.heartbeatRequestTimer.start()
            return True, "Success"
        except Exception as e:
            message = describe_cloud_login_error(e)
            logger.error(f"Login error: {message}")
            return False, message

    def logout(self):
        self._stopSyncProcess()
        self._cloudTokens = None
        qt.QSettings().remove("OpenLIFU/CloudRefreshToken")


class OpenLIFUCloudSyncTest(ScriptedLoadableModuleTest):
    """
    This is the test case for your scripted module.
    Uses ScriptedLoadableModuleTest base class, available at:
    https://github.com/Slicer/Slicer/blob/main/Base/Python/slicer/ScriptedLoadableModule.py
    """

    SECRET_KEY = "SECRET-API-KEY"
    URL = f"https://identitytoolkit.example/v1/accounts:signInWithPassword?key={SECRET_KEY}"

    def setUp(self):
        # A logic of its own, so that the shared one and its login are left alone.
        self.logic = OpenLIFUCloudSyncLogic()
        self.addCleanup(self.logic.cleanup)
        self.logic.startupTimer.stop()

    def _http_error(self, status_code, payload):
        """A genuine requests HTTPError, whose text includes the request address."""
        import requests

        response = requests.Response()
        response.status_code = status_code
        response.url = self.URL
        response.reason = "Bad Request"
        response._content = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        try:
            response.raise_for_status()
        except requests.exceptions.HTTPError as error:
            return response, error
        raise AssertionError("expected an HTTP error")

    @staticmethod
    def _service_error(code):
        return {"error": {"code": 400, "message": code, "errors": [{"message": code}]}}

    def _assert_safe(self, message):
        self.assertNotIn(self.SECRET_KEY, message)
        self.assertNotIn("http", message.lower().replace("(http ", "("))
        self.assertNotIn("key=", message)

    def test_wrong_credentials_are_reported_as_such(self):
        for code in ("INVALID_LOGIN_CREDENTIALS", "INVALID_PASSWORD", "EMAIL_NOT_FOUND"):
            with self.subTest(code=code):
                _, error = self._http_error(400, self._service_error(code))
                self.assertIn(self.SECRET_KEY, str(error)) # the raw text is what must not be shown
                message = describe_cloud_login_error(error)
                self.assertEqual("The email or password is incorrect.", message)
                self._assert_safe(message)

    def test_other_known_reasons_have_their_own_message(self):
        _, error = self._http_error(400, self._service_error("TOO_MANY_ATTEMPTS_TRY_LATER : Access temporarily disabled"))
        self.assertIn("Too many failed attempts", describe_cloud_login_error(error))
        _, error = self._http_error(400, self._service_error("USER_DISABLED"))
        self.assertIn("disabled", describe_cloud_login_error(error))

    def test_unrecognised_responses_do_not_leak_the_address(self):
        for payload in (self._service_error("SOMETHING_NEW"), {"unexpected": True}, b"<html>not json</html>"):
            with self.subTest(payload=payload):
                _, error = self._http_error(503, payload)
                message = describe_cloud_login_error(error)
                self.assertIn("503", message)
                self._assert_safe(message)

    def test_network_problems_say_to_check_the_connection(self):
        import requests

        for error in (
            requests.exceptions.ConnectionError(f"Max retries exceeded with url: {self.URL}"),
            requests.exceptions.Timeout(f"Read timed out: {self.URL}"),
        ):
            with self.subTest(error=type(error).__name__):
                message = describe_cloud_login_error(error)
                self.assertIn("internet connection", message)
                self._assert_safe(message)

    def test_any_other_error_is_named_without_its_text(self):
        message = describe_cloud_login_error(ValueError(f"bad value from {self.URL}"))
        self.assertIn("ValueError", message)
        self._assert_safe(message)

    def test_login_returns_and_logs_only_the_plain_message(self):
        import requests

        response, _ = self._http_error(400, self._service_error("INVALID_LOGIN_CREDENTIALS"))
        with ExitStack() as stack:
            stack.enter_context(patch.object(self.logic, "apiKey", self.SECRET_KEY, create=True))
            post = stack.enter_context(patch.object(requests, "post", return_value=response))
            logs = stack.enter_context(self.assertLogs(logger, level="ERROR"))
            success, message = self.logic.login("someone@example.com", "wrong")
        post.assert_called_once()
        self.assertFalse(success)
        self.assertEqual("The email or password is incorrect.", message)
        for line in logs.output:
            self.assertNotIn(self.SECRET_KEY, line)

    def _assert_key_sent_only_as_a_header(self, post):
        post.assert_called_once()
        address = post.call_args.args[0]
        self.assertNotIn(self.SECRET_KEY, address)
        self.assertNotIn("key=", address)
        self.assertNotIn("params", post.call_args.kwargs)
        self.assertEqual(self.SECRET_KEY, post.call_args.kwargs["headers"]["X-Goog-Api-Key"])

    def test_login_keeps_the_api_key_out_of_the_request_address(self):
        import requests

        response, _ = self._http_error(400, self._service_error("INVALID_LOGIN_CREDENTIALS"))
        with ExitStack() as stack:
            stack.enter_context(patch.object(self.logic, "apiKey", self.SECRET_KEY, create=True))
            post = stack.enter_context(patch.object(requests, "post", return_value=response))
            stack.enter_context(self.assertLogs(logger, level="ERROR"))
            self.logic.login("someone@example.com", "wrong")
        self._assert_key_sent_only_as_a_header(post)

    def test_token_refresh_keeps_the_api_key_out_of_the_request_address_and_the_log(self):
        import requests

        response, _ = self._http_error(400, self._service_error("INVALID_REFRESH_TOKEN"))
        response.url = "https://securetoken.example/v1/token"
        with ExitStack() as stack:
            stack.enter_context(patch.object(self.logic, "apiKey", self.SECRET_KEY, create=True))
            stack.enter_context(patch.object(self.logic, "_cloudTokens", {"refreshToken": "old", "expiresAt": 0}, create=True))
            post = stack.enter_context(patch.object(requests, "post", return_value=response))
            logs = stack.enter_context(self.assertLogs(logger, level="ERROR"))
            self.logic.refreshCloudToken()
        self._assert_key_sent_only_as_a_header(post)
        for line in logs.output:
            self.assertNotIn(self.SECRET_KEY, line)

    def test_sync_engine_token_refresh_does_not_expose_the_api_key(self):
        import io
        import runpy
        import requests

        engine = Path(__file__).parent.parent / "bin" / "OpenLIFUCloudSyncCLI.py"
        arguments = [str(engine), "--db_path", "db", "--api_key", self.SECRET_KEY, "--refresh_token", "old"]
        error = requests.exceptions.ConnectionError(f"Max retries exceeded with url: {self.URL}")
        output = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        with (
            patch("sys.argv", arguments),
            patch("sys.stdout", output),
            patch("logging.basicConfig"), # leave the application's logging alone
            patch("requests.post", side_effect=error) as post,
            self.assertRaises(SystemExit),
        ):
            runpy.run_path(str(engine), run_name="__main__")
        output.flush()
        printed = output.buffer.getvalue().decode()
        self._assert_key_sent_only_as_a_header(post)
        self.assertIn("TOKEN_REFRESH_FAILED:ConnectionError", printed)
        self.assertNotIn(self.SECRET_KEY, printed)
