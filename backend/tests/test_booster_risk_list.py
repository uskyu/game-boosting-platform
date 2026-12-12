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
    approved_at: datetime | None = None,
    settled_at: datetime | None = None,
) -> OrderClaim:
    claim = OrderClaim(
        order_id=order_id,
        booster_id=booster_id,
        status=status,
        created_at=claimed_at or datetime.now(timezone.utc).replace(tzinfo=None),
        delivered_at=delivered_at,
        approved_at=approved_at,
        settled_at=settled_at,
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
    created_at: datetime | None = None,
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
        created_at=created_at or datetime.now(timezone.utc).replace(tzinfo=None),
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


# ---------------------------------------------------------------------------
# 订单号反查（老板发单号来时的最快路径）
# ---------------------------------------------------------------------------

ORDER_LOOKUP = "/admin/risk/order-lookup"


async def test_order_lookup_requires_admin(client: AsyncClient, booster_user: dict):
    """普通打手无权按订单号反查。"""
    resp = await client.get(
        ORDER_LOOKUP, params={"order_id": 1}, headers=auth_header(booster_user)
    )
    assert resp.status_code == 403, resp.text


async def test_order_lookup_not_found(client: AsyncClient, admin_user: dict):
    """订单不存在返回 404，文案带订单号。"""
    resp = await client.get(
        ORDER_LOOKUP, params={"order_id": 999999}, headers=auth_header(admin_user)
    )
    assert resp.status_code == 404, resp.text
    assert "999999" in resp.json()["detail"]


async def test_order_lookup_without_claim(
    client: AsyncClient, admin_user: dict, db_session
):
    """订单存在但无人接单：has_claim=false，claims 为空，仍返回订单信息。"""
    admin_id = (await db_session.execute(
        select(User).where(User.email == "admin_test@example.com")
    )).scalar_one().id
    order = await _make_order_row(db_session, publisher_id=admin_id)

    resp = await client.get(
        ORDER_LOOKUP, params={"order_id": order.id}, headers=auth_header(admin_user)
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["has_claim"] is False
    assert body["claims"] == []
    assert body["order"]["id"] == order.id


async def test_order_lookup_returns_claim_and_profile(
    client: AsyncClient,
    admin_user: dict,
    booster_user: dict,
    db_session,
):
    """有接单记录时返回打手名、本单表现与历史画像（与列表同口径）。"""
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
        delivered_at=claimed_at + timedelta(seconds=45),
    )

    resp = await client.get(
        ORDER_LOOKUP, params={"order_id": order.id}, headers=auth_header(admin_user)
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["has_claim"] is True
    assert body["order"]["id"] == order.id
    claim = body["claims"][0]
    assert claim["booster_id"] == booster_id
    assert claim["booster_name"] == "TestBooster"
    assert claim["claim_status"] == "DELIVERED"
    # 状态必须是中文字面，不能再把枚举值甩给管理员（老板 2026-12-12）
    assert claim["claim_status_label"] == "已交付待审核"
    assert body["order"]["status_label"] == "待接单"
    # 本单表现：接单到交付 45 秒
    assert claim["claim_to_deliver_seconds"] == 45
    # 历史画像字段齐全（值与列表口径一致，这里只校验存在与类型）
    assert claim["total_claims"] >= 1
    assert isinstance(claim["hit_rules"], list)
    assert "profile_days" in body


async def test_order_lookup_timeline_has_every_gap(
    client: AsyncClient,
    admin_user: dict,
    booster_user: dict,
    db_session,
):
    """时间轴必须给出发布→接单→交付→审核→结算每一段的秒数。

    老板 2026-12-12 反馈：只给「交付耗时」一个数字看不懂，必须每段都算出来。
    """
    booster_id = await _promote_booster(db_session, "booster@example.com")
    admin_id = (await db_session.execute(
        select(User).where(User.email == "admin_test@example.com")
    )).scalar_one().id
    published = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=10)
    claimed = published + timedelta(seconds=90)          # 发布后 90 秒被接
    delivered = claimed + timedelta(seconds=3600)        # 干活 1 小时
    approved = delivered + timedelta(seconds=120)        # 审核 2 分钟
    settled = approved + timedelta(seconds=30)           # 结算 30 秒
    order = await _make_order_row(
        db_session, publisher_id=admin_id, created_at=published
    )
    await _make_claim(
        db_session,
        order_id=order.id,
        booster_id=booster_id,
        status=ClaimLifecycleStatus.SETTLED,
        claimed_at=claimed,
        delivered_at=delivered,
        approved_at=approved,
        settled_at=settled,
    )

    resp = await client.get(
        ORDER_LOOKUP, params={"order_id": order.id}, headers=auth_header(admin_user)
    )
    assert resp.status_code == 200, resp.text
    claim = resp.json()["claims"][0]
    steps = {step["key"]: step for step in claim["timeline"]["steps"]}

    # 五个节点齐全且顺序固定
    assert [step["key"] for step in claim["timeline"]["steps"]] == [
        "published", "claimed", "delivered", "approved", "settled",
    ]
    # 每段间隔：发布→接单 90 / 接单→交付 3600 / 交付→审核 120 / 审核→结算 30
    assert steps["published"]["gap_seconds"] is None  # 首节点没有"上一段"
    assert steps["claimed"]["gap_seconds"] == 90
    assert steps["delivered"]["gap_seconds"] == 3600
    assert steps["approved"]["gap_seconds"] == 120
    assert steps["settled"]["gap_seconds"] == 30
    # 全流程总耗时 = 发布到结算
    assert claim["timeline"]["total_seconds"] == 90 + 3600 + 120 + 30
    # 节点时间带 Z，前端才能按 UTC 正确解析（否则差 8 小时）
    assert steps["claimed"]["at"].endswith("Z")


async def test_order_lookup_timeline_marks_unreached_steps(
    client: AsyncClient,
    admin_user: dict,
    booster_user: dict,
    db_session,
):
    """只接了单没交付时，后面节点必须是「未到达」而不是 0 秒。"""
    booster_id = await _promote_booster(db_session, "booster@example.com")
    admin_id = (await db_session.execute(
        select(User).where(User.email == "admin_test@example.com")
    )).scalar_one().id
    order = await _make_order_row(db_session, publisher_id=admin_id)
    claimed_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=5)
    await _make_claim(
        db_session,
        order_id=order.id,
        booster_id=booster_id,
        status=ClaimLifecycleStatus.CLAIMED,
        claimed_at=claimed_at,
    )

    resp = await client.get(
        ORDER_LOOKUP, params={"order_id": order.id}, headers=auth_header(admin_user)
    )
    assert resp.status_code == 200, resp.text
    steps = {step["key"]: step for step in resp.json()["claims"][0]["timeline"]["steps"]}
    assert steps["published"]["at"] is not None
    assert steps["claimed"]["at"] is not None
    for key in ("delivered", "approved", "settled"):
        assert steps[key]["at"] is None, f"{key} 不该有值"
        assert steps[key]["gap_seconds"] is None, f"{key} 不该算出间隔"


