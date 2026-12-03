"""站点设置新增「申请平台介入提示」HTML

Revision ID: 084_intervention_notice_html
Revises: 083_backfill_claim_tag_snapshot
Create Date: 2026-12-03 00:00:00.000000

申请平台介入提示由管理员在后台编辑，落库存清洗后的 HTML。nullable 且无
默认值：NULL 表示使用代码内置默认文案，空串表示管理员显式清空不显示。

兼容 MySQL 8.2：仅常规 ADD/DROP COLUMN，不涉及默认值或索引变更。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "084_intervention_notice_html"
down_revision: str | None = "083_backfill_claim_tag_snapshot"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "site_settings",
        sa.Column(
            "intervention_notice_html",
            sa.Text(),
            nullable=True,
            comment="申请平台介入提示 HTML（后台可编辑，存清洗后的 HTML，NULL 用默认文案）",
        ),
    )


def downgrade() -> None:
    op.drop_column("site_settings", "intervention_notice_html")
