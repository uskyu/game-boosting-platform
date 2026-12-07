"""
Authentication API endpoints.
Handles user registration, login, and token management.
"""


import secrets
from datetime import datetime, timezone
from urllib.parse import urlencode

from fastapi import APIRouter, Request, Response, status
from fastapi.exceptions import HTTPException
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentSessionId, CurrentUser, DatabaseSession
from app.api.rate_limit import enforce_user_limit
from app.core.client_ip import client_ip_from_request
from app.core.config import settings
from app.core.post_commit import run_after_commit
from app.core.security import averify_password
from app.models.user import User
from app.schemas.user import (
    MessageResponse,
    PasswordChange,
    TokenRefresh,
    TokenResponse,
    UserLogin,
    UserRegister,
    UserResponse,
    UserUpdate,
)
from app.schemas.wechat import (
    WechatAuthorizeRequest,
    WechatAuthorizeResponse,
    WechatBindAuthorizeRequest,
    WechatBindingResponse,
    WechatPendingResponse,
    WechatRegisterRequest,
    WechatStatusResponse,
    WechatUnbindRequest,
)
from app.services import (
    captcha_service,
    user_session_service,
    wechat_auth_service,
)
from app.services.connection_manager import get_connection_manager
from app.services.publish_permission_service import can_publish_effective
from app.services.site_setting_service import (
    get_login_session_days,
    get_or_create_site_setting,
    normalize_login_session_days,
)
from app.services.user_service import get_user_service
from app.services.wechat_auth_service import (
    WechatAPIError,
    WechatBindingError,
    WechatIdentity,
)

router = APIRouter(prefix="/auth", tags=["认证"])


async def _user_response(db: AsyncSession, user: User) -> UserResponse:
    """构造带实际发单权限快照的用户响应。

    ``can_publish`` 是「是否已开通」，前端不能直接当作能否发单：全站开关
    关闭时未开通用户也能发单，被封禁用户则始终不能。这里每次请求都读取
    最新站点设置，避免客户端拿旧快照做错误判断。
    """
    setting = await get_or_create_site_setting(db)
    required = bool(setting.publish_permission_required)
    return UserResponse.model_validate(user).model_copy(
        update={
            "can_publish_effective": can_publish_effective(user, required=required)
        }
    )


class CaptchaResponse(BaseModel):
    captcha_id: str = Field(description="验证码ID")
    image: str = Field(description="base64 data URI 图片")


async def _close_revoked_sessions(
    user_id: int,
    sids: list[str],
    *,
    code: int = user_session_service.WS_CLOSE_DEVICE_LIMIT,
    reason: str = "device limit",
) -> None:
    """被吊销会话的设备：事务提交后关闭其 WebSocket。

    默认 4002/device limit（登录淘汰）；改密码等账号级失效传 4001
    + "password changed"，客户端据此先验证会话再决定是否重连。
    """
    if not sids:
        return
    manager = get_connection_manager()
    for sid in sids:
        await run_after_commit(
            lambda s=sid: manager.close_session(user_id, s, code, reason)
        )


def _wechat_enabled(setting) -> bool:
    return bool(setting.wechat_auth_enabled) and settings.wechat_configured


async def _require_wechat_enabled(db: AsyncSession):
    """新微信入口统一门禁：后台总开关 + 服务端 AppID/Secret/回调配置。"""
    setting = await get_or_create_site_setting(db)
    if not setting.wechat_auth_enabled:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "disabled", "message": "微信登录未开启"},
        )
    if not settings.wechat_configured:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "wechat_not_configured", "message": "微信登录尚未配置"},
        )
    return setting


def _wechat_redirect(path: str, params: dict[str, str]) -> RedirectResponse:
    """站内跳转并清掉 state Cookie（回调无论成功失败都只允许一次）。"""
    response = RedirectResponse(
        url=f"{path}?{urlencode(params)}",
        status_code=status.HTTP_302_FOUND,
        headers={"Cache-Control": "no-store"},
    )
    wechat_auth_service.clear_wechat_cookie(
        response, wechat_auth_service.STATE_COOKIE
    )
    return response


def _wechat_error_redirect(path: str, error_code: str) -> RedirectResponse:
    return _wechat_redirect(path, {"wechat_error": error_code})


