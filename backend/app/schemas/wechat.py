"""微信扫码登录/注册/绑定相关 schemas。"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_serializer, field_validator

from app.schemas.serializers import serialize_datetime_utc


class WechatStatusResponse(BaseModel):
    """微信入口是否可用。enabled 同时取决于总开关与服务器配置。"""

    enabled: bool = Field(description="当前是否可发起微信扫码登录")
    configured: bool = Field(description="服务端是否配置了 AppID/Secret/回调地址")


class WechatAuthorizeRequest(BaseModel):
    """发起扫码授权（登录或注册引导）。"""

    mode: Literal["login", "register"] = Field(
        default="login", description="login=扫码登录，register=扫码注册"
    )
    device_id: str | None = Field(
        default=None,
        max_length=64,
        description="客户端设备标识（同一浏览器复用，用于同时在线设备上限）",
    )
    redirect: str = Field(
        default="/", max_length=500, description="授权完成后的站内跳转路径"
    )


class WechatBindAuthorizeRequest(BaseModel):
    """已登录用户发起微信绑定，需要验证当前密码。"""

    current_password: str = Field(..., min_length=1, max_length=100, description="当前密码")
    device_id: str | None = Field(
        default=None,
        max_length=64,
        description="当前浏览器设备标识；绑定换票时复用同一设备会话，避免多占设备名额",
    )
    redirect: str = Field(
        default="/profile", max_length=500, description="绑定完成后的站内跳转路径"
    )


class WechatAuthorizeResponse(BaseModel):
    """二维码授权地址与状态。"""

    authorize_url: str = Field(description="微信扫码授权页面地址")
    state: str = Field(description="一次性 state（同时写入 HttpOnly Cookie）")
    expires_in: int = Field(description="state 有效秒数")
    appid: str = Field(description="微信开放平台 AppID")
    redirect_uri: str = Field(description="微信回调地址")
    scope: str = Field(default="snsapi_login", description="授权作用域")


class WechatPendingResponse(BaseModel):
    """扫码完成但尚未注册时，注册页展示的微信资料。"""

    nickname: str | None = Field(default=None, description="微信昵称")
    avatar_url: str | None = Field(default=None, description="微信头像")
    expires_in: int = Field(description="注册凭证剩余有效秒数")


class WechatRegisterRequest(BaseModel):
    """扫码注册：填写邮箱/用户名/密码后创建账号并绑定微信。"""

    email: EmailStr = Field(..., description="邮箱地址", examples=["user@example.com"])
    username: str = Field(
        ..., min_length=2, max_length=50, description="用户名", examples=["玩家小明"]
    )
    password: str = Field(
        ...,
        min_length=8,
        max_length=100,
        description="密码（至少8位，须包含大写字母和数字）",
        examples=["SecurePass123"],
    )
    device_id: str | None = Field(
        default=None,
        max_length=64,
        description="客户端设备标识（同一浏览器复用，用于同时在线设备上限）",
    )

    @field_validator("username")
    @classmethod
    def validate_username(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("用户名不能为空")
        return v

    @field_validator("password")
    @classmethod
    def validate_password(cls, v: str) -> str:
        if len(v) < 8:
            raise ValueError("密码长度至少8位")
        if not any(c.isupper() for c in v):
            raise ValueError("密码须包含至少一个大写字母")
        if not any(c.isdigit() for c in v):
            raise ValueError("密码须包含至少一个数字")
        return v


class WechatBindingResponse(BaseModel):
    """当前账号的微信绑定状态。"""

    bound: bool = Field(description="是否已绑定微信")
    nickname: str | None = Field(default=None, description="微信昵称")
    avatar_url: str | None = Field(default=None, description="微信头像")
    bound_at: datetime | None = Field(default=None, description="绑定时间")
    last_login_at: datetime | None = Field(default=None, description="最近微信登录时间")
    enabled: bool = Field(description="当前站点是否开放微信功能（解绑不受此开关影响）")

    @field_serializer("bound_at", "last_login_at")
    def serialize_dt(self, value: datetime | None) -> str | None:
        return serialize_datetime_utc(value)

    model_config = ConfigDict(from_attributes=True)


class WechatUnbindRequest(BaseModel):
    """解除微信绑定，需要验证当前密码。"""

    current_password: str = Field(..., min_length=1, max_length=100, description="当前密码")
