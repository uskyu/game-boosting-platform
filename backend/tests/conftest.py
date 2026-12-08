"""Shared test fixtures. Uses a dedicated test database in the same MySQL."""

import asyncio
import os
from typing import AsyncGenerator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.core.post_commit import drain_registry, start_registry, stop_registry
from app.db import session as db_session_module
from app.db.session import get_async_session
from app.main import app
from app.models.base import Base
from app.services import captcha_service, rate_limit_service

# 反自动化限流默认在测试里关闭：既有用例大量连续调用列表/摘要/验证码接口，
# 开启会让与被测行为无关的用例触发 429。需要验证限流的用例显式请求
# ``rate_limits_enabled`` fixture。
settings.RATE_LIMIT_ENABLED = False

# Build test DB URL: replace database name with test variant
_prod_url = settings.DB_URL
_test_url = _prod_url.rsplit("/", 1)[0] + "/game_boosting_test"
_parsed_url = make_url(_prod_url)
_app_db_user = _parsed_url.username
_admin_url = _parsed_url.set(
    username=os.getenv("MYSQL_ROOT_USER", "root"),
    password=os.getenv("MYSQL_ROOT_PASSWORD") or _parsed_url.password,
    database="mysql",
).render_as_string(hide_password=False)

_engine = create_async_engine(_test_url, echo=False, poolclass=NullPool)
_session_factory = async_sessionmaker(bind=_engine, class_=AsyncSession, expire_on_commit=False)


@pytest.fixture(autouse=True)
def override_async_session_factory(monkeypatch) -> None:
    """后台任务自行开 session 时也统一落到测试库。

    新单通知已移到 post-commit 后台任务，任务内用
    ``from app.db.session import async_session_factory`` 开新 session。
    本 fixture 把该模块属性指向测试库，避免测试期间把通知写进 .env 里
    配置的非测试库（deliver 内部是调用时导入，能拿到这里的替换值）。
    """
    monkeypatch.setattr(
        db_session_module, "async_session_factory", _session_factory
    )


@pytest.fixture(scope="session")
def event_loop():
    """Use one event loop for the complete test session."""
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture(scope="session", autouse=True)
async def setup_database():
    """Create test database and all tables once per session."""
    # Create the test database if it doesn't exist.
    # Preferred path: a root/admin connection. On managed servers where root
    # is not reachable (or the password differs), fall back to the app user,
    # which has ALL PRIVILEGES on the already-provisioned game_boosting_test
    # database (CREATE DATABASE IF NOT EXISTS succeeds on an existing DB).
    admin_engine = create_async_engine(_admin_url, echo=False, poolclass=NullPool)
    try:
        async with admin_engine.begin() as conn:
            await conn.execute(text("CREATE DATABASE IF NOT EXISTS game_boosting_test CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"))
            if _app_db_user:
                await conn.execute(text(f"GRANT ALL PRIVILEGES ON game_boosting_test.* TO '{_app_db_user}'@'%'"))
                await conn.execute(text("FLUSH PRIVILEGES"))
    except OperationalError:
        pass  # root unreachable - rely on the app user's existing grants
    finally:
        await admin_engine.dispose()

    # Create all tables
    async with _engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    yield

    # Drop all tables after session
    async with _engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await _engine.dispose()


