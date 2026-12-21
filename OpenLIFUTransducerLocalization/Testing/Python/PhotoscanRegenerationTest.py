"""Check that regenerating a photoscan can replace the existing one instead of adding another."""

from contextlib import ExitStack
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import slicer

from openlifu.db import Database, Session, Subject
from openlifu.nav.photoscan import Photoscan


class PhotoscanRegenerationTest(unittest.TestCase):
    SUBJECT_ID = "subject"
    SESSION_ID = "session"
    COLLECTION_ID = "12345"

    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.root = Path(self.temporary_directory.name)
        self.db = Database.initialize_empty_database(self.root / "db")
        subject = Subject(id=self.SUBJECT_ID, name="Subject")
        self.db.write_subject(subject)
        self.db.write_session(subject, Session(id=self.SESSION_ID, name="Session", subject_id=self.SUBJECT_ID))

        self.widget = slicer.util.getModuleWidget("OpenLIFUTransducerLocalization")
        self.logic = self.widget.logic
        module = sys.modules[type(self.widget).__module__]
        self.patches = ExitStack()
        self.addCleanup(self.patches.close)
        self.patches.enter_context(patch.object(module, "get_cur_db", return_value=self.db))
        self.patches.enter_context(patch.object(module, "restore_meshroom_path"))
        self.patches.enter_context(patch.object(
            self.db, "get_photocollection_absolute_filepaths", return_value=["a.jpg", "b.jpg"],
        ))
        self.patches.enter_context(patch("openlifu.nav.photoscan.preprocess_image_paths", side_effect=lambda paths, **_: paths))
        self.reconstruction_count = 0
        self.patches.enter_context(patch("openlifu.nav.photoscan.run_reconstruction", side_effect=self._reconstruct))

    def _reconstruct(self, **kwargs):
        """Stand in for Meshroom: write a mesh whose contents identify this run."""
        self.reconstruction_count += 1
        data_dir = self.root / f"reconstruction_{self.reconstruction_count}"
        data_dir.mkdir()
        for filename in ("texturedMesh.obj", "material_0.png", "material.mtl"):
            (data_dir / filename).write_text(f"run {self.reconstruction_count}")
        photoscan = Photoscan(
            model_filename="texturedMesh.obj", texture_filename="material_0.png", mtl_filename="material.mtl",
        )
        return photoscan, data_dir

    def _generate(self, **kwargs):
        return self.logic.generate_photoscan(
            subject_id=self.SUBJECT_ID,
            session_id=self.SESSION_ID,
            photocollection_id=self.COLLECTION_ID,
            meshroom_pipeline="pipeline",
            image_width=1024,
            window_radius=5,
            image_selection_settings=("take_every", 1),
            progress_callback=lambda percent, description: None,
            **kwargs,
        )

    def _ids(self):
        return self.db.get_photoscan_ids(subject_id=self.SUBJECT_ID, session_id=self.SESSION_ID)

    def _model_text(self, photoscan_id):
        metadata = Path(self.db.get_photoscan_metadata_filepath(self.SUBJECT_ID, self.SESSION_ID, photoscan_id))
        return (metadata.parent / "texturedMesh.obj").read_text()

    def test_generating_again_adds_a_photoscan_by_default(self):
        first = self._generate()
        second = self._generate()
        self.assertEqual("12345_0", first.id)
        self.assertEqual("12345_1", second.id)
        self.assertEqual(["12345_0", "12345_1"], self._ids())
        self.assertEqual("run 1", self._model_text("12345_0"))
        self.assertEqual("run 2", self._model_text("12345_1"))

    def test_overwriting_replaces_the_mesh_and_keeps_one_entry(self):
        self._generate()
        replaced = self._generate(overwrite_photoscan_id="12345_0")
        self.assertEqual("12345_0", replaced.id)
        self.assertEqual(["12345_0"], self._ids())
        self.assertEqual("run 2", self._model_text("12345_0"))
        saved = self.db.load_photoscan(self.SUBJECT_ID, self.SESSION_ID, "12345_0")
        self.assertFalse(saved.photoscan_approved)

    def test_overwriting_resets_the_photoscan_approval(self):
        first = self._generate()
        first.photoscan_approved = True
        self.db.write_photoscan(self.SUBJECT_ID, self.SESSION_ID, first, on_conflict="overwrite")
        self._generate(overwrite_photoscan_id="12345_0")
        saved = self.db.load_photoscan(self.SUBJECT_ID, self.SESSION_ID, "12345_0")
        self.assertFalse(saved.photoscan_approved)

    def _save_tracking_results(self, *photoscan_ids):
        import numpy as np
        from openlifu.db.session import ArrayTransform, TransducerTrackingResult

        subject = self.db.load_subject(self.SUBJECT_ID)
        session = self.db.load_session(subject, self.SESSION_ID)
        session.transducer_tracking_results = [
            TransducerTrackingResult(
                photoscan_id=photoscan_id,
                transducer_to_volume_transform=ArrayTransform(matrix=np.eye(4), units="mm"),
                photoscan_to_volume_transform=ArrayTransform(matrix=np.eye(4), units="mm"),
                transducer_to_volume_tracking_approved=True,
                photoscan_to_volume_tracking_approved=True,
            )
            for photoscan_id in photoscan_ids
        ]
        self.db.write_session(subject, session, on_conflict="overwrite")

    def _saved_tracking_approvals(self):
        session = self.db.load_session(self.db.load_subject(self.SUBJECT_ID), self.SESSION_ID)
        return {
            result.photoscan_id: (
                result.transducer_to_volume_tracking_approved, result.photoscan_to_volume_tracking_approved,
            )
            for result in session.transducer_tracking_results
        }

    def test_overwriting_revokes_the_saved_tracking_approval_of_that_photoscan_only(self):
        self._generate()
        self._generate()
        self._save_tracking_results("12345_0", "12345_1")
        self._generate(overwrite_photoscan_id="12345_0")
        self.assertEqual(
            {"12345_0": (False, False), "12345_1": (True, True)}, self._saved_tracking_approvals(),
        )

    def test_adding_a_photoscan_keeps_saved_tracking_approvals(self):
        self._generate()
        self._save_tracking_results("12345_0")
        self._generate()
        self.assertEqual({"12345_0": (True, True)}, self._saved_tracking_approvals())

    def test_overwriting_a_missing_photoscan_is_refused_before_reconstruction(self):
        with self.assertRaises(ValueError):
            self._generate(overwrite_photoscan_id="12345_7")
        self.assertEqual(0, self.reconstruction_count)
        self.assertEqual([], self._ids())

    def test_only_photoscans_generated_from_the_photocollection_are_listed(self):
        for index in range(11):
            self._generate()
        for other_id in ("123450_0", "12345_manual", "imported"):
            photoscan, data_dir = self._reconstruct()
            photoscan.id = other_id
            self.db.write_photoscan(
                self.SUBJECT_ID, self.SESSION_ID, photoscan,
                data_dir / "texturedMesh.obj", data_dir / "material_0.png", data_dir / "material.mtl",
            )
        listed = self.logic.get_photoscan_ids_for_photocollection(
            subject_id=self.SUBJECT_ID, session_id=self.SESSION_ID, photocollection_id=self.COLLECTION_ID,
        )
        self.assertEqual([f"12345_{index}" for index in range(11)], listed)
