"""Administrator endpoints."""

from datetime import datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select, update

from app.api.chat_utils import send_order_system_message
from app.api.deps import DatabaseSession, get_current_admin
from app.api.notification_utils import notify_user
from app.api.order_events import broadcast_order_state_changed
from app.models.booster_service import BoosterService
from app.models.deposit import SETTLEMENT_MODE_AFTER_APPROVAL
from app.models.game import Game, GameCategory, GamePlatform
from app.models.notification import NotificationType
from app.models.order import ClaimLifecycleStatus, Order, OrderClaim, OrderStatus
from app.models.user import BoosterApplicationStatus, User
from app.models.wallet import Wallet
from app.models.withdrawal import WithdrawalChannel, WithdrawalStatus
from app.schemas.admin import (
    AdminOrderAssignRequest,
    AdminOrderInterventionRequest,
    AdminWalletAdjustRequest,
    AdminWithdrawalMarkPaidRequest,
    AdminWithdrawalReviewRequest,
    BoosterApplicationResponse,
    BoosterApplicationReviewRequest,
)
from app.schemas.dashboard import (
    BoosterRankingResponse,
    GameDistributionResponse,
    OrderTrendResponse,
    OverviewStats,
    PublisherRankingResponse,
    UserGrowthResponse,
)
from app.schemas.game import GameCreate, GameListResponse, GameResponse, GameUpdate
from app.schemas.order import OrderListResponse, OrderResponse
from app.schemas.user import MessageResponse
from app.schemas.wallet import (
    AdminWithdrawalListResponse,
    AdminWithdrawalResponse,
    WalletResponse,
    WithdrawalListResponse,
    WithdrawalResponse,
)
from app.services.dashboard_service import get_dashboard_service
from app.services.order_service import (
    attach_designated_booster_briefs,
    get_order_service,
)
from app.services.user_service import get_user_service
# COS 托管图片的预签名改写（LOCAL 模式零行为变化）
from app.services.url_signing import sign_urls_in_payload
from app.services.wallet_service import get_wallet_service

router = APIRouter(prefix="/admin", tags=["admin"])


def _map_application_response(user: User) -> BoosterApplicationResponse:
    return BoosterApplicationResponse(
        user_id=user.id,
        username=user.username,
        email=user.email,
        role=user.role,
        status=user.booster_application_status,
        game_name=user.booster_application_game,
        current_rank=user.booster_application_current_rank,
        target_rank=user.booster_application_target_rank,
        proof_url=user.booster_application_proof_url,
        note=user.booster_application_note,
        booster_quota=user.booster_quota,
        reviewed_by_admin_id=user.reviewed_by_admin_id,
        reviewed_at=user.reviewed_at,
        review_note=user.review_note,
    )


@router.get("/users/applications", response_model=list[BoosterApplicationResponse])
async def list_user_applications(
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
    status_filter: BoosterApplicationStatus | None = Query(default=None, alias="status"),
) -> list[BoosterApplicationResponse]:
    user_service = get_user_service(db)
    users = await user_service.list_booster_applications(status_filter=status_filter)
    return [_map_application_response(user) for user in users]


@router.put("/users/{user_id}/review", response_model=BoosterApplicationResponse)
async def review_user_application(
    user_id: int,
    payload: BoosterApplicationReviewRequest,
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
) -> BoosterApplicationResponse:
    user_service = get_user_service(db)
    updated_user = await user_service.review_booster_application(
        admin=current_admin,
        target_user_id=user_id,
        approve=payload.approve,
        booster_quota=payload.booster_quota,
        review_note=payload.review_note,
    )
    return _map_application_response(updated_user)


