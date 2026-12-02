"""Signed operations for the separate Finance application."""

from decimal import Decimal
from io import BytesIO
from types import MappingProxyType

from flask import abort, current_app, jsonify, make_response, request, send_file
from flask_login import current_user
from itsdangerous import BadData, URLSafeTimedSerializer
from sqlalchemy import case, func, or_
from sqlalchemy.orm import selectinload

from blueprints import mobile_api as mobile
from blueprints.finance_workspace import as_iso
from enums import CoinSpendingCategory
from extensions import db
from models.auth import User
from travel_invoice_service import INVOICE_TYPE_LABELS, TRAVEL_BOOKING_FIELDS

SALT = "sourcepoint-finance-operations-v1"
INVOICE_ROLES = ("admin", "seller", "buyer")


def invoice_query():
    query = mobile.Invoice.query
    if current_user.role == "seller":
        return query.filter(or_(
            mobile.Invoice.admin_id == current_user.id,
            mobile.Invoice.recipient_user_id == current_user.id,
        ))
    if current_user.role == "buyer":
        return query.filter_by(recipient_user_id=current_user.id)
    return query


def invoices():
    query = invoice_query()
    kind = request.args.get("kind")
    if kind == "travel":
        query = query.filter(mobile.Invoice.invoice_type.in_(("bus", "hotel", "flight")))
    elif kind in TRAVEL_BOOKING_FIELDS:
        query = query.filter_by(invoice_type=kind)
    else:
        query = query.filter(or_(mobile.Invoice.invoice_type == "ecommerce", mobile.Invoice.invoice_type.is_(None)))
    status = request.args.get("status")
    if status in {value.value for value in mobile.InvoiceStatus}:
        query = query.filter_by(status=status)
    search = request.args.get("q", "").strip()[:120]
    if search:
        query = query.filter(or_(*(column.icontains(search, autoescape=True) for column in (
            mobile.Invoice.invoice_number, mobile.Invoice.recipient_name, mobile.Invoice.order_id,
        ))))
    page = max(1, min(request.args.get("page", 1, type=int), 20_000))
    invoice = mobile.Invoice
    counted = invoice.status.notin_(("Cancelled", "Refunded"))
    net = case((invoice.status == "Paid", invoice.total_amount), else_=invoice.amount_paid)
    invoiced, collected, outstanding, total = query.with_entities(
        func.coalesce(func.sum(case((counted, invoice.total_amount), else_=0)), 0),
        func.coalesce(func.sum(case((counted, net), else_=0)), 0),
        func.coalesce(func.sum(case((counted, invoice.total_amount - net), else_=0)), 0),
        func.count(invoice.id),
    ).one()
    rows = query.order_by(mobile.Invoice.created_at.desc(), mobile.Invoice.id.desc()).offset((page - 1) * 50).limit(50)
    return jsonify(rows=[{
        "id": row.id, "invoice_number": row.invoice_number, "recipient_name": row.recipient_name,
        "invoice_type": row.invoice_type or "ecommerce", "total_amount": row.total_amount,
        "pending_amount": row.pending_amount, "status": row.status, "due_date": as_iso(row.due_date),
    } for row in rows], page=page, count=total,
        totals={"invoiced": invoiced, "collected": collected, "outstanding": outstanding,
                "rate": round(collected * 100 / invoiced, 1) if invoiced else 0},
        types=INVOICE_TYPE_LABELS, booking_fields=TRAVEL_BOOKING_FIELDS,
        statuses=[value.value for value in mobile.InvoiceStatus])


def invoice_products():
    products = mobile.Product.query
    if current_user.role == "seller":
        products = products.join(mobile.SellerInventory).filter(
            mobile.SellerInventory.seller_id == current_user.id, mobile.SellerInventory.stock > 0,
        )
    else:
        products = products.filter(mobile.Product.stock > 0)
    return jsonify(products=[{"name": row.name, "code": row.product_code, "price": row.price}
                             for row in products.order_by(mobile.Product.name)])


def invoice_detail(key):
    invoice = invoice_query().filter_by(id=key).first_or_404()
    owns = current_user.role == "admin" or (
        current_user.role == "seller" and invoice.admin_id == current_user.id
    )
    payload = mobile._admin_commerce_invoice_payload(invoice) if owns else mobile._recipient_invoice_payload(invoice)
    payload["amount_paid"] = invoice.net_collected_amount
    return jsonify(record=payload, owns=owns, refundable=invoice.refundable_amount,
                   booking_fields=TRAVEL_BOOKING_FIELDS.get(invoice.invoice_type, []),
                   statuses=[value.value for value in mobile.InvoiceStatus])


