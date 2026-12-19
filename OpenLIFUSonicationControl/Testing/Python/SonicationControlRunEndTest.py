"""Check that the end of a sonication run is reported exactly once, and correctly.

Covers three ways a run can end: the device reports STOPPED (completed), the
user aborts, and a device disconnects mid-run (interrupted).
"""

from contextlib import ExitStack
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import slicer


class FakeInterface:
    """Records calls; ``stop_sonication`` optionally replies STOPPED like real hardware."""

    def __init__(self, logic, stopped_on_stop=True, stop_error=None):
        self.logic = logic
        self.stopped_on_stop = stopped_on_stop
        self.stop_error = stop_error
        self.stop_calls = 0
        self.statuses = []

    def start_sonication(self):
        return True

    def stop_sonication(self):
        self.stop_calls += 1
        if self.stop_error is not None:
            raise self.stop_error
        if self.stopped_on_stop:
            self.logic.on_lifu_data_received("TX", "STOPPED")
        return True

    def set_status(self, status):
        self.statuses.append(status)


class SonicationControlRunEndTest(unittest.TestCase):
    def setUp(self):
        self.widget = slicer.util.getModuleWidget("OpenLIFUSonicationControl")
        self.logic = self.widget.logic
        # The module object Slicer loaded, which holds the names the widget resolves at run time.
        module = sys.modules[type(self.widget).__module__]
        self.patches = ExitStack()
        self.addCleanup(self.patches.close)

        self.previous_interface = self.logic.cur_lifu_interface
        self.addCleanup(self._restore_logic)

        self.dialogs = []

        def make_dialog(run_complete, *args, **kwargs):
            self.dialogs.append(run_complete)
            return SimpleNamespace(customexec_=lambda: (1, {"success_flag": run_complete, "note": "note"}))

        self.patches.enter_context(patch.object(module, "OnRunCompletedDialog", side_effect=make_dialog))
        self.error_display = self.patches.enter_context(patch.object(slicer.util, "errorDisplay"))
        self.create_run = self.patches.enter_context(patch.object(self.logic, "create_openlifu_run"))
        self.patches.enter_context(patch.object(
            self.logic, "parse_status_string",
            side_effect=lambda message: {"status": message, "pulse_train_percent": 50.0},
        ))
        self.patches.enter_context(patch.object(
            module, "get_openlifu_data_parameter_node",
            return_value=SimpleNamespace(
                loaded_solution=SimpleNamespace(is_approved=lambda: True), loaded_run=None, loaded_session=None,
            ),
        ))
        self.patches.enter_context(patch.object(self.widget, "updateWorkflowControls"))
        self.patches.enter_context(patch.object(self.widget, "updateAllButtonsEnabled"))
        self.patches.enter_context(patch.object(self.widget, "updateAllButtons"))
        self.patches.enter_context(patch.object(self.widget, "updateDeviceConnectedStateFromDevice"))
        self.patches.enter_context(patch.object(self.widget, "updateWidgetSolutionOnHardwareState"))
        self.patches.enter_context(patch.object(self.widget, "updateVersionLabels"))

    def _restore_logic(self):
        self.logic._running = False
        self.logic._run_end_handled = True
        self.logic.cur_lifu_interface = self.previous_interface

    def _start_run(self, **interface_options):
        interface = FakeInterface(self.logic, **interface_options)
        self.logic.cur_lifu_interface = interface
        self.logic.run()
        slicer.app.processEvents()
        self.assertTrue(self.logic.running)
        # Starting a run resets state through the completion callback; ignore that.
        interface.stop_calls = 0
        self.dialogs.clear()
        self.create_run.reset_mock()
        return interface

    def _notes(self):
        return [call.args[0]["note"] for call in self.create_run.call_args_list]

    def test_completed_run_is_reported_once(self):
        self._start_run()
        self.logic.on_lifu_data_received("TX", "STOPPED")
        slicer.app.processEvents()
        self.assertEqual([True], self.dialogs)
        self.assertEqual(1, self.create_run.call_count)
        self.assertFalse(self.logic.running)
        self.error_display.assert_not_called()

    def test_abort_is_not_reported_as_a_completed_run(self):
        self._start_run()
        self.widget.onAbortClicked(False)
        slicer.app.processEvents()
        self.assertEqual([False], self.dialogs)
        self.assertEqual(["Run aborted.note"], self._notes())
        self.assertFalse(self.logic.running)

    def test_stopped_report_while_idle_is_ignored(self):
        interface = FakeInterface(self.logic)
        self.logic.cur_lifu_interface = interface
        self.logic.on_lifu_data_received("TX", "STOPPED")
        slicer.app.processEvents()
        self.assertEqual([], self.dialogs)
        self.create_run.assert_not_called()

    def test_device_loss_mid_run_ends_the_run_and_explains_why(self):
        for descriptor in ("TX", "HV"):
            with self.subTest(descriptor=descriptor):
                self.error_display.reset_mock()
                interface = self._start_run(stopped_on_stop=False)
                interface.stop_error = RuntimeError("no device")
                self.logic.on_lifu_device_disconnected(descriptor, None)
                slicer.app.processEvents()
                self.assertFalse(self.logic.running)
                self.assertEqual([False], self.dialogs)
                self.assertEqual(1, self.error_display.call_count)
                self.assertIn(descriptor, self.error_display.call_args.args[0])
                self.assertEqual(["Run interrupted: device disconnected. note"], self._notes())
                self.assertEqual(1, interface.stop_calls)

    def test_second_device_loss_in_the_same_run_is_not_reported_again(self):
        self._start_run(stopped_on_stop=False)
        self.logic.on_lifu_device_disconnected("TX", None)
        self.logic.on_lifu_device_disconnected("HV", None)
        slicer.app.processEvents()
        self.assertEqual([False], self.dialogs)
        self.assertEqual(1, self.error_display.call_count)

    def test_device_loss_while_idle_is_not_reported_as_a_run(self):
        self.logic.cur_lifu_interface = FakeInterface(self.logic)
        self.logic.on_lifu_device_disconnected("TX", None)
        slicer.app.processEvents()
        self.assertEqual([], self.dialogs)
        self.error_display.assert_not_called()
        self.create_run.assert_not_called()
