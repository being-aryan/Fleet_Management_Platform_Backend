# Vehicle Rental & Fleet Management Platform

Backend-only modular monolith using FastAPI, PostgreSQL, SQLAlchemy async, and Alembic.
This repository is being implemented in the phases defined by the project specification.

## Local foundation setup

Requires Python 3.13 and Poetry 2.x. Copy `.env.example` to `.env`, then configure a
reachable PostgreSQL database. Install dependencies and start the API:

```zsh
poetry install
cp .env.example .env
poetry run alembic upgrade head
poetry run uvicorn app.main:app --reload
```

`GET /health/live` reports process liveness. `GET /health/ready` checks PostgreSQL and Redis and
returns `503` if either dependency cannot be reached. Interactive API documentation is at
`/docs` while the local environment is configured with `DEBUG=true`.

Set `PII_HASH_SECRET` before applying the latest migration and keep it stable across deployments.
The migration converts stored license and document identifiers to keyed irreversible fingerprints;
API responses mask those identifiers. Changing this key breaks duplicate detection for existing
fingerprints. Configure `TRUSTED_PROXY_NETWORKS` only with the IP ranges of reverse proxies that
you control so auth rate limits can safely resolve client IP addresses.

## Docker development environment

Docker Compose starts one API process, PostgreSQL, and Redis. Uploaded files use local storage in
the persistent `api_uploads` volume. The API uses the configured Gmail OAuth API for email; no SMTP
test server is included. APScheduler runs inside the single API process, so do not scale this
service to multiple replicas. Celery remains a later phase.

```zsh
cp .env.example .env
docker compose up --build -d
docker compose exec api alembic upgrade head
docker compose exec api python -m scripts.seed_rbac
docker compose exec api python -m scripts.seed_payment_methods
docker compose ps
```

Open `http://127.0.0.1:8000/docs` for local API documentation. PostgreSQL and Redis bind to
loopback only. Replace development passwords and local signing secrets in `.env` before sharing the
machine or its Docker network.

## Fleet asset storage

The local storage adapter writes files under `LOCAL_STORAGE_ROOT` (default `var/uploads`).
For an S3-compatible object-storage service, set `STORAGE_BACKEND=s3` and configure
`S3_ENDPOINT_URL`, `S3_BUCKET_NAME`, `S3_REGION`, `S3_ACCESS_KEY_ID`, and
`S3_SECRET_ACCESS_KEY`. The bucket must already exist and remain private.

Image uploads accept raw `image/jpeg` or `image/png` request bodies. Vehicle document uploads
accept raw `application/pdf` bodies. The API enforces `UPLOAD_MAX_BYTES`, validates file
signatures, removes JPEG EXIF and PNG metadata chunks, and serves private vehicle documents
through permission-checked endpoints. Set `Content-Type` to the file's media type when
uploading from Swagger or another HTTP client.

## Quality checks and integration tests

Run the project checks from the repository root:

```zsh
poetry run ruff check .
poetry run ruff format --check .
poetry run mypy app
poetry run pytest -q
```

The PostgreSQL concurrency test is skipped unless `TEST_DATABASE_URL` points to a dedicated
database whose name ends in `_test`. It drops and recreates application tables in that database to
verify that concurrent overlapping vehicle reservations cannot both commit. Never point this
variable at a development or production database. GitHub Actions creates a separate test database,
applies migrations to its service database, and runs the full suite against PostgreSQL and Redis.

## Booking reservations

Authentication includes `/api/v1/auth/me`, current-user session listing and selective session
revocation. Administrators with `users:manage` can block or unblock accounts through
`PATCH /api/v1/users/{user_id}/status`; each status change revokes active sessions. Login failures
are throttled by client IP and a keyed email fingerprint. Configure trusted proxy CIDRs in
`TRUSTED_PROXY_NETWORKS` when running behind a reverse proxy.

License and vehicle-document identifiers are stored as keyed, irreversible fingerprints and are
masked in API responses. Set a strong `PII_HASH_SECRET` before applying migration `20261203_13` and
keep it unchanged; that migration fingerprints existing identifiers and redacts personal fields in
existing audit entries. Back up the database before applying it because those identifiers cannot be
recovered from the fingerprints.

Booking quotes and reservations use server-calculated prices. Configure `BOOKING_TAX_RATE`,
`CHAUFFEUR_FEE_PER_HOUR`, and `BOOKING_PENDING_EXPIRATION_MINUTES` before accepting real bookings.
The default tax and chauffeur fee are zero until configured. Reservation creation requires an
`Idempotency-Key` header. Pending unpaid reservations expire through the application scheduler.
Booking reservations remain pending until payment processing is implemented and verified.
Operations staff record pickup at `POST /api/v1/bookings/{booking_id}/pickup` after the booking is
confirmed and its pre-pickup inspection is complete. Return uses
`POST /api/v1/bookings/{booking_id}/return`, requires a post-return inspection, completes the
booking, updates the fleet odometer, and releases vehicle/driver time blocks. Late-return fee
calculation and deposit settlement await their pricing and payment rules.

