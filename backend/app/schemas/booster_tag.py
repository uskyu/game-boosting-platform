"""打手标签相关 schemas。"""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator

from app.schemas.serializers import serialize_datetime_utc

DEFAULT_BOOSTER_TAG_COLOR = "#12B76A"
BOOSTER_TAG_COLOR_PATTERN = r"^#[0-9A-Fa-f]{6}$"


class BoosterTagBrief(BaseModel):
    """给订单/个人资料展示的最小标签信息（绝不含管理字段）。"""

    id: int
    name: str
    color: str
    group_name: str | None = None

    model_config = ConfigDict(from_attributes=True)


class BoosterTagPublicItem(BoosterTagBrief):
    """公开标签列表项：带排序值，但不暴露启用状态。"""

    sort_order: int


class BoosterTagListResponse(BaseModel):
    items: list[BoosterTagPublicItem]


class MyBoosterTagResponse(BaseModel):
    """当前用户绑定的标签；未绑定或标签已停用时为 null。"""

    tag: BoosterTagBrief | None = None


class BoosterTagBindRequest(BaseModel):
    """绑定/解绑当前用户的标签；tag_id=null 表示解绑。"""

    tag_id: int | None = Field(
        ..., ge=1, description="要绑定的标签 ID；null 表示解绑"
    )


class BoosterTagCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=30, description="标签名称")
    color: str = Field(
        default=DEFAULT_BOOSTER_TAG_COLOR,
        pattern=BOOSTER_TAG_COLOR_PATTERN,
        description="标签颜色，#RRGGBB",
    )
    group_name: str | None = Field(default=None, max_length=50, description="分组名")
    sort_order: int = Field(default=0, description="排序值，升序")
    is_active: bool = Field(default=True, description="是否启用")

    model_config = ConfigDict(extra="forbid")

    @field_validator("name", mode="before")
    @classmethod
    def validate_name(cls, value: object) -> object:
        if isinstance(value, str):
            value = value.strip()
            if not value:
                raise ValueError("标签名称不能为空")
        return value

    @field_validator("group_name", mode="before")
    @classmethod
    def validate_group_name(cls, value: object) -> object:
        if isinstance(value, str):
            value = value.strip()
            return value or None
        return value


class BoosterTagUpdate(BaseModel):
    """后台部分更新；未提交字段保持原值。"""

    name: str | None = Field(default=None, min_length=1, max_length=30)
    color: str | None = Field(default=None, pattern=BOOSTER_TAG_COLOR_PATTERN)
    group_name: str | None = Field(default=None, max_length=50)
    sort_order: int | None = None
    is_active: bool | None = None

    model_config = ConfigDict(extra="forbid")

    @field_validator("name", mode="before")
    @classmethod
    def validate_name(cls, value: object) -> object:
        if isinstance(value, str):
            value = value.strip()
            if not value:
                raise ValueError("标签名称不能为空")
        return value

    @field_validator("group_name", mode="before")
    @classmethod
    def validate_group_name(cls, value: object) -> object:
        if isinstance(value, str):
            value = value.strip()
            return value or None
        return value


class BoosterTagAdminItem(BoosterTagBrief):
    """后台完整标签记录。"""

    sort_order: int
    is_active: bool
    created_at: datetime
    updated_at: datetime

    @field_serializer("created_at", "updated_at")
    def serialize_dt(self, value: datetime | None) -> str | None:
        return serialize_datetime_utc(value)

    model_config = ConfigDict(from_attributes=True)


class BoosterTagAdminListResponse(BaseModel):
    items: list[BoosterTagAdminItem]