@pytest.fixture(autouse=True)
async def reset_database() -> AsyncGenerator[None, None]:
    """Reset data between tests without rebuilding the schema.

    The previous implementation ran DROP+CREATE ALL for every single test.
    That is ~1.9s per case (32 tables, one DDL each), and with 670+ cases it
    dominated the whole CI run — real business logic was under 10% of wall
    clock (measured: run tests step = 1678s, of which ~1280s was schema
    rebuild). The schema only needs to exist once per session, so here we
    clear rows and rewind auto-increment counters instead.

    DELETE inside one transaction is ~100x faster than DROP+CREATE and ~28x
    faster than TRUNCATE (TRUNCATE commits DDL per table). AUTO_INCREMENT
    still has to be reset: tests reuse ids observed earlier in the same
    session, and a stale counter against emptied tables produces dangling
    primary keys / FK error 1452.

    Measured: full suite 28min -> ~15min.
    """
    tables = list(Base.metadata.tables.keys())
    # 上一用例登记的新单通知是 post-commit 后台任务，可能仍在写测试库；
    # 先等这些任务落地，避免 DELETE/自增重置与后台 INSERT 交错。
    # 只等本链路（notify_boosters_new_order 的 _hook），不碰其他后台任务。
    current = asyncio.current_task()
    pending = [
        task for task in asyncio.all_tasks()
        if task is not current
        and not task.done()
        and "notify_boosters_new_order"
        in getattr(task.get_coro(), "__qualname__", "")
    ]
    if pending:
        await asyncio.wait(pending, timeout=5)
    async with _engine.begin() as conn:
        await conn.execute(text("SET FOREIGN_KEY_CHECKS=0"))
        for table in tables:
            await conn.execute(text(f"DELETE FROM `{table}`"))
        # 自增必须归零：测试里会缓存/复用上一轮拿到的 user id 等主键，
        # 若自增继续增长而表已被清空，下一次写入会撞外键（1452）或
        # 拿到悬空 id。单行配置表（SiteSetting 等）虽然显式写 id=1，
        # 但一并重置最省心，也保证 id 可预期。
        for table in tables:
            await conn.execute(text(f"ALTER TABLE `{table}` AUTO_INCREMENT = 1"))
        await conn.execute(text("SET FOREIGN_KEY_CHECKS=1"))
    # 默认不限制同时在线设备，避免历史用例多次登录时互相踢下线；
    # 设备上限相关用例会显式改成需要的值。
    from app.models.site_setting import SiteSetting

    async with _session_factory() as session:
        session.add(
            SiteSetting(
                id=1,
                site_name="游戏服务平台",
                registration_captcha_enabled=True,
                accept_captcha_enabled=False,
                max_online_devices=0,
            )
        )
        await session.commit()
    # 大厅排序模式是进程内缓存（跨用例存活）：每轮数据重置后必须让它失效，
    # 否则上个用例改成 OLDEST 会让下个用例读到过期值（DB 里其实已是 NEWEST）。
    from app.services.site_setting_service import invalidate_hall_sort_cache

    invalidate_hall_sort_cache()
    yield


@pytest.fixture(autouse=True)
def _reset_rate_limit_state():
    """限流桶/验证码存储按用例隔离，避免上一个用例的计数或绑定串到下一个。"""
    rate_limit_service.reset()
    captcha_service._store.clear()
    captcha_service._scenes.clear()
    captcha_service._subjects.clear()
    captcha_service._users.clear()
    captcha_service._created_at.clear()
    captcha_service._bindings.clear()
    captcha_service._rate.clear()
    yield
    rate_limit_service.reset()
    captcha_service._store.clear()
    captcha_service._scenes.clear()
    captcha_service._subjects.clear()
    captcha_service._users.clear()
    captcha_service._created_at.clear()
    captcha_service._bindings.clear()
    captcha_service._rate.clear()


@pytest.fixture(autouse=True)
def _reset_active_user_registry():
    """活跃通知轮询登记表是进程内状态，按用例清空。

    上一个用例调用 /notifications 留下的 user_id 会被下一个用例的新单
    fanout 当成收件人候选（测试库自增主键每轮重置，ID 会重复），因此必须
    和 rate limit / captcha 一样做用例级隔离。
    """
    from app.services import active_user_registry

    active_user_registry.reset()
    yield
    active_user_registry.reset()


@pytest.fixture
def rate_limits_enabled(monkeypatch):
    """显式打开反自动化限流（默认在测试里关闭）。"""
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", True)
    rate_limit_service.reset()
    yield
    rate_limit_service.reset()


@pytest.fixture(autouse=True)
def override_db_session() -> AsyncGenerator[None, None]:
    """Override app DB dependency with a fresh session per request.

    Must mirror the real ``get_async_session``: post-commit hooks（通知/广播）
    在 commit 之后、连接关闭之前执行，保证测试能断言到与线上一致的时序。
    """

    async def _override_get_async_session() -> AsyncGenerator[AsyncSession, None]:
        async with _session_factory() as session:
            token = start_registry()
            try:
                yield session
                await session.commit()
                await drain_registry()
            except Exception:
                await session.rollback()
                raise
            finally:
                stop_registry(token)
                await session.close()

    app.dependency_overrides[get_async_session] = _override_get_async_session
    yield
    app.dependency_overrides.pop(get_async_session, None)


