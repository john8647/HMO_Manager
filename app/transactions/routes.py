from flask import (Blueprint, render_template, redirect, url_for,
                   flash, request, Response)
from flask_login import login_required, current_user
from app.utils import landlord_required
from datetime import datetime
from decimal import Decimal
from app import db
from app.models import (Transaction, BankImport, BankImportRow,
                        TransactionLegend, Tenant, Property,
                        PicklistCharge, PicklistPaymentType, TenantContract)
from app.transactions.importer import parse_bank_csv, auto_match_rows
from app.transactions.matcher import auto_match_payment

transactions_bp = Blueprint('transactions', __name__)


@transactions_bp.route('/')
@login_required
@landlord_required
def index():
    if current_user.role == 'admin':
        transactions = Transaction.query.order_by(
            Transaction.transaction_date.desc()
        ).limit(200).all()
    else:
        transactions = Transaction.query.filter_by(
            user_id=current_user.id
        ).order_by(Transaction.transaction_date.desc()).limit(200).all()

    credits = sum(t.amount for t in transactions if t.credit_debit == 'cr')
    debits  = sum(t.amount for t in transactions if t.credit_debit == 'db')

    return render_template('transactions/index.html',
                           transactions=transactions,
                           credits=credits,
                           debits=debits)


@transactions_bp.route('/add', methods=['GET', 'POST'])
@login_required
@landlord_required
def add():
    if current_user.role == 'admin':
        tenants = Tenant.query.order_by(Tenant.last_name).all()
    else:
        tenants = Tenant.query.filter_by(
            user_id=current_user.id
        ).order_by(Tenant.last_name).all()

    # No-tenant income types only — charges against tenants come via invoices
    no_tenant_types = [
        ('Other Income',    'Other income not linked to a tenant'),
        ('Refund',          'Refund received from a supplier'),
        ('Sale of Asset',   'Sale of a property asset or item'),
    ]

    if request.method == 'POST':
        tenant_id  = request.form.get('tenant_id') or None
        amount_str = request.form.get('amount', '').strip()
        date_str   = request.form.get('transaction_date', '').strip()
        notes      = request.form.get('notes', '').strip()
        source     = request.form.get('source', 'manual')

        errors = []
        if not amount_str:
            errors.append('Amount is required.')
        if not date_str:
            errors.append('Date is required.')

        if not tenant_id:
            type_ = request.form.get('type', '').strip()
            if not type_:
                errors.append('Income type is required when no tenant is selected.')
        else:
            type_ = None  # payment engine assigns type

        if errors:
            for e in errors:
                flash(e, 'error')
            return render_template('transactions/add.html',
                                   tenants=tenants,
                                   no_tenant_types=no_tenant_types)

        try:
            amount     = Decimal(amount_str)
            trans_date = datetime.strptime(date_str, '%Y-%m-%d').date()
        except ValueError:
            flash('Invalid amount or date.', 'error')
            return render_template('transactions/add.html',
                                   tenants=tenants,
                                   no_tenant_types=no_tenant_types)

        # ── PATH A: Tenant payment — run through matching engine ──────────
        if tenant_id:
            from app.transactions.matcher import auto_match_payment
            result = auto_match_payment(
                tenant_id=int(tenant_id),
                payment_amount=amount,
                payment_date=trans_date,
                user_id=current_user.id,
                preferred_description=notes or 'Cash payment',
                bank_import_id=None,
            )
            db.session.commit()
            for s in result['summary']:
                flash(s, 'success')
            flash(
                f'Cash payment of £{amount} recorded and allocated to '
                f'{Tenant.query.get(int(tenant_id)).full_name}\'s account.',
                'success'
            )
            return redirect(url_for('transactions.index'))

        # ── PATH B: No tenant — raw cashbook income entry ─────────────────
        t = Transaction(
            tenant_id=None,
            amount=amount,
            credit_debit='cr',
            transaction_date=trans_date,
            user_id=current_user.id,
            type=type_,
            month_year_period=trans_date.strftime('%B %Y'),
            source=source,
            is_matched=True,
            notes=notes,
        )
        db.session.add(t)
        db.session.commit()
        flash(f'Income of £{amount} recorded ({type_}).', 'success')
        return redirect(url_for('transactions.index'))

    return render_template('transactions/add.html',
                           tenants=tenants,
                           no_tenant_types=no_tenant_types)


