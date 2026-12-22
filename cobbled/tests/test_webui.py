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
import importlib
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from cryptography.fernet import Fernet

from cobbled.util.file_util import FileUtil
from cobbled.webui_blueprint import register_webui


def _import_manage():
    if "cobbled.manage" in sys.modules:
        return sys.modules["cobbled.manage"]
    with patch.dict(os.environ, {"AOPS_AES_KEY": Fernet.generate_key().decode()}), \
            patch.object(FileUtil, "makedirs"), \
            patch("flask_apscheduler.APScheduler.start"):
        return importlib.import_module("cobbled.manage")


class TestWebUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manage = _import_manage()

    def setUp(self):
        self.app = self.manage.init_application(
            "cobbled", SimpleNamespace(), config={"SEND_FILE_MAX_AGE_DEFAULT": 3600}
        )
        self.client = self.app.test_client()

    def assert_webui_response(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response.headers["Cache-Control"], "no-cache")

    def test_index_routes(self):
        for path in ("/", "/webui", "/webui/", "/webui/index.html"):
            with self.subTest(path=path), self.client.get(path) as response:
                self.assert_webui_response(response)
                self.assertEqual(response.mimetype, "text/html")
                self.assertIn("<title>aops-cobbler 装机管理台</title>", response.get_data(as_text=True))

    def test_static_assets(self):
        assets = {
            "js/views/hosts.js": "export const hosts = [];",
            "css/layout.css": "body { margin: 0; }",
            "page.html": "<p>Page</p>",
            "help.htm": "<p>Help</p>",
        }
        with TemporaryDirectory() as directory, patch("cobbled.webui_blueprint.WEBUI_DIR", directory):
            for filename, content in assets.items():
                asset = Path(directory) / filename
                asset.parent.mkdir(parents=True, exist_ok=True)
                asset.write_text(content, encoding="utf-8")
                with self.subTest(filename=filename), self.client.get("/webui/" + filename) as response:
                    self.assert_webui_response(response)
                    self.assertEqual(response.get_data(as_text=True), content)

    def test_install_progress_assets(self):
        assets = {
            "js/api.js": ("queryInstallProgress", "queryInstallLog"),
            "js/views/hosts.js": ("hostDetailBasic", "hostDetailProgress", "../install_progress.js"),
            "js/install_progress.js": ("createInstallProgress", "visibilitychange", "等待完成回调"),
            "css/components.css": (".detail-tabs", ".install-stages", ".install-lines"),
        }
        for name, markers in assets.items():
            with self.subTest(name=name), self.client.get("/webui/" + name) as response:
                self.assert_webui_response(response)
                for marker in markers:
                    self.assertIn(marker, response.get_data(as_text=True))

    def test_missing_asset(self):
        with self.client.get("/webui/js/missing.js") as response:
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")

    def test_path_traversal(self):
        for path in ("/webui/../manage.py", "/webui/%2e%2e/manage.py",
                     "/webui/..%2fmanage.py", "/webui/../../setup.py"):
            with self.subTest(path=path), self.client.get(path) as response:
                self.assertEqual(response.status_code, 404)
                self.assertNotIn(b"def init_application", response.data)
                self.assertNotIn(b"from setuptools import", response.data)

    def test_startup_gate_failure(self):
        client = self.manage.app.test_client()
        with patch.object(self.manage, "enforce_startup_gates", side_effect=RuntimeError("DB unavailable")), \
                patch.object(self.manage.LOGGER, "error"):
            for path in ("/", "/webui", "/webui/", "/webui/index.html"):
                with self.subTest(path=path), client.get(path) as response:
                    self.assert_webui_response(response)
            for method, path in (("GET", "/cobbler/health"), ("POST", "/cobbler/queryHosts")):
                with self.subTest(path=path), client.open(path, method=method) as response:
                    self.assertEqual(response.status_code, 503)
                    self.assertEqual(response.get_json(), {
                        "code": 503, "msg": "Service prerequisites are not satisfied."
                    })

    def test_registration_is_idempotent(self):
        self.assertIn("webui", self.app.blueprints)
        self.assertNotIn("manager", self.app.blueprints)
        register_webui(self.app)
        register_webui(self.app)
        with self.client.get("/") as response:
            self.assert_webui_response(response)

    def test_bundled_webui_assets_and_isolation(self):
        from cobbled.webui_blueprint import WEBUI_DIR

        expected_assets = (
            "index.html",
            "css/tokens.css",
            "css/layout.css",
            "css/components.css",
            "js/main.js",
            "js/api.js",
            "js/install_progress.js",
            "js/validators.js",
            "js/state.js",
            "js/ui.js",
            "js/views/hosts.js",
            "js/views/iso.js",
            "js/views/kickstart.js",
            "js/views/scripts.js",
            "js/views/health.js",
        )
        self.assertEqual(list(Path(WEBUI_DIR).rglob("*.py")), [])
        for asset in expected_assets:
            with self.subTest(asset=asset), self.client.get("/webui/" + asset) as response:
                self.assert_webui_response(response)
                self.assertGreater(len(response.data), 0)


if __name__ == "__main__":
    unittest.main()
