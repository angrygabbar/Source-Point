"""Native, loopback-only web console for SourcePoint production operations."""

import argparse
import hmac
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
import json
import logging
import os
from pathlib import Path
import re
from socketserver import ThreadingMixIn
import sqlite3
from threading import Thread
from time import sleep, time
from urllib.parse import parse_qs, urlsplit
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from access import admin_ids, settings
from catalog import ACTIONS, APPLICATIONS, OWNER, PLATFORM, PLATFORM_IMPACT, VERIFY
from github import GitHub, GitHubError
from runner import ROOT
from store import Store
from telemetry import RANGES, Telemetry, deployments, native_status


STATIC = Path(__file__).parent / "static"
ASSETS = {
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/trends.js": ("trends.js", "text/javascript; charset=utf-8"),
}
COOKIE = "sp_session"
STATE_COOKIE = "sp_auth"
LOG = logging.getLogger(__name__)


def target_repo(target):
    return APPLICATIONS[target].repo if target in APPLICATIONS else "Source-Point"


def operation_view(row):
    result = {key: row[key] for key in ("id", "target", "action", "login", "reason", "created_at",
                                       "status", "finished_at", "detail")}
    result["name"] = APPLICATIONS[row["target"]].name if row["target"] in APPLICATIONS else PLATFORM[row["target"]][0]
    if row["run_id"]:
        result["url"] = f"https://github.com/{OWNER}/{target_repo(row['target'])}/actions/runs/{row['run_id']}"
    return result


class HTTPProblem(Exception):
    def __init__(self, status, message):
        self.status = status
        self.message = message


