"""
Order service module.
Business logic for order management operations.
"""

import logging
import math
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import Text, and_, case, cast, exists, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, joinedload, selectinload

from app.core.money import resolve_service_fee_rate
from app.core.product_time import product_day_bounds
from app.core.security import encrypt_text, escape_like
from app.core.title_rules import apply_title_replacements, normalize_rules
from app.models.booster_service import BoosterService
from app.models.booster_tag import DEFAULT_BOOSTER_TAG_COLOR, BoosterTag
from app.models.deposit import (
    SETTLEMENT_MODE_AFTER_APPROVAL,
    SETTLEMENT_MODE_AFTER_DELIVERY,
    SETTLEMENT_MODE_ORDER_DELAY,
    DepositSetting,
    DepositTier,
)
from app.models.game import Game
from app.models.order import (
    ClaimLifecycleStatus,
    ClaimStatus,
    Order,
    OrderClaim,
    OrderStatus,
    PaymentStatus,
)
from app.models.order_after_sale import AfterSaleStatus, OrderAfterSale
from app.models.order_cancel_request import OrderCancelRequest, OrderCancelRequestStatus
from app.models.publisher_blacklist import PublisherBlacklist
from app.models.user import User, UserRole
from app.models.wallet import Wallet, WalletTransaction, WalletTransactionType
from app.schemas.booster_service import BoosterServiceOrderCreate
from app.schemas.booster_tag import BoosterTagBrief
from app.schemas.order import DesignatedBoosterBrief, OrderCreate, OrderUpdate
from app.services.ai_service import LLMService
from app.services import platform_income_service
from app.services.blacklist_service import ACCEPT_BLOCKED_DETAIL, is_user_blacklisted
from app.services.publish_permission_service import (
    can_publish_effective,
    publish_forbidden_detail,
)
from app.services.site_setting_service import (
    get_hall_sort_mode,
    get_or_create_site_setting,
    get_order_title_replacements,
)
from app.services.wallet_service import calculate_order_income, get_wallet_service

logger = logging.getLogger(__name__)

_ZERO = Decimal("0.00")

# 指定派单：接单被拒文案（与订单详情/大厅拦截共用同一文案）。
ACCEPT_DESIGNATED_OTHER_DETAIL = "该订单已指定给其他用户，无法接单"

# 打手未绑定启用标签时的接单拒绝结构；前端按 code 识别并引导绑定。
BOOSTER_TAG_REQUIRED_DETAIL = {
    "code": "booster_tag_required",
    "message": "请先绑定打手标签后再接单",
}


async def attach_designated_booster_briefs(
    db: AsyncSession,
    responses: list[Any],
) -> list[Any]:
    """按页批量回填指定接单人的展示信息（一次 SELECT，零 N+1）。

    只取 id/username/avatar_url；绝不加载 email。调用方可用同一 helper 处理
    单个响应（传 ``[response]``）。未指定或目标用户已被删除时 brief 保持 None。
    """
    if not responses:
        return responses
    designated_ids = {
        int(response.designated_booster_id)
        for response in responses
        if getattr(response, "designated_booster_id", None) is not None
    }
    if not designated_ids:
        return responses
    result = await db.execute(
        select(User.id, User.username, User.avatar_url).where(
            User.id.in_(designated_ids)
        )
    )
    briefs = {
        int(user_id): DesignatedBoosterBrief(
            id=int(user_id),
            username=username,
            avatar_url=avatar_url,
        )
        for user_id, username, avatar_url in result.all()
    }
    for response in responses:
        designated_id = getattr(response, "designated_booster_id", None)
        if designated_id is None:
            continue
        response.designated_booster = briefs.get(int(designated_id))
    return responses


def _booster_tag_brief_from_snapshot(
    tag_id: int | None,
    tag_name: str | None,
    tag_color: str | None,
    tag_group_name: str | None,
) -> BoosterTagBrief | None:
    """Build a display brief from a claim's frozen tag snapshot.

    Legacy claims (and the compatibility path where no tag existed at accept
    time) have no snapshot; callers then fall back to the live user binding.
    Name and id are written together by accept_order, so requiring both keeps
    a half-populated row from producing a malformed brief.
    """
    if tag_id is None or not tag_name:
        return None
    return BoosterTagBrief(
        id=int(tag_id),
        name=tag_name,
        color=tag_color or DEFAULT_BOOSTER_TAG_COLOR,
        group_name=tag_group_name,
    )


def _claim_tag_snapshot_fields(tag: BoosterTag | None) -> dict[str, Any]:
    """Map the tag bound at claim-creation time to OrderClaim snapshot kwargs.

    Every claim-writing path (accept / service-card order / admin dispatch)
    uses this so the four columns are always written together. ``tag=None``
    yields no fields, leaving the nullable snapshot columns empty.
    """
    if tag is None:
        return {}
    return {
        "booster_tag_id": tag.id,
        "booster_tag_name": tag.name,
        "booster_tag_color": tag.color,
        "booster_tag_group_name": tag.group_name,
    }


async def attach_booster_tag_briefs(
    db: AsyncSession,
    responses: list[Any],
) -> list[Any]:
    """按页批量回填接单打手标签（快照优先，零 N+1）。

    订单/名额的标签一律以 ``order_claims`` 里的接单时快照为准：之后打手
    改绑、清空标签，或管理员停用/删除标签，都不影响旧订单/旧名额的展示。
    功能上线前的老 claim 没有快照，此时回退到 users→booster_tags 的实时
    active 绑定（保持历史数据可展示）。

    覆盖 ``response.booster_tag``（订单当前接单人）与
    ``response.my_claim.booster_tag``（当前查看者自己的名额）；后者若
    ``_serialize_claim`` 已用快照填好则不覆盖。调用方可用同一 helper 处理
    单个响应（传 ``[response]``）。
    """
    if not responses:
        return responses

    # 快照按 claim 行存储，因此按 (order_id, booster_id) 取值：批量结果里
    # 同一打手可能出现在不同订单，同一个多名额订单也可能有多个打手。
    order_ids: set[int] = set()
    booster_ids: set[int] = set()
    for response in responses:
        order_id = getattr(response, "id", None)
        booster_id = getattr(response, "booster_id", None)
        if order_id is not None and booster_id is not None:
            order_ids.add(int(order_id))
            booster_ids.add(int(booster_id))
        my_claim = getattr(response, "my_claim", None)
        my_claim_order_id = getattr(my_claim, "order_id", None)
        my_claim_booster_id = getattr(my_claim, "booster_id", None)
        if my_claim_order_id is not None and my_claim_booster_id is not None:
            order_ids.add(int(my_claim_order_id))
            booster_ids.add(int(my_claim_booster_id))
    if not order_ids or not booster_ids:
        return responses

    snapshot_result = await db.execute(
        select(
            OrderClaim.order_id,
            OrderClaim.booster_id,
            OrderClaim.booster_tag_id,
            OrderClaim.booster_tag_name,
            OrderClaim.booster_tag_color,
            OrderClaim.booster_tag_group_name,
        ).where(
            OrderClaim.order_id.in_(order_ids),
            OrderClaim.booster_id.in_(booster_ids),
        )
    )
    snapshots: dict[tuple[int, int], BoosterTagBrief] = {}
    for (
        order_id,
        booster_id,
        tag_id,
        tag_name,
        tag_color,
        tag_group_name,
    ) in snapshot_result.all():
        brief = _booster_tag_brief_from_snapshot(
            tag_id, tag_name, tag_color, tag_group_name
        )
        if brief is not None:
            snapshots[(int(order_id), int(booster_id))] = brief

    # 未命中快照的旧 claim 才走实时绑定查询（只查必要的打手 ID）。
    fallback_booster_ids: set[int] = set()
    for response in responses:
        order_id = getattr(response, "id", None)
        booster_id = getattr(response, "booster_id", None)
        if (
            order_id is not None
            and booster_id is not None
            and (int(order_id), int(booster_id)) not in snapshots
        ):
            fallback_booster_ids.add(int(booster_id))
        my_claim = getattr(response, "my_claim", None)
        my_claim_order_id = getattr(my_claim, "order_id", None)
        my_claim_booster_id = getattr(my_claim, "booster_id", None)
        if (
            my_claim is not None
            and getattr(my_claim, "booster_tag", None) is None
            and my_claim_order_id is not None
            and my_claim_booster_id is not None
            and (int(my_claim_order_id), int(my_claim_booster_id)) not in snapshots
        ):
            fallback_booster_ids.add(int(my_claim_booster_id))

    live_briefs: dict[int, BoosterTagBrief] = {}
    if fallback_booster_ids:
        result = await db.execute(
            select(
                User.id,
                BoosterTag.id,
                BoosterTag.name,
                BoosterTag.color,
                BoosterTag.group_name,
            )
            .join(BoosterTag, User.booster_tag_id == BoosterTag.id)
            .where(
                User.id.in_(fallback_booster_ids),
                BoosterTag.is_active.is_(True),
            )
        )
        live_briefs = {
            int(user_id): BoosterTagBrief(
                id=int(tag_id),
                name=tag_name,
                color=tag_color,
                group_name=tag_group_name,
            )
            for user_id, tag_id, tag_name, tag_color, tag_group_name in result.all()
        }

    for response in responses:
        order_id = getattr(response, "id", None)
        booster_id = getattr(response, "booster_id", None)
        if order_id is not None and booster_id is not None:
            key = (int(order_id), int(booster_id))
            response.booster_tag = snapshots.get(key) or live_briefs.get(
                int(booster_id)
            )
        else:
            response.booster_tag = None
        my_claim = getattr(response, "my_claim", None)
        if my_claim is None:
            continue
        # _serialize_claim 已优先填了快照，不能再用实时标签覆盖。
        if getattr(my_claim, "booster_tag", None) is not None:
            continue
        my_claim_order_id = getattr(my_claim, "order_id", None)
        my_claim_booster_id = getattr(my_claim, "booster_id", None)
        if my_claim_order_id is None or my_claim_booster_id is None:
            my_claim.booster_tag = None
            continue
        my_claim.booster_tag = snapshots.get(
            (int(my_claim_order_id), int(my_claim_booster_id))
        ) or live_briefs.get(int(my_claim_booster_id))
    return responses


def _to_decimal(value: Decimal | int | str | None) -> Decimal:
    """Coerce amounts to Decimal (never float); None -> 0."""
    if value is None:
        return _ZERO
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _ensure_utc(value: datetime | None) -> datetime | None:
    """MySQL DATETIME 不带时区：按 list_orders 既有约定补成 UTC 后再比较/下发。"""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def build_hall_visibility_scope(user: User):
    """构建大厅/订单列表共用的可见范围条件；管理员返回 None 表示不加过滤。

    摘要端点必须与 list_orders 用完全相同的过滤条件：客户端「摘要无变化就
    不拉全量列表」的前提是二者同源，口径不一致会出现摘要未变但列表实际
    已变（漏刷新）或反之的假阴性。

    注意：公开大厅（``GET /orders/`` 不带 mine_published）用的是
    ``build_public_hall_scope``（只含可抢订单）。本函数保留「可抢 + 自己
    发布/已接/已报名」的历史语义，供仍需要该口径的调用方使用。
    """
    if user.role == UserRole.ADMIN:
        return None
    now = datetime.now(timezone.utc)
    claimable = (
        Order.status.in_((OrderStatus.PENDING, OrderStatus.LOCKED))
        & (Order.claim_status == ClaimStatus.OPEN)
        & (Order.is_archived.is_(False))
        & (or_(Order.deadline.is_(None), Order.deadline > now))
        & (Order.claimed_count < Order.max_claims)
        # 指定派单只对指定人可抢：未指定（NULL）保持原大厅语义。
        & (
            Order.designated_booster_id.is_(None)
            | (Order.designated_booster_id == user.id)
        )
    )
    my_claim_exists = exists(
        select(OrderClaim.id).where(
            OrderClaim.order_id == Order.id,
            OrderClaim.booster_id == user.id,
        )
    )
    return (
        claimable
        | (Order.user_id == user.id)
        | (Order.booster_id == user.id)
        | my_claim_exists
    )


def build_public_hall_scope(user: User):
    """Public hall list/digest scope: ONLY orders the viewer can actually claim.

    The hall is a "grab orders" view; the frontend drops everything that is not
    claimable. Including the viewer's own/claimed history here used to be
    harmless while the hall was sorted newest-first, but with OLDEST sorting a
    publisher with thousands of archived orders filled page 1 entirely with
    old COMPLETED rows, so the filtered hall rendered empty (production
    incident 2026-11-22). Keep the hall scope claimable-only; personal history
    lives in 「我的订单」 and the admin dispatch list.

    与 ``build_hall_visibility_scope`` 不同，本函数**不对管理员特判**：管理员
    浏览公开大厅时同样只看可抢订单（否则管理员的大厅也会被历史单填满）。
    管理员的全量订单视图由后台派单管理（``GET /admin/orders``）提供。

    发单人黑名单：查看者被订单发布人拉黑时，该发单人的订单不进大厅列表/摘要
    （详情仍可打开并标记 accept_blocked，接单接口仍拒绝）。拉黑对管理员同样
    生效；后台派单管理不受影响。
    """
    now = datetime.now(timezone.utc)
    return (
        Order.status.in_((OrderStatus.PENDING, OrderStatus.LOCKED))
        & (Order.claim_status == ClaimStatus.OPEN)
        & (Order.is_archived.is_(False))
        & (or_(Order.deadline.is_(None), Order.deadline > now))
        & (Order.claimed_count < Order.max_claims)
        # 指定派单只对指定人可抢：未指定（NULL）保持原大厅语义。
        & (
            Order.designated_booster_id.is_(None)
            | (Order.designated_booster_id == user.id)
        )
        # 被发单人拉黑的用户不在大厅看到该发单人的订单。
        & ~exists(
            select(PublisherBlacklist.id).where(
                PublisherBlacklist.publisher_id == Order.user_id,
                PublisherBlacklist.blocked_user_id == user.id,
            )
        )
    )


