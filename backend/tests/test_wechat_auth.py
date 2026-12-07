"""微信扫码登录/注册/绑定（Phase 1）后端测试。

微信接口全部通过 monkeypatch 模拟，不发起任何真实网络请求；本文件只使用
conftest 派生出的本地 MySQL 测试库。
"""

from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse

import pytest
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import verify_token
from app.models.site_setting import SiteSetting
from app.models.user import User
from app.models.user_session import UserSession
from app.models.user_wechat_binding import UserWechatBinding
from app.services import wechat_auth_service
from app.services.wechat_auth_service import WechatIdentity
from tests.conftest import auth_header

TEST_APPID = "wx_local_test_appid"
TEST_APP_SECRET = "local_test_app_secret"
TEST_REDIRECT_URI = "https://api.example.test/api/v1/auth/wechat/callback"


@pytest.fixture
def wechat_configured(monkeypatch):
    """配置微信参数（全部是本地假值），并允许 http 测试客户端携带 Cookie。"""
    monkeypatch.setattr(settings, "WECHAT_APP_ID", TEST_APPID)
    monkeypatch.setattr(
        settings, "WECHAT_APP_SECRET", SecretStr(TEST_APP_SECRET)
    )
    monkeypatch.setattr(settings, "WECHAT_REDIRECT_URI", TEST_REDIRECT_URI)
    monkeypatch.setattr(settings, "WECHAT_COOKIE_SECURE", False)
    yield


async def _set_master_switch(db: AsyncSession, enabled: bool) -> None:
    setting = (
        await db.execute(select(SiteSetting).where(SiteSetting.id == 1))
    ).scalar_one()
    setting.wechat_auth_enabled = enabled
    await db.commit()


@pytest.fixture
async def wechat_enabled(wechat_configured, db_session: AsyncSession):
    await _set_master_switch(db_session, True)
    yield


def _state_from_response(data: dict) -> str:
    return parse_qs(urlparse(data["authorize_url"]).query)["state"][0]


class _FakeWechatResponse:
    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def json(self) -> dict:
        return self._payload


class _FakeWechatClient:
    """替身 AsyncClient：按顺序返回预设响应，并记录请求以断言没有重试。"""

    def __init__(self, responses: list[_FakeWechatResponse], **kwargs) -> None:
        self.responses = responses
        self.calls: list[tuple[str, dict]] = []
        self.kwargs = kwargs

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None

    async def get(self, url: str, params: dict) -> _FakeWechatResponse:
        self.calls.append((url, dict(params)))
        return self.responses.pop(0)


async def _authorize(
    client: AsyncClient,
    *,
    mode: str = "login",
    redirect: str = "/",
    device_id: str | None = None,
    token: dict | None = None,
    current_password: str | None = None,
) -> tuple[dict, str]:
    if current_password is not None:
        resp = await client.post(
            "/auth/wechat/bind/authorize",
            json={
                "current_password": current_password,
                "device_id": device_id,
                "redirect": redirect,
            },
            headers=auth_header(token or {}),
        )
    else:
        payload = {"mode": mode, "redirect": redirect}
        if device_id is not None:
            payload["device_id"] = device_id
        resp = await client.post("/auth/wechat/authorize", json=payload)
    assert resp.status_code == 200, resp.text
    return resp.json(), _state_from_response(resp.json())


async def _callback(
    client: AsyncClient, state: str, *, code: str = "fake-code"
):
    return await client.get(
        "/auth/wechat/callback", params={"code": code, "state": state}
    )


def _mock_identity(
    monkeypatch,
    *,
    openid: str,
    nickname: str = "微信玩家",
    avatar_url: str = "https://example.test/avatar.png",
    unionid: str | None = "unionid-test",
) -> WechatIdentity:
    identity = WechatIdentity(
        openid=openid,
        unionid=unionid,
        nickname=nickname,
        avatar_url=avatar_url,
    )
    calls: list[str] = []

    async def fake_exchange(code: str) -> WechatIdentity:
        calls.append(code)
        return identity

    monkeypatch.setattr(
        wechat_auth_service, "exchange_code_and_fetch_profile", fake_exchange
    )
    return identity