@router.get("/orders", response_model=OrderListResponse)
async def list_all_orders_for_admin(
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
    status_filter: Annotated[
        str | None,
        Query(alias="status", description="按订单状态筛选；CANCELLING=申请取消中（有待处理的取消协商）；AFTER_SALE=售后中（存在进行中的售后申请）"),
    ] = None,
    game_name: Annotated[
        str | None,
        Query(description="按游戏名称筛选", max_length=100),
    ] = None,
    boss_contact: Annotated[
        str | None,
        Query(description="按老板ID模糊筛选", max_length=64),
    ] = None,
    q: Annotated[
        str | None,
        Query(max_length=100, description="综合搜索：订单号精确命中优先，其次标题/游戏/需求内容"),
    ] = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> OrderListResponse:
    """后台派单管理列表：全站订单 + 与用户端一致的搜索/筛选/分页。"""
    from app.api.endpoints.orders import _resolve_order_status_filter

    order_service = get_order_service(db)
    resolved_status, cancel_pending_only, after_sale_only = (
        _resolve_order_status_filter(status_filter)
    )
    orders, total, _hall_max_updated_at, _hall_earliest_deadline = await order_service.list_orders(
        user=current_admin,
        game_name=game_name,
        status_filter=resolved_status,
        page=page,
        page_size=page_size,
        boss_contact=boss_contact,
        q=q,
        cancel_pending_only=cancel_pending_only,
        after_sale_only=after_sale_only,
    )
    pages = (total + page_size - 1) // page_size if total > 0 else 0

    responses = [OrderResponse.model_validate(order) for order in orders]
    # 后台派单列表同样展示指定接单人（按页一次 SELECT，避免 N+1）。
    await attach_designated_booster_briefs(db, responses)
    # Per-order claim counters for the admin review workflow.
    status_counts = await order_service.claim_status_counts([order.id for order in orders])
    pending_cancel_ids = await order_service.pending_cancel_order_ids(
        [order.id for order in orders]
    )
    # 「售后中」标记：后台列表也要能看出哪单有进行中售后（与用户端列表同口径）
    pending_after_sale_ids = await order_service.pending_after_sale_order_ids(
        [order.id for order in orders]
    )
    for response in responses:
        counts = status_counts.get(response.id, {})
        response.pending_review_count = counts.get("PENDING_REVIEW", 0)
        response.settled_count = counts.get("SETTLED", 0)
        # 「申请取消中」：取消协商挂起期间徽标不再显示进行中
        response.cancel_pending = response.id in pending_cancel_ids
        response.after_sale_pending = response.id in pending_after_sale_ids

    return OrderListResponse(
        items=responses,
        total=total,
        page=page,
        page_size=page_size,
        pages=pages,
    )


@router.put("/orders/{order_id}/intervene", response_model=OrderResponse)
async def intervene_order(
    order_id: int,
    payload: AdminOrderInterventionRequest,
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
) -> OrderResponse:
    allowed_actions = (OrderStatus.CANCELLED, OrderStatus.DISPUTED, OrderStatus.DELIVERED, OrderStatus.COMPLETED)
    if payload.action not in allowed_actions:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="管理员干预仅支持取消、争议、确认交付或完结订单",
        )

    # Lock the order row so this intervention cannot race with
    # complete_order / other interventions and double-increment order_count.
    order_result = await db.execute(
        select(Order).where(Order.id == order_id).with_for_update()
    )
    order = order_result.scalar_one_or_none()
    if order is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="订单不存在",
        )

    previous_status = order.status
    if payload.action == OrderStatus.COMPLETED:
        # Force completion must not strand other multi-claim work or bypass an
        # AFTER_APPROVAL hold.  The order row is already locked; lock claims
        # too, then reject while any claim still owns active work or a held
        # approved payout.
        active_claims_result = await db.execute(
            select(OrderClaim)
            .where(
                OrderClaim.order_id == order.id,
                OrderClaim.status.in_(
                    (ClaimLifecycleStatus.CLAIMED, ClaimLifecycleStatus.DELIVERED)
                ),
            )
            .with_for_update()
        )
        active_claims = list(active_claims_result.scalars().all())
        held_approval = any(
            claim.settlement_mode_snapshot == SETTLEMENT_MODE_AFTER_APPROVAL
            and claim.approved_at is not None
            for claim in active_claims
        )
        if active_claims:
            detail = (
                "存在尚未到固定结算时间的通过后结算记录，不能强制完结订单"
                if held_approval
                else "存在未完成的报名记录，不能强制完结订单"
            )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=detail,
            )

        # Also refuse completion if a legacy cancellation left a positive
        # compensation hold.  Releasing it here would silently change the
        # intervention's semantics; cancellation repair is the safe owner of
        # that cleanup.
        all_claims_result = await db.execute(
            select(OrderClaim)
            .where(OrderClaim.order_id == order.id)
            .with_for_update()
        )
        wallet_service = get_wallet_service(db)
        for claim in all_claims_result.scalars().all():
            wallet = await wallet_service.get_or_create_wallet(claim.booster_id)
            if await wallet_service.outstanding_compensation_hold(
                wallet, order_id=order.id, booster_id=claim.booster_id
            ) > 0:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="订单仍有未清理的赔偿金冻结，不能强制完结订单",
                )
    if payload.action == OrderStatus.CANCELLED:
        order = await get_order_service(db).cancel_order_by_admin(
            order_id,
            reason=payload.reason,
        )
    else:
        order.status = payload.action
        if payload.reason:
            order.notes = f"[ADMIN] {payload.reason}" + (f"\n{order.notes}" if order.notes else "")

    if payload.action == OrderStatus.DELIVERED and previous_status != OrderStatus.DELIVERED:
        order.delivered_at = datetime.now(timezone.utc)

    if payload.action == OrderStatus.COMPLETED and previous_status != OrderStatus.COMPLETED:
        order.completed_at = datetime.now(timezone.utc)
        if order.service_id is not None:
            await db.execute(
                update(BoosterService)
                .where(BoosterService.id == order.service_id)
                .values(order_count=BoosterService.order_count + 1)
            )

    await db.flush()

    # Admin completion follows the same in-transaction, idempotent settlement
    # path as customer confirmation. Only a still-active claim may be paid:
    # order.booster_id can point at a cancelled booster after admin
    # cancellation, and generic settlement by booster_id would pay that stale
    # user. No active claim means nothing left to settle.
    if payload.action == OrderStatus.COMPLETED and order.booster_id is not None:
        active_claim_result = await db.execute(
            select(OrderClaim).where(
                OrderClaim.order_id == order.id,
                OrderClaim.booster_id == order.booster_id,
                OrderClaim.status.not_in(
                    (ClaimLifecycleStatus.SETTLED, ClaimLifecycleStatus.CANCELLED)
                ),
            )
        )
        active_claim = active_claim_result.scalar_one_or_none()
        if active_claim is not None:
            await get_order_service(db)._settle_claim(order, active_claim)
    await db.refresh(order)
    await send_order_system_message(
        db=db,
        order_id=order.id,
        content=f"管理员已介入：{payload.reason}" if payload.reason else "管理员已介入处理订单",
        meta_json={
            "event": "admin_intervened",
            "order_id": order.id,
            "admin_id": current_admin.id,
            "action": payload.action.value,
            "reason": payload.reason,
        },
    )
    await broadcast_order_state_changed(
        order_id=order.id,
        status=order.status,
        claim_status=order.claim_status,
        claimed_count=order.claimed_count,
    )
    return OrderResponse.model_validate(order)


