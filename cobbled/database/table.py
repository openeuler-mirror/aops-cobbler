#!/usr/bin/python3
# ******************************************************************************
# Copyright (c) iSoftStone Technologies Co., Ltd. 2023-2024. All rights reserved.
# licensed under the Mulan PSL v2.
# You can use this software according to the terms and conditions of the Mulan PSL v2.
# You may obtain a copy of Mulan PSL v2 at:
#     http://license.coscl.org.cn/MulanPSL2
# THIS SOFTWARE IS PROVIDED ON AN 'AS IS' BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FIT FOR A PARTICULAR
# PURPOSE.
# See the Mulan PSL v2 for more details.
# ******************************************************************************/
"""
Time:
Author:
Description: mysql tables
"""


from sqlalchemy import Column, Index, UniqueConstraint
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.sql.sqltypes import BigInteger, DateTime, Integer, String
import uuid
Base = declarative_base()


class MyBase:
    """
    Class that provide helper function
    """

    def __init__(self):
        self.__table__ = None

    def to_dict(self):
        """
        Transfer query data to dict

        Returns:
            dict
        """
        return {col.name: getattr(self, col.name) for col in self.__table__.columns}  # pylint: disable=E1101


class RawHost(Base, MyBase):  # pylint: disable=R0903
    """
    Host table
    """

    __tablename__ = "raw_host"
    __table_args__ = (
        UniqueConstraint("bmc_ip", name="uk_raw_host_bmc_ip"),
        UniqueConstraint("host_mac", name="uk_raw_host_host_mac"),
    )

    host_id = Column(String(36), primary_key=True, nullable=False, default=lambda: str(uuid.uuid4()))
    host_name = Column(String(63), nullable=False)
    bmc_ip = Column(String(16), nullable=False)
    bmc_user_name = Column(String(128), nullable=False)
    bmc_passwd = Column(String(512), nullable=False)
    host_ip = Column(String(16), nullable=True)
    status = Column(Integer(), default=0)
    host_mac = Column(String(18), nullable=False)
    installation_round = Column(String(36), nullable=True)
    installation_started_at = Column(DateTime, nullable=True)
    installation_log_basename = Column(String(128), nullable=True)
    installation_log_start_offset = Column(BigInteger, nullable=True)
    installation_log_file_id = Column(String(64), nullable=True)
    installation_system = Column(String(160), nullable=True)
    created_time = Column(DateTime, nullable=True)
    update_time = Column(DateTime, nullable=True)


class InstallationCleanup(Base):
    """每台主机保留最近一轮的清理结果；新轮次只能替换已完成记录。"""

    __tablename__ = "installation_cleanup"
    __table_args__ = (Index("cleanup_due", "state", "next_attempt_at"),)

    host_id = Column(String(36), primary_key=True)
    round_id = Column(String(36), nullable=False)
    system_name = Column(String(160), nullable=False)
    state = Column(String(16), nullable=False, default="pending")
    failures = Column(Integer, nullable=False, default=0)
    next_attempt_at = Column(DateTime, nullable=True)
    last_error = Column(String(512), nullable=True)


class InstallationEvent(Base):
    """每轮每个阶段只保留一个结果。"""

    __tablename__ = "installation_event"
    __table_args__ = (
        UniqueConstraint("host_id", "round_id", "stage", name="uq_install_event_stage"),
        Index("idx_install_event_host_round", "host_id", "round_id", "id"),
        {"mysql_charset": "utf8mb4", "sqlite_autoincrement": True},
    )

    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    host_id = Column(String(36).with_variant(String(36, collation="utf8mb4_bin"), "mysql"), nullable=False)
    round_id = Column(String(36).with_variant(String(36, collation="utf8mb4_bin"), "mysql"), nullable=False)
    stage = Column(String(32), nullable=False)
    status = Column(String(16), nullable=False)
    message = Column(String(512), nullable=True)
    created_at = Column(DateTime, nullable=False)