def invoice_pdf(key):
    from invoice_service import InvoiceGenerator

    invoice = invoice_query().filter_by(id=key).first_or_404()
    return send_file(BytesIO(InvoiceGenerator(invoice).generate_pdf()), mimetype="application/pdf",
                     as_attachment=True, download_name=f"{invoice.invoice_number}.pdf")


def invoice_paid(key):
    invoice = mobile.Invoice.query.filter_by(id=key).with_for_update().first_or_404()
    if not invoice.pending_amount:
        return jsonify(success=False, message="This invoice has no outstanding balance."), 409
    request.get_json()["amount"] = float(invoice.pending_amount)
    return mobile.admin_record_invoice_payment(key)


def guarded_invoice_action(key, handler):
    # Serialize Finance invoice mutations with the payment/refund balance check.
    invoice = mobile.Invoice.query.filter_by(id=key).with_for_update().first_or_404()
    limit = invoice.pending_amount_decimal if handler == mobile.admin_record_invoice_payment else Decimal(str(invoice.refundable_amount))
    try:
        amount = Decimal(request.get_json().get("amount", ""))
    except (ArithmeticError, TypeError, ValueError):
        amount = Decimal(0)
    if not amount.is_finite() or not 0 < amount <= limit:
        return jsonify(success=False, message="The amount exceeds the available balance. Reload the invoice."), 409
    return handler(key)


def coin_invoice_paid(key):
    mobile.SupersCoinInvoice.query.filter_by(id=key).with_for_update().first_or_404()
    return mobile.admin_mark_superscoins_invoice_paid(key)


def card_delete(key):
    mobile.GiftCard.query.filter_by(id=key).with_for_update().first_or_404()
    return mobile.admin_delete_gift_card(key)


def admin_wallets():
    from services.superscoins_service import SupersCoinsService

    if not SupersCoinsService.tables_ready():
        return jsonify(success=False, message="SupersCoins is being set up."), 503
    wallets = {row.seller_id: row.balance for row in mobile.SupersCoinWallet.query.all()}
    sellers = SupersCoinsService.seller_query().order_by(User.username).all()
    return jsonify(rows=[{"id": seller.id, "seller": seller.username, "email": seller.email,
                         "balance": wallets.get(seller.id, 0)} for seller in sellers])


def wallet_detail(key):
    from services.superscoins_service import SupersCoinsService

    if not SupersCoinsService.tables_ready():
        return jsonify(success=False, message="SupersCoins is being set up."), 503
    seller = SupersCoinsService.seller_query().filter(User.id == key).first_or_404()
    wallet = mobile.SupersCoinWallet.query.filter_by(seller_id=key).first()
    return jsonify(seller=seller.username, balance=wallet.balance if wallet else 0,
                   spending_categories=[value.value for value in CoinSpendingCategory],
                   transactions=[{
                       "type": row.transaction_type, "amount": row.amount, "balance_after": row.balance_after,
                       "note": row.note, "created_at": as_iso(row.created_at),
                   } for row in mobile.SupersCoinTransaction.query.filter_by(seller_id=key)
                       .order_by(mobile.SupersCoinTransaction.created_at.desc())],
                   invoices=[{
                       "id": row.id, "invoice_number": row.invoice_number, "status": row.status,
                       "description": row.description, "amount": row.amount, "due_date": as_iso(row.due_date),
                       "spending_category": row.spending_category, "booking_details": row.booking_details,
                   } for row in mobile.SupersCoinInvoice.query.filter_by(seller_id=key)
                       .order_by(mobile.SupersCoinInvoice.created_at.desc())])


