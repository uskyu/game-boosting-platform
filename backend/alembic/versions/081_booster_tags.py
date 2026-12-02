"""打手标签：后台维护标签 + 用户绑定一个标签

Revision ID: 081_booster_tags
Revises: 080_database_backup
Create Date: 2026-12-02 00:00:00.000000

v1 语义：一个用户最多绑定一个标签（users.booster_tag_id），可选、不阻断
接单。标签删除时由 FK ON DELETE SET NULL 清空用户绑定；本迁移不回填数据。

兼容 MySQL 8.2：表使用常规 InnoDB DDL；时间列显式给 CURRENT_TIMESTAMP
默认值，避免部分版本对 now() 常量默认值的兼容问题。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "081_booster_tags"
down_revision: str | None = "080_database_backup"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "booster_tags",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column(
            "name",
            sa.String(length=30),
            nullable=False,
            comment="标签名称，全站唯一",
        ),
        sa.Column(
            "color",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'#12B76A'"),
            comment="标签颜色，#RRGGBB",
        ),
        sa.Column(
            "group_name",
            sa.String(length=50),
            nullable=True,
            comment="标签分组名，例如「微信群」",
        ),
        sa.Column(
            "sort_order",
            sa.Integer(),
            nullable=False,
            server_default="0",
            comment="展示排序，升序",
        ),
        sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default="1",
            comment="是否启用：0=停用，1=启用",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
            comment="创建时间（naive UTC）",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
            comment="更新时间（naive UTC）",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    # name 唯一 + 可检索：与模型 unique=True, index=True 生成同一个唯一索引。
    op.create_index(
        "ix_booster_tags_name",
        "booster_tags",
        ["name"],
        unique=True,
    )

    op.add_column(
        "users",
        sa.Column(
            "booster_tag_id",
            sa.Integer(),
            nullable=True,
            comment="绑定的打手标签；NULL=未绑定",
        ),
    )
    op.create_index(
        "ix_users_booster_tag_id",
        "users",
        ["booster_tag_id"],
        unique=False,
    )
    op.create_foreign_key(
        "fk_users_booster_tag_id_booster_tags",
        "users",
        "booster_tags",
        ["booster_tag_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    # 先解除 users -> booster_tags 的外键与索引，再删列，最后删标签表。
    op.drop_constraint(
        "fk_users_booster_tag_id_booster_tags",
        "users",
        type_="foreignkey",
    )
    op.drop_index("ix_users_booster_tag_id", table_name="users")
    op.drop_column("users", "booster_tag_id")

    op.drop_index("ix_booster_tags_name", table_name="booster_tags")
    op.drop_table("booster_tags")