def _wechat_ticket_redirect(
    user_id: int,
    mode: str,
    redirect: str,
    device_id: str | None,
    *,
    token_version: int,
    sid: str | None = None,
) -> RedirectResponse:
    safe_redirect = wechat_auth_service.normalize_redirect(redirect)
    ticket = wechat_auth_service.build_ticket_token(
        user_id=user_id,
        mode=mode,
        redirect=safe_redirect,
        device_id=device_id,
        token_version=token_version,
        sid=sid,
    )
    response = _wechat_redirect(
        "/wechat/complete", {"mode": mode, "redirect": safe_redirect}
    )
    # 成功登录/绑定会取代之前未完成的扫码注册凭证，避免旧 pending 继续被使用。
    wechat_auth_service.clear_wechat_cookie(
        response, wechat_auth_service.PENDING_COOKIE
    )
    wechat_auth_service.set_wechat_cookie(
        response,
        wechat_auth_service.TICKET_COOKIE,
        ticket,
        max_age=settings.WECHAT_TICKET_TTL_SECONDS,
    )
    return response


def _wechat_pending_redirect(
    identity: WechatIdentity,
    mode: str,
    redirect: str,
) -> RedirectResponse:
    safe_redirect = wechat_auth_service.normalize_redirect(redirect)
    pending = wechat_auth_service.build_pending_token(identity)
    response = _wechat_redirect(
        "/wechat/register", {"from": mode, "redirect": safe_redirect}
    )
    # 进入扫码注册分支时，旧的登录/绑定 ticket 不再有效。
    wechat_auth_service.clear_wechat_cookie(
        response, wechat_auth_service.TICKET_COOKIE
    )
    wechat_auth_service.set_wechat_cookie(
        response,
        wechat_auth_service.PENDING_COOKIE,
        pending,
        max_age=settings.WECHAT_PENDING_TTL_SECONDS,
    )
    return response


def _identity_from_pending(payload: dict) -> WechatIdentity | None:
    openid = payload.get("openid")
    if not isinstance(openid, str) or not openid:
        return None
    unionid = payload.get("unionid")
    nickname = payload.get("nickname")
    avatar_url = payload.get("avatar_url")
    return WechatIdentity(
        openid=openid,
        unionid=unionid if isinstance(unionid, str) else None,
        nickname=nickname if isinstance(nickname, str) else None,
        avatar_url=avatar_url if isinstance(avatar_url, str) else None,
    )


def _pending_expired() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail={
            "code": "wechat_pending_expired",
            "message": "微信注册凭证已失效，请重新扫码",
        },
    )


def _ticket_expired() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail={
            "code": "wechat_ticket_expired",
            "message": "微信登录凭证已失效，请重新扫码",
        },
    )


def _wechat_conflict(code: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={"code": code, "message": message},
    )


@router.get(
    "/captcha",
    response_model=CaptchaResponse,
    summary="获取图形验证码",
    description="返回验证码ID和base64图片，有效期5分钟，一次性使用；scene=register",
)
async def get_captcha(
    request: Request,
    db: DatabaseSession,
    scene: str = "register",
) -> CaptchaResponse:
    import anyio
    import base64

    scene = (scene or "register").strip().lower()
    if scene == "accept":
        # 接单验证码必须绑定订单+用户，只能走 /orders/accept-captcha?order_id=；
        # 保留这个老入口会绕过绑定，直接拒绝。
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="接单验证码请从订单详情获取",
        )
    if scene != "register":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="验证码场景无效",
        )

    setting = await get_or_create_site_setting(db)
    if not setting.registration_captcha_enabled:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="注册验证码已关闭",
        )

    ip = client_ip_from_request(request)
    register_limit = captcha_service.rate_limit_for(scene)
    if not captcha_service.check_rate_limit(
        captcha_service.scene_rate_key(scene, ip), register_limit
    ):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "code": "captcha_rate_limited",
                "message": "请求过于频繁，请稍后再试",
                "retry_after": 3,
            },
        )
    # PIL 图片生成放线程池，避免注册页高频刷新时阻塞事件循环
    captcha_id, png_bytes = await anyio.to_thread.run_sync(
        captcha_service.create, scene
    )
    b64 = base64.b64encode(png_bytes).decode("ascii")
    return CaptchaResponse(
        captcha_id=captcha_id,
        image=f"data:image/png;base64,{b64}",
    )


