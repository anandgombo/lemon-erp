# Lemon ERP

**Live demo:** [lemon-erp-v2.onrender.com](https://lemon-erp-v2.onrender.com) - login `admin` / `LemonERP@2026`

> Hosted on Render's free plan — the first load after a period of inactivity can take 30–60 seconds to wake up.


An independently developed, modular ERP web application inspired by enterprise Finance, Procurement, Inventory, Sales and Manufacturing business processes. Built with Django, Django REST Framework, Bootstrap 5 and Chart.js.

> Status: work in progress. Authentication, dashboard, Chart of Accounts, General Journals, trial balance, profit & loss, balance sheet and fiscal periods are currently available in the web UI. Other domain models, services, views and routes exist, with templates still being completed.

## Quick start

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py seed_demo
.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8010
```

Open `http://127.0.0.1:8010/login/`.

Demo credentials created by `seed_demo`:

- Username: `admin`
- Password: `admin123`
- Legal entity: `LEMON`

On the hosted demo at [lemon-erp-v2.onrender.com](https://lemon-erp-v2.onrender.com) the admin account is seeded with the password `LemonERP@2026` (from the service's `DEMO_ADMIN_PASSWORD` environment variable) instead of the local default.

Additional demo role users are created with the same password: `finance.manager`, `procurement.manager`, `sales.manager`, `production.manager` and `warehouse.operator`.

The idempotent seed also loads a realistic sample dataset for `LEMON`: 8 products, 2 warehouses, 3 vendors, 3 customers, 2 purchase orders (one invoiced and one partially received with a pending vendor invoice approval), 3 sales orders (two invoiced/part-paid and one draft), a BOM and production order, inventory transfers/reservations, balanced posted journals, and an approval workflow. Re-running `seed_demo` skips the sample dataset when it already exists.

Change the demo password before using the project outside local development.

## Tests

```powershell
.\.venv\Scripts\python.exe manage.py check
.\.venv\Scripts\python.exe manage.py test erp
```

The test suite currently covers login/dashboard smoke paths plus finance journal save, posting, reversal, report screens and journal creation through the web view.

## Implemented finance workflow

1. Sign in and select a legal entity if prompted.
2. Open **Chart of Accounts** to view or create main accounts.
3. Open **General Journals** and create a balanced journal (debit total must equal credit total).
4. A saved journal starts as **Draft**.
5. Use **Submit for approval**, then **Post journal** once the journal is approved.
6. A posted journal is locked. Use **Reverse journal** to create a balanced reversal entry.

## Project layout

- `lemons_erp/` – Django project settings and root URLs
- `erp/models/` – domain models for core, finance, inventory, procurement, sales, manufacturing and workflow
- `erp/services/` – transactional business logic
- `erp/views/` – server-rendered views
- `erp/tests/` – automated tests
- `templates/` – Bootstrap-based templates
- `static/` – local CSS, JS and vendored Bootstrap/Chart.js assets

## REST API

Read-only REST endpoints are available under `/api/` and are documented with Swagger UI at `/api/docs/` (ReDoc at `/api/redoc/`, OpenAPI schema at `/api/schema/`).

- All endpoints require a signed-in session and return only records for the user's active company.
- Access is checked against the same module permissions (`inventory.view`, `procurement.view`, `sales.view`, `finance.view`, `manufacturing.view`, `reports.view`) used by the web UI.
- Collections support pagination (`page`, `page_size`), search (`search`), ordering (`ordering`) and field filters.
- `GET /api/reports/summary/` returns dashboard totals and accepts `start`, `end`, `warehouse`, `vendor` and `customer`.
- Write operations stay in the ERP service layer (posting, approvals, three-way matching, stock movements), so business rules cannot be bypassed through the API.

Collections: `products`, `vendors`, `customers`, `warehouses`, `inventory/transactions`, `inventory/reservations`, `purchase-requisitions`, `purchase-orders`, `product-receipts`, `vendor-invoices`, `sales-orders`, `customer-invoices`, `journals`, `boms`, `production-orders`.

## Environment variables

Copy `.env.example` to `.env` for local overrides. Never commit a real `.env` or production secrets.

## Deployment

The repository includes:

- `render.yaml` – Render Blueprint with a free Python web service (demo data on SQLite; set `DB_ENGINE=postgres` and the `DB_*` variables to use an external PostgreSQL database)
- `build.sh` – installs dependencies, collects static files, runs migrations and optionally seeds demo data
- `Dockerfile` – portable Gunicorn image for container hosts
- `/health/` – public liveness endpoint used by the deployment health check

Production requires:

- `DJANGO_DEBUG=0`
- a strong `DJANGO_SECRET_KEY`
- PostgreSQL variables or `DB_ENGINE=postgres`
- `SECURE_SSL_REDIRECT=1` and `COOKIE_SECURE=1`
- a strong `DEMO_ADMIN_PASSWORD` when `SEED_DEMO=1`
