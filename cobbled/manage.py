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
Description: Manager that start aops-cobbler
"""


from flask_apscheduler import APScheduler

from cobbled.util.apscheduler import SchedulerConfig
from flask import Flask, request
from flask.blueprints import Blueprint
from flask_restful import Api
from cobbled.conf import configuration
from cobbled.log.log import LOGGER
from cobbled.util.aes_util import ensure_production_aes_key
from cobbled.webui_blueprint import register_webui

try:
    from gevent import monkey, pywsgi

    monkey.patch_all(ssl=False)
except Exception as error:
    pywsgi = None
    LOGGER.warning("gevent unavailable (%s); using stdlib wsgiref for direct execution", error)

# URLS 会拉入所有视图及数据库模块；放在 monkey patch 之后，确保 gevent 能接管驱动 I/O。
from cobbled.url import URLS  # noqa: E402
from cobbled.database.host import NonCanonicalHostIdError, ensure_canonical_host_ids  # noqa: E402


def init_application(name: str, settings, register_urls: list = None, config: dict = None):
    """
    Init application
    Returns:
        app: flask application
    """
    service_module = __import__(name, fromlist=[name])
    app = Flask(service_module.__name__)

    # Unique configuration for flask service initialization
    if config:
        for config_item, config_content in config.items():
            app.config[config_item] = config_content

    # url routing address of the api service
    # register the routing address into the blueprint
    if register_urls:
        api = _register_blue_point(register_urls)
        api.init_app(app)
        app.register_blueprint(Blueprint('manager', __name__))

    register_webui(app)

    # sync service config
    for config in [config for config in dir(settings) if not config.startswith("_")]:
        setattr(configuration, config, getattr(settings, config))

    return app


def _register_blue_point(urls):
    api = Api()
    for view, url in urls:
        api.add_resource(view, url)
    return api


app = init_application(name="cobbled", settings=configuration, register_urls=URLS)
_gates_checked = False
_gate_error = None


def enforce_startup_gates():
    """所有服务入口共用的一次性门禁；不在模块导入期连接数据库。"""
    global _gates_checked, _gate_error
    if _gates_checked:
        if _gate_error is not None:
            raise _gate_error
        return
    try:
        ensure_production_aes_key()
    except RuntimeError as error:
        _gate_error = error
        _gates_checked = True
        raise
    try:
        ensure_canonical_host_ids()
    except NonCanonicalHostIdError as error:
        # 数据问题是确定性的，缓存避免后续每个请求重复扫描两张表；
        # DB 瞬时故障不缓存，下一次请求可以重试。
        _gate_error = error
        _gates_checked = True
        raise
    _gates_checked = True


@app.before_request
def _run_startup_gates_once():
    if request.blueprint == "webui":
        return None
    # uWSGI / gunicorn 等直接导入 app 的入口，在首次 API 请求前完成 DB 门禁。
    try:
        enforce_startup_gates()
    except Exception as error:
        LOGGER.error("Startup prerequisites failed: %s", error, exc_info=True)
        return {"code": 503, "msg": "Service prerequisites are not satisfied."}, 503


max_content_length = configuration.iso.get("MAX_CONTENT_LENGTH")
if not isinstance(max_content_length, int) or max_content_length <= 0:
    raise ValueError("iso.max_content_length must be a positive integer")
app.config["MAX_CONTENT_LENGTH"] = max_content_length
app.config.from_object(SchedulerConfig())
scheduler = APScheduler()
# 将调度器对象与Flask应用程序实例(app)相关联
scheduler.init_app(app)
app.apscheduler = scheduler
# AES 门禁不依赖数据库，在进程启动阶段先于后台任务执行；DB 门禁保持惰性。
ensure_production_aes_key()
scheduler.start()

def _serve_forever():
    """Serve the app with gevent when available, otherwise stdlib wsgiref."""
    address = (configuration.cobbler_client.get('IP'), configuration.cobbler_client.get('PORT'))
    if pywsgi is not None:
        server = pywsgi.WSGIServer(address, app, log=app.logger)
    else:
        from wsgiref.simple_server import make_server
        server = make_server(address[0], address[1], app)
    LOGGER.info("aops-cobbler server Successfully started")
    server.serve_forever()


if __name__ == "__main__":
    enforce_startup_gates()
    _serve_forever()
