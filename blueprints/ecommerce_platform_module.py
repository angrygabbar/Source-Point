"""SourcePoint reverse proxy for the separately deployed commerce platform."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import secrets
import time
from urllib.parse import urlsplit

import requests
from flask import Blueprint, Response, abort, current_app, jsonify, redirect, request, session, url_for
from flask_login import current_user, user_logged_in, user_logged_out

ecommerce_platform_module_bp = Blueprint("ecommerce_platform_module", __name__)

_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
_PORTALS = {
    "customer": ("ECOMMERCE_CUSTOMER_PORTAL_URL", "/commerce/customer"),
    "seller": ("ECOMMERCE_SELLER_PORTAL_URL", "/commerce/seller"),
    "ops": ("ECOMMERCE_OPS_PORTAL_URL", "/commerce/ops"),
}
_ROLE_PORTALS = {"buyer": "customer", "seller": "seller", "admin": "ops"}
_OIDC_PATH = "/commerce-auth/realms/sourcepoint/protocol/openid-connect"
_SSO_SESSION = "commerce_login"
_KEYCLOAK_COOKIES = {"AUTH_SESSION_ID", "KC_RESTART", "KC_AUTH_STATE", "KEYCLOAK_IDENTITY",
                    "KEYCLOAK_SESSION", "KEYCLOAK_LOCALE"}
_CSP = {
    "default-src": ["'self'", "https:"],
    "script-src": ["'self'", "'unsafe-inline'", "'unsafe-eval'", "https:"],
    "style-src": ["'self'", "'unsafe-inline'", "https:"],
    "img-src": ["'self'", "data:", "blob:", "https:"],
    "font-src": ["'self'", "data:", "https:"],
    "connect-src": ["'self'", "https:"],
    "frame-src": ["'self'", "https:"],
    "object-src": ["'none'"],
    "base-uri": ["'self'"],
    "form-action": ["'self'", "https:"],
    "frame-ancestors": ["'self'"],
}


def _target(base_url: str, path: str) -> str:
    target = f"{base_url.rstrip('/')}/{path.lstrip('/')}"
    if request.query_string:
        target += f"?{request.query_string.decode('latin-1')}"
    return target


def _rewrite_location(value: str, *, public_prefix: str) -> str:
    if value.startswith("http://commerce-keycloak:8180/"):
        public_base = current_app.config.get("ECOMMERCE_PUBLIC_BASE_URL") or request.host_url.rstrip("/")
        return f"{public_base.rstrip('/')}{value.removeprefix('http://commerce-keycloak:8180')}"
    if value.startswith("/"):
        if value == public_prefix or value.startswith(f"{public_prefix}/"):
            return value
        return f"{public_prefix}{value}"
    return value


def _proxy(base_url: str | None, upstream_path: str, *, public_prefix: str,
           keycloak: bool = False, assertion: str | None = None):
    if not base_url:
        return "The SourcePoint commerce platform is not configured.", 503

    headers = {}
    for name in (
        "Accept",
        "Authorization",
        "Content-Type",
        "If-Match",
        "If-Modified-Since",
        "If-None-Match",
        "Origin",
        "Range",
        "User-Agent",
        "X-CSRF-Token",
    ):
        value = request.headers.get(name)
        if value:
            headers[name] = value
    if keycloak:
        # Forward only Keycloak's cookies. Flask's session and remember-me cookies stay here.
        cookies = [part.strip() for part in request.headers.get("Cookie", "").split(";")
                   if part.split("=", 1)[0].strip() in _KEYCLOAK_COOKIES and "=" in part]
        if cookies:
            headers["Cookie"] = "; ".join(cookies)
    if assertion:
        headers["X-SourcePoint-Commerce-Assertion"] = assertion

    headers.update(
        {
            "X-Forwarded-Host": request.headers.get("X-Forwarded-Host", request.host),
            "X-Forwarded-Proto": request.headers.get("X-Forwarded-Proto", request.scheme),
        }
    )
    if not keycloak:
        headers["X-Forwarded-Prefix"] = public_prefix

    try:
        upstream = requests.request(
            method=request.method,
            url=_target(base_url, upstream_path),
            headers=headers,
            data=request.get_data(cache=True),
            timeout=(5, 120),
            allow_redirects=False,
        )
    except requests.RequestException:
        current_app.logger.exception("Commerce platform upstream request failed")
        return "The SourcePoint commerce platform is temporarily unavailable.", 502

    response = Response(upstream.content, status=upstream.status_code)
    for name in (
        "Cache-Control",
        "Content-Disposition",
        "Content-Type",
        "ETag",
        "Last-Modified",
        "Location",
        "Retry-After",
    ):
        value = upstream.headers.get(name)
        if not value:
            continue
        if name == "Location":
            value = _rewrite_location(value, public_prefix=public_prefix)
        response.headers[name] = value
    for cookie in upstream.raw.headers.getlist("Set-Cookie"):
        response.headers.add("Set-Cookie", cookie)
    return response


@ecommerce_platform_module_bp.get("/commerce")
def portal_home():
    role = _commerce_role()
    response = redirect(f"/commerce/{_ROLE_PORTALS.get(role, 'customer')}/")
    response.headers["Cache-Control"] = "no-store, private"
    return response


def _commerce_role():
    if current_user.is_authenticated and current_user.is_active and current_user.is_approved:
        if current_user.role in _ROLE_PORTALS:
            return current_user.role
    return None


def _session_binding(*, create=False):
    nonce = session.get(_SSO_SESSION)
    if nonce is None and create:
        nonce = session[_SSO_SESSION] = secrets.token_urlsafe(32)
    return nonce


def _clear_commerce_login(sender, **kwargs):
    session.pop(_SSO_SESSION, None)


@ecommerce_platform_module_bp.record_once
def _bind_login_signals(state):
    user_logged_in.connect(_clear_commerce_login, state.app)
    user_logged_out.connect(_clear_commerce_login, state.app)


def _encode(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _assertion(secret, role):
    payload = _encode(json.dumps({
        "user": str(current_user.id),
        "role": role,
        "login": _session_binding(create=True),
        "name": current_user.username,
        "email": current_user.email,
        "exp": int(time.time()) + 20,
    }, separators=(",", ":")).encode("utf-8"))
    signature = hmac.digest(secret.encode("utf-8"), payload.encode("ascii"), hashlib.sha256)
    return f"{payload}.{_encode(signature)}"


@ecommerce_platform_module_bp.get("/commerce-session")
def portal_session():
    """Let the portal discard credentials issued to a different SourcePoint session."""
    role = _commerce_role()
    return jsonify({
        "login": _session_binding(create=True) if role else None,
        "role": role,
    }), 200, {"Cache-Control": "no-store, private"}


def _matches_browser_session(authorization):
    """Filter browser tokens here. The gateway independently verifies the JWT signature."""
    role = _commerce_role()
    binding = _session_binding()
    if not role or not binding:
        return False
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or len(token) > 24576:
        return False
    try:
        _, payload, _ = token.split(".")
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return (
            claims.get("azp") == current_app.config["ECOMMERCE_PORTAL_CLIENT_ID"]
            and claims.get("sourcepoint_login") == binding
            and claims.get("sourcepoint_user") == str(current_user.id)
            and claims.get("sourcepoint_role") == role
        )
    except (ValueError, UnicodeError, binascii.Error, AttributeError):
        return False


@ecommerce_platform_module_bp.get("/config.json")
def portal_config():
    """Runtime OIDC and API addresses shared by the path-based Angular portals."""
    public_base = (current_app.config.get("ECOMMERCE_PUBLIC_BASE_URL") or request.host_url).rstrip("/")
    config = {
        "apiBaseUrl": f"{public_base}/commerce-api",
        "oidcIssuer": f"{public_base}/commerce-auth/realms/sourcepoint",
        "oidcClientId": current_app.config.get("ECOMMERCE_PORTAL_CLIENT_ID", "sourcepoint-portal"),
        "requireHttps": urlsplit(public_base).scheme == "https",
    }
    if current_app.config.get("ECOMMERCE_SSO_SECRET"):
        config["sourcePointSessionUrl"] = url_for(".portal_session")
    return jsonify(config), 200, {"Cache-Control": "no-store, private"}


@ecommerce_platform_module_bp.route("/commerce/<portal>", defaults={"path": ""}, methods=_METHODS)
@ecommerce_platform_module_bp.route("/commerce/<portal>/", defaults={"path": ""}, methods=_METHODS)
@ecommerce_platform_module_bp.route("/commerce/<portal>/<path:path>", methods=_METHODS)
def portal_proxy(portal: str, path: str):
    settings = _PORTALS.get(portal)
    if settings is None:
        abort(404)
    if current_app.config.get("ECOMMERCE_SSO_SECRET") and request.method == "GET" and (
        not path or "text/html" in request.headers.get("Accept", "")
    ):
        role = _commerce_role()
        if not current_user.is_authenticated and portal != "customer":
            return redirect(url_for("auth.login_register", next=url_for(".portal_home")))
        if role and portal != _ROLE_PORTALS[role]:
            return redirect(url_for(".portal_home"))
        if portal != "customer" and not role:
            abort(403)
    config_key, prefix = settings
    upstream_path = f"/{path}" if path else "/"
    return _proxy(current_app.config.get(config_key), upstream_path, public_prefix=prefix)


@ecommerce_platform_module_bp.route("/commerce-api", defaults={"path": ""}, methods=_METHODS)
@ecommerce_platform_module_bp.route("/commerce-api/<path:path>", methods=_METHODS)
def api_proxy(path: str):
    authorization = request.headers.get("Authorization")
    if current_app.config.get("ECOMMERCE_SSO_SECRET") and authorization and not _matches_browser_session(authorization):
        return jsonify({"status": 401, "code": "SOURCEPOINT_SESSION_REQUIRED",
                        "title": "Sign in to SourcePoint again to continue."}), 401
    upstream_path = f"/{path}" if path else "/"
    return _proxy(
        current_app.config.get("ECOMMERCE_API_URL"),
        upstream_path,
        public_prefix="/commerce-api",
    )


@ecommerce_platform_module_bp.route("/commerce-auth", defaults={"path": ""}, methods=_METHODS)
@ecommerce_platform_module_bp.route("/commerce-auth/<path:path>", methods=_METHODS)
def keycloak_proxy(path: str):
    upstream_path = request.path
    if request.path == "/commerce-auth":
        upstream_path = "/commerce-auth/"
    secret = current_app.config.get("ECOMMERCE_SSO_SECRET")
    assertion = None
    if secret and upstream_path == f"{_OIDC_PATH}/auth" and (
        request.args.get("client_id") == current_app.config["ECOMMERCE_PORTAL_CLIENT_ID"]
    ):
        if not current_user.is_authenticated:
            if request.args.get("prompt") == "none":
                return _proxy(current_app.config.get("ECOMMERCE_KEYCLOAK_URL"), upstream_path,
                              public_prefix="/commerce-auth", keycloak=True)
            response = redirect(url_for("auth.login_register", next=request.full_path))
            response.headers["Cache-Control"] = "no-store, private"
            return response
        role = _commerce_role()
        if not role:
            abort(403)
        assertion = _assertion(secret, role)
    return _proxy(
        current_app.config.get("ECOMMERCE_KEYCLOAK_URL"),
        upstream_path,
        public_prefix="/commerce-auth",
        keycloak=True,
        assertion=assertion,
    )


for _view in (portal_home, portal_proxy, api_proxy, keycloak_proxy):
    _view.talisman_view_options = {"content_security_policy": _CSP}
