import os
import pathlib
import tempfile
from unittest import mock

from django.test import SimpleTestCase

from hamro.dotenv import load_dotenv


class DotEnvLoaderTests(SimpleTestCase):
    def write(self, text):
        path = pathlib.Path(tempfile.mkdtemp()) / ".env"
        path.write_text(text, encoding="utf-8")
        return path

    def test_reads_plain_quoted_and_exported_values(self):
        keys = ["DOTENV_TEST_A", "DOTENV_TEST_B", "DOTENV_TEST_C", "DOTENV_TEST_D"]
        path = self.write("# a comment\nDOTENV_TEST_A=plain value\nDOTENV_TEST_B=\"quoted\"\n"
                          "export DOTENV_TEST_C='single'\n\nDOTENV_TEST_D=abc=def\n")
        with mock.patch.dict(os.environ):
            for key in keys:
                os.environ.pop(key, None)
            load_dotenv(path)
            self.assertEqual(os.environ["DOTENV_TEST_A"], "plain value")
            self.assertEqual(os.environ["DOTENV_TEST_B"], "quoted")
            self.assertEqual(os.environ["DOTENV_TEST_C"], "single")
            self.assertEqual(os.environ["DOTENV_TEST_D"], "abc=def")

    def test_a_variable_already_set_in_the_environment_wins(self):
        with mock.patch.dict(os.environ, {"DOTENV_TEST_E": "from-terminal"}):
            load_dotenv(self.write("DOTENV_TEST_E=from-file\n"))
            self.assertEqual(os.environ["DOTENV_TEST_E"], "from-terminal")

    def test_a_missing_file_is_ignored(self):
        load_dotenv(pathlib.Path("/definitely/not/here/.env"))
