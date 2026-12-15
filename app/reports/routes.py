from flask import (Blueprint, render_template, redirect, url_for,
                   flash, request, Response)
from flask_login import login_required, current_user
from app.utils import landlord_required
from datetime import date
from collections import Counter
from app.models import (Property, Transaction, Expense,
                        BankImport, BankImportRow)
from app.reports.quickfile import (build_quickfile_csv,
                                    build_retained_deposit_rows,
                                    get_tax_year_dates)

reports_bp = Blueprint('reports', __name__)

ACCOUNT_SEP = '|'


def _account_key(sort_code, account_number):
    """Stable string key for a sort_code/account_number pair ('' = no account)."""
    sc = (sort_code or '').strip()
    an = (account_number or '').strip()
    return f'{sc}{ACCOUNT_SEP}{an}' if (sc or an) else ''


def _split_key(key):
    if not key:
        return '', ''
    sc, _, an = key.partition(ACCOUNT_SEP)
    return sc, an


def _bank_accounts(user_id):
    """Distinct sort_code/account_number pairs the user has imported."""
    pairs = (BankImportRow.query
             .join(BankImport, BankImport.id == BankImportRow.import_id)
             .filter(BankImport.user_id == user_id)
             .with_entities(BankImportRow.sort_code, BankImportRow.account_number)
             .distinct().all())
    keys = sorted({_account_key(sc, an) for sc, an in pairs} - {''})
    accounts = []
    for k in keys:
        sc, an = _split_key(k)
        accounts.append({'key': k, 'label': f'Account - {sc} {an}'.strip()})
    return accounts


@reports_bp.route('/')
@login_required
@landlord_required
def index():
    if current_user.role == 'admin':
        properties = Property.query.order_by(Property.address_line1).all()
    else:
        properties = Property.query.filter_by(
            user_id=current_user.id
        ).order_by(Property.address_line1).all()

    current_year = date.today().year
    tax_years    = list(range(2024, current_year + 2))

    return render_template('reports/index.html',
                           properties=properties,
                           bank_accounts=_bank_accounts(current_user.id),
                           tax_years=tax_years,
                           current_year=current_year)


@reports_bp.route('/quickfile/export')
@login_required
@landlord_required
def quickfile_export():
    property_id    = request.args.get('property_id')
    tax_year       = request.args.get('tax_year', type=int)
    account_key    = request.args.get('bank_account', '').strip()
    sort_code, account_num = _split_key(account_key)

    if not tax_year:
        flash('Please select a tax year.', 'error')
        return redirect(url_for('reports.index'))

    prop = None
    if property_id:
        prop = Property.query.filter_by(
            id=int(property_id), user_id=current_user.id
        ).first_or_404()

    period_start, period_end = get_tax_year_dates(tax_year)

    # ── Credits: matched bank import transactions for this user ──────────
    # Exclude internal system debits and deposit credits
    # The quickfile builder handles all filtering internally
    transactions = Transaction.query.filter(
        Transaction.user_id == current_user.id,
        Transaction.transaction_date >= period_start,
        Transaction.transaction_date <= period_end,
        Transaction.is_matched == True,
    ).order_by(Transaction.transaction_date).all()

    # ── Keep only transactions that belong to the chosen bank account ────
    # A transaction's account comes from the bank-import row linked to it;
    # failing that, the account used by the import it came from. Anything
    # with no bank import behind it (manual / cash entries) has no account
    # and belongs to the blank option.
    tx_ids      = [t.id for t in transactions]
    import_ids  = {t.bank_import_id for t in transactions if t.bank_import_id}
    row_account = {}
    if tx_ids:
        for tid, sc, an in (BankImportRow.query
                            .filter(BankImportRow.transaction_id.in_(tx_ids))
                            .with_entities(BankImportRow.transaction_id,
                                           BankImportRow.sort_code,
                                           BankImportRow.account_number).all()):
            row_account[tid] = _account_key(sc, an)
    import_account = {}
    if import_ids:
        counts = {}
        for iid, sc, an in (BankImportRow.query
                            .filter(BankImportRow.import_id.in_(import_ids))
                            .with_entities(BankImportRow.import_id,
                                           BankImportRow.sort_code,
                                           BankImportRow.account_number).all()):
            counts.setdefault(iid, Counter())[_account_key(sc, an)] += 1
        import_account = {i: c.most_common(1)[0][0] for i, c in counts.items()}

    def _tx_account(t):
        if t.id in row_account:
            return row_account[t.id]
        if t.bank_import_id:
            return import_account.get(t.bank_import_id, '')
        return ''

    transactions = [t for t in transactions if _tx_account(t) == account_key]

    # ── Debits: expenses filtered by property if one was selected ────────
    # No property selected → include all expenses for this user.
    # Property selected → that property + unassigned general expenses.
    from sqlalchemy import or_
    expense_filters = [
        Expense.user_id == current_user.id,
        Expense.expense_date >= period_start,
        Expense.expense_date <= period_end,
    ]
    if property_id:
        expense_filters.append(or_(
            Expense.property_id == int(property_id),
            Expense.property_id.is_(None),
        ))
    expenses = Expense.query.filter(
        *expense_filters
    ).order_by(Expense.expense_date).all()
    # Manually entered expenses (cash / petty cash) have no bank account,
    # so they only appear in the blank-account export.
    if account_key:
        expenses = []

    csv_content = build_quickfile_csv(
        transactions=transactions,
        expenses=expenses,
        prop=prop,
        sort_code=sort_code,
        account_number=account_num,
        period_start=period_start,
        period_end=period_end,
    )

    # Append any retained deposit rows (genuine income)
    # Only available when a specific property is selected
    deposit_rows = []
    if property_id and not account_key:
        deposit_rows = build_retained_deposit_rows(
            user_id=current_user.id,
            property_id=int(property_id),
            period_start=period_start,
            period_end=period_end,
            sort_code=sort_code,
            account_number=account_num,
        )

    if deposit_rows:
        import csv as csv_mod
        import io
        extra = io.StringIO()
        writer = csv_mod.writer(extra, lineterminator='\r\n')
        for row in sorted(deposit_rows, key=lambda r: r['date']):
            writer.writerow([
                row['date'].strftime('%d/%m/%Y'),
                row['type'],
                row['sort_code'],
                row['account'],
                row['description'],
                row['debit'],
                row['credit'],
            ])
        csv_content = csv_content.rstrip('\r\n') + '\r\n' + extra.getvalue()

    prop_label = (prop.property_ref or str(prop.id)) if prop else 'All'
    acct_label = (f'{sort_code}_{account_num}'.replace(' ', '') if account_key
                  else 'NoAccount')
    filename = (f'QuickFile_{prop_label}_{acct_label}_'
                f'TaxYear{tax_year-1}-{tax_year}.csv')

    return Response(
        csv_content,
        mimetype='text/csv',
        headers={'Content-Disposition': f'attachment; filename={filename}'}
    )
