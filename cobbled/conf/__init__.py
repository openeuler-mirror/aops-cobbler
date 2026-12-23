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
Description: manager configuration
"""


import configparser
import copy
import math
import os
import re

from cobbled.conf import default_config
from cobbled.conf.constant import ConfigCons

MULTIPLICATION_EXPRESSION = re.compile(r"\d+(?:\s*\*\s*\d+)+")
_NON_EMPTY_OPTIONS = {
    ("host", "ENABLE_INSTALL_LOG_VIEW"),
    ("host", "ENABLE_INSTALL_LOG_CHECK"),
    ("host", "OS_INSTALLED_TIME"),
    ("host", "SCHEDULER_INTERVAL_TIME"),
    ("host", "INSTALL_LOG_STARTUP_TIMEOUT"),
    ("host", "INSTALL_LOG_STALL_TIMEOUT"),
}
_INT_BOUNDS = {
    ("host", "RPM_SEARCH_TIMEOUT"): (1, 30),
    ("host", "OS_INSTALLED_TIME"): (1, None),
    ("host", "SCHEDULER_INTERVAL_TIME"): (1, 59),
    ("host", "INSTALL_LOG_STARTUP_TIMEOUT"): (1, None),
    ("host", "INSTALL_LOG_STALL_TIMEOUT"): (1, None),
}


class Config:
    """
    Merge system default configuration with configuration file.
    """

    def __init__(self, config_file, default=None):
        """
        Class instance initialization.

        Args:
            config_file(str): configuration file
            default(module): module of default configuration
        """
        # read default configuration

        if default is not None:
            for config in dir(default):
                value = getattr(default, config)
                setattr(self, config, copy.deepcopy(value) if isinstance(value, dict) else value)

        if os.path.exists(config_file):
            self.read_config(config_file)
        elif default is None:
            raise RuntimeError(f"Configuration file does not exist: {config_file}")

    def _load_conf(self, config_file):
        if not os.path.exists(config_file):
            raise RuntimeError(f"Configuration file does not exist: {config_file}")

        conf = configparser.RawConfigParser()
        try:
            conf.read(config_file)
        except configparser.ParsingError:
            raise RuntimeError(f"Failed to load the configuration file: {config_file}")

        return conf

    def _set_section_value(self, conf, section):
        temp_config = dict()
        # Use declared configuration types, never infer them from string contents.
        section_defaults = getattr(default_config, section, {})
        if not isinstance(section_defaults, dict):
            section_defaults = {}
        for key, value in conf.items(section):
            option = (section, key.upper())
            if option in _NON_EMPTY_OPTIONS and not value.strip():
                raise ValueError(f"{key} must not be empty")
            # An explicitly empty mode must fail closed instead of inheriting control.
            if not value and option != ("host", "BMC_POWER_MODE"):
                continue
            value_type = type(section_defaults.get(key.upper()))
            if value_type is int:
                if MULTIPLICATION_EXPRESSION.fullmatch(value):
                    value = math.prod(int(factor.strip()) for factor in value.split("*"))
                else:
                    value = int(value)
                if option in _INT_BOUNDS:
                    minimum, maximum = _INT_BOUNDS[option]
                    if maximum is None and value < minimum:
                        raise ValueError(f"{key} must be at least {minimum}")
                    if maximum is not None and not minimum <= value <= maximum:
                        raise ValueError(f"{key} must be between {minimum} and {maximum}")
            elif value_type is bool:
                value = conf.getboolean(section, key)
            temp_config[key.upper()] = value

        if not temp_config:
            return
        # let default configuration be merged with configuration from config file
        if hasattr(self, section):
            getattr(self, section).update(temp_config)
        else:
            setattr(self, section, temp_config)

    def read_config(self, config_file):
        """
        read configuration from file.

        Args:
            config_file(str): configuration file
        """

        conf = self._load_conf(config_file)

        for section in conf.sections():
            self._set_section_value(conf, section)


# read manager configuration
configuration = Config(ConfigCons.MANAGER_CONFIG_PATH, default_config)