async def test_order_lookup_timeline_flags_time_travel(
    client: AsyncClient,
    admin_user: dict,
    booster_user: dict,
    db_session,
):
    """接单时间早于发布时间（人工修过 created_at 的老单）要显式标 anomalous。

    生产真实存在这种数据（本地订单 120 就是）。不能静默给 null——否则管理员
    会以为是「没记录」，而不是「数据有问题」。
    """
    booster_id = await _promote_booster(db_session, "booster@example.com")
    admin_id = (await db_session.execute(
        select(User).where(User.email == "admin_test@example.com")
    )).scalar_one().id
    published = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=1)
    order = await _make_order_row(
        db_session, publisher_id=admin_id, created_at=published
    )
    # 接单比发布早 2 天：时间倒流
    claimed_time = published - timedelta(days=2)
    await _make_claim(
        db_session,
        order_id=order.id,
        booster_id=booster_id,
        status=ClaimLifecycleStatus.DELIVERED,
        claimed_at=claimed_time,
        delivered_at=claimed_time + timedelta(seconds=30),
    )

    resp = await client.get(
        ORDER_LOOKUP, params={"order_id": order.id}, headers=auth_header(admin_user)
    )
    assert resp.status_code == 200, resp.text
    claim = resp.json()["claims"][0]
    steps = {step["key"]: step for step in claim["timeline"]["steps"]}
    assert steps["claimed"]["anomalous"] is True
    assert steps["claimed"]["gap_seconds"] is None
    # 发布被污染不影响后面可信的段
    assert steps["delivered"]["anomalous"] is False
    assert steps["delivered"]["gap_seconds"] == 30
    # 总耗时无意义：最后一个节点早于发布，不能给 0
    assert claim["timeline"]["total_seconds"] is None


