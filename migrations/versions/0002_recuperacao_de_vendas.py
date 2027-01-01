"""recuperacao de vendas"""
import sqlalchemy as sa
from alembic import op

revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('bots', sa.Column('recovery_minutes', sa.Integer(), server_default='30', nullable=False))
    op.add_column('customers', sa.Column('no_offers', sa.Boolean(), server_default='false', nullable=False))
    op.add_column('orders', sa.Column('contact_enc', sa.Text(), nullable=True))
    op.add_column('orders', sa.Column('contact_key', sa.String(length=64), nullable=True))
    op.add_column('orders', sa.Column('contacted_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('orders', sa.Column('recovered_from_id', sa.Integer(), nullable=True))
    op.create_index(op.f('ix_orders_contact_key'), 'orders', ['contact_key'], unique=False)
    op.create_foreign_key('orders_recovered_from_id_fkey', 'orders', 'orders', ['recovered_from_id'], ['id'])


def downgrade() -> None:
    op.drop_constraint('orders_recovered_from_id_fkey', 'orders', type_='foreignkey')
    op.drop_index(op.f('ix_orders_contact_key'), table_name='orders')
    op.drop_column('orders', 'recovered_from_id')
    op.drop_column('orders', 'contacted_at')
    op.drop_column('orders', 'contact_key')
    op.drop_column('orders', 'contact_enc')
    op.drop_column('customers', 'no_offers')
    op.drop_column('bots', 'recovery_minutes')
