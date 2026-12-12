"""
Order schemas module.
Pydantic models for order-related API request/response validation.
"""

from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_serializer, field_validator, model_validator

from app.core.money import resolve_service_fee_rate
from app.models.order import DEFAULT_PAYOUT_DELAY_DAYS, PaymentStatus, ClaimStatus
from app.models.order_cancel_request import OrderCancelRequestStatus
from app.schemas.booster_tag import BoosterTagBrief
from app.schemas.serializers import serialize_datetime_utc
from app.services.html_sanitizer import sanitize_note_html

_FEE_CENT = Decimal("0.01")


class OrderAttachment(BaseModel):
    """Safe metadata for an order image attachment."""

    url: str = Field(min_length=1, max_length=500)
    name: str = Field(min_length=1, max_length=255)
    size: int = Field(ge=1, le=10 * 1024 * 1024)
    content_type: str = Field(pattern=r"^image/(png|jpeg|webp)$")

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        # Attachments are served by our static /uploads mount; never accept
        # absolute URLs, schemes, or path traversal in persisted JSON.
        if not value.startswith("/uploads/orders/"):
            raise ValueError("附件 URL 必须是 /uploads/orders/ 下的相对路径")
        path = value[len("/uploads/orders/"):]
        if not path or any(part in {"", ".", ".."} for part in path.split("/")):
            raise ValueError("附件 URL 无效")
        return value


AttachmentList = list[OrderAttachment]


def validate_attachments(value: AttachmentList | None) -> AttachmentList | None:
    if value is not None and len(value) > 5:
        raise ValueError("订单最多上传5张图片")
    return value


class OrderDeliveryAttachment(BaseModel):
    """Safe metadata for a delivery proof image."""

    url: str = Field(min_length=1, max_length=500)
    name: str = Field(min_length=1, max_length=255)
    size: int = Field(ge=1, le=10 * 1024 * 1024)
    content_type: str = Field(pattern=r"^image/(png|jpeg|webp)$")

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        if not value.startswith("/uploads/deliveries/"):
            raise ValueError("交付附件 URL 必须是 /uploads/deliveries/ 下的相对路径")
        path = value[len("/uploads/deliveries/"):]
        if not path or any(part in {"", ".", ".."} for part in path.split("/")):
            raise ValueError("交付附件 URL 无效")
        return value


DeliveryAttachmentList = list[OrderDeliveryAttachment]


class OrderDeliveryAttachmentsResponse(BaseModel):
    """Current delivery-proof attachments after a delete operation."""

    delivery_attachments: DeliveryAttachmentList = Field(default_factory=list, max_length=5)


def validate_delivery_attachments(value: DeliveryAttachmentList | None) -> DeliveryAttachmentList | None:
    if value is not None and len(value) > 5:
        raise ValueError("每单最多上传5张交付附件")
    return value

# =============================================================================
# INPUT SCHEMAS (Request Bodies)
# =============================================================================

class OrderAnalyzeRequest(BaseModel):
    """Schema for analyzing order requirements via AI."""

    description: str = Field(
        ...,
        min_length=5,
        max_length=2000,
        description="用户需求描述",
        examples=["王者荣耀，当前钻石段位，想上王者，预算500元，微信区"],
    )


