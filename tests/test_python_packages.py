# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import os
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import server
from core.nodes.pipeline_nodes import PythonProcessNode
from core import python_packages


class _ExecutionContext:
    node_id = "test-python"

    def __init__(self):
        self.logs = []

    def log(self, message):
        self.logs.append(message)


class _SuccessfulProcess:
    stdout = iter(("Collecting example-package\n", "Successfully installed example-package\n"))

    def poll(self):
        return 0

    def wait(self):
        return 0


class TestPythonPackages(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(server.app)

    def test_package_spec_accepts_pypi_name_and_version(self):
        self.assertEqual(python_packages.validate_package_spec("pyogrio>=0.9.0"), "pyogrio>=0.9.0")

    def test_package_spec_rejects_urls_and_pip_options(self):
        for value in ("https://example.com/pkg.whl", "--index-url=https://example.com", "one two"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                python_packages.validate_package_spec(value)

    def test_frozen_install_targets_persistent_app_package_directory(self):
        with tempfile.TemporaryDirectory() as temp_dir, patch.dict(
            os.environ, {"LOCALAPPDATA": temp_dir}
        ), patch.object(sys, "frozen", True, create=True), patch.object(
            python_packages, "_compatible_python_command", return_value=["py", "-3.11"]
        ):
            command = python_packages._install_command("pyogrio")

        self.assertIn("--target", command)
        self.assertIn(
            os.path.join(temp_dir, "Caldrexa", "python-packages"),
            command,
        )

    def test_install_request_requires_local_app_origin(self):
        python_packages.validate_local_package_request(
            "127.0.0.1",
            "http://127.0.0.1:8765",
            request_host="127.0.0.1",
        )
        with self.assertRaises(PermissionError):
            python_packages.validate_local_package_request(
                "198.51.100.10",
                "http://localhost:8765",
                request_host="localhost",
            )
        with self.assertRaises(PermissionError):
            python_packages.validate_local_package_request(
                "127.0.0.1",
                None,
                request_host="127.0.0.1",
            )
        with self.assertRaises(PermissionError):
            python_packages.validate_local_package_request(
                "127.0.0.1",
                "https://public-tunnel.example",
                request_host="public-tunnel.example",
            )

    def test_install_api_returns_job_identifier(self):
        expected = {"install_id": "test-job", "package": "pyogrio", "status": "queued"}
        with patch.object(server, "_require_local_package_request"), patch.object(
            server, "start_package_install", return_value=expected
        ):
            response = self.client.post(
                "/api/python-packages/install",
                json={"package": "pyogrio"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), expected)

    def test_install_api_requires_a_loopback_client_and_local_origin(self):
        expected = {"install_id": "test-job", "package": "pyogrio", "status": "queued"}
        local_origin = "http://127.0.0.1:8765"
        with patch.object(server, "start_package_install", return_value=expected):
            local_client = TestClient(
                server.app,
                base_url=local_origin,
                client=("127.0.0.1", 50000),
            )
            accepted = local_client.post(
                "/api/python-packages/install",
                json={"package": "pyogrio"},
                headers={"Origin": local_origin},
            )
            remote_client = TestClient(
                server.app,
                base_url=local_origin,
                client=("198.51.100.10", 50000),
            )
            rejected = remote_client.post(
                "/api/python-packages/install",
                json={"package": "pyogrio"},
                headers={"Origin": local_origin},
            )

        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(rejected.status_code, 403)

    def test_install_api_exposes_validation_errors(self):
        with patch.object(server, "_require_local_package_request"), patch.object(
            server, "start_package_install", side_effect=ValueError("Invalid package name")
        ):
            response = self.client.post(
                "/api/python-packages/install",
                json={"package": "invalid"},
            )

        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"], "Invalid package name")

    def test_package_install_job_returns_terminal_output(self):
        process = _SuccessfulProcess()
        with patch("core.python_packages.subprocess.Popen", return_value=process):
            job = python_packages.start_package_install("example-package")
            deadline = time.monotonic() + 2
            result = python_packages.get_package_install(job["install_id"])
            while result["status"] in ("queued", "running") and time.monotonic() < deadline:
                time.sleep(0.01)
                result = python_packages.get_package_install(job["install_id"])

        self.assertEqual(result["status"], "succeeded")
        self.assertIn("Successfully installed example-package", result["logs"])

    def test_python_node_records_all_stdout_and_stderr_lines(self):
        context = _ExecutionContext()
        code = (
            "def run(inputs, config, ctx):\n"
            "    for number in range(25):\n"
            "        print(f'line {number}')\n"
            "    ctx.log('stderr line', level='error')\n"
            "    return {'metrics': {'lines': 26}}\n"
        )
        with patch("core.secrets_vault.get_all_secrets_map", return_value={}):
            result = PythonProcessNode().run({}, {"code": code}, context)

        self.assertEqual(result.status, "success")
        self.assertEqual(len(context.logs), 26)
        self.assertIn("line 24", context.logs)
        self.assertEqual(context.logs[-1], "stderr line")

    def test_python_node_logs_output_before_an_execution_error(self):
        context = _ExecutionContext()
        code = "def run(inputs, config, ctx):\n    print('before failure')\n    raise RuntimeError('node failed')\n"
        with patch("core.secrets_vault.get_all_secrets_map", return_value={}):
            with self.assertRaisesRegex(RuntimeError, "node failed"):
                PythonProcessNode().run({}, {"code": code}, context)

        self.assertIn("before failure", context.logs)

    def test_parallel_python_nodes_keep_stdout_and_stderr_separate(self):
        from concurrent.futures import ThreadPoolExecutor

        contexts = [_ExecutionContext(), _ExecutionContext()]
        code = (
            "import time\n"
            "def run(inputs, config, ctx):\n"
            "    for number in range(30):\n"
            "        print(config['marker'], number)\n"
            "        ctx.log(config['marker'] + '-err ' + str(number), level='error')\n"
            "        time.sleep(0.002)\n"
            "    return {'done': True}\n"
        )
        def run(index):
            return PythonProcessNode().run({}, {"code": code, "marker": f"worker{index}"}, contexts[index])

        with patch("core.secrets_vault.get_all_secrets_map", return_value={}), ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(run, range(2)))
        self.assertTrue(all(result.status == "success" for result in results))
        for index, context in enumerate(contexts):
            self.assertEqual(len(context.logs), 60)
            self.assertTrue(all(line.startswith(f"worker{index}") for line in context.logs))

    def test_nested_capture_restores_streams_after_exception(self):
        import io
        import sys
        from core.output_capture import capture_thread_output

        original_stdout, original_stderr = sys.stdout, sys.stderr
        outer, inner = io.StringIO(), io.StringIO()
        with capture_thread_output(outer, outer):
            print("outer before")
            with self.assertRaisesRegex(RuntimeError, "failure"):
                with capture_thread_output(inner, inner):
                    print("inner", file=sys.stderr)
                    raise RuntimeError("failure")
            print("outer after")
        self.assertEqual(outer.getvalue(), "outer before\nouter after\n")
        self.assertEqual(inner.getvalue(), "inner\n")
        self.assertIs(sys.stdout, original_stdout)
        self.assertIs(sys.stderr, original_stderr)

    def test_test_step_returns_all_python_node_logs_on_failure(self):
        node = {
            "id": "test-python",
            "type": "python_process",
            "data": {
                "node_type": "python_process",
                "config": {
                    "code": "def run(inputs, config, ctx):\n    print('before failure')\n    raise RuntimeError('node failed')\n"
                },
            },
        }
        with patch("core.secrets_vault.get_all_secrets_map", return_value={}):
            response = self.client.post("/api/execute/test-step", json={"node": node})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "error")
        self.assertTrue(any("before failure" in line for line in response.json()["logs"]))
        self.assertTrue(any("RuntimeError: node failed" in line for line in response.json()["logs"]))

    def test_test_step_uses_unified_executor_and_passes_seed_inputs(self):
        node = {
            "id": "test-python",
            "type": "python_process",
            "data": {
                "node_type": "python_process",
                "config": {
                    "code": "def run(inputs, config, ctx):\n    return {'outputs': {'result': {'value': inputs.get('value')}}}\n"
                },
            },
        }
        with patch.object(server.pipeline_executor, "execute_graph", wraps=server.pipeline_executor.execute_graph) as execute_graph:
            response = self.client.post(
                "/api/execute/test-step",
                json={"node": node, "input_data": {"value": 23}},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "success")
        self.assertEqual(response.json()["output"]["result"]["value"], 23)
        self.assertEqual(execute_graph.call_count, 1)
        self.assertEqual(execute_graph.call_args.kwargs["context"]["initial_inputs"], {"value": 23})


if __name__ == "__main__":
    unittest.main()
