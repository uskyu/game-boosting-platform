"""嫌疑打手列表（老板 2026-12-11）后端回归测试。

覆盖口径：
- 接口仅管理员可访问（普通打手 403）；
- 无异常数据时列表为空、分母正确；
- 撤销率规则：比例达标 + 样本数不足时不误报；
- 被扣赔付款规则：达到次数阈值才命中，并带订单号证据；
- 「极快交付」规则：接单到交付 ≤ 阈值才算，正常耗时不算；
- 证据下钻返回该打手的名额明细与接单→交付耗时；
- 阈值可通过查询参数放宽/收紧，结果随之变化。
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from httpx import AsyncClient
from sqlalchemy import select

from app.models.order import ClaimLifecycleStatus, Order, OrderClaim, OrderStatus
from app.models.user import User
from app.models.wallet import Wallet, WalletTransaction, WalletTransactionType
from tests.conftest import auth_header

RISK_LIST = "/admin/risk/boosters"


async def _promote_booster(db_session, email: str) -> int:
    result = await db_session.execute(select(User).where(User.email == email))
    user = result.scalar_one()
    return user.id


async def _make_claim(
    db_session,
    *,
    order_id: int,
    booster_id: int,
    status: ClaimLifecycleStatus = ClaimLifecycleStatus.CLAIMED,
    claimed_at: datetime | None = None,
    delivered_at: datetime | None = None,
) -> OrderClaim:
    claim = OrderClaim(
        order_id=order_id,
        booster_id=booster_id,
        status=status,
        created_at=claimed_at or datetime.now(timezone.utc).replace(tzinfo=None),
        delivered_at=delivered_at,
    )
    db_session.add(claim)
    # 接口请求用独立会话读取，必须提交才能看见（flush 只在当前事务内可见）
    await db_session.commit()
    return claim


async def _make_order_row(
    db_session,
    *,
    publisher_id: int,
    game_name: str = "王者荣耀",
    price: str = "100.00",
) -> Order:
    order = Order(
        user_id=publisher_id,
        game_name=game_name,
        current_rank="钻石",
        target_rank="王者",
        price=Decimal(price),
        boss_contact="boss-123",
        status=OrderStatus.PENDING,
        max_claims=1,
        claimed_count=0,
    )
    db_session.add(order)
    await db_session.commit()
    return order


async def test_requires_admin(client: AsyncClient, booster_user: dict):
    """普通打手无权访问嫌疑列表。"""
    resp = await client.get(RISK_LIST, headers=auth_header(booster_user))
    assert resp.status_code == 403, resp.text


async def test_empty_when_no_suspicious_activity(
    client: AsyncClient, admin_user: dict, booster_user: dict
):
    """干净数据下命中为空，但仍返回扫描分母，便于判断阈值是否过松。"""
    resp = await client.get(RISK_LIST, headers=auth_header(admin_user))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["items"] == []
    assert body["days"] == 30
    assert set(body["rule_labels"]) == {
        "high_cancel_rate",
        "fast_delivery",
        "penalty_deducted",
        "after_sale",
    }


async def test_cancel_rate_needs_enough_samples(
    client: AsyncClient,
    admin_user: dict,
    booster_user: dict,
    db_session,
):
    """撤销率 100% 但只有 1 个样本时，不应命中（默认最小样本 4）。"""
    booster_id = await _promote_booster(db_session, "booster@example.com")
    admin_id = (await db_session.execute(
        select(User).where(User.email == "admin_test@example.com")
    )).scalar_one().id
    order = await _make_order_row(db_session, publisher_id=admin_id)
    await _make_claim(
        db_session,
        order_id=order.id,
        booster_id=booster_id,
        status=ClaimLifecycleStatus.CANCELLED,
    )

    resp = await client.get(RISK_LIST, headers=auth_header(admin_user))
    assert resp.status_code == 200, resp.text
    assert resp.json()["items"] == []

    # 把最小样本降到 1 就应该命中，证明阈值确实生效
    relaxed = await client.get(
        RISK_LIST,
        params={"cancel_min_samples": 1},
        headers=auth_header(admin_user),
    )
    assert relaxed.status_code == 200, relaxed.text
    items = relaxed.json()["items"]
    assert len(items) == 1
    assert items[0]["booster_id"] == booster_id
    assert "high_cancel_rate" in items[0]["hit_rules"]
    assert order.id in items[0]["evidence"]["high_cancel_rate"]


async def test_penalty_rule_hits_with_evidence(
    client: AsyncClient,
    admin_user: dict,
    booster_user: dict,
    db_session,
):
    """被扣赔付款达到次数阈值即命中，并带出对应订单号。"""
    booster_id = await _promote_booster(db_session, "booster@example.com")
    admin_id = (await db_session.execute(
        select(User).where(User.email == "admin_test@example.com")
    )).scalar_one().id
    order = await _make_order_row(db_session, publisher_id=admin_id)
    await _make_claim(db_session, order_id=order.id, booster_id=booster_id)

    wallet = Wallet(user_id=booster_id, available_balance=Decimal("0.00"))
    db_session.add(wallet)
    await db_session.flush()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    # 唯一约束 (order_id, booster_id, type)：同单同类型只能一条，所以第二笔
    # 扣款落在另一张订单上——这也是真实场景（两次炸单发生在不同单）。
    other_order = await _make_order_row(db_session, publisher_id=admin_id)
    for target_order in (order, other_order):
        db_session.add(
            WalletTransaction(
                wallet_id=wallet.id,
                booster_id=booster_id,
                type=WalletTransactionType.COMPENSATION_DEDUCT,
                amount=Decimal("-10.00"),
                balance_before=Decimal("100.00"),
                balance_after=Decimal("90.00"),
                order_id=target_order.id,
                created_at=now,
            )
        )
    await db_session.commit()

    resp = await client.get(RISK_LIST, headers=auth_header(admin_user))
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert len(items) == 1
    row = items[0]
    assert "penalty_deducted" in row["hit_rules"]
    assert row["penalty_count"] == 2
    assert Decimal(str(row["penalty_amount"])) == Decimal("20.00")
    assert order.id in row["evidence"]["penalty_deducted"]


async def test_fast_delivery_rule(
    client: AsyncClient,
    admin_user: dict,
    booster_user: dict,
    db_session,
):
    """接单后 60 秒交付命中极快交付；20 分钟的交付不算。"""
    booster_id = await _promote_booster(db_session, "booster@example.com")
    admin_id = (await db_session.execute(
        select(User).where(User.email == "admin_test@example.com")
    )).scalar_one().id
    base = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=1)

    for seconds, expect_hit in ((60, True), (20 * 60, False)):
        order = await _make_order_row(db_session, publisher_id=admin_id)
        claimed_at = base + timedelta(seconds=seconds)
        await _make_claim(
            db_session,
            order_id=order.id,
            booster_id=booster_id,
            status=ClaimLifecycleStatus.DELIVERED,
            claimed_at=claimed_at,
            delivered_at=claimed_at + timedelta(seconds=seconds),
        )

    resp = await client.get(
        RISK_LIST, params={"fast_delivery_count": 1}, headers=auth_header(admin_user)
    )
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert len(items) == 1
    target = items[0]
    assert target["fast_delivery_count"] == 1
    assert "fast_delivery" in target["hit_rules"]
    # 只记录真正极快的那一单，20 分钟的不进证据
    assert len(target["evidence"]["fast_delivery"]) == 1


async def test_evidence_endpoint_returns_claim_durations(
    client: AsyncClient,
    admin_user: dict,
    booster_user: dict,
    db_session,
):
    """证据下钻返回名额明细，含接单→交付秒数。"""
    booster_id = await _promote_booster(db_session, "booster@example.com")
    admin_id = (await db_session.execute(
        select(User).where(User.email == "admin_test@example.com")
    )).scalar_one().id
    order = await _make_order_row(db_session, publisher_id=admin_id)
    claimed_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=1)
    await _make_claim(
        db_session,
        order_id=order.id,
        booster_id=booster_id,
        status=ClaimLifecycleStatus.DELIVERED,
        claimed_at=claimed_at,
        delivered_at=claimed_at + timedelta(seconds=42),
    )

    resp = await client.get(
        f"{RISK_LIST}/{booster_id}/evidence", headers=auth_header(admin_user)
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["booster_id"] == booster_id
    assert len(body["items"]) == 1
    item = body["items"][0]
    assert item["order_id"] == order.id
    assert item["claim_to_deliver_seconds"] == 42
    assert item["claim_status"] == "DELIVERED"


async def test_only_hits_false_includes_clean_boosters(
    client: AsyncClient,
    admin_user: dict,
    booster_user: dict,
    db_session,
):
    """only_hits=false 时返回窗口内所有有接单记录的打手（用于校准阈值）。"""
    booster_id = await _promote_booster(db_session, "booster@example.com")
    admin_id = (await db_session.execute(
        select(User).where(User.email == "admin_test@example.com")
    )).scalar_one().id
    order = await _make_order_row(db_session, publisher_id=admin_id)
    await _make_claim(db_session, order_id=order.id, booster_id=booster_id)

    resp = await client.get(
        RISK_LIST, params={"only_hits": "false"}, headers=auth_header(admin_user)
    )
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert len(items) == 1
    assert items[0]["booster_id"] == booster_id
    assert items[0]["hit_rules"] == []
