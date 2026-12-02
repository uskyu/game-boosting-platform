"""补齐标签快照上线窗口内的名额标签

Revision ID: 083_backfill_claim_tag_snapshot
Revises: 082_claim_tag_snapshot
Create Date: 2026-12-02 00:00:00.000000

081 上线标签、082 上线快照之间有一个短窗口：这期间接的单没有快照。
若直接按「只认快照」展示，这些单会丢标签。本迁移只回填**标签首次创建
之后**产生的 claim（更早的旧单本来就没有标签，保持 NULL），使用该打手
当前绑定的启用标签作为快照。

这是尽力回填：窗口很短，标签刚创建，当前绑定与接单时基本一致；若打手
在窗口内已经改过标签，无法从现有数据精确还原。downgrade 不回收数据
（回填的快照是正确展示所需，删掉反而会破坏历史订单）。
"""

from collections.abc import Sequence

from alembic import op

revision: str = "083_backfill_claim_tag_snapshot"
down_revision: str | None = "082_claim_tag_snapshot"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        UPDATE order_claims c
        JOIN users u ON u.id = c.booster_id
        JOIN booster_tags bt ON bt.id = u.booster_tag_id
        SET c.booster_tag_id = bt.id,
            c.booster_tag_name = bt.name,
            c.booster_tag_color = bt.color,
            c.booster_tag_group_name = bt.group_name
        WHERE c.booster_tag_name IS NULL
          AND bt.is_active = 1
          AND c.created_at >= (SELECT MIN(bt2.created_at) FROM booster_tags bt2)
        """
    )


def downgrade() -> None:
    # 数据回填不回滚：这些快照是历史订单正确展示所必需的。
    pass
