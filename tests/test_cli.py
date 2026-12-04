import datetime
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def write_config(self, log_path=None, api_key_env="MD_CLI_KEY"):
        if log_path is None:
            log_path = os.path.join(self.tmp.name, "usage.jsonl")
        config = {
            "default_provider": "alpha",
            "providers": {
                "alpha": {
                    "base_url": "https://api.example.com/v1",
                    "api_key_env": api_key_env,
                    "balance": {"path": "/user/info"},
                }
            },
            "log_path": log_path,
        }
        path = os.path.join(self.tmp.name, "config.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(config, handle, ensure_ascii=False)
        return path

    def run_cli(self, *args, extra_env=None):
        env = dict(os.environ)
        env.pop("MODEL_DISPATCH_CONFIG", None)
        env.pop("MODEL_DISPATCH_LOG", None)
        env.pop("MD_CLI_KEY", None)
        env.pop("MD_CLI_MISSING_KEY", None)
        env["PYTHONPATH"] = ROOT
        env["PYTHONIOENCODING"] = "utf-8"
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [sys.executable, "-m", "model_dispatch", *args],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )

    def test_quota_command_reads_log(self):
        log_path = os.path.join(self.tmp.name, "usage.jsonl")
        record = {
            "time": datetime.datetime.now().isoformat(timespec="seconds"),
            "provider": "alpha",
            "ok": True,
            "prompt_tokens": 10,
            "completion_tokens": 5,
        }
        with open(log_path, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")
        config_path = self.write_config(log_path=log_path)

        result = self.run_cli(
            "--config", config_path, "quota", extra_env={"MD_CLI_KEY": "dummy"}
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("| alpha | 已设 | 1 | 0 | 10 | 5 |", result.stdout)

    def test_missing_key_is_reported_without_traceback(self):
        config_path = self.write_config(api_key_env="MD_CLI_MISSING_KEY")

        result = self.run_cli("--config", config_path, "balance")

        self.assertEqual(2, result.returncode)
        self.assertIn("MD_CLI_MISSING_KEY", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_missing_config_is_reported_without_traceback(self):
        missing = os.path.join(self.tmp.name, "does-not-exist.json")

        result = self.run_cli("--config", missing, "quota")

        self.assertEqual(2, result.returncode)
        self.assertIn("config.example.json", result.stderr)
        self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
