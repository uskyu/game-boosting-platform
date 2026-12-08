"""接单图形验证码测试（2026-10-22）。

覆盖后台开关「接单需要验证码」的两套契约：

1. 开关关闭（默认）：接单保持旧行为，请求可以完全不带 body；
2. 开关开启：必须携带 accept 场景的 captcha_id/captcha_code，缺失/错误/跨场景
   一律返回 400 且 detail 为 ``{"code": "captcha_invalid", ...}``；
3. ``GET /orders/accept-captcha`` 关闭时 400、开启时必须带 order_id 并返回
   绑定到该订单+用户的 captcha_id + base64 图片；
4. 订单详情按开关回填 ``accept_captcha_required``，供前端决定是否先弹验证码。

验证码是一次性消费的：每个需要「正确码」的用例都现场调用
``captcha_service.create("accept", subject=订单, user_id=用户)`` 生成；
跨单、跨账号、同一订单的旧码都不能复用。
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from httpx import AsyncClient
from sqlalchemy import delete, select

from app.models.deposit import DepositSetting, DepositTier
from app.models.order import Order
from app.models.site_setting import SiteSetting
from app.services import captcha_service, rate_limit_service
from tests.conftest import auth_header


async def _set_accept_captcha(db_session, enabled: bool) -> None:
    """直接改设置行（conftest 每个用例已插入 id=1 的默认行）。"""
    row = (
        await db_session.execute(select(SiteSetting).where(SiteSetting.id == 1))
    ).scalar_one()
    row.accept_captcha_enabled = enabled
    await db_session.commit()


def _make_accept_captcha(order_id: int, user_id: int) -> dict:
    """生成绑定到订单+用户的 accept 验证码并取出明文（仅测试可用）。"""
    captcha_id, _ = captcha_service.create(
        "accept", subject=order_id, user_id=user_id
    )
    code = captcha_service._store[captcha_id][0]
    return {"captcha_id": captcha_id, "captcha_code": code}


async def _create_order(client: AsyncClient, publisher: dict) -> dict:
    resp = await client.post(
        "/orders/create",
        json={
            "game_name": "王者荣耀",
            "title": "接单验证码测试",
            "current_rank": "钻石",
            "target_rank": "王者",
            "price": "200.00",
            "max_claims": 1,
        },
        headers=auth_header(publisher),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _accept(client: AsyncClient, order_id: int, booster: dict, json=None):
    return await client.put(
        f"/orders/{order_id}/accept",
        headers=auth_header(booster),
        **({"json": json} if json is not None else {}),
    )


async def test_accept_without_captcha_when_disabled(
    client: AsyncClient, admin_user: dict, booster_user: dict, db_session
):
    """开关关闭（默认）：接单不需要 body，保持现状。"""
    await _set_accept_captcha(db_session, False)
    order = await _create_order(client, admin_user)

    resp = await _accept(client, order["id"], booster_user)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["status"] == "LOCKED"
    assert data["booster_id"] == booster_user["user"]["id"]


async def test_accept_requires_captcha_when_enabled(
    client: AsyncClient, admin_user: dict, booster_user: dict, db_session
):
    """开关开启：不带验证码 → 400 captcha_invalid，且订单未被改动。"""
    await _set_accept_captcha(db_session, True)
    order = await _create_order(client, admin_user)

    resp = await _accept(client, order["id"], booster_user)
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert detail["code"] == "captcha_invalid"
    assert detail["message"] == "验证码错误或已过期"

    # 验证码闸门必须在 accept_order 之前：订单没有被锁定、没有名额
    detail_resp = await client.get(
        f"/orders/{order['id']}", headers=auth_header(admin_user)
    )
    assert detail_resp.status_code == 200
    assert detail_resp.json()["status"] == "PENDING"
    assert detail_resp.json()["claimed_count"] == 0


async def test_accept_with_wrong_captcha_code(
    client: AsyncClient, admin_user: dict, booster_user: dict, db_session
):
    """开关开启：验证码字符错误 → 400 captcha_invalid。"""
    await _set_accept_captcha(db_session, True)
    order = await _create_order(client, admin_user)
    payload = _make_accept_captcha(order["id"], booster_user["user"]["id"])
    payload["captcha_code"] = "wrong"

    resp = await _accept(client, order["id"], booster_user, json=payload)
    assert resp.status_code == 400
    assert resp.json()["detail"]["code"] == "captcha_invalid"


async def test_accept_with_correct_captcha_succeeds(
    client: AsyncClient, admin_user: dict, booster_user: dict, db_session
):
    """开关开启：正确的 accept 验证码 → 接单成功。"""
    await _set_accept_captcha(db_session, True)
    order = await _create_order(client, admin_user)

    payload = _make_accept_captcha(order["id"], booster_user["user"]["id"])
    resp = await _accept(client, order["id"], booster_user, json=payload)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["booster_id"] == booster_user["user"]["id"]
    assert data["status"] == "LOCKED"


async def test_register_captcha_cannot_be_used_for_accept(
    client: AsyncClient,
    admin_user: dict,
    booster_user: dict,
    db_session,
    make_captcha,
):
    """场景隔离：注册验证码不能用于接单。"""
    await _set_accept_captcha(db_session, True)
    order = await _create_order(client, admin_user)

    register_payload = make_captcha()  # scene="register"
    resp = await _accept(
        client, order["id"], booster_user, json=register_payload
    )
    assert resp.status_code == 400
    assert resp.json()["detail"]["code"] == "captcha_invalid"

    # 再试一次（若跨场景被误放行，第一次就已经 200，这里兜底断言订单仍可接）
    detail_resp = await client.get(
        f"/orders/{order['id']}", headers=auth_header(admin_user)
    )
    assert detail_resp.json()["claimed_count"] == 0


async def test_get_accept_captcha_disabled_returns_400(
    client: AsyncClient, booster_user: dict, db_session
):
    """开关关闭：不发放接单验证码。"""
    await _set_accept_captcha(db_session, False)

    resp = await client.get(
        "/orders/accept-captcha", headers=auth_header(booster_user)
    )
    assert resp.status_code == 400
    assert resp.json()["detail"] == "接单验证码已关闭"


async def test_get_accept_captcha_enabled_returns_image(
    client: AsyncClient, admin_user: dict, booster_user: dict, db_session
):
    """开关开启：返回 captcha_id 与 base64 data URI 图片，且绑定到订单。"""
    await _set_accept_captcha(db_session, True)
    order = await _create_order(client, admin_user)

    resp = await client.get(
        f"/orders/accept-captcha?order_id={order['id']}",
        headers=auth_header(booster_user),
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["captcha_id"]
    assert data["image"].startswith("data:image/png;base64,")
    assert captcha_service._subjects[data["captcha_id"]] == str(order["id"])
    assert captcha_service._users[data["captcha_id"]] == booster_user["user"]["id"]

    code = captcha_service._store[data["captcha_id"]][0]
    accept_resp = await _accept(
        client,
        order["id"],
        booster_user,
        json={"captcha_id": data["captcha_id"], "captcha_code": code},
    )
    assert accept_resp.status_code == 200, accept_resp.text


async def test_order_detail_exposes_accept_captcha_required_flag(
    client: AsyncClient, admin_user: dict, booster_user: dict, db_session
):
    """订单详情按服务端开关回填 accept_captcha_required（列表保持默认 False）。"""
    order = await _create_order(client, admin_user)

    await _set_accept_captcha(db_session, False)
    detail = await client.get(
        f"/orders/{order['id']}", headers=auth_header(booster_user)
    )
    assert detail.status_code == 200
    assert detail.json()["accept_captcha_required"] is False

    await _set_accept_captcha(db_session, True)
    detail = await client.get(
        f"/orders/{order['id']}", headers=auth_header(booster_user)
    )
    assert detail.status_code == 200
    assert detail.json()["accept_captcha_required"] is True


async def test_get_accept_captcha_without_order_context_requests_refresh(
    client: AsyncClient, booster_user: dict, db_session
):
    """无 order_id 且无可验证 Referer 时拒绝签发无绑定验证码并提示刷新。"""
    await _set_accept_captcha(db_session, True)

    resp = await client.get(
        "/orders/accept-captcha", headers=auth_header(booster_user)
    )
    assert resp.status_code == 400
    assert resp.json()["detail"] == "页面版本已更新，请刷新后重新进入订单获取验证码"
    assert captcha_service._store == {}


async def test_legacy_accept_captcha_uses_same_origin_order_referer(
    client: AsyncClient, admin_user: dict, booster_user: dict, db_session
):
    """旧页面无 query 参数时，从订单详情 Referer 提取订单并仍按订单+用户绑定。"""
    await _set_accept_captcha(db_session, True)
    order = await _create_order(client, admin_user)
    headers = {
        **auth_header(booster_user),
        "Referer": f"https://test/orders/{order['id']}?from=hall#claim",
    }

    # 测试客户端 API scheme 是 HTTP；线上 TLS 代理终止后也会呈现该组合。
    resp = await client.get("/orders/accept-captcha", headers=headers)

    assert resp.status_code == 200, resp.text
    captcha_id = resp.json()["captcha_id"]
    assert captcha_service._subjects[captcha_id] == str(order["id"])
    assert captcha_service._users[captcha_id] == booster_user["user"]["id"]

    code = captcha_service._store[captcha_id][0]
    accepted = await _accept(
        client,
        order["id"],
        booster_user,
        json={"captcha_id": captcha_id, "captcha_code": code},
    )
    assert accepted.status_code == 200, accepted.text


async def test_legacy_accept_captcha_rejects_cross_origin_referer(
    client: AsyncClient,
    admin_user: dict,
    booster_user: dict,
    db_session,
    rate_limits_enabled,
):
    """跨源 Referer 不可用于猜测绑定订单，且无效请求不消耗限流额度。"""
    await _set_accept_captcha(db_session, True)
    order = await _create_order(client, admin_user)
    headers = {
        **auth_header(booster_user),
        "Referer": f"https://attacker.example/orders/{order['id']}",
    }

    rejected = await client.get("/orders/accept-captcha", headers=headers)
    assert rejected.status_code == 400
    assert "刷新" in rejected.json()["detail"]
    assert captcha_service._store == {}

    # 紧接着的有效同源请求可通过，证明前一个拒绝没有占用 1 次/秒额度。
    headers["Referer"] = f"https://test/orders/{order['id']}"
    accepted = await client.get("/orders/accept-captcha", headers=headers)
    assert accepted.status_code == 200, accepted.text
    captcha_id = accepted.json()["captcha_id"]
    assert captcha_service._subjects[captcha_id] == str(order["id"])
    assert captcha_service._users[captcha_id] == booster_user["user"]["id"]

    code = captcha_service._store[captcha_id][0]
    accepted = await _accept(
        client,
        order["id"],
        booster_user,
        json={"captcha_id": captcha_id, "captcha_code": code},
    )
    assert accepted.status_code == 200, accepted.text


async def test_legacy_accept_captcha_rejects_non_order_referer(
    client: AsyncClient, admin_user: dict, booster_user: dict, db_session
):
    """同源但不是订单详情的路径也不能推导绑定订单。"""
    await _set_accept_captcha(db_session, True)
    order = await _create_order(client, admin_user)
    headers = {
        **auth_header(booster_user),
        "Referer": f"http://test/orders/{order['id']}/after-sale/apply",
    }

    resp = await client.get("/orders/accept-captcha", headers=headers)

    assert resp.status_code == 400
    assert "刷新" in resp.json()["detail"]
    assert captcha_service._store == {}


async def test_legacy_accept_captcha_rejects_mismatched_scheme_port(
    client: AsyncClient, admin_user: dict, booster_user: dict, db_session
):
    """TLS 反代可转换 scheme，但必须拒绝和 scheme 不匹配的显式端口。"""
    await _set_accept_captcha(db_session, True)
    order = await _create_order(client, admin_user)
    headers = {
        **auth_header(booster_user),
        "Referer": f"http://test:443/orders/{order['id']}",
    }

    resp = await client.get("/orders/accept-captcha", headers=headers)

    assert resp.status_code == 400
    assert "刷新" in resp.json()["detail"]
    assert captcha_service._store == {}


async def test_legacy_accept_captcha_rejects_out_of_range_order_id(
    client: AsyncClient, booster_user: dict, db_session
):
    """越界数字 Referer ID 在访问数据库前拒绝，不触发数据库溢出。"""
    await _set_accept_captcha(db_session, True)
    headers = {
        **auth_header(booster_user),
        "Referer": "https://test/orders/2147483648",
    }

    resp = await client.get("/orders/accept-captcha", headers=headers)

    assert resp.status_code == 400
    assert "刷新" in resp.json()["detail"]
    assert captcha_service._store == {}


async def test_accept_captcha_cannot_be_used_for_another_order(
    client: AsyncClient, admin_user: dict, booster_user: dict, db_session
):
    """验证码绑定订单：A 单的码拿去接 B 单必须失败，B 单不被改动。"""
    await _set_accept_captcha(db_session, True)
    order_a = await _create_order(client, admin_user)
    order_b = await _create_order(client, admin_user)
    payload = _make_accept_captcha(order_a["id"], booster_user["user"]["id"])

    resp = await _accept(client, order_b["id"], booster_user, json=payload)
    assert resp.status_code == 400
    assert resp.json()["detail"]["code"] == "captcha_invalid"

    detail_b = await client.get(
        f"/orders/{order_b['id']}", headers=auth_header(admin_user)
    )
    assert detail_b.json()["claimed_count"] == 0

    # 同一账号拿 A 单的新码接 A 单仍然正常，证明拒绝的是跨单而不是整个流程
    fresh = _make_accept_captcha(order_a["id"], booster_user["user"]["id"])
    ok = await _accept(client, order_a["id"], booster_user, json=fresh)
    assert ok.status_code == 200, ok.text


async def test_accept_captcha_cannot_be_used_by_another_user(
    client: AsyncClient,
    admin_user: dict,
    booster_user: dict,
    registered_user: dict,
    db_session,
):
    """验证码绑定用户：A 拿到的码不能由 B 提交。"""
    await _set_accept_captcha(db_session, True)
    order = await _create_order(client, admin_user)
    payload = _make_accept_captcha(order["id"], booster_user["user"]["id"])

    resp = await _accept(client, order["id"], registered_user, json=payload)
    assert resp.status_code == 400
    assert resp.json()["detail"]["code"] == "captcha_invalid"

    # 原用户用自己的新码接同一单仍然成功
    fresh = _make_accept_captcha(order["id"], booster_user["user"]["id"])
    ok = await _accept(client, order["id"], booster_user, json=fresh)
    assert ok.status_code == 200, ok.text


async def test_auth_captcha_accept_scene_is_closed(client: AsyncClient):
    """老入口 /auth/captcha?scene=accept 不再发码，避免绕过订单绑定。"""
    resp = await client.get("/auth/captcha?scene=accept")
    assert resp.status_code == 400
    assert resp.json()["detail"] == "接单验证码请从订单详情获取"


async def test_new_accept_captcha_invalidates_previous_for_same_order(
    client: AsyncClient, admin_user: dict, booster_user: dict, db_session
):
    """同一用户同一订单只保留最新一张码：旧的立即作废，脚本无法囤码轮换。"""
    await _set_accept_captcha(db_session, True)
    order = await _create_order(client, admin_user)
    user_id = booster_user["user"]["id"]

    old_payload = _make_accept_captcha(order["id"], user_id)
    new_payload = _make_accept_captcha(order["id"], user_id)

    old_resp = await _accept(client, order["id"], booster_user, json=old_payload)
    assert old_resp.status_code == 400
    assert old_resp.json()["detail"]["code"] == "captcha_invalid"

    new_resp = await _accept(client, order["id"], booster_user, json=new_payload)
    assert new_resp.status_code == 200, new_resp.text


async def _enable_deposit_wait(db_session, wait_seconds: int = 5) -> None:
    """打开保证金模式，并把唯一档位设为指定等待秒数。"""
    setting = await db_session.get(DepositSetting, 1)
    if setting is None:
        setting = DepositSetting(id=1, enabled=True)
        db_session.add(setting)
    else:
        setting.enabled = True
    await db_session.execute(delete(DepositTier))
    db_session.add(
        DepositTier(
            threshold=Decimal("0.00"),
            wait_seconds=wait_seconds,
            # 豁免炸单赔偿金，避免测试因 0 可用余额卡在冻结校验；
            # 生产 1000/2000/3000 档同样是 exempt=True。
            exempt_compensation=True,
            enabled=True,
        )
    )
    await db_session.commit()


async def _set_order_created_ago(db_session, order_id: int, seconds: int) -> None:
    order = (
        await db_session.execute(select(Order).where(Order.id == order_id))
    ).scalar_one()
    order.created_at = (
        datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=seconds)
    )
    await db_session.commit()


async def test_accept_captcha_requires_deposit_wait_gate(
    client: AsyncClient, admin_user: dict, booster_user: dict, db_session
):
    """验证码签发也要过 5 秒等待闸门：闸门前 400，闸门后 200。"""
    await _set_accept_captcha(db_session, True)
    await _enable_deposit_wait(db_session, 30)
    order = await _create_order(client, admin_user)
    await _set_order_created_ago(db_session, order["id"], 5)

    early = await client.get(
        f"/orders/accept-captcha?order_id={order['id']}",
        headers=auth_header(booster_user),
    )
    assert early.status_code == 400, early.text
    assert "还需等待" in early.json()["detail"]
    assert captcha_service._store == {}

    await _set_order_created_ago(db_session, order["id"], 31)
    ready = await client.get(
        f"/orders/accept-captcha?order_id={order['id']}",
        headers=auth_header(booster_user),
    )
    assert ready.status_code == 200, ready.text
    captcha_id = ready.json()["captcha_id"]
    code = captcha_service._store[captcha_id][0]
    accepted = await _accept(
        client,
        order["id"],
        booster_user,
        json={"captcha_id": captcha_id, "captcha_code": code},
    )
    assert accepted.status_code == 200, accepted.text
    assert captcha_service._created_at == {}


async def test_pre_gate_captcha_is_rejected_even_if_captcha_endpoint_bypassed(
    client: AsyncClient, admin_user: dict, booster_user: dict, db_session
):
    """Defense in depth：即便先绕过接口提前拿码，接单服务也拒绝闸门前的码。"""
    await _set_accept_captcha(db_session, True)
    await _enable_deposit_wait(db_session, 30)
    order = await _create_order(client, admin_user)
    user_id = booster_user["user"]["id"]
    await _set_order_created_ago(db_session, order["id"], 5)

    captcha_id, _ = captcha_service.create(
        "accept", subject=order["id"], user_id=user_id
    )
    code = captcha_service._store[captcha_id][0]
    # 模拟这张码是在闸门开放前签发的（真实场景中脚本提前 3～5 秒取码）。
    captcha_service._created_at[captcha_id] = (
        datetime.now(timezone.utc).timestamp() - 10
    )

    # 模拟“脚本已经提前拿码，等闸门开放后再提交”
    await _set_order_created_ago(db_session, order["id"], 31)
    rejected = await _accept(
        client,
        order["id"],
        booster_user,
        json={"captcha_id": captcha_id, "captcha_code": code},
    )
    assert rejected.status_code == 400, rejected.text
    assert "验证码签发过早" in rejected.json()["detail"]

    detail = await client.get(
        f"/orders/{order['id']}", headers=auth_header(admin_user)
    )
    assert detail.status_code == 200
    assert detail.json()["status"] == "PENDING"
    assert detail.json()["claimed_count"] == 0

    # 闸门后重新获取的码可以正常接单，证明不是把整个验证码流程打死。
    fresh = _make_accept_captcha(order["id"], user_id)
    accepted = await _accept(client, order["id"], booster_user, json=fresh)
    assert accepted.status_code == 200, accepted.text