class OrderCreate(BaseModel):
    """Schema for creating a new order after AI analysis."""

    game_id: int | None = Field(
        default=None,
        ge=1,
        description="游戏ID",
        examples=[1],
    )

    game_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
        description="游戏名称",
        examples=["王者荣耀", "英雄联盟", "和平精英"],
    )

    current_rank: str | None = Field(
        default=None,
        min_length=1,
        max_length=50,
        description="当前段位",
        examples=["钻石", "黄金", "铂金"],
    )

    target_rank: str | None = Field(
        default=None,
        min_length=1,
        max_length=50,
        description="目标段位",
        examples=["王者", "星耀", "大师"],
    )

    # 老板 2026-10-19 拍板：标题必填、需求描述可选。
    #
    # 之前两者是反的（标题可选、描述必填），发单页大量出现没有标题的订单，
    # 派单列表和大厅卡片只能拿游戏名凑；描述反而常被随手填个「1」应付。
    # 后端在这一层强制，前端置灰只是体验层，不能只靠它。
    title: str = Field(
        min_length=1,
        max_length=200,
        description="订单标题（必填）",
        examples=["三角洲烽火地带上分单"],
    )

    intro: str | None = Field(default=None, max_length=5000, description="订单简介")
    description: str | None = Field(default=None, max_length=5000, description="简介别名")

    price_min: Decimal | None = Field(default=None, gt=0, le=100000)
    price_max: Decimal | None = Field(default=None, gt=0, le=100000)
    price: Decimal = Field(
        ...,
        gt=0,
        le=100000,
        description="订单价格",
        examples=[500.00, 1000.00],
    )

    description_raw: str | None = Field(default=None, max_length=2000, description="原始需求描述")
    max_claims: int = Field(default=1, ge=1, le=100)
    # 指定派单（v1）：点名一个接单人，且必须只有 1 个名额。
    designated_booster_id: int | None = Field(
        default=None,
        ge=1,
        description="指定接单用户ID（仅支持 1 个接单名额）",
    )
    deadline: datetime | None = None
    attachments: AttachmentList | None = Field(default=None, max_length=5)

    # 老板 2026-10-05 拍板：发布订单必填老板ID（打手接单后凭此添加老板好友）
    boss_contact: str = Field(
        min_length=1,
        max_length=64,
        description="老板联系 ID（必填，仅发布人、管理员与已接单打手可见）",
    )
    compensation_amount: Decimal | None = Field(
        default=None,
        gt=0,
        le=100000,
        description="炸单赔偿金（可选）：打手接单时冻结，结算时返还/扣除",
    )
    payout_delay_days: int | None = Field(
        default=None,
        ge=0,
        le=30,
        description="到账时效天部分（0-30，0 表示仅用小时部分）：打手交付后到时自动结算",
    )
    payout_delay_hours: int | None = Field(
        default=None,
        ge=0,
        le=23,
        description="到账时效小时部分（0-23）：打手交付后到时自动结算",
    )
    # 老板开关：必须上传完成截图才能申请结单
    require_delivery_image: bool = Field(
        default=False,
        description="开启后打手必须先上传 ≥1 张完成截图才能提交结单申请",
    )
    # 老板 2026-12-11：可选「最低保证金要求」。不传 / null = 不限制，与功能
    # 上线前的存量订单行为完全一致；填金额则只有钱包保证金不低于该值的打手
    # 能接本单（订单仍在大厅可见，但不满足者不能接）。
    min_deposit_required: Decimal | None = Field(
        default=None,
        gt=0,
        le=100000,
        description="接单最低保证金要求（元）：留空/不传=不限制",
    )
    # 服务费费率（百分比，如 8 表示 8%）：仅管理员发布时可设置；
    # 不传 / null = 按平台默认费率（settings.COMMISSION_RATE）
    service_fee_rate: Decimal | None = Field(
        default=None,
        ge=0,
        le=100,
        description="服务费费率（百分比，如 8 表示 8%）：仅管理员可设置，不设置按平台默认费率",
    )
    # 服务费开关（三态）：不传=沿用旧契约（仅按 rate 判断）；
    # 开启后按 service_fee_rate（手填）或后台全局服务费收取；
    # 显式 false = 本单不收服务费
    service_fee_enabled: bool | None = Field(
        default=None,
        description="是否开启服务费；开启+不填费率=按后台全局服务费，关闭=不收取",
    )

    description_ai: str | None = Field(
        default=None,
        max_length=2000,
        description="AI处理后的描述",
    )

    ai_tags: dict[str, Any] | None = Field(
        default=None,
        description="AI 提取的结构化标签",
    )

    game_account: str | None = Field(
        default=None,
        max_length=255,
        description="游戏账号",
    )

    game_password: str | None = Field(
        default=None,
        max_length=100,
        description="游戏密码",
    )

    server: str | None = Field(
        default=None,
        max_length=50,
        description="游戏区服",
        examples=["微信区", "QQ区", "艾欧尼亚"],
    )

    service_type: str | None = Field(
        default=None,
        max_length=100,
        description="服务类型",
        examples=["代练上分", "陪玩", "教学"],
    )

    role: str | None = Field(
        default=None,
        max_length=50,
        description="游戏位置/角色",
        examples=["中单", "打野", "射手"],
    )

    priority: int = Field(
        default=0,
        ge=0,
        le=10,
        description="优先级",
    )

    notes: Annotated[str | None, AfterValidator(sanitize_note_html)] = Field(
        default=None,
        max_length=1000,
        description="备注信息（支持HTML，保存时与公告同样清洗）",
    )

    @field_validator("price", mode="before")
    @classmethod
    def parse_price(cls, v):
        """Convert string price to Decimal."""
        if isinstance(v, str):
            # Remove currency symbols
            v = v.replace("¥", "").replace("元", "").replace(",", "").strip()
        return Decimal(str(v))

    @field_validator("boss_contact")
    @classmethod
    def boss_contact_not_blank(cls, value: str) -> str:
        """纯空白视同未填；返回去空白后的值，避免「 」这种脏数据入库。"""
        if not value.strip():
            raise ValueError("请填写老板ID")
        return value.strip()

    @field_validator("title")
    @classmethod
    def title_not_blank(cls, value: str) -> str:
        """标题必填（2026-10-19 老板拍板）：空串 / 纯空白都算没填。

        ``min_length=1`` 拦不住纯空格，这里补一道并去掉首尾空白，
        避免「 」这种看起来有标题、实际渲染为空的脏数据。
        """
        if not value.strip():
            raise ValueError("请填写订单标题")
        return value.strip()

    @model_validator(mode="after")
    def validate_price_range(self) -> "OrderCreate":
        if self.price_min is not None and self.price_max is not None and self.price_min > self.price_max:
            raise ValueError("price_min 不能大于 price_max")
        return self

    @model_validator(mode="after")
    def validate_payout_delay(self) -> "OrderCreate":
        days = self.payout_delay_days if self.payout_delay_days is not None else None
        hours = self.payout_delay_hours if self.payout_delay_hours is not None else None
        # 天与小时都留空 → 采用默认到账时效（老板 2026-10-18：不填按 3 天算）。
        # 这样订单总有明确到账承诺，不会落到「档位留空 + 订单也没设 = 永不自动结算」。
        if days is None and hours is None:
            self.payout_delay_days = DEFAULT_PAYOUT_DELAY_DAYS
            self.payout_delay_hours = 0
            return self
        # 显式 0 天 0 小时 = 无意义，拒绝
        if days == 0 and hours == 0:
            raise ValueError(
                f"到账时效不能同时为 0 天 0 小时（不填按默认 {DEFAULT_PAYOUT_DELAY_DAYS} 天）"
            )
        return self

    @model_validator(mode="after")
    def validate_game_reference(self) -> "OrderCreate":
        if self.game_id is None and not self.game_name:
            raise ValueError("game_id 和 game_name 至少需要提供一个")
        return self

    @model_validator(mode="after")
    def validate_designated_single_slot(self) -> "OrderCreate":
        """指定派单是「单人单」语义：指定人与多名额互斥。"""
        if self.designated_booster_id is not None and self.max_claims != 1:
            raise ValueError("指定派单只能设置 1 个接单名额")
        return self


