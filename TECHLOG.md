# Technical Development Log — HMO LandlordApp

Chronological record of design decisions, implementation notes, and fixes.

---

## Architecture

### Blueprint Structure
The app is organised into Flask blueprints: `auth`, `dashboard`, `properties`, `tenants`, `contracts`, `invoices`, `deposits`, `tasks`, `portal`. Each blueprint has its own `routes.py` and corresponding `templates/<blueprint>/` folder.

### Role-Based Access
Two user roles: `landlord` and `tenant`. Enforced via custom decorators (`@landlord_required`, `@tenant_required`) applied at the route level. Tenants access everything through the `/portal` prefix; landlord routes have no prefix.

### Models
All data lives in `app/models.py`. Key relationships:
- `User` → `TenantProfile` (one-to-one for tenants)
- `TenantProfile` → `TenantContract` (one-to-many)
- `TenantContract` → `Property`, `Room` (many-to-one each)
- `TenantProfile` → `Transaction` (one-to-many)
- `TenantProfile` → `Invoice` → `InvoiceItem`, `InvoicePayment`
- `TenantProfile` → `Deposit` (linked to contract)
- `TenantProfile` → `Task`

---

## Feature Implementation Notes

### Rent Roll (`app/invoices/rent_roll.py`)
`build_rent_roll(user_id, property_id=None, show_ended=False)` assembles a row dict per tenant:
- Queries `is_active=True` tenants by default
- With `show_ended=True`: queries all tenants, falls back to most recent contract if no active one
- Balance calculated from raw `Transaction` rows (debit minus credit)
- `contract_active` bool distinguishes active vs ended rows
- Ended rows get `status='ended'`, `next_rent_due=None`, sorted last (status_order=4)
- Rent roll route passes `active_rows` and `ended_rows` separately to the template

### Deposit Settlement Workflow
Route: `GET/POST /deposits/<id>/settle`

**GET**: 
- `_live_balance(tenant_id)` queries transactions to return `(rent_bal, bill_bal, total_bal)`
- `suggested_deduction = max(total_bal, 0)` — never negative
- `suggested_returned = max(deposit.amount - suggested_deduction, 0)`
- `default_reason` built from `contract.closure_type`:
  - surrender: `'Early surrender accepted — vacated DD Mon YYYY. Rent balance: £X. Bills balance: £Y.'`
  - notice: `'Notice period ended DD Mon YYYY. Rent balance: £X. Bills balance: £Y.'`
- Status dropdown defaults: `deducting` if balance > 0, else `paid`

**POST**: saves `deduction_amount`, `deduction_reason`, `amount_returned`, `returned_date`, `status` to deposit record.

**Template JS**: `calcReturned()` updates `amount_returned` live as deduction changes.

### Contract Closure Types
`TenantContract` has fields: `closure_type` (notice/surrender), `notice_end_date`, `surrender_date`.
- Surrender date captured in portal end-contract request form; appended to task description as text
- Landlord reads it from task and records on contract when processing

### Tenant Portal — Contract End Request
Route: `GET/POST /portal/end-contract/<contract_id>`

- GET: checks for existing pending "End Contract Request" task; redirects with message if found (prevents duplicate requests)
- POST: validates `request_type`; if `surrender`, validates `surrender_date` is present and in the future (server-side); appends `Requested surrender date: DD Mon YYYY.` to task description
- Template: radio `onchange` triggers `toggleSurrenderDate()` JS; shows/hides date field and toggles `required`

### Portal — Give Notice Button State
`portal.contracts()` queries for pending tasks of type "End Contract Request" linked to the tenant. Passes `has_pending_end_request` bool to template. Template renders either the button or a greyed-out "Notice Pending…" span.

### Portal — My Account (Contract Fallback)
`_latest_contract(tenant)` helper returns most recent contract regardless of `is_active`, so tenants with ended contracts still see their payment history and contract details rather than "No active contract found".

### Invoice PDF Generation
Extracted `_generate_invoice_pdf(invoice)` helper in `app/invoices/routes.py`:
1. Renders `invoices/pdf_template.html` via Jinja2
2. Runs xhtml2pdf to produce PDF bytes
3. Saves to `app/static/uploads/invoices/invoice_<number>.pdf`
4. Updates `invoice.pdf_path` and commits (best-effort — never blocks download)
5. Returns `(pdf_bytes, filename)`

Landlord `pdf` route now calls the helper, so every landlord download automatically caches a copy for tenants.