@transactions_bp.route('/import', methods=['GET', 'POST'])
@login_required
@landlord_required
def import_csv():
    if request.method == 'POST':
        uploaded = request.files.get('csv_file')
        if not uploaded or not uploaded.filename.endswith('.csv'):
            flash('Please upload a valid CSV file.', 'error')
            return render_template('transactions/import.html')

        try:
            content = uploaded.stream.read().decode('utf-8-sig')
        except UnicodeDecodeError:
            content = uploaded.stream.read().decode('latin-1')

        try:
            rows = parse_bank_csv(content)
        except ValueError as e:
            flash(f'CSV format error: {e}', 'error')
            return render_template('transactions/import.html')

        if not rows:
            flash('No rows found in CSV file.', 'error')
            return render_template('transactions/import.html')

        legends = TransactionLegend.query.filter_by(
            user_id=current_user.id
        ).all()
        rows = auto_match_rows(rows, legends)

        bank_import = BankImport(
            user_id=current_user.id,
            filename=uploaded.filename,
            row_count=len(rows),
            matched_count=sum(1 for r in rows if r['match_status'] == 'auto'),
            unmatched_count=sum(1 for r in rows if r['match_status'] == 'unmatched'),
        )
        db.session.add(bank_import)
        db.session.flush()

        for row in rows:
            bir = BankImportRow(
                import_id=bank_import.id,
                transaction_date=row['transaction_date'],
                transaction_type=row.get('transaction_type', ''),
                sort_code=row.get('sort_code', ''),
                account_number=row.get('account_number', ''),
                description=row['description'],
                debit_amount=row.get('debit_amount'),
                credit_amount=row.get('credit_amount'),
                match_status=row['match_status'],
            )
            db.session.add(bir)

        db.session.commit()
        flash(
            f'Imported {len(rows)} rows — '
            f'{bank_import.matched_count} auto-matched, '
            f'{bank_import.unmatched_count} need review.',
            'success'
        )
        return redirect(url_for('transactions.match', import_id=bank_import.id))

    return render_template('transactions/import.html')


