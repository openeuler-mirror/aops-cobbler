#!/usr/bin/python3
# ******************************************************************************
# Copyright (c) iSoftStone Technologies Co., Ltd. 2023-2024. All rights reserved.
# licensed under the Mulan PSL v2.
# ******************************************************************************/
"""Tests for the BMC password re-encryption tool."""

import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from cobbled.database.table import Base, RawHost
from cobbled.tools import reencrypt_bmc_passwords as tool
from cobbled.tools.reencrypt_bmc_passwords import (
    ReencryptionError,
    reencrypt_bmc_passwords,
)


class TestReencryptBmcPasswords(unittest.TestCase):
    def setUp(self):
        self.old_key = Fernet.generate_key().decode()
        self.new_key = Fernet.generate_key().decode()
        self.old_suite = Fernet(self.old_key)
        self.new_suite = Fernet(self.new_key)
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)

    @staticmethod
    def _add_host(session, index, password):
        session.add(RawHost(
            host_id="host-%d" % index,
            host_name="host-%d" % index,
            bmc_ip="192.0.2.%d" % (index + 1),
            bmc_user_name="admin",
            bmc_passwd=password,
            host_mac="aa:bb:cc:dd:ee:%02x" % index,
        ))

    def test_reencrypts_fernet_and_plaintext_rows(self):
        with Session(self.engine) as session:
            for index, password in enumerate((
                    self.old_suite.encrypt(b"encrypted-secret").decode(),
                    "legacy-plaintext")):
                self._add_host(session, index, password)
            session.commit()

            dry_run = reencrypt_bmc_passwords(
                session, self.old_key, self.new_key, dry_run=True)
            self.assertEqual(dry_run["would_reencrypt"], 2)
            self.assertEqual(dry_run["reencrypted"], 0)

            stats = reencrypt_bmc_passwords(session, self.old_key, self.new_key)
            self.assertEqual(stats["total"], 2)
            self.assertEqual(stats["reencrypted"], 2)
            self.assertEqual(stats["invalid_host_ids"], [])
            passwords = {
                host.host_id: self.new_suite.decrypt(host.bmc_passwd.encode("utf-8")).decode("utf-8")
                for host in session.query(RawHost)
            }

        self.assertEqual(passwords, {
            "host-0": "encrypted-secret",
            "host-1": "legacy-plaintext",
        })

    def test_second_run_keeps_rows_already_encrypted_with_new_key(self):
        new_cipher = self.new_suite.encrypt(b"new-secret").decode()
        with Session(self.engine) as session:
            self._add_host(session, 0, new_cipher)
            session.commit()

            stats = reencrypt_bmc_passwords(session, self.old_key, self.new_key)
            stored = session.query(RawHost).one().bmc_passwd

        self.assertEqual(stats["already_current"], 1)
        self.assertEqual(stats["reencrypted"], 0)
        self.assertEqual(stats["invalid_host_ids"], [])
        self.assertEqual(stored, new_cipher)

    def test_empty_old_key_file_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            empty_key = os.path.join(temp_dir, "old.key")
            new_key = os.path.join(temp_dir, "new.key")
            open(empty_key, "w", encoding="utf-8").close()
            with open(new_key, "w", encoding="utf-8") as key_file:
                key_file.write(self.new_key)

            with patch.object(tool, "sessionmaker") as session_factory, \
                    patch("builtins.print"):
                self.assertEqual(tool.main([
                    "--old-key-file", empty_key,
                    "--new-key-file", new_key,
                ]), 1)
        session_factory.assert_not_called()

    def test_aops_aes_key_for_new_key_uses_configured_old_key(self):
        """AOPS_AES_KEY must not shadow the INI old key when it is the new key."""
        session = MagicMock()
        with patch.object(tool, "sessionmaker") as session_factory, \
                patch.object(tool, "reencrypt_bmc_passwords",
                             return_value={"invalid_host_ids": []}) as migrate, \
                patch("builtins.print"), \
                patch.dict(tool.configuration.crypto, {"KEY": self.old_key}), \
                patch.dict(os.environ, {
                    "AOPS_AES_KEY": self.new_key,
                    "AOPS_OLD_AES_KEY": "",
                }):
            session_factory.return_value.return_value = session
            self.assertEqual(tool.main([]), 0)
        self.assertEqual(
            migrate.call_args.args[1:3], (self.old_key, self.new_key))

    def test_unknown_old_key_is_rejected(self):
        """Never silently fall back to the public legacy key."""
        with patch.object(tool, "sessionmaker") as session_factory, \
                patch.object(tool, "reencrypt_bmc_passwords") as migrate, \
                patch("builtins.print") as print_mock, \
                patch.dict(tool.configuration.crypto, {"KEY": ""}), \
                patch.dict(os.environ, {
                    "AOPS_AES_KEY": self.new_key,
                    "AOPS_OLD_AES_KEY": "",
                }):
            self.assertEqual(tool.main(["--new-key", self.new_key]), 1)
        session_factory.assert_not_called()
        migrate.assert_not_called()
        output = " ".join(
            str(call.args[0]) for call in print_mock.call_args_list if call.args)
        self.assertIn("old key is unknown", output)

    def test_legacy_old_key_requires_explicit_opt_in(self):
        """The public legacy key is only used with --legacy-old-key."""
        session = MagicMock()
        with patch.object(tool, "sessionmaker") as session_factory, \
                patch.object(tool, "reencrypt_bmc_passwords",
                             return_value={"invalid_host_ids": []}) as migrate, \
                patch("builtins.print"), \
                patch.dict(tool.configuration.crypto, {"KEY": ""}), \
                patch.dict(os.environ, {
                    "AOPS_AES_KEY": self.new_key,
                    "AOPS_OLD_AES_KEY": "",
                }):
            session_factory.return_value.return_value = session
            self.assertEqual(
                tool.main(["--new-key", self.new_key, "--legacy-old-key"]), 0)
        self.assertEqual(
            migrate.call_args.args[1], tool.default_config.LEGACY_AES_KEY)

    def test_invalid_token_rolls_back_all_rows(self):
        valid_cipher = self.old_suite.encrypt(b"valid-secret").decode()
        invalid_cipher = Fernet(Fernet.generate_key()).encrypt(b"other-key").decode()
        with Session(self.engine) as session:
            self._add_host(session, 0, valid_cipher)
            self._add_host(session, 1, invalid_cipher)
            session.commit()

            with self.assertRaises(ReencryptionError) as context:
                reencrypt_bmc_passwords(session, self.old_key, self.new_key)

            self.assertIn("host-1", str(context.exception))
            stored = {
                host.host_id: host.bmc_passwd
                for host in session.query(RawHost)
            }

        self.assertEqual(stored, {"host-0": valid_cipher, "host-1": invalid_cipher})

    def test_skip_invalid_reports_bad_rows_and_skips_empty_passwords(self):
        valid_cipher = self.old_suite.encrypt(b"valid-secret").decode()
        invalid_cipher = Fernet(Fernet.generate_key()).encrypt(b"other-key").decode()
        with Session(self.engine) as session:
            self._add_host(session, 0, valid_cipher)
            self._add_host(session, 1, invalid_cipher)
            self._add_host(session, 2, "")
            session.commit()

            stats = reencrypt_bmc_passwords(
                session, self.old_key, self.new_key, skip_invalid=True)

            stored = {
                host.host_id: host.bmc_passwd
                for host in session.query(RawHost)
            }

        self.assertEqual(stats["reencrypted"], 1)
        self.assertEqual(stats["skipped"], 2)
        self.assertEqual(stats["invalid_host_ids"], ["host-1"])
        self.assertEqual(
            self.new_suite.decrypt(stored["host-0"].encode("utf-8")).decode("utf-8"),
            "valid-secret")
        self.assertEqual(stored["host-1"], invalid_cipher)
        self.assertEqual(stored["host-2"], "")

    def test_main_returns_partial_failure_when_rows_were_skipped(self):
        """--skip-invalid reports partial success with exit code 3."""
        session = MagicMock()
        for stats, expected in (
                ({"invalid_host_ids": ["host-1"]}, 3),
                ({"invalid_host_ids": []}, 0)):
            with self.subTest(expected=expected), \
                    patch.object(tool, "sessionmaker") as session_factory, \
                    patch.object(tool, "reencrypt_bmc_passwords",
                                 return_value=stats), \
                    patch("builtins.print") as print_mock, \
                    patch.dict(os.environ, {
                        "AOPS_AES_KEY": self.new_key,
                        "AOPS_OLD_AES_KEY": self.old_key,
                    }):
                session_factory.return_value.return_value = session
                self.assertEqual(tool.main([]), expected)
                if expected == 3:
                    output = " ".join(
                        str(call.args[0]) for call in print_mock.call_args_list if call.args)
                    self.assertIn("activate the new key", output)

    def test_dry_run_returns_four_when_rows_would_be_skipped(self):
        """Dry-run must not reuse the partial-commit exit code."""
        session = MagicMock()
        with patch.object(tool, "sessionmaker") as session_factory, \
                patch.object(tool, "reencrypt_bmc_passwords",
                             return_value={"invalid_host_ids": ["host-1"]}), \
                patch("builtins.print") as print_mock, \
                patch.dict(os.environ, {
                    "AOPS_AES_KEY": self.new_key,
                    "AOPS_OLD_AES_KEY": self.old_key,
                }):
            session_factory.return_value.return_value = session
            self.assertEqual(
                tool.main(["--dry-run", "--skip-invalid"]), 4)
        output = " ".join(
            str(call.args[0]) for call in print_mock.call_args_list if call.args)
        self.assertIn("No rows were modified", output)


if __name__ == "__main__":
    unittest.main()
