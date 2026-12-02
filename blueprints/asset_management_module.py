"""SourcePoint SSO and reverse proxy for the isolated Asset Management service."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time

import requests
from flask import Blueprint, Response, abort, current_app, jsonify, redirect, request, url_for
from flask_login import current_user
from sqlalchemy import or_

from enums import UserRole
from extensions import db
from models.auth import User

asset_management_module_bp = Blueprint("asset_management_module", __name__)


def _base64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _session_token() -> str | None:
    secret = current_app.config.get("ASSET_MANAGEMENT_SSO_SECRET")
    if not secret or len(secret.encode("utf-8")) < 32:
        current_app.logger.error("ASSET_MANAGEMENT_SSO_SECRET must contain at least 32 bytes")
        return None

    issued_at = int(time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    claims = {
        "iss": "sourcepoint",
        "aud": "asset-management",
        "sub": str(current_user.id),
        "sourcepoint_user_id": int(current_user.id),
        "username": current_user.username,
        "role": current_user.role,
        "iat": issued_at,
        "exp": issued_at + 120,
    }
    signing_input = ".".join((
        _base64url(json.dumps(header, separators=(",", ":")).encode()),
        _base64url(json.dumps(claims, separators=(",", ":")).encode()),
    ))
    signature = hmac.new(secret.encode("utf-8"), signing_input.encode("ascii"), hashlib.sha256).digest()
    return f"{signing_input}.{_base64url(signature)}"


def _access_error(api: bool):
    if not current_user.is_authenticated:
        if api:
            return jsonify({"detail": "Sign in to SourcePoint to continue."}), 401
        return redirect(url_for("auth.login_register", next=request.full_path))
    if (
        not current_user.is_active
        or not current_user.is_approved
        or current_user.role != UserRole.ADMIN.value
    ):
        if api:
            return jsonify({"detail": "Asset Management is available to SourcePoint administrators only."}), 403
        return "Asset Management is available to SourcePoint administrators only.", 403
    if not current_app.config.get("ASSET_MANAGEMENT_API_URL"):
        if api:
            return jsonify({"detail": "Asset Management service is not configured."}), 503
        return "Asset Management service is not configured.", 503
    return None


def _proxy(api: bool, path: str | None = None, public: bool = False, body_override: bytes | None = None):
    if not public:
        denied = _access_error(api)
        if denied is not None:
            return denied
        if api and request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("Origin")
            if origin and origin.rstrip("/") != request.host_url.rstrip("/"):
                return jsonify({"detail": "Cross-origin asset changes are not allowed."}), 403
    elif not current_app.config.get("ASSET_MANAGEMENT_API_URL"):
        return "Asset Management service is not configured.", 503

    base_url = (current_app.config.get("ASSET_MANAGEMENT_API_URL") or "").rstrip("/")
    upstream_path = path if path is not None else ("/console" if not api else request.path.removeprefix("/asset-management-api"))
    target = f"{base_url}{upstream_path if upstream_path.startswith('/') else '/' + upstream_path}"
    if request.query_string:
        target += "?" + request.query_string.decode("latin-1")

    headers = {}
    for name in ("Accept", "Content-Type", "If-Match", "If-None-Match", "Range", "User-Agent"):
        value = request.headers.get(name)
        if value:
            headers[name] = value
    if public and request.headers.get("X-Forwarded-For"):
        headers["X-Forwarded-For"] = request.headers["X-Forwarded-For"]
    elif public and request.remote_addr:
        headers["X-Forwarded-For"] = request.remote_addr
    if api and not public:
        token = _session_token()
        if token is None:
            return jsonify({"detail": "Asset Management SSO is not configured."}), 503
        headers["Authorization"] = f"Bearer {token}"

    try:
        upstream = requests.request(
            method=request.method,
            url=target,
            headers=headers,
            data=body_override if body_override is not None else request.get_data(),
            timeout=(4, 60),
            allow_redirects=False,
        )
    except requests.RequestException:
        current_app.logger.exception("Asset Management upstream request failed")
        if api:
            return jsonify({"detail": "Asset Management service is temporarily unavailable."}), 502
        return "Asset Management service is temporarily unavailable.", 502

    response_headers = {}
    for name in ("Content-Type", "Content-Disposition", "Cache-Control", "ETag", "Last-Modified", "Location"):
        value = upstream.headers.get(name)
        if value:
            response_headers[name] = value
    return Response(upstream.content, status=upstream.status_code, headers=response_headers)


@asset_management_module_bp.route("/asset-management", methods=["GET", "HEAD"])
@asset_management_module_bp.route("/asset-management/", methods=["GET", "HEAD"])
def console():
    return _proxy(api=False)


@asset_management_module_bp.route(
    "/asset-management-api",
    defaults={"api_path": ""},
    methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
)
@asset_management_module_bp.route(
    "/asset-management-api/<path:api_path>",
    methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
)
def api_proxy(api_path: str):
    denied = _access_error(api=True)
    if denied is not None:
        return denied
    if api_path == "_sourcepoint/users" and request.method == "GET":
        query = User.query.filter(User.is_active.is_(True), User.is_approved.is_(True))
        search = request.args.get("q", "").strip()
        if search:
            pattern = f"%{search[:100]}%"
            query = query.filter(or_(User.username.ilike(pattern), User.email.ilike(pattern)))
        users = query.order_by(User.username.asc()).limit(25).all()
        return jsonify({"items": [
            {"id": user.id, "username": user.username, "email": user.email, "role": user.role}
            for user in users
        ]})

    path = f"/{api_path}" if api_path else "/"
    body_override = None
    parts = api_path.split("/")
    if request.method == "POST" and len(parts) == 5 and parts[:3] == ["api", "v1", "assets"] and parts[4] == "assign":
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"detail": "A JSON assignment request is required."}), 400
        raw_user_id = payload.get("assignee_sourcepoint_id")
        if type(raw_user_id) is not int or not 0 < raw_user_id <= 2_147_483_647:
            return jsonify({"detail": "Select a valid SourcePoint user."}), 422
        user_id = raw_user_id
        user = db.session.get(User, user_id)
        if user is None or not user.is_active or not user.is_approved:
            return jsonify({"detail": "The selected SourcePoint user is unavailable for asset assignment."}), 422
        payload["assignee_name"] = user.username
        payload["assignee_email"] = user.email
        body_override = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return _proxy(api=True, path=path, body_override=body_override)


@asset_management_module_bp.url_value_preprocessor
def validate_public_token(endpoint, values):
    token = (values or {}).get("token")
    if token is not None and not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", token):
        abort(404)


@asset_management_module_bp.get("/asset-management-share/<token>")
def public_share(token: str):
    return _proxy(api=False, path=f"/public/console/{token}", public=True)


@asset_management_module_bp.get("/asset-management-public-api/api/v1/public/assets/<token>")
def public_asset_api(token: str):
    return _proxy(api=True, path=f"/api/v1/public/assets/{token}", public=True)


@asset_management_module_bp.post("/asset-management-public-api/api/v1/public/assets/<token>/accept")
def accept_public_sale_terms(token: str):
    return _proxy(api=True, path=f"/api/v1/public/assets/{token}/accept", public=True)