@transactions_bp.route('/match/<int:import_id>', methods=['GET', 'POST'])
@login_required
@landlord_required
def match(import_id):
    bank_import = BankImport.query.filter_by(
        id=import_id, user_id=current_user.id
    ).first_or_404()

    rows         = BankImportRow.query.filter_by(
        import_id=import_id
    ).order_by(BankImportRow.transaction_date.desc()).all()
    tenants      = Tenant.query.filter_by(
        user_id=current_user.id
    ).order_by(Tenant.last_name).all()
    charge_types = (PicklistCharge.query
                    .order_by(PicklistCharge.hmrc_group, PicklistCharge.sort_order,
                              PicklistCharge.charge_name)
                    .all())

    if request.method == 'POST':
        action = request.form.get('action')

        if action == 'confirm_all':
            # Auto-confirm all auto-matched rows using the payment engine
            confirmed = 0
            for row in rows:
                if row.match_status == 'auto' and not row.transaction_id:
                    _process_auto_matched_row(row, bank_import)
                    confirmed += 1
            db.session.commit()
            flash(f'{confirmed} payments processed and matched to invoices.', 'success')
            return redirect(url_for('transactions.match', import_id=import_id))

        elif action == 'manual_match':
            row_id    = request.form.get('row_id')
            tenant_id = request.form.get('tenant_id') or None
            type_     = request.form.get('type', '').strip()
            expense_type_name = request.form.get('expense_type_name', '').strip()
            notes     = request.form.get('notes', '').strip()

            row = BankImportRow.query.get_or_404(int(row_id))

            if tenant_id:
                # Use payment engine for tenant payments
                legend = TransactionLegend.query.filter_by(
                    tenant_id=int(tenant_id),
                    user_id=current_user.id
                ).first()
                # Priority: user-typed notes → legend preferred_description → raw bank description
                preferred = (notes
                             or (legend.preferred_description if legend else None)
                             or row.description)
                amount    = row.credit_amount or row.debit_amount or Decimal('0')

                if row.credit_amount:
                    result = auto_match_payment(
                        tenant_id=int(tenant_id),
                        payment_amount=amount,
                        payment_date=row.transaction_date,
                        user_id=current_user.id,
                        bank_import_id=import_id,
                        preferred_description=preferred,
                    )
                    if result['transactions_created']:
                        row.transaction_id = result['transactions_created'][0].id
                    row.match_status = 'manual'
                    for s in result['summary']:
                        flash(s, 'success')
                else:
                    # Debit linked to tenant — use income type
                    _create_debit_transaction(
                        row, int(tenant_id), type_, None, notes or row.description, import_id
                    )
            else:
                # No tenant — expense; use expense_type_name from picklist
                _create_debit_transaction(
                    row, None,
                    expense_type_name or 'Expense',
                    None,
                    notes or row.description,
                    import_id
                )

            db.session.commit()
            flash('Row matched.', 'success')
            return redirect(url_for('transactions.match', import_id=import_id))

        elif action == 'split':
            row_id = request.form.get('row_id')
            row    = BankImportRow.query.get_or_404(int(row_id))
            total  = row.credit_amount or row.debit_amount or Decimal('0')

            s1_amount    = Decimal(request.form.get('split1_amount') or '0')
            s1_tenant_id = request.form.get('split1_tenant_id') or None
            s2_amount    = Decimal(request.form.get('split2_amount') or '0')
            s2_tenant_id = request.form.get('split2_tenant_id') or None

            # Validate the two amounts add up to the row total
            if abs((s1_amount + s2_amount) - total) > Decimal('0.01'):
                flash(
                    f'Split amounts (£{s1_amount:.2f} + £{s2_amount:.2f}) '
                    f'must add up to £{total:.2f}.', 'error'
                )
                return redirect(url_for('transactions.match', import_id=import_id))

            created = []
            for amount, tenant_id in [(s1_amount, s1_tenant_id),
                                       (s2_amount, s2_tenant_id)]:
                if amount <= Decimal('0'):
                    continue
                if tenant_id:
                    result = auto_match_payment(
                        tenant_id=int(tenant_id),
                        payment_amount=amount,
                        payment_date=row.transaction_date,
                        user_id=current_user.id,
                        bank_import_id=import_id,
                        preferred_description=row.description,
                    )
                    created.extend(result['transactions_created'])
                    for s in result['summary']:
                        flash(s, 'success')
                else:
                    # No tenant — generic credit
                    t = Transaction(
                        tenant_id=None,
                        amount=amount,
                        credit_debit='cr' if row.credit_amount else 'db',
                        transaction_date=row.transaction_date,
                        user_id=current_user.id,
                        type='Other Income',
                        source='bank_import',
                        bank_import_id=import_id,
                        is_matched=True,
                        notes=row.description,
                    )
                    db.session.add(t)
                    created.append(t)

            row.match_status = 'split'
            if created:
                row.transaction_id = created[0].id
            db.session.commit()
            flash('Payment split and matched.', 'success')
            return redirect(url_for('transactions.match', import_id=import_id))

        elif action == 'skip':
            row_id = request.form.get('row_id')
            row    = BankImportRow.query.get_or_404(int(row_id))
            row.match_status = 'skipped'
            db.session.commit()
            flash('Row skipped.', 'success')
            return redirect(url_for('transactions.match', import_id=import_id))

    unmatched = [r for r in rows if r.match_status == 'unmatched']
    auto      = [r for r in rows if r.match_status == 'auto']
    confirmed = [r for r in rows if r.match_status in ('manual', 'split') or r.transaction_id]
    skipped   = [r for r in rows if r.match_status == 'skipped']

    return render_template('transactions/match.html',
                           bank_import=bank_import,
                           rows=rows,
                           unmatched=unmatched,
                           auto=auto,
                           confirmed=confirmed,
                           skipped=skipped,
                           tenants=tenants,
                           charge_types=charge_types)