def admin_cards():
    from blueprints.admin_giftcards import GIFT_CARD_OCCASIONS

    query = mobile.GiftCard.query
    brands = [value for (value,) in query.with_entities(mobile.GiftCard.brand).distinct().order_by(mobile.GiftCard.brand)]
    for field in ("brand", "status"):
        value = request.args.get(field, "")
        if value:
            query = query.filter_by(**{field: value})
    cards = query.order_by(mobile.GiftCard.created_at.desc())
    orders = mobile.VoucherOrder.query.options(selectinload(mobile.VoucherOrder.user),
                                                selectinload(mobile.VoucherOrder.gift_card))
    orders = list(orders.order_by(mobile.VoucherOrder.created_at.desc()))
    pending = {row.gift_card_id for row in orders if row.status == "Pending"}
    referenced = {row.gift_card_id for row in orders}
    stock = dict(mobile.GiftCard.query.with_entities(mobile.GiftCard.status, func.count(mobile.GiftCard.id))
                 .group_by(mobile.GiftCard.status))
    return jsonify(brands=brands, stock=stock, pending_count=len(pending), cards=[{
        "id": card.id, "brand": card.brand, "denomination": card.denomination,
        "number": card.masked_card_number, "expiry_date": as_iso(card.expiry_date),
        "status": card.status, "recipient_email": card.recipient_email, "notes": card.notes,
        "available": card.status == "Available" and not card.is_expired and card.id not in pending,
        "deletable": card.id not in referenced,
    } for card in cards], orders=[{
        "id": row.id, "brand": row.gift_card.brand if row.gift_card else "",
        "buyer": row.user.username if row.user else "", "status": row.status,
        "created_at": as_iso(row.created_at), "rejection_reason": row.rejection_reason,
    } for row in orders], occasions={key: value["label"] for key, value in GIFT_CARD_OCCASIONS.items()})


def gift_send(key):
    from blueprints.admin_giftcards import GIFT_CARD_OCCASIONS, _EMAIL_ADDRESS_RE, _send_gift_card_to_recipient

    data = request.get_json()
    card = mobile.GiftCard.query.filter_by(id=key).with_for_update().first_or_404()
    if card.status != "Available" or card.is_expired or mobile.VoucherOrder.query.filter_by(
        gift_card_id=key, status="Pending",
    ).first():
        return jsonify(success=False, message="This gift card is unavailable or has a pending request."), 409
    name = " ".join(str(data.get("recipient_name", "")).split())
    sender = " ".join(str(data.get("sender_name", "")).split())
    email = str(data.get("recipient_email", "")).strip()
    relationship = " ".join(str(data.get("sender_relationship", "")).split())
    message = str(data.get("custom_message", "")).strip()
    occasion = data.get("occasion", "general")
    if not (0 < len(name) <= 150 and 0 < len(sender) <= 150 and 0 < len(message) <= 1500
            and len(relationship) <= 80 and len(email) <= 150 and _EMAIL_ADDRESS_RE.fullmatch(email)
            and occasion in GIFT_CARD_OCCASIONS):
        return jsonify(success=False, message="Check the sender, recipient, occasion and personal message."), 400
    try:
        _send_gift_card_to_recipient(card, name, email, message, sender, relationship, occasion)
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Finance gift card delivery failed")
        return jsonify(success=False, message="The gift card could not be sent."), 502
    return jsonify(success=True, message="Gift card sent.")


def project_brd_pdf(key):
    from invoice_service import BrdGenerator

    project = mobile.Project.query.filter_by(id=key).first_or_404()
    if not project.brd:
        abort(404)
    return send_file(BytesIO(BrdGenerator(project).generate_pdf()), mimetype="application/pdf",
                     as_attachment=True, download_name=f"BRD-{project.id}.pdf")


def project_brd_send(key):
    import re
    from datetime import datetime
    from invoice_service import BrdGenerator

    project = mobile.Project.query.filter_by(id=key).first_or_404()
    recipient = str(request.get_json().get("recipient_email", "")).strip()
    if not project.brd or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", recipient):
        return jsonify(success=False, message="Save the document and enter a valid recipient email."), 400
    pdf = BrdGenerator(project).generate_pdf()
    task = mobile.send_email(to=recipient, subject=f"Business Requirement Document for {project.name}",
                             template="mail/brd_shared.html", project_name=project.name, now=datetime.utcnow(),
                             attachments=[{"filename": f"BRD-{project.id}.pdf",
                                           "content_type": "application/pdf", "data": pdf}],
                             return_task_id=True, require_worker=True)
    if not task:
        return jsonify(success=False, message="The document could not be queued for delivery."), 502
    mobile.log_user_action("Share BRD", f"Queued BRD for project {project.id} through Finance")
    return jsonify(success=True, message="Document queued for delivery."), 202