class Console:
    def __init__(self, config, root, github=None, demo=False):
        self.config = config
        self.root = root
        self.store = Store(root)
        self.github = github
        self.demo = demo
        self.metrics = Telemetry(root)
        self.deploys = {}
        self.next_deploy_check = 0

    def user(self, cookies):
        if self.demo:
            return {"user_id": "1", "login": "preview-admin", "csrf": "local-preview"}
        return self.store.session(cookies.get(COOKIE).value) if COOKIE in cookies else None

    def is_admin(self, user):
        return user is not None and user["user_id"] in admin_ids(self.config)

    def allowed(self, user):
        return set(self.config["enabled_targets"]) if self.is_admin(user) else set()

    def cookie(self, name, value, max_age):
        secure = "; Secure" if not self.demo else ""
        return ("Set-Cookie", f"{name}={value}; Path=/; SameSite=Lax; HttpOnly; Max-Age={max_age}{secure}")

    def snapshot(self, user):
        allowed = self.allowed(user)
        active = {key: operation_view(row) for key, row in self.store.latest().items()}
        snapshot = self.metrics.snapshot(active, self.deploys, allowed)
        if self.demo:
            from preview import populate
            populate(snapshot, active)
        snapshot["demo"] = self.demo
        snapshot["user"] = {"login": user["login"], "csrf": user["csrf"],
                            "role": "Administrator"}
        snapshot["history"] = [operation_view(row) for row in self.store.history()]
        snapshot["platform"] = [{
            "id": key, "name": item[0], "status": "Running" if self.demo else native_status(key),
            "impact": PLATFORM_IMPACT.get(key, ""),
            "can_operate": key in allowed, "operation": active[key] if key in active and not active[key]["finished_at"] else None,
        } for key, item in PLATFORM.items()]
        return snapshot

    def reconcile(self, row):
        identifier, target, action = row["id"], row["target"], row["action"]
        age = time() - row["created_at"]
        if self.demo:
            status = "verified" if age > 6 else "verifying" if age > 4 else "running" if age > 2 else "queued"
            self.store.update(identifier, status, final=status == "verified")
            return
        repo = target_repo(target)
        if row["status"] == "requested":
            self.store.update(identifier, "dispatching")
            try:
                run_id = self.github.dispatch(repo, target, action, identifier)
            except GitHubError as exc:
                if exc.status in (400, 401, 403, 404, 422):
                    self.store.update(identifier, "failed", detail=str(exc), final=True)
                else:
                    self.store.update(identifier, "dispatching", detail="Checking whether GitHub accepted the request.")
                return
            self.store.update(identifier, "queued", run_id)
            return
        run = self.github.track(repo, identifier, row["run_id"])
        if run is None:
            if age > 300:
                self.store.update(identifier, "failed", detail="No matching GitHub run was found. Check Actions before retrying.", final=True)
            return
        run_id = run["id"]
        status = run["status"]
        if status == "completed":
            conclusion = run["conclusion"]
            self.store.update(identifier, "verified" if conclusion == "success" else "failed", run_id,
                              detail=None if conclusion == "success" else f"GitHub Actions reported {conclusion}.", final=True)
        elif status in ("waiting", "pending"):
            self.store.update(identifier, "awaiting_approval" if status == "waiting" else "queued", run_id)
        elif status == "in_progress":
            path = self.root / "progress" / f"{target}.json"
            try:
                progress = json.loads(path.read_text())
            except (OSError, ValueError):
                progress = {}
            verifying = progress.get("request") == identifier and progress.get("state") == "verifying"
            self.store.update(identifier, "verifying" if verifying else "running", run_id)
        else:
            self.store.update(identifier, "queued", run_id)

    def background(self):
        while True:
            try:
                for row in self.store.history(active=True):
                    try:
                        # Revocation before dispatch also applies to requests already in the queue.
                        if row["status"] == "requested" and row["target"] not in self.allowed(row):
                            self.store.update(row["id"], "failed", detail="The operator no longer has access.", final=True)
                        else:
                            self.reconcile(row)
                    except Exception as exc:
                        LOG.warning("Could not track %s: %s", row["id"], type(exc).__name__)
                if self.github and time() >= self.next_deploy_check:
                    self.next_deploy_check = time() + 120
                    self.deploys = deployments(self.github)
            except sqlite3.Error:
                LOG.exception("The operations history is unavailable")
            sleep(1 if self.demo else 5)

    def body(self, env):
        if env.get("CONTENT_TYPE", "").split(";")[0] != "application/json":
            raise HTTPProblem(415, "Expected a JSON request.")
        size = int(env.get("CONTENT_LENGTH") or 0)
        if not 1 <= size <= 4096:
            raise HTTPProblem(400, "Invalid request size.")
        result = json.loads(env["wsgi.input"].read(size))
        if not isinstance(result, dict):
            raise HTTPProblem(400, "Expected a JSON object.")
        return result

    def routes(self, env):
        method, path = env["REQUEST_METHOD"], env["PATH_INFO"]
        cookies = SimpleCookie()
        cookies.load(env.get("HTTP_COOKIE", ""))
        user = self.user(cookies)
        if method == "GET" and path in ASSETS:
            filename, content_type = ASSETS[path]
            return 200, (STATIC / filename).read_bytes(), content_type, []
        if method == "GET" and path == "/healthz":
            return 200, {"status": "ok"}, None, []
        if method == "GET" and path == "/":
            filename = "index.html" if self.is_admin(user) else "signin.html"
            return 200, (STATIC / filename).read_bytes(), "text/html; charset=utf-8", []
        if method == "GET" and path == "/auth/start" and self.github:
            state, verifier = self.store.oauth_begin()
            return 302, b"", None, [("Location", self.github.authorization(state, verifier)),
                                     self.cookie(STATE_COOKIE, state, 600)]
        if method == "GET" and path == "/auth/callback" and self.github:
            args = parse_qs(env["QUERY_STRING"])
            state, code = args.get("state", [""])[0], args.get("code", [""])[0]
            if not code or len(code) > 256 or STATE_COOKIE not in cookies or not hmac.compare_digest(state, cookies[STATE_COOKIE].value):
                raise HTTPProblem(400, "Sign-in expired. Open the console and try again.")
            verifier = self.store.oauth_consume(state)
            if not verifier:
                raise HTTPProblem(400, "Sign-in expired. Open the console and try again.")
            user_id, login = self.github.identity(code, verifier)
            if user_id not in admin_ids(self.config):
                raise HTTPProblem(403, "This GitHub account has no SourcePoint console access.")
            token = self.store.open_session(user_id, login)
            return 302, b"", None, [("Location", "/"), self.cookie(COOKIE, token, 28800), self.cookie(STATE_COOKIE, "", 0)]
        if not user:
            raise HTTPProblem(401, "Sign in to open the operations console.")
        if not self.is_admin(user):
            raise HTTPProblem(403, "Only approved SourcePoint administrators can open this console.")
        if method == "GET" and path == "/api/overview":
            return 200, self.snapshot(user), None, []
        if method == "GET" and path == "/api/trends":
            period = parse_qs(env["QUERY_STRING"]).get("period", ["1h"])[0]
            if period not in RANGES:
                raise HTTPProblem(400, "Unsupported telemetry period.")
            if self.demo:
                from preview import trends
                return 200, trends(period), None, []
            return 200, self.metrics.trends(period), None, []
        if method == "POST":
            if (env.get("HTTP_ORIGIN") != self.config["origin"]
                    or not hmac.compare_digest(env.get("HTTP_X_CSRF_TOKEN", ""), user["csrf"])):
                raise HTTPProblem(403, "This request did not originate from your console session.")
            if path == "/auth/logout":
                if COOKIE in cookies:
                    self.store.sign_out(cookies[COOKIE].value)
                return 200, {"signed_out": True}, None, [self.cookie(COOKIE, "", 0)]
            if path == "/api/operations":
                body = self.body(env)
                target, action, reason = body.get("target"), body.get("action"), body.get("reason")
                if not isinstance(target, str) or target not in self.allowed(user):
                    raise HTTPProblem(403, "You do not have operation access to this service.")
                if action != VERIFY and action not in (("restart",) if target in PLATFORM else ACTIONS):
                    raise HTTPProblem(400, "This action is unavailable.")
                if not isinstance(reason, str) or not 5 <= len(reason.strip()) <= 240:
                    raise HTTPProblem(400, "Enter a reason between 5 and 240 characters.")
                try:
                    identifier = self.store.request(user, target, action, reason.strip())
                except sqlite3.IntegrityError:
                    raise HTTPProblem(409, "An operation is already active for this service.") from None
                return 202, {"id": identifier}, None, []
        raise HTTPProblem(404, "Page not found.")

    def __call__(self, env, start):
        try:
            status, data, content_type, headers = self.routes(env)
        except HTTPProblem as exc:
            status, data, content_type, headers = exc.status, {"error": exc.message}, None, []
        except (ValueError, CookieError, TypeError):
            status, data, content_type, headers = 400, {"error": "Invalid request."}, None, []
        except Exception:
            LOG.exception("Console request failed")
            status, data, content_type, headers = 503, {"error": "The console service is temporarily unavailable."}, None, []
        if not isinstance(data, bytes):
            data = json.dumps(data, allow_nan=False).encode()
        headers += [
            ("Content-Type", content_type or "application/json; charset=utf-8"), ("Content-Length", str(len(data))),
            ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
            ("Referrer-Policy", "no-referrer"), ("X-Frame-Options", "DENY"),
            ("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"),
        ]
        start(f"{status} {HTTPStatus(status).phrase}", headers)
        return [data]


class ThreadedServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


class RequestHandler(WSGIRequestHandler):
    def log_request(self, code="-", size="-"):
        LOG.info("%s %s %s", self.command, urlsplit(self.path).path, code)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=ROOT / "config.json")
    parser.add_argument("--preview", type=Path, metavar="TEMP_STATE_DIRECTORY")
    parser.add_argument("--port", type=int, default=3388)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    os.umask(0o077)
    if args.preview:
        root = args.preview
        if root.resolve() == ROOT.resolve():
            parser.error("Use a separate temporary preview directory.")
        config = {"origin": f"http://127.0.0.1:{args.port}",
                  "admin_github_ids": ["1"], "enabled_targets": [*APPLICATIONS, *PLATFORM]}
        console = Console(config, root, demo=True)
    else:
        config = settings(args.config)
        console = Console(config, ROOT, GitHub(config))
    with make_server("127.0.0.1", args.port, console, ThreadedServer, RequestHandler) as server:
        Thread(target=console.background, daemon=True).start()
        LOG.info("Listening on http://127.0.0.1:%s", args.port)
        server.serve_forever()


if __name__ == "__main__":
    main()
