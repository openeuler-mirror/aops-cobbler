# ******************************************************************************
# Copyright (c) iSoftStone Technologies Co., Ltd. 2023-2024. All rights reserved.
# licensed under the Mulan PSL v2.
# You can use this software according to the terms and conditions of the Mulan PSL v2.
# You may obtain a copy of Mulan PSL v2 at:
#     http://license.coscl.org.cn/MulanPSL2
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FIT FOR A PARTICULAR
# PURPOSE.
# See the Mulan PSL v2 for more details.
# ******************************************************************************/
"""
Description: unit tests for util/aes_util.py
"""
import os
import unittest
from unittest.mock import MagicMock, patch

from cryptography.fernet import Fernet

from cobbled.conf import default_config
from cobbled.util import aes_util
from cobbled.util.aes_util import AesUtil
from cobbled.util.validate_util import run_ipmitool

TEST_AES_KEY = Fernet.generate_key().decode()
os.environ.setdefault(aes_util.AES_KEY_ENV, TEST_AES_KEY)

PLAINTEXT = "hello world"
ENCRYPTED = AesUtil.encrypt(PLAINTEXT)


class TestAesUtilEncrypt(unittest.TestCase):
    """Tests for AesUtil.encrypt method."""

    def test_aes_key_validation_and_rotation_visibility(self):
        """Key overrides are validated and rotation failures raise explicitly."""
        env_key = Fernet.generate_key().decode()
        config_key = Fernet.generate_key().decode()

        with patch.dict(os.environ, {aes_util.AES_KEY_ENV: "  " + env_key + "  "}):
            with patch.object(aes_util.configuration, "crypto", {"KEY": config_key}):
                self.assertEqual(aes_util.load_aes_key(), env_key)
                self.assertFalse(aes_util.using_legacy_default_key())

        with patch.dict(os.environ, {aes_util.AES_KEY_ENV: "   "}):
            with patch.object(aes_util.configuration, "crypto", {"KEY": config_key}):
                self.assertEqual(aes_util.load_aes_key(), config_key)

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(aes_util.AES_KEY_ENV, None)
            with patch.object(aes_util.configuration, "crypto", {"KEY": config_key}):
                self.assertEqual(aes_util.load_aes_key(), config_key)
            with patch.object(default_config, "crypto", {"KEY": config_key}):
                with patch.object(aes_util.configuration, "crypto",
                                  {"KEY": default_config.LEGACY_AES_KEY}):
                    self.assertTrue(aes_util.using_legacy_default_key())
                with patch.object(aes_util.configuration, "crypto", {"KEY": config_key}):
                    self.assertFalse(aes_util.using_legacy_default_key())
            with patch.object(aes_util.configuration, "crypto",
                              {"KEY": default_config.LEGACY_AES_KEY}):
                self.assertTrue(aes_util.using_legacy_default_key())
            with patch.object(aes_util.configuration, "crypto", {"KEY": "  "}):
                with self.assertRaises(ValueError) as context:
                    aes_util.load_aes_key()
                self.assertIn("[crypto] key", str(context.exception))
            with patch.object(aes_util.configuration, "crypto", {"KEY": "config-key"}):
                with self.assertRaises(ValueError) as context:
                    aes_util.load_aes_key()
                self.assertIn("not a valid Fernet key", str(context.exception))

        foreign_token = Fernet(Fernet.generate_key()).encrypt(b"secret").decode()
        with self.assertRaises(aes_util.AesDecryptionError):
            AesUtil.decrypt(foreign_token)
        with self.assertRaises(aes_util.AesDecryptionError):
            AesUtil.decrypt_stored(foreign_token)

    def test_encrypt_returns_string(self):
        """Test encrypt returns a string."""
        result = AesUtil.encrypt("test")
        self.assertIsInstance(result, str)

    def test_encrypt_non_empty(self):
        """Test encrypt returns non-empty string."""
        result = AesUtil.encrypt("test")
        self.assertTrue(len(result) > 0)

    def test_encrypt_decrypt_roundtrip(self):
        """Test encrypt then decrypt returns original."""
        encrypted = AesUtil.encrypt(PLAINTEXT)
        decrypted = AesUtil.decrypt(encrypted)
        self.assertEqual(decrypted, PLAINTEXT)


class TestAesUtilDecrypt(unittest.TestCase):
    """Tests for AesUtil.decrypt method."""

    def test_decrypt_valid(self):
        """Test decrypt returns original text."""
        encrypted = AesUtil.encrypt(PLAINTEXT)
        result = AesUtil.decrypt(encrypted)
        self.assertEqual(result, PLAINTEXT)

    def test_decrypt_passes_through_non_fernet_plaintext(self):
        """Non-Fernet values are treated as legacy plaintext and returned unchanged."""
        result = AesUtil.decrypt("invalid_ciphertext")
        self.assertEqual(result, "invalid_ciphertext")

    def test_decrypt_keeps_plaintext_shaped_like_fernet_prefix(self):
        """A plaintext starting with gAAAAA is not mistaken for a Fernet token."""
        value = "gAAAAA-not-a-valid-fernet-token"
        self.assertEqual(AesUtil.decrypt(value), value)

    def test_decrypt_empty(self):
        """Test decrypt handles empty string."""
        result = AesUtil.decrypt("")
        self.assertEqual(result, "")

    def test_decrypt_non_string_returns_empty_string(self):
        """Non-string ciphertext must yield a safe empty string, not raise."""
        for value in (None, 123, b"raw-bytes"):
            with self.subTest(value=value):
                result = AesUtil.decrypt(value)
                self.assertIsInstance(result, str)
                self.assertEqual(result, "")

    @patch("cobbled.util.validate_util.subprocess.run")
    def test_run_ipmitool_accepts_empty_password_without_type_error(self, mock_run):
        """Low-level run_ipmitool is type-safe; IPMIPower rejects empty passwords first."""
        mock_run.return_value = MagicMock(returncode=1)
        host = {"bmc_ip": "192.0.2.1", "bmc_user_name": "test", "bmc_passwd": None}
        password = AesUtil.decrypt(host.get("bmc_passwd"))
        self.assertEqual(run_ipmitool(host["bmc_ip"], host["bmc_user_name"], password,
                                      "power", "status"), 1)
        self.assertEqual(mock_run.call_args.args[0][8], "")


if __name__ == "__main__":
    unittest.main()
