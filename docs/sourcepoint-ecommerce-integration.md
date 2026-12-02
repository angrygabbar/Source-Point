# SourcePoint commerce platform integration

The new commerce platform lives at `modules/ecommerce-platform` as a Git submodule of
[`SourcePoint_Ecommerce`](https://github.com/angrygabbar/SourcePoint_Ecommerce.git). The SourcePoint repository pins a
reviewed module commit, so the new module keeps its own repository and release history. The existing Flask commerce
flows, tables, routes, and data remain in place for now.

## Server deployment

The ecommerce repository’s manual production workflow uses the dedicated Mac mini runner to sync the
module source, prepare runtime secrets, and deploy the separate `sourcepoint-commerce` Compose project.
Only its public entry points join the shared `sourcepoint_modules` network. SourcePoint Flask serves the
portals and proxies their API and Keycloak under the same host:

| Public path | Service |
| --- | --- |
| `/commerce/customer/` | Customer portal |
| `/commerce/seller/` | Seller portal |
| `/commerce/ops/` | Operations portal |
| `/commerce-api/` | Commerce API gateway |
| `/commerce-auth/` | Commerce Keycloak realm |

The Compose definition is [`sourcepoint-ecommerce.server.yaml`](../sourcepoint-ecommerce.server.yaml). The module
keeps its own PostgreSQL databases and Kafka. On first access from an active, approved SourcePoint session,
Keycloak creates a commerce identity keyed by the SourcePoint user ID. Buyers go to the customer portal, sellers
go to the Seller Hub, and administrators go to the operations portal. This flow does not copy passwords or
link accounts by email. Seller business data and KYC remain part of the new platform's onboarding.

The SourcePoint proxy binds commerce API access to the signed-in account, session and current role. Commerce
admins receive the platform administration, commerce administration and seller verification permissions for
that session. Keycloak's OTP flow still applies when a privileged action requests step-up verification.

SourcePoint serves the public Angular configuration at `/config.json`. The runtime-preparation script seeds
the Keycloak realm import into a named Docker volume with `--seed-keycloak-import`. The deployment limits each
Spring Hikari pool to three connections and Keycloak's pool to eight.

The deployment workflow requires at least 11 GiB reported Docker memory before it builds or starts the commerce
stack. The Mac Mini's 12 GiB OrbStack cap currently reports about 11.7 GiB to Docker. This is a deployment floor,
not a measured capacity guarantee. The stack includes 26 Spring services plus PostgreSQL, Kafka, Keycloak, ClamAV,
and the portals, so monitor memory pressure after deployment.

Set `SOURCEPOINT_PUBLIC_URL` (or `PUBLIC_BASE_URL`) in the server's existing `.env` to the SourcePoint origin.
The workflow preserves generated credentials in the server-only `commerce-runtime/.env` and writes the
commerce origin, client ID and shared SSO secret to SourcePoint's `.env`. Keep both files and generated runtime
artifacts out of Git. After Keycloak starts, the ecommerce workflow runs
`python3 scripts/configure_ecommerce_sso.py` to install or refresh the portal browser flow.

Payment, email, SMS and WhatsApp credentials are optional. Configure the corresponding provider on the server
before enabling its integration.

## Updating the module pin

Initialize the pinned module after cloning SourcePoint:

```sh
git submodule update --init --recursive
```

To move SourcePoint to a newer module release, fetch and check out the desired commit inside the submodule, then stage
the updated pointer in the parent repository:

```sh
git -C modules/ecommerce-platform fetch origin
git -C modules/ecommerce-platform checkout <reviewed-commit>
git add modules/ecommerce-platform
```

Keep the parent pointer pinned to a reviewed commit. Use the ecommerce repository's
`Deploy SourcePoint Commerce to Mac mini` workflow to build and deploy the module.

## Local development

Follow `modules/ecommerce-platform/docs/development/LOCAL_DEVELOPMENT.md` for JDK, Maven, Node, module secrets, and
service startup. Its infrastructure Compose file uses host port 6379 for Redis, which is also used by the Flask
stack. From the SourcePoint root, use the included override to publish the development Redis on port 6381 instead:

```sh
docker compose \
  --project-name sourcepoint-commerce \
  --env-file modules/ecommerce-platform/infrastructure/compose/.env \
  -f modules/ecommerce-platform/infrastructure/compose/compose.yaml \
  -f sourcepoint-ecommerce-compose.override.yaml \
  up -d
```

The development stack is separate from the server Compose project. Never point its databases at SourcePoint's
production database.

## Legacy operation and future cutover

The legacy commerce routes and data remain available alongside the new platform. This integration does not copy
legacy data or enable the module's legacy migration service. The migration runbook requires a verified backup or
replica, a read-only source role, a reviewed SourcePoint schema mapping, and reconciliation before any cutover. Do
not enable migration against the production primary. See `modules/ecommerce-platform/docs/migration/LEGACY_MIGRATION_RUNBOOK.md`.