@router.put("/orders/{order_id}/assign", response_model=OrderResponse, summary="管理员派单")
async def assign_order(
    order_id: int,
    payload: AdminOrderAssignRequest,
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
) -> OrderResponse:
    """
    Assign a PENDING order to a booster.

    - Only PENDING orders without a booster can be assigned
    - Target must be an active BOOSTER with free quota
    - Notifies both the booster and the order owner
    """
    order_service = get_order_service(db)
    order = await order_service.assign_order(order_id, payload.booster_id, current_admin)

    await send_order_system_message(
        db=db,
        order_id=order.id,
        content=f"管理员已将订单派单给代练 {order.booster.username}"
        if order.booster is not None
        else "管理员已派单",
        meta_json={
            "event": "order_assigned",
            "order_id": order.id,
            "admin_id": current_admin.id,
            "booster_id": payload.booster_id,
            "reason": payload.reason,
        },
    )
    await notify_user(
        db,
        user_id=payload.booster_id,
        type=NotificationType.ORDER_ACCEPTED,
        title="管理员向您派单",
        content=f"管理员已将订单「{order.game_name}」派单给您，请及时处理",
        link=f"/orders/{order.id}",
        ref_id=order.id,
    )
    await notify_user(
        db,
        user_id=order.user_id,
        type=NotificationType.ORDER_ACCEPTED,
        title="订单已派单",
        content=f"您的订单「{order.game_name}」已由管理员派单给代练"
        + (f" {order.booster.username}" if order.booster is not None else ""),
        link=f"/orders/{order.id}",
        ref_id=order.id,
    )

    await broadcast_order_state_changed(
        order_id=order.id,
        status=order.status,
        claim_status=order.claim_status,
        claimed_count=order.claimed_count,
    )

    return OrderResponse.model_validate(order)


