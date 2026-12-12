"""订单最低保证金要求（老板 2026-12-11）后端回归测试。

覆盖口径：
- 不填 min_deposit_required = 不限制，任何打手都能接（与存量订单一致）；
- 填了金额后，保证金不足的打手接单被 403 拒绝，detail 是结构化 code；
- 保证金达标的打手正常接单；
- 门槛与「保证金玩法」总开关解耦：玩法关闭时门槛依然生效；
- 大厅列表把不满足条件的订单标成 accept_blocked 并给出原因；
- 订单详情回填打手当前保证金余额（boss 要显示的「保证金：¥500」）；
- 验证码签发同样被门槛拦住，避免用户先解一次码再被告知没资格。
"""

from decimal import Decimal

from httpx import AsyncClient
from sqlalchemy import select

from app.models.order import Order
from app.models.wallet import Wallet
from tests.conftest import auth_header

MY_DEPOSIT = "/wallet/deposit"
DEPOSIT_SETTINGS = "/admin/deposit/settings"


async def _make_order(
    client: AsyncClient,
    admin_user: dict,
    *,
    price: str = "100.00",
    min_deposit_required: str | None = None,
) -> dict:
    body = {
        "game_name": "王者荣耀",
        "current_rank": "钻石",
        "target_rank": "王者",
        "price": price,
        "boss_contact": "boss-123",
    }
    if min_deposit_required is not None:
        body["min_deposit_required"] = min_deposit_required
    resp = await client.post("/orders/create", json=body, headers=auth_header(admin_user))
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _enable_deposit_mode(client: AsyncClient, admin_user: dict) -> None:
    """打开保证金玩法总开关（仅为了能用 /wallet/deposit/in 给打手充值保证金）。

    注意：门槛本身不依赖这个开关，此函数只是让测试能把钱转进保证金池。
    """
    current = (
        await client.get(DEPOSIT_SETTINGS, headers=auth_header(admin_user))
    ).json()
    body = {
        "enabled": True,
        "return_cooldown_days": current["return_cooldown_days"],
        "default_compensation": current.get("default_compensation", 20),
        "settlement_mode": current.get("settlement_mode", "AFTER_DELIVERY"),
        # 档位回传只能挑可写字段：响应体带 id/updated_at，整块透传会 422。
        "tiers": [
            {
                "threshold": tier["threshold"],
                "wait_seconds": tier["wait_seconds"],
                "exempt_compensation": tier["exempt_compensation"],
                "settle_hours": tier["settle_hours"],
                "enabled": tier["enabled"],
            }
            for tier in current["tiers"]
        ],
    }
    resp = await client.put(
        DEPOSIT_SETTINGS, json=body, headers=auth_header(admin_user)
    )
    assert resp.status_code == 200, resp.text


async def _fund_available(
    client: AsyncClient, admin_user: dict, user: dict, amount: str
) -> None:
    """给打手可用余额充值（管理员调账）。

    保证金只能从可用余额划转，不能凭空产生；要验证「保证金余额达标」必须
    先把钱调进可用余额，再走 /wallet/deposit/in 转入保证金池。
    """
    resp = await client.post(
        f"/admin/wallets/{user['user']['id']}/adjust",
        json={"amount": float(amount), "reason": "test fund"},
        headers=auth_header(admin_user),
    )
    assert resp.status_code in (200, 201), resp.text


async def _deposit(
    client: AsyncClient, admin_user: dict, user: dict, amount: str
) -> None:
    await _fund_available(client, admin_user, user, amount)
    resp = await client.post(
        f"{MY_DEPOSIT}/in", json={"amount": amount}, headers=auth_header(user)
    )
    assert resp.status_code == 201, resp.text


async def _accept(client: AsyncClient, user: dict, order_id: int):
    return await client.put(f"/orders/{order_id}/accept", headers=auth_header(user))


async def test_no_requirement_keeps_old_behaviour(
    client: AsyncClient, admin_user: dict, booster_user: dict
):
    """不填要求时完全不受影响：零保证金打手照样接单。"""
    order = await _make_order(client, admin_user)
    assert order["min_deposit_required"] is None

    resp = await _accept(client, booster_user, order["id"])
    assert resp.status_code == 200, resp.text


async def test_rejects_booster_below_requirement(
    client: AsyncClient, admin_user: dict, booster_user: dict
):
    """门槛 1000 且打手无保证金：403 + 结构化 code，文案带差额。"""
    order = await _make_order(client, admin_user, min_deposit_required="1000")

    resp = await _accept(client, booster_user, order["id"])
    assert resp.status_code == 403, resp.text
    detail = resp.json()["detail"]
    assert detail["code"] == "min_deposit_required"
    assert "1000.00" in detail["message"]
    assert "0.00" in detail["message"]


