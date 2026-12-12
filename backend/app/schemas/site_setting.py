"""Schemas for public and administrator site settings APIs."""

import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, field_serializer
from app.core.title_rules import normalize_rules
from app.schemas.notification_sound import normalize_sounds
from app.schemas.serializers import serialize_datetime_utc
from app.services.html_sanitizer import sanitize_announcement_html

# 申请平台介入提示的默认文案：数据库列为 NULL 时公开接口返回它。
DEFAULT_INTERVENTION_NOTICE_HTML = (
    "对发单人处理订单结果产生纠纷发起平台介入，如果并非纠纷问题，请勿申请客服介入！"
    "恶意申请或非纠纷问题申请将扣除申请人10元服务费。"
)

# 页脚 HTML 里绝不能出现的片段：脚本、内嵌框架、伪协议。
# 这段 HTML 会被 v-html 渲染给所有访客，管理员账号一旦被盗就是全站 XSS，
# 所以在保存处做一次最小拦截（不做完整清洗，避免把正常标签也吃掉）。
_FOOTER_HTML_FORBIDDEN = ("<script", "<iframe", "<object", "<embed", "javascript:")
_FOOTER_HTML_EVENT_ATTR = re.compile(r"\son[a-z]+\s*=", re.IGNORECASE)


def validate_footer_html(value: str | None) -> str | None:
    """校验页脚 HTML：去首尾空白，拒绝脚本类内容；空串表示不显示。"""
    if value is None:
        return None
    text = value.strip()
    if not text:
        return ""
    lowered = text.lower()
    if any(fragment in lowered for fragment in _FOOTER_HTML_FORBIDDEN):
        raise ValueError("页脚 HTML 不能包含脚本、内嵌框架或 javascript: 链接")
    if _FOOTER_HTML_EVENT_ATTR.search(text):
        raise ValueError("页脚 HTML 不能包含 onclick 等事件属性")
    return text