def emi_import():
    from datetime import date
    from services.emi_schedule_extractor import extract_emi_schedule
    from werkzeug.utils import secure_filename

    borrower_id = request.form.get("borrower_id", type=int)
    lender_id = request.form.get("lender_id", type=int)
    title = request.form.get("title", "").strip()
    file = request.files.get("schedule_file")
    reminder = request.form.get("reminder_days", 3, type=int)
    if (not borrower_id or not lender_id or borrower_id == lender_id or not title or len(title) > 150
            or not file or not file.filename or not 0 <= reminder <= 30):
        return jsonify(success=False, message="Choose different borrower and lender accounts, a title, and a schedule."), 400
    for key in (borrower_id, lender_id):
        member = db.session.get(User, key) if 0 < key <= 2_147_483_647 else None
        if not member or member.role == "admin" or not member.is_active:
            return jsonify(success=False, message="Choose valid borrower and lender accounts."), 400
    try:
        first_due = request.form.get("first_due_date", "")
        first_due = date.fromisoformat(first_due) if first_due else None
        provider, installments = extract_emi_schedule(file, secure_filename(file.filename), title, first_due)
    except ValueError as error:
        return jsonify(success=False, message=str(error)), 400
    plan = mobile.EMIPlan(title=title, borrower_id=borrower_id, lender_id=lender_id,
                          total_principal=sum(row.amount for row in installments))
    db.session.add(plan)
    db.session.flush()
    db.session.add_all(mobile.EMIPayment(
        plan_id=plan.id, installment_number=index, due_date=row.due_date, amount=row.amount,
        description=row.description[:200], reminder_days_before=reminder,
    ) for index, row in enumerate(installments, 1))
    db.session.commit()
    mobile.log_user_action("Create EMI Plan", f"Imported EMI plan {plan.id} through Finance")
    return jsonify(success=True, id=plan.id, message=f"{provider} schedule imported with {len(installments)} installments."), 201


def emi_update(key):
    row = mobile.EMIPayment.query.filter_by(id=key).with_for_update().first_or_404()
    data = request.get_json()
    if "reminder_days_before" in data:
        days = data["reminder_days_before"]
        if type(days) is not int or not 0 <= days <= 30:
            return jsonify(success=False, message="Reminder days must be between 0 and 30."), 400
        row.reminder_days_before = days
    if data.get("status", row.status) == "Pending":
        row.monthly_reminder_sent_at = None
    if data.get("status") == row.status:
        data.pop("status")
    return mobile.admin_update_emi_payment(key)


def voucher_decision(key):
    if request.get_json().get("decision") == "approve":
        order = mobile.VoucherOrder.query.filter_by(id=key).with_for_update().first_or_404()
        if order.status == "Pending":
            card = mobile.GiftCard.query.filter_by(id=order.gift_card_id).with_for_update().first()
            if card and (card.status != "Available" or card.is_expired):
                payload = request.get_json()
                payload.update(decision="reject", reason="Gift card no longer available or expired")
    return mobile.admin_voucher_order_decision(key)


def seller_wallet():
    return wallet_detail(current_user.id)


def invoice_edit(key):
    invoice = mobile.Invoice.query.filter_by(id=key).with_for_update().first_or_404()
    # Legacy paid invoices can predate the collected-amount column.
    if invoice.status == "Paid" and not invoice.amount_paid:
        invoice.amount_paid = invoice.net_collected_amount
    data = request.get_json()
    if "items" in data and invoice.status not in {"Cancelled", "Refunded"}:
        total = sum(row["quantity"] * Decimal(row["price"]) for row in data["items"])
        total += Decimal(data["tax"])
        if invoice.amount_paid:
            data["status"] = "Paid" if total <= invoice.amount_paid else "Unpaid"
    return mobile.admin_update_commerce_invoice(key)


def admin(handler, *, read=False, record=False):
    return ("GET" if read else "POST", ("admin",), record, handler)


def seller(handler, *, read=False, record=False):
    return ("GET" if read else "POST", ("seller",), record, handler)


def invoice_payment(key):
    return guarded_invoice_action(key, mobile.admin_record_invoice_payment)


def invoice_refund(key):
    return guarded_invoice_action(key, mobile.admin_refund_commerce_invoice)