@router.post(
    "/register",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
    summary="用户注册",
    description="注册新用户账户，返回JWT令牌",
)
async def register(
    user_data: UserRegister,
    db: DatabaseSession,
    request: Request,
) -> TokenResponse:
    """
    Register a new user account.

    - **email**: Valid email address (must be unique)
    - **username**: Display name (2-50 characters)
    - **password**: Password (minimum 6 characters)
    - Public registration always creates a USER account
    """
    user_service = get_user_service(db)

    # 注册验证码是否开启由后台控制；关闭时不校验、请求可不带验证码字段
    setting = await get_or_create_site_setting(db)
    if setting.registration_captcha_enabled:
        if not captcha_service.verify(
            user_data.captcha_id, user_data.captcha_code, "register"
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="验证码错误或已过期",
            )

    # Register user. 发单/接单默认权限由站点设置决定，客户端不能自选。
    user = await user_service.register_user(
        user_data,
        can_publish=setting.registration_default_can_publish,
        can_accept=setting.registration_default_can_accept,
    )

    # 建立设备会话；超过同时在线设备上限时淘汰最早登录的设备
    session, revoked_sids = await user_session_service.start_session(
        db,
        user,
        device_id=user_data.device_id,
        user_agent=request.headers.get("user-agent"),
        ip_address=client_ip_from_request(request),
    )
    await _close_revoked_sessions(user.id, revoked_sids)

    # Create tokens；注册流程已读取过站点设置，直接复用，避免多查一次
    tokens = user_service.create_tokens(
        user,
        session.sid,
        refresh_expires_days=normalize_login_session_days(
            setting.login_session_days
        ),
    )

    return TokenResponse(
        access_token=tokens["access_token"],
        refresh_token=tokens["refresh_token"],
        token_type=tokens["token_type"],
        expires_in=tokens["expires_in"],
        user=await _user_response(db, user),
    )


@router.post(
    "/login",
    response_model=TokenResponse,
    summary="用户登录",
    description="使用邮箱和密码登录，返回JWT令牌",
)
async def login(
    credentials: UserLogin,
    db: DatabaseSession,
    request: Request,
) -> TokenResponse:
    """
    Authenticate user and return JWT tokens.

    - **email**: Registered email address
    - **password**: Account password
    """
    user_service = get_user_service(db)

    # Authenticate user
    user = await user_service.authenticate_user(
        email=credentials.email,
        password=credentials.password,
    )

    # 建立设备会话；超过同时在线设备上限时淘汰最早登录的设备
    session, revoked_sids = await user_session_service.start_session(
        db,
        user,
        device_id=credentials.device_id,
        user_agent=request.headers.get("user-agent"),
        ip_address=client_ip_from_request(request),
    )
    await _close_revoked_sessions(user.id, revoked_sids)

    # Create tokens：按后台当前「登录保持天数」签发
    tokens = user_service.create_tokens(
        user,
        session.sid,
        refresh_expires_days=await get_login_session_days(db),
    )

    return TokenResponse(
        access_token=tokens["access_token"],
        refresh_token=tokens["refresh_token"],
        token_type=tokens["token_type"],
        expires_in=tokens["expires_in"],
        user=await _user_response(db, user),
    )


@router.post(
    "/refresh",
    response_model=TokenResponse,
    summary="刷新令牌",
    description="使用刷新令牌获取新的访问令牌",
)
async def refresh_token(
    token_data: TokenRefresh,
    db: DatabaseSession,
) -> TokenResponse:
    """
    Refresh access token using refresh token.

    - **refresh_token**: Valid refresh token
    """
    user_service = get_user_service(db)

    # Refresh tokens
    tokens = await user_service.refresh_access_token(token_data.refresh_token)

    # Get user for response
    from app.core.security import verify_token
    payload = verify_token(tokens["access_token"], token_type="access")
    user = await user_service.get_user_by_id(int(payload["sub"]))

    return TokenResponse(
        access_token=tokens["access_token"],
        refresh_token=tokens["refresh_token"],
        token_type=tokens["token_type"],
        expires_in=tokens["expires_in"],
        user=await _user_response(db, user),
    )


@router.get(
    "/me",
    response_model=UserResponse,
    summary="获取当前用户",
    description="获取当前登录用户的信息",
)
async def get_current_user_info(
    db: DatabaseSession,
    current_user: CurrentUser,
) -> UserResponse:
    """
    Get current authenticated user information.

    Requires valid JWT token in Authorization header.
    """
    return await _user_response(db, current_user)


