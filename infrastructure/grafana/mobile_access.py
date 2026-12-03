"""Provision a Grafana Viewer and expose Grafana privately through Tailscale Serve."""

import argparse
import base64
import json
import re
import secrets
import subprocess
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener


TAILSCALE = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
GRAFANA = "http://127.0.0.1:3300"
USERNAME = "sourcepoint-mobile"
PASSWORD_FILE = "mobile-viewer-password"
ORIGIN_FILE = "mobile-origin"
DASHBOARD = "/api/dashboards/uid/sourcepoint-fleet"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def api(path, *, auth=None, data=None):
    headers = {"Accept": "application/json"}
    payload = None
    if auth:
        secret = base64.b64encode(":".join(auth).encode()).decode()
        headers["Authorization"] = f"Basic {secret}"
    if data is not None:
        headers["Content-Type"] = "application/json"
        payload = json.dumps(data).encode()
    request = Request(GRAFANA + path, data=payload, headers=headers)
    with build_opener(NoRedirect()).open(request, timeout=8) as response:
        return json.load(response)


def tailscale_json(*args):
    return json.loads(subprocess.check_output([TAILSCALE, *args, "--json"], timeout=10))


def mobile_host():
    status = tailscale_json("status")
    host = status.get("Self", {}).get("DNSName", "").rstrip(".")
    if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*\.ts\.net", host):
        raise SystemExit("The Mac mini has no Tailscale DNS name.")
    if status.get("BackendState") != "Running" or host not in status.get("CertDomains", []):
        raise SystemExit("Tailscale HTTPS must be enabled for this Mac mini.")
    return host


def serving_grafana(host):
    config = tailscale_json("serve", "status")
    socket = f"{host}:443"
    if config.get("AllowFunnel", {}).get(socket):
        raise SystemExit("Port 443 is configured for public Tailscale Funnel.")
    endpoint = config.get("Web", {}).get(socket)
    if endpoint is None:
        if "443" in config.get("TCP", {}):
            raise SystemExit("Port 443 already serves another Tailscale resource.")
        return False
    handlers = endpoint.get("Handlers", {})
    target = handlers.get("/", {})
    if set(handlers) != {"/"} or set(target) != {"Proxy"} or target["Proxy"].rstrip("/") != GRAFANA:
        raise SystemExit("The Mac mini already serves a different endpoint on Tailscale HTTPS.")
    return True


def verify_anonymous_denied():
    try:
        api(DASHBOARD)
    except HTTPError as error:
        if error.code == 401:
            return
        raise
    raise SystemExit("Grafana returned dashboard data without a login. Tailscale Serve was not enabled.")


def viewer_credentials(state):
    admin = ("admin", (state / "admin-password").read_text().strip())
    password_file = state / PASSWORD_FILE
    try:
        user = api("/api/users/lookup?" + urlencode({"loginOrEmail": USERNAME}), auth=admin)
    except HTTPError as error:
        if error.code != 404:
            raise
        if not password_file.exists():
            with password_file.open("x") as file:
                file.write(secrets.token_urlsafe(24) + "\n")
        password_file.chmod(0o600)
        result = api("/api/admin/users", auth=admin, data={
            "name": "SourcePoint Mobile Viewer", "login": USERNAME,
            "email": f"{USERNAME}@sourcepoint.invalid",
            "password": password_file.read_text().strip(), "OrgId": 1,
        })
        user = api(f"/api/users/{int(result['id'])}", auth=admin)
    if user.get("isGrafanaAdmin") or user.get("isAdmin") or user.get("isDisabled"):
        raise SystemExit("The Grafana mobile account has an unexpected permission or status.")
    roles = api(f"/api/users/{int(user['id'])}/orgs", auth=admin)
    if {(item["orgId"], item["role"]) for item in roles} != {(1, "Viewer")}:
        raise SystemExit("The Grafana mobile account must have only the SourcePoint Viewer role.")
    if not password_file.is_file():
        raise SystemExit("The existing Grafana mobile account has no managed credential file.")
    viewer = (USERNAME, password_file.read_text().strip())
    if api(DASHBOARD, auth=viewer)["dashboard"]["uid"] != "sourcepoint-fleet":
        raise SystemExit("The Grafana mobile account cannot read the fleet dashboard.")
    return viewer


def enable(state, host):
    already_serving = serving_grafana(host)
    verify_anonymous_denied()
    viewer_credentials(state)
    origin = f"https://{host}"
    # Retain login protection on later releases, including after a failed Serve command.
    pending = state / f".{ORIGIN_FILE}"
    pending.write_text(origin + "\n")
    pending.replace(state / ORIGIN_FILE)
    if not already_serving:
        subprocess.run([TAILSCALE, "serve", "--bg", "--https=443", GRAFANA], check=True, timeout=30)
    if not serving_grafana(host):
        raise SystemExit("The private Tailscale HTTPS endpoint did not register.")
    print(f"Private Grafana Viewer link: {origin}/d/sourcepoint-fleet/fleet-overview")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--enable", type=Path, metavar="STATE_DIR")
    args = parser.parse_args()
    host = mobile_host()
    if args.enable is None:
        serving_grafana(host)
        print(host)
    else:
        enable(args.enable, host)


if __name__ == "__main__":
    main()