OPERATIONS = MappingProxyType({
    "invoices": ("GET", INVOICE_ROLES, False, invoices),
    "invoice-products": ("GET", ("admin", "seller"), False, invoice_products),
    "invoice": ("GET", INVOICE_ROLES, True, invoice_detail),
    "invoice-pdf": ("GET", INVOICE_ROLES, True, invoice_pdf),
    "invoice-create": admin(mobile.admin_create_commerce_invoice),
    "invoice-edit": admin(invoice_edit, record=True),
    "invoice-payment": admin(invoice_payment, record=True),
    "invoice-paid": admin(invoice_paid, record=True),
    "invoice-refund": admin(invoice_refund, record=True),
    "invoice-send": admin(mobile.admin_send_commerce_invoice, record=True),
    "invoice-remind": admin(mobile.admin_remind_commerce_invoice, record=True),
    "invoice-delete": admin(mobile.admin_delete_commerce_invoice, record=True),
    "seller-invoice-create": seller(mobile.seller_create_invoice),
    "seller-invoice-paid": seller(mobile.seller_mark_invoice_paid, record=True),
    "seller-invoice-send": seller(mobile.seller_send_invoice, record=True),
    "seller-invoice-remind": seller(mobile.seller_remind_invoice, record=True),
    "seller-invoice-delete": seller(mobile.seller_delete_invoice, record=True),
    "wallets": admin(admin_wallets, read=True),
    "wallet": admin(wallet_detail, read=True, record=True),
    "seller-wallet": seller(seller_wallet, read=True),
    "wallet-adjust": admin(mobile.admin_adjust_superscoins),
    "coin-invoice-create": admin(mobile.admin_create_superscoins_invoice),
    "coin-invoice-send": admin(mobile.admin_send_superscoins_invoice, record=True),
    "coin-invoice-paid": admin(coin_invoice_paid, record=True),
    "coin-pdf": admin(mobile.admin_download_superscoins_invoice, read=True, record=True),
    "seller-coin-pdf": seller(mobile.seller_download_superscoins_invoice, read=True, record=True),
    "cards": admin(admin_cards, read=True),
    "card-create": admin(mobile.admin_create_gift_card),
    "card-bulk": admin(mobile.admin_bulk_create_gift_cards),
    "card-edit": admin(mobile.admin_update_gift_card, record=True),
    "card-delete": admin(card_delete, record=True),
    "card-send": admin(gift_send, record=True),
    "voucher-decision": admin(voucher_decision, record=True),
    "buyer-vouchers": ("GET", ("buyer",), False, mobile.buyer_vouchers),
    "buyer-voucher-request": ("POST", ("buyer",), True, mobile.buyer_request_voucher),
    "projects": admin(mobile.admin_projects_workspace, read=True),
    "project-create": admin(mobile.admin_create_project),
    "project-edit": admin(mobile.admin_update_project, record=True),
    "project-transaction-create": admin(mobile.admin_create_project_transaction, record=True),
    "project-transaction-edit": admin(mobile.admin_update_project_transaction, record=True),
    "project-transaction-delete": admin(mobile.admin_delete_project_transaction, record=True),
    "project-brd-save": admin(mobile.admin_save_project_brd, record=True),
    "project-brd-send": admin(project_brd_send, record=True),
    "project-brd-pdf": admin(project_brd_pdf, read=True, record=True),
    "emi": admin(mobile.admin_emi_workspace, read=True),
    "emi-import": admin(emi_import),
    "emi-create": admin(mobile.admin_create_emi_plan),
    "emi-update": admin(emi_update, record=True),
    "emi-notify": admin(mobile.admin_resend_emi_paid_notification, record=True),
    "emi-delete": admin(mobile.admin_delete_emi_plan, record=True),
})


def finance_operation(operation, record_id=None):
    spec = OPERATIONS.get(operation)
    if not spec or spec[2] != (record_id is not None) or (record_id is not None and not 0 < record_id <= 2_147_483_647):
        abort(404)
    method, roles, _, handler = spec
    if request.method != method:
        abort(405)
    secret = current_app.config.get("FINANCE_SSO_SECRET")
    auth = request.authorization
    if not secret or not auth or auth.type != "bearer" or not auth.token:
        abort(403)
    try:
        claims = URLSafeTimedSerializer(secret, salt=SALT).loads(auth.token, max_age=30)
    except BadData:
        abort(403)
    if not isinstance(claims, dict) or (
        claims.get("aud"), claims.get("op"), claims.get("key"), claims.get("method")
    ) != ("sourcepoint-finance-operations", operation, record_id, method):
        abort(403)
    key = claims.get("sub")
    if type(key) is not int or not 0 < key <= 2_147_483_647:
        abort(403)
    member = db.session.get(User, key)
    if not member or not member.is_active or not member.is_approved or member.role not in roles:
        abort(403)
    if method == "POST" and (
        (member.role == "admin" and claims.get("edit") is not True)
        or (operation != "emi-import" and not isinstance(request.get_json(silent=True), dict))
    ):
        abort(403)
    # Flask-Login request identity only. No cookie or browser session is issued by this bridge.
    current_app.login_manager._update_request_context_with_user(member)
    response = make_response(handler(record_id) if record_id is not None else handler())
    response.headers["Cache-Control"] = "private, no-store"
    return response
