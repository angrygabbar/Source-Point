"""Create persistent runtime secrets and a SourcePoint-path-aware Keycloak realm."""

from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
import subprocess
from pathlib import Path
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "commerce-runtime"
SERVICES = [
    "api-gateway", "identity-access", "user-customer", "organisation-config", "seller-management", "catalog",
    "pricing-promotion", "inventory-warehouse", "cart", "order-management", "payment-orchestration",
    "financial-ledger", "invoice-tax", "shipping-fulfilment", "returns-refunds", "reviews-ratings", "search",
    "loyalty-wallet", "notification", "customer-support", "travel-booking", "document-service",
    "reporting-analytics", "audit", "legacy-history", "legacy-migration",
]
PORTAL_CLIENTS = {"customer-portal", "seller-portal", "ops-portal"}
KEYCLOAK_IMPORT_VOLUME = "sourcepoint-commerce_keycloak_import"


def read_env(path: Path) -> tuple[list[str], dict[str, str]]:
    lines = path.read_text().splitlines() if path.exists() else []
    values: dict[str, str] = {}
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        values[key] = value.strip().strip('"').strip("'")
    return lines, values


def write_env(path: Path, current_lines: list[str], values: dict[str, str]) -> None:
    keys = set(values)
    lines = [
        line for line in current_lines
        if not any(line.strip().startswith(f"{key}=") for key in keys)
    ]
    lines.extend(f"{key}={value}" for key, value in values.items())
    path.write_text("\n".join(lines).rstrip() + "\n")
    path.chmod(0o600)


def required_public_base(sourcepoint: dict[str, str]) -> str:
    candidates = (
        sourcepoint.get("SOURCEPOINT_PUBLIC_URL"),
        sourcepoint.get("PUBLIC_BASE_URL"),
        sourcepoint.get("INSTITUTE_PUBLIC_URL"),
    )
    candidate = next((value.strip().rstrip("/") for value in candidates if value and value.strip()), None)
    if not candidate:
        raise SystemExit("Set SOURCEPOINT_PUBLIC_URL or PUBLIC_BASE_URL in the server's SourcePoint .env first.")
    parsed = urlsplit(candidate)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise SystemExit("SourcePoint public URL must be an absolute http(s) URL.")
    if parsed.path not in {"", "/", "/institute"} or parsed.query or parsed.fragment:
        raise SystemExit("SourcePoint public URL must be the site origin, without a module path.")
    if parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise SystemExit("Use HTTPS for a non-local SourcePoint public URL.")
    return f"{parsed.scheme}://{parsed.netloc}"


def stable_secret(existing: dict[str, str], key: str, factory) -> str:
    return existing.get(key) or factory()


