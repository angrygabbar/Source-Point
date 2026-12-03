"""The production repositories, runner labels, and allowed Docker services."""

from dataclasses import dataclass

OWNER = "angrygabbar"
WORKFLOW = "console-operations.yml"
ACTIONS = ("start", "stop", "restart")
VERIFY = "verify"
DEPLOY = "deploy-production.yml"


@dataclass(frozen=True)
class Application:
    name: str
    repo: str
    runner: str
    concurrency: str
    project: str
    services: tuple
    probe: str
    deploy: str = DEPLOY
    impact: str = ""

    @property
    def slug(self):
        return f"{OWNER}/{self.repo}"


APPLICATIONS = {
    "core": Application(
        "SourcePoint Core", "Source-Point", "self-hosted", "sourcepoint-core-production",
        "source-point", (("web",), ("worker", "scheduler")), "http://127.0.0.1:5000/health",
        "deploy.yml", "Core provides the main portal and shared sign-in. Its maintenance can affect other apps.",
    ),
    "finance": Application(
        "SourcePoint Finance", "SourcePoint_Finance", "finance-deploy", "sourcepoint-finance-deployment",
        "sourcepoint-finance", (("finance",),), "https://finance.sourcepoint.in/health",
    ),
    "commerce": Application(
        "SourcePoint Ecommerce", "SourcePoint_Ecommerce", "sourcepoint-ecommerce-deploy",
        "sourcepoint-commerce-production", "sourcepoint-commerce", (
            tuple("commerce-" + service for service in (
                "audit", "cart", "catalog", "customer-support", "document-service", "financial-ledger",
                "identity-access", "inventory-warehouse", "invoice-tax", "legacy-history",
                "legacy-migration", "loyalty-wallet", "notification", "order-management",
                "organisation-config", "payment-orchestration", "pricing-promotion", "reporting-analytics",
                "returns-refunds", "reviews-ratings", "search", "seller-management", "shipping-fulfilment",
                "travel-booking", "user-customer",
            )),
            ("commerce-api-gateway",),
            ("commerce-customer-portal", "commerce-ops-portal", "commerce-seller-portal"),
        ), "",
        impact="Customer, seller, and operations portals are affected. Ecommerce identity and data services remain running.",
    ),
    "stock": Application(
        "Stock AI", "SourcePoint_StockAi", "stock-ai-deploy", "sourcepoint-stockai-production",
        "source-point", (("stockai",),), "",
    ),
    "wealth": Application(
        "Wealth Manager", "SourcePoint_WealthManager", "wealth-manager-deploy",
        "sourcepoint-wealth-manager-production", "source-point",
        (("wealth-manager-api",), ("wealth-manager-frontend",)), "",
    ),
    "coinback": Application(
        "CoinBack", "SourcePoint_CoinBack", "coinback-deploy", "sourcepoint-coinback-production",
        "source-point", (("coinback-api",), ("coinback-scanner", "coinback-frontend")), "",
    ),
    "institute": Application(
        "Institute Management", "SourcePoint_InstituteManagementSystem", "institute-management-deploy",
        "sourcepoint-institute-production", "sourcepoint-institute", (("backend",), ("worker", "frontend")), "",
    ),
    "assets": Application(
        "Asset Management", "SourcePoint_AssetManagementSystem", "sourcepoint-deploy",
        "sourcepoint-asset-management-production", "sourcepoint-asset-management",
        (("asset-api",), ("asset-worker",)), "http://127.0.0.1:5010/ready",
    ),
}

PLATFORM = {
    "grafana": ("Grafana", "com.sourcepoint.grafana", "http://127.0.0.1:3300/api/health"),
    "collector": ("Telemetry collector", "com.sourcepoint.newrelic-health", ""),
    "finance-tunnel": ("Finance gateway", "com.sourcepoint.finance-tunnel", "https://finance.sourcepoint.in/health"),
    "docker": ("OrbStack Docker engine", "", ""),
}

PLATFORM_IMPACT = {
    "docker": "All applications may briefly disconnect during the Docker engine restart.",
    "finance-tunnel": "The Finance public route will briefly disconnect.",
}

GRAFANA = (
    "https://gauravs-mac-mini.tail142919.ts.net"
    "/d/sourcepoint-command/sourcepoint-c2b7-operations-command-center"
)
NEW_RELIC = (
    "https://one.newrelic.com/dashboards/detail/"
    "ODc5NTAwMnxWSVp8REFTSEJPQVJEfGRhOjEzNjUzMDcz?account=8795002"
)