@router.put(
    "/me",
    response_model=UserResponse,
    summary="更新用户信息",
    description="更新当前用户的个人信息",
)
async def update_current_user(
    update_data: UserUpdate,
    current_user: CurrentUser,
    db: DatabaseSession,
) -> UserResponse:
    """
    Update current user profile.

    - **username**: New display name (optional)
    - **avatar_url**: Avatar image URL (optional)
    - **phone**: Phone number (optional)
    - **bio**: Personal biography (optional)
    """
    user_service = get_user_service(db)

    updated_user = await user_service.update_user(current_user, update_data)

    return await _user_response(db, updated_user)


@router.post(
    "/change-password",
    response_model=TokenResponse,
    summary="修改密码",
    description="修改当前用户的密码；本设备保持登录，其他设备登录状态立即失效",
)
async def change_password(
    password_data: PasswordChange,
    current_user: CurrentUser,
    db: DatabaseSession,
    current_sid: CurrentSessionId,
) -> TokenResponse:
    """
    Change current user's password.

    - **current_password**: Current password for verification
    - **new_password**: New password (minimum 6 characters)

    改密码会自增账号的会话版本号，使此前签发的全部令牌作废（其他设备与
    已建立的 WebSocket 一起失效）。当前设备的会话保留，并用新版本号
    重新签发一对令牌返回，客户端替换保存即可。
    """
    user_service = get_user_service(db)

    user = await user_service.change_password(
        user=current_user,
        current_password=password_data.current_password,
        new_password=password_data.new_password,
    )

    # 只吊销其他设备的会话；当前设备保留，不掉线。
    revoked_sids = await user_session_service.revoke_others(
        db, user.id, keep_sid=current_sid, reason="password_changed"
    )
    # 改密码不是「设备超限」：用 4001 + password changed 关闭其他设备，
    # 客户端收到后按账号级会话失效处理（不要显示「账号在其他设备登录」）。
    await _close_revoked_sessions(
        user.id,
        revoked_sids,
        code=user_session_service.WS_CLOSE_SESSION_INVALIDATED,
        reason="password changed",
    )

    tokens = user_service.create_tokens(
        user,
        current_sid,
        refresh_expires_days=await get_login_session_days(db),
    )

    return TokenResponse(
        access_token=tokens["access_token"],
        refresh_token=tokens["refresh_token"],
        token_type=tokens["token_type"],
        expires_in=tokens["expires_in"],
        user=await _user_response(db, user),
    )


@router.post(
    "/logout",
    response_model=MessageResponse,
    summary="用户登出",
    description="登出当前用户（客户端应删除令牌）",
)
async def logout(
    current_user: CurrentUser,
    db: DatabaseSession,
    current_sid: CurrentSessionId,
) -> MessageResponse:
    """
    Logout current user.

    吊销当前设备的会话（该 token 立即失效），并断开对应 WebSocket。
    """
    if current_sid:
        await user_session_service.revoke_session(db, current_sid, "logout")
        manager = get_connection_manager()
        await run_after_commit(
            lambda: manager.close_session(
                current_user.id, current_sid, 4001, "logout"
            )
        )
    return MessageResponse(message="登出成功", success=True)


# =============================================================================
# 微信扫码登录 / 注册 / 绑定
# =============================================================================


@router.get(
    "/wechat/status",
    response_model=WechatStatusResponse,
    summary="微信登录可用状态",
    description="公开接口：同时返回后台总开关与服务端配置状态",
)
async def get_wechat_status(
    response: Response,
    db: DatabaseSession,
) -> WechatStatusResponse:
    response.headers["Cache-Control"] = "no-store"
    setting = await get_or_create_site_setting(db)
    return WechatStatusResponse(
        enabled=_wechat_enabled(setting),
        configured=settings.wechat_configured,
    )