# =============================================================================
# Game catalog management (boss-only catalog: add / activate / reorder games)
# =============================================================================


@router.get("/games", response_model=GameListResponse, summary="游戏全量列表（含未上架）")
async def admin_list_games(
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
    category: GameCategory | None = Query(default=None, description="按分类筛选"),
    platform: GamePlatform | None = Query(default=None, description="按平台筛选"),
    is_active: bool | None = Query(default=None, description="按上架状态筛选"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=100, ge=1, le=200),
) -> GameListResponse:
    """
    管理员游戏目录全量列表：返回全部游戏（含 is_active=0 的未上架游戏）。

    对外列表（/games，用户/打手视角）只返回 is_active=1 的游戏；
    本接口供老板后台管理使用。
    """
    filters = []
    if category is not None:
        filters.append(Game.category == category)
    if platform is not None:
        filters.append(Game.platform == platform)
    if is_active is not None:
        filters.append(Game.is_active.is_(bool(is_active)))

    count_stmt = select(func.count()).select_from(Game).where(*filters)
    total = (await db.execute(count_stmt)).scalar_one()

    stmt = (
        select(Game)
        .where(*filters)
        .order_by(Game.sort_order.asc(), Game.id.asc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    result = await db.execute(stmt)
    games = result.scalars().all()
    pages = (total + page_size - 1) // page_size if total > 0 else 0
    return GameListResponse(
        items=[GameResponse.model_validate(g) for g in games],
        total=total,
        page=page,
        page_size=page_size,
        pages=pages,
    )


@router.post(
    "/games",
    response_model=GameResponse,
    status_code=status.HTTP_201_CREATED,
    summary="创建游戏（默认下架）",
)
async def admin_create_game(
    payload: GameCreate,
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
) -> GameResponse:
    """
    后台新建游戏。is_active 默认为 0（下架）——老板创建后可再上架。
    """
    game = Game(**payload.model_dump())
    db.add(game)
    await db.flush()
    await db.refresh(game)
    return GameResponse.model_validate(game)


@router.put("/games/{game_id}", response_model=GameResponse, summary="更新游戏（上架/下架/改名/排序）")
async def admin_update_game(
    game_id: int,
    payload: GameUpdate,
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
) -> GameResponse:
    """更新游戏属性：is_active 上架/下架、name/english_name 改名、sort_order 排序等。"""
    result = await db.execute(select(Game).where(Game.id == game_id))
    game = result.scalar_one_or_none()
    if game is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="游戏不存在",
        )
    update_data = payload.model_dump(exclude_unset=True)
    for field, value in update_data.items():
        setattr(game, field, value)
    await db.flush()
    await db.refresh(game)
    return GameResponse.model_validate(game)


@router.delete("/games/{game_id}", response_model=MessageResponse, summary="删除游戏")
async def admin_delete_game(
    game_id: int,
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
) -> MessageResponse:
    """
    删除游戏（硬删）。关联订单的 game_id 置空（ON DELETE SET NULL），
    关联服务卡片随删除（ON DELETE CASCADE）。
    """
    result = await db.execute(select(Game).where(Game.id == game_id))
    game = result.scalar_one_or_none()
    if game is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="游戏不存在",
        )
    await db.delete(game)
    await db.flush()
    return MessageResponse(message="游戏已删除", success=True)


