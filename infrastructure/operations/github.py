"""GitHub App sign-in and installation-scoped workflow requests."""

from base64 import urlsafe_b64encode
import hashlib
import json
from pathlib import Path
import subprocess
from threading import Lock
from time import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import build_opener, HTTPRedirectHandler, Request

from catalog import OWNER, WORKFLOW


API = "https://api.github.com"
LOGIN = "https://github.com/login/oauth/"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


class GitHubError(RuntimeError):
    def __init__(self, status):
        super().__init__(f"GitHub returned HTTP {status}." if status else "GitHub did not respond.")
        self.status = status


def json_request(url, token=None, data=None, *, form=False):
    headers = {"Accept": "application/json", "User-Agent": "SourcePoint-Operations"}
    if token is not None:
        headers.update({"Authorization": f"Bearer {token}", "X-GitHub-Api-Version": "2026-03-10",
                        "Accept": "application/vnd.github+json"})
    payload = None
    if data is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded" if form else "application/json"
        payload = (urlencode(data) if form else json.dumps(data)).encode()
    request = Request(url, headers=headers, data=payload)
    try:
        with build_opener(NoRedirect()).open(request, timeout=10) as response:
            body = response.read(2 * 1024 * 1024)
            return json.loads(body) if body else {}
    except HTTPError as exc:
        raise GitHubError(exc.code) from None
    except (URLError, TimeoutError, ValueError):
        raise GitHubError(None) from None


def b64(raw):
    return urlsafe_b64encode(raw).decode().rstrip("=")


class GitHub:
    def __init__(self, config):
        self.settings = config["github"]
        self.callback = config["origin"] + "/auth/callback"
        key = Path(self.settings["private_key_file"]).expanduser()
        if not key.is_file() or key.stat().st_mode & 0o077:
            raise ValueError("The GitHub App private key must be a readable 0600 file.")
        self.key = key
        self.cached = ("", 0)
        self.lock = Lock()

    def authorization(self, state, verifier):
        return LOGIN + "authorize?" + urlencode({
            "client_id": self.settings["client_id"], "redirect_uri": self.callback,
            "state": state, "allow_signup": "false",
            "code_challenge": b64(hashlib.sha256(verifier.encode()).digest()),
            "code_challenge_method": "S256",
        })

    def identity(self, code, verifier):
        result = json_request(LOGIN + "access_token", data={
            "client_id": self.settings["client_id"], "client_secret": self.settings["client_secret"],
            "code": code, "redirect_uri": self.callback, "code_verifier": verifier,
        }, form=True)
        if not result.get("access_token"):
            raise GitHubError(401)
        user = json_request(API + "/user", result["access_token"])
        return str(user["id"]), user["login"]

    def token(self):
        with self.lock:
            token, expires = self.cached
            now = int(time())
            if now < expires:
                return token
            claim = b64(json.dumps({"iat": now - 45, "exp": now + 500, "iss": self.settings["client_id"]}).encode())
            header = b64(b'{"alg":"RS256","typ":"JWT"}')
            jwt_body = f"{header}.{claim}"
            signature = subprocess.run(["/usr/bin/openssl", "dgst", "-sha256", "-sign", str(self.key)],
                                       input=jwt_body.encode(), capture_output=True, check=True, timeout=5).stdout
            jwt = jwt_body + "." + b64(signature)
            result = json_request(
                f"{API}/app/installations/{int(self.settings['installation_id'])}/access_tokens",
                token=jwt, data={"permissions": {"actions": "write"}},
            )
            self.cached = (result["token"], now + 45 * 60)
            return self.cached[0]

    def repo(self, repo, route, data=None):
        return json_request(f"{API}/repos/{OWNER}/{repo}{route}", self.token(), data)

    def dispatch(self, repo, target, action, request_id):
        return self.repo(repo, f"/actions/workflows/{WORKFLOW}/dispatches", {
            "ref": "main", "inputs": {"target": target, "action": action, "request_id": request_id},
        }).get("workflow_run_id")

    def track(self, repo, request_id, run_id):
        if run_id:
            return self.repo(repo, f"/actions/runs/{int(run_id)}")
        runs = self.repo(repo, f"/actions/workflows/{WORKFLOW}/runs?event=workflow_dispatch&branch=main&per_page=30")
        expected = f"SourcePoint operation {request_id}"
        return next((item for item in runs["workflow_runs"] if item["display_title"] == expected), None)

    def latest_deploy(self, app):
        runs = self.repo(app.repo, f"/actions/workflows/{app.deploy}/runs?branch=main&status=success&per_page=1")
        return next(iter(runs["workflow_runs"]), None)
