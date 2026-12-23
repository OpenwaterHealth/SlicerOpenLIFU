"""Check that a missing external program is reported by name, with how to install it."""

from contextlib import ExitStack
import sys
import unittest
from unittest.mock import patch

import slicer


class MissingExternalToolTest(unittest.TestCase):
    def setUp(self):
        self.widget = slicer.util.getModuleWidget("OpenLIFUTransducerLocalization")
        self.module = sys.modules[type(self.widget).__module__]
        self.patches = ExitStack()
        self.addCleanup(self.patches.close)
        self.error_display = self.patches.enter_context(patch.object(slicer.util, "errorDisplay"))
        self.available = set()
        self.patches.enter_context(patch.object(
            self.module.shutil, "which",
            side_effect=lambda executable, *args, **kwargs: (
                f"C:/tools/{executable}.exe" if executable in self.available else None
            ),
        ))
        self.pull = self.patches.enter_context(patch.object(
            self.widget.logic, "pull_photo_data_from_android", side_effect=RuntimeError("reached the device"),
        ))
        self.options_dialog = self.patches.enter_context(patch.object(self.module, "PhotoscanGenerationOptionsDialog"))
        self.patches.enter_context(patch.object(self.module, "restore_meshroom_path"))
        previous_text = self.widget.ui.referenceNumberLineEdit.text
        self.addCleanup(lambda: self.widget.ui.referenceNumberLineEdit.setText(previous_text))
        self.widget.ui.referenceNumberLineEdit.setText("12345")

    def _assert_reported(self, tool_name):
        self.assertEqual(1, self.error_display.call_count)
        text = self.error_display.call_args.kwargs["text"]
        self.assertIn(tool_name, text)
        self.assertIn("Login page", text)
        self.assertNotIn("Exception raised", text)
        self.assertNotIn("WinError", text)

    def test_message_is_only_produced_for_a_missing_program(self):
        self.available = {"adb"}
        self.assertIsNone(self.module.missing_external_tool_message("adb", "Android Platform Tools"))
        message = self.module.missing_external_tool_message("meshroom_batch", "Meshroom")
        self.assertIn("Meshroom", message)
        self.assertIn("meshroom_batch", message)

    def test_android_transfer_without_platform_tools_names_them(self):
        self.widget.on_transfer_photocollection_from_android_device_clicked(False)
        self._assert_reported("Android Platform Tools")
        self.pull.assert_not_called()

    def test_android_transfer_proceeds_when_platform_tools_are_installed(self):
        self.available = {"adb"}
        with self.assertRaisesRegex(RuntimeError, "reached the device"):
            self.widget.on_transfer_photocollection_from_android_device_clicked(False)
        self.pull.assert_called_once_with("12345")

    def test_photoscan_generation_without_meshroom_names_it_before_any_settings(self):
        self.widget.onStartPhotoscanGenerationButtonClicked(False)
        self._assert_reported("Meshroom")
        self.options_dialog.assert_not_called()
