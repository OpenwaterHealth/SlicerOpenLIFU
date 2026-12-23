"""Check the sign-in hint for a new sample database without starting Slicer."""

import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


def load_sample_data():
    source = Path(__file__).parents[2] / "OpenLIFULib" / "sample_data.py"
    spec = importlib.util.spec_from_file_location("sample_data_under_test", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sample_data = load_sample_data()


class SampleDataLoginTest(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.root = Path(self.temporary_directory.name)

    def _write_user_index(self, content):
        (self.root / "users").mkdir(exist_ok=True)
        (self.root / "users" / "users.json").write_text(content)

    def test_listed_user_is_found(self):
        self._write_user_index(json.dumps({"user_ids": ["sample_admin", "sample_operator"]}))
        self.assertTrue(sample_data.database_lists_user(self.root, "sample_admin"))
        self.assertFalse(sample_data.database_lists_user(self.root, "example_admin"))

    def test_missing_or_malformed_index_lists_nobody(self):
        self.assertFalse(sample_data.database_lists_user(self.root, "sample_admin"))
        for content in ("", "not json", "[]", json.dumps({"user_ids": "sample_admin"}), json.dumps({})):
            with self.subTest(content=content):
                self._write_user_index(content)
                self.assertFalse(sample_data.database_lists_user(self.root, "sample_admin"))

    def test_hint_names_the_advertised_login(self):
        self._write_user_index(json.dumps({"user_ids": [sample_data.SAMPLE_DATABASE_ADMIN_USERNAME]}))
        for path in (None, self.root):
            with self.subTest(path=path):
                hint = sample_data.sample_database_login_hint(path)
                self.assertIn(sample_data.SAMPLE_DATABASE_ADMIN_USERNAME, hint)
                self.assertIn(sample_data.SAMPLE_DATABASE_ADMIN_PASSWORD, hint)

    def test_no_login_is_advertised_when_the_database_does_not_list_it(self):
        self._write_user_index(json.dumps({"user_ids": ["someone_else"]}))
        self.assertIsNone(sample_data.sample_database_login_hint(self.root))


if __name__ == "__main__":
    unittest.main()
