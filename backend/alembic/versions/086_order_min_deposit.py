"""订单新增「最低保证金要求」

Revision ID: 086_order_min_deposit
Revises: 085_wechat_auth
Create Date: 2026-12-11 00:00:00.000000

老板 2026-12-11 需求：发布订单时可选择一个「最低保证金要求」。NULL 表示
不限制（与功能上线前的全部存量订单行为完全一致）；填了金额则只有钱包
``wallets.deposit_balance`` 不低于该值的打手才能接单。

设计要点：
- 单独一列而不复用 ``compensation_amount``：后者是「炸单赔偿金」（接单时
  冻结、可被扣除），语义完全不同，混用会把赔偿金误当成门槛。
- 不受后台「保证金玩法」总开关影响：即使玩法关闭，本列仍生效（老板设了
  门槛就必须能拦人，否则要求形同虚设）。
- 普通 ADD COLUMN，无默认值、无索引、无 CHECK：存量行自动为 NULL。
  兼容 MySQL 8.2。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "086_order_min_deposit"
down_revision: str | None = "085_wechat_auth"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "orders",
        sa.Column(
            "min_deposit_required",
            sa.Numeric(precision=10, scale=2),
            nullable=True,
            comment="接单最低保证金要求（NULL=不限制；填金额则钱包保证金低于该值不能接单）",
        ),
    )


def downgrade() -> None:
    op.drop_column("orders", "min_deposit_required")
