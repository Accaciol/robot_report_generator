import io
import json
import os
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from core.webhook_notifier import (
    build_webhook_payload,
    notify_if_configured,
    should_notify,
)
from models import ExecutionStats


class TestWebhookNotifier(unittest.TestCase):
    def setUp(self):
        self.fail_stats = ExecutionStats(total=4, passed=3, failed=1, skipped=0, elapsed_s=12.5)
        self.pass_stats = ExecutionStats(total=4, passed=4, failed=0, skipped=0, elapsed_s=10.0)
        self.regression_map = {
            "Suite::Login": {
                "kind": "regression",
                "label": "Regressão nova",
                "consecutive_failures": 1,
                "total_failures": 1,
                "previous_status": "PASS",
                "test_name": "Login",
                "suite_name": "Suite",
            }
        }
        self.recurrent_map = {
            "Suite::Checkout": {
                "kind": "recurrent",
                "label": "Falha recorrente (3x seguidas)",
                "consecutive_failures": 3,
                "total_failures": 3,
                "previous_status": "FAIL",
                "test_name": "Checkout",
                "suite_name": "Suite",
            }
        }

    def test_should_notify_respects_triggers(self):
        self.assertTrue(should_notify("always", self.pass_stats))
        self.assertFalse(should_notify("failures", self.pass_stats))
        self.assertTrue(should_notify("failures", self.fail_stats, {}, self.recurrent_map))
        self.assertFalse(should_notify("regressions", self.fail_stats, {"pass_rate_delta": 0}, self.recurrent_map))
        self.assertTrue(should_notify("regressions", self.fail_stats, {"pass_rate_delta": 0}, self.regression_map))
        self.assertTrue(should_notify("regressions", self.pass_stats, {"pass_rate_delta": -5.0}, {}))
        with self.assertRaises(ValueError):
            should_notify("unknown", self.fail_stats)

    def test_build_payloads_for_json_slack_and_teams(self):
        common = dict(
            system_id="portal",
            system_name="Portal Cliente",
            system_version="2.4.0",
            execution_id="abcdef1234567890",
            execution_date="2026-10-15T10:00:00",
            stats=self.fail_stats,
            delta_stats={"has_delta": True, "pass_rate_delta": -25.0, "pass_rate_delta_str": "-25.0%"},
            flaky_tests=[{"test_name": "Flaky"}],
            failure_classifications=self.regression_map,
            report_url="https://reports.corp.local/public?system=portal",
        )

        json_payload = build_webhook_payload("json", **common)
        self.assertEqual(json_payload["event"], "execution_imported")
        self.assertEqual(json_payload["status"], "FALHA")
        self.assertEqual(json_payload["failures"]["counts"]["regression"], 1)
        self.assertEqual(json_payload["flaky_count"], 1)
        self.assertEqual(json_payload["report_url"], "https://reports.corp.local/public?system=portal")

        slack_payload = build_webhook_payload("slack", **common)
        self.assertIn("Portal Cliente", slack_payload["text"])
        self.assertTrue(slack_payload["blocks"])
        self.assertIn("https://reports.corp.local/public?system=portal", json.dumps(slack_payload))

        teams_payload = build_webhook_payload("teams", **common)
        self.assertEqual(teams_payload["@type"], "MessageCard")
        self.assertEqual(teams_payload["themeColor"], "D93025")
        self.assertEqual(
            teams_payload["potentialAction"][0]["targets"][0]["uri"],
            "https://reports.corp.local/public?system=portal",
        )

    def test_notify_if_configured_skips_when_unconfigured(self):
        with patch.dict(os.environ, {}, clear=True), patch("core.webhook_notifier.urlopen") as mock_open:
            sent = notify_if_configured(
                system_id="portal",
                system_name="Portal",
                system_version="1.0",
                execution_id="abc12345",
                execution_date="2026-10-15T10:00:00",
                stats=self.fail_stats,
            )
            self.assertFalse(sent)
            mock_open.assert_not_called()

    def test_notify_if_configured_posts_with_bearer_and_validates_url(self):
        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.__enter__.return_value = mock_response
        env = {
            "ROBOT_REPORT_WEBHOOK_URL": "https://hooks.corp.local/robot",
            "ROBOT_REPORT_WEBHOOK_FORMAT": "slack",
            "ROBOT_REPORT_WEBHOOK_ON": "failures",
            "ROBOT_REPORT_WEBHOOK_TOKEN": "top-secret-token",
            "ROBOT_REPORT_PUBLIC_URL": "https://reports.corp.local",
        }
        with patch.dict(os.environ, env, clear=True), patch(
            "core.webhook_notifier.urlopen", return_value=mock_response
        ) as mock_open:
            sent = notify_if_configured(
                system_id="portal",
                system_name="Portal",
                system_version="2.0",
                execution_id="abc123456789",
                execution_date="2026-10-15T10:00:00",
                stats=self.fail_stats,
                failure_classifications=self.regression_map,
            )
            self.assertTrue(sent)
            req = mock_open.call_args.args[0]
            self.assertEqual(req.full_url, "https://hooks.corp.local/robot")
            self.assertEqual(req.headers["Authorization"], "Bearer top-secret-token")
            body = json.loads(req.data.decode("utf-8"))
            self.assertIn("blocks", body)

        bad_env = {"ROBOT_REPORT_WEBHOOK_URL": "ftp://invalid.example/hook", "ROBOT_REPORT_WEBHOOK_ON": "always"}
        with patch.dict(os.environ, bad_env, clear=True):
            with self.assertRaises(ValueError):
                notify_if_configured(
                    system_id="portal",
                    system_name="Portal",
                    system_version="2.0",
                    execution_id="abc",
                    execution_date="2026-10-15T10:00:00",
                    stats=self.fail_stats,
                )

    def test_notify_http_error_does_not_leak_token(self):
        http_err = HTTPError(
            "https://hooks.corp.local/robot", 502, "Bad Gateway", hdrs={}, fp=io.BytesIO(b"fail")
        )
        env = {
            "ROBOT_REPORT_WEBHOOK_URL": "https://hooks.corp.local/robot",
            "ROBOT_REPORT_WEBHOOK_ON": "always",
            "ROBOT_REPORT_WEBHOOK_TOKEN": "super-secret-value",
        }
        with patch.dict(os.environ, env, clear=True), patch(
            "core.webhook_notifier.urlopen", side_effect=http_err
        ):
            with self.assertRaises(RuntimeError) as ctx:
                notify_if_configured(
                    system_id="portal",
                    system_name="Portal",
                    system_version="2.0",
                    execution_id="abc",
                    execution_date="2026-10-15T10:00:00",
                    stats=self.fail_stats,
                )
            self.assertIn("502", str(ctx.exception))
            self.assertNotIn("super-secret-value", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
