#!/usr/bin/python3
# ******************************************************************************
# Copyright (c) iSoftStone Technologies Co., Ltd. 2023-2024. All rights reserved.
# licensed under the Mulan PSL v2.
# ******************************************************************************/
"""Re-encrypt raw_host.bmc_passwd when the AES key changes.

Run this tool while aops-cobbler is stopped:

    python3 -m cobbled.tools.reencrypt_bmc_passwords \
        --new-key-file /root/aops-aes-key.new --dry-run
    python3 -m cobbled.tools.reencrypt_bmc_passwords \
        --new-key-file /root/aops-aes-key.new

Use --old-key-file /root/aops-old-aes-key when the old key is not the current
configured key. Prefer key files or AOPS_OLD_AES_KEY/AOPS_AES_KEY environment
variables over key literals on the command line. When no old key can be
inferred, the tool refuses to guess: supply one explicitly, or use
--legacy-old-key only for data encrypted with the built-in public key.

Then configure the new key in [crypto] key or AOPS_AES_KEY and start the
service. See docs/crypto-key.md for the full upgrade and rotation steps.
"""

import argparse
import json
import os
import sys

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.orm import sessionmaker

from cobbled.conf import configuration, default_config
from cobbled.database import ENGINE
from cobbled.database.table import RawHost
from cobbled.util.aes_util import is_fernet_token

OLD_KEY_ENV = "AOPS_OLD_AES_KEY"


class ReencryptionError(RuntimeError):
    """One or more stored passwords cannot be decrypted with the old key."""


def _fernet(key, option):
    if not isinstance(key, str) or not key.strip():
        raise ValueError(f"{option} must not be empty")
    try:
        return Fernet(key.strip())
    except (TypeError, ValueError) as error:
        raise ValueError(f"{option} is not a valid Fernet key") from error


def reencrypt_bmc_passwords(session, old_key, new_key, *, dry_run=False,
                            skip_invalid=False):
    """Re-encrypt every raw_host.bmc_passwd from old_key to new_key."""
    old_suite = _fernet(old_key, "old key")
    new_suite = _fernet(new_key, "new key")
    stats = {
        "total": 0,
        "reencrypted": 0,
        "would_reencrypt": 0,
        "already_current": 0,
        "skipped": 0,
        "invalid_host_ids": [],
    }

    for host in session.query(RawHost).order_by(RawHost.host_id):
        stats["total"] += 1
        stored = host.bmc_passwd
        if not stored:
            stats["skipped"] += 1
            continue

        if is_fernet_token(stored):
            try:
                plaintext = old_suite.decrypt(stored.encode("utf-8")).decode("utf-8")
            except InvalidToken:
                try:
                    new_suite.decrypt(stored.encode("utf-8")).decode("utf-8")
                except InvalidToken:
                    stats["invalid_host_ids"].append(host.host_id)
                    if skip_invalid:
                        stats["skipped"] += 1
                        continue
                    session.rollback()
                    raise ReencryptionError(
                        "Stored BMC passwords cannot be decrypted with the old key: "
                        + ", ".join(stats["invalid_host_ids"]))
                else:
                    # 已经用新 key 加密过，重复执行时保持幂等。
                    stats["already_current"] += 1
                    continue
        else:
            # 兼容历史上直接保存明文的数据，迁移后统一改为密文。
            plaintext = stored

        if dry_run:
            stats["would_reencrypt"] += 1
            continue
        host.bmc_passwd = new_suite.encrypt(plaintext.encode("utf-8")).decode("utf-8")
        stats["reencrypted"] += 1

    if dry_run:
        session.rollback()
    else:
        session.commit()
    return stats


def _read_key_file(path, option):
    try:
        with open(path, "r", encoding="utf-8") as key_file:
            key = key_file.read().strip()
    except OSError as error:
        raise ValueError(f"{option} cannot be read: {path}") from error
    if not key:
        raise ValueError(f"{option} is empty: {path}")
    return key