@router.post(
    "/wechat/authorize",
    response_model=WechatAuthorizeResponse,
    summary="发起微信扫码登录/注册",
    description="生成微信二维码授权地址，并把一次性 state 写入 HttpOnly Cookie",
)
async def wechat_authorize(
    payload: WechatAuthorizeRequest,
    response: Response,
    db: DatabaseSession,
) -> WechatAuthorizeResponse:
    await _require_wechat_enabled(db)
    state_token = wechat_auth_service.build_state_token(
        mode=payload.mode,
        redirect=payload.redirect,
        device_id=payload.device_id,
    )
    # URL state 只用 32 位摘要；完整上下文放 HttpOnly Cookie，规避微信
    # qrconnect 对 state 长度/字符集的潜在限制。
    state = wechat_auth_service.state_url_value(state_token)
    params = urlencode(
        {
            "appid": settings.WECHAT_APP_ID,
            "redirect_uri": settings.WECHAT_REDIRECT_URI,
            "response_type": "code",
            "scope": wechat_auth_service.WECHAT_SCOPE,
            "state": state,
        }
    )
    authorize_url = f"{wechat_auth_service.QR_CONNECT_URL}?{params}#wechat_redirect"
    wechat_auth_service.set_wechat_cookie(
        response,
        wechat_auth_service.STATE_COOKIE,
        state_token,
        max_age=settings.WECHAT_STATE_TTL_SECONDS,
    )
    return WechatAuthorizeResponse(
        authorize_url=authorize_url,
        state=state,
        expires_in=settings.WECHAT_STATE_TTL_SECONDS,
        appid=settings.WECHAT_APP_ID,
        redirect_uri=settings.WECHAT_REDIRECT_URI,
        scope=wechat_auth_service.WECHAT_SCOPE,
    )


@router.post(
    "/wechat/bind/authorize",
    response_model=WechatAuthorizeResponse,
    summary="发起微信绑定",
    description="已登录用户验证当前密码后，生成绑定用微信二维码授权地址",
)
async def wechat_bind_authorize(
    payload: WechatBindAuthorizeRequest,
    response: Response,
    current_user: CurrentUser,
    current_sid: CurrentSessionId,
    db: DatabaseSession,
) -> WechatAuthorizeResponse:
    await _require_wechat_enabled(db)
    # 绑定/解绑这类敏感操作按用户限流，防止已登录会话被拿来爆破密码。
    enforce_user_limit(
        current_user.id,
        "wechat_bind_password",
        5,
        60,
        code="wechat_bind_rate_limited",
    )
    if not await averify_password(payload.current_password, current_user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="当前密码错误",
        )

    state_token = wechat_auth_service.build_state_token(
        mode="bind",
        redirect=payload.redirect,
        device_id=payload.device_id,
        user_id=current_user.id,
        token_version=current_user.token_version,
        sid=current_sid,
    )
    state = wechat_auth_service.state_url_value(state_token)
    params = urlencode(
        {
            "appid": settings.WECHAT_APP_ID,
            "redirect_uri": settings.WECHAT_REDIRECT_URI,
            "response_type": "code",
            "scope": wechat_auth_service.WECHAT_SCOPE,
            "state": state,
        }
    )
    authorize_url = f"{wechat_auth_service.QR_CONNECT_URL}?{params}#wechat_redirect"
    wechat_auth_service.set_wechat_cookie(
        response,
        wechat_auth_service.STATE_COOKIE,
        state_token,
        max_age=settings.WECHAT_STATE_TTL_SECONDS,
    )
    return WechatAuthorizeResponse(
        authorize_url=authorize_url,
        state=state,
        expires_in=settings.WECHAT_STATE_TTL_SECONDS,
        appid=settings.WECHAT_APP_ID,
        redirect_uri=settings.WECHAT_REDIRECT_URI,
        scope=wechat_auth_service.WECHAT_SCOPE,
    )


