"""
Order model module.
Defines the Order entity for game boosting service requests.
"""

from datetime import datetime
from decimal import Decimal
from enum import Enum as PyEnum
from typing import TYPE_CHECKING, Any, Optional

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Enum,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from app.models.base import Base
from app.models.user import UserRole

if TYPE_CHECKING:
    from app.models.booster_service import BoosterService
    from app.models.game import Game
    from app.models.user import User


class OrderStatus(str, PyEnum):
    """
    Enumeration of order statuses in the platform.
    Inherits from str for JSON serialization compatibility.
    """

    PENDING = "PENDING"         # Order created, waiting for booster assignment
    LOCKED = "LOCKED"           # Order assigned to a booster, in progress
    DELIVERED = "DELIVERED"     # Booster submitted completion, waiting for customer confirmation
    COMPLETED = "COMPLETED"     # Customer confirmed completion
    DISPUTED = "DISPUTED"       # Order has an issue requiring resolution
    CANCELLED = "CANCELLED"     # Order was cancelled


class ClaimStatus(str, PyEnum):
    OPEN = "OPEN"
    PAUSED = "PAUSED"
    FULL = "FULL"
    CLOSED = "CLOSED"


class ClaimLifecycleStatus(str, PyEnum):
    """Per-claim delivery lifecycle (名额制): each claim independently goes
    CLAIMED -> DELIVERED -> SETTLED without affecting the other claims."""

    CLAIMED = "CLAIMED"      # Booster registered on the order, work in progress
    DELIVERED = "DELIVERED"  # Booster submitted completion, awaiting review
    SETTLED = "SETTLED"      # Review approved and payout settled
    CANCELLED = "CANCELLED"  # Order cancelled before settlement; slot terminated


class PaymentStatus(str, PyEnum):
    """Payment status for orders."""

    UNPAID = "UNPAID"
    PAID = "PAID"
    REFUNDED = "REFUNDED"


# 到账时效默认值（天）：发布 / 编辑订单时「天」「小时」都留空即采用该默认。
#
# 老板 2026-10-18 要求：发单不填到账时效时默认按 3 天算。这样既避免了
# 「档位留空 + 订单也没设」导致名额永不自动结算的空档，也让每张单都有
# 明确的到账承诺。默认值只在两端都为 None 时生效；显式填 0 天 0 小时
# 仍视为无意义输入被拒绝。
DEFAULT_PAYOUT_DELAY_DAYS = 3