def _default_old_key(new_key):
    """Return the inferred old key, or raise when it is unknown.

    Deployers commonly export AOPS_AES_KEY for the new key while the INI still
    holds the old one. The runtime prefers the environment variable, so using
    load_aes_key() here would select the new key as the old key and abort with
    "old key and new key must differ". Never guess the public legacy key: an
    unknown old key must be supplied explicitly so a wrong guess cannot look
    like a successful migration.
    """
    target = (new_key or "").strip()
    for candidate in (os.environ.get("AOPS_AES_KEY"),
                      configuration.crypto.get("KEY")):
        if (isinstance(candidate, str) and candidate.strip()
                and candidate.strip() != target):
            return candidate
    raise ValueError(
        "old key is unknown; pass --old-key, --old-key-file, set "
        f"{OLD_KEY_ENV}, or use --legacy-old-key for data encrypted with "
        "the built-in public key")


def build_parser():
    parser = argparse.ArgumentParser(
        description="Re-encrypt aops-cobbler BMC passwords for an AES key change.")
    parser.add_argument(
        "--old-key",
        help=(f"current Fernet key (default: ${OLD_KEY_ENV}, then the configured "
              "key when it differs from the new key)"))
    parser.add_argument(
        "--old-key-file",
        help="read the current Fernet key from this file")
    parser.add_argument(
        "--legacy-old-key", action="store_true",
        help="use the built-in public legacy key as the old key; only for data "
             "encrypted with that key")
    parser.add_argument(
        "--new-key",
        help="new Fernet key (default: $AOPS_AES_KEY)")
    parser.add_argument(
        "--new-key-file",
        help="read the new Fernet key from this file")
    parser.add_argument(
        "--dry-run", action="store_true",
        help="report how many rows would change without writing")
    parser.add_argument(
        "--skip-invalid", action="store_true",
        help="skip invalid rows; exit 3 means partial migration, exit 4 means "
             "dry-run would skip rows")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        new_key = args.new_key
        if args.new_key_file:
            new_key = _read_key_file(args.new_key_file, "--new-key-file")
        new_key = new_key or os.environ.get("AOPS_AES_KEY")

        old_key = args.old_key
        if args.old_key_file:
            old_key = _read_key_file(args.old_key_file, "--old-key-file")
        if not old_key:
            old_key = os.environ.get(OLD_KEY_ENV)
        if args.legacy_old_key:
            if old_key:
                raise ValueError(
                    "--legacy-old-key cannot be combined with an explicit old key")
            old_key = default_config.LEGACY_AES_KEY
        if not old_key:
            old_key = _default_old_key(new_key)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    if not new_key:
        parser.error("--new-key, --new-key-file or AOPS_AES_KEY is required")
    if old_key.strip() == new_key.strip():
        parser.error("old key and new key must differ")

    session = sessionmaker(bind=ENGINE)()
    try:
        stats = reencrypt_bmc_passwords(
            session, old_key, new_key,
            dry_run=args.dry_run, skip_invalid=args.skip_invalid)
    except (ValueError, ReencryptionError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    finally:
        session.close()

    print(json.dumps(stats, ensure_ascii=False, indent=2))
    if args.dry_run:
        print("dry run: no rows were modified", file=sys.stderr)
    if stats["invalid_host_ids"]:
        skipped = ", ".join(stats["invalid_host_ids"])
        if args.dry_run:
            print(
                "warning: dry run would skip hosts that cannot be decrypted "
                f"with the old key: {skipped}. No rows were modified.",
                file=sys.stderr)
            return 4
        print(
            "warning: partial migration committed. Successfully migrated "
            "rows now use the new key; activate the new key before starting "
            "aops-cobbler. Skipped hosts remain on the old key and will fail "
            f"until re-encrypted; keep the old key file for retry: {skipped}",
            file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