@router.get(
    "/wechat/callback",
    summary="微信扫码回调",
    description="校验 state、换取微信身份并按登录/注册/绑定分支跳转前端页面",
)
async def wechat_callback(
    db: DatabaseSession,
    request: Request,
    code: str | None = None,
    state: str | None = None,
) -> RedirectResponse:
    setting = await get_or_create_site_setting(db)
    # 回调同样受总开关和服务端配置约束：关闭/未配置时不得发起微信请求，
    # 直接回前端错误页，避免把用户停在微信二维码或半截流程里。
    if not _wechat_enabled(setting):
        return _wechat_error_redirect("/login", "disabled")

    state_cookie = request.cookies.get(wechat_auth_service.STATE_COOKIE)
    if (
        not state_cookie
        or not state
        or not secrets.compare_digest(
            wechat_auth_service.state_url_value(state_cookie), state
        )
    ):
        return _wechat_error_redirect("/login", "state_invalid")

    state_payload = wechat_auth_service.decode_state_token(state_cookie)
    if state_payload is None:
        return _wechat_error_redirect("/login", "state_invalid")

    mode = state_payload.get("mode")
    if mode not in ("login", "register", "bind"):
        return _wechat_error_redirect("/login", "state_invalid")
    redirect = wechat_auth_service.normalize_redirect(
        state_payload.get("redirect")
    )
    error_target = "/profile" if mode == "bind" else "/login"

    if not code:
        return _wechat_error_redirect(error_target, "code_invalid")

    # 先释放读站点设置的事务连接，再发起微信 HTTP；否则微信接口慢时会把
    # 数据库连接池里的连接一直占住。后续绑定/换票会开启新事务。
    await db.commit()

    try:
        identity = await wechat_auth_service.exchange_code_and_fetch_profile(code)
    except WechatAPIError as exc:
        # 授权码类错误可以引导重新扫码；其他错误（网络/配置/风控）统一按
        # 「微信暂时不可用」处理，不把上游 errmsg 直接暴露给前端。
        error_code = (
            "code_invalid"
            if exc.errcode in (40029, 40163, 41008)
            else "wechat_unavailable"
        )
        return _wechat_error_redirect(error_target, error_code)

    if mode == "bind":
        uid_raw = state_payload.get("user_id")
        try:
            user_id = int(uid_raw)
        except (TypeError, ValueError):
            return _wechat_error_redirect("/login", "state_invalid")

        user = await get_user_service(db).get_user_by_id(user_id)
        if user is None or not user.is_active:
            return _wechat_error_redirect("/profile", "account_disabled")

        # 绑定 state 必须仍绑定在发起时的密码版本和当前设备会话上：
        # 管理员重置/用户改密后 token_version 已变，旧二维码不能继续绑定。
        try:
            expected_version = int(state_payload.get("token_version"))
        except (TypeError, ValueError):
            return _wechat_error_redirect("/profile", "state_invalid")
        if expected_version != user.token_version:
            return _wechat_error_redirect("/profile", "state_invalid")
        bind_sid = state_payload.get("sid")
        if (
            not bind_sid
            or await user_session_service.get_valid_session(db, bind_sid, user_id)
            is None
        ):
            return _wechat_error_redirect("/profile", "state_invalid")

        existing_openid = await wechat_auth_service.get_binding_by_openid(
            db, identity.openid
        )
        if existing_openid is not None:
            if existing_openid.user_id == user_id:
                # 重复扫码：同一账号同一微信视为成功，不发第二张绑定。
                await wechat_auth_service.touch_wechat_login(db, existing_openid)
                return _wechat_ticket_redirect(
                    user_id,
                    "bind",
                    redirect,
                    state_payload.get("device_id"),
                    token_version=user.token_version,
                    sid=bind_sid,
                )
            return _wechat_error_redirect("/profile", "wechat_already_bound")

        existing_user = await wechat_auth_service.get_binding_by_user(db, user_id)
        if existing_user is not None:
            return _wechat_error_redirect("/profile", "account_already_bound")

        try:
            binding = await wechat_auth_service.bind_wechat(db, user_id, identity)
        except WechatBindingError as exc:
            return _wechat_error_redirect("/profile", exc.code)
        await wechat_auth_service.touch_wechat_login(db, binding)
        return _wechat_ticket_redirect(
            user_id,
            "bind",
            redirect,
            state_payload.get("device_id"),
            token_version=user.token_version,
            sid=bind_sid,
        )

    # 登录/注册模式：先判断这个微信是否已绑定账号。绑定过就直接登录；
    # 未绑定只发 pending Cookie 引导填资料注册，绝不在这里写用户/绑定行。
    binding = await wechat_auth_service.get_binding_by_openid(db, identity.openid)
    if binding is not None:
        user = await get_user_service(db).get_user_by_id(binding.user_id)
        if user is None or not user.is_active:
            return _wechat_error_redirect("/login", "account_disabled")
        await wechat_auth_service.touch_wechat_login(db, binding)
        return _wechat_ticket_redirect(
            user.id,
            "login",
            redirect,
            state_payload.get("device_id"),
            token_version=user.token_version,
        )

    return _wechat_pending_redirect(identity, mode, redirect)