def _cookie_header(response, name: str) -> str | None:
    for raw in response.headers.get_list("set-cookie"):
        if raw.startswith(f"{name}="):
            return raw
    return None


def _assert_cookie_flags(raw: str) -> None:
    lowered = raw.lower()
    assert "httponly" in lowered
    assert "samesite=lax" in lowered
    assert "path=/api/v1/auth/wechat" in lowered


async def _count(db: AsyncSession, model) -> int:
    await db.commit()
    return (
        await db.execute(select(func.count()).select_from(model))
    ).scalar_one()


async def _create_binding(
    db: AsyncSession,
    user_id: int,
    openid: str,
    *,
    nickname: str = "微信玩家",
    avatar_url: str | None = "https://example.test/avatar.png",
) -> UserWechatBinding:
    binding = UserWechatBinding(
        user_id=user_id,
        appid=TEST_APPID,
        openid=openid,
        unionid=None,
        nickname=nickname,
        avatar_url=avatar_url,
        bound_at=datetime.now(timezone.utc).replace(tzinfo=None),
    )
    db.add(binding)
    await db.commit()
    return binding


async def _register_plain_user(
    client: AsyncClient, make_captcha, email: str, username: str, password: str = "TestPass123"
) -> dict:
    resp = await client.post(
        "/auth/register",
        json={
            "email": email,
            "username": username,
            "password": password,
            **make_captcha(),
        },
    )
    assert resp.status_code in (200, 201), resp.text
    return resp.json()


# =============================================================================
# 状态 / 授权
# =============================================================================


async def test_wechat_status_off_by_default(client: AsyncClient):
    resp = await client.get("/auth/wechat/status")
    assert resp.status_code == 200
    assert resp.json() == {"enabled": False, "configured": False}


async def test_wechat_status_configured_but_toggle_off(
    client: AsyncClient, wechat_configured
):
    resp = await client.get("/auth/wechat/status")
    assert resp.status_code == 200
    assert resp.json() == {"enabled": False, "configured": True}


async def test_wechat_status_enabled_requires_toggle_and_config(
    client: AsyncClient, wechat_enabled
):
    resp = await client.get("/auth/wechat/status")
    assert resp.status_code == 200
    assert resp.json() == {"enabled": True, "configured": True}


async def test_wechat_status_toggle_on_without_config_stays_disabled(
    client: AsyncClient, db_session: AsyncSession, monkeypatch
):
    monkeypatch.setattr(settings, "WECHAT_APP_ID", "")
    monkeypatch.setattr(settings, "WECHAT_APP_SECRET", SecretStr(""))
    monkeypatch.setattr(settings, "WECHAT_REDIRECT_URI", "")
    await _set_master_switch(db_session, True)
    resp = await client.get("/auth/wechat/status")
    assert resp.status_code == 200
    assert resp.json() == {"enabled": False, "configured": False}


def test_wechat_normalize_redirect_rejects_open_redirects():
    cases = {
        "/orders?tab=mine": "/orders?tab=mine",
        "/profile": "/profile",
        "": "/",
        "orders": "/",
        "//evil.example/path": "/",
        "https://evil.example/path": "/",
        "\\\\evil.example\\path": "/",
        "/safe\\evil": "/",
        "/line\nbreak": "/",
        "/%2f%2fevil.example/path": "/",
        "/%252f%252fevil.example/path": "/",
    }
    for raw, expected in cases.items():
        assert wechat_auth_service.normalize_redirect(raw) == expected


async def test_wechat_userinfo_failure_does_not_block_identity(
    wechat_configured, monkeypatch
):
    fake = _FakeWechatClient(
        [
            _FakeWechatResponse(
                {
                    "access_token": "fake-access-token",
                    "openid": "openid-userinfo-error",
                    "unionid": "union-token",
                    "errcode": 0,
                }
            ),
            _FakeWechatResponse(
                {"errcode": 40003, "errmsg": "invalid openid"}
            ),
        ]
    )
    monkeypatch.setattr(
        wechat_auth_service.httpx,
        "AsyncClient",
        lambda **kwargs: fake,
    )

    identity = await wechat_auth_service.exchange_code_and_fetch_profile(
        "fake-code"
    )
    assert identity.openid == "openid-userinfo-error"
    assert identity.unionid == "union-token"
    assert identity.nickname is None
    assert identity.avatar_url is None
    # 恰好两次请求：code 换 token + userinfo，失败不重试。
    assert len(fake.calls) == 2
    token_url, token_params = fake.calls[0]
    assert token_url == wechat_auth_service.TOKEN_URL
    assert token_params["appid"] == TEST_APPID
    assert token_params["secret"] == TEST_APP_SECRET
    assert token_params["grant_type"] == "authorization_code"
    assert fake.calls[1][0] == wechat_auth_service.USERINFO_URL
    assert fake.calls[1][1]["lang"] == "zh_CN"