class Order(Base):
    """
    Order model representing game boosting service requests.

    Workflow:
    1. Customer creates order (status: PENDING)
    2. Booster accepts order (status: LOCKED)
    3. Booster submits completion (status: DELIVERED)
    4. Customer confirms (status: COMPLETED) or auto-confirm after 72h
    5. If issues arise (status: DISPUTED)
    """

    __tablename__ = "orders"
    __table_args__ = (
        # 指定派单只允许 1 个名额：指定人与「唯一接单人」的语义绑定，
        # 数据库中同时兜底，防止绕过 API 的多名额指定组合。
        CheckConstraint(
            "designated_booster_id IS NULL OR max_claims = 1",
            name="ck_orders_designated_single_slot",
        ),
    )

    # Primary key
    id: Mapped[int] = mapped_column(
        primary_key=True,
        autoincrement=True,
        index=True,
    )

    # Foreign keys
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    booster_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    # 指定派单目标用户（可空）：发布时点名的接单人。不建 relationship：
    # 大厅列表高频轮询，避免每行额外 join user 表；展示用 brief 由
    # order_service.attach_designated_booster_briefs 按页批量回填。
    #
    # 注意：MySQL 8.0 不允许 CHECK 约束引用带 ON DELETE SET NULL 动作的
    # 外键列（错误 3823），而本表需要对 designated_booster_id 做表级 CHECK。
    # 因此外键使用 NO ACTION（默认行为）：应用层不做用户物理删除，
    # 停用走 is_active，指定单不会因删除被截断。
    designated_booster_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="NO ACTION"),
        nullable=True,
        index=True,
    )

    game_id: Mapped[int | None] = mapped_column(
        ForeignKey("games.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    service_id: Mapped[int | None] = mapped_column(
        ForeignKey("booster_services.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    # Game information
    game_name: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        index=True,
    )

    current_rank: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

    target_rank: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

    ai_tags: Mapped[dict[str, Any] | None] = mapped_column(
        JSON,
        nullable=True,
    )

    service_type: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
        index=True,
    )

    server: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
        index=True,
    )

    # Public order content
    title: Mapped[str | None] = mapped_column(String(200), nullable=True)
    intro: Mapped[str | None] = mapped_column(Text, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Pricing
    price_min: Mapped[Decimal | None] = mapped_column(Numeric(precision=10, scale=2), nullable=True)
    price_max: Mapped[Decimal | None] = mapped_column(Numeric(precision=10, scale=2), nullable=True)
    price: Mapped[Decimal] = mapped_column(
        Numeric(precision=10, scale=2),
        nullable=False,
    )

    # 用户发单附加信息
    # 老板联系 ID：仅发布人、管理员与已接单打手可见（序列化层控制）
    boss_contact: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 炸单赔偿金：打手接单时从其可用余额冻结，结算时返还/扣除
    compensation_amount: Mapped[Decimal | None] = mapped_column(
        Numeric(precision=10, scale=2), nullable=True
    )
    # 到账时效：天部分 0-30 + 小时部分 0-23（都为 null=采用默认 3 天；
    # 交付后到时自动结算）。见 DEFAULT_PAYOUT_DELAY_DAYS。
    payout_delay_days: Mapped[int | None] = mapped_column(nullable=True)
    payout_delay_hours: Mapped[int | None] = mapped_column(nullable=True)
    # 老板开关：开启后打手必须上传 ≥1 张完成截图才能提交结单申请
    require_delivery_image: Mapped[bool] = mapped_column(
        default=False, server_default="0", nullable=False
    )
    # 服务费费率（百分比，如 8.00 表示 8%）：仅管理员发布/编辑时可设；
    # null = 按平台默认费率（settings.COMMISSION_RATE）。打手结算入账 =
    # price × (1 - 有效费率)，平台抽成即不入账差额（与全局佣金同一语义）。
    service_fee_rate: Mapped[Decimal | None] = mapped_column(
        Numeric(precision=5, scale=2), nullable=True
    )
    # 接单最低保证金要求（老板 2026-12-11）：NULL = 不限制，与功能上线前的
    # 存量订单完全一致；填金额则只有 wallets.deposit_balance 不低于该值的
    # 打手能接本单。与 compensation_amount（炸单赔偿金）语义无关，且不受
    # 「保证金玩法」总开关影响——设了门槛就必须能拦人。
    min_deposit_required: Mapped[Decimal | None] = mapped_column(
        Numeric(precision=10, scale=2), nullable=True
    )

    # Dispatch controls (legacy status remains the workflow status)
    max_claims: Mapped[int] = mapped_column(default=1, server_default="1", nullable=False)
    claimed_count: Mapped[int] = mapped_column(default=0, server_default="0", nullable=False)
    claim_status: Mapped[ClaimStatus] = mapped_column(Enum(ClaimStatus, name="claim_status_enum", values_callable=lambda x: [e.value for e in x]), default=ClaimStatus.OPEN, server_default="OPEN", nullable=False, index=True)
    deadline: Mapped[datetime | None] = mapped_column(nullable=True)
    is_archived: Mapped[bool] = mapped_column(default=False, server_default="0", nullable=False, index=True)
    attachments: Mapped[list[Any] | None] = mapped_column(JSON, nullable=True)
    delivery_attachments: Mapped[list[Any] | None] = mapped_column(JSON, nullable=True)
    # 打手结束订单时提交的汇报说明（区别于老板备注 notes）
    delivery_note: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Order status
    status: Mapped[OrderStatus] = mapped_column(
        Enum(
            OrderStatus,
            name="order_status_enum",
            values_callable=lambda x: [e.value for e in x],
        ),
        default=OrderStatus.PENDING,
        nullable=False,
        index=True,
    )

    # 争议前状态快照：dispute_order 置 DISPUTED 前记住原状态，管理员撤销争议
    # （cancel_dispute）时据此恢复；无争议时为 NULL。
    pre_dispute_status: Mapped[OrderStatus | None] = mapped_column(
        Enum(
            OrderStatus,
            name="order_status_enum",
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=True,
    )

    # Detailed description provided by customer
    description_raw: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    # AI-generated structured description
    description_ai: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    # Game account credentials (encrypted in production)
    game_account: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
    )

    game_password: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
    )

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(
        default=func.now(),
        server_default=func.now(),
        nullable=False,
    )

    updated_at: Mapped[datetime] = mapped_column(
        default=func.now(),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    locked_at: Mapped[datetime | None] = mapped_column(
        nullable=True,
    )

    delivered_at: Mapped[datetime | None] = mapped_column(
        nullable=True,
    )

    completed_at: Mapped[datetime | None] = mapped_column(
        nullable=True,
    )

    # Cancel event timestamp for admin reporting. ``updated_at`` is not a safe
    # substitute: an order can be edited after cancellation by repair/admin
    # flows, which would move it into the wrong reporting period.
    cancelled_at: Mapped[datetime | None] = mapped_column(
        nullable=True,
        index=True,
    )

    payment_status: Mapped[PaymentStatus] = mapped_column(
        Enum(
            PaymentStatus,
            name="payment_status_enum",
            values_callable=lambda x: [e.value for e in x],
        ),
        default=PaymentStatus.UNPAID,
        server_default="UNPAID",
        nullable=False,
        index=True,
    )

    paid_at: Mapped[datetime | None] = mapped_column(
        nullable=True,
    )

    # Additional metadata
    priority: Mapped[int] = mapped_column(
        default=0,
        nullable=False,
    )

    notes: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    # Relationships
    user: Mapped["User"] = relationship(
        "User",
        back_populates="orders_as_customer",
        foreign_keys=[user_id],
        lazy="joined",
    )

    booster: Mapped[Optional["User"]] = relationship(
        "User",
        back_populates="orders_as_booster",
        foreign_keys=[booster_id],
        lazy="joined",
    )

    game: Mapped[Optional["Game"]] = relationship(
        "Game",
        lazy="joined",
    )

    booster_service: Mapped[Optional["BoosterService"]] = relationship(
        "BoosterService",
        lazy="joined",
    )

    def __repr__(self) -> str:
        return (
            f"<Order(id={self.id}, game={self.game_name!r}, "
            f"status={self.status.value}, price={self.price})>"
        )

    @property
    def is_assignable(self) -> bool:
        """Check if order can be assigned to a booster."""
        return (self.status == OrderStatus.PENDING and self.claim_status == ClaimStatus.OPEN
                and not self.is_archived and self.claimed_count < self.max_claims)

    @property
    def is_deliverable(self) -> bool:
        """Check if booster can submit completion."""
        return self.status == OrderStatus.LOCKED and self.booster_id is not None

    @property
    def is_confirmable(self) -> bool:
        """Check if customer can confirm completion."""
        return self.status == OrderStatus.DELIVERED

    @property
    def escrow_amount(self) -> Decimal | None:
        """发布人托管总额：非管理员发布时 = price × max_claims，管理员发布（平台单）无托管。"""
        publisher = self.user
        if publisher is None or publisher.role == UserRole.ADMIN:
            return None
        return Decimal(str(self.price)) * int(self.max_claims)


class OrderClaim(Base):
    """A booster claim (名额), retained separately so multi-claim orders remain auditable.

    Each claim walks its own lifecycle CLAIMED -> DELIVERED -> SETTLED; rejected
    delivery submissions return to CLAIMED and retain the last rejection reason.
    The order itself completes once every claim is settled and the quota is
    exhausted (or claiming was closed).
    """
    __tablename__ = "order_claims"
    __table_args__ = (UniqueConstraint("order_id", "booster_id", name="uq_order_claim_booster"),)
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, index=True)
    booster_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    # 接单时的打手标签快照：普通列而非 FK，标签停用/删除后旧名额仍能展示
    # 接单当时的名称/颜色/分组。仅 accept_order 写入；功能上线前的老数据
    # 为 NULL，展示层回退到 users.booster_tag_id 的实时标签。
    booster_tag_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    booster_tag_name: Mapped[str | None] = mapped_column(String(30), nullable=True)
    booster_tag_color: Mapped[str | None] = mapped_column(String(16), nullable=True)
    booster_tag_group_name: Mapped[str | None] = mapped_column(String(50), nullable=True)
    status: Mapped[ClaimLifecycleStatus] = mapped_column(
        Enum(
            ClaimLifecycleStatus,
            name="claim_lifecycle_enum",
            values_callable=lambda x: [e.value for e in x],
        ),
        default=ClaimLifecycleStatus.CLAIMED,
        server_default="CLAIMED",
        nullable=False,
        index=True,
    )
    delivery_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    delivery_attachments: Mapped[list[Any] | None] = mapped_column(JSON, nullable=True)
    delivery_rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    delivery_rejected_at: Mapped[datetime | None] = mapped_column(nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(nullable=True)
    # 老板审核通过时间。保证金模式选择「通过后计时」时，审核通过只记录时间，
    # 由调度器在 approved_at + 档位结账时效 到期后完成结算。
    approved_at: Mapped[datetime | None] = mapped_column(nullable=True)
    # AFTER_APPROVAL 审核时固定的到账金额条款；为空表示迁移前的 legacy claim。
    # 未结算期间若打手充值升级，结算小时数与到期时间会按新档位缩短，
    # 但 approved_* 金额/扣款/备注仍保持审核结果不变。
    approved_payout_amount: Mapped[Decimal | None] = mapped_column(
        Numeric(precision=12, scale=2), nullable=True
    )
    approved_deduction: Mapped[Decimal | None] = mapped_column(
        Numeric(precision=12, scale=2), nullable=True
    )
    approved_note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    settlement_mode_snapshot: Mapped[str | None] = mapped_column(String(20), nullable=True)
    settle_hours_snapshot: Mapped[int | None] = mapped_column(nullable=True)
    settlement_due_at: Mapped[datetime | None] = mapped_column(nullable=True)
    # 取消协商挂起/订单争议期间暂停该名额的到账倒计时：调度器只结算
    # settlement_paused=False 的 DELIVERED 名额；处理完（协商拒绝/同意、
    # 争议撤销）后置回 False 恢复计时。
    settlement_paused: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0", nullable=False
    )
    settled_at: Mapped[datetime | None] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=func.now(), server_default=func.now(), nullable=False)