async def test_booster_lookup_claims_carry_timeline(
    client: AsyncClient,
    admin_user: dict,
    booster_user: dict,
    db_session,
):
    """打手反查的接单列表也要带时间轴，且不限窗口（含历史单）。"""
    booster_id = await _promote_booster(db_session, "booster@example.com")
    admin_id = (await db_session.execute(
        select(User).where(User.email == "admin_test@example.com")
    )).scalar_one().id
    published = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=120)
    order = await _make_order_row(
        db_session, publisher_id=admin_id, created_at=published
    )
    claimed = published + timedelta(seconds=15)
    delivered = claimed + timedelta(seconds=600)
    await _make_claim(
        db_session,
        order_id=order.id,
        booster_id=booster_id,
        status=ClaimLifecycleStatus.DELIVERED,
        claimed_at=claimed,
        delivered_at=delivered,
    )

    resp = await client.get(
        "/admin/risk/booster-lookup",
        params={"booster_id": booster_id, "days": 7},
        headers=auth_header(admin_user),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    # 120 天前的单超出 days=7 画像窗口，但接单列表必须仍然查得到
    assert body["claims_total"] == 1, body
    item = body["claims"][0]
    assert item["order_id"] == order.id
    assert item["claim_status_label"] == "已交付待审核"
    steps = {step["key"]: step for step in item["timeline"]["steps"]}
    assert steps["claimed"]["gap_seconds"] == 15
    assert steps["delivered"]["gap_seconds"] == 600
    # 画像仍是窗口口径：窗口内没接单记录
    assert body["total_claims"] == 0


async def test_order_lookup_ignores_time_window_for_order(
    client: AsyncClient,
    admin_user: dict,
    booster_user: dict,
    db_session,
):
    """订单本身不受 days 限制：窗口外的老订单依然能查到。

    窗口只影响打手历史画像的统计范围。
    """
    booster_id = await _promote_booster(db_session, "booster@example.com")
    admin_id = (await db_session.execute(
        select(User).where(User.email == "admin_test@example.com")
    )).scalar_one().id
    order = await _make_order_row(db_session, publisher_id=admin_id)
    # 接单时间在 200 天前，远超 days=7 的窗口
    old = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=200)
    await _make_claim(
        db_session,
        order_id=order.id,
        booster_id=booster_id,
        status=ClaimLifecycleStatus.SETTLED,
        claimed_at=old,
    )

    resp = await client.get(
        ORDER_LOOKUP,
        params={"order_id": order.id, "days": 7},
        headers=auth_header(admin_user),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    # 订单与接单人依然返回
    assert body["has_claim"] is True
    assert body["claims"][0]["booster_id"] == booster_id
    assert body["profile_days"] == 7
    # 但历史画像窗口内没有他的接单记录
    assert body["claims"][0]["total_claims"] == 0
