"""Allow Finance to use the original web workflows and read live EMI plans."""

from flask import Blueprint, abort, current_app, jsonify, request
from flask_login import current_user
from itsdangerous import BadData, URLSafeTimedSerializer
from sqlalchemy import or_
from sqlalchemy.orm import joinedload, selectinload

from extensions import db
from models.auth import User
from models.finance import EMIPlan

finance_workspace_bp = Blueprint("finance_workspace", __name__)

PROJECT_ACTIONS = (
    "projects", "manage_projects", "create_project", "project_detail", "add_transaction",
    "edit_transaction", "delete_transaction", "update_project_status", "view_brd", "edit_brd", "share_brd",
)
EMI_ACTIONS = ("emi_manager", "import_emi_schedule", "update_emi_payment", "mark_emi_paid", "delete_emi_plan")
INVOICE_ACTIONS = (
    "manage_invoices", "view_invoice", "create_invoice", "edit_invoice", "mark_invoice_paid",
    "update_invoice_payment", "process_invoice_refund", "delete_invoice", "resend_invoice", "send_invoice_reminder",
)
FRAME_ENDPOINTS = {
    *(f"{module}.{action}" for module in ("admin", "admin_core") for action in PROJECT_ACTIONS + EMI_ACTIONS),
    *(f"{module}.{action}" for module in ("admin", "admin_commerce", "seller") for action in INVOICE_ACTIONS),
    *(f"admin_superscoins.{action}" for action in (
        "dashboard", "seller_detail", "adjust_wallet", "create_invoice", "download_invoice", "send_invoice", "mark_invoice_paid",
    )),
    *(f"admin_giftcards.{action}" for action in (
        "gift_cards_dashboard", "direct_send_dashboard", "add_gift_card", "bulk_add_gift_cards",
        "edit_gift_card", "delete_gift_card", "send_gift_card", "approve_voucher_order", "reject_voucher_order",
    )),
    "seller.superscoins_wallet", "seller.download_superscoin_invoice", "buyer.browse_vouchers",
    "buyer.request_voucher", "main.your_invoices", "main.your_invoice_detail",
}


def register_workspaces(app, talisman):
    app.register_blueprint(finance_workspace_bp)
    origin = app.config.get("FINANCE_PUBLIC_URL")
    if not origin:
        return
    policy = {**talisman.content_security_policy, "frame-ancestors": ["'self'", origin]}
    for endpoint in FRAME_ENDPOINTS & app.view_functions.keys():
        app.view_functions[endpoint] = talisman(
            frame_options=None, content_security_policy=policy,
        )(app.view_functions[endpoint])

    @app.context_processor
    def embedded_finance_workspace():
        return {"finance_embedded": bool(
            request.endpoint in FRAME_ENDPOINTS and request.headers.get("Sec-Fetch-Dest") == "iframe"
            and current_user.is_authenticated and current_user.is_active and current_user.is_approved
        )}


def as_iso(value):
    return value.isoformat() if value is not None else None


@finance_workspace_bp.get("/finance-data/emi")
def emi_plans():
    secret = current_app.config.get("FINANCE_SSO_SECRET", "")
    auth = request.authorization
    if not current_app.config.get("FINANCE_PUBLIC_URL") or not auth or auth.type != "bearer" or not auth.token:
        abort(404)
    try:
        claims = URLSafeTimedSerializer(secret, salt="sourcepoint-finance-emi-read-v1").loads(auth.token, max_age=30)
    except BadData:
        abort(403)
    if not isinstance(claims, dict) or claims.get("aud") != "sourcepoint-emi-read":
        abort(403)
    identifier = claims.get("sub")
    if type(identifier) is not int or not 0 < identifier <= 2_147_483_647:
        abort(403)
    member = db.session.get(User, identifier)
    if not member or not member.is_active or not member.is_approved:
        abort(403)

    plans = EMIPlan.query.options(
        joinedload(EMIPlan.borrower), joinedload(EMIPlan.lender), selectinload(EMIPlan.payments),
    ).order_by(EMIPlan.created_at.desc(), EMIPlan.id.desc())
    if member.role != "admin" or claims.get("staff") is not True:
        plans = plans.filter(or_(EMIPlan.borrower_id == member.id, EMIPlan.lender_id == member.id))
    if "plan" in request.args:
        key = request.args.get("plan", type=int)
        if key is None or not 0 < key <= 2_147_483_647:
            abort(404)
        plans = plans.filter(EMIPlan.id == key)
    response = jsonify({"plans": [{
        "id": plan.id, "title": plan.title, "principal": int(plan.total_principal * 100),
        "active": plan.is_active is not False, "created": as_iso(plan.created_at),
        "borrower": plan.borrower.username, "lender": plan.lender.username,
        "installments": [{
            "id": item.id, "number": item.installment_number, "due_on": as_iso(item.due_date),
            "paid_on": as_iso(item.payment_date), "status": item.status,
            "amount": int(item.amount * 100), "description": item.description or "",
        } for item in sorted(plan.payments, key=lambda p: (p.due_date, p.installment_number, p.id)) if item.due_date],
    } for plan in plans]})
    response.headers["Cache-Control"] = "private, no-store"
    return response


@finance_workspace_bp.route("/finance-data/operations/<operation>", methods=["GET", "POST"])
@finance_workspace_bp.route("/finance-data/operations/<operation>/<int:record_id>", methods=["GET", "POST"])
def operations(operation, record_id=None):
    from blueprints.finance_operations import finance_operation

    return finance_operation(operation, record_id)