@router.get(
    "/wechat/pending",
    response_model=WechatPendingResponse,
    summary="读取扫码待注册资料",
    description="注册页通过 HttpOnly Cookie 读取微信昵称/头像，凭证不落库",
)
async def wechat_pending(
    request: Request,
    response: Response,
    db: DatabaseSession,
) -> WechatPendingResponse:
    response.headers["Cache-Control"] = "no-store"
    setting = await get_or_create_site_setting(db)
    if not _wechat_enabled(setting):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "disabled", "message": "微信登录未开启"},
        )

    token = request.cookies.get(wechat_auth_service.PENDING_COOKIE)
    payload = wechat_auth_service.decode_pending_token(token)
    if payload is None or _identity_from_pending(payload) is None:
        raise _pending_expired()

    try:
        expires_in = max(
            0,
            int(payload.get("exp"))
            - int(datetime.now(timezone.utc).timestamp()),
        )
    except (TypeError, ValueError):
        raise _pending_expired() from None
    return WechatPendingResponse(
        nickname=payload.get("nickname"),
        avatar_url=payload.get("avatar_url"),
        expires_in=expires_in,
    )


@router.post(
    "/wechat/register",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
    summary="扫码注册",
    description="用 pending 凭证创建账号并绑定微信（同一个事务，失败整体回滚）",
)
async def wechat_register(
    payload: WechatRegisterRequest,
    response: Response,
    db: DatabaseSession,
    request: Request,
) -> TokenResponse:
    setting = await _require_wechat_enabled(db)
    pending_payload = wechat_auth_service.decode_pending_token(
        request.cookies.get(wechat_auth_service.PENDING_COOKIE)
    )
    identity = _identity_from_pending(pending_payload or {})
    if (
        identity is None
        or pending_payload.get("appid") != settings.WECHAT_APP_ID
    ):
        raise _pending_expired()

    # openid 已绑定账号：返回 409，前端引导用户走邮箱登录后在个人中心绑定。
    existing_binding = await wechat_auth_service.get_binding_by_openid(
        db, identity.openid, pending_payload.get("appid")
    )
    if existing_binding is not None:
        raise _wechat_conflict("wechat_already_bound", "该微信已绑定其他账号")

    user_service = get_user_service(db)
    # 不自动把微信绑到邮箱已有账号：账号归属必须由用户用密码证明。
    if await user_service.get_user_by_email(payload.email) is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="该邮箱已注册，请先使用邮箱密码登录后在个人中心绑定微信",
        )

    user_data = UserRegister(
        email=payload.email,
        username=payload.username,
        password=payload.password,
        device_id=payload.device_id,
    )
    user = await user_service.register_user(
        user_data,
        can_publish=setting.registration_default_can_publish,
        can_accept=setting.registration_default_can_accept,
    )
    try:
        await wechat_auth_service.bind_wechat(
            db,
            user.id,
            identity,
            appid=pending_payload.get("appid"),
        )
    except WechatBindingError as exc:
        # bind_wechat 在唯一约束冲突时已回滚整个事务，用户行一并撤销。
        raise _wechat_conflict(exc.code, exc.message) from exc

    session, revoked_sids = await user_session_service.start_session(
        db,
        user,
        device_id=payload.device_id,
        user_agent=request.headers.get("user-agent"),
        ip_address=client_ip_from_request(request),
    )
    await _close_revoked_sessions(user.id, revoked_sids)

    tokens = user_service.create_tokens(
        user,
        session.sid,
        refresh_expires_days=normalize_login_session_days(
            setting.login_session_days
        ),
    )
    wechat_auth_service.clear_wechat_cookie(
        response, wechat_auth_service.PENDING_COOKIE
    )
    return TokenResponse(
        access_token=tokens["access_token"],
        refresh_token=tokens["refresh_token"],
        token_type=tokens["token_type"],
        expires_in=tokens["expires_in"],
        user=await _user_response(db, user),
    )


