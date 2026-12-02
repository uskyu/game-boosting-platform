"""
User model module.
Defines the User entity with authentication and role management.
"""

from datetime import datetime
from enum import Enum as PyEnum
from typing import TYPE_CHECKING

from sqlalchemy import JSON, Boolean, Enum, ForeignKey, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from app.models.base import Base

if TYPE_CHECKING:
    from app.models.order import Order


class UserRole(str, PyEnum):
    """
    Enumeration of user roles in the platform.
    Inherits from str for JSON serialization compatibility.
    """

    USER = "USER"           # Regular customer who places orders
    BOOSTER = "BOOSTER"     # Service provider who fulfills orders
    ADMIN = "ADMIN"         # Platform administrator


class BoosterApplicationStatus(str, PyEnum):
    """Status for a normal user's booster application."""

    NONE = "NONE"
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class User(Base):
    """
    User model representing all platform users.

    Supports three roles:
    - USER: Customers who create boosting orders
    - BOOSTER: Professionals who complete boosting orders
    - ADMIN: Platform administrators with full access
    """

    __tablename__ = "users"

    # Primary key
    id: Mapped[int] = mapped_column(
        primary_key=True,
        autoincrement=True,
        index=True,
    )

    # Authentication fields
    email: Mapped[str] = mapped_column(
        String(255),
        unique=True,
        index=True,
        nullable=False,
    )

    hashed_password: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )

    # Profile fields. username is unique so it cannot be used to
    # impersonate another account (system messages render by username).
    username: Mapped[str] = mapped_column(
        String(100),
        unique=True,
        index=True,
        nullable=False,
    )

    # Role management
    role: Mapped[UserRole] = mapped_column(
        Enum(
            UserRole,
            name="user_role_enum",
            values_callable=lambda x: [e.value for e in x],
        ),
        default=UserRole.USER,
        nullable=False,
        index=True,
    )

    # 会话版本号：签发的每个 access/refresh 令牌都带当前值，校验时与之比对。
    # 改密码或管理员重置密码时自增，此前的令牌立即全部作废——只改
    # hashed_password 不会影响已发出的 JWT（refresh 还能无限续期 7 天，
    # 等于旧登录永不过期），必须靠这个版本号才能真正踢下线。
    token_version: Mapped[int] = mapped_column(
        default=0,
        server_default="0",
        nullable=False,
    )

    # Account status
    is_active: Mapped[bool] = mapped_column(
        default=True,
        nullable=False,
    )

    # Per-action restrictions, decoupled from global is_active ban.
    can_publish: Mapped[bool] = mapped_column(
        default=True,
        nullable=False,
    )

    # 明确封禁发单（2026-11-12）：与「未开通发单权限」解耦。
    # true 时无论全站总开关是否开放、can_publish 是否为 true 都不能发单，
    # 也不能自助申请发单权限；只有管理员解除封禁后才能恢复。
    publish_banned: Mapped[bool] = mapped_column(
        Boolean(),
        nullable=False,
        default=False,
        server_default="0",
    )

    can_accept: Mapped[bool] = mapped_column(
        default=True,
        nullable=False,
    )

    is_verified: Mapped[bool] = mapped_column(
        default=False,
        nullable=False,
    )

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(
        default=func.now(),
        server_default=func.now(),
        nullable=False,
    )

    # Optional profile fields
    avatar_url: Mapped[str | None] = mapped_column(
        String(500),
        nullable=True,
    )

    phone: Mapped[str | None] = mapped_column(
        String(20),
        nullable=True,
    )

    bio: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    # Booster application workflow
    booster_application_status: Mapped[BoosterApplicationStatus] = mapped_column(
        Enum(
            BoosterApplicationStatus,
            name="booster_application_status_enum",
            values_callable=lambda x: [e.value for e in x],
        ),
        default=BoosterApplicationStatus.NONE,
        nullable=False,
        index=True,
    )

    booster_application_game: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )

    booster_application_current_rank: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    booster_application_target_rank: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    booster_application_proof_url: Mapped[str | None] = mapped_column(
        String(500),
        nullable=True,
    )

    booster_application_note: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    booster_quota: Mapped[int] = mapped_column(
        default=0,
        nullable=False,
    )

    # 打手标签（一个用户最多一个标签）。接单时要求绑定启用标签；系统里
    # 没有任何启用标签时兼容放行。展示查询统一显式 join booster_tags 并按
    # is_active=true 过滤，订单历史标签则优先读 order_claims 的接单时快照。
    # 不建 relationship：认证请求高频加载 User，避免 async lazy-load 与额外往返。
    booster_tag_id: Mapped[int | None] = mapped_column(
        ForeignKey("booster_tags.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    reviewed_by_admin_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    reviewed_at: Mapped[datetime | None] = mapped_column(
        nullable=True,
    )

    # 上次修改用户名的时间（naive UTC）：普通用户 90 天内仅可自助改名一次，
    # 管理员在后台改名不受限。NULL 表示从未改过，首次改名不受限。
    username_changed_at: Mapped[datetime | None] = mapped_column(
        nullable=True,
    )

    review_note: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    # Reputation / credit system (boosters only)
    credit_score: Mapped[int] = mapped_column(
        default=100,
        nullable=False,
    )

    credit_level: Mapped[str] = mapped_column(
        String(20),
        default="bronze",
        nullable=False,
    )

    total_completed: Mapped[int] = mapped_column(
        default=0,
        nullable=False,
    )

    total_disputed: Mapped[int] = mapped_column(
        default=0,
        nullable=False,
    )

    completion_rate: Mapped[float] = mapped_column(
        Numeric(precision=5, scale=2),
        default=0.0,
        nullable=False,
    )

    avg_rating: Mapped[float] = mapped_column(
        Numeric(precision=3, scale=2),
        default=0.0,
        nullable=False,
    )

    avg_response_minutes: Mapped[int] = mapped_column(
        default=0,
        nullable=False,
    )

    badge_tags: Mapped[list[str] | None] = mapped_column(
        JSON,
        nullable=True,
    )

    # Relationships
    # 历史订单关系默认不加载（noload）：selectin 会让每个认证请求都隐式拉取
    # 该用户全部订单（每条还带 4 重 joined JOIN），是全站查询放大的根源。
    # 需要时在查询处显式 selectinload。
    # Orders created by this user (as customer)
    orders_as_customer: Mapped[list["Order"]] = relationship(
        "Order",
        back_populates="user",
        foreign_keys="Order.user_id",
        lazy="noload",
        cascade="save-update, merge",
    )

    # Orders assigned to this user (as booster)
    orders_as_booster: Mapped[list["Order"]] = relationship(
        "Order",
        back_populates="booster",
        foreign_keys="Order.booster_id",
        lazy="noload",
    )

    @property
    def display_role(self) -> UserRole:
        """Effective role shown to users and the client UI.

        Publicly registered USER records retain their customer role for
        backwards-compatible order ownership and creation rules, but they
        are also eligible to act as boosters. ADMIN remains distinct.
        """
        return UserRole.ADMIN if self.role == UserRole.ADMIN else UserRole.BOOSTER

    def __repr__(self) -> str:
        return f"<User(id={self.id}, email={self.email!r}, role={self.role.value})>"
