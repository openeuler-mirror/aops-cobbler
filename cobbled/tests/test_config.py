"""Regression tests for configuration value types."""

import copy
import re
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

from cobbled.conf import Config, default_config


class TestConfig(unittest.TestCase):
    def load_config(self, content, default=None):
        with tempfile.TemporaryDirectory() as directory:
            config_file = Path(directory) / "test.ini"
            config_file.write_text(content, encoding="utf-8")
            return Config(config_file, default)

    def test_credentials_remain_strings(self):
        for value in ("001234", "true", "false", "TRUE", "2*3"):
            for key in ("user", "passwd"):
                with self.subTest(value=value, key=key):
                    config = self.load_config(f"[cobbler_server]\n{key}={value}\n")
                    actual = config.cobbler_server[key.upper()]
                    self.assertIsInstance(actual, str)
                    self.assertEqual(actual, value)

    def test_declared_integer_options_are_converted(self):
        for section, defaults in vars(default_config).items():
            if not isinstance(defaults, dict):
                continue
            for key, value in defaults.items():
                if type(value) is not int:
                    continue
                with self.subTest(section=section, key=key):
                    config = self.load_config(f"[{section}]\n{key.lower()}=0012\n")
                    actual = getattr(config, section)[key]
                    self.assertIs(type(actual), int)
                    self.assertEqual(actual, 12)

    def test_upload_size_multiplication_is_supported(self):
        config = self.load_config(
            "[iso]\nmax_content_length=5 * 1024 * 1024 * 1024\n"
            "[script]\nmax_content_length=10 * 1024\n"
        )
        self.assertEqual(config.iso["MAX_CONTENT_LENGTH"], 5 * 1024 ** 3)
        self.assertEqual(config.script["MAX_CONTENT_LENGTH"], 10240)

    def test_rpm_search_timeout_is_bounded(self):
        for value in (0, -1, 31, "0 * 60", "2 * 16"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.load_config(f"[host]\nrpm_search_timeout={value}\n")

    def test_host_overrides_are_local_to_each_config(self):
        original = default_config.host.copy()
        first = self.load_config("[host]\nenable_install_log_check=true\n", default_config)
        second = self.load_config("", default_config)
        self.assertIs(first.host["ENABLE_INSTALL_LOG_CHECK"], True)
        self.assertIsNot(first.host, second.host)
        self.assertIsNot(second.host, default_config.host)
        self.assertEqual(default_config.host, original)
        self.assertEqual(second.host, original)

    def test_install_log_check_requires_a_boolean(self):
        for raw in ("true", "1", "yes", "on", "false", "0", "no", "off"):
            with self.subTest(raw=raw):
                config = self.load_config(f"[host]\nenable_install_log_check={raw}\n")
                self.assertIs(config.host["ENABLE_INSTALL_LOG_CHECK"], raw in ("true", "1", "yes", "on"))
        for raw in ("", "   ", "2", "-1", "invalid"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                self.load_config(f"[host]\nenable_install_log_check={raw}\n", default_config)

    def test_install_log_view_requires_a_boolean(self):
        for raw in ("true", "1", "yes", "on", "false", "0", "no", "off"):
            with self.subTest(raw=raw):
                config = self.load_config(f"[host]\nenable_install_log_view={raw}\n")
                self.assertIs(config.host["ENABLE_INSTALL_LOG_VIEW"], raw in ("true", "1", "yes", "on"))
        for raw in ("", "   ", "2", "-1", "invalid"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                self.load_config(f"[host]\nenable_install_log_view={raw}\n", default_config)

    def test_optional_empty_values_keep_defaults(self):
        config = self.load_config("[host]\ngateway=\n[crypto]\nkey=\n", default_config)
        self.assertEqual(config.host["GATEWAY"], default_config.host["GATEWAY"])
        self.assertEqual(config.crypto["KEY"], default_config.crypto["KEY"])

    def test_host_intervals_require_positive_integers(self):
        for key in (
            "os_installed_time", "scheduler_interval_time",
            "install_log_startup_timeout", "install_log_stall_timeout",
        ):
            for raw in ("", "   ", "0", "0 * 60", "-1", "invalid"):
                with self.subTest(key=key, raw=raw), self.assertRaises(ValueError):
                    self.load_config(f"[host]\n{key}={raw}\n", default_config)
            with self.subTest(key=key):
                config = self.load_config(f"[host]\n{key}=1\n", default_config)
                self.assertEqual(config.host[key.upper()], 1)

    def test_scheduler_interval_is_bounded(self):
        config = self.load_config("[host]\nscheduler_interval_time=59\n")
        self.assertEqual(config.host["SCHEDULER_INTERVAL_TIME"], 59)
        for raw in ("60", "2 * 30"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                self.load_config(f"[host]\nscheduler_interval_time={raw}\n")

    def test_other_values_remain_strings(self):
        config = self.load_config(
            "[mysql]\ndatabase_name=001234\n"
            "[host]\nsubnet_mask=24\n"
            "[custom]\nnumber=001234\nflag=false\nexpression=2*3\n"
        )
        self.assertEqual(config.mysql["DATABASE_NAME"], "001234")
        self.assertEqual(config.host["SUBNET_MASK"], "24")
        self.assertEqual(config.custom, {
            "NUMBER": "001234", "FLAG": "false", "EXPRESSION": "2*3"
        })

    def test_string_overrides_merge_with_defaults(self):
        default = ModuleType("test_defaults")
        default.cobbler_server = copy.deepcopy(default_config.cobbler_server)
        config = self.load_config("[cobbler_server]\npasswd=001234\n", default)
        self.assertEqual(config.cobbler_server["PASSWD"], "001234")
        self.assertEqual(config.cobbler_server["USER"], default_config.cobbler_server["USER"])

    def test_init_raises_when_file_missing_without_default(self):
        with tempfile.TemporaryDirectory() as directory:
            missing_file = str(Path(directory) / "missing.ini")
            with self.assertRaisesRegex(
                RuntimeError, re.escape(f"Configuration file does not exist: {missing_file}")
            ):
                Config(missing_file)

    def test_read_config_raises_when_file_missing(self):
        config = self.load_config("")
        with tempfile.TemporaryDirectory() as directory:
            missing_file = str(Path(directory) / "missing.ini")
            with self.assertRaisesRegex(
                RuntimeError, re.escape(f"Configuration file does not exist: {missing_file}")
            ):
                config.read_config(missing_file)

    def test_load_conf_raises_runtime_error_on_invalid_ini(self):
        with tempfile.TemporaryDirectory() as directory:
            config_file = Path(directory) / "broken.ini"
            config_file.write_text("[host]\ninvalid_line_without_delimiter\n", encoding="utf-8")
            with self.assertRaisesRegex(
                RuntimeError, re.escape(f"Failed to load the configuration file: {config_file}")
            ):
                Config(str(config_file))

    def test_declared_boolean_options_are_converted(self):
        with patch.object(default_config, "feature", {"ENABLED": False}, create=True):
            for raw, expected in (
                ("true", True),
                ("True", True),
                ("1", True),
                ("yes", True),
                ("on", True),
                ("false", False),
                ("False", False),
                ("0", False),
                ("no", False),
                ("off", False),
            ):
                with self.subTest(raw=raw):
                    config = self.load_config(f"[feature]\nenabled={raw}\n")
                    actual = config.feature["ENABLED"]
                    self.assertIs(type(actual), bool)
                    self.assertIs(actual, expected)

            with self.subTest(raw="invalid_bool"), self.assertRaises(ValueError):
                self.load_config("[feature]\nenabled=invalid_bool\n")


if __name__ == "__main__":
    unittest.main()
