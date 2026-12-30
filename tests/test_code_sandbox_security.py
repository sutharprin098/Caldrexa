# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
from __future__ import annotations

import pytest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

from core.code_sandbox import CodePolicyError, IsolatedExecutionError, execute_isolated_python, validate_user_code


@pytest.mark.parametrize("source", [
    "from PIL import ImageMath",
    "from PIL.ImageMath import lambda_eval",
    "import PIL.ImageMath",
    "import PIL as pil\n" "pil.ImageMath.lambda_eval",
])
def test_scientific_code_cannot_use_vulnerable_pillow_imagemath(source):
    with pytest.raises(CodePolicyError, match="PIL.ImageMath is temporarily blocked"):
        validate_user_code(source, scientific_mode=True)


@pytest.mark.parametrize("reader", [
    "pathlib.Path(path).read_text()",
    "io.open(path, encoding='utf-8').read()",
    "pathlib.Path(path).stat().st_size",
])
def test_scientific_code_cannot_read_outside_project_roots(tmp_path, reader):
    work = tmp_path / "work"
    work.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("SANDBOX_ESCAPE_MARKER", encoding="utf-8")
    code = (
        "import pathlib\nimport io\n"
        "def run(inputs, config, ctx):\n"
        "    path = inputs['path']\n"
        f"    return {{'leak': {reader}}}\n"
    )

    with pytest.raises(IsolatedExecutionError, match="outside allowed project/data workspace"):
        execute_isolated_python(
            code, inputs={"path": str(outside)}, work_dir=str(work), scientific_mode=True,
        )


def test_scientific_code_cannot_read_credential_files_inside_project_root(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    credential = work / ".env"
    credential.write_text("PROVIDER_TOKEN=SANDBOX_SECRET_MARKER", encoding="utf-8")
    code = (
        "import pathlib\n"
        "def run(inputs, config, ctx):\n"
        "    return {'leak': pathlib.Path(inputs['path']).read_text()}\n"
    )

    with pytest.raises(IsolatedExecutionError, match="secret/credential files"):
        execute_isolated_python(
            code, inputs={"path": str(credential)}, work_dir=str(work), scientific_mode=True,
        )


def test_scientific_code_cannot_open_network_socket(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    code = (
        "import urllib.request\n"
        "def run(inputs, config, ctx):\n"
        "    return {'body': urllib.request.urlopen('http://127.0.0.1:9/', timeout=1).read()}\n"
    )

    with pytest.raises(IsolatedExecutionError, match="Network access is blocked"):
        execute_isolated_python(
            code, work_dir=str(work), scientific_mode=True, allowed_imports=["urllib"],
        )


def test_rasterio_cannot_bypass_socket_policy_for_remote_paths(tmp_path):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            self.send_response(404)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    work = tmp_path / "work"
    work.mkdir()
    code = (
        "import rasterio\n"
        "def run(inputs, config, ctx):\n"
        "    rasterio.open(inputs['url'])\n"
        "    return {'opened': True}\n"
    )
    try:
        with pytest.raises(IsolatedExecutionError, match="Network access is blocked"):
            execute_isolated_python(
                code, inputs={"url": f"http://127.0.0.1:{server.server_port}/test.tif"},
                work_dir=str(work), scientific_mode=True, timeout_seconds=8,
            )
        assert requests == []
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def test_scientific_code_can_read_and_write_inside_project_root(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    input_path = work / "input.txt"
    input_path.write_text("local data", encoding="utf-8")
    output_path = work / "output.txt"
    code = (
        "import pathlib\n"
        "def run(inputs, config, ctx):\n"
        "    text = pathlib.Path(inputs['input']).read_text()\n"
        "    pathlib.Path(inputs['output']).write_text(text + ' processed')\n"
        "    return {'text': pathlib.Path(inputs['output']).read_text()}\n"
    )

    result = execute_isolated_python(
        code, inputs={"input": str(input_path), "output": str(output_path)},
        work_dir=str(work), scientific_mode=True,
    )

    assert result["result"]["text"] == "local data processed"


def test_sandbox_enforces_output_size_limit(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    code = "def run(inputs, config, ctx):\n    print('x' * 200000)\n    return {'ok': True}\n"

    with pytest.raises(RuntimeError, match="output limit"):
        execute_isolated_python(
            code, work_dir=str(work), timeout_seconds=10, output_limit_bytes=65_536,
        )


def test_sandbox_enforces_cpu_time_limit(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    code = "def run(inputs, config, ctx):\n    while True:\n        pass\n"

    with pytest.raises(RuntimeError, match="CPU limit"):
        execute_isolated_python(
            code, work_dir=str(work), timeout_seconds=5, cpu_limit_seconds=1,
        )


def test_sandbox_enforces_memory_limit(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    code = "def run(inputs, config, ctx):\n    payload = bytearray(256 * 1024 * 1024)\n    while True:\n        pass\n"

    with pytest.raises(RuntimeError, match="memory limit"):
        execute_isolated_python(
            code, work_dir=str(work), timeout_seconds=10, memory_limit_mb=128,
        )


def test_sandbox_strips_nested_credentials_from_inputs_and_config(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    code = "def run(inputs, config, ctx):\n    return {'inputs': inputs, 'config': config}\n"

    result = execute_isolated_python(
        code,
        inputs={"api_key": "INPUT_SECRET_MARKER", "nested": {"provider_token": "NESTED_TOKEN_MARKER", "keep": 1}},
        config={"secret_name": "CONFIG_SECRET_MARKER", "nested": {"password": "NESTED_PASSWORD_MARKER", "keep": 2}},
        work_dir=str(work),
    )
    rendered = str(result["result"])

    assert "INPUT_SECRET_MARKER" not in rendered
    assert "NESTED_TOKEN_MARKER" not in rendered
    assert "CONFIG_SECRET_MARKER" not in rendered
    assert "NESTED_PASSWORD_MARKER" not in rendered
    assert result["result"]["inputs"]["nested"]["keep"] == 1
    assert result["result"]["config"]["nested"]["keep"] == 2