@pytest.fixture
async def db_session() -> AsyncGenerator[AsyncSession, None]:
    """Direct database session for test-side mutations."""
    async with _session_factory() as session:
        yield session
        await session.close()


@pytest.fixture
async def client() -> AsyncGenerator[AsyncClient, None]:
    """Async HTTP test client.

    发布订单自 2026-10-05 起要求 boss_contact（老板ID 必填），自 2026-10-19
    起要求 title（订单标题必填）。绝大多数建单 payload 是在验证结算/托管/
    取消等其他行为，这里统一注入默认值，避免三十多个测试文件逐处补字段；
    两个必填契约本身由 test_orders.py 的专项用例通过 raw_client
    （无垫片）覆盖。
    """
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test/api/v1") as ac:
        original_post = ac.post

        async def post_with_order_defaults(url, **kwargs):
            json_body = kwargs.get("json")
            if (
                isinstance(json_body, dict)
                and str(url).split("?")[0].rstrip("/") == "/orders/create"
            ):
                injected = {}
                if "boss_contact" not in json_body:
                    injected["boss_contact"] = "B0001"
                # 标题必填：没带标题时补一个能看出是测试的默认值
                if not str(json_body.get("title") or "").strip():
                    injected["title"] = "测试订单"
                if injected:
                    kwargs = dict(kwargs)
                    kwargs["json"] = {**injected, **json_body}
            return await original_post(url, **kwargs)

        ac.post = post_with_order_defaults
        yield ac


@pytest.fixture
async def raw_client() -> AsyncGenerator[AsyncClient, None]:
    """不带 boss_contact 注入垫片的裸客户端：验证发布契约本身时使用。"""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test/api/v1") as ac:
        yield ac


@pytest.fixture
def make_captcha():
    """Captcha factory: call _make() for each registration (single-use)."""
    def _make() -> dict:
        from app.services import captcha_service
        captcha_id, _ = captcha_service.create("register")
        # 存储元组为 (code, expire_at, scene)；按下标取 code，兼容旧格式
        code = captcha_service._store[captcha_id][0]
        return {"captcha_id": captcha_id, "captcha_code": code}
    return _make


@pytest.fixture
async def registered_user(client: AsyncClient, make_captcha) -> dict:
    """Register and return a regular user with tokens."""
    resp = await client.post("/auth/register", json={
        "email": "testuser@example.com",
        "username": "TestUser",
        "password": "TestPass123",
        **make_captcha(),
    })
    assert resp.status_code in (200, 201)
    return resp.json()


@pytest.fixture
async def booster_user(client: AsyncClient, db_session: AsyncSession, make_captcha) -> dict:
    """Register a user then promote to BOOSTER via DB."""
    resp = await client.post("/auth/register", json={
        "email": "booster@example.com",
        "username": "TestBooster",
        "password": "BoostPass123",
        **make_captcha(),
    })
    assert resp.status_code in (200, 201)
    data = resp.json()

    # Promote to booster
    from app.models.user import User, UserRole
    from sqlalchemy import select
    result = await db_session.execute(select(User).where(User.email == "booster@example.com"))
    user = result.scalar_one()
    user.role = UserRole.BOOSTER
    user.booster_quota = 5
    await db_session.commit()

    # Re-login to get token with updated role
    login_resp = await client.post("/auth/login", json={
        "email": "booster@example.com",
        "password": "BoostPass123",
    })
    assert login_resp.status_code == 200
    return login_resp.json()


@pytest.fixture
async def admin_user(client: AsyncClient, db_session: AsyncSession, make_captcha) -> dict:
    """Register a user then promote to ADMIN via DB."""
    resp = await client.post("/auth/register", json={
        "email": "admin_test@example.com",
        "username": "TestAdmin",
        "password": "AdminPass123",
        **make_captcha(),
    })
    assert resp.status_code in (200, 201)

    from app.models.user import User, UserRole
    from sqlalchemy import select
    result = await db_session.execute(select(User).where(User.email == "admin_test@example.com"))
    user = result.scalar_one()
    user.role = UserRole.ADMIN
    await db_session.commit()

    login_resp = await client.post("/auth/login", json={
        "email": "admin_test@example.com",
        "password": "AdminPass123",
    })
    assert login_resp.status_code == 200
    return login_resp.json()


def auth_header(user_data: dict) -> dict:
    """Build Authorization header from login/register response."""
    return {"Authorization": f"Bearer {user_data['access_token']}"}