### Tenant PDF Download
Route: `GET /portal/invoices/<id>/pdf`
- Tenant-scoped (checks `invoice.tenant_id == tenant.id`)
- Serves from `pdf_path` on disk if exists
- Falls back to `_generate_invoice_pdf()` on the fly
- Falls back to flash error if generation fails (xhtml2pdf not available etc.)

### Auto-Logout (Idle Timer)
Implemented in `base.html`, wrapped in `{% if current_user.is_authenticated %}`:
- `IDLE_MINUTES = 5`, `WARN_SECONDS = 60`
- Activity events: `mousemove`, `mousedown`, `keypress`, `touchstart`, `scroll`, `click`
- Each event calls `resetIdleTimer()`: clears timeout + interval, hides warning, sets new timeout
- After idle period: `startCountdown()` shows toast, starts 1s interval decrementing `secondsLeft`
- At zero: `window.location.href = LOGOUT_URL`
- Logout URL passed safely via `{{ url_for('auth.logout') | tojson }}`

### CSS Badge System
Semantic badge classes in `main.css`:
```css
.badge-green  { background: #d4edda; color: #155724; }
.badge-red    { background: #f8d7da; color: #721c24; }
.badge-yellow { background: #fff3cd; color: #856404; }
.badge-blue   { background: #ddeeff; color: #1a5a99; }  /* Issued invoices */
.badge-grey   { background: #e9ecef; color: #495057; }
```
Applied consistently: invoices (index, view, portal), deposits (view, settle), contracts, rent roll.

### Admin — Property Access Control (`require_owner` pattern)
`get_property_or_404(property_id, require_owner=True)` helper in `app/properties/routes.py`:
- Admins call with `require_owner=False` to view any landlord's property read-only
- All write routes (edit, delete, add/edit/delete room, move tenant) use `require_owner=True`
- `view()` passes `is_mine = (prop.user_id == current_user.id)` to template
- Template: yellow read-only banner when `not is_mine`; all write actions wrapped in `{% if is_mine %}`
- `index()` sets `prop.is_mine` flag; "other landlord" badge on non-owned properties

### Portal — My Deposits Page
Route: `GET /portal/deposit` → `portal.deposit`

- Fetches most recent deposit by date for the logged-in tenant
- Deposit model has no `contract` backref, so contract looked up via `TenantContract.query.get(dep.contract_id)`
- File attachment parsed from `| file:<filename>` embedded in `deposit.notes` with regex
- Mirrors landlord deposit view: status badge, Deposit Details card, DPS Registration card
- Deduction/Return section shown only when `deposit.status in ('deducting', 'paid', 'withdrawn', 'claimed')`

Route: `GET /portal/deposit/download` → `portal.deposit_download`
- Extracts filename from `| file:<filename>` pattern in notes
- Serves from `app/static/uploads/deposits/`

### Portal Invite — Landlord Access
`invite_tenant` route in `app/admin/routes.py` changed from `@admin_required` to `@landlord_required`:
- Admins see all unlinked tenants; landlords see only their own (`filter_by(user_id=current_user.id)`)
- POST: security check ensures `tenant.user_id == current_user.id` for non-admins
- Success redirect: admins → `admin.index`, landlords → `tenants.view(tenant_id)`
- Template back/cancel buttons dynamic: `{% if is_admin %}admin.index{% else %}tenants.index{% endif %}`
- Tenant view page gains "Portal Access" section: Active badge or "Invite to Portal" button

### Nginx Upload Size Limit
Added `client_max_body_size 10M;` to `/etc/nginx/sites-available/hmo` server block.
- Fixes `413 Request Entity Too Large` on ~2MB contract scan uploads
- Config file is `hmo` (not `default`) — identified by `server_name hmolandlord.online`

### Tenant Transaction History Table
Route update in `app/tenants/routes.py` `view()`:
- Queries all `Transaction` rows for the tenant, ordered by date ascending
- Computes `total_credit` and `total_debit` using `Decimal` for accuracy
- Template: table with Date, Type, Notes, Period, Source, Credit (green), Debit (red)
- `<tfoot>` totals row + Balance row: `balance = total_debit − total_credit`, colour-coded with "owes"/"credit"/"settled" label

### Expense Picklist Admin Management
New `hmrc_group` (String 200) and `sort_order` (Integer) columns on `PicklistCharge` model.

Admin CRUD routes in `app/admin/routes.py` (all `@admin_required`):
- `GET  /admin/picklist/expenses`               → grouped list + add form
- `POST /admin/picklist/expenses/add`           → create entry (duplicate name check)
- `GET/POST /admin/picklist/expenses/<id>/edit` → edit entry
- `POST /admin/picklist/expenses/<id>/delete`   → delete entry