def seed_keycloak_import(realm_path: Path) -> None:
    """Copy the realm into a Docker volume without relying on host file sharing."""
    subprocess.run(
        ["docker", "volume", "create", KEYCLOAK_IMPORT_VOLUME],
        check=True, stdout=subprocess.DEVNULL,
    )
    with realm_path.open("rb") as realm:
        subprocess.run(
            ["docker", "run", "--rm", "-i", "--network", "none",
             "--volume", f"{KEYCLOAK_IMPORT_VOLUME}:/import", "--entrypoint", "sh", "postgres:17-alpine",
             "-ec", "umask 022; cat > /import/.sourcepoint-realm.json; "
             "chmod 0444 /import/.sourcepoint-realm.json; "
             "mv /import/.sourcepoint-realm.json /import/sourcepoint-realm.json"],
            stdin=realm, check=True,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed-keycloak-import", action="store_true")
    options = parser.parse_args()
    sourcepoint_lines, sourcepoint = read_env(ROOT / ".env")
    public_base = required_public_base(sourcepoint)
    RUNTIME.mkdir(mode=0o700, exist_ok=True)
    RUNTIME.chmod(0o700)

    runtime_path = RUNTIME / ".env"
    runtime_lines, previous = read_env(runtime_path)
    values: dict[str, str] = {
        "COMMERCE_PUBLIC_BASE_URL": public_base,
        "COMMERCE_OIDC_ISSUER": f"{public_base}/commerce-auth/realms/sourcepoint",
        "COMMERCE_KEYCLOAK_PUBLIC_URL": f"{public_base}/commerce-auth",
        "POSTGRES_ADMIN_PASSWORD": stable_secret(previous, "POSTGRES_ADMIN_PASSWORD", lambda: secrets.token_urlsafe(48)),
        "KEYCLOAK_DB_PASSWORD": stable_secret(previous, "KEYCLOAK_DB_PASSWORD", lambda: secrets.token_urlsafe(48)),
        "KEYCLOAK_ADMIN_USER": stable_secret(previous, "KEYCLOAK_ADMIN_USER", lambda: "sourcepoint-admin"),
        "KEYCLOAK_ADMIN_PASSWORD": stable_secret(previous, "KEYCLOAK_ADMIN_PASSWORD", lambda: secrets.token_urlsafe(48)),
        "COMMERCE_SSO_SECRET": stable_secret(previous, "COMMERCE_SSO_SECRET", lambda: secrets.token_urlsafe(48)),
        "CUSTOMER_OTP_PEPPER": stable_secret(previous, "CUSTOMER_OTP_PEPPER", lambda: secrets.token_urlsafe(64)),
        "GIFT_CARD_SECRET": stable_secret(previous, "GIFT_CARD_SECRET", lambda: secrets.token_urlsafe(64)),
        "DOCUMENTS_LINK_SIGNING_KEY": stable_secret(
            previous, "DOCUMENTS_LINK_SIGNING_KEY", lambda: base64.b64encode(os.urandom(32)).decode("ascii")
        ),
        "PLATFORM_CRYPTO_KEYS_K1": stable_secret(
            previous, "PLATFORM_CRYPTO_KEYS_K1", lambda: base64.b64encode(os.urandom(32)).decode("ascii")
        ),
        "PAYMENTS_DEFAULT_PROVIDER": previous.get("PAYMENTS_DEFAULT_PROVIDER", "RAZORPAY"),
        "LEGACY_SOURCE_ENABLED": "false",
    }

    db_services = [service for service in SERVICES if service != "api-gateway"]
    for service in db_services:
        key = f"{service.upper().replace('-', '_')}_DB_PASSWORD"
        values[key] = stable_secret(previous, key, lambda: secrets.token_urlsafe(48))
    for service in SERVICES:
        key = f"SVC_SECRET_{service.upper().replace('-', '_')}"
        values[key] = stable_secret(previous, key, lambda: secrets.token_urlsafe(48))

    optional_integrations = (
        "RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET", "RAZORPAY_WEBHOOK_SECRET",
        "SMTP_HOST", "SMTP_PORT", "SMTP_FROM", "SMTP_USERNAME", "SMTP_PASSWORD",
        "EMAIL_API_URL", "EMAIL_API_KEY", "SMS_API_URL", "SMS_API_KEY",
        "WHATSAPP_PHONE_NUMBER_ID", "WHATSAPP_ACCESS_TOKEN",
    )
    for key in optional_integrations:
        values[key] = previous.get(key, "")

    write_env(runtime_path, runtime_lines, values)

    root_updates = {
        "COMMERCE_PUBLIC_BASE_URL": public_base,
        "COMMERCE_PORTAL_CLIENT_ID": "sourcepoint-portal",
        "COMMERCE_SSO_SECRET": values["COMMERCE_SSO_SECRET"],
    }
    write_env(ROOT / ".env", sourcepoint_lines, root_updates)

    realm_source = ROOT / "modules/ecommerce-platform/infrastructure/keycloak/sourcepoint-realm.json"
    if not realm_source.exists():
        raise SystemExit("The ecommerce submodule is not initialized; run git submodule update --init first.")
    realm = json.loads(realm_source.read_text())
    clients = realm.get("clients", [])
    portal = next((client for client in clients if client.get("clientId") == "customer-portal"), None)
    if portal is None:
        raise SystemExit("The commerce Keycloak realm is missing the customer portal client.")

    portal_urls = [
        f"{public_base}/commerce/customer/",
        f"{public_base}/commerce/seller/",
        f"{public_base}/commerce/ops/",
    ]
    portal["clientId"] = "sourcepoint-portal"
    portal["name"] = "SourcePoint commerce portals"
    portal["redirectUris"] = [f"{url}*" for url in portal_urls]
    portal["webOrigins"] = [public_base]
    portal.setdefault("attributes", {})["post.logout.redirect.uris"] = "##".join(portal_urls)

    rewritten_clients = []
    for client in clients:
        client_id = client.get("clientId", "")
        if client_id in PORTAL_CLIENTS:
            if client_id == "customer-portal":
                rewritten_clients.append(portal)
            continue
        if client_id.startswith("svc-"):
            service = client_id.removeprefix("svc-")
            secret_key = f"SVC_SECRET_{service.upper().replace('-', '_')}"
            if secret_key in values:
                client["secret"] = values[secret_key]
        rewritten_clients.append(client)
    realm["clients"] = rewritten_clients

    import_dir = RUNTIME / "keycloak/import"
    import_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
    import_dir.chmod(0o755)
    import_path = import_dir / "sourcepoint-realm.json"
    if import_path.exists():
        import_path.chmod(0o644)
    import_path.write_text(json.dumps(realm, indent=2) + "\n")
    import_path.chmod(0o600)
    if options.seed_keycloak_import:
        seed_keycloak_import(import_path)
    print("Prepared the commerce runtime secrets and SourcePoint-path Keycloak realm.")


if __name__ == "__main__":
    main()
