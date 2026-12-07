"""微信扫码登录/注册/绑定服务。

只负责与微信开放平台交互、短令牌（state/pending/ticket）签发校验和绑定表
读写；HTTP 入口、站点开关与响应编排在 ``app.api.endpoints.auth``。

安全约束：
- AppSecret 只从配置读取，任何日志都不输出 code/access_token/secret/openid；
- code 换 token 失败不做重试（授权码一次性，重试只会放大风控）；
- 微信 userinfo 失败不阻塞登录：昵称/头像留空，凭 openid 仍可完成认证。
"""

import hashlib
import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote

import httpx
from jose import JWTError, jwt
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from starlette.responses import Response

from app.core.config import settings
from app.models.user_wechat_binding import UserWechatBinding

# httpx/httpcore 的默认 INFO 日志会输出完整请求 URL（含 code/access_token），
# 这里统一压到 WARNING，避免开发/生产日志泄漏微信凭据。
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

logger = logging.getLogger(__name__)

TOKEN_URL = "https://api.weixin.qq.com/sns/oauth2/access_token"
USERINFO_URL = "https://api.weixin.qq.com/sns/userinfo"
QR_CONNECT_URL = "https://open.weixin.qq.com/connect/qrconnect"
WECHAT_SCOPE = "snsapi_login"

STATE_COOKIE = "wx_oauth_state"
PENDING_COOKIE = "wx_wechat_pending"
TICKET_COOKIE = "wx_wechat_ticket"
COOKIE_PATH = f"{settings.API_V1_PREFIX}/auth/wechat"

_STATE_TOKEN_TYPE = "wechat_state"
_PENDING_TOKEN_TYPE = "wechat_pending"
_TICKET_TOKEN_TYPE = "wechat_ticket"


@dataclass(frozen=True)
class WechatIdentity:
    """微信用户身份；昵称/头像可能因 userinfo 失败而为空。"""

    openid: str
    unionid: str | None = None
    nickname: str | None = None
    avatar_url: str | None = None


class WechatAPIError(Exception):
    """微信接口明确返回错误（errcode/errmsg）或网络层失败（errcode=0）。"""

    def __init__(self, errcode: int, errmsg: str) -> None:
        self.errcode = int(errcode or 0)
        self.errmsg = errmsg
        super().__init__(f"wechat api error {self.errcode}: {self.errmsg}")


