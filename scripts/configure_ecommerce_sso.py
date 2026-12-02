"""Install the SourcePoint portal's browser flow and claims mapper in the existing realm."""

from __future__ import annotations

import json
import re
import subprocess
import time
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import ProxyHandler, Request, build_opener


FLOW = "sourcepoint-session-browser"
OTP = "sourcepoint-session-otp"
AUTHENTICATOR = "sourcepoint-web-session"
MAPPER = "sourcepoint-web-session-claims"
ADMIN_TEMPLATES = ("PLATFORM_ADMIN", "COMMERCE_ADMIN", "KYC_REVIEWER")


def apply(settings):
    base = settings["internal_url"].rstrip("/")
    realm = "/admin/realms/sourcepoint"
    headers = {"X-Forwarded-Proto": "https"}
    opener = build_opener(ProxyHandler({}))

    def call(path, *, method="GET", data=None, form=None):
        request_headers = dict(headers)
        body = None
        if form is not None:
            body = urlencode(form).encode()
            request_headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif data is not None:
            body = json.dumps(data).encode()
            request_headers["Content-Type"] = "application/json"
        try:
            with opener.open(Request(base + path, body, request_headers, method=method), timeout=10) as response:
                payload = response.read()
                return json.loads(payload) if payload else None
        except HTTPError as error:
            raise RuntimeError(f"Keycloak {method} {path}: HTTP {error.code}") from None

    discovery = "/realms/sourcepoint/.well-known/openid-configuration"
    for attempt in range(90):
        try:
            call(discovery)
            break
        except (RuntimeError, URLError, HTTPException, TimeoutError):
            if attempt == 89:
                raise
            time.sleep(2)

    url = "/realms/master/protocol/openid-connect/token"
    access_token = call(url, method="POST", form={
        "grant_type": "password", "client_id": "admin-cli",
        "username": settings["admin_user"], "password": settings["admin_password"],
    })["access_token"]
    headers["Authorization"] = f"Bearer {access_token}"

    def admin(path, **kwargs):
        return call(realm + path, **kwargs)

    client_id = settings["portal_client"]
    clients = admin("/clients?" + urlencode({"clientId": client_id, "exact": "true"}))
    if len(clients) != 1 or clients[0]["clientId"] != client_id:
        raise RuntimeError("Cannot resolve the SourcePoint commerce portal client")
    client_path = f"/clients/{clients[0]['id']}"
    client = admin(client_path)

    flows = {flow["alias"]: flow for flow in admin("/authentication/flows")}
    if FLOW not in flows:
        admin("/authentication/flows", method="POST", data={
            "alias": FLOW, "providerId": "basic-flow", "topLevel": True, "builtIn": False,
        })
        flows = {flow["alias"]: flow for flow in admin("/authentication/flows")}

    def flow_path(alias):
        return f"/authentication/flows/{quote(alias, safe='')}/executions"

    def ensure_execution(alias, provider, requirement):
        path = flow_path(alias)
        matches = [execution for execution in admin(path)
                   if execution.get("level") == 0 and execution.get("providerId") == provider]
        if not matches:
            admin(path + "/execution", method="POST", data={"provider": provider})
            matches = [execution for execution in admin(path)
                       if execution.get("level") == 0 and execution.get("providerId") == provider]
        if len(matches) != 1:
            raise RuntimeError(f"Unexpected {provider} execution count in {alias}")
        execution = matches[0]
        if execution["requirement"] != requirement:
            execution["requirement"] = requirement
            admin(path, method="PUT", data=execution)
        return execution

    ensure_execution(FLOW, AUTHENTICATOR, "REQUIRED")
    otp_flows = [execution for execution in admin(flow_path(FLOW))
                 if execution.get("level") == 0 and execution.get("displayName") == OTP]
    if not otp_flows:
        admin(flow_path(FLOW) + "/flow", method="POST",
              data={"alias": OTP, "type": "basic-flow", "provider": "basic-flow"})
        otp_flows = [execution for execution in admin(flow_path(FLOW))
                     if execution.get("level") == 0 and execution.get("displayName") == OTP]
    if len(otp_flows) != 1:
        raise RuntimeError("Cannot resolve the SourcePoint conditional OTP flow")
    otp_flow = otp_flows[0]
    loa = ensure_execution(OTP, "conditional-level-of-authentication", "REQUIRED")
    if not loa.get("authenticationConfig"):
        admin(f"/authentication/executions/{loa['id']}/config", method="POST", data={
            "alias": "sourcepoint-session-loa-2",
            "config": {"loa-condition-level": "2", "loa-max-age": "0"},
        })
    ensure_execution(OTP, "auth-otp-form", "REQUIRED")
    if otp_flow["requirement"] != "CONDITIONAL":
        otp_flow["requirement"] = "CONDITIONAL"
        admin(flow_path(FLOW), method="PUT", data=otp_flow)

    # The managed account never has permanent admin permissions in Keycloak.
    mapper = {
        "name": MAPPER, "protocol": "openid-connect", "protocolMapper": MAPPER,
        "config": {
            "access.token.claim": "true", "id.token.claim": "true", "userinfo.token.claim": "true",
            "admin.permissions": " ".join(settings["admin_permissions"]),
            "buyer.permissions": " ".join(settings["buyer_permissions"]),
        },
    }
    mapper_path = client_path + "/protocol-mappers/models"
    existing = next((item for item in admin(mapper_path) if item["name"] == MAPPER), None)
    if existing is None:
        admin(mapper_path, method="POST", data=mapper)
    elif existing["config"] != mapper["config"]:
        mapper["id"] = existing["id"]
        admin(f"{mapper_path}/{existing['id']}", method="PUT", data=mapper)

    overrides = client.get("authenticationFlowBindingOverrides") or {}
    if overrides.get("browser") != flows[FLOW]["id"]:
        client["authenticationFlowBindingOverrides"] = {**overrides, "browser": flows[FLOW]["id"]}
        admin(client_path, method="PUT", data=client)

    scopes_path = client_path + "/optional-client-scopes"
    for scope in admin(scopes_path):
        if scope["name"] == "offline_access":
            admin(f"{scopes_path}/{scope['id']}", method="DELETE")
    if admin("").get("registrationAllowed"):
        admin("", method="PUT", data={"registrationAllowed": False})
    print("Configured the SourcePoint session flow and commerce portal permissions.", flush=True)


