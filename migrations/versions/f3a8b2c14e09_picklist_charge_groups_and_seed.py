"""picklist charge groups and seed data

Revision ID: f3a8b2c14e09
Revises: c2de6083697e
Create Date: 2026-11-30 10:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

revision = 'f3a8b2c14e09'
down_revision = 'ebe1a960b9e4'
branch_labels = None
depends_on = None


def upgrade():
    # Add grouping and sort columns to picklist_charges
    with op.batch_alter_table('picklist_charges', schema=None) as batch_op:
        batch_op.add_column(sa.Column('hmrc_group', sa.String(length=200), nullable=True))
        batch_op.add_column(sa.Column('sort_order', sa.Integer(), nullable=True, server_default='0'))

    conn = op.get_bind()

    # Map existing charge_name values to their HMRC group/category/sort_order.
    # Existing rows that are referenced by invoice_items cannot be deleted, so
    # we UPDATE them in place and INSERT only genuinely new names.
    updates = [
        # (charge_name, hmrc_group, hmrc_category, sort_order)
        # ── Premises costs ────────────────────────────────────────────────
        ('Water',              'Premises costs',                           'Premises costs',                           10),
        ('Gas & Electric',     'Premises costs',                           'Premises costs',                           20),
        ('Council Tax',        'Premises costs',                           'Premises costs',                           30),
        ('Broadband',          'Premises costs',                           'Premises costs',                           40),
        ('Telephone',          'Premises costs',                           'Premises costs',                           50),

        # ── Maintenance, repairs and insurance ───────────────────────────
        ('Maintenance',        'Maintenance, repairs and insurance',        'Maintenance, repairs and insurance',        10),
        ('Repairs',            'Maintenance, repairs and insurance',        'Maintenance, repairs and insurance',        20),
        ('Cleaning',           'Maintenance, repairs and insurance',        'Maintenance, repairs and insurance',        30),
        ('Insurance',          'Maintenance, repairs and insurance',        'Maintenance, repairs and insurance',        40),
        ('Landlord Insurance', 'Maintenance, repairs and insurance',        'Maintenance, repairs and insurance',        50),

        # ── Finance costs ────────────────────────────────────────────────
        ('Mortgage Interest',  'Finance costs',                            'Finance costs',                            10),
        ('Loan Interest',      'Finance costs',                            'Finance costs',                            20),
        ('Bank Charges',       'Finance costs',                            'Finance costs',                            30),

        # ── Professional / legal fees ─────────────────────────────────────
        ('Accountancy Fees',   'Professional fees',                        'Professional fees',                        10),
        ('Legal Fees',         'Professional fees',                        'Professional fees',                        20),
        ('Letting Agent Fees', 'Professional fees',                        'Professional fees',                        30),
        ('Management Fees',    'Professional fees',                        'Professional fees',                        40),

        # ── Wages, salaries and other staff costs ─────────────────────────
        ('Wages',              'Wages, salaries and other staff costs',    'Wages, salaries and other staff costs',    10),
        ('Contractor Payments','Wages, salaries and other staff costs',    'Wages, salaries and other staff costs',    20),

        # ── Other allowable property expenses ────────────────────────────
        ('Advertising',        'Other allowable property expenses',        'Other allowable property expenses',        10),
        ('Stationery',         'Other allowable property expenses',        'Other allowable property expenses',        20),
        ('Travel',             'Other allowable property expenses',        'Other allowable property expenses',        30),
        ('Other',              'Other allowable property expenses',        'Other allowable property expenses',        40),
    ]

    for charge_name, hmrc_group, hmrc_category, sort_order in updates:
        # Update if the name already exists, insert if it doesn't
        result = conn.execute(
            sa.text("SELECT id FROM picklist_charges WHERE charge_name = :name"),
            {'name': charge_name}
        )
        row = result.fetchone()
        if row:
            conn.execute(sa.text(
                "UPDATE picklist_charges "
                "SET hmrc_group = :hmrc_group, hmrc_category = :hmrc_category, sort_order = :sort_order "
                "WHERE charge_name = :charge_name"
            ), {
                'hmrc_group': hmrc_group,
                'hmrc_category': hmrc_category,
                'sort_order': sort_order,
                'charge_name': charge_name,
            })
        else:
            conn.execute(sa.text(
                "INSERT INTO picklist_charges (charge_name, hmrc_group, hmrc_category, sort_order) "
                "VALUES (:charge_name, :hmrc_group, :hmrc_category, :sort_order)"
            ), {
                'charge_name': charge_name,
                'hmrc_group': hmrc_group,
                'hmrc_category': hmrc_category,
                'sort_order': sort_order,
            })

    # Set a fallback group on any remaining ungrouped rows so they still appear
    # in the admin picklist (they can be edited there after deployment).
    conn.execute(sa.text(
        "UPDATE picklist_charges "
        "SET hmrc_group = 'Other allowable property expenses', sort_order = 99 "
        "WHERE hmrc_group IS NULL"
    ))


def downgrade():
    with op.batch_alter_table('picklist_charges', schema=None) as batch_op:
        batch_op.drop_column('sort_order')
        batch_op.drop_column('hmrc_group')