async def test_accepts_booster_meeting_requirement(
    client: AsyncClient, admin_user: dict, booster_user: dict
):
    """保证金恰好等于门槛（1000）即可接单，边界不差一分。"""
    await _enable_deposit_mode(client, admin_user)
    await _deposit(client, admin_user, booster_user, "1000")
    order = await _make_order(client, admin_user, min_deposit_required="1000")

    resp = await _accept(client, booster_user, order["id"])
    assert resp.status_code == 200, resp.text


async def test_gate_independent_of_deposit_mode_switch(
    client: AsyncClient, admin_user: dict, booster_user: dict
):
    """后台保证金玩法关闭时，发单人设的门槛仍然生效。"""
    # 注意：这里刻意 *不* 充值保证金（玩法关时充不进去），打手余额为 0，
    # 所以下面必须被 500 的门槛拦住——正是要验证「玩法关了门槛照样拦人」。
    settings = (
        await client.get(DEPOSIT_SETTINGS, headers=auth_header(admin_user))
    ).json()
    # 显式关闭保证金玩法（默认通常就是关，这里确保状态确定）。
    # 档位必须只回传可写字段，响应体里的 id/updated_at 透传会 422。
    body = {
        "enabled": False,
        "return_cooldown_days": settings["return_cooldown_days"],
        "default_compensation": settings.get("default_compensation", 20),
        "settlement_mode": settings.get("settlement_mode", "AFTER_DELIVERY"),
        "tiers": [
            {
                "threshold": tier["threshold"],
                "wait_seconds": tier["wait_seconds"],
                "exempt_compensation": tier["exempt_compensation"],
                "settle_hours": tier["settle_hours"],
                "enabled": tier["enabled"],
            }
            for tier in settings["tiers"]
        ],
    }
    put = await client.put(
        DEPOSIT_SETTINGS, json=body, headers=auth_header(admin_user)
    )
    assert put.status_code == 200, put.text

    order = await _make_order(client, admin_user, min_deposit_required="500")
    resp = await _accept(client, booster_user, order["id"])
    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"]["code"] == "min_deposit_required"


async def test_hall_list_marks_accept_blocked(
    client: AsyncClient, admin_user: dict, booster_user: dict
):
    """大厅列表：不满足门槛的订单可见，但被标记为 accept_blocked 并给原因。"""
    order = await _make_order(client, admin_user, min_deposit_required="800")

    listing = await client.get(
        "/orders/", params={"page": 1, "page_size": 100}, headers=auth_header(booster_user)
    )
    assert listing.status_code == 200, listing.text
    item = next(o for o in listing.json()["items"] if o["id"] == order["id"])
    assert item["accept_blocked"] is True
    assert "800" in item["accept_blocked_reason"]


async def test_detail_exposes_booster_deposit_balance(
    client: AsyncClient, admin_user: dict, booster_user: dict
):
    """详情接口回填接单打手当前保证金余额（列表路径保持 None）。

    充到 1000（顶档）是为了让接单不受档位等待影响——本用例验证的是
    「详情回填余额」，等待闸门另有专项测试。
    """
    await _enable_deposit_mode(client, admin_user)
    await _deposit(client, admin_user, booster_user, "1000")
    order = await _make_order(client, admin_user)
    accept = await _accept(client, booster_user, order["id"])
    assert accept.status_code == 200, accept.text

    detail = await client.get(
        f"/orders/{order['id']}", headers=auth_header(admin_user)
    )
    assert detail.status_code == 200, detail.text
    assert Decimal(str(detail.json()["booster_deposit_balance"])) == Decimal("1000.00")


async def test_captcha_blocked_by_min_deposit(
    client: AsyncClient, admin_user: dict, booster_user: dict
):
    """验证码签发也拦：不满足门槛时拿不到验证码，不会白解一次图。"""
    # 先打开「接单需要验证码」总开关，否则接口在开关处就 400 了
    # PUT /admin/site/settings 是整体式更新，site_name 必填；先读当前值再改。
    current_site = (
        await client.get("/site/settings", headers=auth_header(admin_user))
    ).json()
    enabled = await client.put(
        "/admin/site/settings",
        json={
            "site_name": current_site["site_name"],
            "accept_captcha_enabled": True,
        },
        headers=auth_header(admin_user),
    )
    assert enabled.status_code == 200, enabled.text

    order = await _make_order(client, admin_user, min_deposit_required="2000")

    resp = await client.get(
        "/orders/accept-captcha",
        params={"order_id": order["id"]},
        headers=auth_header(booster_user),
    )
    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"]["code"] == "min_deposit_required"


async def test_blank_requirement_is_rejected(client: AsyncClient, admin_user: dict):
    """非正数的门槛不接受（防止 0 / 负数被当成“有限制”存进去）。"""
    body = {
        "game_name": "王者荣耀",
        "current_rank": "钻石",
        "target_rank": "王者",
        "price": "100.00",
        "boss_contact": "boss-123",
        "min_deposit_required": "0",
    }
    resp = await client.post("/orders/create", json=body, headers=auth_header(admin_user))
    assert resp.status_code == 422, resp.text