# =============================================================================
# Wallet / withdrawal management endpoints
# =============================================================================


def _map_admin_withdrawal(withdrawal) -> AdminWithdrawalResponse:
    data = WithdrawalResponse.model_validate(withdrawal).model_dump()
    username = withdrawal.user.username if withdrawal.user is not None else None
    user_email = withdrawal.user.email if withdrawal.user is not None else None
    return AdminWithdrawalResponse(**data, username=username, user_email=user_email)


async def _map_admin_withdrawals_for_view(db, withdrawals) -> list[AdminWithdrawalResponse]:
    """后台提现记录统一映射 + COS 模式下收款二维码的预签名改写。

    后台打款需要看用户的收款二维码，所以管理员视角必须能拿到签名 URL
    （管理员在 ``url_signing.authorize_url`` 始终放行）。LOCAL 模式原样返回，
    历史 ``/uploads`` 直读行为不变；列表与单条回显共用这一处 hook。
    """
    return await sign_urls_in_payload(
        db, [_map_admin_withdrawal(w) for w in withdrawals]
    )


@router.get("/withdrawals", response_model=AdminWithdrawalListResponse, summary="提现申请列表")
async def list_withdrawals_for_admin(
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
    status_filter: WithdrawalStatus | None = Query(default=None, alias="status"),
    channel_filter: WithdrawalChannel | None = Query(default=None, alias="channel"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> AdminWithdrawalListResponse:
    """List all withdrawal requests (newest first), with applicant username."""
    wallet_service = get_wallet_service(db)
    withdrawals, total = await wallet_service.list_withdrawals(
        status_filter=status_filter,
        channel_filter=channel_filter,
        page=page,
        page_size=page_size,
    )
    pages = (total + page_size - 1) // page_size if total > 0 else 0
    return AdminWithdrawalListResponse(
        items=await _map_admin_withdrawals_for_view(db, withdrawals),
        total=total,
        page=page,
        page_size=page_size,
        pages=pages,
    )


@router.post("/withdrawals/{withdrawal_id}/review", response_model=AdminWithdrawalResponse, summary="审核提现申请")
async def review_withdrawal(
    withdrawal_id: int,
    payload: AdminWithdrawalReviewRequest,
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
) -> AdminWithdrawalResponse:
    """
    Approve or reject a PENDING withdrawal.

    - approve: status -> APPROVED (amount stays frozen awaiting payout)
    - reject: status -> REJECTED, frozen amount refunded to available balance
    """
    if payload.action == "reject" and not payload.reason:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="驳回提现必须填写原因",
        )

    wallet_service = get_wallet_service(db)
    withdrawal = await wallet_service.review_withdrawal(
        withdrawal_id,
        current_admin,
        approve=payload.action == "approve",
        reason=payload.reason,
    )
    return (await _map_admin_withdrawals_for_view(db, [withdrawal]))[0]


@router.post("/withdrawals/{withdrawal_id}/mark-paid", response_model=AdminWithdrawalResponse, summary="标记提现已打款")
async def mark_withdrawal_paid(
    withdrawal_id: int,
    payload: AdminWithdrawalMarkPaidRequest,
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
) -> AdminWithdrawalResponse:
    """
    Mark an APPROVED withdrawal as PAID.

    Deducts the frozen amount, accumulates total_withdrawn and records
    paid_by / paid_at / payment_reference.
    """
    wallet_service = get_wallet_service(db)
    withdrawal = await wallet_service.mark_withdrawal_paid(
        withdrawal_id,
        current_admin,
        payment_reference=payload.payment_reference,
    )
    return (await _map_admin_withdrawals_for_view(db, [withdrawal]))[0]


@router.post("/wallets/{user_id}/adjust", response_model=WalletResponse, summary="管理员调账")
async def adjust_wallet(
    user_id: int,
    payload: AdminWalletAdjustRequest,
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
) -> WalletResponse:
    """
    Manually adjust a user's available balance.

    Positive amount credits, negative amount debits. Zero amounts and
    adjustments that would make the balance negative are rejected.
    """
    user_result = await db.execute(select(User).where(User.id == user_id))
    if user_result.scalar_one_or_none() is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="用户不存在",
        )

    wallet_service = get_wallet_service(db)
    wallet = await wallet_service.get_or_create_wallet(user_id)
    await wallet_service.admin_adjust(
        wallet,
        amount=payload.amount,
        operator_id=current_admin.id,
        reason=payload.reason,
    )
    await db.refresh(wallet)
    return WalletResponse.model_validate(wallet)


