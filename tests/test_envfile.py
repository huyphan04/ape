"""Env file loader tests: parse rules, load semantics, config boundary."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

import ape.domain.policy as policy
from ape.domain.policy import load_config
from ape.infra.envfile import load_env_file, parse_env_text


class ParseEnvTextTests(unittest.TestCase):
    def test_pairs_comments_exports_and_duplicates(self):
        text = "\n".join([
            "# leading comment",
            "",
            "  # indented comment",
            "APE_STRATA_URL=http://192.168.1.200:8080",
            "export APE_TOKEN=abc123",
            "EMPTY=",
            "NOEQUALS",
            "DUP=first",
            "DUP=second",
            "SPACED  =  spaced value  ",
        ])
        self.assertEqual(parse_env_text(text), {
            "APE_STRATA_URL": "http://192.168.1.200:8080",
            "APE_TOKEN": "abc123",
            "EMPTY": "",
            "DUP": "second",
            "SPACED": "spaced value",
        })

    def test_strips_matching_quotes_only(self):
        got = parse_env_text('A="quoted"\n'
                             "B='sq'\n"
                             'C="half\n'
                             "D=plain\n")
        self.assertEqual(got["A"], "quoted")
        self.assertEqual(got["B"], "sq")
        self.assertEqual(got["C"], '"half')
        self.assertEqual(got["D"], "plain")


class LoadEnvFileTests(unittest.TestCase):
    def test_seeds_environ_without_clobbering_process_values(self):
        existing = "APE_TEST_EXISTING"
        new = "APE_TEST_NEW"
        prior = os.environ.get(existing)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text(f"{new}=from-file\n{existing}=from-file\n",
                            encoding="utf-8")
            os.environ[existing] = "process-value"
            try:
                parsed = load_env_file(path)
                self.assertEqual(parsed, {new: "from-file",
                                          existing: "from-file"})
                self.assertEqual(os.environ[new], "from-file")
                self.assertEqual(os.environ[existing], "process-value")
            finally:
                os.environ.pop(new, None)
                if prior is None:
                    os.environ.pop(existing, None)
                else:
                    os.environ[existing] = prior

    def test_missing_file_yields_empty(self):
        missing = Path(tempfile.gettempdir()) / "ape-envfile-missing.env"
        self.assertEqual(load_env_file(missing), {})

    def test_config_prefers_env_over_code_defaults(self):
        # load_config boundary: a process env value wins over the code
        # default, with no config.json present in the data dir.
        original = policy.CONFIG_PATH
        prior = os.environ.get("APE_STRATA_URL")
        with tempfile.TemporaryDirectory() as tmp:
            try:
                policy.CONFIG_PATH = Path(tmp) / "config.json"
                os.environ["APE_STRATA_URL"] = "http://env.example:8080"
                cfg = load_config()
            finally:
                policy.CONFIG_PATH = original
                if prior is None:
                    os.environ.pop("APE_STRATA_URL", None)
                else:
                    os.environ["APE_STRATA_URL"] = prior
        self.assertEqual(cfg["strata_url"], "http://env.example:8080")


if __name__ == "__main__":
    unittest.main()