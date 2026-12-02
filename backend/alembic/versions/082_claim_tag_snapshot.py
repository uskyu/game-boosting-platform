"""名额接单标签快照：order_claims 固化接单当时的打手标签

Revision ID: 082_claim_tag_snapshot
Revises: 081_booster_tags
Create Date: 2026-12-02 00:00:00.000000

接单时把打手当前绑定的标签名称/颜色/分组写入名额，之后打手改绑、清空，
或管理员停用/删除标签都不影响旧名额的展示。列均为普通列（无 FK），标签
删除后快照仍保留；nullable 且无默认值、不回填，历史 claim 继续由展示层
回退实时标签。

兼容 MySQL 8.2：使用常规 ADD/DROP COLUMN，不涉及默认值或索引变更。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "082_claim_tag_snapshot"
down_revision: str | None = "081_booster_tags"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "order_claims",
        sa.Column(
            "booster_tag_id",
            sa.Integer(),
            nullable=True,
            comment="接单时的打手标签 ID 快照（非外键）",
        ),
    )
    op.add_column(
        "order_claims",
        sa.Column(
            "booster_tag_name",
            sa.String(length=30),
            nullable=True,
            comment="接单时的标签名称快照",
        ),
    )
    op.add_column(
        "order_claims",
        sa.Column(
            "booster_tag_color",
            sa.String(length=16),
            nullable=True,
            comment="接单时的标签颜色快照，#RRGGBB",
        ),
    )
    op.add_column(
        "order_claims",
        sa.Column(
            "booster_tag_group_name",
            sa.String(length=50),
            nullable=True,
            comment="接单时的标签分组快照",
        ),
    )


def downgrade() -> None:
    op.drop_column("order_claims", "booster_tag_group_name")
    op.drop_column("order_claims", "booster_tag_color")
    op.drop_column("order_claims", "booster_tag_name")
    op.drop_column("order_claims", "booster_tag_id")
