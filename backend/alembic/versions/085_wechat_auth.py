"""微信扫码登录/注册/绑定（Phase 1）

Revision ID: 085_wechat_auth
Revises: 084_intervention_notice_html
Create Date: 2026-12-07 00:00:00.000000

- 新建 ``user_wechat_bindings``：一个平台账号最多绑定一个微信
  （user_id 唯一）；同一 AppID 下 openid 唯一。
- ``site_settings`` 新增 ``wechat_auth_enabled`` 总开关，默认关闭，避免
  未配置 AppID 的站点误开微信入口。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "085_wechat_auth"
down_revision: str | None = "084_intervention_notice_html"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "user_wechat_bindings",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("appid", sa.String(length=32), nullable=False),
        sa.Column("openid", sa.String(length=64), nullable=False),
        sa.Column("unionid", sa.String(length=64), nullable=True),
        sa.Column("nickname", sa.String(length=100), nullable=True),
        sa.Column("avatar_url", sa.String(length=500), nullable=True),
        sa.Column(
            "bound_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.func.now(),
            comment="绑定时间（naive UTC）",
        ),
        sa.Column(
            "last_login_at",
            sa.DateTime(),
            nullable=True,
            comment="最近一次微信登录/绑定授权时间（naive UTC）",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "user_id", name="uq_user_wechat_bindings_user_id"
        ),
        sa.UniqueConstraint(
            "appid",
            "openid",
            name="uq_user_wechat_bindings_appid_openid",
        ),
    )
    op.create_index(
        "ix_user_wechat_bindings_unionid",
        "user_wechat_bindings",
        ["unionid"],
    )
    op.add_column(
        "site_settings",
        sa.Column(
            "wechat_auth_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("0"),
            comment="微信扫码登录/注册/绑定总开关（默认关闭）",
        ),
    )


def downgrade() -> None:
    op.drop_column("site_settings", "wechat_auth_enabled")
    op.drop_index(
        "ix_user_wechat_bindings_unionid",
        table_name="user_wechat_bindings",
    )
    op.drop_table("user_wechat_bindings")
