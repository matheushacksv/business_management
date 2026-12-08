# CLAUDE.md

Internal ERP of Grupo Enriquecedor (two companies/CNPJs): finance, sales & commissions, contracts, collection
(dunning), legal, investments, assets, tasks, proposals, paid traffic and an admin AI assistant.
**UI text is Portuguese (pt-BR); code, identifiers and comments are English.**

## Stack

- **Backend** (`app/`): Django 6 + django-ninja-extra, Python 3.13, `uv`. Postgres 17, MinIO (S3) for files,
  WeasyPrint for PDFs, `django-pghistory` for audit history, Anthropic SDK for the assistant.
- **Frontend** (`frontend/`): Nuxt 4 + Nuxt UI 4 + Tailwind 4, Bun. API client is `openapi-fetch` typed from
  the backend OpenAPI schema.
- **Infra**: `docker-compose.yml` (dev), `docker-compose.prod.yml` (Docker Swarm). Push to `main` runs CI
  (backend tests + frontend typecheck) and deploys via SSH (pg_dump before migrations).

## Commands

```sh
docker compose up -d database minio minio-init      # dev services (Postgres on :5433, MinIO on :9002)

cd app
uv sync
uv run manage.py migrate
uv run manage.py runserver
uv run manage.py test                                # all tests
uv run manage.py test api.tests.tests_sales          # one module
uv run manage.py makemigrations <app>

cd frontend
bun install
bun run dev
bun run typecheck                                    # CI runs this
bun run api:types                                    # regenerate openapi.json + app/types/api.d.ts
```

**Whenever an endpoint or DTO changes, run `bun run api:types`** and commit `frontend/openapi.json` and
`frontend/app/types/api.d.ts`, or the frontend typecheck breaks.

## Backend layout & conventions

- `app/apps/<domain>/` → `models.py`, `services.py` (writes + business rules), `selectors.py` (read queries,
  where present), importers/exporters, `management/commands/`.
- `app/api/endpoints/<domain>.py` → ninja routers, all mounted at `/api/` in `app/api/api.py`.
  `app/api/schemas/<domain>_dto.py` → request/response schemas.
- Endpoints are thin: router decorator, then `@require_permission('<module>', VIEW|CREATE|CHANGE|DELETE)`
  **below** it, then a call to a `*_service(*, user=..., ...)` function. Services take keyword-only args.
- **Permissions have two layers** (`apps/users/permissions.py`):
  1. role × module × action matrix in code (`PERMISSIONS`); new module → add to `MODULES` and the matrix;
  2. company scope (`User.companies`), enforced **inside the services** — every query on company-owned data
     must be filtered by the user's companies (admins see all).
- Errors: raise Django `ValidationError` / `PermissionDenied` / `Model.DoesNotExist` in services; `api/exceptions_handlers.py`
  maps them to readable `detail` messages (shown as toasts in the frontend). Messages shown to users are pt-BR.
- New user-editable models get `@pghistory.track(InsertEvent(), UpdateEvent(), DeleteEvent())` (feeds Auditoria).
  Token/password holders (shares) are deliberately not tracked.
- Money is `Decimal` (`max_digits=14, decimal_places=2`); never floats.
- Single-row config models expose `Model.get()` (`SalesConfig`, `PipedriveConfig`...).
- Public pages (customer contract form, statement share, NF share) use random tokens + throttling, `auth=None`.
- Webhooks live in `api/endpoints/integrations.py` (Pipedrive, Asaas, ZapSign, Api4com, Bling).

## Key domain rules

- `Transaction`: `date` is cash (due date while planned, payment date once realized); `competence` (1st of
  month) drives the DRE and follows the date only while planned — see `Transaction.apply_competence_rule`.
  `bulk_create` applies it; `bulk_update` callers must call it themselves.
- `Group.TRANSFER` (inter-company transfers, investments) hits cash but never the DRE.
- `LEGAL_SUSPENDED` transactions (defaulted installments under a lawsuit) are out of "Previsto", DRE and cash flow.
- A `Sale` is not money received: receivables are `Transaction`s with `sale` + `sale_part`.
- Commissions release only after the contract is signed and the down payment (seller/advisor) or first part
  (other kinds) is paid; paying one links the outflow and freezes `paid_amount`.

## Tests

`app/api/tests/tests_*.py` (Django `TestCase`, real Postgres). Users are created with roles and attached to
companies; API calls use `Authorization: Bearer` via `AccessToken.for_user`. Use `InMemoryStorage` override for
files. Add/adjust tests with every behavior change, covering permissions and company scope.

## Frontend conventions

- Pages in `frontend/app/pages/` mirror the modules; menu in `layouts/default.vue` filtered by `auth.can(module)`.
- API via `useApi()` (cookie JWT, auto refresh on 401, `ApiError` with readable message).
- Shared pieces in `components/app/` (`Crud`, `Page`, `ConfirmModal`, `BulkBar`, `ContactSelect`...);
  formatting helpers in `utils/format.ts`.

## Git

- Work on a branch `matheushacksv/<topic>`, open a PR to `main` (merging deploys to production).
- Commit messages: Conventional Commits with scope, English — e.g. `feat(sales): ...`, `fix(contracts): ...`.