def main():
    from prepare_ecommerce_server_runtime import ROOT, RUNTIME, read_env

    _, runtime = read_env(RUNTIME / ".env")
    _, sourcepoint = read_env(ROOT / ".env")
    catalog = ROOT / "modules/ecommerce-platform/services/identity-access/src/main/java/com/sourcepoint/identity/domain/RoleCatalog.java"
    source = catalog.read_text()
    def template_permissions(template):
        match = re.search(r'add\(m, "' + template + r'",[^;]+;', source)
        if match is None:
            raise SystemExit(f"Commerce permission template is missing: {template}")
        return set(re.findall(r'"([a-z]+(?:\.[a-z-]+)+)"', match.group()))

    permissions = {"seller.manage"}.union(*(template_permissions(template) for template in ADMIN_TEMPLATES))
    settings = {
        "internal_url": "http://commerce-keycloak:8180/commerce-auth",
        "admin_user": runtime["KEYCLOAK_ADMIN_USER"],
        "admin_password": runtime["KEYCLOAK_ADMIN_PASSWORD"],
        "portal_client": sourcepoint["COMMERCE_PORTAL_CLIENT_ID"],
        "admin_permissions": sorted(permissions),
        "buyer_permissions": sorted(template_permissions("CUSTOMER")),
    }
    code = Path(__file__).read_text()
    subprocess.run(
        ["docker", "exec", "-i", "sourcepoint_app", "python", "-c",
         "import json,sys; settings=json.loads(sys.stdin.readline()); exec(sys.stdin.read(), {'__name__':'keycloak_config', 'settings':settings})"],
        input=json.dumps(settings) + "\n" + code + "\napply(settings)\n", text=True, check=True,
    )


if __name__ == "__main__":
    main()