class OrderService:
    """
    Service class for order-related business logic.
    Handles CRUD operations and business rules for orders.
    """

    def __init__(self, db: AsyncSession) -> None:
        """
        Initialize order service with database session.

        Args:
            db: Async database session.
        """
        self._db = db

    async def analyze_requirement(
        self,
        text: str,
        llm_service: LLMService,
    ) -> dict[str, Any]:
        """
        Analyze user requirement and build ai_tags-compatible result.
        """
        result = await llm_service.analyze_requirement(text)
        if result.get("is_risky", False):
            return result

        game = await self._resolve_game(
            game_name=result.get("game_name"),
            text=text,
        )
        service_type = self._infer_service_type(
            description=text,
            game=game,
            extracted_service_type=result.get("service_type"),
        )
        server = self._normalize_server_for_game(
            server=result.get("server"),
            game=game,
        )
        ai_tags = self._build_ai_tags(
            existing=result.get("ai_tags"),
            game=game,
            server=server,
            service_type=service_type,
            current_rank=result.get("current_rank"),
            target_rank=result.get("target_rank"),
            role=result.get("role"),
            requirements=self._normalize_requirements(result.get("requirements")),
        )

        return {
            "game_id": game.id if game is not None else None,
            "game_name": game.name if game is not None else result.get("game_name"),
            "current_rank": result.get("current_rank"),
            "target_rank": result.get("target_rank"),
            "price": result.get("price"),
            "role": result.get("role"),
            "server": server,
            "service_type": service_type,
            "ai_tags": ai_tags,
            "is_risky": result.get("is_risky", False),
        }

    async def _infer_designated_from_title(
        self, title: str | None, publisher: User
    ) -> int | None:
        """旧客户端兜底：标题写成「指定<打手昵称>」却没带 designated_booster_id。

        背景（2026-11-24）：续单自 2026-10-04（``311596e``）起就会把标题改成
        「指定<原打手昵称>」，但指定派单字段要到 2026-11-17（``ddfa754``）才有。
        跑着旧 chunk 的客户端（微信 XWEB 长驻页面）继续发单时，标题说「指定某某」，
        实际却是公开单，全站打手都能看见并接单。生产实测 11-14~11-16 的「指定X」
        标题单 100% 漏指定（144/144、157/157、133/133）。

        判据刻意收得很紧，避免误伤正常标题（如「指定派单测试订单」）：
        - 只认「指定」二字开头的标题，且「指定」后面的部分**完整等于**某个用户名；
        - ``users.username`` 唯一，所以不存在歧义；
        - 名字对上了但对方不能接（自己/管理员/停用/停接/被拉黑）时**直接 400**，
          绝不静默退回公开单——那样等于让「指定单」变成全站可见，正是要修的 bug。
        """
        if not title:
            return None
        stripped = title.strip()
        if not stripped.startswith("指定"):
            return None
        candidate_name = stripped[len("指定"):].strip()
        if not candidate_name:
            return None
        result = await self._db.execute(
            select(User).where(User.username == candidate_name)
        )
        candidate = result.scalar_one_or_none()
        if candidate is None:
            # 标题里的名字不对应任何账号：保持公开单行为（可能是手写标题）。
            return None
        if candidate.id == publisher.id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="订单标题指定了自己，请改用「指定接单」选择其他打手",
            )
        if candidate.role == UserRole.ADMIN:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="订单标题不能指定管理员，请选择普通打手",
            )
        if not candidate.is_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="标题指定的用户已被停用",
            )
        if not candidate.can_accept:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="标题指定的用户当前不可接单",
            )
        if await is_user_blacklisted(self._db, publisher.id, candidate.id):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="标题指定的用户在你的黑名单中",
            )
        logger.info(
            "inferred designated booster from title: title=%r publisher=%s target=%s",
            stripped,
            publisher.id,
            candidate.id,
        )
        return int(candidate.id)

    async def create_order(
        self,
        order_data: OrderCreate,
        user: User,
    ) -> Order:
        """
        Create a new order for a user.

        Args:
            order_data: Validated order creation data.
            user: User creating the order.

        Returns:
            Created Order instance.

        Raises:
            HTTPException: If the user cannot escrow the order amount.

        Notes:
            - 任何活跃用户均可发单。ADMIN（平台单）不冻结资金；
            - 非管理员发布时托管 price × max_claims：发布人可用余额
              减少、冻结余额增加（ESCROW_HOLD），余额不足返回 400。
            - 发单权限按全站开关计算：publish_banned=true 的非管理员一律 403；
              全站 required=true 时还需 can_publish=true（已开通），false 时
              未封禁的非管理员都可发单；ADMIN 不受这些限制。
            - 服务费费率（百分比）仅 ADMIN 可设置，非管理员传入也被忽略
              （按平台默认费率结算，打手入账 = price × (1 - 有效费率)）。
        """
        # 站点设置只读一次：既用于发单权限总开关，也用于后面的标题替换规则。
        setting = await get_or_create_site_setting(self._db)
        required = bool(setting.publish_permission_required)
        if user.role != UserRole.ADMIN and not can_publish_effective(
            user, required=required
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=publish_forbidden_detail(user, required=required),
            )
        game = await self._resolve_game(
            game_id=order_data.game_id,
            game_name=order_data.game_name,
        )
        current_rank = (
            order_data.current_rank
            or self._extract_ai_detail_value(order_data.ai_tags, "current_rank")
            or "未指定"
        )
        target_rank = (
            order_data.target_rank
            or self._extract_ai_detail_value(order_data.ai_tags, "target_rank")
            or "未指定"
        )
        game_name = order_data.game_name or (game.name if game is not None else None)
        if not game_name:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="游戏名称不能为空",
            )

        service_type = order_data.service_type or self._extract_ai_root_value(order_data.ai_tags, "service_type")
        server = order_data.server or self._extract_ai_root_value(order_data.ai_tags, "server")
        if game is not None and service_type:
            self._validate_service_type(game, service_type)

        ai_tags = self._build_ai_tags(
            existing=order_data.ai_tags,
            game=game,
            server=server,
            service_type=service_type,
            current_rank=current_rank,
            target_rank=target_rank,
            role=order_data.role,
            requirements=self._extract_ai_detail_requirements(order_data.ai_tags),
        )

        # 指定派单：扣托管（或落单）前先确认目标用户当前真的能接这一单。
        # 任何一条不满足都直接 400，不产生订单与资金流水残留。
        designated_booster_id = order_data.designated_booster_id
        inferred_designation = False
        if designated_booster_id is None:
            designated_booster_id = await self._infer_designated_from_title(
                order_data.title, user
            )
            # 标题推断出来的指定单一律按单人名额处理：旧客户端可能把
            # max_claims 填成多人，而 orders 表有 CHECK 约束保证指定单只有 1 人。
            inferred_designation = designated_booster_id is not None
        if designated_booster_id is not None:
            designated_result = await self._db.execute(
                select(User).where(User.id == designated_booster_id)
            )
            designated_booster = designated_result.scalar_one_or_none()
            if designated_booster is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="指定用户不存在",
                )
            if designated_booster.id == user.id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="不能指定自己",
                )
            if designated_booster.role == UserRole.ADMIN:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="不能指定管理员",
                )
            if not designated_booster.is_active:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="该用户已被停用",
                )
            if not designated_booster.can_accept:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="该用户当前不可接单",
                )
            if await is_user_blacklisted(
                self._db, user.id, designated_booster.id
            ):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="该用户在你的黑名单中",
                )

        # 指定派单固定 1 个名额：显式指定时 schema 已校验，标题推断出来的这
        # 条路径没有经过 schema，这里补一道，避免撞 CHECK 约束直接 500。
        max_claims = 1 if inferred_designation else order_data.max_claims

        # 非管理员发单需托管 price × max_claims；先校验余额再落单，
        # 不足直接 400（不产生订单残留）。
        escrow_required: Decimal | None = None
        publisher_wallet = None
        if user.role != UserRole.ADMIN:
            escrow_required = _to_decimal(order_data.price) * int(max_claims)
            wallet_service = get_wallet_service(self._db)
            publisher_wallet = await wallet_service.get_or_create_wallet(user.id)
            if _to_decimal(publisher_wallet.available_balance) < escrow_required:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"余额不足以托管该订单（需 ¥{escrow_required}）",
                )

        title_rules = normalize_rules(setting.order_title_replacements)
        order = Order(
            user_id=user.id,
            game_id=game.id if game is not None else order_data.game_id,
            game_name=game.name if game is not None else game_name,
            current_rank=current_rank,
            target_rank=target_rank,
            price=order_data.price,
            price_min=order_data.price_min or order_data.price,
            price_max=order_data.price_max or order_data.price,
            title=apply_title_replacements(order_data.title, title_rules),
            intro=(
                (order_data.intro or order_data.description or "").strip() or None
            ),
            description=(
                (order_data.description or order_data.intro or "").strip() or None
            ),
            max_claims=max_claims,
            designated_booster_id=designated_booster_id,
            claim_status=ClaimStatus.OPEN,
            deadline=order_data.deadline,
            attachments=order_data.attachments,
            # 需求描述自 2026-10-19 起可选：空串归一为 NULL，
            # 避免列表卡片拿到 "" 却又不回退到 AI 摘要/标题
            description_raw=(
                (order_data.description_raw or "").strip() or None
            ),
            description_ai=order_data.description_ai,
            ai_tags=ai_tags,
            game_account=order_data.game_account,
            game_password=encrypt_text(order_data.game_password),
            service_type=service_type,
            server=server,
            priority=order_data.priority,
            notes=order_data.notes,
            boss_contact=order_data.boss_contact,
            compensation_amount=await self._resolve_compensation(order_data.compensation_amount),
            payout_delay_days=order_data.payout_delay_days,
            payout_delay_hours=order_data.payout_delay_hours,
            require_delivery_image=bool(order_data.require_delivery_image),
            # 新订单在服务端按后台逐单服务费开关解析费率并烙盘；
            # 总开关关闭时一律按全局费率（任何发布者身份都一样）。
            service_fee_rate=await self._resolve_order_service_fee(
                order_data.service_fee_enabled, order_data.service_fee_rate
            ),
            status=OrderStatus.PENDING,
        )

        self._db.add(order)
        await self._db.flush()

        # 托管冻结（非管理员发布人）；hold_escrow 内部带行锁二次校验
        if escrow_required is not None:
            await wallet_service.hold_escrow(
                publisher_wallet, amount=escrow_required, order_id=order.id
            )

        await self._db.refresh(order)

        logger.info(f"Created order {order.id} for user {user.id}")

        return order

    async def create_service_order(
        self,
        service: BoosterService,
        payload: BoosterServiceOrderCreate,
        current_user: User,
    ) -> Order:
        """
        Create a locked order directly from a service card.
        """
        if current_user.role != UserRole.ADMIN:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="只有管理员可以发布订单，普通用户和打手不能发单",
            )

        if current_user.id == service.booster_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="不能下单自己的服务",
            )

        if not service.is_available:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="该服务已下架",
            )

        # Lock booster row and check quota to prevent concurrent overselling.
        # Quota caps only apply to reviewed BOOSTER accounts, matching the
        # accept_order/assign_order rule: any registered USER may be assigned.
        booster_result = await self._db.execute(
            select(User).where(User.id == service.booster_id).with_for_update()
        )
        booster = booster_result.scalar_one_or_none()
        if booster is None or not booster.is_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="该服务的代练已不可用",
            )

        active_count = await self._active_claim_count(booster.id)
        limit = await self._global_quota_limit()
        if limit <= active_count:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"当前同时接单数已达上限（{active_count}/{limit}），请先完成现有订单",
            )

        current_rank = (
            payload.current_rank
            or self._extract_ai_detail_value(payload.ai_tags, "current_rank")
            or "未指定"
        )
        target_rank = (
            payload.target_rank
            or self._extract_ai_detail_value(payload.ai_tags, "target_rank")
            or "未指定"
        )
        server = payload.server or self._extract_ai_root_value(payload.ai_tags, "server")
        ai_tags = self._build_ai_tags(
            existing=payload.ai_tags,
            game=service.game,
            server=server,
            service_type=service.service_type,
            current_rank=current_rank,
            target_rank=target_rank,
            role=self._extract_ai_detail_value(payload.ai_tags, "role"),
            requirements=self._extract_ai_detail_requirements(payload.ai_tags),
        )

        price = payload.price
        if price is None:
            estimated_hours = payload.estimated_hours or Decimal("1")
            price = (service.price_per_hour * estimated_hours).quantize(Decimal("0.01"))

        title_rules = await get_order_title_replacements(self._db)
        generated_title = (
            f"{service.game.name} {service.service_type}单".strip()
            if service.service_type
            else f"{service.game.name} 服务单"
        )
        order = Order(
            user_id=current_user.id,
            booster_id=service.booster_id,
            game_id=service.game_id,
            service_id=service.id,
            game_name=service.game.name,
            current_rank=current_rank,
            target_rank=target_rank,
            price=price,
            status=OrderStatus.LOCKED,
            # 服务卡订单没有标题输入框，按「游戏 + 服务类型」自动生成：
            # 标题自 2026-10-19 起必填，不生成会留下永远没有标题的订单。
            title=apply_title_replacements(generated_title, title_rules),
            description_raw=payload.description_raw,
            description_ai=payload.description_ai,
            ai_tags=ai_tags,
            game_account=payload.game_account,
            game_password=encrypt_text(payload.game_password),
            service_type=service.service_type,
            server=server,
            priority=0,
            notes=payload.notes,
            # 服务卡订单同样按后台全局服务费费率烙盘（2026-10-11：此前漏了
            # 费率解析，服务卡订单从不收服务费）。服务卡没有逐单字段，
            # 总开关开/关都一律沿用全局费率。
            service_fee_rate=await self._resolve_order_service_fee(None, None),
            max_claims=1,
            claimed_count=1,
            locked_at=datetime.now(timezone.utc),
        )

        self._db.add(order)
        await self._db.flush()

        # Claim-level delivery requires every assigned booster to own a
        # claim row; service-card orders are single-claim by construction.
        # 服务卡购买不阻断无标签打手：绑了启用标签就固化快照，否则四列为空。
        booster_tag = await self._active_booster_tag_for(service.booster_id)
        self._db.add(
            OrderClaim(
                order_id=order.id,
                booster_id=service.booster_id,
                status=ClaimLifecycleStatus.CLAIMED,
                **_claim_tag_snapshot_fields(booster_tag),
            )
        )
        await self._db.refresh(order)

        logger.info(
            "Created locked service order %s from service %s for user %s",
            order.id,
            service.id,
            current_user.id,
        )

        return order

    async def get_order_by_id(
        self,
        order_id: int,
        user: User | None = None,
    ) -> Order:
        """
        Get order by ID with access control.

        Args:
            order_id: Order ID to fetch.
            user: Optional user for access control.

        Returns:
            Order instance.

        Raises:
            HTTPException: If order not found or access denied.
        """
        result = await self._db.execute(
            select(Order)
            .options(
                selectinload(Order.user),
                selectinload(Order.booster),
            )
            .where(Order.id == order_id)
        )
        order = result.scalar_one_or_none()

        if order is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="订单不存在",
            )

        # Access control
        if user is not None and user.role != UserRole.ADMIN:
            my_claim_exists = (
                await self._db.execute(
                    select(OrderClaim.id)
                    .where(
                        OrderClaim.order_id == order.id,
                        OrderClaim.booster_id == user.id,
                    )
                    .limit(1)
                )
            ).scalar() is not None
            hall_visible = (
                order.status in (OrderStatus.PENDING, OrderStatus.LOCKED)
                and order.claim_status == ClaimStatus.OPEN
                and not order.is_archived
                # 指定单只对指定人开放大厅可见性；发布人/管理员/已有 claim
                # 仍走各自原有的可见路径。
                and (
                    order.designated_booster_id is None
                    or order.designated_booster_id == user.id
                )
            )
            can_view = (
                order.user_id == user.id
                or (order.booster_id is not None and order.booster_id == user.id)
                or hall_visible
                or my_claim_exists
            )
            if not can_view:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="无权访问此订单",
                )

        return order

    async def list_orders(
        self,
        user: User | None = None,
        game_name: str | None = None,
        status_filter: OrderStatus | None = None,
        page: int = 1,
        page_size: int = 20,
        mine_published: bool = False,
        boss_contact: str | None = None,
        q: str | None = None,
        cancel_pending_only: bool = False,
        after_sale_only: bool = False,
        apply_hall_sort: bool = False,
        public_hall: bool = False,
    ) -> tuple[list[Order], int, datetime | None, datetime | None]:
        """
        List orders with filtering and pagination.

        Args:
            user: Optional user for filtering (customers see own, boosters see available).
            mine_published: When true, return only orders published by ``user``;
                this scope takes precedence over the hall/assigned-order scope.
            public_hall: When true, return only orders the viewer can actually
                claim (``build_public_hall_scope``), for every role including
                admins. Takes precedence over the legacy role-based scope but
                yields to ``mine_published``. Used by the public hall list, whose
                client-side filter drops anything non-claimable.
            game_name: Optional game name filter.
            status_filter: Optional status filter.
            boss_contact: Optional boss-contact fuzzy filter (ilike); typically
                combined with mine_published=true so publishers can find their
                own orders by the boss ID they filled in.
            cancel_pending_only: When true, return only orders with a pending
                cancellation negotiation (「申请取消中」筛选).
            after_sale_only: When true, return only orders with a pending
                after-sale request (「售后中」筛选)；与订单状态正交。
            apply_hall_sort: When true, the public-hall ordering setting
                (site_settings.hall_sort_mode) decides the time direction.
                Callers must pass True only for the public hall scope; 「我的派单」
                and the admin dispatch list keep the fixed newest-first order.
            page: Page number (1-indexed).
            page_size: Items per page.

        Returns:
            Tuple of (orders list, total count, 大厅最近更新时间, 大厅最近截止时间)。
            后两个为同一聚合查询顺带取回的大厅摘要基线（无可见订单时为 None）。
        """
        query = select(Order).options(
            joinedload(Order.user),
            joinedload(Order.booster),
        )
        # 一次聚合同时取总数与大厅摘要（最近 updated_at / 最早 deadline），
        # 不额外增加查询往返；列表响应带上摘要基线，客户端全量刷新后无需再单独拉摘要。
        count_query = select(
            func.count(Order.id),
            func.max(Order.updated_at),
            func.min(Order.deadline),
        )
        # 同一聚合行顺带取回「本请求查看者上下文」标量：钱包三字段 + 保证金总开关
        # + 命中档位等待秒数。这些值原先分别由 claims_view（钱包）与 accept window
        # （钱包/开关/档位）多次串行往返取，现在合并进本聚合一次带回，整条列表链路
        # 不再重复查同一张钱包/档位表。管理员视图不需要该上下文，故跳过。
        viewer_needs_ctx = user is not None and user.role != UserRole.ADMIN
        if viewer_needs_ctx:
            wallet_id_sq = (
                select(Wallet.id).where(Wallet.user_id == user.id).scalar_subquery()
            )
            wallet_available_sq = (
                select(func.coalesce(Wallet.available_balance, 0))
                .where(Wallet.user_id == user.id)
                .scalar_subquery()
            )
            wallet_deposit_sq = (
                select(func.coalesce(Wallet.deposit_balance, 0))
                .where(Wallet.user_id == user.id)
                .scalar_subquery()
            )
            setting_enabled_sq = (
                select(DepositSetting.enabled)
                .where(DepositSetting.id == 1)
                .scalar_subquery()
            )
            # 档位解析与 deposit_service.resolve_tier 同口径：门槛 ≤ 余额的最高一档；
            # 都不满足时回退最低一档（enabled_only）。
            tier_wait_sq = func.coalesce(
                select(DepositTier.wait_seconds)
                .where(
                    DepositTier.enabled.is_(True),
                    DepositTier.threshold <= wallet_deposit_sq,
                )
                .order_by(DepositTier.threshold.desc())
                .limit(1)
                .scalar_subquery(),
                select(DepositTier.wait_seconds)
                .where(DepositTier.enabled.is_(True))
                .order_by(DepositTier.threshold.asc())
                .limit(1)
                .scalar_subquery(),
            )
            count_query = count_query.add_columns(
                wallet_id_sq.label("ctx_wallet_id"),
                wallet_available_sq.label("ctx_wallet_available"),
                wallet_deposit_sq.label("ctx_wallet_deposit"),
                setting_enabled_sq.label("ctx_deposit_enabled"),
                tier_wait_sq.label("ctx_tier_wait"),
            )
        # 挂起取消协商标记本就在本页订单范围内，直接作为相关子查询并入分页 SELECT，
        # 省掉后续 pending_cancel_order_ids 的一次独立往返（结果在请求内缓存复用）。
        pending_cancel_exists = exists(
            select(OrderCancelRequest.id).where(
                OrderCancelRequest.order_id == Order.id,
                OrderCancelRequest.status == OrderCancelRequestStatus.PENDING,
            )
        )
        query = query.add_columns(pending_cancel_exists.label("cancel_pending"))
        # 售后中标记同样折进分页 SELECT：售后期间打手禁止提现，前端据此把
        # 「售后」按钮切为禁用态（与取消中标记同一手法，零额外往返）。
        after_sale_exists = exists(
            select(OrderAfterSale.id).where(
                OrderAfterSale.order_id == Order.id,
                OrderAfterSale.status == AfterSaleStatus.PENDING,
            )
        )
        query = query.add_columns(after_sale_exists.label("after_sale_pending"))

        # Apply user-based filtering
        if mine_published and user is not None:
            publisher_scope = Order.user_id == user.id
            query = query.where(publisher_scope)
            count_query = count_query.where(publisher_scope)
        elif public_hall and user is not None:
            # 公开大厅：只含可抢订单，所有角色（含管理员）一律如此。前端大厅
            # 会丢弃所有不可抢的条目，历史上把查看者自己的 COMPLETED 单混进来
            # 在 OLDEST 排序下会把第一页彻底填满（2026-11-22 线上事故）。
            hall_scope = build_public_hall_scope(user)
            query = query.where(hall_scope)
            count_query = count_query.where(hall_scope)
        elif user is not None:
            if user.role != UserRole.ADMIN:
                # Every non-admin account can act as a booster. The hall keeps
                # listing an order while it still has free claim slots
                # (PENDING or multi-claim LOCKED), and boosters always see the
                # orders they have claimed so LOCKED entries do not vanish
                # from "my orders".
                booster_scope = build_hall_visibility_scope(user)
                query = query.where(booster_scope)
                count_query = count_query.where(booster_scope)
            # Admins see all orders (no filter)

        # Apply game name filter
        if game_name:
            pattern = f"%{escape_like(game_name)}%"
            query = query.where(Order.game_name.ilike(pattern))
            count_query = count_query.where(Order.game_name.ilike(pattern))

        # Apply status filter
        if cancel_pending_only:
            # 「申请取消中」：有待处理取消协商的订单（与订单状态正交，
            # 挂起期间订单本身仍处于 LOCKED/DELIVERED）。
            pending_cancel_exists = exists(
                select(OrderCancelRequest.id).where(
                    OrderCancelRequest.order_id == Order.id,
                    OrderCancelRequest.status == OrderCancelRequestStatus.PENDING,
                )
            )
            query = query.where(pending_cancel_exists)
            count_query = count_query.where(pending_cancel_exists)
        elif after_sale_only:
            # 「售后中」：存在进行中（PENDING）售后申请的订单（与订单状态正交，
            # 售后期间订单本身仍处于 COMPLETED）。复用上面已构造的 after_sale_exists。
            query = query.where(after_sale_exists)
            count_query = count_query.where(after_sale_exists)
        elif status_filter:
            if mine_published and user is not None and status_filter == OrderStatus.DELIVERED:
                # 派单（我的发布）语义的「待确认」：名额制交付只把 claim 推到
                # DELIVERED（OrderStatus.DELIVERED 无人写入），所以命中条件是
                # 订单 LOCKED 且存在待审核交付的 claim；订单本身已是 DELIVERED
                # 的（管理员干预遗留）也命中。
                pending_review_claim_exists = exists(
                    select(OrderClaim.id).where(
                        OrderClaim.order_id == Order.id,
                        OrderClaim.status == ClaimLifecycleStatus.DELIVERED,
                    )
                )
                delivered_scope = or_(
                    and_(Order.status == OrderStatus.LOCKED, pending_review_claim_exists),
                    Order.status == OrderStatus.DELIVERED,
                )
                query = query.where(delivered_scope)
                count_query = count_query.where(delivered_scope)
            elif mine_published and user is not None and status_filter == OrderStatus.LOCKED:
                # 派单语义的「进行中」：LOCKED 且不存在任何待审核交付的 claim。
                pending_review_claim_exists = exists(
                    select(OrderClaim.id).where(
                        OrderClaim.order_id == Order.id,
                        OrderClaim.status == ClaimLifecycleStatus.DELIVERED,
                    )
                )
                locked_scope = and_(
                    Order.status == OrderStatus.LOCKED,
                    ~pending_review_claim_exists,
                )
                query = query.where(locked_scope)
                count_query = count_query.where(locked_scope)
            else:
                query = query.where(Order.status == status_filter)
                count_query = count_query.where(Order.status == status_filter)

        # Apply boss-contact fuzzy filter
        if boss_contact:
            pattern = f"%{escape_like(boss_contact)}%"
            query = query.where(Order.boss_contact.ilike(pattern))
            count_query = count_query.where(Order.boss_contact.ilike(pattern))

        # 综合搜索：空格分词后逐词 AND 匹配（订单号支持精确命中，含 "#36" 形式）。
        # 相关度排序：精确订单号 > 标题命中词数 > 其余字段（游戏/简介/需求内容），
        # 同分按发布时间倒序。每个词命中任一字段即视为命中该词。
        rank_clauses = None
        if q:
            tokens = q.strip().split()
            id_values = [int(t.lstrip("#")) for t in tokens if t.lstrip("#").isdigit()]
            id_values = list(dict.fromkeys(id_values))
            conditions = []
            title_score = None
            for token in tokens:
                tid = token.lstrip("#")
                pattern = f"%{escape_like(token)}%"
                cond = [
                    Order.title.ilike(pattern),
                    Order.intro.ilike(pattern),
                    Order.description.ilike(pattern),
                    Order.description_raw.ilike(pattern),
                    Order.description_ai.ilike(pattern),
                    Order.game_name.ilike(pattern),
                ]
                if tid.isdigit():
                    cond.append(Order.id == int(tid))
                conditions.append(or_(*cond))
                token_title = case((Order.title.ilike(pattern), 1), else_=0)
                title_score = token_title if title_score is None else title_score + token_title
            for c in conditions:
                query = query.where(c)
                count_query = count_query.where(c)
            rank_clauses = []
            if id_values:
                rank_clauses.append(case((Order.id.in_(id_values), 0), else_=1).asc())
            if title_score is not None:
                rank_clauses.append(title_score.desc())

        # Get total count and hall digest (one aggregate query)
        total_result = await self._db.execute(count_query)
        count_row = total_result.one()
        total = int(count_row[0] or 0)
        hall_max_updated_at = _ensure_utc(count_row[1])
        hall_earliest_deadline = _ensure_utc(count_row[2])
        if viewer_needs_ctx:
            # 本请求上下文缓存（挂在 session.info，同请求内其他方法复用）：
            # 钱包事实 + 保证金开关/档位等待秒数，避免重复往返。
            self._db.info["_gb_list_ctx"] = {
                "user_id": user.id,
                "wallet_id": (
                    int(count_row[3]) if count_row[3] is not None else None
                ),
                "available": _to_decimal(count_row[4]),
                "deposit": _to_decimal(count_row[5]),
                "deposit_enabled": bool(count_row[6]),
                "wait_seconds": int(count_row[7] or 0),
            }

        # Apply pagination and ordering (综合搜索时按相关度排序，否则按发布时间排序)
        offset = (page - 1) * page_size
        # 大厅公共列表可由管理员切换为 OLDEST（老单优先）；「我的派单」与后台
        # 派单管理走 apply_hall_sort=False，始终维持发布时间倒序。id 作为同秒
        # 时间戳的次级键，避免 MySQL 秒级精度下分页出现同一行跨页重复/漏页。
        if apply_hall_sort and await get_hall_sort_mode(self._db) == "OLDEST":
            time_clauses = (Order.created_at.asc(), Order.id.asc())
        else:
            time_clauses = (Order.created_at.desc(), Order.id.desc())
        if rank_clauses:
            query = query.order_by(*rank_clauses, *time_clauses)
        else:
            query = query.order_by(*time_clauses)
        query = query.offset(offset).limit(page_size)

        # Execute query
        result = await self._db.execute(query)
        rows = result.all()
        orders = [row[0] for row in rows]
        # 本页「申请取消中」订单集合缓存，供 pending_cancel_order_ids 复用
        # （键为本次请求的订单集合，集合不同则回退独立查询，保证不串请求）。
        self._db.info["_gb_pending_cancel"] = (
            frozenset(order.id for order in orders),
            {row[0].id for row in rows if row[1]},
        )
        self._db.info["_gb_pending_after_sale"] = (
            frozenset(order.id for order in orders),
            {row[0].id for row in rows if row[2]},
        )

        return orders, total, hall_max_updated_at, hall_earliest_deadline

    async def hall_digest(
        self, user: User
    ) -> tuple[int, datetime | None, datetime | None]:
        """大厅对账摘要：一条聚合查询取 (可抢订单数, 最近更新, 最近截止)。

        过滤条件复用 build_public_hall_scope，与 list_orders(public_hall=True)
        完全同口径（管理员同样只看可抢订单），保证客户端「摘要没变就不拉
        全量」的判断可靠。

        此前这里用的是 build_hall_visibility_scope（含自己的历史订单，
        管理员不加过滤），摘要计数远大于大厅实际能渲染的条目；2026-11-22
        起大厅只下发可抢订单，摘要必须同步收窄。
        """
        query = select(
            func.count(Order.id),
            func.max(Order.updated_at),
            func.min(Order.deadline),
        )
        query = query.where(build_public_hall_scope(user))
        row = (await self._db.execute(query)).one()
        return int(row[0] or 0), _ensure_utc(row[1]), _ensure_utc(row[2])

    async def hall_stats(self, user: User) -> dict[str, int]:
        """大厅顶部统计条的全量口径数字（老板 2026-10-19 反馈「数字不准」）。

        这里刻意**不复用列表页的数据**：大厅只显示可抢订单，列表一页 20 条，
        前端在当页数组上 filter 出来的数字必然与真实情况对不上（把待审核
        名额也算进「进行中」、翻页还会变）。

        **两把尺子，按身份分开算**——这是老板 2026-10-19 二次反馈的核心：

        - 管理员看的是**平台盘子**：全平台多少个待接单 / 在进行 / 待审核 /
          今日结算了多少。
        - 打手看的是**自己的活**：我手上还有几个没交、我交了几个在等确认、
          我今天结算了几单。绝不能把别人的名额算进「我的进行中」，
          更不能把别人结算的单算进「我的今日完成」——否则打手没干活也看到
          数字在涨（老板原话：「我一天啥也没干，今日完成也是有」）。

        早先的实现用 ``claim.order_id IN (可见订单)`` 统计名额，而可见订单
        里包含**所有可抢订单**，于是别人的名额被算进自己的数字；单打手的
        测试数据碰巧对得上，一多打手就串味。

        Returns:
            {"pending": 待接单, "active": 进行中, "pending_review": 待审核,
             "completed_today": 今日完成}

        性能约束（2026-10-20）：这是 ``GET /orders/hall-digest`` 的主体，而该
        接口是前端大厅的**轮询心跳**（默认 10s 一次，线上 4 万请求里占 23%，
        全站第一）。原先分 4 条查询：订单 count 1 条 + 名额 group by 1 条 +
        今日完成 1 条（后两条 EXPLAIN 都是 type=ALL 全表扫）。这里合并成
        **2 条**：订单一条，名额三条口径用一条条件聚合一次算完。跨表无法
        再合（orders 与 order_claims 是两张表，硬拼成 UNION/子查询反而更慢）。
        """
        now = datetime.now(timezone.utc)
        is_admin = user.role == UserRole.ADMIN

        # ── 第 1 条：待接单（还能抢的订单）────────────────────────────
        # PENDING 且仍有空位、未截止、未归档。这一项两边同义——都是「大厅里
        # 我现在能接多少单」，唯一区别是打手要按可见范围过滤（管理员本来就
        # 看得全）。
        pending_query = select(func.count(Order.id)).where(
            Order.status == OrderStatus.PENDING,
            Order.claim_status == ClaimStatus.OPEN,
            Order.is_archived.is_(False),
            or_(Order.deadline.is_(None), Order.deadline > now),
            Order.claimed_count < Order.max_claims,
        )
        if not is_admin:
            # 待接单必须与大厅列表同口径：只算当前用户真正能抢的单。
            # 被发单人拉黑、指定给别人的订单不能算进来，否则列表为空但
            # 顶部统计显示「待接单 1」（2026-12-02 本地验收发现）。
            pending_query = pending_query.where(build_public_hall_scope(user))
        pending_count = int((await self._db.execute(pending_query)).scalar() or 0)

        # ── 第 2 条：名额三条口径一次聚合 ──────────────────────────────
        # 名额维度：**一律以「我自己的名额」为准**（booster_id == 当前用户），
        # 管理员才是全平台。不做「可见订单内所有名额」——那会把别人的活
        # 算成自己的（老板原话：「我一天啥也没干，今日完成也是有」）。
        #
        # 今日完成按北京时间自然日的 [00:00, 次日00:00) 取结算时间；
        # 进行中/待审核仍以 settled_at IS NULL 的名额快照为准。
        day_start, day_end = product_day_bounds(datetime.now(timezone.utc))
        claim_query = select(
            func.coalesce(
                func.sum(
                    case(
                        (
                            and_(
                                OrderClaim.settled_at.is_(None),
                                OrderClaim.status == ClaimLifecycleStatus.CLAIMED,
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ),
            func.coalesce(
                func.sum(
                    case(
                        (
                            and_(
                                OrderClaim.settled_at.is_(None),
                                OrderClaim.status == ClaimLifecycleStatus.DELIVERED,
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ),
            func.coalesce(
                func.sum(
                    case(
                        (
                            and_(
                                OrderClaim.settled_at.is_not(None),
                                OrderClaim.settled_at >= day_start,
                                OrderClaim.settled_at < day_end,
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ),
        ).where(
            # 只扫「有意义的行」：未结算 ∪ 今日内结算的。已结算的历史行
            # （settled_at 为很早以前）与今日完成无关，用索引区间排除掉，
            # 避免全表扫。
            or_(
                OrderClaim.settled_at.is_(None),
                and_(
                    OrderClaim.settled_at >= day_start,
                    OrderClaim.settled_at < day_end,
                ),
            )
        )
        if not is_admin:
            claim_query = claim_query.where(OrderClaim.booster_id == user.id)
        active_count, review_count, completed_today = (
            await self._db.execute(claim_query)
        ).one()

        return {
            "pending": pending_count,
            "active": int(active_count or 0),
            "pending_review": int(review_count or 0),
            "completed_today": int(completed_today or 0),
        }

    async def accept_window_wait(self, viewer: User) -> tuple[bool, int]:
        """返回 (保证金模式是否开启, 查看者接单等待秒数)。

        优先复用 list_orders 聚合顺带取回的请求内上下文（省掉钱包/开关/档位
        三次往返）；缺上下文时（详情等其它路径）回退 deposit_service 原实现，
        行为与旧代码逐字段一致。
        """
        ctx = self._db.info.get("_gb_list_ctx")
        if ctx is not None and ctx.get("user_id") == viewer.id:
            return bool(ctx.get("deposit_enabled")), int(ctx.get("wait_seconds") or 0)
        # 延迟导入避免 service -> api 的循环依赖
        from app.services import deposit_service

        if not await deposit_service.is_deposit_enabled(self._db):
            return False, 0
        tier, _balance = await deposit_service.get_user_tier(self._db, viewer.id)
        return True, int(tier.wait_seconds or 0) if tier else 0

    async def _active_claim_count(self, booster_id: int) -> int:
        """Count quota-consuming claims for one booster.
        
        A claim consumes quota only when it is CLAIMED or DELIVERED AND not yet
        settled (settled_at IS NULL). Once settled_at is set, the claim no longer
        blocks new orders even if the lifecycle status update lags behind.
        """
        result = await self._db.execute(
            select(func.count(OrderClaim.id)).where(
                OrderClaim.booster_id == booster_id,
                OrderClaim.status.in_(
                    (ClaimLifecycleStatus.CLAIMED, ClaimLifecycleStatus.DELIVERED)
                ),
                OrderClaim.settled_at.is_(None),
            )
        )
        return int(result.scalar() or 0)

    async def _global_quota_limit(self) -> int:
        """读取全局接单配额（内部模式所有用户统一上限）。"""
        from app.services import deposit_service
        
        setting = await deposit_service.get_or_create_deposit_setting(self._db)
        return int(setting.global_booster_quota)

    async def _active_booster_tag_for(self, booster_id: int) -> BoosterTag | None:
        """Read a booster's currently active tag without enforcing it.

        Used by claim-creation paths that must not fail when the booster has
        no (or a deactivated) tag: service-card purchase and admin dispatch.
        Only a bound + active tag is returned; the caller then freezes it into
        the claim snapshot (``None`` writes empty snapshot columns).
        """
        result = await self._db.execute(
            select(BoosterTag)
            .join(User, User.booster_tag_id == BoosterTag.id)
            .where(
                User.id == booster_id,
                BoosterTag.is_active.is_(True),
            )
        )
        return result.scalar_one_or_none()

    async def _snapshot_claim_settlement(
        self,
        claim: OrderClaim,
        order: Order,
        delivered_at: datetime,
    ) -> None:
        """Capture the initial settlement timing when a post-033 claim is delivered.

        NULL is reserved for claims created before migration 033.  New claims
        use ``SETTLEMENT_MODE_ORDER_DELAY`` when the order itself carries the
        payout terms (or when deposit rules cannot provide a duration), so the
        scheduler can distinguish an explicit order-delay marker from legacy
        data.

        老板 2026-10-18 拍板（后台档位为基准、留空才兜底订单时效）：
        - 档位 ``settle_hours`` 有值 → 按档位时间结算（含 0 小时 = 交付即结算）；
        - 档位留空（NULL）→ 兜底按订单 ``payout_delay_*``；
        - 两边都没有 → ORDER_DELAY + due=None（永不自动结算，既有语义）。
        具体优先级只在 ``deposit_service.plan_settlement_terms`` 一处定义。
        """
        from app.services import deposit_service

        setting = await deposit_service.get_or_create_deposit_setting(self._db)
        tier = None
        if setting.enabled:
            tier, _balance = await deposit_service.get_user_tier(
                self._db, claim.booster_id
            )

        plan = deposit_service.plan_settlement_terms(tier, order, setting)

        if plan.mode == SETTLEMENT_MODE_ORDER_DELAY:
            # ORDER_DELAY 语义 = 到期时间由订单时效现算（调度器 _order_delay_due），
            # 快照不落小时数、也不落 due（保持既有契约：客户端的展示倒计时由
            # 调度/查询路径按订单时效现算，避免订单被改后留下陈旧时间）。
            claim.settlement_mode_snapshot = SETTLEMENT_MODE_ORDER_DELAY
            claim.settle_hours_snapshot = None
            claim.settlement_due_at = None
            return

        claim.settlement_mode_snapshot = plan.mode
        claim.settle_hours_snapshot = plan.hours
        if plan.mode == SETTLEMENT_MODE_AFTER_DELIVERY:
            claim.settlement_due_at = delivered_at + timedelta(hours=plan.hours or 0)
        else:
            # AFTER_APPROVAL gets its due time only at review.
            claim.settlement_due_at = None

    async def _holds_after_approval(self, claim: OrderClaim) -> bool:
        """Whether this claim was snapped to AFTER_APPROVAL timing."""
        return (
            claim.approved_at is None
            and claim.settlement_mode_snapshot == SETTLEMENT_MODE_AFTER_APPROVAL
            and claim.settle_hours_snapshot is not None
        )

    async def _resolve_compensation(self, requested: Decimal | None) -> Decimal | None:
        """订单炸单赔付金：老板未指定时，按保证金配置的默认值兜底。

        保证金模式关闭时不填充默认值，保持原有行为（未设置即不冻结）。
        """
        if requested is not None:
            return requested
        from app.services import deposit_service

        if not await deposit_service.is_deposit_enabled(self._db):
            return None
        setting = await deposit_service.get_or_create_deposit_setting(self._db)
        default = _to_decimal(getattr(setting, "default_compensation", None))
        return default if default > _ZERO else None

    async def _resolve_order_service_fee(
        self,
        enabled: bool | None,
        requested: Decimal | None,
    ) -> Decimal | None:
        """解析并烙盘新发布订单的有效服务费费率（百分数）。

        - 逐单设置总开关关闭：所有新订单一律按后台全局费率烙盘，客户端传来的
          逐单字段全部忽略（老板 2026-10-05 口径：不允许单独设置 = 全部沿用
          全局设置，而不是不收服务费）。任何身份的发布者一视同仁——全局
          设置是平台级营收规则，不是管理员个人设置（2026-10-11 修复：此前
          非管理员发布者一律返回 None，导致他们的订单从不收服务费）；
        - 总开关开启：显式关闭=本单不收；手填费率=逐单优先；开启/未填=全局。
        """
        from app.services import service_fee_service

        setting = await service_fee_service.get_or_create_service_fee_setting(self._db)
        global_rate = _to_decimal(setting.service_fee_rate)
        if not setting.individual_service_fee_enabled:
            # 不允许逐单设置 → 全部沿用全局（发布瞬间烙盘，保护已发布订单）
            return global_rate
        if enabled is False:
            return Decimal("0.00")
        if requested is not None:
            return requested
        # An enabled switch, or an older caller without fee fields, inherits global.
        return global_rate

    async def _deposit_gate(
        self, booster_id: int, *, deposit_on: bool | None = None
    ) -> tuple[int, bool]:
        """返回打手的 (接单等待秒数, 是否免除炸单赔付金)。

        保证金模式未开启时返回 (0, False)，即完全不干预现有接单流程。

        ``deposit_on`` 允许调用方复用已经取到的开关值，避免在一次接单里
        对同一张单行表重复查询（该查询已在锁内，能省则省）。
        """
        from app.services import deposit_service

        if deposit_on is None:
            deposit_on = await deposit_service.is_deposit_enabled(self._db)
        if not deposit_on:
            return 0, False
        tier, _balance = await deposit_service.get_user_tier(self._db, booster_id)
        if tier is None:
            return 0, False
        return int(tier.wait_seconds or 0), bool(tier.exempt_compensation)

    async def _daily_accept_gate(
        self, booster_id: int, *, deposit_on: bool | None = None
    ) -> None:
        """每日接单量闸门（fail-fast，加在等待闸门之前）。

        口径：按北京时间每天 0:00 刷新；窗口内接单且订单未取消才计数，
        被取消的不计；达到当前档位上限后拒绝接单，detail 带四项权益信息
        （档位标签 / 等级 / 已接数 / 上限）供前端弹窗。

        保证金模式未开启时不施加任何限制，保持原有体验；管理端派单路径
        （assign_order）不走本闸门，与等待闸门口径一致。

        ``deposit_on`` 允许调用方复用已经取到的开关值，省掉一次单行查询
        （接单路径要连续过两道闸门，重复查询没有意义）。
        """
        from app.services import deposit_service

        if deposit_on is None:
            deposit_on = await deposit_service.is_deposit_enabled(self._db)
        if not deposit_on:
            return
        # 局部变量不能用 status：会遮蔽模块级 from fastapi import status，
        # 下面 raise 处的 status.HTTP_400_BAD_REQUEST 将取到本对象而 500。
        daily = await deposit_service.daily_accept_status(self._db, booster_id)
        if daily.limit is None or daily.accepted < daily.limit:
            return
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "daily_accept_limit",
                "message": (
                    f"今日接单量已达上限（{daily.accepted}/{daily.limit}），"
                    f"每日0点刷新后恢复"
                ),
                "benefit": daily.label,
                "level": daily.level,
                "current": daily.accepted,
                "limit": daily.limit,
            },
        )

    # 接单被拒的文案：预检与持锁复核共用，避免两条路径判定漂移。
    _CLAIM_STATUS_REJECTIONS = {
        ClaimStatus.PAUSED.value: "订单已暂停抢单",
        ClaimStatus.CLOSED.value: "订单已截止，不能接单",
        ClaimStatus.FULL.value: "订单接单人数已满",
    }

    @classmethod
    def _accept_blocked_reason(
        cls,
        *,
        is_archived: Any,
        claim_status: Any,
        order_status: Any,
        claimed_count: int,
        max_claims: int,
        deadline: datetime | None,
        order_user_id: int,
        booster_id: int,
        # 可选默认 None 保持旧调用方（既有单元测试）兼容；两条真实接单路径
        # 均显式传入订单上的指定人。
        designated_booster_id: int | None = None,
        now: datetime,
        is_blacklisted: bool = False,
    ) -> tuple[str, ClaimStatus | None] | None:
        """接单的前置拒绝原因（纯读判定，无任何副作用）；None = 允许接单。

        返回 ``(用户文案, 需要同步的 claim_status)``。第二项只在「时限已过」
        和「名额已满」两种情形下非空：这两种是订单自身的终态，命中时顺带把
        ``claim_status`` 落成 CLOSED/FULL，让后续请求能在预检阶段直接拒掉
        （原实现的行为）。其余分支不写任何状态。

        预检（不加锁）和持锁复核共用这一份判据，保证「先快速拒绝」绝不会
        放过任何持锁路径本该拒绝的请求，两条路径给用户的文案也完全一致。
        判定顺序与原实现保持一致（归档 → 抢单状态 → 订单状态 → 时限 →
        名额 → 自己发的单 → 发单人黑名单）。黑名单只在该单本来可接时才
        返回拒绝，避免已满/已关闭的订单额外暴露拉黑关系。
        """
        if is_archived:
            return "订单已归档，不能接单", None

        claim_value = cls._enum_value(claim_status)
        if claim_value != ClaimStatus.OPEN.value:
            return (
                cls._CLAIM_STATUS_REJECTIONS.get(claim_value, "订单当前不允许接单"),
                None,
            )

        order_value = cls._enum_value(order_status)
        if order_value not in (OrderStatus.PENDING.value, OrderStatus.LOCKED.value):
            return "订单当前状态不允许接单", None
        # LOCKED 只有在允许多人接单时还能继续报名。
        if order_value == OrderStatus.LOCKED.value and max_claims <= 1:
            return "订单已被其他代练接单", None

        if deadline is not None:
            # MySQL DATETIME 返回 naive 时间，须补 UTC 再与 aware now 比较
            deadline_utc = (
                deadline if deadline.tzinfo else deadline.replace(tzinfo=timezone.utc)
            )
            if deadline_utc <= now:
                return "订单已截止，不能接单", ClaimStatus.CLOSED

        if claimed_count >= max_claims:
            return "订单接单人数已满", ClaimStatus.FULL
        if order_user_id == booster_id:
            return "不能接取自己的订单", None
        # 指定派单：只有被指定的用户可以接；其他人一律 403。
        if (
            designated_booster_id is not None
            and designated_booster_id != booster_id
        ):
            return ACCEPT_DESIGNATED_OTHER_DETAIL, None
        if is_blacklisted:
            # 发单人已拉黑该用户：403（唯一走 403 的接单拒绝分支）
            return ACCEPT_BLOCKED_DETAIL, None
        return None

    @classmethod
    def _accept_rejection_status(cls, reason: str) -> int:
        """接单拒绝的 HTTP 状态：黑名单/指定派单 403，其余沿用历史 400。"""
        if reason in (ACCEPT_BLOCKED_DETAIL, ACCEPT_DESIGNATED_OTHER_DETAIL):
            return status.HTTP_403_FORBIDDEN
        return status.HTTP_400_BAD_REQUEST

    async def accept_order(
        self,
        order_id: int,
        booster: User,
    ) -> Order:
        """
        Accept an order as a booster.

        Any active non-admin account may accept orders. Admins manage orders
        via the dedicated /admin/orders/{id}/intervene endpoint.
        """
        if booster.role == UserRole.ADMIN:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="管理员请通过管理端处理订单，不能作为打手接单",
            )

        # 延迟导入，避免 service -> service 的模块级循环依赖（同其它方法）。
        from app.services import deposit_service

        # Lock booster row first to serialize quota checks.
        # Concurrent accepts without this lock can both pass the count check
        # and exceed the quota.
        locked_booster_result = await self._db.execute(
            select(User).where(User.id == booster.id).with_for_update()
        )
        locked_booster = locked_booster_result.scalar_one_or_none()
        if locked_booster is None or not locked_booster.is_active:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="代练账号不可用",
            )
        if not locked_booster.can_accept:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="您已被禁止接单",
            )

        # ── 打手标签闸门 + 快照来源 ────────────────────────────────────
        # 账号级标签在接单时固化到名额：之后改绑/清空标签不影响旧订单。
        # 只要系统里还存在启用标签，未绑定（或绑定的标签已停用）的打手就
        # 必须先去绑定；全站还没有任何启用标签时放行，兼容管理员尚未配置
        # 标签的存量环境（此时快照为空）。
        booster_tag: BoosterTag | None = None
        if locked_booster.booster_tag_id is not None:
            tag_result = await self._db.execute(
                select(BoosterTag).where(
                    BoosterTag.id == locked_booster.booster_tag_id,
                    BoosterTag.is_active.is_(True),
                )
            )
            booster_tag = tag_result.scalar_one_or_none()
        if booster_tag is None:
            any_active_tag = (
                await self._db.execute(
                    select(BoosterTag.id)
                    .where(BoosterTag.is_active.is_(True))
                    .limit(1)
                )
            ).scalar_one_or_none()
            if any_active_tag is not None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=BOOSTER_TAG_REQUIRED_DETAIL,
                )

        active_orders_count = await self._active_claim_count(booster.id)
        limit = await self._global_quota_limit()
        if limit <= active_orders_count:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"当前同时接单数已达上限（{active_orders_count}/{limit}），请先完成现有订单",
            )

        now = datetime.now(timezone.utc)

        # ── 无锁预检（不碰订单行锁）──────────────────────────────────────
        # 抢单是纯竞速场景：热门订单常有一秒内 8–14 个打手同时点「接手」，
        # 而其中只有一个能成功（线上实测 accept 失败率约 73%）。若把全部
        # 判定都放在订单行锁里，输家会排队等赢家走完整个事务，实测 p95 拖到
        # 5.5s、max 5.6s，用户体感就是「点接手会卡」。
        # 这里先用一次不加锁的读把「已经抢不到」的请求直接拒掉：输家几乎
        # 立刻拿到和原来一模一样的拒绝文案，行锁只留给真正的赢家。
        # 预检必须按列查询、不能返回 ORM 实例：一旦 Order 进了 identity map，
        # 后面 with_for_update() 的复核就可能直接复用这份旧快照，把「预检读到
        # 的是旧值」变成「持锁复核也读旧值」，权威判定就失效了。只取需要的
        # 标量列，既避开 identity map，也少传整行宽字段。
        preflight = (
            await self._db.execute(
                select(
                    Order.id,
                    Order.user_id,
                    Order.status,
                    Order.claim_status,
                    Order.claimed_count,
                    Order.max_claims,
                    Order.deadline,
                    Order.is_archived,
                    Order.designated_booster_id,
                    Order.created_at,
                    # 发单人黑名单判断折进同一条预检查询：不增加额外往返，
                    # 命中时在每日/保证金闸门之前快速失败。
                    exists(
                        select(PublisherBlacklist.id).where(
                            PublisherBlacklist.publisher_id == Order.user_id,
                            PublisherBlacklist.blocked_user_id == booster.id,
                        )
                    ).label("is_blacklisted"),
                ).where(Order.id == order_id)
            )
        ).one_or_none()
        if preflight is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="订单不存在",
            )
        blocked = self._accept_blocked_reason(
            is_archived=preflight.is_archived,
            claim_status=preflight.claim_status,
            order_status=preflight.status,
            claimed_count=int(preflight.claimed_count or 0),
            max_claims=int(preflight.max_claims or 0),
            deadline=preflight.deadline,
            order_user_id=preflight.user_id,
            booster_id=booster.id,
            designated_booster_id=preflight.designated_booster_id,
            now=now,
            is_blacklisted=bool(preflight.is_blacklisted),
        )
        if blocked is not None:
            # 预检只读：不改 claim_status，写状态一律留给持锁路径。
            raise HTTPException(
                status_code=self._accept_rejection_status(blocked[0]),
                detail=blocked[0],
            )
        # 重复报名也是纯读判定，唯一约束 uq_order_claim_booster 仍是最终兜底。
        existing = await self._db.execute(
            select(OrderClaim.id).where(
                OrderClaim.order_id == order_id,
                OrderClaim.booster_id == booster.id,
            )
        )
        if existing.scalar_one_or_none() is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="您已报名过该订单，无需重复报名",
            )

        # 每日接单量闸门：达到当前档位上限（北京时间每日 0 点刷新）即拒绝，
        # fail-fast 放在等待闸门之前，避免达限用户还卡在等待期才被拒。
        # 两道闸门只读打手侧的档位/钱包/全局开关，与订单行锁无关，放在锁外
        # 执行可进一步缩短锁持有时间。
        deposit_on = await deposit_service.is_deposit_enabled(self._db)
        await self._daily_accept_gate(booster.id, deposit_on=deposit_on)

        # 保证金接单闸门：订单发布后需等待 N 秒（按打手保证金档位减免秒数）。
        # 保证金模式未开启时不施加任何等待，保持原有体验。
        wait_seconds, exempt_compensation = await self._deposit_gate(
            booster.id, deposit_on=deposit_on
        )
        if wait_seconds > 0:
            published_at = preflight.created_at
            if published_at.tzinfo is None:
                published_at = published_at.replace(tzinfo=timezone.utc)
            opens_at = published_at + timedelta(seconds=wait_seconds)
            if now < opens_at:
                remaining = int(math.ceil((opens_at - now).total_seconds()))
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"该订单还需等待 {remaining} 秒才开放接单"
                        f"（当前保证金档位需等待 {wait_seconds} 秒）"
                    ),
                )

        # ── 持锁复核 + 写入 ────────────────────────────────────────────
        # 预检只是节流手段，不是权威判定：并发窗口内状态可能已被别人改掉，
        # 所以拿到行锁后必须用同一份判据再判一次。判据复用
        # _accept_blocked_reason，两条路径不可能给出不同结论。
        result = await self._db.execute(
            select(Order)
            .where(Order.id == order_id)
            .with_for_update()
        )
        order = result.scalar_one_or_none()

        if order is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="订单不存在",
            )

        # 持锁复核时再查一次黑名单（只有抢单赢家多一次唯一索引查询）：
        # 预检到持锁之间可能刚被发单人拉黑，必须用锁定读看最新提交。
        is_blacklisted = await is_user_blacklisted(
            self._db,
            order.user_id,
            booster.id,
            for_update=True,
        )
        blocked = self._accept_blocked_reason(
            is_archived=order.is_archived,
            claim_status=order.claim_status,
            order_status=order.status,
            claimed_count=int(order.claimed_count or 0),
            max_claims=int(order.max_claims or 0),
            deadline=order.deadline,
            order_user_id=order.user_id,
            booster_id=booster.id,
            designated_booster_id=order.designated_booster_id,
            now=now,
            is_blacklisted=is_blacklisted,
        )
        if blocked is not None:
            reason, sync_status = blocked
            # 时限已过 / 名额已满时顺带把 claim_status 落成终态（原行为），
            # 让后续请求在预检阶段就能直接拒掉；其余分支无需写库。
            if sync_status is not None and order.claim_status != sync_status:
                order.claim_status = sync_status
                await self._db.flush()
            raise HTTPException(
                status_code=self._accept_rejection_status(reason), detail=reason
            )

        self._db.add(
            OrderClaim(
                order_id=order.id,
                booster_id=booster.id,
                # 接单当时的标签快照，与 claim 同事务落库；无标签时全空。
                **_claim_tag_snapshot_fields(booster_tag),
            )
        )
        # 行锁串行化配额检查，唯一约束兜底并发重复报名转409
        order.claimed_count += 1
        if order.booster_id is None:
            order.booster_id = booster.id
            order.status = OrderStatus.LOCKED
            order.locked_at = now
        if order.claimed_count >= order.max_claims:
            order.claim_status = ClaimStatus.FULL

        # 炸单赔偿金：接单即从打手可用余额冻结（同一事务，行锁保护）。
        # 余额不足时 hold_deposit 抛 400，整个接单（含名额）一并回滚。
        # 保证金档位免除赔付金的打手不冻结，真炸单时改从保证金中扣除。
        compensation = _to_decimal(order.compensation_amount)
        if compensation > _ZERO and not exempt_compensation:
            wallet_service = get_wallet_service(self._db)
            booster_wallet = await wallet_service.get_or_create_wallet(booster.id)
            await wallet_service.hold_deposit(
                booster_wallet,
                amount=compensation,
                order_id=order.id,
                booster_id=booster.id,
            )

        try:
            await self._db.flush()
            await self._db.refresh(order)
        except IntegrityError:
            # Concurrency fallback for UniqueConstraint uq_order_claim_booster:
            # two requests can both pass the row lock + pre-check window, and
            # only one INSERT survives. Translate the violation into the same
            # 409 instead of an unhandled 500.
            await self._db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="您已报名过该订单，无需重复报名",
            )

        logger.info(f"Order {order_id} accepted by booster {booster.id}")

        return order

    @staticmethod
    def _enum_value(value: Any) -> Any:
        """Return the raw value for enum-ish column data."""
        return value.value if hasattr(value, "value") else value

    @classmethod
    def _effective_claim_status(
        cls, claim_status: Any, order_status: Any
    ) -> Any:
        """Return the user-facing claim status after applying order state.

        Older cancellation code could close the parent order without closing
        its CLAIMED/DELIVERED claim rows.  Treat those rows as cancelled at the
        read boundary so old data cannot be shown as still in progress.
        SETTLED is intentionally preserved because that work has already been
        paid out.
        """
        claim_value = cls._enum_value(claim_status)
        order_value = cls._enum_value(order_status)
        if order_value == OrderStatus.CANCELLED.value and claim_value in {
            ClaimLifecycleStatus.CLAIMED.value,
            ClaimLifecycleStatus.DELIVERED.value,
        }:
            return ClaimLifecycleStatus.CANCELLED.value
        return claim_value

    def _serialize_claim(
        self,
        claim: OrderClaim,
        *,
        order_booster_id: int | None,
        order_status: OrderStatus | None = None,
        booster_nickname: str | None = None,
        booster_email: str | None = None,
        booster_deposit_balance: Decimal | None = None,
        booster_compensation_available: Decimal | None = None,
        booster_tag: BoosterTagBrief | None = None,
        order: Order | None = None,
    ) -> dict[str, Any]:
        """Serialize a claim into the public API contract shape.

        ``settlement_due_at`` 用 ``claim_effective_due`` 现算：ORDER_DELAY 名额
        库里不存 due（到期时间由订单时效现算），直接吐 None 会让前端没有倒计时、
        也看不到到账日期（老板 2026-10-18 报的「还是没有」）。传入 ``order``
        即可让这条口径生效；没传时退回原始字段，保持既有调用方行为。
        """
        from app.services import deposit_service

        effective_due = (
            deposit_service.claim_effective_due(claim, order)
            if order is not None
            else claim.settlement_due_at
        )
        # 展示用小时数：ORDER_DELAY 时按订单时效（留空则默认 3 天）给出，
        # 前端用它渲染「3天」这类文案；快照名额沿用库里的快照小时数，
        # 已结算/已取消名额不回报失效时长。
        effective_hours = (
            deposit_service.claim_effective_settle_hours(claim, order)
            if order is not None
            else claim.settle_hours_snapshot
        )
        # 标签以名额快照优先：接单后打手改绑/清空或管理员停用/删除标签，
        # 旧名额仍展示接单当时的名称/颜色/分组。无快照的老数据回退调用方
        # 传入的实时标签（兼容功能上线前的 claim）。
        effective_booster_tag = _booster_tag_brief_from_snapshot(
            claim.booster_tag_id,
            claim.booster_tag_name,
            claim.booster_tag_color,
            claim.booster_tag_group_name,
        ) or booster_tag
        return {
            "id": claim.id,
            "order_id": claim.order_id,
            "booster_id": claim.booster_id,
            "booster_nickname": booster_nickname,
            "booster_email": booster_email,
            "status": self._effective_claim_status(claim.status, order_status),
            "delivery_note": claim.delivery_note,
            "delivery_attachments": claim.delivery_attachments or None,
            "delivery_rejection_reason": claim.delivery_rejection_reason,
            "delivery_rejected_at": claim.delivery_rejected_at,
            "created_at": claim.created_at,
            "delivered_at": claim.delivered_at,
            "approved_at": claim.approved_at,
            "approved_payout_amount": claim.approved_payout_amount,
            "approved_deduction": claim.approved_deduction,
            "approved_note": claim.approved_note,
            "settlement_mode_snapshot": claim.settlement_mode_snapshot,
            "settle_hours_snapshot": effective_hours,
            "settlement_due_at": effective_due,
            "settled_at": claim.settled_at,
            "is_first": order_booster_id == claim.booster_id,
            "booster_deposit_balance": booster_deposit_balance,
            "booster_compensation_available": booster_compensation_available,
            "booster_tag": effective_booster_tag,
            "settlement_paused": bool(claim.settlement_paused),
        }

    async def _claim_view_with_user(
        self, claim: OrderClaim, order: Order
    ) -> dict[str, Any]:
        """Claim contract dict enriched with the booster's nickname/email."""
        user_result = await self._db.execute(
            select(User.username, User.email).where(User.id == claim.booster_id)
        )
        row = user_result.one_or_none()
        username = row.username if row is not None else None
        email = row.email if row is not None else None
        wallet_result = await self._db.execute(
            select(Wallet.deposit_balance).where(Wallet.user_id == claim.booster_id)
        )
        deposit_balance = wallet_result.scalar_one_or_none()
        return self._serialize_claim(
            claim,
            order_booster_id=order.booster_id,
            order_status=order.status,
            booster_nickname=username,
            booster_email=email,
            booster_deposit_balance=(
                _to_decimal(deposit_balance) if deposit_balance is not None else _ZERO
            ),
            order=order,
        )

    async def get_order_claim_view(
        self, order: Order, booster: User
    ) -> dict[str, Any] | None:
        """The booster's claim contract dict on this order, or None."""
        result = await self._db.execute(
            select(OrderClaim)
            .where(OrderClaim.order_id == order.id, OrderClaim.booster_id == booster.id)
        )
        claim = result.scalar_one_or_none()
        if claim is None:
            return None
        wallet_result = await self._db.execute(
            select(Wallet).where(Wallet.user_id == booster.id)
        )
        wallet = wallet_result.scalar_one_or_none()
        deposit_balance = wallet.deposit_balance if wallet is not None else None
        # 打手「申请取消」弹窗要按可扣款项上限填赔偿金额：冻结赔付+可用余额
        # +保证金，与报名名单（list_order_claims）同一口径。
        if wallet is None:
            compensation_available: Decimal | None = _ZERO
        else:
            compensation_available = await self._cancel_compensation_collectible(
                get_wallet_service(self._db),
                wallet,
                order_id=order.id,
                booster_id=booster.id,
            )
        return self._serialize_claim(
            claim,
            order_booster_id=order.booster_id,
            order_status=order.status,
            booster_nickname=booster.username,
            booster_email=booster.email,
            booster_deposit_balance=(
                _to_decimal(deposit_balance) if deposit_balance is not None else _ZERO
            ),
            booster_compensation_available=compensation_available,
            order=order,
        )

    async def claims_view_for_booster(
        self, orders: list[Order], booster: User
    ) -> dict[int, dict[str, Any]]:
        """Map order_id -> the booster's claim contract dict (batched)."""
        order_ids = [order.id for order in orders]
        if not order_ids:
            return {}
        result = await self._db.execute(
            select(OrderClaim).where(
                OrderClaim.booster_id == booster.id,
                OrderClaim.order_id.in_(order_ids),
            )
        )
        claims = {claim.order_id: claim for claim in result.scalars().all()}
        # 钱包事实与可扣款项：钱包由 list_orders 的聚合顺带取回（同请求缓存），
        # 可扣款项按订单批量聚合为一条流水查询，避免重复查钱包与每单一查。
        wallet_id, deposit_amount, compensation_by_order = (
            await self._booster_wallet_facts(booster, order_ids)
        )
        views: dict[int, dict[str, Any]] = {}
        for order in orders:
            claim = claims.get(order.id)
            if claim is None:
                continue
            views[order.id] = self._serialize_claim(
                claim,
                order_booster_id=order.booster_id,
                order_status=order.status,
                booster_nickname=booster.username,
                booster_email=booster.email,
                booster_deposit_balance=deposit_amount,
                booster_compensation_available=compensation_by_order.get(
                    order.id, _ZERO
                ),
                order=order,
            )
        return views

    async def _booster_wallet_facts(
        self, booster: User, order_ids: list[int]
    ) -> tuple[int | None, Decimal, dict[int, Decimal]]:
        """返回 (wallet_id, 保证金余额, 按订单的可扣款项合计)。

        优先复用 list_orders 聚合顺带取回的请求内钱包上下文（避免重复往返）；
        缺上下文（详情等其它调用路径）时回退一条「只选列」的钱包查询——
        只取三个标量列，不加载 Wallet 实体，从而不触发 Wallet.transactions 的
        selectin 额外往返。
        """
        ctx = self._db.info.get("_gb_list_ctx")
        if ctx is not None and ctx.get("user_id") == booster.id:
            wallet_id = ctx.get("wallet_id")
            available = _to_decimal(ctx.get("available"))
            deposit = _to_decimal(ctx.get("deposit"))
        else:
            row = (
                await self._db.execute(
                    select(
                        Wallet.id,
                        Wallet.available_balance,
                        Wallet.deposit_balance,
                    ).where(Wallet.user_id == booster.id)
                )
            ).one_or_none()
            if row is None:
                return None, _ZERO, {}
            wallet_id = int(row[0])
            available = _to_decimal(row[1])
            deposit = _to_decimal(row[2])
        if wallet_id is None:
            # 无钱包行：与旧逻辑一致（Deposit 余额按 0 下发，可扣款为空）。
            return None, _ZERO, {}
        compensation = await self._cancel_compensation_collectible_batch_values(
            wallet_id=wallet_id,
            available_balance=available,
            deposit_balance=deposit,
            booster_id=booster.id,
            order_ids=order_ids,
        )
        return wallet_id, deposit, compensation


    async def claim_status_counts(
        self, order_ids: list[int]
    ) -> dict[int, dict[str, int]]:
        """Map order IDs to raw lifecycle counts and derived review counts.

        ``DELIVERED`` remains the raw lifecycle total. ``PENDING_REVIEW`` is a
        separate derived count and excludes DELIVERED claims already approved
        for AFTER_APPROVAL settlement (those remain DELIVERED until payout).
        """
        if not order_ids:
            return {}
        result = await self._db.execute(
            select(OrderClaim.order_id, OrderClaim.status, func.count(OrderClaim.id))
            .join(Order, OrderClaim.order_id == Order.id)
            .where(
                OrderClaim.order_id.in_(order_ids),
                or_(
                    Order.status != OrderStatus.CANCELLED,
                    OrderClaim.status.in_(
                        (
                            ClaimLifecycleStatus.SETTLED,
                            ClaimLifecycleStatus.CANCELLED,
                        )
                    ),
                ),
            )
            .group_by(OrderClaim.order_id, OrderClaim.status)
        )
        counts: dict[int, dict[str, int]] = {}
        for order_id, status_value, count in result.all():
            counts.setdefault(order_id, {})[self._enum_value(status_value)] = int(
                count or 0
            )

        # Keep the derived key stable even when no claim is pending review.
        for order_id in order_ids:
            counts.setdefault(order_id, {})["PENDING_REVIEW"] = 0

        pending_result = await self._db.execute(
            select(OrderClaim.order_id, func.count(OrderClaim.id))
            .where(
                OrderClaim.order_id.in_(order_ids),
                Order.status != OrderStatus.CANCELLED,
                OrderClaim.status == ClaimLifecycleStatus.DELIVERED,
                OrderClaim.approved_at.is_(None),
            )
            .join(Order, OrderClaim.order_id == Order.id)
            .group_by(OrderClaim.order_id)
        )
        for order_id, count in pending_result.all():
            counts.setdefault(order_id, {})["PENDING_REVIEW"] = int(count or 0)
        return counts

    async def list_order_claims(self, order_id: int) -> list[dict[str, Any]]:
        """
        List the booster claim (报名) records of an order, oldest first.

        Args:
            order_id: Order ID whose claim list should be returned.

        Returns:
            List of claim dicts enriched with the booster's username/email,
            the per-claim lifecycle fields and an ``is_first`` flag marking
            the claim whose booster matches the order's current booster
            (i.e. the first successful grab).

        Raises:
            HTTPException: 404 if the order does not exist.
        """
        order_result = await self._db.execute(
            select(Order).where(Order.id == order_id)
        )
        order = order_result.scalar_one_or_none()
        if order is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="订单不存在",
            )
        order_booster_id = order.booster_id

        booster_ids = await self._db.execute(
            select(OrderClaim.booster_id).where(OrderClaim.order_id == order_id)
        )
        from app.services import deposit_service

        for booster_id in set(booster_ids.scalars().all()):
            await deposit_service.refresh_unsettled_claim_settlements(
                self._db,
                booster_id,
            )

        rows = await self._db.execute(
            select(
                OrderClaim,
                User.username,
                User.email,
                BoosterTag.id,
                BoosterTag.name,
                BoosterTag.color,
                BoosterTag.group_name,
            )
            .join(User, OrderClaim.booster_id == User.id)
            # 只展示启用标签：停用标签仍保留用户绑定，但这里视同未绑定。
            .outerjoin(
                BoosterTag,
                and_(
                    User.booster_tag_id == BoosterTag.id,
                    BoosterTag.is_active.is_(True),
                ),
            )
            .where(OrderClaim.order_id == order_id)
            .order_by(OrderClaim.created_at.asc(), OrderClaim.id.asc())
        )
        claim_rows = rows.all()
        # 报名打手的钱包：一条 IN 查询批量取（禁止 N+1），供发单员在
        # 「申请取消」弹窗里计算可扣款上限与保证金总额。
        wallet_by_booster: dict[int, Wallet] = {}
        booster_ids = sorted({row[0].booster_id for row in claim_rows})
        if booster_ids:
            wallet_rows = await self._db.execute(
                select(Wallet).where(Wallet.user_id.in_(booster_ids))
            )
            wallet_by_booster = {wallet.user_id: wallet for wallet in wallet_rows.scalars().all()}
        pending_claim_ids: set[int] = set()
        if claim_rows:
            pending_result = await self._db.execute(
                select(OrderCancelRequest.claim_id)
                .where(
                    OrderCancelRequest.order_id == order_id,
                    OrderCancelRequest.status == OrderCancelRequestStatus.PENDING,
                )
                .distinct()
            )
            pending_claim_ids = {row[0] for row in pending_result.all()}
        # 可扣款项上限（冻结赔付+可用余额+保证金）：整单名额一次流水聚合，
        # 取代旧版每名额一次 _cancel_compensation_collectible 的 N+1
        #（与「我的报名」list_my_claims 的批量版模式一致）。
        compensation_by_booster = (
            await self._cancel_compensation_collectible_batch_for_order(
                wallet_by_booster=wallet_by_booster,
                order_id=order.id,
                booster_ids=[bid for bid in booster_ids if bid in wallet_by_booster],
            )
            if booster_ids
            else {}
        )
        claims: list[dict[str, Any]] = []
        for (
            claim,
            username,
            email,
            tag_id,
            tag_name,
            tag_color,
            tag_group_name,
        ) in claim_rows:
            item = self._serialize_claim(
                claim,
                order_booster_id=order_booster_id,
                order_status=order.status,
                booster_nickname=username,
                booster_email=email,
                booster_tag=(
                    BoosterTagBrief(
                        id=int(tag_id),
                        name=tag_name,
                        color=tag_color,
                        group_name=tag_group_name,
                    )
                    if tag_id is not None
                    else None
                ),
                order=order,
            )
            wallet = wallet_by_booster.get(claim.booster_id)
            item["cancel_pending"] = claim.id in pending_claim_ids
            item["booster_deposit_balance"] = (
                _to_decimal(wallet.deposit_balance) if wallet is not None else _ZERO
            )
            # 可扣款项上限（冻结赔付+可用余额+保证金）：取消协商的实际可扣范围，
            # 无押金打手也能靠冻结赔付/余额参与赔偿（老板 2026-10-07）。
            if wallet is None:
                item["booster_compensation_available"] = _ZERO
            else:
                item["booster_compensation_available"] = compensation_by_booster.get(
                    claim.booster_id, _ZERO
                )
            claims.append(item)
        return claims

    async def list_my_claims(
        self,
        booster_id: int,
        status_filter: ClaimLifecycleStatus | None = None,
        page: int = 1,
        page_size: int = 20,
        q: str | None = None,
        boss_contact: str | None = None,
        cancel_pending_only: bool = False,
        after_sale_only: bool = False,
    ) -> tuple[list[dict[str, Any]], int]:
        """
        Paginated claims of one booster (我的报名), newest first.

        Each item is the claim contract dict plus an ``order`` summary.
        Search accepts the parent order ID as the canonical identifier and the
        claim record ID as a compatibility alias, so both sides can locate the
        same order from either number shown in older UI versions.

        ``cancel_pending_only`` restricts the page to claims with a pending
        cancellation negotiation; every item also carries a ``cancel_pending``
        flag so the 我的接单 cards can show 「申请取消中」 instead of 进行中.

        ``after_sale_only`` restricts the page to claims whose order has a
        pending after-sale request **for this very booster**；带 booster_id
        匹配是刻意的：只有真正被冻结提现的那个打手才在「售后中」里看到该单，
        与 has_pending_after_sale_for_booster 及卡片现有标签同口径。
        """
        from app.services import deposit_service

        await deposit_service.refresh_unsettled_claim_settlements(
            self._db,
            booster_id,
        )
        conditions = [OrderClaim.booster_id == booster_id]
        if cancel_pending_only:
            conditions.append(
                exists(
                    select(OrderCancelRequest.id).where(
                        OrderCancelRequest.claim_id == OrderClaim.id,
                        OrderCancelRequest.status == OrderCancelRequestStatus.PENDING,
                    )
                )
            )
        elif after_sale_only:
            conditions.append(
                exists(
                    select(OrderAfterSale.id).where(
                        OrderAfterSale.order_id == OrderClaim.order_id,
                        OrderAfterSale.booster_id == OrderClaim.booster_id,
                        OrderAfterSale.status == AfterSaleStatus.PENDING,
                    )
                )
            )
        elif status_filter is not None:
            if status_filter in (
                ClaimLifecycleStatus.CLAIMED,
                ClaimLifecycleStatus.DELIVERED,
            ):
                conditions.extend(
                    (
                        Order.status != OrderStatus.CANCELLED,
                        OrderClaim.status == status_filter,
                    )
                )
            elif status_filter == ClaimLifecycleStatus.CANCELLED:
                conditions.append(
                    or_(
                        OrderClaim.status == ClaimLifecycleStatus.CANCELLED,
                        and_(
                            Order.status == OrderStatus.CANCELLED,
                            OrderClaim.status.in_(
                                (
                                    ClaimLifecycleStatus.CLAIMED,
                                    ClaimLifecycleStatus.DELIVERED,
                                )
                            ),
                        ),
                    )
                )
            else:
                conditions.append(OrderClaim.status == status_filter)

        if q and q.strip():
            for token in q.strip().split():
                normalized = token.lstrip("#")
                pattern = f"%{escape_like(token)}%"
                token_conditions = [
                    Order.title.ilike(pattern),
                    Order.intro.ilike(pattern),
                    Order.description.ilike(pattern),
                    Order.description_raw.ilike(pattern),
                    Order.description_ai.ilike(pattern),
                    Order.game_name.ilike(pattern),
                    Order.service_type.ilike(pattern),
                    Order.server.ilike(pattern),
                    cast(Order.ai_tags, Text).ilike(pattern),
                ]
                if normalized.isdigit():
                    number = int(normalized)
                    token_conditions.extend(
                        [Order.id == number, OrderClaim.id == number]
                    )
                conditions.append(or_(*token_conditions))

        if boss_contact and boss_contact.strip():
            conditions.append(
                Order.boss_contact.ilike(f"%{escape_like(boss_contact.strip())}%")
            )

        total_result = await self._db.execute(
            select(func.count(OrderClaim.id))
            .join(Order, OrderClaim.order_id == Order.id)
            .where(*conditions)
        )
        total = int(total_result.scalar() or 0)

        result = await self._db.execute(
            select(OrderClaim, Order)
            .join(Order, OrderClaim.order_id == Order.id)
            .where(*conditions)
            .order_by(OrderClaim.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        claim_rows = result.all()

        # 旧 claim（快照功能上线前）没有 booster_tag_name：我的接单列表一次
        # 查询取回该打手当前启用标签，作为展示回退；有新快照的 claim 仍以
        # _serialize_claim 里的快照优先，不受此回退影响。
        live_booster_tag: BoosterTagBrief | None = None
        if any(claim.booster_tag_name is None for claim, _order in claim_rows):
            live_tag_row = (
                await self._db.execute(
                    select(
                        BoosterTag.id,
                        BoosterTag.name,
                        BoosterTag.color,
                        BoosterTag.group_name,
                    )
                    .join(User, User.booster_tag_id == BoosterTag.id)
                    .where(
                        User.id == booster_id,
                        BoosterTag.is_active.is_(True),
                    )
                )
            ).one_or_none()
            if live_tag_row is not None:
                live_booster_tag = BoosterTagBrief(
                    id=int(live_tag_row[0]),
                    name=live_tag_row[1],
                    color=live_tag_row[2],
                    group_name=live_tag_row[3],
                )

        # 打手「申请取消」弹窗要按可扣款项上限填赔偿金额：冻结赔付+可用余额
        # +保证金。整页一次钱包查询 + 一条流水聚合（与报名名单同口径），
        # 不再出现「我的报名看不到可扣款项」。
        wallet_result = await self._db.execute(
            select(Wallet).where(Wallet.user_id == booster_id)
        )
        wallet = wallet_result.scalar_one_or_none()
        compensation_by_order: dict[int, Decimal] = {}
        if wallet is not None:
            compensation_by_order = (
                await self._cancel_compensation_collectible_batch(
                    wallet,
                    booster_id=booster_id,
                    order_ids=[order.id for _claim, order in claim_rows],
                )
            )

        items: list[dict[str, Any]] = []
        for claim, order in claim_rows:
            item = self._serialize_claim(
                claim,
                order_booster_id=order.booster_id,
                order_status=order.status,
                booster_tag=live_booster_tag,
                booster_compensation_available=compensation_by_order.get(
                    order.id, _ZERO
                ),
                order=order,
            )
            item["order"] = {
                "id": order.id,
                "title": order.title,
                "intro": order.intro,
                "description": order.description,
                "description_raw": order.description_raw,
                "description_ai": order.description_ai,
                "ai_tags": order.ai_tags,
                "game_name": order.game_name,
                "current_rank": order.current_rank,
                "target_rank": order.target_rank,
                "service_type": order.service_type,
                "server": order.server,
                "price": order.price,
                "price_min": order.price_min,
                "price_max": order.price_max,
                "attachments": order.attachments,
                "status": self._enum_value(order.status),
                "claim_status": self._enum_value(order.claim_status),
                "claimed_count": order.claimed_count,
                "max_claims": order.max_claims,
                "deadline": order.deadline,
                "created_at": order.created_at,
                # 我的报名必然已接单：老板联系方式对本人可见
                "boss_contact": order.boss_contact,
                "compensation_amount": order.compensation_amount,
                "payout_delay_days": order.payout_delay_days,
                "payout_delay_hours": order.payout_delay_hours,
            }
            items.append(item)

        # 一条 IN 查询给整页名额打上「取消协商挂起」标记（禁止 N+1）。
        pending_claim_ids: set[int] = set()
        if items:
            pending_result = await self._db.execute(
                select(OrderCancelRequest.claim_id)
                .where(
                    OrderCancelRequest.claim_id.in_([item["id"] for item in items]),
                    OrderCancelRequest.status == OrderCancelRequestStatus.PENDING,
                )
                .distinct()
            )
            pending_claim_ids = {row[0] for row in pending_result.all()}
        for item in items:
            item["cancel_pending"] = item["id"] in pending_claim_ids
        return items, total

    async def assign_order(
        self,
        order_id: int,
        booster_id: int,
        admin: User,
    ) -> Order:
        """
        Admin assigns a PENDING order to a booster.

        Mirrors accept_order's safety rules: locks the booster row to
        serialize quota checks, locks the order row, and only assigns
        PENDING orders that have no booster yet.
        """
        if admin.role != UserRole.ADMIN:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="只有管理员才能派单",
            )

        # Lock booster row first to serialize quota checks.
        locked_booster_result = await self._db.execute(
            select(User).where(User.id == booster_id).with_for_update()
        )
        locked_booster = locked_booster_result.scalar_one_or_none()
        if locked_booster is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="目标用户不存在",
            )
        if locked_booster.role == UserRole.ADMIN:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="管理员账号不能作为打手接单",
            )
        if not locked_booster.is_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="代练账号不可用",
            )
        if not locked_booster.can_accept:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="该用户已被禁止接单",
            )

        active_orders_count = await self._active_claim_count(locked_booster.id)
        limit = await self._global_quota_limit()
        if limit <= active_orders_count:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"当前同时接单数已达上限（{active_orders_count}/{limit}），请先完成现有订单",
            )

        result = await self._db.execute(
            select(Order)
            .where(Order.id == order_id)
            .with_for_update()
        )
        order = result.scalar_one_or_none()

        if order is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="订单不存在",
            )

        if order.status != OrderStatus.PENDING:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="只有待接单的订单才能派单",
            )

        if order.booster_id is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="订单已被接取或已派单",
            )

        if order.user_id == locked_booster.id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="不能派单给下单用户本人",
            )

        # Administrative assignment remains immediate, so the accept-window
        # wait is deliberately not enforced here. The same tier resolution is
        # still required to decide whether this booster needs a compensation
        # hold, matching accept_order's balance behavior.
        # 同理，每日接单量上限（_daily_accept_gate）也不在派单路径施加：
        # 派单是管理端人工干预，口径与等待闸门保持一致。
        _wait_seconds, exempt_compensation = await self._deposit_gate(
            locked_booster.id
        )

        order.booster_id = locked_booster.id
        # 指定派单被管理员改派时同步指定人：保持「指定人 = 实际归属人」，
        # 否则原指定人仍会在大厅看到一张已被别人接走的指定单。
        if order.designated_booster_id is not None:
            order.designated_booster_id = locked_booster.id
        order.status = OrderStatus.LOCKED
        order.locked_at = datetime.now(timezone.utc)

        # Dispatch must materialize a claim row too: claim-level delivery
        # requires the booster to own a CLAIMED record on the order.
        existing_claim = await self._db.execute(
            select(OrderClaim).where(
                OrderClaim.order_id == order.id,
                OrderClaim.booster_id == locked_booster.id,
            )
        )
        claim_created = existing_claim.scalar_one_or_none() is None
        if claim_created:
            # 派单不阻断无标签打手：有启用标签则固化快照，否则四列为空。
            booster_tag = await self._active_booster_tag_for(locked_booster.id)
            self._db.add(
                OrderClaim(
                    order_id=order.id,
                    booster_id=locked_booster.id,
                    status=ClaimLifecycleStatus.CLAIMED,
                    **_claim_tag_snapshot_fields(booster_tag),
                )
            )
            order.claimed_count += 1
        if order.claimed_count >= order.max_claims:
            order.claim_status = ClaimStatus.FULL

        # Keep assignment, claim creation, and compensation hold in one
        # transaction. An insufficient balance raises and the request-level
        # rollback removes the assignment and claim together.
        compensation = _to_decimal(order.compensation_amount)
        if claim_created and compensation > _ZERO and not exempt_compensation:
            wallet_service = get_wallet_service(self._db)
            booster_wallet = await wallet_service.get_or_create_wallet(
                locked_booster.id
            )
            await wallet_service.hold_deposit(
                booster_wallet,
                amount=compensation,
                order_id=order.id,
                booster_id=locked_booster.id,
            )

        await self._db.flush()
        await self._db.refresh(order)

        logger.info(
            f"Order {order_id} assigned to booster {booster_id} by admin {admin.id}"
        )

        return order

    async def deliver_order(
        self,
        order_id: int,
        user: User,
        delivery_note: str | None = None,
    ) -> tuple[Order, OrderClaim]:
        """
        A claiming booster submits completion for their own slot (名额).

        Marks the caller's claim CLAIMED -> DELIVERED with the optional
        report note; the order itself stays PENDING/LOCKED so the remaining
        slots remain claimable and other boosters are unaffected. Admin-driven
        state changes must go through /admin/orders/{id}/intervene.

        Returns (order, claim) so the response can embed my_claim.
        """
        locked_result = await self._db.execute(
            select(Order).where(Order.id == order_id).with_for_update()
        )
        order = locked_result.scalar_one_or_none()
        if order is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="订单不存在",
            )

        if order.status not in (OrderStatus.PENDING, OrderStatus.LOCKED):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="只有进行中的订单才能结束",
            )

        if user.role == UserRole.ADMIN:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="只有已报名的打手才能交付",
            )

        claim_result = await self._db.execute(
            select(OrderClaim)
            .where(OrderClaim.order_id == order.id, OrderClaim.booster_id == user.id)
            .with_for_update()
        )
        claim = claim_result.scalar_one_or_none()
        if claim is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="只有已报名的打手才能交付",
            )
        if await self._has_pending_cancel_request(order_id=order.id, claim_id=claim.id):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="该名额有待处理的取消协商，请先由对方同意或拒绝",
            )
        if claim.status == ClaimLifecycleStatus.CANCELLED:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="订单已取消，无法提交交付",
            )
        if claim.status == ClaimLifecycleStatus.DELIVERED:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="您已提交过交付，请等待审核",
            )
        if claim.status == ClaimLifecycleStatus.SETTLED:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="该报名记录已结算，无需重复交付",
            )

        # 老板开关：开启后必须先上传 ≥1 张完成截图，防止手快直接提交结单
        if order.require_delivery_image:
            attachments = claim.delivery_attachments or []
            if not any(attachments):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="该订单要求先上传至少 1 张完成截图，再提交结单申请",
                )

        claim.status = ClaimLifecycleStatus.DELIVERED
        claim.delivered_at = datetime.now(timezone.utc)
        claim.delivery_rejection_reason = None
        claim.delivery_rejected_at = None
        if delivery_note is not None:
            claim.delivery_note = delivery_note.strip() or None
        await self._snapshot_claim_settlement(claim, order, claim.delivered_at)

        # 老板规则：打手提交结单申请即解冻该名额的炸单赔付金，让钱包
        # 立刻可用于接下一单；单款仍按结算时效到账，之后真炸单时扣除
        # 改走该打手的保证金/可用余额。按 (order, booster) 名额幂等，
        # 免赔档位等无冻结场景是空操作。
        if _to_decimal(order.compensation_amount) > _ZERO:
            wallet_service = get_wallet_service(self._db)
            booster_wallet = await wallet_service.get_or_create_wallet(claim.booster_id)
            await wallet_service.release_all_compensation_hold(
                booster_wallet,
                order_id=order.id,
                booster_id=claim.booster_id,
                note="交付即解冻",
            )

        await self._db.flush()
        await self._db.refresh(order)

        logger.info(
            f"Order {order_id} claim {claim.id} delivered by user {user.id}"
        )

        return order, claim

    async def get_my_claim_for_delivery(
        self,
        order_id: int,
        user: User,
    ) -> tuple[Order, OrderClaim]:
        """Fetch the order plus a CLAIMED claim for draft delivery attachments.

        Submitted claims are immutable until reviewed. A rejected claim returns
        to CLAIMED so its booster can replace the submitted evidence and retry.
        """
        # Match deliver_order/create_cancel_request lock ordering: acquire the
        # parent order before its claim so attachment mutations serialize with
        # delivery and cancellation operations.
        order_result = await self._db.execute(
            select(Order).where(Order.id == order_id).with_for_update()
        )
        order = order_result.scalar_one_or_none()
        if order is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="订单不存在",
            )

        # Preserve get_order_by_id's participant visibility checks while the
        # parent order row is already locked.
        order = await self.get_order_by_id(order_id, user)
        if order.status == OrderStatus.CANCELLED:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="订单已取消，不能修改交付附件",
            )
        if order.status == OrderStatus.COMPLETED:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="订单已完成，不能修改交付附件",
            )
        if order.status not in (OrderStatus.PENDING, OrderStatus.LOCKED):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="只有进行中的订单才能修改交付附件",
            )

        # Keep the claim row lock until the request-scoped session commits. Both
        # upload and delete mutate the JSON attachment list, so serializing by
        # claim prevents concurrent requests from overwriting each other's updates.
        claim_result = await self._db.execute(
            select(OrderClaim)
            .where(
                OrderClaim.order_id == order.id, OrderClaim.booster_id == user.id
            )
            .with_for_update()
        )
        claim = claim_result.scalar_one_or_none()
        if claim is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="只有已报名的打手才能上传交付附件",
            )
        if await self._has_pending_cancel_request(order_id=order.id, claim_id=claim.id):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="该名额有待处理的取消协商，请先由对方同意或拒绝",
            )
        if claim.status == ClaimLifecycleStatus.CANCELLED:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="订单已取消，不能修改交付附件",
            )
        if claim.status == ClaimLifecycleStatus.SETTLED:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="该报名记录已结算，不能修改交付附件",
            )
        if claim.status != ClaimLifecycleStatus.CLAIMED:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="交付已提交，审核前不能修改附件",
            )
        return order, claim

    async def _publisher_requires_escrow(self, order: Order) -> bool:
        """发布人是否为非管理员（需要从托管冻结中打款）。"""
        result = await self._db.execute(
            select(User.role).where(User.id == order.user_id)
        )
        role = result.scalar_one_or_none()
        return role is not None and role != UserRole.ADMIN

    async def _settle_booster_funds(
        self,
        order: Order,
        booster_id: int,
        *,
        payout_amount: Decimal | None = None,
        note: str | None = None,
        deduction: Decimal | None = None,
    ) -> Decimal | None:
        """结算一个打手在某订单上的全部资金流。

        1) 打手入账 ORDER_INCOME +P（幂等键 (order_id, booster_id, type)）；
        2) 炸单赔偿金：扣除 C 走 COMPENSATION_DEDUCT 不返还，剩余
           compensation_amount - C 走 DEPOSIT_RELEASE 回补打手可用余额；
        3) 非管理员发布人：从该单托管冻结里扣出一个整单价格额度——
           打手净额走 ORDER_PAYMENT，服务费差额走 SERVICE_FEE_SETTLE
           （只减冻结、不动可用）并写入 platform_income（幂等）；
           冻结不足时尽力扣减并 warning，不阻断打手入账——老板兜底。

        Returns:
            实际入账金额 P；该打手已结算过（幂等命中）时返回 None。
        """
        wallet_service = get_wallet_service(self._db)
        income_tx = await wallet_service.settle_order_income(
            order,
            payout_amount=payout_amount,
            note=note,
            booster_id=booster_id,
        )
        if income_tx is None:
            return None
        payout = _to_decimal(income_tx.amount)

        # 炸单赔偿金：扣除 + 剩余返还
        compensation = _to_decimal(order.compensation_amount)
        if compensation > _ZERO:
            deduct = _to_decimal(deduction)
            deduct = min(max(deduct, _ZERO), compensation)
            booster_wallet = await wallet_service.get_or_create_wallet(booster_id)
            if deduct > _ZERO:
                # 先扣该订单/打手名额自己的赔付冻结；保证金档位免除
                # 预冻结时，差额再从保证金扣。WalletService 按流水范围
                # 计算两部分，绝不消费提现、托管或其他订单的冻结余额。
                await wallet_service.deduct_compensation(
                    booster_wallet,
                    amount=deduct,
                    order_id=order.id,
                    booster_id=booster_id,
                    note=note,
                )
            remainder = compensation - deduct
            if remainder > _ZERO:
                await wallet_service.release_deposit(
                    booster_wallet,
                    amount=remainder,
                    order_id=order.id,
                    booster_id=booster_id,
                    note=note,
                )

        # 发布人侧：从托管冻结打款（仅非管理员发布人）。
        #
        # 发单按毛额 price × max_claims 冻结，结单该名额应从托管里扣出一
        # 个「整单价格」的额度：打手净额走 ORDER_PAYMENT，差额走
        # SERVICE_FEE_SETTLE 结转平台收入。两条流水合计才等于整单价格，
        # 不会重复扣减，也不会让服务费永久残留冻结余额。
        if await self._publisher_requires_escrow(order):
            escrow_held = await self._publisher_escrow_held(order)
            # 本次可动用的本单托管额度（历史残留/部分到账时可能小于 price；
            # 账务异常时 held 可能为负，统一收敛到 0）
            escrow_slice = max(
                min(_to_decimal(order.price), escrow_held), _ZERO
            )
            payout_actual = min(payout, escrow_slice)
            payment_tx = await wallet_service.pay_order_from_escrow(
                order, booster_id=booster_id, amount=payout_actual, note=note
            )
            if payment_tx is not None:
                actual = abs(_to_decimal(payment_tx.amount))
                # 本次整单额度里，扣掉实际付给打手的净额，剩余即服务费
                fee = max(escrow_slice - actual, _ZERO)
                if fee > _ZERO:
                    fee_tx = await wallet_service.settle_service_fee(
                        order,
                        booster_id=booster_id,
                        amount=fee,
                        note=note,
                    )
                    if fee_tx is not None:
                        settled_fee = abs(_to_decimal(fee_tx.amount))
                        # 费率按订单烙盘的百分数留痕（8.00 = 8%）
                        rate = (
                            resolve_service_fee_rate(order.service_fee_rate)
                            * Decimal("100")
                        ).quantize(Decimal("0.01"))
                        await platform_income_service.record_order_service_fee(
                            self._db,
                            order_id=order.id,
                            booster_id=booster_id,
                            amount=settled_fee,
                            rate=rate,
                        )
            else:
                # 返回 None = 该名额已打款过，或发布人冻结为 0：本次不记
                # 服务费。打手入账已在上方完成，冻结不足不阻断结算。
                logger.warning(
                    "Order %s has no servable escrow for booster %s "
                    "(held %s, payout %s); service fee skipped",
                    order.id,
                    booster_id,
                    escrow_held,
                    payout,
                )

        return payout

    async def settle_order_income(
        self,
        order: Order,
        payout_amount: Decimal | None = None,
        note: str | None = None,
        booster_id: int | None = None,
    ) -> None:
        """Settle an order's booster income when business rules allow it.

        Settlement is deliberately kept on the order service so every order
        completion path uses the same transaction and idempotent wallet logic.
        payout_amount 覆盖默认全额结算（审核部分到账时传入）。
        booster_id 指定结算的打手（名额制）；缺省沿用订单首抢打手。

        兼容路径（admin intervene 完结）：除打手入账外，同步处理炸单
        赔偿金全额返还（deduction=0）与发布人托管打款。
        """
        if booster_id is None:
            booster_id = order.booster_id
        if booster_id is None:
            return
        await self._settle_booster_funds(
            order,
            booster_id,
            payout_amount=payout_amount,
            note=note,
            deduction=_ZERO,
        )

    async def _settle_claim(
        self,
        order: Order,
        claim: OrderClaim,
        *,
        payout_amount: Decimal | None = None,
        note: str | None = None,
        deduction: Decimal | None = None,
    ) -> None:
        """Settle one claim's booster payout and mark the claim SETTLED."""
        await self._settle_booster_funds(
            order,
            claim.booster_id,
            payout_amount=payout_amount,
            note=note,
            deduction=deduction,
        )
        claim.status = ClaimLifecycleStatus.SETTLED
        claim.settled_at = datetime.now(timezone.utc)
        # autoflush=False：必须显式刷库，_auto_complete_if_done 的统计查询
        # 才能读到 SETTLED，否则订单永远停在 LOCKED。
        await self._db.flush()

    async def auto_settle_due_claim(self, order: Order, claim: OrderClaim) -> bool:
        """Auto-settle a due claim using its stored approval terms."""
        if claim.status != ClaimLifecycleStatus.DELIVERED:
            return False
        if order.status == OrderStatus.DISPUTED:
            return False
        if await self._has_pending_cancel_request(order_id=order.id, claim_id=claim.id):
            return False
        # 旧实现在这里对「订单没填 payout_delay_* 且档位也没给时长」的名额直接
        # return False（当时的语义是"两边都没承诺 → 永不自动结算，需人工审核"）。
        # 老板 2026-10-18 改为「发布不填到账时效 = 默认 3 天」后，该情形已由
        # DEFAULT_PAYOUT_DELAY_DAYS 兜底、到期时间恒定可算，这道拦截会让钱
        # 永远不到账（线上表现就是"还是没有"），故删除。
        # A held AFTER_APPROVAL claim must have a concrete review snapshot.
        # Older partial snapshot data is left untouched for manual recovery;
        # never recalculate an arbitrary payout at scheduler time.
        if (
            claim.settlement_mode_snapshot == SETTLEMENT_MODE_AFTER_APPROVAL
            and claim.approved_payout_amount is None
        ):
            return False
        payout_amount = claim.approved_payout_amount
        deduction = claim.approved_deduction if claim.approved_deduction is not None else _ZERO
        note = claim.approved_note or "到账时效自动结算"
        await self._settle_booster_funds(
            order,
            claim.booster_id,
            payout_amount=payout_amount,
            note=note,
            deduction=deduction,
        )
        claim.status = ClaimLifecycleStatus.SETTLED
        claim.settled_at = datetime.now(timezone.utc)
        await self._db.flush()
        await self._auto_complete_if_done(order)
        return True

    async def _auto_complete_if_done(self, order: Order) -> bool:
        """Auto-complete the order once every claim is settled and the quota
        is exhausted (or claiming was closed).

        Preserves the legacy service order_count increment on the transition
        into COMPLETED. Must be called with the order row locked.
        """
        if order.status == OrderStatus.COMPLETED:
            return False

        counts_result = await self._db.execute(
            select(OrderClaim.status, func.count(OrderClaim.id))
            .where(OrderClaim.order_id == order.id)
            .group_by(OrderClaim.status)
        )
        counts = {
            status_value: int(count or 0)
            for status_value, count in counts_result.all()
        }
        total_claims = sum(counts.values())
        if total_claims == 0:
            return False
        if counts.get(ClaimLifecycleStatus.CLAIMED, 0) or counts.get(
            ClaimLifecycleStatus.DELIVERED, 0
        ):
            return False

        if order.claimed_count >= order.max_claims or order.claim_status == ClaimStatus.CLOSED:
            order.status = OrderStatus.COMPLETED
            order.completed_at = datetime.now(timezone.utc)
            if order.service_id is not None:
                await self._db.execute(
                    update(BoosterService)
                    .where(BoosterService.id == order.service_id)
                    .values(order_count=BoosterService.order_count + 1)
                )
            return True
        return False

    async def _payout_cap(self, order: Order) -> Decimal:
        """Maximum allowed payout for one claim settlement."""
        price = Decimal(str(order.price))
        if order.price_max is not None:
            price = max(price, Decimal(str(order.price_max)))
        return price

    # ------------------------------------------------------------------
    # Publisher escrow release (close / cancel / delete / refund)
    # ------------------------------------------------------------------

    async def _publisher_escrow_held(self, order: Order) -> Decimal:
        """发布人在本订单当前持有的托管金额（按钱包流水动态聚合）。

        持有 = Σ托管（-Σ ESCROW_HOLD）- Σ已退回（Σ ESCROW_RELEASE）
        - Σ已打款（-Σ ORDER_PAYMENT）- Σ服务费结转（-Σ SERVICE_FEE_SETTLE）
        ；管理员发布的平台单没有托管流水，自然为 0。

        服务费结转必须计入，否则结单后会把已经结转给平台的钱仍算作
        「本单还持有」，导致多名额订单后续名额多扣/退款时多释。
        """
        result = await self._db.execute(
            select(
                WalletTransaction.type,
                func.coalesce(func.sum(WalletTransaction.amount), 0),
            )
            .where(
                WalletTransaction.order_id == order.id,
                WalletTransaction.type.in_((
                    WalletTransactionType.ESCROW_HOLD,
                    WalletTransactionType.ESCROW_RELEASE,
                    WalletTransactionType.ORDER_PAYMENT,
                    WalletTransactionType.SERVICE_FEE_SETTLE,
                )),
            )
            .group_by(WalletTransaction.type)
        )
        held = _ZERO
        for tx_type, total in result.all():
            total = _to_decimal(total)
            if tx_type == WalletTransactionType.ESCROW_HOLD:
                held -= total          # HOLD 为负数 → 增加持有
            elif tx_type == WalletTransactionType.ESCROW_RELEASE:
                held -= total          # RELEASE 为正数 → 减少持有
            else:                      # ORDER_PAYMENT / SERVICE_FEE_SETTLE
                held += total          # 均为负数 → 减少持有
        return held

    async def release_escrow(
        self, order: Order, requested: Decimal, reason: str
    ) -> Decimal:
        """把发布人托管中未接单名额的资金解冻回可用余额。

        实际释放 min(requested, held)，防超释；已接单未结算名额的钱
        保留到各自结算。返回实际解冻金额。
        """
        held = await self._publisher_escrow_held(order)
        actual = min(_to_decimal(requested), held)
        if actual <= _ZERO:
            return _ZERO
        wallet_service = get_wallet_service(self._db)
        wallet = await wallet_service.get_or_create_wallet(order.user_id)
        transaction = await wallet_service.release_escrow(
            wallet,
            amount=actual,
            order_id=order.id,
            remark=f"订单 #{order.id} {reason}",
        )
        if transaction is None:
            return _ZERO
        return _to_decimal(transaction.amount)

    async def release_all_escrow(self, order: Order, reason: str) -> Decimal:
        """释放发布人在本订单当前持有的全部托管（取消/删除/退款场景）。"""
        held = await self._publisher_escrow_held(order)
        return await self.release_escrow(order, requested=held, reason=reason)

    async def pause_order_settlement(self, order: Order) -> None:
        """暂停该单进行中名额的到账倒计时（取消协商挂起/订单争议期间）。

        调度器只结算 settlement_paused=False 的 DELIVERED 名额，因此暂停后
        即使 settlement_due_at 到期也不会自动打款。只影响当前
        CLAIMED/DELIVERED 的名额；SETTLED/CANCELLED 名额不参与计时，无需处理。
        """
        claims_result = await self._db.execute(
            select(OrderClaim)
            .where(
                OrderClaim.order_id == order.id,
                OrderClaim.status.in_(
                    (ClaimLifecycleStatus.CLAIMED, ClaimLifecycleStatus.DELIVERED)
                ),
            )
            .with_for_update()
        )
        for claim in claims_result.scalars().all():
            claim.settlement_paused = True
        await self._db.flush()

    async def resume_order_settlement(self, order: Order) -> None:
        """恢复该单进行中名额的到账倒计时（取消协商处理完/争议撤销后）。"""
        claims_result = await self._db.execute(
            select(OrderClaim)
            .where(
                OrderClaim.order_id == order.id,
                OrderClaim.status.in_(
                    (ClaimLifecycleStatus.CLAIMED, ClaimLifecycleStatus.DELIVERED)
                ),
            )
            .with_for_update()
        )
        for claim in claims_result.scalars().all():
            claim.settlement_paused = False
        await self._db.flush()

    async def reset_delivery_submission(
        self, claim: OrderClaim, order: Order, reason: str
    ) -> None:
        """清空一次交付提交，让打手重新结单。

        审核驳回、取消协商被拒绝、争议撤销三条路径共用：名额回到 CLAIMED、
        交付物与审核/计时快照全部清空（原 review_claim 驳回块漏清 approved_at，
        已一并补上），订单级交付字段同步清空，且兼容旧单名额制之前的
        DELIVERED 聚合状态回退到 LOCKED。
        """
        claim.status = ClaimLifecycleStatus.CLAIMED
        claim.delivery_attachments = None
        claim.delivery_note = None
        claim.delivered_at = None
        claim.delivery_rejection_reason = reason[:500]
        claim.delivery_rejected_at = datetime.now(timezone.utc)
        claim.approved_payout_amount = None
        claim.approved_deduction = None
        claim.approved_note = None
        claim.settlement_mode_snapshot = None
        claim.settle_hours_snapshot = None
        claim.settlement_due_at = None
        # 审核通过时间必须一起清：留着会让重置后的名额仍带「已审核通过」
        # 标记，调度器与 review_claim 的 approved_at 判定都会误判。
        claim.approved_at = None
        if order.booster_id == claim.booster_id:
            order.delivery_attachments = None
            order.delivery_note = None
        # Compatibility with legacy single-claim orders whose aggregate
        # order status was DELIVERED; the booster must be able to redeliver.
        if order.status == OrderStatus.DELIVERED:
            order.status = OrderStatus.LOCKED
        await self._db.flush()

    async def review_claim(
        self,
        order_id: int,
        claim_id: int,
        reviewer: User,
        action: str = "approve",
        payout_amount: Decimal | None = None,
        note: str | None = None,
        deduction: Decimal | None = None,
        rejection_reason: str | None = None,
    ) -> dict[str, Any]:
        """
        The order publisher or an admin approves or rejects one booster's
        delivered claim (名额审核).

        Settles the payout for that booster only; the order auto-completes
        when all claims are settled and the quota is exhausted. Returns the
        updated claim in the API contract shape.

        deduction 为炸单赔偿扣除金额（0 ~ compensation_amount，缺省 0）：
        扣除部分 COMPENSATION_DEDUCT 不返还打手，剩余部分解冻回补。
        """
        # 审核权：发单用户审核自己的单（人人可发单模式），管理员兜底
        if action not in ("approve", "reject"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="不支持的审核操作",
            )

        locked_result = await self._db.execute(
            select(Order).where(Order.id == order_id).with_for_update()
        )
        order = locked_result.scalar_one_or_none()
        if order is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="订单不存在",
            )
        if reviewer.role != UserRole.ADMIN and order.user_id != reviewer.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="只有订单发布人或管理员才能审核交付记录",
            )
        if order.status == OrderStatus.DISPUTED and reviewer.role != UserRole.ADMIN:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="订单正在等待管理员裁决，暂不能审核交付记录",
            )

        claim_result = await self._db.execute(
            select(OrderClaim)
            .where(OrderClaim.id == claim_id, OrderClaim.order_id == order.id)
            .with_for_update()
        )
        claim = claim_result.scalar_one_or_none()
        if claim is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="交付记录不存在",
            )
        if await self._has_pending_cancel_request(order_id=order.id, claim_id=claim.id):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="该名额有待处理的取消协商，请先由对方同意或拒绝",
            )
        if claim.status != ClaimLifecycleStatus.DELIVERED:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="该记录不在待审核状态",
            )
        if claim.approved_at is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="该记录已审核通过，等待自动结算",
            )
        if claim.settled_at is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="该记录已结算，不能驳回",
            )

        if action == "reject":
            reason = (rejection_reason or "").strip()
            if len(reason) < 3:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="驳回原因至少需要 3 个字符",
                )
            # Clear only the rejected submission. Old proof files are removed
            # after commit so the booster can upload a fresh set safely.
            rejected_attachment_urls = [
                str(item.get("url"))
                for item in (claim.delivery_attachments or [])
                if isinstance(item, dict) and item.get("url")
            ]
            await self.reset_delivery_submission(claim, order, reason)

            await self._db.refresh(claim)
            result = await self._claim_view_with_user(claim, order)
            result["_rejected_attachment_urls"] = rejected_attachment_urls
            return result

        # 发布人自审固定结账金额（老板 2026-10-12 口径：审核时不能调节结单
        # 多少钱，只能固定结账钱）：非管理员审核一律忽略客户端传来的
        # 金额/扣除/备注，按「订单报酬-服务费」的固定净额结算；管理员兜底
        # 路径（派单台）仍可逐笔调节。
        if reviewer.role != UserRole.ADMIN:
            payout_amount = None
            deduction = None
            note = None

        if payout_amount is not None:
            cap = await self._payout_cap(order)
            if payout_amount > cap:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"到账金额不能超过订单报酬 {cap}",
                )

        # 炸单赔偿扣除校验
        compensation = _to_decimal(order.compensation_amount)
        if deduction is not None:
            deduct = _to_decimal(deduction)
            if compensation <= _ZERO:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="该订单未设置炸单赔偿金，不能扣除",
                )
            if deduct < _ZERO or deduct > compensation:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"炸单赔偿扣除金额需在 0 ~ {compensation} 之间",
                )

        # AFTER_APPROVAL stores the review payout terms and starts the timer.
        # A later deposit upgrade may shorten the timer, but must not change
        # the concrete net payout or deduction approved by the reviewer.
        if await self._holds_after_approval(claim):
            approved_at = datetime.now(timezone.utc)
            claim.approved_at = approved_at
            claim.approved_payout_amount = calculate_order_income(
                order, payout_amount
            )
            claim.approved_deduction = _to_decimal(deduction) if deduction is not None else _ZERO
            claim.approved_note = note.strip() if note and note.strip() else None
            claim.settlement_due_at = approved_at + timedelta(
                hours=max(int(claim.settle_hours_snapshot or 0), 0)
            )
            await self._db.flush()
            await self._db.refresh(claim)
            logger.info(
                "Order %s claim %s approved by user %s, payout held until %s",
                order_id,
                claim_id,
                reviewer.id,
                claim.settlement_due_at,
            )
            return await self._claim_view_with_user(claim, order)

        await self._settle_claim(
            order,
            claim,
            payout_amount=payout_amount,
            note=note,
            deduction=deduction,
        )
        await self._auto_complete_if_done(order)

        await self._db.flush()
        await self._db.refresh(order)
        await self._db.refresh(claim)

        logger.info(
            f"Order {order_id} claim {claim_id} reviewed (approve) by user {reviewer.id}"
        )

        return await self._claim_view_with_user(claim, order)

    async def confirm_order(
        self,
        order_id: int,
        user: User,
        payout_amount: Decimal | None = None,
        note: str | None = None,
    ) -> Order:
        """
        Boss confirms order completion (compat endpoint).

        Settles every DELIVERED claim of the order at full price (or the
        single claim with amount/note when provided), then runs the
        auto-completion check. Order-level delivery fields are no longer
        written; delivery lives on each claim.

        Args:
            order_id: int - Order ID to confirm.
            user: User confirming (must be order owner or admin).
            payout_amount: Decimal | None - 部分到账金额；缺省按订单全额结算。
            note: str | None - 打款备注，随钱包流水留存。

        Returns:
            Updated Order instance.
        """
        locked_result = await self._db.execute(
            select(Order).where(Order.id == order_id).with_for_update()
        )
        order = locked_result.scalar_one_or_none()
        if order is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="订单不存在",
            )

        if order.status not in (OrderStatus.PENDING, OrderStatus.LOCKED, OrderStatus.DELIVERED):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="订单当前状态不允许确认完成",
            )

        if user.role != UserRole.ADMIN and order.user_id != user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="只有下单用户才能确认完成",
            )
        if await self._has_pending_cancel_request(order_id=order.id):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="该订单有待处理的取消协商，请先完成协商后再确认",
            )

        delivered_result = await self._db.execute(
            select(OrderClaim)
            .where(
                OrderClaim.order_id == order.id,
                OrderClaim.status == ClaimLifecycleStatus.DELIVERED,
            )
            .order_by(OrderClaim.id.asc())
            .with_for_update()
        )
        delivered_claims = list(delivered_result.scalars().all())

        if not delivered_claims:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="该订单没有待审核的交付记录",
            )

        # A claim snapped to AFTER_APPROVAL must first go through the review
        # path. The compatibility endpoint must never turn an unapproved hold
        # into an immediate payout.
        if any(
            claim.settlement_mode_snapshot == SETTLEMENT_MODE_AFTER_APPROVAL
            and claim.approved_at is None
            for claim in delivered_claims
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="该订单存在待审核的通过后结算记录，请先逐个审核",
            )
        # Claims approved by an older snapshot implementation may have an
        # approved_at but no concrete approved amount. Reject compatibility
        # confirmation rather than silently recalculating a different payout.
        if any(
            claim.settlement_mode_snapshot == SETTLEMENT_MODE_AFTER_APPROVAL
            and claim.approved_at is not None
            and claim.approved_payout_amount is None
            for claim in delivered_claims
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="该记录缺少已审核的到账金额，请逐个重新审核",
            )

        # An approved AFTER_APPROVAL claim has immutable review terms and a
        # fixed due time.  /confirm is a compatibility endpoint, not a way to
        # bypass that hold; reject early confirmations rather than settling it.
        now = datetime.now(timezone.utc)
        approved_claims = [
            claim
            for claim in delivered_claims
            if (
                claim.settlement_mode_snapshot == SETTLEMENT_MODE_AFTER_APPROVAL
                and claim.approved_at is not None
            )
        ]
        for claim in approved_claims:
            if claim.settlement_due_at is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="该记录缺少固定结算时间，请逐个重新审核",
                )
            due_at = claim.settlement_due_at
            if due_at.tzinfo is None:
                due_at = due_at.replace(tzinfo=timezone.utc)
            else:
                due_at = due_at.astimezone(timezone.utc)
            if now < due_at:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="该记录尚未到固定结算时间，请等待自动结算",
                )

        if payout_amount is not None:
            # Stored AFTER_APPROVAL claims ignore compatibility payload
            # overrides; only non-snapshot claims may use the old argument.
            if len(delivered_claims) - len(approved_claims) > 1:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="存在多个待审核记录，请逐个审核",
                )
            cap = await self._payout_cap(order)
            if delivered_claims and len(delivered_claims) > len(approved_claims) and payout_amount > cap:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"到账金额不能超过订单报酬 {cap}",
                )

        for claim in delivered_claims:
            # An already approved AFTER_APPROVAL claim has immutable review
            # terms. Ignore compatibility payload overrides for that claim and
            # settle with the stored amount, deduction, and note.
            if (
                claim.settlement_mode_snapshot == SETTLEMENT_MODE_AFTER_APPROVAL
                and claim.approved_at is not None
            ):
                claim_payout = claim.approved_payout_amount
                claim_deduction = claim.approved_deduction
                claim_note = claim.approved_note
            else:
                claim_payout = payout_amount
                claim_deduction = None
                claim_note = note
            await self._settle_claim(
                order,
                claim,
                payout_amount=claim_payout,
                note=claim_note,
                deduction=claim_deduction,
            )

        await self._auto_complete_if_done(order)

        await self._db.flush()
        await self._db.refresh(order)

        logger.info(f"Order {order_id} confirmed by user {user.id}")

        return order

    async def cancel_order(
        self,
        order_id: int,
        user: User,
    ) -> Order:
        """
        Cancel an order.

        Args:
            order_id: Order ID to cancel.
            user: User cancelling the order.

        Returns:
            Updated Order instance.

        Raises:
            HTTPException: If order cannot be cancelled.
        """
        result = await self._db.execute(
            select(Order)
            .options(
                selectinload(Order.user),
                selectinload(Order.booster),
            )
            .where(Order.id == order_id)
            .with_for_update()
        )
        order = result.scalar_one_or_none()
        if order is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="订单不存在",
            )

        # Only pending orders can be cancelled by users
        if order.status not in (OrderStatus.PENDING, OrderStatus.LOCKED):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="订单状态不允许取消",
            )

        # Access control
        if user.role != UserRole.ADMIN:
            if order.user_id != user.id:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="只有订单创建者才能取消订单",
                )
            if order.status == OrderStatus.LOCKED:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="订单已被接取，请联系客服处理",
                )

        return await self._cancel_order_locked(order, reason="订单取消，托管解冻")

    async def cancel_order_by_admin(
        self,
        order_id: int,
        reason: str | None = None,
    ) -> Order:
        """Cancel an order through the admin intervention workflow.

        Intervention cancellation is allowed regardless of the current order
        status, but uses the same claim and wallet cleanup as normal
        cancellation. The cleanup is deliberately idempotent so retrying an
        intervention cannot release a hold or escrow balance twice.
        """
        result = await self._db.execute(
            select(Order)
            .options(
                selectinload(Order.user),
                selectinload(Order.booster),
            )
            .where(Order.id == order_id)
            .with_for_update()
        )
        order = result.scalar_one_or_none()
        if order is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="订单不存在",
            )

        if reason and order.status != OrderStatus.CANCELLED:
            order.notes = f"[ADMIN] {reason}" + (
                f"\n{order.notes}" if order.notes else ""
            )
        return await self._cancel_order_locked(order, reason="订单取消，托管解冻")

    async def _has_pending_cancel_request(
        self, *, order_id: int, claim_id: int | None = None
    ) -> bool:
        query = select(OrderCancelRequest.id).where(
            OrderCancelRequest.order_id == order_id,
            OrderCancelRequest.status == OrderCancelRequestStatus.PENDING,
        )
        if claim_id is not None:
            query = query.where(OrderCancelRequest.claim_id == claim_id)
        result = await self._db.execute(query.limit(1))
        return result.scalar_one_or_none() is not None

    async def _cancel_compensation_collectible(
        self,
        wallet_service,
        wallet: Wallet,
        *,
        order_id: int,
        booster_id: int,
    ) -> Decimal:
        """取消协商里该打手可扣出的款项合计（发起提议与同意裁决共用）。

        顺序（老板 2026-10-07 口径）：该名额仍在冻结的炸单赔偿金 →
        钱包可用余额 → 保证金。无押金打手的保证金为 0，但冻结赔付与
        可用余额照样可扣，不能再出现「没有保证金就无法参与取消赔偿」。
        """
        frozen_hold = await wallet_service.outstanding_compensation_hold(
            wallet, order_id=order_id, booster_id=booster_id
        )
        return (
            frozen_hold
            + _to_decimal(wallet.available_balance)
            + _to_decimal(wallet.deposit_balance)
        ).quantize(_ZERO)

    async def _cancel_compensation_collectible_batch(
        self,
        wallet: Wallet,
        *,
        booster_id: int,
        order_ids: list[int],
    ) -> dict[int, Decimal]:
        """批量版 _cancel_compensation_collectible：一条流水查询算多个订单。

        冻结赔付口径与 wallet_service._outstanding_compensation_hold 完全
        一致（DEPOSIT_HOLD/DEPOSIT_RELEASE/COMPENSATION_DEDUCT/
        CANCEL_COMPENSATION_DEDUCT 四个作用域流水按订单聚合），只是把
        per-order 查询合并为 group by order_id，供「我的报名」等列表路径
        避免 N+1。没有流水的订单返回 0 + 可用余额 + 保证金。
        """
        return await self._cancel_compensation_collectible_batch_values(
            wallet_id=wallet.id,
            available_balance=_to_decimal(wallet.available_balance),
            deposit_balance=_to_decimal(wallet.deposit_balance),
            booster_id=booster_id,
            order_ids=order_ids,
        )

    async def _cancel_compensation_collectible_batch_values(
        self,
        *,
        wallet_id: int,
        available_balance: Decimal,
        deposit_balance: Decimal,
        booster_id: int,
        order_ids: list[int],
    ) -> dict[int, Decimal]:
        """批量可扣款项（标量入参版）：复用同一条 group by order_id 聚合。

        与 ``_cancel_compensation_collectible_batch`` 同口径，但钱包只以
        (id, 可用余额, 保证金) 标量传入，不加载 Wallet 实体，避免触发
        Wallet.transactions 的 selectin 额外往返。
        """
        if not order_ids:
            return {}
        result = await self._db.execute(
            select(
                WalletTransaction.order_id,
                WalletTransaction.type,
                func.coalesce(func.sum(WalletTransaction.amount), 0),
            )
            .where(
                WalletTransaction.wallet_id == wallet_id,
                WalletTransaction.booster_id == booster_id,
                WalletTransaction.order_id.in_(order_ids),
                WalletTransaction.type.in_(
                    (
                        WalletTransactionType.DEPOSIT_HOLD,
                        WalletTransactionType.DEPOSIT_RELEASE,
                        WalletTransactionType.COMPENSATION_DEDUCT,
                        # 取消协商的赔偿扣除同样消耗该名额的冻结赔付。
                        WalletTransactionType.CANCEL_COMPENSATION_DEDUCT,
                    )
                ),
            )
            .group_by(WalletTransaction.order_id, WalletTransaction.type)
        )
        holds: dict[int, Decimal] = {}
        deductions: dict[int, Decimal] = {}
        for order_id, tx_type, total in result.all():
            if order_id is None:
                continue
            total = _to_decimal(total)
            if tx_type == WalletTransactionType.DEPOSIT_HOLD:
                holds[order_id] = holds.get(order_id, _ZERO) + max(-total, _ZERO)
            elif tx_type == WalletTransactionType.DEPOSIT_RELEASE:
                holds[order_id] = holds.get(order_id, _ZERO) - max(total, _ZERO)
            else:
                deductions[order_id] = (
                    deductions.get(order_id, _ZERO) + max(-total, _ZERO)
                )
        base = _to_decimal(available_balance) + _to_decimal(deposit_balance)
        return {
            order_id: (
                max(
                    holds.get(order_id, _ZERO) - deductions.get(order_id, _ZERO),
                    _ZERO,
                )
                + base
            ).quantize(_ZERO)
            for order_id in order_ids
        }

    async def _cancel_compensation_collectible_batch_for_order(
        self,
        *,
        wallet_by_booster: dict[int, Wallet],
        order_id: int,
        booster_ids: list[int],
    ) -> dict[int, Decimal]:
        """报名名单批量版：一条流水查询算「同一订单、多个打手」的可扣款项。

        口径与 ``_cancel_compensation_collectible`` 相同（同一冻结赔付流水
        按 (booster, order) 聚合），取代 list_order_claims 里每名额一次
        查询的 N+1，与「我的报名」的批量版互为对称。
        """
        if not booster_ids:
            return {}
        wallet_ids = [
            wallet_by_booster[bid].id for bid in booster_ids if bid in wallet_by_booster
        ]
        if not wallet_ids:
            return {}
        result = await self._db.execute(
            select(
                WalletTransaction.booster_id,
                WalletTransaction.type,
                func.coalesce(func.sum(WalletTransaction.amount), 0),
            )
            .where(
                WalletTransaction.wallet_id.in_(wallet_ids),
                WalletTransaction.booster_id.in_(booster_ids),
                WalletTransaction.order_id == order_id,
                WalletTransaction.type.in_(
                    (
                        WalletTransactionType.DEPOSIT_HOLD,
                        WalletTransactionType.DEPOSIT_RELEASE,
                        WalletTransactionType.COMPENSATION_DEDUCT,
                        WalletTransactionType.CANCEL_COMPENSATION_DEDUCT,
                    )
                ),
            )
            .group_by(WalletTransaction.booster_id, WalletTransaction.type)
        )
        holds: dict[int, Decimal] = {}
        deductions: dict[int, Decimal] = {}
        for booster_id, tx_type, total in result.all():
            if booster_id is None:
                continue
            total = _to_decimal(total)
            if tx_type == WalletTransactionType.DEPOSIT_HOLD:
                holds[booster_id] = holds.get(booster_id, _ZERO) + max(-total, _ZERO)
            elif tx_type == WalletTransactionType.DEPOSIT_RELEASE:
                holds[booster_id] = holds.get(booster_id, _ZERO) - max(total, _ZERO)
            else:
                deductions[booster_id] = (
                    deductions.get(booster_id, _ZERO) + max(-total, _ZERO)
                )
        result_map: dict[int, Decimal] = {}
        for booster_id in booster_ids:
            wallet = wallet_by_booster.get(booster_id)
            if wallet is None:
                result_map[booster_id] = _ZERO
                continue
            base = _to_decimal(wallet.available_balance) + _to_decimal(
                wallet.deposit_balance
            )
            result_map[booster_id] = (
                max(
                    holds.get(booster_id, _ZERO) - deductions.get(booster_id, _ZERO),
                    _ZERO,
                )
                + base
            ).quantize(_ZERO)
        return result_map


    async def pending_cancel_order_ids(self, order_ids: list[int]) -> set[int]:
        """返回这批订单中仍存在待处理取消协商的订单 ID 集合。

        列表/详情接口据此给前端打「申请取消中」标记：取消申请挂起期间
        订单仍显示进行中会让老板以为没起作用（2026-10-07 反馈）。
        """
        if not order_ids:
            return set()
        # list_orders 已把本页的挂起标记并入分页 SELECT 顺带取回；请求内命中
        # 同一订单集合时直接复用，省掉一次独立往返（集合不同则回退查询，绝不串请求）。
        cache = self._db.info.get("_gb_pending_cancel")
        if cache is not None and cache[0] == frozenset(order_ids):
            return set(cache[1])
        result = await self._db.execute(
            select(OrderCancelRequest.order_id)
            .where(
                OrderCancelRequest.order_id.in_(order_ids),
                OrderCancelRequest.status == OrderCancelRequestStatus.PENDING,
            )
            .distinct()
        )
        return {row[0] for row in result.all()}

    async def pending_after_sale_order_ids(self, order_ids: list[int]) -> set[int]:
        """返回这批订单中仍存在待处理售后申请的订单 ID 集合。

        列表/详情接口据此打「售后处理中」标记：售后期间打手禁止提现，
        前端把「售后」按钮切为禁用态，避免同一订单重复发起。
        """
        if not order_ids:
            return set()
        cache = self._db.info.get("_gb_pending_after_sale")
        if cache is not None and cache[0] == frozenset(order_ids):
            return set(cache[1])
        result = await self._db.execute(
            select(OrderAfterSale.order_id)
            .where(
                OrderAfterSale.order_id.in_(order_ids),
                OrderAfterSale.status == AfterSaleStatus.PENDING,
            )
            .distinct()
        )
        return {row[0] for row in result.all()}

    async def list_cancel_requests(self, order_id: int, user: User) -> list[dict[str, Any]]:
        """List cancellation negotiation records visible to this order participant."""
        order = await self.get_order_by_id(order_id, user)
        requester = aliased(User)
        recipient = aliased(User)
        booster = aliased(User)
        query = (
            select(
                OrderCancelRequest,
                OrderClaim.booster_id,
                requester.username,
                recipient.username,
                booster.username,
            )
            .join(OrderClaim, OrderClaim.id == OrderCancelRequest.claim_id)
            .join(requester, requester.id == OrderCancelRequest.requester_id)
            .join(recipient, recipient.id == OrderCancelRequest.recipient_id)
            .join(booster, booster.id == OrderClaim.booster_id)
            .where(OrderCancelRequest.order_id == order_id)
        )
        if user.role != UserRole.ADMIN and user.id != order.user_id:
            own_claim_ids = await self._db.execute(
                select(OrderClaim.id).where(
                    OrderClaim.order_id == order_id,
                    OrderClaim.booster_id == user.id,
                )
            )
            ids = list(own_claim_ids.scalars().all())
            if not ids:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="只有订单参与方可以查看取消协商",
                )
            query = query.where(OrderCancelRequest.claim_id.in_(ids))
        query = query.order_by(OrderCancelRequest.created_at.desc(), OrderCancelRequest.id.desc())
        rows = (await self._db.execute(query)).all()
        return [
            {
                "id": request.id,
                "order_id": request.order_id,
                "claim_id": request.claim_id,
                "requester_id": request.requester_id,
                "recipient_id": request.recipient_id,
                "requester_role": request.requester_role,
                "requester_name": requester_name,
                "recipient_name": recipient_name,
                "booster_id": booster_id,
                "booster_username": booster_name,
                "reason": request.reason,
                "compensation_amount": request.compensation_amount,
                "status": self._enum_value(request.status),
                "decision_reason": request.decision_reason,
                "created_at": request.created_at,
                "resolved_at": request.resolved_at,
            }
            for request, booster_id, requester_name, recipient_name, booster_name in rows
        ]

    async def create_cancel_request(
        self,
        order_id: int,
        user: User,
        *,
        claim_id: int,
        reason: str,
        compensation_amount: Decimal,
    ) -> OrderCancelRequest:
        """Create a pending cancellation proposal for exactly one active claim."""
        order_result = await self._db.execute(
            select(Order).where(Order.id == order_id).with_for_update()
        )
        order = order_result.scalar_one_or_none()
        if order is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="订单不存在")
        if order.status not in (OrderStatus.LOCKED, OrderStatus.DELIVERED):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="仅进行中或待确认订单可以申请协商取消",
            )

        claim_result = await self._db.execute(
            select(OrderClaim)
            .where(OrderClaim.id == claim_id, OrderClaim.order_id == order.id)
            .with_for_update()
        )
        claim = claim_result.scalar_one_or_none()
        if claim is None or claim.status not in (
            ClaimLifecycleStatus.CLAIMED,
            ClaimLifecycleStatus.DELIVERED,
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="该接单名额已结束，不能申请取消",
            )

        reason_text = (reason or "").strip()
        if len(reason_text) < 3:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="取消原因至少 3 个字",
            )
        amount = _to_decimal(compensation_amount).quantize(_ZERO)
        if amount < _ZERO:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="赔偿金额不能为负数",
            )

        if user.id == order.user_id:
            requester_role = "PUBLISHER"
            recipient_id = claim.booster_id
        elif user.id == claim.booster_id and user.role != UserRole.ADMIN:
            requester_role = "BOOSTER"
            recipient_id = order.user_id
        else:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="只有发单员或该名额打手可以发起取消协商",
            )

        pending_result = await self._db.execute(
            select(OrderCancelRequest.id)
            .where(
                OrderCancelRequest.claim_id == claim.id,
                OrderCancelRequest.status == OrderCancelRequestStatus.PENDING,
            )
            .with_for_update()
            .limit(1)
        )
        if pending_result.scalar_one_or_none() is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="该接单名额已有待处理的取消申请",
            )

        wallet_service = get_wallet_service(self._db)
        booster_wallet = await wallet_service.get_or_create_wallet(claim.booster_id)
        booster_wallet = await wallet_service._lock_wallet(booster_wallet.id)
        # 可扣款项 = 该名额仍在冻结的炸单赔偿金 + 可用余额 + 保证金。
        # 老板 2026-10-07：无押金打手没有保证金可扣，但不能因此无法参与
        # 取消赔偿；接单时冻结的赔付、钱包余额都应可扣。
        collectible = await self._cancel_compensation_collectible(
            wallet_service,
            booster_wallet,
            order_id=order.id,
            booster_id=claim.booster_id,
        )
        if amount > collectible:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"接单人可扣款项不足（冻结赔付+可用余额+保证金最高 ¥{collectible}）",
            )

        request = OrderCancelRequest(
            order_id=order.id,
            claim_id=claim.id,
            requester_id=user.id,
            recipient_id=recipient_id,
            requester_role=requester_role,
            reason=reason_text[:500],
            compensation_amount=amount,
            status=OrderCancelRequestStatus.PENDING,
        )
        self._db.add(request)
        await self._db.flush()
        await self._db.refresh(request)
        # 协商挂起期间暂停该单名额的到账倒计时，避免老板以为「申请取消中」
        # 单子还在走自动结算；对方同意/拒绝后再恢复。
        await self.pause_order_settlement(order)
        logger.info(
            "Order %s claim %s cancellation requested by %s",
            order.id,
            claim.id,
            user.id,
        )
        return request

    async def decide_cancel_request(
        self,
        order_id: int,
        request_id: int,
        user: User,
        *,
        action: str,
        decision_reason: str | None = None,
    ) -> OrderCancelRequest:
        """Only the request recipient may accept/reject; approval cancels one claim."""
        order_result = await self._db.execute(
            select(Order).where(Order.id == order_id).with_for_update()
        )
        order = order_result.scalar_one_or_none()
        if order is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="订单不存在")

        request_result = await self._db.execute(
            select(OrderCancelRequest)
            .where(
                OrderCancelRequest.id == request_id,
                OrderCancelRequest.order_id == order_id,
            )
            .with_for_update()
        )
        request = request_result.scalar_one_or_none()
        if request is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="取消申请不存在")
        if user.id != request.recipient_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="只有申请的对方可以同意或拒绝",
            )
        if request.status != OrderCancelRequestStatus.PENDING:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="该取消申请已处理",
            )
        if action not in ("approve", "reject"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="操作仅支持 approve 或 reject",
            )

        claim_result = await self._db.execute(
            select(OrderClaim)
            .where(OrderClaim.id == request.claim_id, OrderClaim.order_id == order_id)
            .with_for_update()
        )
        claim = claim_result.scalar_one_or_none()
        now = datetime.now(timezone.utc)
        decision_note = (decision_reason or "").strip()[:500] or None

        if action == "reject":
            request.status = OrderCancelRequestStatus.REJECTED
            request.decision_reason = decision_note
            request.resolved_at = now
            # 协商期间打手又提交了结单：拒绝后该提交作废，需重新结单
            # （名额回 CLAIMED、订单回 LOCKED、计时快照清空）。
            if claim is not None and claim.status == ClaimLifecycleStatus.DELIVERED:
                await self.reset_delivery_submission(
                    claim, order, "取消协商被拒绝，请重新提交结单"
                )
            # 协商结束：恢复该单名额的到账倒计时。
            await self.resume_order_settlement(order)
            await self._db.flush()
            await self._db.refresh(request)
            return request

        if (
            order.status not in (OrderStatus.LOCKED, OrderStatus.DELIVERED)
            or claim is None
            or claim.status not in (ClaimLifecycleStatus.CLAIMED, ClaimLifecycleStatus.DELIVERED)
        ):
            request.status = OrderCancelRequestStatus.CANCELLED
            request.decision_reason = "订单或接单名额状态已变化，申请已关闭"
            request.resolved_at = now
            # 协商已收口：恢复该单其余名额的到账倒计时。
            await self.resume_order_settlement(order)
            await self._db.flush()
            await self._db.refresh(request)
            return request

        amount = _to_decimal(request.compensation_amount).quantize(_ZERO)
        wallet_service = get_wallet_service(self._db)
        booster_wallet = await wallet_service.get_or_create_wallet(claim.booster_id)
        booster_wallet = await wallet_service._lock_wallet(booster_wallet.id)
        collectible = await self._cancel_compensation_collectible(
            wallet_service,
            booster_wallet,
            order_id=order.id,
            booster_id=claim.booster_id,
        )
        if amount > collectible:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="接单人可扣款项已不足以履行该赔偿金额（冻结赔付+可用余额+保证金不足），请拒绝并重新协商",
            )

        # Accepted requests only cancel the selected slot.  The agreed
        # compensation is taken from the booster in the order
        # 冻结赔付 → 可用余额 → 保证金 and credited to the publisher at the
        # same amount; any remaining scoped hold is released back.  Other
        # boosters and claims are untouched.
        if amount > _ZERO:
            actual = await wallet_service.consume_cancel_compensation(
                booster_wallet,
                amount=amount,
                order_id=order.id,
                booster_id=claim.booster_id,
                note=f"双方同意取消名额：{request.reason[:200]}",
            )
            if actual > _ZERO:
                publisher_wallet = await wallet_service.get_or_create_wallet(
                    order.user_id
                )
                await wallet_service.credit(
                    publisher_wallet,
                    amount=actual,
                    tx_type=WalletTransactionType.CANCEL_COMPENSATION_IN,
                    order_id=order.id,
                    booster_id=claim.booster_id,
                    remark=f"取消名额赔偿入账（打手 #{claim.booster_id}）",
                )
        # 未纳入赔偿的剩余冻结赔付原样解冻，归还打手可用余额（无剩余时为 no-op）。
        await wallet_service.release_all_compensation_hold(
            booster_wallet,
            order_id=order.id,
            booster_id=claim.booster_id,
            note="取消协商同意，剩余赔偿金解冻",
        )

        await self.release_escrow(
            order,
            requested=_to_decimal(order.price),
            reason="取消名额，托管退回",
        )
        claim.status = ClaimLifecycleStatus.CANCELLED
        claim.approved_at = None
        claim.approved_payout_amount = None
        claim.approved_deduction = amount if amount > _ZERO else None
        claim.approved_note = request.reason[:500]
        claim.settlement_mode_snapshot = None
        claim.settle_hours_snapshot = None
        claim.settlement_due_at = None
        if int(order.max_claims or 1) <= 1:
            order.status = OrderStatus.CANCELLED
            order.cancelled_at = order.cancelled_at or now
            order.claim_status = ClaimStatus.CLOSED
        else:
            order.claimed_count = max(int(order.claimed_count or 0) - 1, 0)
            if order.deadline is not None:
                deadline = order.deadline
                if deadline.tzinfo is None:
                    deadline = deadline.replace(tzinfo=timezone.utc)
                if deadline <= now:
                    order.claim_status = ClaimStatus.CLOSED
            if order.claim_status == ClaimStatus.FULL:
                order.claim_status = ClaimStatus.OPEN
            if order.status == OrderStatus.DELIVERED:
                order.status = OrderStatus.LOCKED
            remaining_result = await self._db.execute(
                select(func.count(OrderClaim.id)).where(
                    OrderClaim.order_id == order.id,
                    OrderClaim.status.in_(
                        (ClaimLifecycleStatus.CLAIMED, ClaimLifecycleStatus.DELIVERED)
                    ),
                )
            )
            remaining_active = int(remaining_result.scalar() or 0)
            if remaining_active == 0 and order.claim_status == ClaimStatus.CLOSED:
                settled_result = await self._db.execute(
                    select(func.count(OrderClaim.id)).where(
                        OrderClaim.order_id == order.id,
                        OrderClaim.status == ClaimLifecycleStatus.SETTLED,
                    )
                )
                if int(settled_result.scalar() or 0) > 0:
                    order.status = OrderStatus.COMPLETED
                    order.completed_at = now
                else:
                    order.status = OrderStatus.CANCELLED
                    order.cancelled_at = order.cancelled_at or now
            elif order.status not in (OrderStatus.CANCELLED, OrderStatus.COMPLETED):
                order.status = OrderStatus.LOCKED

        request.status = OrderCancelRequestStatus.APPROVED
        request.decision_reason = decision_note
        request.resolved_at = now
        # 名额已取消、协商收口：恢复该单其余名额的到账倒计时。
        await self.resume_order_settlement(order)
        await self._db.flush()
        await self._db.refresh(request)
        await self._db.refresh(order)
        logger.info(
            "Cancel request %s accepted for order %s claim %s by user %s",
            request.id,
            order.id,
            claim.id,
            user.id,
        )
        return request

    async def _cancel_order_locked(self, order: Order, *, reason: str) -> Order:
        """Apply cancellation cleanup to an order already locked by caller."""
        # Lock active claims plus CANCELLED claims.  The latter is important
        # for repairing rows left by older cancellation code: their scoped
        # DEPOSIT_HOLD can remain even though the lifecycle is already closed.
        claims_result = await self._db.execute(
            select(OrderClaim)
            .where(
                OrderClaim.order_id == order.id,
                OrderClaim.status.in_(
                    (
                        ClaimLifecycleStatus.CLAIMED,
                        ClaimLifecycleStatus.DELIVERED,
                        ClaimLifecycleStatus.CANCELLED,
                    )
                ),
            )
            .with_for_update()
        )
        claims_needing_cleanup = list(claims_result.scalars().all())
        wallet_service = get_wallet_service(self._db)
        for claim in claims_needing_cleanup:
            booster_wallet = await wallet_service.get_or_create_wallet(claim.booster_id)
            # Compute from scoped ledger rows rather than order compensation;
            # this repairs old rows and never releases another order's hold.
            await wallet_service.release_all_compensation_hold(
                booster_wallet,
                order_id=order.id,
                booster_id=claim.booster_id,
                note="订单取消，炸单赔偿金解冻",
            )

        order.status = OrderStatus.CANCELLED
        order.cancelled_at = order.cancelled_at or datetime.now(timezone.utc)
        # 取消订单：未结算的报名名额一并终止，打手端不再显示"进行中"；
        # 已结算（SETTLED）名额保留原状，钱已入账不受取消影响。
        for claim in claims_needing_cleanup:
            if claim.status in (
                ClaimLifecycleStatus.CLAIMED,
                ClaimLifecycleStatus.DELIVERED,
            ):
                claim.status = ClaimLifecycleStatus.CANCELLED

        # 整单经管理员/旧路径取消时，关闭所有尚未处理的名额取消协商，
        # 避免收件方后来对一条已结束订单做出过期裁决。
        await self._db.execute(
            update(OrderCancelRequest)
            .where(
                OrderCancelRequest.order_id == order.id,
                OrderCancelRequest.status == OrderCancelRequestStatus.PENDING,
            )
            .values(
                status=OrderCancelRequestStatus.CANCELLED,
                decision_reason="订单已通过其他流程取消，申请自动关闭",
                resolved_at=datetime.now(timezone.utc),
            )
        )

        # 取消订单：发布人当前持有的托管全额退回（已接单未结算名额的
        # 打款在其后结算时按剩余冻结尽力扣减——老板兜底）
        released = await self.release_all_escrow(order, reason=reason)
        if released > _ZERO:
            logger.info(
                "Order %s cancelled, released escrow %s back to publisher %s",
                order.id, released, order.user_id,
            )

        await self._db.flush()
        await self._db.refresh(order)

        logger.info("Order %s cancelled", order.id)

        return order

    async def dispute_order(
        self,
        order_id: int,
        user: User,
        reason: str | None = None,
    ) -> Order:
        """
        Mark an order as disputed.

        Args:
            order_id: Order ID to dispute.
            user: User raising the dispute.
            reason: Optional dispute reason.

        Returns:
            Updated Order instance.

        Raises:
            HTTPException: If order cannot be disputed.
        """
        # Serialize dispute against create_cancel_request using the same parent
        # order lock. If cancellation wins first, its pending row is visible here;
        # if dispute wins first, the later cancellation request sees DISPUTED.
        locked_result = await self._db.execute(
            select(Order).where(Order.id == order_id).with_for_update()
        )
        order = locked_result.scalar_one_or_none()
        if order is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="订单不存在",
            )

        # Only order owner, booster, or admin can dispute.
        if user.role != UserRole.ADMIN and order.user_id != user.id and order.booster_id != user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="无权对此订单发起争议",
            )

        if await self._has_pending_cancel_request(order_id=order.id):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="订单有待处理的取消协商，请先由对方同意或拒绝",
            )

        if order.status not in (OrderStatus.LOCKED, OrderStatus.DELIVERED, OrderStatus.COMPLETED):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="只有进行中、待确认或已完成的订单才能发起争议",
            )

        # 记住争议前状态：管理员撤销争议（cancel_dispute）时据此恢复，
        # 避免订单停在 DISPUTED 无处可去。
        order.pre_dispute_status = order.status
        order.status = OrderStatus.DISPUTED
        if reason:
            order.notes = f"争议原因: {reason}" + (f"\n{order.notes}" if order.notes else "")
        # 争议处理期间暂停名额的到账倒计时，撤销/处理完再恢复。
        await self.pause_order_settlement(order)

        await self._db.flush()
        await self._db.refresh(order)

        logger.info(f"Order {order_id} disputed by user {user.id}")

        return order

    async def cancel_dispute(self, order_id: int, admin: User) -> Order:
        """撤销订单争议（管理员），订单回到争议前的状态。

        护栏（任一不满足即 400，防止撤销后资金/结算状态对不上）：
        - 订单不在争议中；
        - 资金已退款（payment_status=REFUNDED）；
        - 已有结算记录（存在 SETTLED 名额）；
        - 资金已落账（订单维度存在结算/托管/赔偿类钱包流水）。

        恢复逻辑：争议前为 DELIVERED、或当前仍有 DELIVERED 名额时，重置这些
        交付提交让打手重新结单（名额回 CLAIMED、订单回 LOCKED）；否则直接恢复
        争议前状态（快照缺失时兜底 LOCKED）。同时恢复被暂停的到账倒计时，
        并剥掉争议期间写入 notes 首行的「争议原因: 」。
        """
        locked_result = await self._db.execute(
            select(Order).where(Order.id == order_id).with_for_update()
        )
        order = locked_result.scalar_one_or_none()
        if order is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="订单不存在",
            )

        if order.status != OrderStatus.DISPUTED:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="订单不在争议中",
            )
        if order.payment_status == PaymentStatus.REFUNDED:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="资金已退款，无法撤销争议",
            )
        settled_exists = (
            await self._db.execute(
                select(OrderClaim.id)
                .where(
                    OrderClaim.order_id == order.id,
                    OrderClaim.status == ClaimLifecycleStatus.SETTLED,
                )
                .limit(1)
            )
        ).scalar_one_or_none() is not None
        if settled_exists:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="已有结算记录，无法撤销争议",
            )
        # 资金落账口径与钱包流水一一对应：打手入账、托管打款/解冻、
        # 炸单赔偿扣除、取消赔偿扣除/入账。出现任一即说明钱已动过。
        ledger_exists = (
            await self._db.execute(
                select(WalletTransaction.id)
                .where(
                    WalletTransaction.order_id == order.id,
                    WalletTransaction.type.in_(
                        (
                            WalletTransactionType.ORDER_INCOME,
                            WalletTransactionType.ORDER_PAYMENT,
                            WalletTransactionType.ESCROW_RELEASE,
                            WalletTransactionType.COMPENSATION_DEDUCT,
                            WalletTransactionType.CANCEL_COMPENSATION_DEDUCT,
                            WalletTransactionType.CANCEL_COMPENSATION_IN,
                        )
                    ),
                )
                .limit(1)
            )
        ).scalar_one_or_none() is not None
        if ledger_exists:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="资金已落账，无法撤销争议",
            )

        prev = order.pre_dispute_status
        order.pre_dispute_status = None
        delivered_result = await self._db.execute(
            select(OrderClaim)
            .where(
                OrderClaim.order_id == order.id,
                OrderClaim.status == ClaimLifecycleStatus.DELIVERED,
            )
            .with_for_update()
        )
        delivered_claims = delivered_result.scalars().all()
        if prev == OrderStatus.DELIVERED or delivered_claims:
            # 交付提交作废、打手重新结单：订单回到 LOCKED（reset 内对
            # DELIVERED 聚合状态同样回退 LOCKED，这里显式设置以覆盖争议前
            # 为 DELIVERED 但名额已被其他流程重置的边界）。
            order.status = OrderStatus.LOCKED
            for claim in delivered_claims:
                await self.reset_delivery_submission(
                    claim, order, "争议已撤销，请重新提交结单"
                )
        else:
            order.status = prev if prev is not None else OrderStatus.LOCKED

        # 争议期间暂停的到账倒计时恢复计时。
        await self.resume_order_settlement(order)

        # 剥掉争议期间写在 notes 首行的「争议原因: 」，恢复老板原备注。
        if order.notes and order.notes.startswith("争议原因: "):
            parts = order.notes.split("\n", 1)
            remainder = parts[1] if len(parts) > 1 else ""
            order.notes = remainder or None

        await self._db.flush()
        await self._db.refresh(order)

        logger.info(
            "Order %s dispute cancelled by admin %s, restored to %s",
            order.id,
            admin.id,
            order.status,
        )

        return order

    async def update_order(
        self,
        order_id: int,
        order_data: OrderUpdate,
        user: User,
    ) -> Order:
        """
        Update an order.

        Args:
            order_id: Order ID to update.
            order_data: Update data.
            user: User making the update.

        Returns:
            Updated Order instance.

        Raises:
            HTTPException: If order cannot be updated.
        """
        order = await self.get_order_by_id(order_id)

        # Only pending orders can be updated
        if order.status != OrderStatus.PENDING:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="只有待接单的订单才能修改",
            )

        # Access control
        if user.role != UserRole.ADMIN and order.user_id != user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="只有订单创建者才能修改订单",
            )

        # Update fields
        update_data = order_data.model_dump(exclude_unset=True)
        # 指定派单单人单：v1 不支持改派，也不允许把名额改回多人（含显式 None，
        # 它会被下游 setattr 成 NULL 触发 CHECK 约束）。
        if (
            order.designated_booster_id is not None
            and "max_claims" in update_data
            and update_data["max_claims"] != 1
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="指定派单只能保留 1 个接单名额",
            )
        if "game_password" in update_data:
            update_data["game_password"] = encrypt_text(update_data["game_password"])
        if "description" in update_data and "intro" not in update_data:
            update_data["intro"] = update_data["description"]
        if update_data.get("title"):
            title_rules = await get_order_title_replacements(self._db)
            update_data["title"] = apply_title_replacements(
                update_data["title"], title_rules
            )

        game: Game | None = None
        if "game_id" in update_data or "game_name" in update_data:
            game = await self._resolve_game(
                game_id=update_data.get("game_id", order.game_id),
                game_name=update_data.get("game_name", order.game_name),
            )
            if game is not None:
                update_data["game_id"] = game.id
                update_data["game_name"] = game.name

        rebuild_ai_tags = any(
            key in update_data
            for key in ("game_id", "game_name", "current_rank", "target_rank", "service_type", "server", "ai_tags")
        )
        if rebuild_ai_tags:
            current_rank = update_data.get("current_rank", order.current_rank)
            target_rank = update_data.get("target_rank", order.target_rank)
            service_type = update_data.get("service_type", order.service_type)
            server = update_data.get("server", order.server)
            ai_tags_input = update_data.get("ai_tags", order.ai_tags)
            if game is None and (order.game_id is not None or order.game_name):
                game = await self._resolve_game(
                    game_id=order.game_id,
                    game_name=order.game_name,
                )
            if game is not None and service_type:
                self._validate_service_type(game, service_type)
            update_data["ai_tags"] = self._build_ai_tags(
                existing=ai_tags_input,
                game=game,
                server=server,
                service_type=service_type,
                current_rank=current_rank,
                target_rank=target_rank,
                role=self._extract_ai_detail_value(ai_tags_input, "role"),
                requirements=self._extract_ai_detail_requirements(ai_tags_input),
            )

        # 服务费逐单字段（任何发布者身份一致）：后台总开关关闭时按当前全局
        # 重新烙盘；开启后开+手填=手填值、开+未填=全局、逐单关=不收取。
        # 两个字段都不传时下方循环不会碰到费率，值保持不变。
        if "service_fee_enabled" in update_data or "service_fee_rate" in update_data:
            # 开关/费率组合解析（两个字段都不传时下方循环不会碰到费率）：
            # 后台总开关关闭=按当前全局重新烙盘；开启后开+手填=手填值、开+未填=全局、逐单关=不收取
            update_data["service_fee_rate"] = await self._resolve_order_service_fee(
                update_data.get("service_fee_enabled"),
                update_data.get("service_fee_rate"),
            )
            update_data.pop("service_fee_enabled", None)

        for field, value in update_data.items():
            if hasattr(order, field):
                setattr(order, field, value)

        await self._db.flush()
        await self._db.refresh(order)

        logger.info(f"Order {order_id} updated by user {user.id}")

        return order

    async def claim_control(self, order_id: int, action: str, admin: User) -> Order:
        if admin.role != UserRole.ADMIN:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="只有管理员才能操作抢单控制")
        result = await self._db.execute(select(Order).where(Order.id == order_id).with_for_update())
        order = result.scalar_one_or_none()
        if order is None:
            raise HTTPException(status_code=404, detail="订单不存在")
        actions = {"pause": ClaimStatus.PAUSED, "resume": ClaimStatus.OPEN, "close": ClaimStatus.CLOSED}
        if action not in actions and action != "archive":
            raise HTTPException(status_code=400, detail="不支持的抢单操作")
        if action == "archive": order.is_archived = True
        else:
            if action == "resume" and order.claimed_count >= order.max_claims:
                order.claim_status = ClaimStatus.FULL
            else: order.claim_status = actions[action]
        # 截止/归档后未接单名额不再可被领取：把这部分托管解冻回发布人
        if action in ("close", "archive"):
            unclaimed = max(int(order.max_claims) - int(order.claimed_count), 0)
            requested = _to_decimal(order.price) * unclaimed
            if requested > _ZERO:
                released = await self.release_escrow(
                    order, requested=requested, reason="抢单截止，未接单名额托管解冻"
                )
                if released > _ZERO:
                    logger.info(
                        "Order %s %s released escrow %s back to publisher %s",
                        order.id, action, released, order.user_id,
                    )
        await self._db.flush(); await self._db.refresh(order)
        return order

    async def delete_order(self, order_id: int, admin: User) -> None:
        if admin.role != UserRole.ADMIN:
            raise HTTPException(status_code=403, detail="只有管理员才能删除订单")
        result = await self._db.execute(select(Order).where(Order.id == order_id).with_for_update())
        order = result.scalar_one_or_none()
        if order is None: raise HTTPException(status_code=404, detail="订单不存在")
        if order.claimed_count or order.booster_id or order.payment_status != PaymentStatus.UNPAID or order.status != OrderStatus.PENDING:
            raise HTTPException(status_code=409, detail="订单已有业务记录，不能物理删除")
        # 删除前把发布人托管全额退回（钱包流水 order_id 随外键置空）
        await self.release_all_escrow(order, reason="订单删除，托管解冻")
        await self._db.delete(order); await self._db.flush()

    async def pay_order(self, order_id: int, user: User) -> Order:
        """Simulate payment: UNPAID -> PAID. Locks the order row to prevent
        double-payment races where two concurrent requests both read UNPAID."""
        # Existence + access check (raises if user cannot view this order)
        await self.get_order_by_id(order_id, user)

        # Lock the order row so concurrent /pay calls serialize.
        locked_result = await self._db.execute(
            select(Order).where(Order.id == order_id).with_for_update()
        )
        order = locked_result.scalar_one_or_none()
        if order is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="订单不存在",
            )

        if order.user_id != user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="只有下单用户才能支付",
            )

        # Block payment on terminal / closed states. Without this check a
        # user could pay a CANCELLED or DISPUTED order, locking funds that
        # the normal refund flow no longer covers cleanly.
        if order.status in (OrderStatus.CANCELLED, OrderStatus.DISPUTED):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"订单当前状态为 {order.status.value}，无法支付",
            )

        if order.payment_status != PaymentStatus.UNPAID:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"当前支付状态为 {order.payment_status.value}，无法支付",
            )

        order.payment_status = PaymentStatus.PAID
        order.paid_at = datetime.now(timezone.utc)
        await self._db.flush()
        await self._db.refresh(order)
        return order

    async def refund_order(self, order_id: int, admin: User) -> Order:
        """Admin refund: PAID -> REFUNDED. Order must be CANCELLED or DISPUTED."""
        if admin.role != UserRole.ADMIN:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="只有管理员才能退款",
            )

        order = await self.get_order_by_id(order_id, admin)

        if order.payment_status != PaymentStatus.PAID:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="只有已支付的订单才能退款",
            )

        if order.status not in (OrderStatus.CANCELLED, OrderStatus.DISPUTED):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="只有已取消或争议中的订单才能退款",
            )

        order.payment_status = PaymentStatus.REFUNDED
        # 退款路径：发布人当前持有的托管一并退回
        released = await self.release_all_escrow(order, reason="订单退款，托管解冻")
        if released > _ZERO:
            logger.info(
                "Order %s refunded, released escrow %s back to publisher %s",
                order.id, released, order.user_id,
            )
        await self._db.flush()
        await self._db.refresh(order)
        return order

    async def _resolve_game(
        self,
        game_id: int | None = None,
        game_name: str | None = None,
        text: str | None = None,
    ) -> Game | None:
        if game_id is not None:
            result = await self._db.execute(
                select(Game).where(Game.id == game_id)
            )
            game = result.scalar_one_or_none()
            if game is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="游戏不存在",
                )
            return game

        if game_name:
            result = await self._db.execute(
                select(Game)
                .where(
                    or_(
                        Game.name == game_name,
                        Game.english_name == game_name,
                        Game.name.like(f"%{escape_like(game_name)}%"),
                        Game.english_name.like(f"%{escape_like(game_name)}%"),
                    )
                )
                .order_by(func.length(Game.name).desc(), Game.id.asc())
                .limit(1)
            )
            game = result.scalar_one_or_none()
            if game is not None:
                return game

        if text:
            result = await self._db.execute(
                select(Game).where(Game.is_active.is_(True)).order_by(func.length(Game.name).desc(), Game.id.asc())
            )
            games = list(result.scalars().all())
            lowered_text = text.lower()
            for game in games:
                english_name = (game.english_name or "").lower()
                if game.name in text or (english_name and english_name in lowered_text):
                    return game

        return None

    def _validate_service_type(self, game: Game, service_type: str) -> None:
        service_types = game.service_template.get("service_types", [])
        if service_types and service_type not in service_types:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="服务类型不属于该游戏模板",
            )

    def _infer_service_type(
        self,
        description: str,
        game: Game | None,
        extracted_service_type: str | None,
    ) -> str | None:
        if game is None:
            return extracted_service_type

        service_types = game.service_template.get("service_types", [])
        if extracted_service_type and extracted_service_type in service_types:
            return extracted_service_type

        for service_type in service_types:
            if service_type in description:
                return service_type

        return service_types[0] if service_types else extracted_service_type

    def _normalize_server_for_game(
        self,
        server: str | None,
        game: Game | None,
    ) -> str | None:
        if server is None or game is None:
            return server

        servers = game.service_template.get("servers", [])
        if not servers:
            return server

        for candidate in servers:
            if server == candidate or server in candidate or candidate in server:
                return candidate

        return server

    def _build_ai_tags(
        self,
        existing: dict[str, Any] | None,
        game: Game | None,
        server: str | None,
        service_type: str | None,
        current_rank: str | None,
        target_rank: str | None,
        role: str | None,
        requirements: list[str],
    ) -> dict[str, Any] | None:
        if (
            existing is None
            and game is None
            and server is None
            and service_type is None
            and current_rank is None
            and target_rank is None
            and role is None
            and not requirements
        ):
            return None

        ai_tags: dict[str, Any] = dict(existing or {})
        if game is not None:
            ai_tags["game_id"] = game.id
        elif "game_id" not in ai_tags:
            ai_tags["game_id"] = None

        if server is not None:
            ai_tags["server"] = server
        if service_type is not None:
            ai_tags["service_type"] = service_type

        detail = dict(ai_tags.get("detail") or {})
        if current_rank is not None:
            detail["current_rank"] = current_rank
        if target_rank is not None:
            detail["target_rank"] = target_rank
        if role is not None:
            detail["role"] = role
        detail["requirements"] = requirements
        ai_tags["detail"] = detail
        return ai_tags

    @staticmethod
    def _extract_ai_root_value(ai_tags: dict[str, Any] | None, key: str) -> str | None:
        if not ai_tags:
            return None
        value = ai_tags.get(key)
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    @staticmethod
    def _extract_ai_detail_value(ai_tags: dict[str, Any] | None, key: str) -> str | None:
        if not ai_tags:
            return None
        detail = ai_tags.get("detail")
        if not isinstance(detail, dict):
            return None
        value = detail.get(key)
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    def _extract_ai_detail_requirements(self, ai_tags: dict[str, Any] | None) -> list[str]:
        if not ai_tags:
            return []
        detail = ai_tags.get("detail")
        if not isinstance(detail, dict):
            return []
        return self._normalize_requirements(detail.get("requirements"))

    @staticmethod
    def _normalize_requirements(value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            cleaned = value.strip()
            return [cleaned] if cleaned else []
        if isinstance(value, list):
            requirements: list[str] = []
            for item in value:
                cleaned = str(item).strip()
                if cleaned:
                    requirements.append(cleaned)
            return requirements
        cleaned = str(value).strip()
        return [cleaned] if cleaned else []


def get_order_service(db: AsyncSession) -> OrderService:
    """
    Factory function to create OrderService instance.

    Args:
        db: Async database session.

    Returns:
        OrderService instance.
    """
    return OrderService(db)