class OrderTitleReplacementRule(BaseModel):
    """一条订单标题关键词替换规则。"""

    original: str = Field(min_length=1, max_length=50, description="原标题关键词")
    replacement: str = Field(
        default="", max_length=100, description="替换文本；空串表示删除该关键词"
    )

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class SiteSettingUpdate(BaseModel):
    site_name: str = Field(..., min_length=1, max_length=200)
    site_description: str | None = Field(default=None, max_length=5000)
    # 大厅「今日已接单」区块全站开关：不传保持不变（管理员可显式开关）
    hall_recent_claims_enabled: bool | None = Field(
        default=None,
        description="大厅是否显示「今日已接单」区块（全站生效）",
    )
    # 安全设置：不传保持不变
    registration_captcha_enabled: bool | None = Field(
        default=None,
        description="注册时是否要求图形验证码",
    )
    accept_captcha_enabled: bool | None = Field(
        default=None,
        description="打手接单时是否要求图形验证码",
    )
    max_online_devices: int | None = Field(
        default=None,
        ge=0,
        le=20,
        description="同一账号最多同时在线设备数，0 表示不限制",
    )
    login_session_days: int | None = Field(
        default=None,
        ge=1,
        le=365,
        description="登录保持天数（刷新令牌/设备会话有效期），1-365 天；不传保持不变",
    )
    # 微信扫码登录总开关：不传保持不变；关闭后新授权/回调/注册入口全部拦截，
    # 已绑定用户仍可在个人中心查看并解绑。
    wechat_auth_enabled: bool | None = Field(
        default=None,
        description="微信扫码登录/注册/绑定总开关；不传保持不变",
    )
    order_title_replacements: list[OrderTitleReplacementRule] | None = Field(
        default=None,
        description=(
            "订单标题关键词替换规则；不传保持不变，空数组表示关闭全部替换"
        ),
    )
    footer_html: str | None = Field(
        default=None,
        max_length=2000,
        description=(
            "页脚最底部自定义 HTML（备案号等）；不传保持不变，空串表示清空不显示"
        ),
    )
    intervention_notice_html: str | None = Field(
        default=None,
        max_length=5000,
        description=(
            "申请平台介入提示 HTML；不传保持不变，null 存 NULL（前台回退默认文案），"
            "空串表示显式清空不显示"
        ),
    )
    # 新注册用户权限默认值：不传保持不变（显式 false 必须生效）
    registration_default_can_publish: bool | None = Field(
        default=None,
        description="新注册用户默认是否有发单权限（仅影响之后注册的账号）",
    )
    registration_default_can_accept: bool | None = Field(
        default=None,
        description="新注册用户默认是否有接单权限（仅影响之后注册的账号）",
    )
    publish_permission_apply_enabled: bool | None = Field(
        default=None,
        description="是否允许无发单权限的用户自助提交申请",
    )
    # 全站发单权限总开关：不传保持不变；显式 false 表示全站开放发单
    publish_permission_required: bool | None = Field(
        default=None,
        description=(
            "是否要求非管理员已开通发单权限才能发单；"
            "false=全站开放（仅封禁发单的用户仍被拦截）"
        ),
    )
    # 大厅排序模式：不传（None）=保持不变，仅当显式传入时才覆盖
    hall_sort_mode: Literal["NEWEST", "OLDEST"] | None = Field(
        default=None,
        description="大厅公共列表排序：NEWEST=最新在前，OLDEST=最早在前",
    )
    # 客服 / 社群二维码图片 URL：字段出现即覆盖（null/空串=清空），
    # 未传字段保持不变，与 logo 专用上传端点共用同一列。
    customer_service_qr_url: str | None = Field(
        default=None,
        max_length=500,
        description="客服二维码图片 URL；不传保持不变，null/空串表示清空",
    )
    community_qr_url: str | None = Field(
        default=None,
        max_length=500,
        description="社群二维码图片 URL；不传保持不变，null/空串表示清空",
    )

    model_config = ConfigDict(extra="forbid")

    @field_validator("order_title_replacements")
    @classmethod
    def validate_replacements(
        cls, value: list[OrderTitleReplacementRule] | None
    ) -> list[OrderTitleReplacementRule] | None:
        if value is None:
            return None
        seen: set[str] = set()
        for rule in value:
            if not rule.original:
                raise ValueError("关键词不能为空")
            if rule.original in seen:
                raise ValueError(f"关键词重复：{rule.original}")
            seen.add(rule.original)
        return value

    @field_validator("site_name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("站点名称不能为空")
        return value

    @field_validator("site_description")
    @classmethod
    def normalize_description(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None

    @field_validator("footer_html")
    @classmethod
    def validate_footer(cls, value: str | None) -> str | None:
        return validate_footer_html(value)

    @field_validator("intervention_notice_html")
    @classmethod
    def sanitize_intervention_notice(cls, value: str | None) -> str | None:
        # None 保持 None（落 NULL，由读取侧回退默认文案）；空串清洗后仍为空串。
        if value is None:
            return None
        return sanitize_announcement_html(value)


class SiteSettingResponse(BaseModel):
    id: int
    site_name: str
    site_description: str | None
    site_logo_url: str | None
    favicon_url: str | None
    # 客服 / 社群二维码（公开可读：个人中心「我的服务」据此渲染扫码图片）
    customer_service_qr_url: str | None = Field(
        default=None,
        description="客服二维码图片 URL；NULL 表示后台未配置",
    )
    community_qr_url: str | None = Field(
        default=None,
        description="社群二维码图片 URL；NULL 表示后台未配置",
    )
    # 大厅「今日已接单」区块全站开关（默认开；公开可读，大厅据此渲染）
    hall_recent_claims_enabled: bool = True
    # 安全设置（公开可读：注册页/接单弹窗据此渲染）
    registration_captcha_enabled: bool = True
    accept_captcha_enabled: bool = False
    max_online_devices: int = 2
    # 登录保持天数（公开可读：登录/注册页可据此提示会话有效期）
    login_session_days: int = 7
    # 微信扫码登录总开关（公开可读：登录/注册页据此显示微信入口；
    # 实际是否可用还要看服务端是否配置了 AppID/Secret，见 /auth/wechat/status）
    wechat_auth_enabled: bool = False
    order_title_replacements: list[OrderTitleReplacementRule] = Field(
        default_factory=list,
        description="订单标题关键词替换规则（NULL 时返回默认规则）",
    )
    footer_html: str | None = Field(
        default=None,
        description="页脚最底部自定义 HTML（备案号等）；NULL 表示不显示",
    )
    intervention_notice_html: str = Field(
        default=DEFAULT_INTERVENTION_NOTICE_HTML,
        description=(
            "申请平台介入提示 HTML；NULL 表示使用默认文案，空串表示不显示"
        ),
    )
    # 新注册用户权限默认值（公开可读：注册页据此提示，申请页据此展示入口）
    registration_default_can_publish: bool = True
    registration_default_can_accept: bool = True
    publish_permission_apply_enabled: bool = True
    # 全站发单权限总开关（公开可读：申请页/发单入口据此提示）
    publish_permission_required: bool = True
    # 大厅排序模式（公开可读：大厅据此判断服务端排序方向并决定轮询/滚动策略）
    hall_sort_mode: Literal["NEWEST", "OLDEST"] = "NEWEST"
    # 通知提示音配置（公开可读：前端播放提示音时据此选择音频与音量）；
    # 始终归一化为四个槽位的完整配置，NULL 列值 = 全部使用内置默认音频。
    # default_factory 也返回归一化结果：默认值不会经过 before 校验器，
    # 若缺字段仍要保证是四个槽位而不是空 dict。
    notification_sounds: dict = Field(
        default_factory=lambda: normalize_sounds(None),
        description="四个通知槽位的音频配置（url/volume/enabled；url=None 为内置默认）",
    )
    updated_by: int | None
    updated_at: datetime
    logo_recommendation: str = "建议使用 512×512 以上的 PNG、JPEG 或 WebP 图片，文件不超过 10MB。"

    @field_validator("order_title_replacements", mode="before")
    @classmethod
    def fill_default_replacements(cls, value):
        return normalize_rules(value)

    @field_validator("notification_sounds", mode="before")
    @classmethod
    def fill_default_notification_sounds(cls, value):
        return normalize_sounds(value)

    @field_validator("intervention_notice_html", mode="before")
    @classmethod
    def fill_default_intervention_notice(cls, value):
        # 数据库 NULL -> 默认文案；空串是管理员显式清空，保持不显示。
        if value is None:
            return DEFAULT_INTERVENTION_NOTICE_HTML
        return value

    @field_validator("intervention_notice_html", mode="after")
    @classmethod
    def sanitize_response_intervention_notice(cls, value: str) -> str:
        # 读取侧再做一次清洗：即使未来有绕过后台接口的写入路径，公开响应
        # 也不会把可执行 HTML 交给前端的 v-html。清洗幂等，重复调用安全。
        return sanitize_announcement_html(value) if value else value

    @field_serializer("updated_at")
    def serialize_dt(self, value: datetime | None) -> str | None:
        return serialize_datetime_utc(value)

    model_config = ConfigDict(from_attributes=True)
