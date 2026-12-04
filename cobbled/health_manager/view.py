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
"""Restful APIs for service health and runtime self-check."""

from flask import current_app, request
from flask_restful import Resource

from cobbled.conf.constant import HealthCons
from cobbled.health_manager.checker import HealthChecker
from cobbled.util.response_util import ResUtil

DEFAULT_HEALTH_CHECKER = HealthChecker()

_STATUS_CODE_AND_MSG = {
    "ok": (200, HealthCons.HEALTHY_TIPS),
    "degraded": (200, HealthCons.DEGRADED_TIPS),
    "unhealthy": (503, HealthCons.UNHEALTHY_TIPS),
}


def _parse_refresh_param(raw_refresh):
    """Parse query parameter `refresh` into a boolean, or return None if invalid."""
    normalized = (raw_refresh or "").strip().lower()
    if normalized in ("", "0", "false"):
        return False
    if normalized in ("1", "true"):
        return True
    return None


class HealthCheck(Resource):
    """
    Interface for service liveness and environment self-check.
    Restful API: GET
    """

    def get(self):
        mode = request.args.get("mode", "full")
        if mode not in HealthCons.VALID_MODES:
            return ResUtil.failed(HealthCons.INVALID_MODE_TIPS)

        if mode == "live":
            data = DEFAULT_HEALTH_CHECKER.check_live()
            return ResUtil.success_or_failed(200, HealthCons.HEALTHY_TIPS, data)

        refresh = _parse_refresh_param(request.args.get("refresh"))
        if refresh is None:
            return ResUtil.failed(HealthCons.INVALID_REFRESH_TIPS)

        scheduler = getattr(current_app, "apscheduler", None)
        data = DEFAULT_HEALTH_CHECKER.check_full(scheduler=scheduler, refresh=refresh)
        code, msg = _STATUS_CODE_AND_MSG.get(data["status"], (503, HealthCons.UNHEALTHY_TIPS))
        return ResUtil.success_or_failed(code, msg, data)