class WechatBindingError(Exception):
    """绑定冲突/插入失败；``code`` 供接口层稳定映射为 409/错误跳转。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _naive_utc() -> datetime:
    """数据库统一存 naive UTC（项目约定）。"""
    return _now_utc().replace(tzinfo=None)


def _clean_optional(value: object, max_length: int) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    return text[:max_length]


async def _request_json(
    client: httpx.AsyncClient,
    url: str,
    params: dict[str, str],
    *,
    label: str,
) -> dict:
    """请求微信接口并解析 JSON。异常信息只记类型，绝不拼接请求 URL。

    URL/params 里含 code/access_token/secret，任何一层日志都不能带出来。
    """
    try:
        response = await client.get(url, params=params)
    except httpx.HTTPError as exc:
        logger.warning("wechat %s transport error: %s", label, type(exc).__name__)
        raise WechatAPIError(0, "微信接口请求失败") from exc

    if response.status_code != 200:
        logger.warning(
            "wechat %s http status=%s", label, response.status_code
        )
        raise WechatAPIError(0, "微信接口请求失败")

    try:
        data = response.json()
    except ValueError as exc:
        logger.warning("wechat %s invalid json", label)
        raise WechatAPIError(0, "微信接口返回格式异常") from exc
    if not isinstance(data, dict):
        raise WechatAPIError(0, "微信接口返回格式异常")
    return data


async def exchange_code_and_fetch_profile(code: str) -> WechatIdentity:
    """用一次性 code 换 access_token/openid，再拉取昵称头像。

    userinfo 失败只记录 errcode/errmsg 并返回空昵称/头像，不阻断登录。
    """
    if not (code or "").strip():
        raise WechatAPIError(0, "授权码为空")
    if not settings.wechat_configured:
        raise WechatAPIError(0, "微信登录未配置")

    timeout = settings.WECHAT_HTTP_TIMEOUT_SECONDS
    async with httpx.AsyncClient(timeout=timeout) as client:
        token_data = await _request_json(
            client,
            TOKEN_URL,
            {
                "appid": settings.WECHAT_APP_ID,
                "secret": settings.WECHAT_APP_SECRET.get_secret_value(),
                "code": code,
                "grant_type": "authorization_code",
            },
            label="access_token",
        )
        errcode = token_data.get("errcode")
        if errcode:
            # errcode/errmsg 不含凭据，可以记录；不要把整个响应体打出来。
            raise WechatAPIError(
                int(errcode), str(token_data.get("errmsg") or "")[:200]
            )

        openid = _clean_optional(token_data.get("openid"), 64)
        access_token = token_data.get("access_token")
        if not openid:
            raise WechatAPIError(0, "微信未返回 openid")
        if not isinstance(access_token, str) or not access_token:
            raise WechatAPIError(0, "微信未返回 access_token")

        identity = WechatIdentity(
            openid=openid,
            unionid=_clean_optional(token_data.get("unionid"), 64),
        )

        try:
            profile_data = await _request_json(
                client,
                USERINFO_URL,
                {
                    "access_token": access_token,
                    "openid": openid,
                    "lang": "zh_CN",
                },
                label="userinfo",
            )
        except WechatAPIError as exc:
            logger.warning(
                "wechat userinfo failed: errcode=%s errmsg=%s",
                exc.errcode,
                exc.errmsg[:200],
            )
            return identity

        profile_errcode = profile_data.get("errcode")
        if profile_errcode:
            logger.warning(
                "wechat userinfo failed: errcode=%s errmsg=%s",
                int(profile_errcode),
                str(profile_data.get("errmsg") or "")[:200],
            )
            return identity

        return WechatIdentity(
            openid=openid,
            unionid=_clean_optional(profile_data.get("unionid"), 64)
            or identity.unionid,
            nickname=_clean_optional(profile_data.get("nickname"), 100),
            avatar_url=_clean_optional(profile_data.get("headimgurl"), 500),
        )


def normalize_redirect(value: str | None) -> str:
    """只允许站内绝对路径，阻断开放重定向。

    ``//host``、反斜杠、带 scheme 的绝对 URL 和含控制字符的输入一律回退到
    首页；默认值也是 ``/``。
    """
    if not value:
        return "/"
    text = value.strip()
    if not text or len(text) > 500:
        return "/"
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        return "/"
    if not text.startswith("/") or text.startswith("//"):
        return "/"
    if "\\" in text or "://" in text:
        return "/"
    # 百分比编码的斜杠可能在前端路由二次解码后变成 //host；先解码再校验，
    # 同时直接拒绝 %2f/%5c，避免依赖调用方是否解码。
    lowered = text.lower()
    if "%2f" in lowered or "%5c" in lowered:
        return "/"
    try:
        decoded = unquote(text)
    except (TypeError, ValueError):
        return "/"
    if (
        not decoded.startswith("/")
        or decoded.startswith("//")
        or "\\" in decoded
        or "://" in decoded
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in decoded)
        or "%2f" in decoded.lower()
        or "%5c" in decoded.lower()
    ):
        return "/"
    return text


def _encode_token(payload: dict, ttl_seconds: int, token_type: str) -> str:
    now = _now_utc()
    to_encode = {
        **payload,
        "type": token_type,
        "iat": now,
        "exp": now + timedelta(seconds=int(ttl_seconds)),
        # 保证同一秒内多次授权生成不同 state；Cookie 比对仍是一次性防线。
        "jti": secrets.token_urlsafe(16),
    }
    return jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def _decode_token(token: str | None, token_type: str) -> dict | None:
    if not token:
        return None
    try:
        payload = jwt.decode(
            token,
            settings.SECRET_KEY,
            algorithms=[settings.ALGORITHM],
        )
    except JWTError:
        return None
    if payload.get("type") != token_type:
        return None
    return payload


def build_state_token(
    mode: str,
    redirect: str,
    device_id: str | None = None,
    user_id: int | None = None,
    token_version: int | None = None,
    sid: str | None = None,
    ttl: int | None = None,
) -> str:
    """签发扫码上下文（完整 token 只写入 HttpOnly Cookie）。

    URL 里的 ``state`` 不再直接使用这个长 JWT，而是用 :func:`state_url_value`
    生成的 32 位摘要，避免微信 qrconnect 对 state 长度/字符集的潜在限制。
    """
    ttl_seconds = settings.WECHAT_STATE_TTL_SECONDS if ttl is None else ttl
    payload: dict = {
        "mode": mode,
        "redirect": normalize_redirect(redirect),
    }
    cleaned_device = (device_id or "").strip()[:64]
    if cleaned_device:
        payload["device_id"] = cleaned_device
    if user_id is not None:
        payload["user_id"] = int(user_id)
    if token_version is not None:
        payload["token_version"] = int(token_version)
    if sid:
        payload["sid"] = str(sid)[:64]
    return _encode_token(payload, ttl_seconds, _STATE_TOKEN_TYPE)


def state_url_value(state_token: str) -> str:
    """把完整 state 上下文映射成短且微信安全的 URL state（32 位十六进制）。"""
    return hashlib.sha256(state_token.encode("utf-8")).hexdigest()[:32]


def decode_state_token(token: str | None) -> dict | None:
    return _decode_token(token, _STATE_TOKEN_TYPE)


def build_pending_token(identity: WechatIdentity, ttl: int | None = None) -> str:
    """扫码但未注册用户的短期凭证（只存 Cookie，不落库）。"""
    ttl_seconds = settings.WECHAT_PENDING_TTL_SECONDS if ttl is None else ttl
    payload = {
        "appid": settings.WECHAT_APP_ID,
        "openid": identity.openid,
        "unionid": identity.unionid,
        "nickname": identity.nickname,
        "avatar_url": identity.avatar_url,
    }
    return _encode_token(payload, ttl_seconds, _PENDING_TOKEN_TYPE)


def decode_pending_token(token: str | None) -> dict | None:
    return _decode_token(token, _PENDING_TOKEN_TYPE)


def build_ticket_token(
    user_id: int,
    mode: str,
    redirect: str,
    device_id: str | None = None,
    token_version: int | None = None,
    sid: str | None = None,
    ttl: int | None = None,
) -> str:
    """扫码成功后的一次性换票凭证（Cookie 交给前端完成登录/绑定）。"""
    ttl_seconds = settings.WECHAT_TICKET_TTL_SECONDS if ttl is None else ttl
    payload: dict = {
        "user_id": int(user_id),
        "mode": mode,
        "redirect": normalize_redirect(redirect),
    }
    cleaned_device = (device_id or "").strip()[:64]
    if cleaned_device:
        payload["device_id"] = cleaned_device
    if token_version is not None:
        payload["token_version"] = int(token_version)
    if sid:
        payload["sid"] = str(sid)[:64]
    return _encode_token(payload, ttl_seconds, _TICKET_TOKEN_TYPE)


def decode_ticket_token(token: str | None) -> dict | None:
    return _decode_token(token, _TICKET_TOKEN_TYPE)


def set_wechat_cookie(
    response: Response, name: str, value: str, *, max_age: int
) -> None:
    response.set_cookie(
        name,
        value,
        max_age=max_age,
        httponly=True,
        secure=settings.WECHAT_COOKIE_SECURE,
        samesite="lax",
        path=COOKIE_PATH,
    )


def clear_wechat_cookie(response: Response, name: str) -> None:
    response.delete_cookie(
        name,
        path=COOKIE_PATH,
        httponly=True,
        secure=settings.WECHAT_COOKIE_SECURE,
        samesite="lax",
    )


async def get_binding_by_openid(
    db, openid: str, appid: str | None = None
) -> UserWechatBinding | None:
    """按 ``appid + openid`` 查绑定；appid 缺省取当前配置。"""
    result = await db.execute(
        select(UserWechatBinding).where(
            UserWechatBinding.appid == (appid or settings.WECHAT_APP_ID),
            UserWechatBinding.openid == openid,
        )
    )
    return result.scalar_one_or_none()


async def get_binding_by_user(db, user_id: int) -> UserWechatBinding | None:
    result = await db.execute(
        select(UserWechatBinding).where(UserWechatBinding.user_id == user_id)
    )
    return result.scalar_one_or_none()


def _apply_identity(binding: UserWechatBinding, identity: WechatIdentity) -> None:
    if identity.nickname is not None:
        binding.nickname = identity.nickname
    if identity.avatar_url is not None:
        binding.avatar_url = identity.avatar_url
    if identity.unionid is not None:
        binding.unionid = identity.unionid


async def bind_wechat(
    db,
    user_id: int,
    identity: WechatIdentity,
    *,
    appid: str | None = None,
) -> UserWechatBinding:
    """绑定微信；同账号重复绑定是幂等的，冲突抛 ``WechatBindingError``。"""
    appid_value = appid or settings.WECHAT_APP_ID
    existing_openid = await get_binding_by_openid(db, identity.openid, appid_value)
    if existing_openid is not None:
        if existing_openid.user_id == user_id:
            # 重复扫码/并发提交：同一账号同一微信视为成功，只刷新资料。
            _apply_identity(existing_openid, identity)
            await db.flush()
            return existing_openid
        raise WechatBindingError(
            "wechat_already_bound", "该微信已绑定其他账号"
        )

    existing_user = await get_binding_by_user(db, user_id)
    if existing_user is not None:
        raise WechatBindingError(
            "account_already_bound", "当前账号已绑定其他微信"
        )

    binding = UserWechatBinding(
        user_id=user_id,
        appid=appid_value,
        openid=identity.openid,
        unionid=identity.unionid,
        nickname=identity.nickname,
        avatar_url=identity.avatar_url,
        bound_at=_naive_utc(),
    )
    db.add(binding)
    try:
        await db.flush()
    except IntegrityError as err:
        # 并发插入撞唯一约束：回滚整个事务（扫码注册时用户行也一起回滚，
        # 不会留下「有账号没绑定」的半成品），再按冲突类型给出稳定 code。
        await db.rollback()
        raced_openid = await get_binding_by_openid(db, identity.openid, appid_value)
        if raced_openid is not None:
            raise WechatBindingError(
                "wechat_already_bound", "该微信已绑定其他账号"
            ) from err
        raced_user = await get_binding_by_user(db, user_id)
        if raced_user is not None:
            raise WechatBindingError(
                "account_already_bound", "当前账号已绑定其他微信"
            ) from err
        raise WechatBindingError(
            "wechat_binding_conflict", "微信绑定冲突，请重试"
        ) from err
    return binding


async def unbind_wechat(db, user_id: int) -> bool:
    binding = await get_binding_by_user(db, user_id)
    if binding is None:
        return False
    await db.delete(binding)
    await db.flush()
    return True


async def touch_wechat_login(
    db, binding: UserWechatBinding | None
) -> None:
    if binding is None:
        return
    binding.last_login_at = _naive_utc()
    await db.flush()
