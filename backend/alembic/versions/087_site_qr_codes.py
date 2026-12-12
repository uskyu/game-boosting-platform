"""站点设置新增客服 / 社群二维码图片

Revision ID: 087_site_qr_codes
Revises: 086_order_min_deposit
Create Date: 2026-12-11 00:00:00.000000

老板 2026-12-11 需求 #6：个人中心「我的服务」里展示客服微信二维码与官方
社群二维码，管理员在后台「站点管理」上传/替换/删除。

两列都存 /uploads/site/ 下的公开图片 URL（与 ``site_logo_url`` 同一存储
约定，storage_mode=LOCAL/COS 时分流写入），nullable 且无默认值：NULL 表示
后台未配置，前台展示「二维码未配置」。

兼容 MySQL 8.2：仅常规 ADD/DROP COLUMN，不涉及默认值或索引变更。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "087_site_qr_codes"
down_revision: str | None = "086_order_min_deposit"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "site_settings",
        sa.Column(
            "customer_service_qr_url",
            sa.String(length=500),
            nullable=True,
            comment="客服微信二维码图片 URL（公开资源，NULL=未配置）",
        ),
    )
    op.add_column(
        "site_settings",
        sa.Column(
            "community_qr_url",
            sa.String(length=500),
            nullable=True,
            comment="官方社群二维码图片 URL（公开资源，NULL=未配置）",
        ),
    )


def downgrade() -> None:
    op.drop_column("site_settings", "community_qr_url")
    op.drop_column("site_settings", "customer_service_qr_url")
