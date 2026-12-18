"""
Contract renewal tasks
======================
One "Contract Renewal" task per contract and renewal date.

RULES
-----
* A task is created once the Renewal Date is 45 days away (or already past)
  on an ACTIVE contract that has no End Date.
* The task stays open while the renewal date is in the past, until either
  the contract is extended (Renewal Date changed) or an End Date is added.
* Changing the Renewal Date completes the old task ("extended"); a new task
  is created only when the new date comes within 45 days.
* Adding an End Date, or closing the contract, completes the open task.
* A completed task for a given renewal date is never recreated, so saving
  the contract again does not bring it back.

Each task title carries the renewal date and its description carries a
"[contract <id>]" marker, which is how a task is tied to its contract.
"""

import re
from datetime import date, datetime

from app import db
from app.models import Task, Tenant, TenantContract

LEAD_DAYS = 45
TITLE_PREFIX = 'Contract Renewal — '
_MARKER_RE = re.compile(r'\[contract (\d+)\]')


def _marker(contract):
    return f'[contract {contract.id}]'


def _title(contract, tenant):
    return (f'{TITLE_PREFIX}{tenant.full_name} '
            f'({contract.renewal_date.strftime("%d %b %Y")})')


def _needs_task(contract, today):
    return bool(
        contract.is_active
        and contract.renewal_date
        and not contract.end_date
        and (contract.renewal_date - today).days <= LEAD_DAYS
    )


def _close(task, reason):
    task.status = 'complete'
    task.completed_at = datetime.utcnow()
    task.description = f'{task.description or ""}\nAuto-closed: {reason}.'.strip()


def sync_renewal_tasks(user_id, commit=True):
    """Create / close Contract Renewal tasks for one landlord. Idempotent."""
    today = date.today()

    # ── 1. Close open tasks that no longer apply ─────────────────────────
    open_tasks = Task.query.filter(
        Task.user_id == user_id,
        Task.status.in_(['open', 'in_progress']),
        Task.title.like(f'{TITLE_PREFIX}%'),
    ).all()

    for task in open_tasks:
        m = _MARKER_RE.search(task.description or '')
        if not m:
            # Old-style task (before dates/markers were introduced): it is
            # recreated in the new form when the contract comes within range.
            _close(task, 'replaced by the new renewal task rules')
            continue
        contract = TenantContract.query.get(int(m.group(1)))
        tenant = Tenant.query.get(contract.tenant_id) if contract else None
        if not contract or not tenant:
            _close(task, 'contract no longer exists')
        elif contract.end_date or not contract.is_active:
            _close(task, 'contract ended or closed')
        elif not contract.renewal_date:
            _close(task, 'renewal date removed')
        elif task.title != _title(contract, tenant):
            _close(task, 'renewal date changed (contract extended)')

    # ── 2. Create tasks for contracts now within the lead time ───────────
    contracts = (TenantContract.query
                 .join(Tenant, Tenant.id == TenantContract.tenant_id)
                 .filter(Tenant.user_id == user_id,
                         TenantContract.is_active == True,
                         TenantContract.renewal_date.isnot(None),
                         TenantContract.end_date.is_(None))
                 .all())

    for contract in contracts:
        if not _needs_task(contract, today):
            continue
        tenant = Tenant.query.get(contract.tenant_id)
        title = _title(contract, tenant)
        marker = _marker(contract)

        # Any status: a completed task for this date is not recreated.
        exists = Task.query.filter(
            Task.user_id == user_id,
            Task.tenant_id == tenant.id,
            Task.title == title,
            Task.description.contains(marker),
        ).first()
        if exists:
            continue

        prop = contract.property
        room = contract.room
        where = ', '.join(x for x in [
            prop.address_line1 if prop else None,
            room.room_name if room else None] if x)
        db.session.add(Task(
            user_id=user_id,
            tenant_id=tenant.id,
            property_id=contract.property_id,
            room_id=contract.room_id,
            title=title,
            description=(
                f'Contract for {tenant.full_name} at {where} is due for '
                f'renewal on {contract.renewal_date.strftime("%d %b %Y")}. '
                f'Contact the tenant to agree an extension; if not extended, '
                f'add an End Date and start looking for a replacement. '
                f'{marker}'
            ),
            priority='high',
            status='open',
            category='admin',
            due_date=contract.renewal_date,
        ))

    if commit:
        db.session.commit()
