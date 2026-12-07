"""微信账号绑定表。

一个平台账号最多绑定一个微信（``user_id`` 唯一），一个微信 openid 在同一个
AppID 下也只能绑定一个账号（``appid + openid`` 唯一）。二维码登录/注册/绑定
共用这张表；unionid 可为空（未关注公众号或未开放 unionid 时微信不返回），
仅用于后续跨应用识别，不参与唯一性判断。
"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.models.base import Base


class UserWechatBinding(Base):
    __tablename__ = "user_wechat_bindings"
    __table_args__ = (
        UniqueConstraint("user_id", name="uq_user_wechat_bindings_user_id"),
        UniqueConstraint(
            "appid",
            "openid",
            name="uq_user_wechat_bindings_appid_openid",
        ),
        # unionid 只做查询索引：微信可能返回空值，不建唯一约束。
        Index("ix_user_wechat_bindings_unionid", "unionid"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    appid: Mapped[str] = mapped_column(String(32), nullable=False)
    openid: Mapped[str] = mapped_column(String(64), nullable=False)
    unionid: Mapped[str | None] = mapped_column(String(64), nullable=True)
    nickname: Mapped[str | None] = mapped_column(String(100), nullable=True)
    avatar_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    bound_at: Mapped[datetime] = mapped_column(
        DateTime(), nullable=False, default=func.now(), server_default=func.now()
    )
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