class OrderUpdate(BaseModel):
    """Schema for updating an existing order."""

    title: str | None = Field(default=None, max_length=200)
    intro: str | None = Field(default=None, max_length=5000)
    description: str | None = Field(default=None, max_length=5000)
    price_min: Decimal | None = Field(default=None, gt=0, le=100000)
    price_max: Decimal | None = Field(default=None, gt=0, le=100000)
    max_claims: int | None = Field(default=None, ge=1, le=100)
    deadline: datetime | None = None
    attachments: AttachmentList | None = Field(default=None, max_length=5)
    game_name: str | None = Field(default=None, max_length=100)
    game_id: int | None = Field(default=None, ge=1)
    current_rank: str | None = Field(default=None, max_length=50)
    target_rank: str | None = Field(default=None, max_length=50)
    price: Decimal | None = Field(default=None, gt=0, le=100000)
    description_raw: str | None = Field(default=None, max_length=2000)
    description_ai: str | None = Field(default=None, max_length=2000)
    ai_tags: dict[str, Any] | None = None
    game_account: str | None = Field(default=None, max_length=255)
    game_password: str | None = Field(default=None, max_length=100)
    service_type: str | None = Field(default=None, max_length=100)
    server: str | None = Field(default=None, max_length=100)
    priority: int | None = Field(default=None, ge=0, le=10)
    notes: Annotated[str | None, AfterValidator(sanitize_note_html)] = Field(
        default=None, max_length=1000
    )
    payout_delay_days: int | None = Field(
        default=None,
        ge=0,
        le=30,
        description="到账时效天部分（0-30，0 表示仅用小时部分）",
    )
    payout_delay_hours: int | None = Field(
        default=None,
        ge=0,
        le=23,
        description="到账时效小时部分（0-23）",
    )
    require_delivery_image: bool | None = Field(
        default=None,
        description="开启/关闭“必须上传完成截图才能申请结单”；不传保持不变",
    )
    # 显式传 null = 清除门槛（恢复不限制）；不传该字段 = 保持原值。
    min_deposit_required: Decimal | None = Field(
        default=None,
        ge=0,
        le=100000,
        description="接单最低保证金要求（元）：不传保持不变，传 null 或不大于 0 表示取消限制",
    )
    service_fee_rate: Decimal | None = Field(
        default=None,
        ge=0,
        le=100,
        description="服务费费率（百分比，如 8 表示 8%）：仅管理员可修改，不传保持不变",
    )
    service_fee_enabled: bool | None = Field(
        default=None,
        description="服务费开关：不传保持不变；开启+不传费率=按当前全局服务费，关闭=不收取",
    )

    @model_validator(mode="after")
    def validate_payout_delay(self) -> "OrderUpdate":
        # 部分更新：仅当两项都被显式传入时才做组合校验，避免误杀单字段更新
        if "payout_delay_days" in self.model_fields_set and "payout_delay_hours" in self.model_fields_set:
            days = self.payout_delay_days
            hours = self.payout_delay_hours
            # 两项都显式清空 → 与发布同口径，回落到默认到账时效（3 天），
            # 避免编辑后出现「两边都没设 = 永不自动结算」的空档。
            if days is None and hours is None:
                self.payout_delay_days = DEFAULT_PAYOUT_DELAY_DAYS
                self.payout_delay_hours = 0
                return self
            if (days or 0) <= 0 and (hours or 0) <= 0:
                raise ValueError(
                    f"到账时效需至少设置天数或小时数中的一项（不填按默认 {DEFAULT_PAYOUT_DELAY_DAYS} 天）"
                )
        return self


class OrderAcceptRequest(BaseModel):
    """打手接单时可选携带的图形验证码。

    后台开启「接单需要验证码」时两个字段都必须提供；关闭时请求可以完全不带
    body（保持旧契约）。``extra="forbid"`` 防止前端误传字段却被静默忽略。
    """

    captcha_id: str | None = Field(default=None, max_length=64, description="验证码ID")
    captcha_code: str | None = Field(default=None, max_length=10, description="验证码字符")

    model_config = ConfigDict(extra="forbid")


class ClaimControlRequest(BaseModel):
    """Administrator dispatch control command."""
    action: str = Field(pattern="^(pause|resume|close|archive)$")


