# Lemon ERP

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

## Environment variables

Copy `.env.example` to `.env` for local overrides. Never commit a real `.env` or production secrets.