New templates:
- `app/templates/admin/picklist_expenses.html` — grouped table with Add form; `<datalist>` for group name autocomplete
- `app/templates/admin/picklist_expenses_edit.html` — edit form

Downstream changes:
- `expenses/routes.py`: both `add()` and `edit()` now order `charge_types` by `hmrc_group, sort_order, charge_name`
- `expenses/add.html` + `edit.html`: HMRC Category `<select>` uses `<optgroup label="{{ charge.hmrc_group }}">` grouped by `hmrc_group`
- `transactions/routes.py` `legend()`: now passes `charge_types` to template
- `transactions/legend.html`: Expense Type dropdown replaced — was 6 hardcoded values, now pulls from `PicklistCharge` grouped by `hmrc_group`; value stored is `charge.charge_name` (string) for backward compatibility with existing legend rules

Migration `f3a8b2c14e09`: adds columns then UPDATEs existing rows in place (cannot DELETE due to FK constraints from `invoice_items`) and INSERTs new names. Ungrouped fallback: sets `hmrc_group = 'Other allowable property expenses'` on any remaining NULL rows.

Production was at migration head `ebe1a960b9e4` (a merge point); two earlier iterations of the migration file had wrong `down_revision` (`c2de6083697e`, then `4fee194335c2`) — resolved by reading `flask db heads` on the server.

---

## Bugs Fixed

### "No active contract found" in portal My Account
**Problem**: Portal `account()` route queried `filter_by(is_active=True)` — tenants with ended contracts saw empty page.  
**Fix**: `_latest_contract(tenant)` helper queries by `tenant_id` ordered by `start_date desc`, returning the most recent contract regardless of active status.

### Rent Roll "No active tenants found" for ended contracts
**Problem**: `build_rent_roll()` only included `is_active=True` tenants; ended tenants were invisible even though balances remained for deposit settlement.  
**Fix**: Added `show_ended` flag; queries all tenants; ended rows included in a separate section with Settle button.

### Portal invoice page linking to non-existent route
**Problem**: `portal/invoices.html` referenced `invoices.download_pdf` (landlord route, `@landlord_required`).  
**Fix**: New `portal.download_invoice_pdf` route at `/portal/invoices/<id>/pdf`; PDF saved on landlord download so tenant can retrieve it.

### Duplicate end-contract requests
**Problem**: Tenant could submit multiple "Give Notice" requests if they navigated back to the form.  
**Fix**: GET handler checks for existing pending task; redirects with info flash if found. Button replaced by "Notice Pending…" indicator in template.

### Edit tool "file not read" error (dev session)
**Problem**: Attempted edit on `portal/contracts.html` without prior Read call.  
**Fix**: Read file first, then edit. Workflow reinforced: always Read before Edit when file content is not in context.

---

## File Index (key files)

| File | Purpose |
|---|---|
| `app/models.py` | All SQLAlchemy models |
| `app/invoices/rent_roll.py` | `build_rent_roll()` with show_ended support |
| `app/invoices/routes.py` | Invoice CRUD, PDF generation, rent roll view |
| `app/deposits/routes.py` | Deposit CRUD + `settle` workflow |
| `app/portal/routes.py` | All tenant portal routes |
| `app/static/css/main.css` | Global stylesheet inc. badge system |
| `app/templates/base.html` | Shared layout, nav, idle-logout JS |
| `app/templates/invoices/rent_roll.html` | Rent roll with ended tenants section |
| `app/templates/deposits/settle.html` | Deposit settlement form |
| `app/templates/portal/invoices.html` | Tenant invoice list + PDF download |
| `app/templates/portal/end_contract_request.html` | Give notice / surrender form |
| `app/templates/portal/contracts.html` | Contract list with pending notice state |
| `app/templates/portal/deposit.html` | Tenant deposit view + certificate download |
| `app/admin/routes.py` | Admin + picklist CRUD routes |
| `app/templates/admin/picklist_expenses.html` | Expense picklist list + add form |
| `app/templates/admin/picklist_expenses_edit.html` | Expense picklist edit form |
| `app/templates/admin/invite_tenant.html` | Portal invite (admin + landlord) |
| `app/templates/tenants/view.html` | Tenant detail + portal access section + tx table |
| `app/templates/transactions/legend.html` | Auto-match rules (expense type from DB) |
| `app/expenses/routes.py` | Expense CRUD; charge_types ordered by group |
| `app/transactions/routes.py` | Transactions + legend; legend passes charge_types |

---

## .gitignore Recommendations

```
*.db
*.sqlite3
app/static/uploads/invoices/
app/static/uploads/deposits/
__pycache__/
*.pyc
.env
venv/
instance/
```
