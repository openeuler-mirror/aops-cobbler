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
from pathlib import Path

from flask import Blueprint, request, send_from_directory

WEBUI_DIR = Path(__file__).resolve().parent / "webui"
webui_bp = Blueprint("webui", __name__)


@webui_bp.route("/")
@webui_bp.route("/webui")
@webui_bp.route("/webui/")
@webui_bp.route("/webui/<path:filename>")
def serve_webui(filename="index.html"):
    return send_from_directory(WEBUI_DIR, filename)


@webui_bp.after_request
def set_webui_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    if (request.path in ("/", "/webui", "/webui/")
            or request.path.lower().endswith((".html", ".js", ".css"))
            or response.mimetype in ("text/html", "text/css", "application/javascript", "text/javascript")):
        response.headers["Cache-Control"] = "no-cache"
    return response


def register_webui(app):
    if "webui" not in app.blueprints:
        app.register_blueprint(webui_bp)