async def test_wechat_exchange_missing_openid_always_raises(
    wechat_configured, monkeypatch
):
    fake = _FakeWechatClient(
        [_FakeWechatResponse({"access_token": "fake-access-token", "errcode": 0})]
    )
    monkeypatch.setattr(
        wechat_auth_service.httpx,
        "AsyncClient",
        lambda **kwargs: fake,
    )

    with pytest.raises(wechat_auth_service.WechatAPIError):
        await wechat_auth_service.exchange_code_and_fetch_profile("fake-code")
    assert len(fake.calls) == 1


async def test_admin_site_wechat_toggle_persists_and_is_public(
    client: AsyncClient, admin_user: dict
):
    resp = await client.put(
        "/admin/site/settings",
        json={"site_name": "微信站", "wechat_auth_enabled": True},
        headers=auth_header(admin_user),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["wechat_auth_enabled"] is True
    public = await client.get("/site/settings")
    assert public.json()["wechat_auth_enabled"] is True

    # 不传该字段时不改动，显式 false 必须生效。
    resp = await client.put(
        "/admin/site/settings",
        json={"site_name": "微信站改名"},
        headers=auth_header(admin_user),
    )
    assert resp.json()["wechat_auth_enabled"] is True
    resp = await client.put(
        "/admin/site/settings",
        json={"site_name": "微信站改名", "wechat_auth_enabled": False},
        headers=auth_header(admin_user),
    )
    assert resp.json()["wechat_auth_enabled"] is False


async def test_wechat_authorize_login_and_register_with_state_cookie(
    client: AsyncClient, wechat_enabled
):
    for mode in ("login", "register"):
        resp = await client.post(
            "/auth/wechat/authorize",
            json={
                "mode": mode,
                "redirect": "/orders",
                "device_id": "device-1",
            },
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        state = _state_from_response(data)
        assert data["authorize_url"].startswith(
            "https://open.weixin.qq.com/connect/qrconnect?"
        )
        assert data["appid"] == TEST_APPID
        assert data["redirect_uri"] == TEST_REDIRECT_URI
        assert data["scope"] == "snsapi_login"
        assert data["expires_in"] == settings.WECHAT_STATE_TTL_SECONDS
        assert state == data["state"]
        # URL state 必须是短 hex 摘要，不能把长 JWT 放进微信 state 参数。
        assert len(state) == 32
        assert all(ch in "0123456789abcdef" for ch in state)

        query = parse_qs(urlparse(data["authorize_url"]).query)
        assert query["appid"] == [TEST_APPID]
        assert query["redirect_uri"] == [TEST_REDIRECT_URI]
        assert query["scope"] == ["snsapi_login"]
        assert query["response_type"] == ["code"]
        assert query["state"] == [state]

        raw_cookie = _cookie_header(
            resp, wechat_auth_service.STATE_COOKIE
        )
        assert raw_cookie is not None
        _assert_cookie_flags(raw_cookie)
        # Cookie 内容确认 mode/redirect/device_id 都写进了签名令牌。
        token_value = raw_cookie.split(";", 1)[0].split("=", 1)[1]
        payload = wechat_auth_service.decode_state_token(token_value)
        assert payload is not None
        assert payload["mode"] == mode
        assert payload["redirect"] == "/orders"
        assert payload["device_id"] == "device-1"


async def test_wechat_callback_rejects_missing_and_mismatched_state(
    client: AsyncClient, wechat_enabled, monkeypatch
):
    async def must_not_be_called(code: str):
        raise AssertionError("invalid state must not reach WeChat API")

    monkeypatch.setattr(
        wechat_auth_service,
        "exchange_code_and_fetch_profile",
        must_not_be_called,
    )

    resp = await client.get("/auth/wechat/callback")
    assert resp.status_code == 302
    assert resp.headers["location"] == "/login?wechat_error=state_invalid"

    # state Cookie 与查询参数不一致：直接拒绝，且清掉 state Cookie。
    _, state = await _authorize(client)
    other_state = wechat_auth_service.build_state_token("login", "/")
    resp = await _callback(client, other_state, code="fake-code")
    assert resp.status_code == 302
    assert resp.headers["location"] == "/login?wechat_error=state_invalid"
    cleared = _cookie_header(resp, wechat_auth_service.STATE_COOKIE)
    assert cleared is not None
    assert "max-age=0" in cleared.lower()


# =============================================================================
# 未绑定：扫码 -> 注册页 -> 注册
# =============================================================================


async def test_wechat_unbound_login_redirects_to_register_without_writing_rows(
    client: AsyncClient,
    wechat_enabled,
    db_session: AsyncSession,
    monkeypatch,
):
    identity = _mock_identity(monkeypatch, openid="openid-unbound")
    _, state = await _authorize(
        client, mode="login", redirect="/orders", device_id="dev-unbound"
    )
    resp = await _callback(client, state)

    assert resp.status_code == 302
    location = urlparse(resp.headers["location"])
    assert location.path == "/wechat/register"
    query = parse_qs(location.query)
    assert query["from"] == ["login"]
    assert query["redirect"] == ["/orders"]

    pending_cookie = _cookie_header(
        resp, wechat_auth_service.PENDING_COOKIE
    )
    assert pending_cookie is not None
    _assert_cookie_flags(pending_cookie)
    pending_value = pending_cookie.split(";", 1)[0].split("=", 1)[1]
    decoded = wechat_auth_service.decode_pending_token(pending_value)
    assert decoded is not None
    assert decoded["openid"] == identity.openid
    assert decoded["appid"] == TEST_APPID

    # 未完成注册前不落任何用户/绑定行。
    assert await _count(db_session, User) == 0
    assert await _count(db_session, UserWechatBinding) == 0

    pending_resp = await client.get("/auth/wechat/pending")
    assert pending_resp.status_code == 200
    data = pending_resp.json()
    assert data["nickname"] == identity.nickname
    assert data["avatar_url"] == identity.avatar_url
    assert data["expires_in"] > 0


async def test_wechat_register_success_creates_user_binding_and_session(
    client: AsyncClient,
    wechat_enabled,
    db_session: AsyncSession,
    monkeypatch,
):
    _mock_identity(monkeypatch, openid="openid-register-success")
    _, state = await _authorize(
        client, mode="register", redirect="/profile", device_id="dev-reg"
    )
    callback = await _callback(client, state)
    assert callback.headers["location"].startswith("/wechat/register?")

    resp = await client.post(
        "/auth/wechat/register",
        json={
            "email": "wxregister@example.com",
            "username": "  微信新用户  ",
            "password": "StrongPass1",
            "device_id": "dev-reg",
        },
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert data["access_token"] and data["refresh_token"]
    assert data["user"]["email"] == "wxregister@example.com"
    assert data["user"]["username"] == "微信新用户"

    # 结束测试侧可能存在的旧快照事务，确保能看到请求事务刚提交的数据。
    await db_session.commit()
    user = (
        await db_session.execute(
            select(User).where(User.email == "wxregister@example.com")
        )
    ).scalar_one()
    binding = (
        await db_session.execute(
            select(UserWechatBinding).where(UserWechatBinding.user_id == user.id)
        )
    ).scalar_one()
    assert binding.openid == "openid-register-success"
    assert binding.appid == TEST_APPID
    assert binding.nickname == "微信玩家"

    session = (
        await db_session.execute(
            select(UserSession).where(
                UserSession.user_id == user.id,
                UserSession.device_id == "dev-reg",
                UserSession.revoked_at.is_(None),
            )
        )
    ).scalar_one()
    assert session.sid == verify_token(data["access_token"])["sid"]

    cleared = _cookie_header(resp, wechat_auth_service.PENDING_COOKIE)
    assert cleared is not None and "max-age=0" in cleared.lower()


async def test_wechat_register_email_conflict_keeps_pending_usable(
    client: AsyncClient,
    wechat_enabled,
    db_session: AsyncSession,
    make_captcha,
    monkeypatch,
):
    await _register_plain_user(
        client, make_captcha, "existing@example.com", "ExistingUser"
    )
    _mock_identity(monkeypatch, openid="openid-email-conflict")
    _, state = await _authorize(client, mode="register")
    assert (await _callback(client, state)).status_code == 302

    resp = await client.post(
        "/auth/wechat/register",
        json={
            "email": "existing@example.com",
            "username": "AnotherName",
            "password": "StrongPass1",
        },
    )
    assert resp.status_code == 400
    assert "邮箱密码登录" in resp.json()["detail"]
    assert await _count(db_session, User) == 1
    assert await _count(db_session, UserWechatBinding) == 0

    # pending Cookie 未被消费：换一个邮箱仍可继续完成扫码注册。
    assert (await client.get("/auth/wechat/pending")).status_code == 200
    retry = await client.post(
        "/auth/wechat/register",
        json={
            "email": "wxretry@example.com",
            "username": "RetryUser",
            "password": "StrongPass1",
        },
    )
    assert retry.status_code == 201, retry.text
    assert await _count(db_session, User) == 2
    assert await _count(db_session, UserWechatBinding) == 1


async def test_wechat_register_duplicate_openid_only_creates_one_account(
    client: AsyncClient,
    wechat_enabled,
    db_session: AsyncSession,
    monkeypatch,
):
    identity = _mock_identity(monkeypatch, openid="openid-duplicate-register")
    _, state = await _authorize(client, mode="register")
    await _callback(client, state)
    first = await client.post(
        "/auth/wechat/register",
        json={
            "email": "firstwx@example.com",
            "username": "FirstWx",
            "password": "StrongPass1",
        },
    )
    assert first.status_code == 201, first.text
    assert await _count(db_session, User) == 1
    assert await _count(db_session, UserWechatBinding) == 1

    # 第二次提交同一个 openid 的 pending 凭证：只允许一个账号，返回 409。
    second_pending = wechat_auth_service.build_pending_token(identity)
    client.cookies.set(
        wechat_auth_service.PENDING_COOKIE,
        second_pending,
        path=wechat_auth_service.COOKIE_PATH,
    )
    second = await client.post(
        "/auth/wechat/register",
        json={
            "email": "secondwx@example.com",
            "username": "SecondWx",
            "password": "StrongPass1",
        },
    )
    assert second.status_code == 409
    assert second.json()["detail"]["code"] == "wechat_already_bound"
    assert await _count(db_session, User) == 1
    assert await _count(db_session, UserWechatBinding) == 1


# =============================================================================
# 绑定 / 登录
# =============================================================================


async def test_wechat_bind_requires_password_and_then_binds(
    client: AsyncClient,
    wechat_enabled,
    registered_user: dict,
    db_session: AsyncSession,
    monkeypatch,
):
    token = registered_user
    wrong = await client.post(
        "/auth/wechat/bind/authorize",
        json={"current_password": "WrongPass1", "redirect": "/profile"},
        headers=auth_header(token),
    )
    assert wrong.status_code == 400
    assert "当前密码错误" in wrong.json()["detail"]
    assert await _count(db_session, UserWechatBinding) == 0

    data, state = await _authorize(
        client,
        current_password="TestPass123",
        redirect="/profile/security",
        device_id="dev-bind",
        token=token,
    )
    # data["state"] 现在是 32 位 URL 摘要；完整上下文在 HttpOnly Cookie。
    state_cookie = client.cookies.get(wechat_auth_service.STATE_COOKIE)
    assert state_cookie is not None
    assert wechat_auth_service.state_url_value(state_cookie) == data["state"]
    payload = wechat_auth_service.decode_state_token(state_cookie)
    assert payload is not None
    assert payload["mode"] == "bind"
    assert payload["user_id"] == token["user"]["id"]
    assert payload["token_version"] == 0
    assert payload["sid"] == verify_token(token["access_token"])["sid"]
    # 绑定换票必须复用当前浏览器设备会话，不能多占一个设备名额。
    assert payload["device_id"] == "dev-bind"

    _mock_identity(monkeypatch, openid="openid-bind-success")
    callback = await _callback(client, state)
    assert callback.status_code == 302
    location = urlparse(callback.headers["location"])
    assert location.path == "/wechat/complete"
    query = parse_qs(location.query)
    assert query["mode"] == ["bind"]
    assert query["redirect"] == ["/profile/security"]

    ticket_cookie = _cookie_header(
        callback, wechat_auth_service.TICKET_COOKIE
    )
    assert ticket_cookie is not None
    _assert_cookie_flags(ticket_cookie)

    await db_session.commit()
    binding = (
        await db_session.execute(
            select(UserWechatBinding).where(
                UserWechatBinding.user_id == token["user"]["id"]
            )
        )
    ).scalar_one()
    assert binding.openid == "openid-bind-success"

    current_sid = verify_token(token["access_token"])["sid"]
    exchange = await client.post("/auth/wechat/exchange")
    assert exchange.status_code == 200, exchange.text
    assert exchange.json()["access_token"]
    assert verify_token(exchange.json()["access_token"])["sid"] == current_sid
    assert (
        _cookie_header(exchange, wechat_auth_service.TICKET_COOKIE) is not None
    )

    binding_resp = await client.get(
        "/auth/wechat/binding", headers=auth_header(exchange.json())
    )
    assert binding_resp.status_code == 200
    body = binding_resp.json()
    assert body["bound"] is True
    assert body["nickname"] == "微信玩家"
    assert body["enabled"] is True


async def test_wechat_bind_state_invalidated_by_password_version_change(
    client: AsyncClient,
    wechat_enabled,
    registered_user: dict,
    db_session: AsyncSession,
    monkeypatch,
):
    """绑定扫码后、回调前账号改密/被管理员重置：旧二维码不能继续绑定。"""
    data, state = await _authorize(
        client,
        current_password="TestPass123",
        redirect="/profile",
        token=registered_user,
    )
    user = (
        await db_session.execute(
            select(User).where(User.id == registered_user["user"]["id"])
        )
    ).scalar_one()
    user.token_version += 1
    await db_session.commit()

    _mock_identity(monkeypatch, openid="openid-after-password-change")
    callback = await _callback(client, state)
    assert callback.status_code == 302
    assert callback.headers["location"] == "/profile?wechat_error=state_invalid"
    assert await _count(db_session, UserWechatBinding) == 0


async def test_wechat_openid_bound_to_another_user_is_rejected(
    client: AsyncClient,
    wechat_enabled,
    registered_user: dict,
    db_session: AsyncSession,
    make_captcha,
    monkeypatch,
):
    owner_id = registered_user["user"]["id"]
    await _create_binding(db_session, owner_id, "openid-owned-by-a")

    other = await _register_plain_user(
        client, make_captcha, "bindother@example.com", "BindOther"
    )
    _, state = await _authorize(
        client, current_password="TestPass123", token=other
    )
    _mock_identity(monkeypatch, openid="openid-owned-by-a")
    callback = await _callback(client, state)

    assert callback.status_code == 302
    assert callback.headers["location"] == (
        "/profile?wechat_error=wechat_already_bound"
    )
    assert (
        await db_session.execute(
            select(UserWechatBinding).where(
                UserWechatBinding.user_id == other["user"]["id"]
            )
        )
    ).scalar_one_or_none() is None
    assert await _count(db_session, UserWechatBinding) == 1


async def test_wechat_user_already_bound_does_not_replace_binding(
    client: AsyncClient,
    wechat_enabled,
    registered_user: dict,
    db_session: AsyncSession,
    monkeypatch,
):
    user_id = registered_user["user"]["id"]
    await _create_binding(db_session, user_id, "openid-old")
    _, state = await _authorize(
        client, current_password="TestPass123", token=registered_user
    )
    _mock_identity(monkeypatch, openid="openid-new")
    callback = await _callback(client, state)

    assert callback.status_code == 302
    assert callback.headers["location"] == (
        "/profile?wechat_error=account_already_bound"
    )
    await db_session.commit()
    binding = (
        await db_session.execute(
            select(UserWechatBinding).where(UserWechatBinding.user_id == user_id)
        )
    ).scalar_one()
    assert binding.openid == "openid-old"
    assert await _count(db_session, UserWechatBinding) == 1


async def test_wechat_bound_login_returns_tokens_and_updates_last_login(
    client: AsyncClient,
    wechat_enabled,
    registered_user: dict,
    db_session: AsyncSession,
    monkeypatch,
):
    user_id = registered_user["user"]["id"]
    await _create_binding(db_session, user_id, "openid-bound-login")
    _mock_identity(monkeypatch, openid="openid-bound-login")
    _, state = await _authorize(client, mode="login", device_id="dev-login")
    callback = await _callback(client, state)

    location = urlparse(callback.headers["location"])
    assert location.path == "/wechat/complete"
    assert parse_qs(location.query)["mode"] == ["login"]

    exchange = await client.post("/auth/wechat/exchange")
    assert exchange.status_code == 200, exchange.text
    body = exchange.json()
    assert body["user"]["id"] == user_id
    assert verify_token(body["access_token"])["sid"]

    await db_session.commit()
    db_session.expire_all()
    binding = (
        await db_session.execute(
            select(UserWechatBinding).where(UserWechatBinding.user_id == user_id)
        )
    ).scalar_one()
    assert binding.last_login_at is not None


async def test_wechat_exchange_rejects_ticket_after_binding_is_removed(
    client: AsyncClient,
    wechat_enabled,
    registered_user: dict,
    db_session: AsyncSession,
):
    """回调后、换票前账号被解绑/管理员重置：ticket 必须立即失效。"""
    user_id = registered_user["user"]["id"]
    await _create_binding(db_session, user_id, "openid-removed-before-exchange")
    ticket = wechat_auth_service.build_ticket_token(user_id, "login", "/", None)
    client.cookies.set(
        wechat_auth_service.TICKET_COOKIE,
        ticket,
        path=wechat_auth_service.COOKIE_PATH,
    )
    await wechat_auth_service.unbind_wechat(db_session, user_id)
    await db_session.commit()

    resp = await client.post("/auth/wechat/exchange")
    assert resp.status_code == 401
    assert resp.json()["detail"]["code"] == "wechat_ticket_expired"


async def test_wechat_disabled_user_gets_error_redirect_and_no_ticket(
    client: AsyncClient,
    wechat_enabled,
    registered_user: dict,
    db_session: AsyncSession,
    monkeypatch,
):
    user_id = registered_user["user"]["id"]
    await _create_binding(db_session, user_id, "openid-disabled-user")
    user = (
        await db_session.execute(select(User).where(User.id == user_id))
    ).scalar_one()
    user.is_active = False
    await db_session.commit()

    _mock_identity(monkeypatch, openid="openid-disabled-user")
    _, state = await _authorize(client, mode="login")
    callback = await _callback(client, state)
    assert callback.status_code == 302
    assert callback.headers["location"] == (
        "/login?wechat_error=account_disabled"
    )
    assert (
        _cookie_header(callback, wechat_auth_service.TICKET_COOKIE) is None
    )


async def test_wechat_exchange_rejects_invalid_and_expired_tickets(
    client: AsyncClient, wechat_enabled, registered_user: dict, db_session: AsyncSession
):
    resp = await client.post("/auth/wechat/exchange")
    assert resp.status_code == 401
    assert resp.json()["detail"]["code"] == "wechat_ticket_expired"

    user_id = registered_user["user"]["id"]
    expired = wechat_auth_service.build_ticket_token(
        user_id, "login", "/", None, ttl=-1
    )
    client.cookies.set(
        wechat_auth_service.TICKET_COOKIE,
        expired,
        path=wechat_auth_service.COOKIE_PATH,
    )
    resp = await client.post("/auth/wechat/exchange")
    assert resp.status_code == 401
    assert resp.json()["detail"]["code"] == "wechat_ticket_expired"

    ghost = wechat_auth_service.build_ticket_token(
        999999, "login", "/", None
    )
    client.cookies.set(
        wechat_auth_service.TICKET_COOKIE,
        ghost,
        path=wechat_auth_service.COOKIE_PATH,
    )
    resp = await client.post("/auth/wechat/exchange")
    assert resp.status_code == 401


# =============================================================================
# 解绑 / 总开关 / 管理员重置
# =============================================================================


async def test_wechat_unbind_wrong_password_then_success_revokes_other_sessions(
    client: AsyncClient,
    wechat_configured,
    registered_user: dict,
    db_session: AsyncSession,
):
    user_id = registered_user["user"]["id"]
    await _create_binding(db_session, user_id, "openid-unbind")

    current = await client.post(
        "/auth/login",
        json={
            "email": registered_user["user"]["email"],
            "password": "TestPass123",
            "device_id": "device-current",
        },
    )
    assert current.status_code == 200
    other = await client.post(
        "/auth/login",
        json={
            "email": registered_user["user"]["email"],
            "password": "TestPass123",
            "device_id": "device-other",
        },
    )
    assert other.status_code == 200

    wrong = await client.post(
        "/auth/wechat/unbind",
        json={"current_password": "WrongPass1"},
        headers=auth_header(current.json()),
    )
    assert wrong.status_code == 400
    assert "当前密码错误" in wrong.json()["detail"]

    ok = await client.post(
        "/auth/wechat/unbind",
        json={"current_password": "TestPass123"},
        headers=auth_header(current.json()),
    )
    assert ok.status_code == 200
    assert ok.json()["message"] == "微信绑定已解除"
    assert await _count(db_session, UserWechatBinding) == 0

    current_sid = verify_token(current.json()["access_token"])["sid"]
    rows = (
        await db_session.execute(
            select(UserSession).where(UserSession.user_id == user_id)
        )
    ).scalars().all()
    for row in rows:
        if row.sid == current_sid:
            assert row.revoked_at is None
        else:
            assert row.revoked_reason == "wechat_unbound"
    assert any(row.revoked_reason == "wechat_unbound" for row in rows)


async def test_wechat_master_switch_off_blocks_new_flows_but_binding_read_and_unbind_work(
    client: AsyncClient,
    wechat_configured,
    registered_user: dict,
    db_session: AsyncSession,
):
    user_id = registered_user["user"]["id"]
    await _create_binding(db_session, user_id, "openid-switch-off")

    resp = await client.post("/auth/wechat/authorize", json={"mode": "login"})
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == "disabled"

    callback = await client.get(
        "/auth/wechat/callback", params={"code": "x", "state": "x"}
    )
    assert callback.status_code == 302
    assert callback.headers["location"] == "/login?wechat_error=disabled"

    pending = wechat_auth_service.build_pending_token(
        WechatIdentity(openid="openid-off", nickname="离线微信")
    )
    client.cookies.set(
        wechat_auth_service.PENDING_COOKIE,
        pending,
        path=wechat_auth_service.COOKIE_PATH,
    )
    blocked = await client.post(
        "/auth/wechat/register",
        json={
            "email": "switchoff@example.com",
            "username": "SwitchOff",
            "password": "StrongPass1",
        },
    )
    assert blocked.status_code == 403
    assert await _count(db_session, User) == 1

    binding_resp = await client.get(
        "/auth/wechat/binding", headers=auth_header(registered_user)
    )
    assert binding_resp.status_code == 200
    body = binding_resp.json()
    assert body["bound"] is True
    assert body["enabled"] is False

    ok = await client.post(
        "/auth/wechat/unbind",
        json={"current_password": "TestPass123"},
        headers=auth_header(registered_user),
    )
    assert ok.status_code == 200
    assert await _count(db_session, UserWechatBinding) == 0


async def test_admin_reset_password_removes_wechat_binding(
    client: AsyncClient,
    registered_user: dict,
    admin_user: dict,
    db_session: AsyncSession,
):
    user_id = registered_user["user"]["id"]
    await _create_binding(db_session, user_id, "openid-admin-reset")

    resp = await client.post(
        f"/admin/users/{user_id}/reset-password",
        json={"password": "NewStrongPass1"},
        headers=auth_header(admin_user),
    )
    assert resp.status_code == 200
    assert "微信绑定已解除" in resp.json()["message"]
    assert await _count(db_session, UserWechatBinding) == 0