Payment method options are a catalog only; choosing one does not capture money or change a
booking's payment status. After applying the current migration, seed the built-in options with
`poetry run python -m scripts.seed_payment_methods`. Customers can list active options at
`GET /api/v1/payment-methods`; administrators with `payments:manage` can add, edit, enable, and
disable options.

## Maintenance scheduling

Users with `maintenance:manage` can list, schedule, update, start, cancel, and complete vehicle
maintenance through `/api/v1/maintenance`. Scheduled maintenance creates an active vehicle time
block in the same transaction; PostgreSQL's GiST exclusion constraint rejects overlaps with
bookings or other maintenance. Cancelling or completing the work releases that block.

## Vehicle inspections

Authorized operations staff and drivers assigned to a booking can create one `PRE_PICKUP` and one
`POST_RETURN` inspection per booking, list inspections for a booking, and upload sanitized JPEG or
PNG inspection photos. Photo content is served through permission-checked private storage routes.

## Reviews

Customers with `reviews:create_own` can review a completed booking once. Customers can edit or
delete their own review; users with `reviews:moderate` can hide or restore a review and remove it.
Vehicle reviews are listed publicly with pagination, average rating, and rating counts. Apply the
review migration with `poetry run alembic upgrade head` after reviewing the generated change.

## Audit logs

Changes to identity, fleet, driver, booking, maintenance, inspection, payment-method, and review
records are recorded with actor, resource, sanitized field changes, request ID, and client IP when
the change comes from an API request. Fields matching password, token, OTP, secret, signature, or
authorization are redacted. PostgreSQL rejects updates and deletes to audit rows. Users with
`audit:read` can query `/api/v1/audit-logs` with pagination and optional actor, resource, action,
and time filters.

## Invoices

GET /api/v1/bookings/{booking_id}/invoice idempotently issues a PDF-backed final invoice after a
booking is completed and its payment is marked PAID. The PDF uses the booking's stored totals,
pricing items, add-ons, customer, and branch details; the refundable security deposit appears as
a separate line outside the invoice subtotal and total. Invoice PDFs are stored through the private
object-storage adapter. Customers with invoices:read_own can access only their invoices, while
users with invoices:manage can access any invoice. Apply the invoice migration, then run
poetry run python -m scripts.seed_rbac to add the invoice permissions.

The payment gateway phase is still deferred, so the current platform has no payment flow that can
mark a booking PAID or move it through pickup and return. Invoice issuance remains gated until
that payment workflow is implemented.

## Admin dashboard

Users with `dashboard:read` can access overview, booking status and trends, fleet and category
breakdowns, most-rented vehicles, city distribution, utilization, and date-range booking-value
summaries through `/api/v1/dashboard`. Availability and utilization accept UTC-aware date-time
windows; date reports use inclusive UTC dates. Revenue reporting currently uses stored paid booking
totals minus the refundable security deposit and labels the result as paid booking value before
refunds. It does not represent captured or net revenue because gateway captures and refunds are not
stored yet. Maintenance expenses are summed from completed records and expressed in INR.

## Production operations

The Compose file is for local development, not public production. Run the API behind an HTTPS
reverse proxy or managed load balancer, keep PostgreSQL, Redis, and object storage on private
networks, and inject secrets from a managed secret store. Production settings reject development
signing secrets, debug mode, non-TLS database or Redis URLs, local file storage, incomplete S3 settings,
incomplete Gmail OAuth configuration, wildcard CORS, and non-HTTPS CORS origins. Configure private
HTTPS object storage and a dedicated database account with only required privileges.

Before each release, review the Alembic SQL and application compatibility, create and verify an
encrypted database backup, and run migrations once as a release job before starting the new API
version. Keep rollback scripts and the prior image available; prefer forward fixes for migrations
that have already been applied. Check `/health/ready` after rollout. Set container CPU and memory
limits, database connection limits, log retention, and alerts for readiness failures, scheduler job
errors, storage failures, and database saturation. Backups need an owner, retention window, recovery
target, and regular restore exercises. Do not run multiple API replicas while APScheduler is
embedded; move scheduling behind a single elected worker before scaling API replicas.

The CI workflow validates Ruff, Mypy, migrations, seeded RBAC/catalog data, tests, and the API
Docker build on pushes and pull requests. Production deployment remains a manually approved
release operation: require an environment approval, a completed pre-migration backup, reviewed
migration output, and a post-deployment readiness check before directing traffic.

## Notifications and worker processes

After applying the outbox/notification migration and installing dependencies, APScheduler starts
with the FastAPI application. It publishes outbox events every 5 seconds, retries notification
deliveries every 30 seconds, expires pending reservations every minute, and queues pickup/return
reminders every 5 minutes. Email deliveries use the configured Gmail OAuth API. Celery workers are
deferred to a future implementation phase. Run one API process while the scheduler is embedded;
multi-process deployments need a single scheduler instance to avoid duplicate job execution.
Authenticated WebSocket clients connect to `/api/v1/ws`, provide an access token through the
`Authorization` header or `bearer.<token>` subprotocol, and receive user notifications; admin
channels require their corresponding RBAC permissions. Notifications can be listed and marked read
through `/api/v1/notifications` and `/api/v1/notifications/{notification_id}/read`; use
`PATCH /api/v1/notifications/read-all` to mark all of the current user's notifications as read.