@router.post(
    "/wechat/exchange",
    response_model=TokenResponse,
    summary="微信扫码换票",
    description="callback 写入的 HttpOnly ticket 换取正常 JWT 登录态",
)
async def wechat_exchange(
    response: Response,
    db: DatabaseSession,
    request: Request,
) -> TokenResponse:
    setting = await get_or_create_site_setting(db)
    if not _wechat_enabled(setting):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "disabled", "message": "微信登录未开启"},
        )

    ticket_payload = wechat_auth_service.decode_ticket_token(
        request.cookies.get(wechat_auth_service.TICKET_COOKIE)
    )
    if ticket_payload is None:
        raise _ticket_expired()
    try:
        user_id = int(ticket_payload.get("user_id"))
    except (TypeError, ValueError):
        raise _ticket_expired() from None

    user = await get_user_service(db).get_user_by_id(user_id)
    if user is None:
        raise _ticket_expired()
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "account_disabled", "message": "账户已被禁用"},
        )

    # ticket 必须仍属于签发时的密码版本；改密码/管理员重置后旧 ticket 立即失效。
    try:
        ticket_version = int(ticket_payload.get("token_version"))
    except (TypeError, ValueError):
        raise _ticket_expired() from None
    if ticket_version != user.token_version:
        raise _ticket_expired()

    binding = await wechat_auth_service.get_binding_by_user(db, user.id)
    if binding is None:
        # 回调后、换票前被解绑/管理员重置：ticket 立即失效，不能继续签发登录态。
        raise _ticket_expired()
    await wechat_auth_service.touch_wechat_login(db, binding)

    mode = ticket_payload.get("mode")
    revoked_sids: list[str] = []
    if mode == "bind":
        # 绑定换票复用发起绑定时的当前设备会话，不再新占设备名额、
        # 也不轮换 sid（避免同浏览器其他标签页的旧令牌突然失效）。
        bind_sid = ticket_payload.get("sid")
        session = (
            await user_session_service.get_valid_session(db, bind_sid, user.id)
            if bind_sid
            else None
        )
        if session is None:
            raise _ticket_expired()
    else:
        session, revoked_sids = await user_session_service.start_session(
            db,
            user,
            device_id=ticket_payload.get("device_id"),
            user_agent=request.headers.get("user-agent"),
            ip_address=client_ip_from_request(request),
        )
    await _close_revoked_sessions(user.id, revoked_sids)

    tokens = get_user_service(db).create_tokens(
        user,
        session.sid,
        refresh_expires_days=normalize_login_session_days(
            setting.login_session_days
        ),
    )
    wechat_auth_service.clear_wechat_cookie(
        response, wechat_auth_service.TICKET_COOKIE
    )
    return TokenResponse(
        access_token=tokens["access_token"],
        refresh_token=tokens["refresh_token"],
        token_type=tokens["token_type"],
        expires_in=tokens["expires_in"],
        user=await _user_response(db, user),
    )


@router.get(
    "/wechat/binding",
    response_model=WechatBindingResponse,
    summary="当前账号微信绑定状态",
    description="总开关关闭时仍可读取，便于个人中心展示并解绑",
)
async def get_wechat_binding(
    current_user: CurrentUser,
    response: Response,
    db: DatabaseSession,
) -> WechatBindingResponse:
    response.headers["Cache-Control"] = "no-store"
    setting = await get_or_create_site_setting(db)
    binding = await wechat_auth_service.get_binding_by_user(db, current_user.id)
    return WechatBindingResponse(
        bound=binding is not None,
        nickname=binding.nickname if binding else None,
        avatar_url=binding.avatar_url if binding else None,
        bound_at=binding.bound_at if binding else None,
        last_login_at=binding.last_login_at if binding else None,
        enabled=_wechat_enabled(setting),
    )


@router.post(
    "/wechat/unbind",
    response_model=MessageResponse,
    summary="解除微信绑定",
    description="验证当前密码后解绑，并让该账号的其他设备立即退出",
)
async def wechat_unbind(
    payload: WechatUnbindRequest,
    current_user: CurrentUser,
    current_sid: CurrentSessionId,
    db: DatabaseSession,
) -> MessageResponse:
    # 解绑独立于总开关：后台关闭微信入口后，已绑定用户仍能自行解除。
    enforce_user_limit(
        current_user.id,
        "wechat_bind_password",
        5,
        60,
        code="wechat_bind_rate_limited",
    )
    if not await averify_password(payload.current_password, current_user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="当前密码错误",
        )

    binding = await wechat_auth_service.get_binding_by_user(db, current_user.id)
    if binding is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="当前账号未绑定微信",
        )
    await wechat_auth_service.unbind_wechat(db, current_user.id)

    # 微信解绑属于账号安全事件：其他设备的登录态立即失效，当前设备保持。
    revoked_sids = await user_session_service.revoke_others(
        db, current_user.id, keep_sid=current_sid, reason="wechat_unbound"
    )
    await _close_revoked_sessions(
        current_user.id,
        revoked_sids,
        code=user_session_service.WS_CLOSE_SESSION_INVALIDATED,
        reason="wechat unbound",
    )
    return MessageResponse(message="微信绑定已解除", success=True)