# =============================================================================
# Dashboard analytics endpoints
# =============================================================================


@router.get("/dashboard/overview", response_model=OverviewStats, summary="数据看板概览")
async def dashboard_overview(
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
) -> OverviewStats:
    """平台概览统计：用户数、订单数、收入等。"""
    svc = get_dashboard_service(db)
    return await svc.get_overview()


@router.get("/dashboard/order-trend", response_model=OrderTrendResponse, summary="订单趋势")
async def dashboard_order_trend(
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
    period: str = Query(default="day", pattern="^(day|week|month)$"),
    days: int = Query(default=30, ge=7, le=365),
) -> OrderTrendResponse:
    """订单创建趋势图数据。"""
    svc = get_dashboard_service(db)
    return await svc.get_order_trend(period=period, days=days)


@router.get(
    "/dashboard/game-distribution",
    response_model=GameDistributionResponse,
    summary="游戏分布",
)
async def dashboard_game_distribution(
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
) -> GameDistributionResponse:
    """各游戏订单数量和收入分布。"""
    svc = get_dashboard_service(db)
    return await svc.get_game_distribution()


@router.get(
    "/dashboard/booster-ranking",
    response_model=BoosterRankingResponse,
    summary="代练排行榜",
)
async def dashboard_booster_ranking(
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
    limit: int = Query(default=20, ge=1, le=50),
) -> BoosterRankingResponse:
    """代练排行榜（按完成数和信誉分）。"""
    svc = get_dashboard_service(db)
    return await svc.get_booster_ranking(limit=limit)


@router.get(
    "/dashboard/publisher-ranking",
    response_model=PublisherRankingResponse,
    summary="发单榜",
)
async def dashboard_publisher_ranking(
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
    period: Annotated[
        Literal["day", "week", "all"],
        Query(description="榜单周期：day=日榜 / week=周榜 / all=总榜"),
    ] = "day",
    limit: int = Query(default=30, ge=1, le=100),
) -> PublisherRankingResponse:
    """发单榜（按发单金额，排除已取消/已退款订单）。"""
    svc = get_dashboard_service(db)
    return await svc.get_publisher_ranking(period=period, limit=limit)


@router.get(
    "/dashboard/user-growth",
    response_model=UserGrowthResponse,
    summary="用户增长",
)
async def dashboard_user_growth(
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
    days: int = Query(default=30, ge=7, le=365),
) -> UserGrowthResponse:
    """用户注册增长趋势。"""
    svc = get_dashboard_service(db)
    return await svc.get_user_growth(days=days)
