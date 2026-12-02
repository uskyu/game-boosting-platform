"""
Wallet and withdrawal schemas module.
Pydantic models for wallet / withdrawal API request and response validation.
"""

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator

from app.core.money import is_whole_yuan
from app.models.wallet import WalletTransactionType
from app.models.withdrawal import WithdrawalChannel, WithdrawalStatus
from app.models.withdrawal_rule import WithdrawalRefreshMode
from app.schemas.serializers import serialize_datetime_utc

# =============================================================================
# WALLET SCHEMAS
# =============================================================================


class WalletResponse(BaseModel):
    """Summary of the current user's wallet balances."""

    available_balance: Decimal = Field(description="可用余额")
    frozen_balance: Decimal = Field(description="冻结余额")
    deposit_balance: Decimal = Field(
        default=Decimal("0.00"),
        description="保证金余额（由可用余额转入并冻结，不可消费/提现）",
    )
    total_income: Decimal = Field(description="累计收入")
    total_withdrawn: Decimal = Field(description="累计已提现")

    model_config = ConfigDict(from_attributes=True)


class WalletTransactionResponse(BaseModel):
    """Single wallet ledger entry."""

    id: int = Field(description="流水ID")
    type: WalletTransactionType = Field(description="流水类型")
    amount: Decimal = Field(description="变动金额（入账为正、扣减为负）")
    balance_before: Decimal = Field(description="变动前可用余额")
    balance_after: Decimal = Field(description="变动后可用余额")
    order_id: int | None = Field(default=None, description="关联订单ID")
    withdrawal_id: int | None = Field(default=None, description="关联提现ID")
    remark: str | None = Field(default=None, description="备注")
    created_at: datetime = Field(description="创建时间")

    @field_serializer("created_at")
    def serialize_dt(self, value: datetime | None) -> str | None:
        return serialize_datetime_utc(value)

    model_config = ConfigDict(from_attributes=True)


class WalletTransactionListResponse(BaseModel):
    """Paginated wallet ledger entries."""

    items: list[WalletTransactionResponse] = Field(description="流水列表")
    total: int = Field(description="总数量")
    page: int = Field(description="当前页码")
    page_size: int = Field(description="每页数量")
    pages: int = Field(description="总页数")


# =============================================================================
# WITHDRAWAL SCHEMAS
# =============================================================================


class WithdrawalCreateRequest(BaseModel):
    """Request body for creating a withdrawal."""

    amount: Decimal = Field(
        ...,
        ge=1,
        description="提现金额（元），需为整数，最低 1 元",
        examples=[100.00],
    )

    @field_validator("amount")
    @classmethod
    def _amount_must_be_whole_yuan(cls, value: Decimal) -> Decimal:
        if not is_whole_yuan(value):
            raise ValueError("提现金额必须为整数（元）")
        return value

    channel: WithdrawalChannel = Field(
        ...,
        description="收款渠道: ALIPAY / WECHAT（BANK 已下线，提交会被拒绝）",
    )

    account_name: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="收款人姓名",
    )

    account_no: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="收款账号（支付宝/微信/银行卡号）",
    )

    qrcode_url: str | None = Field(
        default=None,
        max_length=255,
        description="收款二维码图片 URL（须为当前用户 /uploads/withdrawals/{user_id}/ 下的路径）",
    )


class WithdrawalQrcodeUploadResponse(BaseModel):
    """Uploaded withdrawal QR code metadata."""

    url: str = Field(description="二维码图片 URL")
    name: str = Field(description="原始文件名")
    size: int = Field(description="文件大小（字节）")
    content_type: str = Field(description="图片 MIME 类型")


class WithdrawalQuotaResponse(BaseModel):
    """当前用户的提现机会状态（按后台配置的刷新规则实时计算）。"""

    available: bool = Field(description="当前是否有提现机会")
    mode: WithdrawalRefreshMode = Field(description="当前生效的刷新模式")
    interval_hours: int = Field(
        description="每隔多少小时刷新一次（模式 A 生效，模式 B 下仍返回后台配置值）"
    )
    next_refresh_at: datetime | None = Field(
        default=None,
        description="下次恢复机会的时间（UTC）；模式 A 且当前有机会时为 null（取决于何时提现）",
    )
    withdrawal_fee_rate: Decimal = Field(
        default=Decimal("0.00"),
        description="当前提现手续费率（百分比，如 5.00 表示 5%）",
    )

    @field_serializer("next_refresh_at")
    def serialize_dt(self, value: datetime | None) -> str | None:
        return serialize_datetime_utc(value)


class WithdrawalResponse(BaseModel):
    """Single withdrawal request record."""

    id: int = Field(description="提现ID")
    user_id: int = Field(description="申请用户ID")
    amount: Decimal = Field(description="提现金额")
    fee_rate: Decimal = Field(
        default=Decimal("0.00"), description="提现手续费率（百分比快照）"
    )
    fee_amount: Decimal = Field(
        default=Decimal("0.00"), description="提现手续费金额"
    )
    net_amount: Decimal = Field(
        default=Decimal("0.00"), description="实际到账金额（申请金额 - 手续费）"
    )
    channel: WithdrawalChannel = Field(description="收款渠道")
    account_name: str = Field(description="收款人姓名")
    account_no: str = Field(description="收款账号")
    qrcode_url: str | None = Field(default=None, description="收款二维码图片 URL")
    status: WithdrawalStatus = Field(description="状态")
    reject_reason: str | None = Field(default=None, description="驳回原因")
    payment_reference: str | None = Field(default=None, description="打款凭证号")
    reviewed_by: int | None = Field(default=None, description="审核管理员ID")
    reviewed_at: datetime | None = Field(default=None, description="审核时间")
    paid_by: int | None = Field(default=None, description="打款管理员ID")
    paid_at: datetime | None = Field(default=None, description="打款时间")
    created_at: datetime = Field(description="申请时间")
    updated_at: datetime = Field(description="更新时间")

    @field_serializer("reviewed_at", "paid_at", "created_at", "updated_at")
    def serialize_dt(self, value: datetime | None) -> str | None:
        return serialize_datetime_utc(value)

    model_config = ConfigDict(from_attributes=True)


class WithdrawalListResponse(BaseModel):
    """Paginated withdrawal requests."""

    items: list[WithdrawalResponse] = Field(description="提现列表")
    total: int = Field(description="总数量")
    page: int = Field(description="当前页码")
    page_size: int = Field(description="每页数量")
    pages: int = Field(description="总页数")


class AdminWithdrawalResponse(WithdrawalResponse):
    """Withdrawal record enriched with applicant info for admin views."""

    username: str | None = Field(default=None, description="申请人用户名")
    user_email: str | None = Field(default=None, description="申请人邮箱")


class AdminWithdrawalListResponse(BaseModel):
    """Paginated withdrawal requests for admin views."""

    items: list[AdminWithdrawalResponse] = Field(description="提现列表")
    total: int = Field(description="总数量")
    page: int = Field(description="当前页码")
    page_size: int = Field(description="每页数量")
    pages: int = Field(description="总页数")