class OrderDeliverRequest(BaseModel):
    """打手结束订单时提交的汇报说明。"""

    delivery_note: str | None = Field(default=None, max_length=2000)
    # 兼容旧客户端同时上报的 notes 字段，取 delivery_note 优先
    notes: str | None = Field(default=None, max_length=2000)


class OrderConfirmRequest(BaseModel):
    """老板确认完成时的打款参数。

    amount 缺省表示审核通过、按订单全额结算；
    传入金额表示部分到账（0 <= amount <= 订单价格，0 表示 0 元打款）。
    note 为打款备注，随钱包流水留存。
    """

    amount: Decimal | None = Field(default=None, ge=0)
    note: str | None = Field(default=None, max_length=500)


class ClaimReviewRequest(BaseModel):
    """管理员审核某个名额（claim）交付记录的请求体。"""

    action: str = Field(default="approve", pattern="^(approve|reject)$", description="审核动作：approve 通过，reject 驳回")
    amount: Decimal | None = Field(
        default=None,
        ge=0,
        description="打款金额；缺省按订单全额结算（扣除佣金），0 表示 0 元打款",
    )
    note: str | None = Field(default=None, max_length=500, description="打款备注")
    deduction: Decimal | None = Field(
        default=None,
        ge=0,
        description="炸单赔偿扣除金额（0 ~ compensation_amount，缺省 0 不扣除）",
    )
    reason: str | None = Field(
        default=None,
        max_length=500,
        description="驳回原因；action=reject 时必填，至少 3 个字符",
    )

    @model_validator(mode="after")
    def validate_rejection_reason(self) -> "ClaimReviewRequest":
        if self.reason is not None:
            self.reason = self.reason.strip()
        if self.action == "reject" and (self.reason is None or len(self.reason) < 3):
            raise ValueError("驳回原因至少需要 3 个字符")
        return self


class CreateOrderCancelRequest(BaseModel):
    """发单员或该名额打手提出双边取消申请。"""

    claim_id: int = Field(ge=1, description="本次协商取消的接单名额 ID")
    reason: str = Field(..., min_length=3, max_length=500, description="取消原因（至少 3 个字）")
    compensation_amount: Decimal = Field(
        default=Decimal("0.00"),
        ge=0,
        description=(
            "从该打手处扣除并补偿发单员的金额；默认 0。"
            "按冻结的炸单赔偿金→可用余额→保证金顺序扣，无押金打手也可参与。"
        ),
    )

    @field_validator("reason")
    @classmethod
    def normalize_cancel_reason(cls, value: str) -> str:
        reason = value.strip()
        if len(reason) < 3:
            raise ValueError("取消原因至少 3 个字")
        return reason


class DecideOrderCancelRequest(BaseModel):
    """接收方同意或拒绝某个名额的取消申请。"""

    action: Literal["approve", "reject"]
    decision_reason: str | None = Field(default=None, max_length=500)

    @field_validator("decision_reason")
    @classmethod
    def normalize_decision_reason(cls, value: str | None) -> str | None:
        if value is None:
            return None
        reason = value.strip()
        return reason or None


class OrderCancelRequestItem(BaseModel):
    id: int
    order_id: int
    claim_id: int
    requester_id: int
    recipient_id: int
    requester_role: Literal["PUBLISHER", "BOOSTER"]
    requester_name: str
    recipient_name: str
    booster_id: int
    booster_username: str
    reason: str
    compensation_amount: Decimal
    status: OrderCancelRequestStatus
    decision_reason: str | None = None
    created_at: datetime
    resolved_at: datetime | None = None

    @field_serializer("created_at", "resolved_at")
    def serialize_cancel_request_datetime(self, value: datetime | None) -> str | None:
        return serialize_datetime_utc(value)


class OrderCancelRequestListResponse(BaseModel):
    items: list[OrderCancelRequestItem]


# =============================================================================
# OUTPUT SCHEMAS (Response Bodies)
# =============================================================================

class AIAnalysisResponse(BaseModel):
    """Schema for AI analysis result."""

    game_id: int | None = Field(default=None, description="游戏ID")
    game_name: str | None = Field(default=None, description="游戏名称")
    current_rank: str | None = Field(default=None, description="当前段位")
    target_rank: str | None = Field(default=None, description="目标段位")
    price: float | None = Field(default=None, description="预算金额")
    role: str | None = Field(default=None, description="游戏位置")
    server: str | None = Field(default=None, description="游戏区服")
    service_type: str | None = Field(default=None, description="服务类型")
    ai_tags: dict[str, Any] | None = Field(default=None, description="结构化标签")
    is_risky: bool = Field(default=False, description="是否包含违规内容")

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "game_id": 1,
                "game_name": "王者荣耀",
                "current_rank": "钻石",
                "target_rank": "王者",
                "price": 500.0,
                "role": "中单",
                "server": "微信区",
                "service_type": "代练上分",
                "ai_tags": {
                    "game_id": 1,
                    "server": "微信区",
                    "service_type": "代练上分",
                    "detail": {
                        "current_rank": "钻石",
                        "target_rank": "王者",
                        "role": "中单",
                        "requirements": [],
                    },
                },
                "is_risky": False,
            }
        }
    )


class UserBrief(BaseModel):
    """Brief user information for embedding in responses."""

    id: int
    username: str
    email: str
    role: str | None = Field(default=None, description="发布人角色：ADMIN=管理员发布，USER=用户发布")

    model_config = ConfigDict(from_attributes=True)