def _process_auto_matched_row(row, bank_import):
    """Process an auto-matched row through the payment engine."""
    # Find the legend to get tenant and preferred description
    legends = TransactionLegend.query.filter_by(
        user_id=bank_import.user_id
    ).all()

    matched_legend = None
    for leg in legends:
        if leg.description_pattern.upper() in row.description.upper():
            matched_legend = leg
            break

    if not matched_legend or not matched_legend.tenant_id:
        # No tenant — record as generic transaction
        amount = row.credit_amount or row.debit_amount or Decimal('0')
        cd     = 'cr' if row.credit_amount else 'db'
        # For debits use expense_type; for credits use income_type
        if cd == 'db':
            tx_type = (matched_legend.expense_type if matched_legend else None) or 'Expense'
        else:
            tx_type = (matched_legend.income_type if matched_legend else None) or 'Other'
        t = Transaction(
            amount=amount,
            credit_debit=cd,
            transaction_date=row.transaction_date,
            user_id=bank_import.user_id,
            type=tx_type,
            month_year_period=row.transaction_date.strftime('%B %Y'),
            source='bank_import',
            bank_import_id=bank_import.id,
            is_matched=True,
            notes=(matched_legend.preferred_description or row.description) if matched_legend else row.description,
        )
        db.session.add(t)
        db.session.flush()
        row.transaction_id = t.id
        row.match_status   = 'auto'
        return

    if row.credit_amount:
        # Payment received — run through invoice matching engine
        result = auto_match_payment(
            tenant_id=matched_legend.tenant_id,
            payment_amount=row.credit_amount,
            payment_date=row.transaction_date,
            user_id=bank_import.user_id,
            bank_import_id=bank_import.id,
            preferred_description=matched_legend.preferred_description or row.description,
        )
        if result['transactions_created']:
            row.transaction_id = result['transactions_created'][0].id
        row.match_status = 'auto'
    else:
        # Debit — expense
        _create_debit_transaction(
            row,
            matched_legend.tenant_id,
            matched_legend.expense_type or 'Expense',
            None,
            matched_legend.preferred_description or row.description,
            bank_import.id,
        )


def _create_debit_transaction(row, tenant_id, type_, charge_type_id,
                               notes, import_id):
    """Create a simple debit transaction from a bank row."""
    amount = row.debit_amount or row.credit_amount or Decimal('0')
    t = Transaction(
        tenant_id=tenant_id,
        amount=amount,
        credit_debit='db',
        transaction_date=row.transaction_date,
        user_id=row.import_batch.user_id,
        type=type_ or 'Expense',
        charge_type_id=int(charge_type_id) if charge_type_id else None,
        month_year_period=row.transaction_date.strftime('%B %Y'),
        source='bank_import',
        bank_import_id=import_id,
        is_matched=True,
        notes=notes or row.description,
    )
    db.session.add(t)
    db.session.flush()
    row.transaction_id = t.id
    row.match_status   = 'manual'


