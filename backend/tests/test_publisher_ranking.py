"""发单榜：按发单金额聚合，排除取消/退款/管理员，周期按北京时间。"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.order import Order, OrderStatus, PaymentStatus
from app.services.dashboard_service import DashboardService
from app.services.leaderboard_service import _period_start_utc
from tests.conftest import auth_header


def _order(
    publisher_id: int,
    price: str,
    title: str,
    *,
    status: OrderStatus = OrderStatus.PENDING,
    payment_status: PaymentStatus = PaymentStatus.UNPAID,
    max_claims: int = 1,
    created_at: datetime | None = None,
) -> Order:
    order = Order(
        user_id=publisher_id,
        game_name="三角洲行动",
        current_rank="黄金",
        target_rank="钻石",
        title=title,
        price=Decimal(price),
        status=status,
        payment_status=payment_status,
        max_claims=max_claims,
        claimed_count=1,
    )
    if created_at is not None:
        order.created_at = created_at
        order.updated_at = created_at
    return order


async def test_publisher_ranking_sorts_by_amount_and_order_count(
    db_session: AsyncSession, registered_user: dict, booster_user: dict
):
    publisher_a = registered_user["user"]["id"]
    publisher_b = booster_user["user"]["id"]
    db_session.add_all(
        [
            _order(publisher_a, "100.00", "A-1"),
            _order(publisher_a, "50.00", "A-2"),
            _order(publisher_b, "80.00", "B-1"),
        ]
    )
    await db_session.commit()

    result = await DashboardService(db_session).get_publisher_ranking("all")
    assert [item.user_id for item in result.items] == [publisher_a, publisher_b]
    assert [item.rank for item in result.items] == [1, 2]
    assert [item.username for item in result.items] == ["TestUser", "TestBooster"]
    assert result.items[0].order_count == 2
    assert result.items[0].total_amount == 150.0
    assert result.items[1].order_count == 1
    assert result.items[1].total_amount == 80.0


async def test_publisher_ranking_ties_break_by_earliest_order_time(
    db_session: AsyncSession, registered_user: dict, booster_user: dict
):
    publisher_a = registered_user["user"]["id"]
    publisher_b = booster_user["user"]["id"]
    # 同额 100：B 的最早发单时间更早，应排在 A 前面。
    db_session.add_all(
        [
            _order(publisher_a, "100.00", "A-1"),
            _order(
                publisher_b,
                "100.00",
                "B-1",
                created_at=datetime.now(timezone.utc).replace(tzinfo=None)
                - timedelta(hours=1),
            ),
        ]
    )
    await db_session.commit()

    result = await DashboardService(db_session).get_publisher_ranking("all")
    assert [item.user_id for item in result.items] == [publisher_b, publisher_a]
    assert [item.total_amount for item in result.items] == [100.0, 100.0]


async def test_publisher_ranking_counts_each_order_once_regardless_of_max_claims(
    db_session: AsyncSession, registered_user: dict
):
    publisher_id = registered_user["user"]["id"]
    db_session.add(_order(publisher_id, "100.00", "三名额单", max_claims=3))
    await db_session.commit()

    result = await DashboardService(db_session).get_publisher_ranking("all")
    assert len(result.items) == 1
    assert result.items[0].order_count == 1
    # 每单只计一次 price，不乘 max_claims（不是 300）。
    assert result.items[0].total_amount == 100.0


async def test_publisher_ranking_excludes_cancelled_refunded_and_admin_orders(
    db_session: AsyncSession, registered_user: dict, admin_user: dict
):
    publisher_id = registered_user["user"]["id"]
    admin_id = admin_user["user"]["id"]
    db_session.add_all(
        [
            _order(publisher_id, "60.00", "有效单"),
            _order(publisher_id, "50.00", "取消单", status=OrderStatus.CANCELLED),
            _order(
                publisher_id,
                "40.00",
                "退款单",
                payment_status=PaymentStatus.REFUNDED,
            ),
            _order(admin_id, "30.00", "管理员发布单"),
        ]
    )
    await db_session.commit()

    result = await DashboardService(db_session).get_publisher_ranking("all")
    assert [item.user_id for item in result.items] == [publisher_id]
    assert result.items[0].order_count == 1
    assert result.items[0].total_amount == 60.0


async def test_publisher_ranking_day_excludes_old_order_but_all_includes_it(
    db_session: AsyncSession, registered_user: dict
):
    publisher_id = registered_user["user"]["id"]
    eight_days_ago = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(
        days=8
    )
    db_session.add(_order(publisher_id, "88.00", "八天前", created_at=eight_days_ago))
    await db_session.commit()

    day = await DashboardService(db_session).get_publisher_ranking("day")
    assert day.items == []

    all_time = await DashboardService(db_session).get_publisher_ranking("all")
    assert len(all_time.items) == 1
    assert all_time.items[0].total_amount == 88.0


async def test_publisher_ranking_week_starts_at_beijing_monday_midnight(
    db_session: AsyncSession, registered_user: dict
):
    publisher_id = registered_user["user"]["id"]
    week_start = _period_start_utc("week", datetime.now(timezone.utc))
    assert week_start is not None

    # 不依赖“今天星期几”：周一 00:00 整计入，前一秒不计入。
    db_session.add_all(
        [
            _order(publisher_id, "10.00", "周一零点整", created_at=week_start),
            _order(
                publisher_id,
                "20.00",
                "周一前最后一秒",
                created_at=week_start - timedelta(seconds=1),
            ),
        ]
    )
    await db_session.commit()

    week = await DashboardService(db_session).get_publisher_ranking("week")
    assert len(week.items) == 1
    assert week.items[0].order_count == 1
    assert week.items[0].total_amount == 10.0


async def test_publisher_ranking_api_requires_admin(
    client,
    db_session: AsyncSession,
    registered_user: dict,
    booster_user: dict,
    admin_user: dict,
):
    publisher_id = registered_user["user"]["id"]
    db_session.add(_order(publisher_id, "120.00", "接口单"))
    await db_session.commit()

    resp = await client.get(
        "/admin/dashboard/publisher-ranking",
        params={"period": "all", "limit": 10},
        headers=auth_header(admin_user),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["period"] == "all"
    item = next(row for row in body["items"] if row["user_id"] == publisher_id)
    assert item["rank"] == 1
    assert item["order_count"] == 1
    assert item["total_amount"] == 120.0

    resp = await client.get(
        "/admin/dashboard/publisher-ranking",
        params={"period": "all"},
        headers=auth_header(booster_user),
    )
    assert resp.status_code == 403, resp.text