class DesignatedBoosterBrief(BaseModel):
    """指定派单目标用户的展示信息。

    只暴露 id/用户名/头像：大厅与详情都会下发该字段，绝不包含登录邮箱。
    """

    id: int
    username: str
    avatar_url: str | None = Field(default=None, description="头像地址")

    model_config = ConfigDict(from_attributes=True)


class OrderResponse(BaseModel):
    """Complete order response schema."""

    id: int = Field(description="订单ID")
    title: str | None = None
    intro: str | None = None
    description: str | None = None
    price_min: Decimal | None = None
    price_max: Decimal | None = None
    max_claims: int = 1
    claimed_count: int = 0
    claim_status: ClaimStatus = ClaimStatus.OPEN
    deadline: datetime | None = None
    is_archived: bool = False
    attachments: AttachmentList | None = Field(default=None, max_length=5)
    delivery_attachments: DeliveryAttachmentList | None = Field(default=None, max_length=5)
    delivery_note: str | None = Field(default=None, max_length=2000, description="打手结束订单时提交的汇报说明")
    user_id: int = Field(description="用户ID")
    booster_id: int | None = Field(default=None, description="代练ID")
    designated_booster_id: int | None = Field(
        default=None, description="指定接单用户ID（指定派单；未指定为 null）"
    )
    game_id: int | None = Field(default=None, description="游戏ID")
    service_id: int | None = Field(default=None, description="服务ID")
    game_name: str = Field(description="游戏名称")
    current_rank: str = Field(description="当前段位")
    target_rank: str = Field(description="目标段位")
    price: Decimal = Field(description="订单价格")
    status: str = Field(description="订单状态")
    description_raw: str | None = Field(default=None, description="原始描述")
    description_ai: str | None = Field(default=None, description="AI描述")
    ai_tags: dict[str, Any] | None = Field(default=None, description="AI标签")
    game_account: str | None = Field(default=None, description="游戏账号")
    service_type: str | None = Field(default=None, description="服务类型")
    server: str | None = Field(default=None, description="游戏区服")
    priority: int = Field(description="优先级")
    notes: str | None = Field(
        default=None, description="备注（返回前已按公告同套规则清洗的安全HTML）"
    )
    created_at: datetime = Field(description="创建时间")
    updated_at: datetime = Field(description="更新时间")
    locked_at: datetime | None = Field(default=None, description="锁定时间")
    delivered_at: datetime | None = Field(default=None, description="交付时间")
    completed_at: datetime | None = Field(default=None, description="完成时间")

    # 保证金接单闸门（按查看者的保证金档位计算；保证金模式关闭时为 None）
    accept_wait_seconds: int | None = Field(
        default=None, description="查看者接该单需等待的秒数（由保证金档位决定）"
    )
    accept_available_at: datetime | None = Field(
        default=None, description="查看者可以接单的时间点（发布后 + 等待秒数）"
    )
    # 发单人黑名单：查看者被该订单发布人拉黑时为 True（仍可见订单，但不能接单）。
    accept_blocked: bool = Field(
        default=False, description="查看者是否被该发布人拉黑（被拉黑时不能接单）"
    )
    accept_blocked_reason: str | None = Field(
        default=None, description="被拉黑时的固定用户文案（不暴露发单人备注）"
    )
    # WS 新单卡片兜底：卡片按查看者档位补算前先标记为「等待时间未计算」，
    # 前端据此显示「加载中」而不是「无需等待」。列表/详情接口恒为 False。
    accept_window_pending: bool = Field(
        default=False, description="接单等待时间是否尚未计算（WS 基础卡片专用）"
    )
    # 接单图形验证码：由后台「接单需要验证码」开关决定，仅订单详情接口回填；
    # 列表接口保持默认 False，避免为每页订单多查一次设置。
    accept_captcha_required: bool = Field(
        default=False, description="接当前订单是否需要图形验证码（由服务端后台开关决定）"
    )

    payment_status: str = Field(default=PaymentStatus.UNPAID.value, description="支付状态")
    paid_at: datetime | None = Field(default=None, description="支付时间")

    # 用户发单附加信息
    boss_contact: str | None = Field(
        default=None,
        description="老板联系 ID（仅发布人、管理员与已接单打手可见，其余视角返回 null）",
    )
    compensation_amount: Decimal | None = Field(
        default=None,
        description="炸单赔偿金（打手接单时冻结，结算时返还/扣除）",
    )
    payout_delay_days: int | None = Field(
        default=None,
        description="到账时效天部分（0-30）：交付后到时自动结算",
    )
    payout_delay_hours: int | None = Field(
        default=None,
        description="到账时效小时部分（0-23）：交付后到时自动结算",
    )
    require_delivery_image: bool = Field(
        default=False,
        description="是否要求上传完成截图后才能申请结单",
    )
    # 接单最低保证金要求（NULL = 不限制）。大厅卡片据此显示「需有 N 保证金」。
    min_deposit_required: Decimal | None = Field(
        default=None, description="接单最低保证金要求（元）：NULL=不限制"
    )
    # 服务费（逐单费率优先，未设置回退平台全局 COMMISSION_RATE）
    service_fee_rate: Decimal | None = Field(
        default=None,
        description="本单有效服务费费率（百分比，如 8.00 表示 8%）",
    )
    service_fee_amount: Decimal | None = Field(
        default=None,
        description="服务费金额 = 订单金额 × 有效费率（分位四舍五入）",
    )
    net_amount: Decimal | None = Field(
        default=None,
        description="实际到账 = 订单金额 - 服务费（与打手结算入账同舍入口径）",
    )
    escrow_amount: Decimal | None = Field(
        default=None,
        description="发布人托管总额（非管理员发布 = price × max_claims，管理员平台单为 null）",
    )

    # Nested user information
    user: UserBrief | None = Field(default=None, description="下单用户")
    publisher_nickname: str | None = Field(
        default=None,
        description="发单人展示名（当前使用账号用户名；无需依赖完整 user 对象）",
    )
    booster: UserBrief | None = Field(default=None, description="接单代练")
    # 接单打手的标签：优先使用该名额接单时的快照；功能上线前的老数据
    # 回退实时启用标签。打手未绑定/无快照时为 null。
    booster_tag: BoosterTagBrief | None = Field(
        default=None, description="接单打手的标签（id/名称/颜色/分组，优先接单时快照）"
    )
    # 指定派单目标用户的展示信息（按页批量回填，绝不含 email）
    designated_booster: DesignatedBoosterBrief | None = Field(
        default=None, description="指定接单用户（id/用户名/头像）"
    )

    # Claim-aware extras (populated by the endpoints for the current viewer)
    my_claim: "OrderClaimItem | None" = Field(default=None, description="当前用户在此订单的报名记录（未报名时为 null）")
    pending_review_count: int = Field(default=0, description="待审核（DELIVERED）名额数（管理员或订单发布人）")
    settled_count: int = Field(default=0, description="已结算（SETTLED）名额数（管理员或订单发布人）")
    # 有待处理的取消协商（申请取消中）：挂起期间订单状态本身仍是
    # LOCKED/DELIVERED，前端据此把徽标/接单状态改显「申请取消中」。
    cancel_pending: bool = Field(
        default=False, description="是否存在待处理的取消协商（申请取消中）"
    )
    # 有进行中的售后申请（老板发起、平台未裁定）：售后期间打手禁止提现，
    # 列表据此把「售后」按钮切为禁用态，避免同一订单重复发起。
    after_sale_pending: bool = Field(
        default=False, description="是否存在进行中的售后申请"
    )
    # 接单打手的当前保证金余额（老板 2026-12-11：详情页打手区块要显示）。
    # 只在「订单详情」单条路径回填，列表/大厅保持 None——那两条路径每页几十
    # 张卡，逐单查钱包会放大成 N+1；也不能塞进 UserBrief，否则大厅每张卡都
    # 会带上余额。None 表示「本条响应未提供」，不是「余额为 0」。
    booster_deposit_balance: Decimal | None = Field(
        default=None,
        description="接单打手当前保证金余额（仅订单详情接口返回，其它路径为 null）",
    )

    @field_serializer("deadline", "created_at", "updated_at", "locked_at", "delivered_at", "completed_at", "paid_at", "accept_available_at")
    def serialize_datetime(self, value: datetime | None) -> str | None:
        return serialize_datetime_utc(value)

    @field_serializer("notes")
    def serialize_notes(self, value: str | None) -> str | None:
        """读取出口兜底清洗 notes（老数据里的 <、& 转义，可执行 HTML 剥掉）。

        放在序列化阶段而非校验器：仅当响应真正下发 notes 时才清洗，大厅列表
        瘦身路径把 notes 置空后不再对上百条订单白跑一遍富文本清洗。
        """
        return sanitize_note_html(value)

    @model_validator(mode="after")
    def compute_service_fee(self) -> "OrderResponse":
        """按有效费率计算服务费/实际到账，供前端直接展示。

        与结算口径保持一致：wallet_service.calculate_order_income 使用同一个
        resolve_service_fee_rate 解析（逐单费率优先，回退平台全局），分位
        ROUND_HALF_UP 舍入。service_fee_rate 回写为“有效百分比”，未设置
        费率时按平台默认展示。FastAPI 二次校验时结果幂等。
        """
        fraction = resolve_service_fee_rate(self.service_fee_rate)
        price = Decimal(str(self.price))
        self.service_fee_rate = (fraction * Decimal("100")).quantize(
            _FEE_CENT, rounding=ROUND_HALF_UP
        )
        self.service_fee_amount = (price * fraction).quantize(
            _FEE_CENT, rounding=ROUND_HALF_UP
        )
        self.net_amount = price - self.service_fee_amount
        return self

    model_config = ConfigDict(
        from_attributes=True,
        json_schema_extra={
            "example": {
                "id": 1,
                "user_id": 1,
                "booster_id": None,
                "game_id": 1,
                "service_id": None,
                "game_name": "王者荣耀",
                "current_rank": "钻石",
                "target_rank": "王者",
                "price": "500.00",
                "status": "PENDING",
                "description_raw": "钻石上王者，预算500",
                "description_ai": None,
                "ai_tags": None,
                "game_account": None,
                "service_type": "代练上分",
                "server": "微信区",
                "priority": 0,
                "notes": None,
                "created_at": "2024-01-01T00:00:00",
                "updated_at": "2024-01-01T00:00:00",
                "locked_at": None,
                "completed_at": None,
                "user": {"id": 1, "username": "player1", "email": "player@example.com"},
                "booster": None,
            }
        }
    )