@transactions_bp.route('/reapply-rules', methods=['POST'])
@login_required
@landlord_required
def reapply_rules():
    """Re-apply legend rules to existing matched bank-import transactions.

    Updates type and notes on debit transactions (no tenant) where the
    legend rule has an expense_type set, so QuickFile exports use the
    correct charge name rather than a blank or 'Expense'.
    Also fixes credit transactions that should carry income_type.
    """
    legends = TransactionLegend.query.filter_by(
        user_id=current_user.id
    ).all()

    updated = 0
    for leg in legends:
        # Find matched bank-import transactions whose description contains this pattern
        txs = Transaction.query.filter(
            Transaction.user_id == current_user.id,
            Transaction.source == 'bank_import',
            Transaction.is_matched == True,
            Transaction.tenant_id == None,
        ).all()

        for t in txs:
            # Check if this legend matches this transaction's notes/description
            # We match against notes (which holds the raw or preferred description)
            desc = (t.notes or '').upper()
            if leg.description_pattern.upper() not in desc:
                continue

            if t.credit_debit == 'db' and leg.expense_type:
                t.type  = leg.expense_type
                t.notes = leg.preferred_description or t.notes
                updated += 1
            elif t.credit_debit == 'cr' and leg.income_type:
                t.type  = leg.income_type
                t.notes = leg.preferred_description or t.notes
                updated += 1

    db.session.commit()
    flash(f'Legend rules re-applied: {updated} transaction(s) updated.', 'success')
    return redirect(url_for('transactions.legend'))


@transactions_bp.route('/legend')
@login_required
@landlord_required
def legend():
    legends = TransactionLegend.query.filter_by(
        user_id=current_user.id
    ).order_by(TransactionLegend.description_pattern).all()
    tenants = Tenant.query.filter_by(
        user_id=current_user.id, is_active=True
    ).order_by(Tenant.last_name).all()
    charge_types = (PicklistCharge.query
                    .order_by(PicklistCharge.hmrc_group, PicklistCharge.sort_order,
                              PicklistCharge.charge_name)
                    .all())
    return render_template('transactions/legend.html',
                           legends=legends, tenants=tenants,
                           charge_types=charge_types)


@transactions_bp.route('/legend/add', methods=['POST'])
@login_required
@landlord_required
def legend_add():
    pattern      = request.form.get('description_pattern', '').strip().upper()
    tenant_id    = request.form.get('tenant_id') or None
    income_type  = request.form.get('income_type', '').strip()
    expense_type = request.form.get('expense_type', '').strip()
    preferred    = request.form.get('preferred_description', '').strip()

    if not pattern:
        flash('Description pattern is required.', 'error')
        return redirect(url_for('transactions.legend'))

    existing = TransactionLegend.query.filter_by(
        user_id=current_user.id, description_pattern=pattern
    ).first()
    if existing:
        flash(f'Pattern "{pattern}" already exists.', 'error')
        return redirect(url_for('transactions.legend'))

    legend = TransactionLegend(
        user_id=current_user.id,
        description_pattern=pattern,
        tenant_id=int(tenant_id) if tenant_id else None,
        income_type=income_type,
        expense_type=expense_type,
        preferred_description=preferred,
    )
    db.session.add(legend)
    db.session.commit()
    flash(f'Legend rule added for "{pattern}".', 'success')
    return redirect(url_for('transactions.legend'))


@transactions_bp.route('/legend/<int:legend_id>/delete', methods=['POST'])
@login_required
@landlord_required
def legend_delete(legend_id):
    leg = TransactionLegend.query.filter_by(
        id=legend_id, user_id=current_user.id
    ).first_or_404()
    db.session.delete(leg)
    db.session.commit()
    flash('Legend rule deleted.', 'success')
    return redirect(url_for('transactions.legend'))


@transactions_bp.route('/imports')
@login_required
@landlord_required
def imports():
    all_imports = BankImport.query.filter_by(
        user_id=current_user.id
    ).order_by(BankImport.import_date.desc()).all()
    return render_template('transactions/imports.html', imports=all_imports)
