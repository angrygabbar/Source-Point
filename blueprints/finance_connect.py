"""Sign SourcePoint identities for the standalone Finance app."""

import re
import time
from urllib.parse import urlsplit

from flask import Blueprint, Response, abort, current_app, redirect, request, session, url_for
from flask_login import current_user
from itsdangerous import URLSafeTimedSerializer
from markupsafe import escape

finance_connect_bp = Blueprint("finance_connect", __name__)
PENDING_HANDOFF = "sourcepoint_finance_handoff"
CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43}\Z")


def finance_origin(value, allow_loopback=False):
    try:
        parsed = urlsplit(value.strip())
        port = parsed.port
    except ValueError:
        return ""
    loopback = allow_loopback and parsed.hostname in {"127.0.0.1", "localhost"}
    if (parsed.scheme != "https" and not (parsed.scheme == "http" and loopback)
            or not re.fullmatch(r"[A-Za-z0-9.-]+(?::[0-9]{1,5})?", parsed.netloc)
            or port == 0 or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
        return ""
    return f"{parsed.scheme}://{parsed.netloc}"


def finance_access():
    return current_user.is_authenticated and current_user.is_active and current_user.is_approved


def register_finance(app, talisman):
    origin = finance_origin(app.config["FINANCE_PUBLIC_URL"], allow_loopback=app.debug)
    secret = app.config["FINANCE_SSO_SECRET"]
    app.config["FINANCE_PUBLIC_URL"] = origin if len(secret) >= 32 else ""
    app.register_blueprint(finance_connect_bp)
    from blueprints.finance_workspace import register_workspaces
    register_workspaces(app, talisman)
    endpoint = "finance_connect.finance_connect"
    app.view_functions[endpoint] = talisman(
        content_security_policy={
            "default-src": ["'none'"],
            "script-src": ["'self'"],
            "form-action": [app.config["FINANCE_PUBLIC_URL"] or "'none'"],
            "base-uri": ["'none'"],
            "frame-ancestors": ["'none'"],
        },
        content_security_policy_nonce_in=["script-src"],
    )(app.view_functions[endpoint])


@finance_connect_bp.after_app_request
def resume_after_login(response):
    if request.endpoint == "auth.login" and response.status_code == 302:
        pending = session.get(PENDING_HANDOFF)
        if pending and current_user.is_authenticated:
            session.pop(PENDING_HANDOFF)
            if time.time() < pending["expires"]:
                response.headers["Location"] = url_for("finance_connect.finance_connect", state=pending["state"])
                response.headers["Cache-Control"] = "no-store, private"
    return response


@finance_connect_bp.get("/finance")
def finance_home():
    target = current_app.config["FINANCE_PUBLIC_URL"]
    if not target:
        abort(404)
    response = redirect(f"{target}/auth/sourcepoint")
    response.headers["Cache-Control"] = "no-store, private"
    return response


@finance_connect_bp.get("/finance-connect")
def finance_connect():
    target = current_app.config["FINANCE_PUBLIC_URL"]
    if not target:
        abort(404)
    state = request.args.get("state", "")
    if not CHALLENGE.fullmatch(state):
        abort(400)
    if not current_user.is_authenticated:
        session[PENDING_HANDOFF] = {"state": state, "expires": int(time.time()) + 300}
        response = redirect(url_for("auth.login_register"))
        response.headers["Cache-Control"] = "no-store, private"
        return response
    session.pop(PENDING_HANDOFF, None)
    if not finance_access():
        abort(403)
    token = URLSafeTimedSerializer(
        current_app.config["FINANCE_SSO_SECRET"], salt="sourcepoint-finance-browser-v1",
    ).dumps({
        "sub": str(current_user.id),
        "name": current_user.username,
        "role": current_user.role,
        "state": state,
        "iss": "sourcepoint",
        "aud": "sourcepoint-finance",
    })
    nonce = escape(request.csp_nonce)
    return Response(
        '<!doctype html><html lang="en"><meta charset="utf-8"><title>Open Finance</title>'
        f'<form id="finance-handoff" method="post" action="{escape(target)}/auth/sourcepoint">'
        f'<input type="hidden" name="assertion" value="{escape(token)}">'
        '<button type="submit">Continue to SourcePoint Finance</button></form>'
        f'<script nonce="{nonce}">document.getElementById("finance-handoff").requestSubmit()</script></html>',
        headers={"Cache-Control": "no-store, private"},
        mimetype="text/html",
    )