class OrderListResponse(BaseModel):
    """Paginated list of orders response."""

    items: list[OrderResponse] = Field(description="订单列表")
    total: int = Field(description="总数量")
    page: int = Field(description="当前页码")
    page_size: int = Field(description="每页数量")
    pages: int = Field(description="总页数")
    # 大厅对账摘要基线：与 hall-digest 端点同口径（本条列表查询的过滤范围内），
    # 客户端每次全量刷新后据此更新基线，无需再单独请求摘要端点。
    hall_count: int | None = Field(default=None, description="大厅可见订单数（摘要基线）")
    hall_max_updated_at: datetime | None = Field(
        default=None, description="大厅可见订单最近更新时间（摘要基线）"
    )
    hall_earliest_deadline: datetime | None = Field(
        default=None, description="大厅可见订单最早截止时间（摘要基线）"
    )
    # 大厅排序模式（仅大厅口径下发）：客户端据此决定刷新后游标方向，并把
    # 它并入对账基线——排序方向切换不能被误判成「摘要没变」。
    hall_sort_mode: Literal["NEWEST", "OLDEST"] | None = Field(
        default=None,
        description="大厅列表排序模式；仅大厅口径返回（我的派单为 null）",
    )

    @field_serializer("hall_max_updated_at", "hall_earliest_deadline")
    def _serialize_hall_datetimes(self, value: datetime | None, _info) -> str | None:
        return serialize_datetime_utc(value)

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "items": [],
                "total": 0,
                "page": 1,
                "page_size": 20,
                "pages": 0,
                "hall_count": 0,
                "hall_max_updated_at": None,
                "hall_earliest_deadline": None,
                "hall_sort_mode": "NEWEST",
            }
        }
    )


