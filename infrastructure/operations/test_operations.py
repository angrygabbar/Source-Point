from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from catalog import APPLICATIONS
from console import Console
from github import GitHub, GitHubError
import runner


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.origin = "https://test.tailnet.ts.net:8443"
        self.github = Mock()
        # Safety regression for a deployment that still has older operator/viewer entries in its config.
        self.config = {"origin": self.origin, "enabled_targets": ["stock", "wealth", "grafana"], "users": {
            "1": {"role": "operator", "apps": ["stock"]},
            "2": {"role": "viewer"},
            "3": {"role": "platform_admin"},
        }}
        self.app = Console(self.config, self.root, github=self.github)
        self.user = self.app.store.open_session("1", "developer")
        self.viewer = self.app.store.open_session("2", "viewer")
        self.admin = self.app.store.open_session("3", "admin")

    def request(self, path, method="GET", session=None, origin=None, csrf=None, body=None, cookie=None, query=""):
        payload = json.dumps(body or {}).encode()
        env = {"PATH_INFO": path, "REQUEST_METHOD": method, "HTTP_COOKIE": cookie or (f"sp_session={session}" if session else ""),
               "HTTP_ORIGIN": self.origin if origin is None else origin, "QUERY_STRING": query,
               "HTTP_X_CSRF_TOKEN": csrf or "", "CONTENT_TYPE": "application/json",
               "CONTENT_LENGTH": str(len(payload)), "wsgi.input": BytesIO(payload)}
        output = {}
        response = self.app(env, lambda status, headers: output.update(status=status, headers=headers))
        return int(output["status"][:3]), dict(output["headers"]), b"".join(response)

    def operation(self, session, target="stock", action="stop", origin=None):
        csrf = self.app.store.session(session)["csrf"]
        return self.request("/api/operations", "POST", session, csrf=csrf, origin=origin,
                            body={"target": target, "action": action, "reason": "Scheduled maintenance"})

    def test_unauthenticated_and_cross_origin_requests_fail(self):
        self.assertEqual(self.request("/api/overview")[0], 401)
        self.assertEqual(self.operation(self.user, origin="https://other.example")[0], 403)
        self.assertEqual(self.request("/api/operations", "POST", self.user, csrf="wrong")[0], 403)
        self.github.dispatch.assert_not_called()

    def test_roles_and_duplicate_requests(self):
        self.assertEqual(self.operation(self.viewer)[0], 403)
        self.assertEqual(self.operation(self.user, "wealth")[0], 403)
        self.assertEqual(self.operation(self.user, "stock")[0], 403)
        self.assertEqual(self.request("/api/overview", session=self.viewer)[0], 403)
        self.assertEqual(self.request("/api/trends", session=self.user)[0], 403)
        self.assertNotIn(b"Server operations", self.request("/", session=self.user)[2])
        self.assertEqual(self.operation(self.user, "grafana", "restart")[0], 403)
        self.assertEqual(self.operation(self.admin, "grafana", "stop")[0], 400)
        self.assertEqual(self.operation(self.admin, "grafana", "restart")[0], 202)
        self.assertEqual(self.operation(self.admin)[0], 202)
        self.assertEqual(self.operation(self.admin)[0], 409)
        self.assertEqual(self.app.store.latest()["stock"]["login"], "admin")

    def test_oauth_state_is_bound_to_the_browser_and_single_use(self):
        state, verifier = self.app.store.oauth_begin()
        self.github.identity.return_value = ("3", "admin")
        query = f"state={state}&code=EXAMPLE"
        self.assertEqual(self.request("/auth/callback", query=query)[0], 400)
        status, headers, _ = self.request("/auth/callback", query=query, cookie=f"sp_auth={state}")
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"], "/")
        self.github.identity.assert_called_once_with("EXAMPLE", verifier)
        self.assertEqual(self.request("/auth/callback", query=query, cookie=f"sp_auth={state}")[0], 400)

    def test_github_web_login_uses_pkce_and_form_token_exchange(self):
        pem = self.root / "test.pem"
        pem.touch(mode=0o600)
        github = GitHub({"origin": self.origin, "github": {
            "private_key_file": str(pem), "client_id": "sample", "client_secret": "fixture",
        }})
        query = parse_qs(urlsplit(github.authorization("state", "verifier")).query)
        self.assertEqual(query["state"], ["state"])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertEqual(query["redirect_uri"], [self.origin + "/auth/callback"])
        with patch("github.json_request", side_effect=[
            {"access_token": "test"}, {"login": "developer", "id": 17},
        ]) as request:
            self.assertEqual(github.identity("code", "verifier"), ("17", "developer"))
        self.assertTrue(request.call_args_list[0].kwargs["form"])

    def test_uncertain_dispatch_recovers_without_submitting_twice(self):
        self.assertEqual(self.operation(self.admin)[0], 202)
        self.github.dispatch.side_effect = GitHubError(None)
        self.app.reconcile(self.app.store.latest()["stock"])
        self.assertEqual(self.app.store.latest()["stock"]["status"], "dispatching")
        self.github.track.return_value = {"id": 272, "status": "completed", "conclusion": "success"}
        self.app.reconcile(self.app.store.latest()["stock"])
        self.github.dispatch.assert_called_once()
        operation = self.app.store.latest()["stock"]
        self.assertEqual((operation["status"], operation["run_id"]), ("verified", 272))

    def test_chart_uses_only_supported_ranges(self):
        self.assertEqual(self.request("/api/trends", session=self.admin, query="period=3m")[0], 400)
        with patch.object(self.app.metrics, "trends", return_value={"series": {"docker": [[123, 95]]}}) as trends:
            status, _, body = self.request("/api/trends", session=self.admin, query="period=24h")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["series"]["docker"], [[123, 95]])
        trends.assert_called_once_with("24h")

    def test_runner_accepts_only_the_bot_and_active_admin_approval(self):
        bot = "sourcepoint-operations[bot]"
        config = {**self.config, "github": {"bot_login": bot}, "admin_github_ids": ["3"]}
        path = self.root / "config.json"
        path.touch(mode=0o600)
        path.write_text(json.dumps(config))
        _, _, response = self.operation(self.admin)
        request_id = json.loads(response)["id"]
        self.app.store.update(request_id, "queued", 272)
        runner.approve_request(self.root, "stock", "stop", request_id, bot, "1", "272")
        for actor, attempt, run_id in [("developer", "1", "272"), (bot, "2", "272"), (bot, "1", "273")]:
            with self.assertRaises(RuntimeError):
                runner.approve_request(self.root, "stock", "stop", request_id, actor, attempt, run_id)
        config["admin_github_ids"] = ["99"]
        path.write_text(json.dumps(config))
        with self.assertRaises(RuntimeError):
            runner.approve_request(self.root, "stock", "stop", request_id, bot, "1", "272")


class RunnerTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.identifier = "a" * 64

    def test_workloads_filter_out_database_and_other_apps(self):
        with patch.object(runner, "docker", return_value="\n".join([
            self.identifier + "|stockai", "b" * 64 + "|stockai-db", "c" * 64 + "|wealth-manager-api",
        ])) as docker:
            self.assertEqual(runner.workload(APPLICATIONS["stock"]), [[self.identifier]])
        self.assertIn("label=com.docker.compose.project=source-point", docker.call_args.args)

    def test_stop_creates_marker_and_start_only_clears_after_readiness(self):
        plan = runner.marker(self.root, "stock")

        def stop(*args):
            self.assertIn("stopping", plan.read_text())
            self.assertEqual(args, ("stop", "--time", "25", self.identifier))

        with patch.object(runner, "always_restart_ids", return_value=set()), patch.object(
            runner, "workload", return_value=[[self.identifier]]
        ), patch.object(
            runner, "inspect", return_value=[{"state": "exited"}]
        ), patch.object(runner, "docker", side_effect=stop):
            runner.app_action(self.root, "stock", "stop", "request")
        self.assertEqual(json.loads(plan.read_text())["state"], "stopped")

        with patch.object(runner, "workload", return_value=[[self.identifier]]), patch.object(
            runner, "docker"
        ), patch.object(runner, "until", side_effect=RuntimeError("Readiness failed")):
            with self.assertRaises(RuntimeError):
                runner.app_action(self.root, "stock", "start", "request")
        self.assertTrue(plan.exists())

        with patch.object(runner, "workload", return_value=[[self.identifier]]), patch.object(
            runner, "docker"
        ) as docker, patch.object(runner, "inspect", return_value=[{"state": "running", "health": "healthy"}]):
            runner.app_action(self.root, "stock", "start", "request")
        docker.assert_called_once_with("start", self.identifier)
        self.assertFalse(plan.exists())

    def test_existing_restart_policy_is_restored_only_after_verified_start(self):
        with patch.object(runner, "always_restart_ids", return_value={self.identifier}), patch.object(
            runner, "workload", return_value=[[self.identifier]]
        ), patch.object(runner, "inspect", return_value=[{"state": "exited"}]), patch.object(runner, "docker") as docker:
            runner.app_action(self.root, "stock", "stop", "request")
        self.assertEqual(docker.call_args_list[0].args, ("update", "--restart", "unless-stopped", self.identifier))
        with patch.object(runner, "workload", return_value=[[self.identifier]]), patch.object(
            runner, "inspect", return_value=[{"state": "running", "health": "healthy"}]
        ), patch.object(runner, "docker") as docker:
            runner.app_action(self.root, "stock", "start", "request")
        self.assertEqual(docker.call_args_list[-1].args, ("update", "--restart", "always", self.identifier))

    def test_docker_restart_does_not_interrupt_other_runner_jobs(self):
        with patch.object(runner, "run", return_value="/a/bin/Runner.Worker\n/b/bin/Runner.Worker") as command:
            with self.assertRaisesRegex(RuntimeError, "exclusive production runner"):
                runner.restart_docker(self.root, "request")
        self.assertEqual(command.call_count, 1)
        self.assertFalse(runner.marker(self.root, "docker").exists())


if __name__ == "__main__":
    unittest.main()