class HallDigestResponse(BaseModel):
    """大厅对账摘要：轻量轮询先拉摘要，无变化则不拉全量列表。

    顺带带上顶部统计条的全量数字（2026-10-19）：统计条以前是前端在当页
    列表上 filter 出来的，翻页/只拉 20 条都会让数字失真，而且把「待审核」
    名额混进了「进行中」。数字改由服务端按全量口径一次算好，随摘要下发，
    不额外增加请求。
    """

    count: int = Field(description="当前可见订单数")
    max_updated_at: datetime | None = Field(
        default=None, description="可见订单中最近一次更新时间"
    )
    earliest_deadline: datetime | None = Field(
        default=None, description="可见订单中最早的截止时间（未设截止则忽略）"
    )
    pending_count: int = Field(default=0, description="待接单（还能抢的订单）")
    active_count: int = Field(default=0, description="进行中名额（已接单、尚未交付）")
    pending_review_count: int = Field(default=0, description="待审核名额（已交付、等确认）")
    completed_today: int = Field(default=0, description="今日完成名额数（北京时间自然日）")
    stats_included: bool = Field(
        default=False,
        description="本次响应是否包含上方四个统计数字（include_stats=false 时为 false，字段保持 0）",
    )
    # 大厅排序模式：客户端把它并入对账基线，管理员切换排序时摘要必然变化，
    # 避免「摘要没变就跳过全量刷新」导致排序切换后大厅仍显示旧顺序。
    hall_sort_mode: Literal["NEWEST", "OLDEST"] = Field(
        default="NEWEST", description="当前大厅列表排序模式"
    )

    @field_serializer("max_updated_at", "earliest_deadline")
    def _serialize_datetimes(self, value: datetime | None, _info) -> str | None:
        return serialize_datetime_utc(value)

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "count": 12,
                "max_updated_at": "2026-10-13T08:30:00+00:00",
                "earliest_deadline": "2026-10-14T12:00:00+00:00",
                "pending_count": 3,
                "active_count": 5,
                "pending_review_count": 2,
                "completed_today": 4,
                "stats_included": True,
                "hall_sort_mode": "NEWEST",
            }
        }
    )


class OrderClaimItem(BaseModel):
    """A booster claim (报名记录/名额) on an order."""

    id: int = Field(description="报名记录ID")
    order_id: int = Field(description="订单ID")
    booster_id: int = Field(description="报名用户ID")
    booster_nickname: str | None = Field(default=None, description="报名用户昵称")
    booster_email: str | None = Field(default=None, description="报名用户邮箱")
    # 该名额对应打手的标签：优先使用接单时快照；老数据回退实时标签。
    booster_tag: BoosterTagBrief | None = Field(
        default=None, description="报名打手的标签（id/名称/颜色/分组，优先接单时快照）"
    )
    status: str = Field(default="CLAIMED", description="名额状态：CLAIMED/DELIVERED/SETTLED/CANCELLED")
    delivery_note: str | None = Field(default=None, description="交付汇报说明")
    delivery_attachments: DeliveryAttachmentList | None = Field(
        default=None, max_length=5, description="交付附件"
    )
    delivery_rejection_reason: str | None = Field(default=None, description="最近一次交付驳回原因")
    delivery_rejected_at: datetime | None = Field(default=None, description="最近一次交付驳回时间")
    created_at: datetime = Field(description="报名时间")
    delivered_at: datetime | None = Field(default=None, description="交付时间")
    approved_at: datetime | None = Field(default=None, description="审核通过时间")
    approved_payout_amount: Decimal | None = Field(default=None, description="审核确定的打款金额")
    approved_deduction: Decimal | None = Field(default=None, description="审核确定的炸单赔偿扣除")
    approved_note: str | None = Field(default=None, description="审核确定的打款备注")
    settlement_mode_snapshot: str | None = Field(
        default=None,
        description="结算计时模式：AFTER_DELIVERY/AFTER_APPROVAL/ORDER_DELAY；NULL 仅兼容 033 前记录",
    )
    settle_hours_snapshot: int | None = Field(
        default=None, description="当前生效的结算小时数，充值升级时会缩短"
    )
    settlement_due_at: datetime | None = Field(
        default=None, description="当前预计结算时间，充值升级时会缩短"
    )
    settled_at: datetime | None = Field(default=None, description="结算时间")
    is_first: bool = Field(default=False, description="是否首抢（该用户即订单当前接单人）")
    # 报名打手当前保证金余额：仅「订单报名名单」接口返回（发单员据此计算
    # 申请取消时的可扣款上限）；我的报名/列表路径为 null。
    booster_deposit_balance: Decimal | None = Field(
        default=None, description="报名打手当前保证金余额（仅报名名单返回）"
    )
    # 取消协商挂起中：该名额有对方未处理的取消申请，界面按「申请取消中」展示，
    # 不再显示进行中（老板 2026-10-07 要求）。
    cancel_pending: bool = Field(
        default=False, description="该名额是否有待处理的取消协商"
    )
    # 取消/争议处理中：该名额的到账倒计时已暂停，结算到期时间暂不生效，
    # 处理完（协商拒绝/同意、争议撤销）后恢复。
    settlement_paused: bool = Field(
        default=False, description="取消/争议处理中，倒计时已暂停"
    )
    # 该打手在取消协商里可扣出的款项合计（冻结赔付+可用余额+保证金），
    # 仅报名名单返回；发单员据此设赔偿金额上限，无押金打手也能参与。
    booster_compensation_available: Decimal | None = Field(
        default=None,
        description="报名打手可扣赔款项合计（冻结赔付+可用余额+保证金，仅报名名单返回）",
    )

    @field_serializer(
        "created_at",
        "delivery_rejected_at",
        "delivered_at",
        "approved_at",
        "settlement_due_at",
        "settled_at",
    )
    def serialize_claim_datetime(self, value: datetime | None) -> str | None:
        return serialize_datetime_utc(value)

    model_config = ConfigDict(from_attributes=True)


class OrderClaimListResponse(BaseModel):
    """Claim (报名) list of a single order."""

    items: list[OrderClaimItem] = Field(description="报名记录列表")
    total: int = Field(description="报名总数")


class ClaimOrderSummary(BaseModel):
    """Order summary embedded in a booster's own claim list."""

    id: int = Field(description="订单ID")
    title: str | None = Field(default=None, description="订单标题")
    intro: str | None = Field(default=None, description="订单简介")
    description: str | None = Field(default=None, description="订单描述")
    description_raw: str | None = Field(default=None, description="订单原始需求")
    description_ai: str | None = Field(default=None, description="AI结构化需求")
    ai_tags: dict[str, Any] | None = Field(default=None, description="AI标签")
    game_name: str = Field(description="游戏名称")
    current_rank: str = Field(description="当前段位")
    target_rank: str = Field(description="目标段位")
    service_type: str | None = Field(default=None, description="服务类型")
    server: str | None = Field(default=None, description="游戏区服")
    price: Decimal = Field(description="订单价格")
    price_min: Decimal | None = Field(default=None, description="价格区间下限")
    price_max: Decimal | None = Field(default=None, description="价格区间上限")
    attachments: AttachmentList | None = Field(default=None, description="订单附件")
    status: str = Field(description="订单状态")
    claim_status: str = Field(description="抢单状态：OPEN/PAUSED/FULL/CLOSED")
    claimed_count: int = Field(description="已报名人数")
    max_claims: int = Field(description="名额总数")
    deadline: datetime | None = Field(default=None, description="订单截止时间")
    created_at: datetime = Field(description="订单创建时间")
    boss_contact: str | None = Field(
        default=None,
        description="老板联系 ID（我的报名必然已接单，可见）",
    )
    compensation_amount: Decimal | None = Field(
        default=None,
        description="炸单赔偿金",
    )
    payout_delay_days: int | None = Field(
        default=None,
        description="到账时效天部分",
    )
    payout_delay_hours: int | None = Field(
        default=None,
        description="到账时效小时部分",
    )

    @field_serializer("deadline", "created_at")
    def serialize_order_datetime(self, value: datetime | None) -> str | None:
        return serialize_datetime_utc(value)


class MyOrderClaimItem(OrderClaimItem):
    """A booster's own claim enriched with the order summary."""

    order: ClaimOrderSummary = Field(description="关联订单摘要")


class MyOrderClaimListResponse(BaseModel):
    """Paginated claims of the current user (我的报名)."""

    items: list[MyOrderClaimItem] = Field(description="报名记录列表")
    total: int = Field(description="总数量")
    page: int = Field(description="当前页码")
    page_size: int = Field(description="每页数量")
    pages: int = Field(description="总页数")
