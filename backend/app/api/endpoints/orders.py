"""
Orders API endpoints.
Handles order creation, listing, and management operations.
"""

import asyncio
import base64
import logging
import math
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

import anyio
from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from app.api.chat_utils import send_order_system_message
from app.api.order_events import broadcast_order_state_changed
from app.api.deps import (
    CurrentUser,
    DatabaseSession,
    get_current_booster,
)
from app.api.notification_utils import notify_boosters_new_order, notify_user
from app.api.rate_limit import enforce_key_limit, enforce_user_limit
from app.core.config import settings
from app.core.post_commit import run_after_commit
from app.core.request_timing import (
    STAGE_ACCEPT_SERVICE,
    STAGE_ACCEPT_SIDE_EFFECTS,
    STAGE_ORDER_NOTIFICATIONS,
    STAGE_ORDER_SERVICE,
    measure_stage,
)
from app.models.notification import NotificationType
from app.models.order import ClaimLifecycleStatus, ClaimStatus, Order, OrderClaim, OrderStatus
from app.models.order_cancel_request import OrderCancelRequestStatus
from app.models.user import User, UserRole
from app.schemas.order import (
    AIAnalysisResponse,
    CreateOrderCancelRequest,
    DecideOrderCancelRequest,
    OrderCancelRequestItem,
    OrderCancelRequestListResponse,
    ClaimReviewRequest,
    OrderAcceptRequest,
    OrderAttachment,
    OrderDeliveryAttachment,
    OrderDeliveryAttachmentsResponse,
    OrderAnalyzeRequest,
    OrderClaimItem,
    OrderClaimListResponse,
    OrderConfirmRequest,
    OrderCreate,
    OrderDeliverRequest,
    OrderListResponse,
    OrderResponse,
    OrderUpdate,
    ClaimControlRequest,
    HallDigestResponse,
    MyOrderClaimItem,
    MyOrderClaimListResponse,
)
from app.schemas.user import MessageResponse
from app.services import captcha_service
from app.services.ai_service import LLMService, get_llm_service
from app.services.blacklist_service import (
    ACCEPT_BLOCKED_DETAIL,
    blacklisted_publisher_ids,
)
from app.services.credit_service import get_credit_service
from app.services.file_service import save_image_bytes, validate_image_upload
from app.services.order_service import (
    ACCEPT_DESIGNATED_OTHER_DETAIL,
    attach_booster_tag_briefs,
    attach_designated_booster_briefs,
    get_order_service,
)
from app.services.site_setting_service import (
    get_hall_sort_mode,
    get_or_create_site_setting,
)
# COS 托管图片的预签名改写（LOCAL 模式零行为变化）
from app.services.url_signing import sign_urls_in_payload

router = APIRouter(prefix="/orders", tags=["订单"])
logger = logging.getLogger(__name__)

# 反自动化限流参数（2026-11-11）：脚本抢单器会以 0.25-0.8 秒一轮拉大厅、
# 并发预取多张验证码，再在放行瞬间连发接单。正常前端是「WS 为主 + 摘要
# 2 秒兜底 + 列表 10 秒对账」，下列额度都留了数倍余量：
# - 大厅批量列表 1 次/1.5 秒（slim 或 page_size>=100；脚本主要走这条）；
#   其他列表 4 次/1 秒（搜索框 300ms 防抖、翻页/切页会连续请求，必须留余量）
# - 大厅摘要 1 次/1 秒（前端断线兜底 2 秒一轮）
# - 接单验证码 1 次/秒 + 20 次/分钟（正常人开一次弹窗，误点刷新也够）
# - 接单尝试 1 次/秒/用户 + 同一用户同一订单 5 次/10 分钟
# 可用 settings.RATE_LIMIT_ENABLED 整体关闭（测试默认关闭）。
_HALL_SLIM_LIST_RATE = (1, 1.5)
_ORDERS_LIST_RATE = (4, 1.0)
_HALL_DIGEST_RATE = (1, 1.0)
_ACCEPT_CAPTCHA_BURST_RATE = (1, 1.0)
_ACCEPT_CAPTCHA_MINUTE_RATE = (20, 60.0)
_ACCEPT_BURST_RATE = (1, 1.0)
_ACCEPT_PER_ORDER_RATE = (5, 600.0)
_MAX_ORDER_ID = 2_147_483_647


class AcceptCaptchaResponse(BaseModel):
    """接单验证码响应：结构对齐 /auth/captcha，前端可复用同一弹窗组件。"""

    captcha_id: str = Field(description="验证码ID")
    image: str = Field(description="base64 data URI 图片")


def _accept_captcha_invalid() -> HTTPException:
    """接单验证码校验失败：结构化 detail，前端按 code 定位输入框。"""
    return HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail={"code": "captcha_invalid", "message": "验证码错误或已过期"},
    )


def _legacy_accept_captcha_order_id(request: Request) -> int | None:
    """从旧版订单详情页 Referer 提取订单号，供绑定验证码兼容升级过渡。

    只接受与当前请求同源的 ``/orders/{id}`` 路径；Referer 缺失、跨源、
    非数字订单号或子路由一律不作为绑定依据。验证码之后仍严格绑定该订单和用户。
    """
    referer = request.headers.get("referer")
    if not referer:
        return None

    try:
        ref = urlsplit(referer)
        current = urlsplit(str(request.url))
        ref_port = ref.port or (443 if ref.scheme == "https" else 80)
        current_port = current.port or (443 if current.scheme == "https" else 80)
    except ValueError:
        return None

    # HTTPS 在生产环境由外层代理终止；后端看到的 request.url 可能是 HTTP，
    # 因此默认端口下允许 scheme 在 http/https 间转换。仍要求 hostname 完全一致；
    # 若请求 Host 和 Referer 都显式带端口，则要求端口相同（含本地自定义端口）。
    if (
        ref.scheme.lower() not in {"http", "https"}
        or not ref.netloc
        or ref.hostname is None
        or current.hostname is None
        or ref.hostname.lower() != current.hostname.lower()
        or ref.username is not None
        or ref.password is not None
    ):
        return None

    expected_ref_port = 443 if ref.scheme.lower() == "https" else 80
    if ref.port is not None and current.port is not None:
        # 请求与 Referer 都显式带端口时必须相同。scheme 可不同，因为 HTTPS
        # 会在反向代理终止；显式端口代表代理暴露的同一个本地/自定义入口。
        if ref.port != current.port:
            return None
    elif ref.port is not None and ref.port != expected_ref_port:
        return None
    elif current.port is not None:
        expected_current_port = 443 if current.scheme.lower() == "https" else 80
        if current.port != expected_current_port:
            return None

    match = re.fullmatch(r"/orders/([1-9][0-9]{0,9})/?", ref.path)
    if not match:
        return None

    try:
        order_id = int(match.group(1))
    except ValueError:
        return None
    return order_id if order_id <= _MAX_ORDER_ID else None


async def _cleanup_rejected_delivery_files(urls: list[str]) -> None:
    """Remove rejected proof images only after the transaction commits."""
    upload_root = Path(settings.UPLOAD_DIR).resolve()
    for url in urls:
        if not isinstance(url, str) or not url.startswith("/uploads/deliveries/"):
            continue
        file_path = (upload_root / url.removeprefix("/uploads/")).resolve()
        if upload_root not in file_path.parents:
            continue
        try:
            await asyncio.to_thread(file_path.unlink, missing_ok=True)
        except OSError:
            logger.warning("Failed to remove rejected delivery image %s", file_path)


def _attachment_items(order) -> list[OrderAttachment]:
    """Normalize legacy/null attachment JSON through the public schema."""
    try:
        return [OrderAttachment.model_validate(item) for item in (order.attachments or [])]
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="订单附件数据无效") from exc


def _delivery_attachment_items(attachments) -> list[OrderDeliveryAttachment]:
    """Normalize delivery proof JSON through the public schema."""
    try:
        return [OrderDeliveryAttachment.model_validate(item) for item in (attachments or [])]
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="交付附件数据无效") from exc


async def _apply_accept_window(
    db, responses: list[OrderResponse], orders: list[Order], viewer: User
) -> None:
    """按查看者补上「还能不能接 / 还需等待多少秒才能接单」。

    保证金模式关闭或查看者是管理员时不写等待字段，前端按「可立即接单」渲染。
    发单人黑名单与保证金无关：每个请求只查一次「拉黑了当前查看者的发单人
    集合」，命中时标记 accept_blocked 并清空等待倒计时（显示「再等 N 秒」
    却永远接不了会造成误导）。
    """
    if viewer.role == UserRole.ADMIN:
        return
    # 一次索引反查，全请求复用：O(订单数) 集合判断，不产生 N+1
    blocked_publishers = await blacklisted_publisher_ids(db, viewer.id)
    # 保证金开关/档位等待秒数：列表链路已由 list_orders 的聚合顺带取回（请求内
    # 缓存复用），详情等其它路径回退 deposit_service 原实现，二者同口径。
    order_service = get_order_service(db)
    deposit_enabled, wait_seconds = await order_service.accept_window_wait(viewer)
    # 查看者当前保证金余额：整页只查一次，供「最低保证金要求」判定复用，
    # 绝不逐单查钱包（大厅一页 100 张卡就是 100 次往返）。
    viewer_deposit = await order_service.booster_deposit_balance(viewer.id)
    now = datetime.now(timezone.utc)
    orders_by_id = {order.id: order for order in orders}
    for response in responses:
        order = orders_by_id.get(response.id)
        if order is None:
            continue

        # The wait window only describes an order that this viewer can still
        # accept. Once the order is full/closed, the viewer already has a
        # claim, or the deadline has passed, exposing the original publish
        # timestamp makes the UI show a stale countdown beside a grabbed
        # order.
        deadline = order.deadline
        if deadline is not None:
            if deadline.tzinfo is None:
                deadline = deadline.replace(tzinfo=timezone.utc)
            if deadline <= now:
                continue
        if (
            order.user_id == viewer.id
            # 已接过的单（含 claim 记录缺失、仅订单上挂了 booster_id 的老数据）
            or order.booster_id == viewer.id
            or order.is_archived
            or order.status not in (OrderStatus.PENDING, OrderStatus.LOCKED)
            or order.claim_status != ClaimStatus.OPEN
            or order.claimed_count >= order.max_claims
            or (order.status == OrderStatus.LOCKED and order.max_claims <= 1)
            or response.my_claim is not None
        ):
            continue

        # 只对「本来可接」的订单标记拉黑；自己的单/已满/已关闭/已接过的单
        # 保持 accept_blocked=False（与滑块/按钮的可用性同口径）。
        if order.user_id in blocked_publishers:
            response.accept_blocked = True
            response.accept_blocked_reason = ACCEPT_BLOCKED_DETAIL
            response.accept_wait_seconds = None
            response.accept_available_at = None
            continue

        # 发单人设的最低保证金要求：不满足时同样「看得见但接不了」，
        # 复用 accept_blocked 通道让前端统一禁用按钮并显示原因。
        min_required = getattr(order, "min_deposit_required", None)
        if min_required is not None and Decimal(str(min_required)) > 0:
            if viewer_deposit < Decimal(str(min_required)):
                response.accept_blocked = True
                response.accept_blocked_reason = (
                    f"该订单要求保证金 ≥ ¥{Decimal(str(min_required)):.2f}，"
                    f"你当前保证金 ¥{viewer_deposit:.2f}"
                )
                response.accept_wait_seconds = None
                response.accept_available_at = None
                continue

        response.accept_blocked = False
        response.accept_blocked_reason = None
        if not deposit_enabled:
            continue
        response.accept_wait_seconds = wait_seconds
        if wait_seconds > 0 and response.created_at is not None:
            created = response.created_at
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            response.accept_available_at = created + timedelta(seconds=wait_seconds)


# 「申请取消中」筛选值：与 OrderStatus / ClaimLifecycleStatus 正交，
# 表示订单（或名额）存在待处理的取消协商（老板 2026-10-07 要求单独可筛）。
CANCEL_PENDING_FILTER = "CANCELLING"

# 「售后中」筛选值：与 OrderStatus / ClaimLifecycleStatus 正交，表示订单（我的派单）
# 或名额所属订单（我的接单）存在进行中（PENDING）的售后申请（老板 2026-10-18 要求）。
# 售后结案后自动不再命中，无需额外状态字段；与 CANCELLING 同一手法（伪值筛选）。
AFTER_SALE_FILTER = "AFTER_SALE"


def _resolve_order_status_filter(
    value: str | None,
) -> tuple[OrderStatus | None, bool, bool]:
    """把 status 查询参数解析成 (订单状态, 是否仅看待处理取消协商, 是否仅看售后中)。

    CANCELLING / AFTER_SALE 都不是订单状态枚举值，用后两个返回值单独表达；其余
    取值仍按 OrderStatus 严格校验，非法值返回中文 422（替代枚举自带的 422）。
    两个伪值互斥：只可能有一个为 True。
    """
    if not value:
        return None, False, False
    if value == CANCEL_PENDING_FILTER:
        return None, True, False
    if value == AFTER_SALE_FILTER:
        return None, False, True
    try:
        return OrderStatus(value), False, False
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"订单状态筛选值无效：{value}",
        )


def _resolve_claim_status_filter(
    value: str | None,
) -> tuple[ClaimLifecycleStatus | None, bool, bool]:
    """名额状态筛选解析：CANCELLING=该名额有取消协商挂起，AFTER_SALE=售后中，其余按枚举校验。"""
    if not value:
        return None, False, False
    if value == CANCEL_PENDING_FILTER:
        return None, True, False
    if value == AFTER_SALE_FILTER:
        return None, False, True
    try:
        return ClaimLifecycleStatus(value), False, False
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"接单状态筛选值无效：{value}",
        )


def _apply_slim_list_payload(response: OrderResponse) -> OrderResponse:
    """大厅轮询瘦身：剥掉列表卡片用不到的大字段，降低 JSON 体积与前端重绘成本。

    - description/description_raw/description_ai/notes/game_account/交付凭证
      在列表里从不展示，全部置空（详情页走单独接口拿全量）；
    - 附件只保留首图（大厅卡片的缩略图来源）；
    - intro 缺失时用 description_raw 前 40 字补位，摘要不因瘦身退化。
    """
    if not response.intro and response.description_raw:
        response.intro = response.description_raw[:40]
    response.description = None
    response.description_raw = None
    response.description_ai = None
    response.notes = None
    response.game_account = None
    response.delivery_attachments = None
    response.delivery_note = None
    if response.attachments and len(response.attachments) > 1:
        response.attachments = response.attachments[:1]
    return response


def _serialize_order(order, viewer: User) -> OrderResponse:
    """Serialize an order, redacting game_account from viewers who don't own
    it, weren't assigned to it, and aren't admins.
    Otherwise a booster browsing the PENDING list could harvest every
    user's game account.

    boss_contact（老板联系 ID）同样仅对 发布人/管理员/拥有该订单 OrderClaim 的打手可见；
    已报名打手的可见性由 _enrich_* 依据 my_claim 回填。
    """
    response = OrderResponse.model_validate(order)
    response.publisher_nickname = order.user.username if order.user is not None else None
    if viewer.role == UserRole.ADMIN:
        return response
    if viewer.id == order.user_id:
        return response
    return response.model_copy(update={"game_account": None, "boss_contact": None})


async def _enrich_order_response(db, response: OrderResponse, order, viewer: User) -> OrderResponse:
    """Attach viewer-dependent claim info to a single order response.

    Admins and order publishers get aggregate claim status counts. Non-admins
    also get their own claim (when present) and the boss contact.
    """
    order_service = get_order_service(db)
    if viewer.role == UserRole.ADMIN or order.user_id == viewer.id:
        counts = await order_service.claim_status_counts([order.id])
        status_counts = counts.get(order.id, {})
        response.pending_review_count = status_counts.get("PENDING_REVIEW", 0)
        response.settled_count = status_counts.get(ClaimLifecycleStatus.SETTLED.value, 0)

    if viewer.role != UserRole.ADMIN:
        claim_view = await order_service.get_order_claim_view(order, viewer)
        if claim_view is not None:
            response.my_claim = OrderClaimItem.model_validate(claim_view)
            # 已接单打手可见老板联系方式
            if response.boss_contact is None:
                response.boss_contact = order.boss_contact
        elif order.user_id != viewer.id:
            # Reset even if the incoming response was not serialized defensively.
            response.boss_contact = None
    pending_cancel_ids = await order_service.pending_cancel_order_ids([order.id])
    response.cancel_pending = order.id in pending_cancel_ids
    after_sale_ids = await order_service.pending_after_sale_order_ids([order.id])
    response.after_sale_pending = order.id in after_sale_ids
    await _apply_accept_window(db, [response], [order], viewer)
    # 详情页打手区块要显示「保证金：¥500」（老板 2026-12-11）。只在这一条
    # 单查路径回填；列表批量路径保持 None，避免每页几十次钱包查询。
    if order.booster_id is not None:
        response.booster_deposit_balance = await order_service.booster_deposit_balance(
            order.booster_id
        )
    await attach_designated_booster_briefs(db, [response])
    # 接单打手标签（当前接单人 + 查看者自己的 my_claim）一次查询回填。
    await attach_booster_tag_briefs(db, [response])
    # COS 模式下把附件/交付附件的 /uploads 路径改写成 7 天预签名 URL。
    # 与 brief 回填同一个收尾位置，保证每个响应路径只有一处改写钩子。
    return await sign_urls_in_payload(db, response)


async def _enrich_order_responses(
    db, responses: list[OrderResponse], orders: list[Order], viewer: User
) -> list[OrderResponse]:
    """Batched version of _enrich_order_response for list endpoints."""
    if not orders:
        return responses
    order_service = get_order_service(db)
    orders_by_id = {order.id: order for order in orders}

    # One grouped query covers every order the viewer may manage. For admins
    # that is the complete page; for regular users it is only their own orders.
    count_order_ids = [
        order.id
        for order in orders
        if viewer.role == UserRole.ADMIN or order.user_id == viewer.id
    ]
    if count_order_ids:
        counts = await order_service.claim_status_counts(count_order_ids)
        for response in responses:
            status_counts = counts.get(response.id, {})
            response.pending_review_count = status_counts.get("PENDING_REVIEW", 0)
            response.settled_count = status_counts.get(
                ClaimLifecycleStatus.SETTLED.value, 0
            )

    if viewer.role != UserRole.ADMIN:
        claim_views = await order_service.claims_view_for_booster(orders, viewer)
        for response in responses:
            claim_view = claim_views.get(response.id)
            if claim_view is not None:
                response.my_claim = OrderClaimItem.model_validate(claim_view)
                # All claim viewers, including the first claimant, are restored here.
                if response.boss_contact is None:
                    response.boss_contact = orders_by_id[response.id].boss_contact
            elif orders_by_id[response.id].user_id != viewer.id:
                response.boss_contact = None
    # 「申请取消中」标记：整页一条 IN 查询，供前端把徽标/接单状态从
    # 进行中改显为申请取消中（取消协商挂起期间订单状态本身不变）。
    pending_cancel_ids = await order_service.pending_cancel_order_ids(
        [response.id for response in responses]
    )
    for response in responses:
        response.cancel_pending = response.id in pending_cancel_ids
    after_sale_ids = await order_service.pending_after_sale_order_ids(
        [response.id for response in responses]
    )
    for response in responses:
        response.after_sale_pending = response.id in after_sale_ids
    await _apply_accept_window(db, responses, orders, viewer)
    # 整页一次 SELECT 回填指定接单人展示信息（绝不 N+1 查 user 表）。
    await attach_designated_booster_briefs(db, responses)
    # 整页一次 SELECT 回填接单打手标签（同样禁止 N+1）。
    await attach_booster_tag_briefs(db, responses)
    # COS 模式：整页所有附件/交付附件统一改写为预签名 URL（一次批量签名，
    # 与上面的 brief 回填同一收尾位置，列表路径只有这一处钩子）。
    return await sign_urls_in_payload(db, responses)


@router.post(
    "/analyze",
    response_model=AIAnalysisResponse,
    summary="AI分析需求",
    description="使用AI分析用户的游戏代练需求描述，提取结构化信息",
)
async def analyze_requirement(
    request: OrderAnalyzeRequest,
    db: DatabaseSession,
    current_user: CurrentUser,
    llm_service: Annotated[LLMService, Depends(get_llm_service)],
) -> AIAnalysisResponse:
    """
    Analyze user requirement using AI.

    - **description**: Natural language description of boosting requirements

    Returns structured data extracted from the description including:
    - game_name: Name of the game
    - current_rank: Current player rank
    - target_rank: Desired rank
    - price: Budget amount
    - role: Game role/position
    - server: Game server/region
    - is_risky: Flag for prohibited content
    """
    order_service = get_order_service(db)
    result = await order_service.analyze_requirement(request.description, llm_service)

    # Check for risky content
    if result.get("is_risky", False):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="需求描述包含违规内容，请修改后重试",
        )

    return AIAnalysisResponse(
        game_id=result.get("game_id"),
        game_name=result.get("game_name"),
        current_rank=result.get("current_rank"),
        target_rank=result.get("target_rank"),
        price=result.get("price"),
        role=result.get("role"),
        server=result.get("server"),
        service_type=result.get("service_type"),
        ai_tags=result.get("ai_tags"),
        is_risky=result.get("is_risky", False),
    )


@router.post(
    "/create",
    response_model=OrderResponse,
    status_code=status.HTTP_201_CREATED,
    summary="发布订单（所有注册用户）",
    description="所有注册用户可发布；非管理员发布时托管 发单价格×可接单人数",
)
async def create_order(
    order_data: OrderCreate,
    current_user: CurrentUser,
    db: DatabaseSession,
    request: Request,
) -> OrderResponse:
    """
    Create a new boosting order.

    Requires authentication. All registered users may publish orders;
    non-admin publishers escrow price x max_claims at creation.

    - **game_name**: Name of the game
    - **current_rank**: Current player rank
    - **target_rank**: Desired rank
    - **price**: Order price
    - **description_raw**: Original description (optional)
    - **game_account**: Game account credentials (optional)
    - **game_password**: Game password (optional)
    """
    order_service = get_order_service(db)

    async with measure_stage(request, STAGE_ORDER_SERVICE):
        order = await order_service.create_order(order_data, current_user)

    # 任何人发单：向所有活跃非管理员广播"新订单"通知（批量、单事务，排除自己）。
    # 卡片一律按「其他打手视角」构建：game_account/boss_contact 强制置空，
    # 不能把发布方（可能是管理员）视角的敏感字段推给全站打手。
    # 等待字段此时尚未按收件人档位计算：先显式标记 pending，由
    # notify_boosters_new_order 对在线收件人补出按档位分组后的卡片变体。
    card_response = OrderResponse.model_validate(order).model_copy(
        update={
            "game_account": None,
            "boss_contact": None,
            "accept_window_pending": True,
            "accept_wait_seconds": None,
            "accept_available_at": None,
        }
    )
    # 指定派单的卡片也要带上指定人 brief（只含 id/用户名/头像）。
    await attach_designated_booster_briefs(db, [card_response])
    # COS 模式：WS 新单卡片里的附件缩略图也要签名（所有可接单用户都能看
    # 公开单的附件，签名一次全站复用同一串 URL）。
    card_response = await sign_urls_in_payload(db, card_response)
    order_card = _apply_slim_list_payload(card_response).model_dump(mode="json")

    async with measure_stage(request, STAGE_ORDER_NOTIFICATIONS):
        await notify_boosters_new_order(
            db,
            order=order,
            exclude_user_id=current_user.id,
            request=request,
            order_card=order_card,
        )

    response = OrderResponse.model_validate(order)
    await attach_designated_booster_briefs(db, [response])
    return await sign_urls_in_payload(db, response)


@router.get(
    "/",
    response_model=OrderListResponse,
    summary="获取订单列表",
    description="获取订单列表，支持分页和筛选",
)
async def list_orders(
    current_user: CurrentUser,
    db: DatabaseSession,
    game_name: Annotated[
        str | None,
        Query(description="按游戏名称筛选", max_length=100),
    ] = None,
    status_filter: Annotated[
        str | None,
        Query(
            alias="status",
            description="按订单状态筛选；CANCELLING=申请取消中（有待处理的取消协商）；AFTER_SALE=售后中（存在进行中的售后申请）",
        ),
    ] = None,
    page: Annotated[
        int,
        Query(ge=1, description="页码"),
    ] = 1,
    page_size: Annotated[
        int,
        Query(ge=1, le=100, description="每页数量"),
    ] = 20,
    mine_published: Annotated[
        bool,
        Query(description="仅查看当前用户发布的订单"),
    ] = False,
    boss_contact: Annotated[
        str | None,
        Query(description="按老板ID模糊筛选", max_length=64),
    ] = None,
    q: Annotated[
        str | None,
        Query(max_length=100, description="综合搜索：订单号精确命中优先，其次标题/游戏/需求内容"),
    ] = None,
    slim: Annotated[
        bool,
        Query(description="大厅轮询瘦身：剥掉列表卡片用不到的大字段"),
    ] = False,
) -> OrderListResponse:
    """
    List orders with filtering and pagination.

    - Public hall (without ``mine_published``) lists ONLY claimable orders, for
      every role including admins; the viewer's own/claimed history lives in
      「我的订单」/「我的派单」and the admin dispatch list
    - ``mine_published=true`` lists orders published by the current user

    Filters:
    - **game_name**: Filter by game name (partial match)
    - **status**: Filter by order status
    - **mine_published**: Only orders published by the current user
    - **boss_contact**: Filter by boss contact ID (partial match)

    Pagination:
    - **page**: Page number (default: 1)
    - **page_size**: Items per page (default: 20, max: 100)
    """
    order_service = get_order_service(db)

    # 大厅轮询限流：脚本以 0.8 秒一轮拉全量列表，正常前端是 10 秒对账、
    # 断线 2 秒兜底。管理员后台看单不限制，避免影响运营操作。
    # 严格桶覆盖「slim 或 page_size>=100 且不是我的派单」：脚本即使去掉
    # slim 参数、保留 100 条批量抓取，也仍然被同一额度卡住。
    if current_user.role != UserRole.ADMIN:
        if not mine_published and (slim or page_size >= 100):
            scope, rate = "orders_hall_list", _HALL_SLIM_LIST_RATE
        else:
            scope, rate = "orders_list", _ORDERS_LIST_RATE
        enforce_user_limit(
            current_user.id,
            scope,
            rate[0],
            rate[1],
            code="orders_rate_limited",
        )

    # 老板ID搜索仅用于"我的派单"（发布人查自己的单）与管理员；
    # 对普通打手关闭该过滤，防止把老板ID当作探测他人订单的条件。
    effective_boss_contact = (
        boss_contact
        if (mine_published or current_user.role == UserRole.ADMIN)
        else None
    )

    resolved_status, cancel_pending_only, after_sale_only = _resolve_order_status_filter(
        status_filter
    )
    orders, total, hall_max_updated_at, hall_earliest_deadline = await order_service.list_orders(
        user=current_user,
        game_name=game_name,
        status_filter=resolved_status,
        page=page,
        page_size=page_size,
        mine_published=mine_published,
        boss_contact=effective_boss_contact,
        q=q,
        cancel_pending_only=cancel_pending_only,
        after_sale_only=after_sale_only,
        # 大厅口径（含管理员浏览大厅）跟随站点排序设置；「我的派单」不受影响。
        apply_hall_sort=not mine_published,
        # 公开大厅只要「可抢」订单：查看者自己的历史单（含 COMPLETED）不进大厅，
        # 否则 OLDEST 排序下会被老单填满第一页（2026-11-22 线上事故）。
        public_hall=not mine_published,
    )

    # Calculate total pages
    pages = (total + page_size - 1) // page_size if total > 0 else 0

    responses = [_serialize_order(order, current_user) for order in orders]
    responses = await _enrich_order_responses(db, responses, orders, current_user)
    if slim:
        responses = [_apply_slim_list_payload(response) for response in responses]

    return OrderListResponse(
        items=responses,
        total=total,
        page=page,
        page_size=page_size,
        pages=pages,
        # 与 hall-digest 同口径的摘要基线，随列表一起下发（同一聚合查询顺带取回）。
        # 只在大厅口径下发：mine_published（我的派单）的计数范围与大厅不同，
        # 客户端拿它当基线会把错误口径的摘要混进对账判断。
        hall_count=total if not mine_published else None,
        hall_max_updated_at=hall_max_updated_at if not mine_published else None,
        hall_earliest_deadline=hall_earliest_deadline if not mine_published else None,
        # 排序模式只对大厅口径有意义：客户端把它并入对账键，切换排序后必然刷新。
        hall_sort_mode=(
            await get_hall_sort_mode(db) if not mine_published else None
        ),
    )


@router.get(
    "/hall-digest",
    response_model=HallDigestResponse,
    summary="大厅对账摘要",
    description=(
        "轻量轮询：只返回当前可见订单的数量/最近更新时间/最早截止时间，"
        "客户端断线兜底轮询先拉摘要，无变化则跳过全量列表请求；"
        "include_stats=false 时跳过顶部统计聚合（四个数字返回 0，stats_included=false）"
    ),
)
async def get_hall_digest(
    current_user: CurrentUser,
    db: DatabaseSession,
    include_stats: Annotated[
        bool,
        Query(description="是否一并计算顶部统计条数字；false 时跳过较重的统计聚合"),
    ] = True,
) -> HallDigestResponse:
    """大厅对账摘要：一条聚合查询代替全量列表，供客户端判断是否需要刷新。

    ``include_stats`` 缺省 true 保持原有响应；false 时只做轻量对账，跳过
    顶部统计聚合，供客户端 2 秒兜底轮询使用。

    过滤条件与 list_orders(public_hall=True) 的 build_public_hall_scope 完全一致
    （**所有角色**只看可抢订单，管理员也一样）：口径不同会让客户端「摘要没变
    就不拉全量」的判断失效（摘要不变但列表实际已变）。管理员的完整订单视图
    由后台派单管理（``GET /admin/orders``）提供。
    """
    # 摘要也是脚本的高频探测通道：正常前端 2 秒一轮，脚本 0.25-0.4 秒一轮。
    if current_user.role != UserRole.ADMIN:
        enforce_user_limit(
            current_user.id,
            "hall_digest",
            _HALL_DIGEST_RATE[0],
            _HALL_DIGEST_RATE[1],
            code="hall_digest_rate_limited",
        )
    order_service = get_order_service(db)
    count, max_updated_at, earliest_deadline = await order_service.hall_digest(current_user)
    # 排序模式并入摘要：管理员切换 NEWEST/OLDEST 后，即使可见订单集合与
    # 时间戳都没变，客户端也必须重新拉全量（否则大厅顺序停留在旧方向）。
    hall_sort_mode = await get_hall_sort_mode(db)
    # 顶部统计条的全量数字（2026-10-19 老板反馈「进行中 19 不准」）：
    # 前端以前在当页 20 条上 filter，翻页会变、也把待审核混进了进行中。
    #
    # 2026-11-15（大厅 P1b）：统计是摘要里最重的一段（两次名额聚合查询），
    # 而 2 秒兜底轮询只需要三个对账字段。include_stats=false 时直接跳过
    # hall_stats，四个数字保持默认 0，用 stats_included 明确告知「本次没有统计」，
    # 前端据此保留上一次有效数字而不是把统计清零。
    if not include_stats:
        return HallDigestResponse(
            count=count,
            max_updated_at=max_updated_at,
            earliest_deadline=earliest_deadline,
            stats_included=False,
            hall_sort_mode=hall_sort_mode,
        )
    stats = await order_service.hall_stats(current_user)
    return HallDigestResponse(
        count=count,
        max_updated_at=max_updated_at,
        earliest_deadline=earliest_deadline,
        pending_count=stats["pending"],
        active_count=stats["active"],
        pending_review_count=stats["pending_review"],
        completed_today=stats["completed_today"],
        stats_included=True,
        hall_sort_mode=hall_sort_mode,
    )


@router.get(
    "/accept-captcha",
    response_model=AcceptCaptchaResponse,
    summary="获取接单图形验证码",
    description=(
        "后台开启「接单需要验证码」后可用：返回验证码ID与base64图片，"
        "有效期5分钟、一次性使用；验证码绑定到当前用户与订单，"
        "跨单/跨账号复用一律无效"
    ),
)
async def get_accept_captcha(
    request: Request,
    db: DatabaseSession,
    current_user: Annotated[User, Depends(get_current_booster)],
    order_id: Annotated[
        int | None,
        Query(ge=1, description="验证码绑定到的订单 ID；接单场景必传"),
    ] = None,
) -> AcceptCaptchaResponse:
    """生成接单场景的图形验证码（仅非管理员打手可获取）。

    路由必须声明在 ``GET /{order_id}`` 之前，否则 ``accept-captcha`` 会被
    int 路径参数解析成 422。接单码**绑定当前用户 + 订单**：脚本预取的码
    只能用于这一单、只能由这个账号提交，不能攒池跨单复用。

    限流只按「用户」分桶，不按 IP：接单接口强制登录，每个账号一个独立桶；
    再加 IP 桶会误伤同网吧/NAT 的正常打手（2026-10-23 事故的诱因）。
    """
    setting = await get_or_create_site_setting(db)
    if not setting.accept_captcha_enabled:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="接单验证码已关闭",
        )

    # 新版客户端显式传 order_id。旧页面升级过渡时仅接受同源订单详情 Referer
    # 中的 /orders/{id}，解析后的订单仍要过完整可接校验，签发的验证码也绑定
    # 到该订单与当前用户；不提供无订单绑定的降级验证码。
    resolved_order_id = order_id
    if resolved_order_id is None:
        resolved_order_id = _legacy_accept_captcha_order_id(request)
        if resolved_order_id is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="页面版本已更新，请刷新后重新进入订单获取验证码",
            )

    # 反自动化：脚本会一次 Promise.all 并发预取 3 张码；1 次/秒的突发限制
    # 会让后两张直接 429，20 次/分钟的总额度也限制单账号刷图规模。
    enforce_user_limit(
        current_user.id,
        "accept_captcha_burst",
        _ACCEPT_CAPTCHA_BURST_RATE[0],
        _ACCEPT_CAPTCHA_BURST_RATE[1],
        code="captcha_rate_limited",
    )
    enforce_user_limit(
        current_user.id,
        "accept_captcha_minute",
        _ACCEPT_CAPTCHA_MINUTE_RATE[0],
        _ACCEPT_CAPTCHA_MINUTE_RATE[1],
        code="captcha_rate_limited",
    )

    # 旧版 60 次/分钟用户桶保留：作为最后一道总额度，也兼容既有测试。
    accept_limit = captcha_service.rate_limit_for("accept")
    if not captcha_service.check_rate_limit(
        captcha_service.user_rate_key("accept", current_user.id), accept_limit
    ):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "code": "captcha_rate_limited",
                "message": "操作过于频繁，请稍候再试",
                "retry_after": 3,
            },
        )

    # 参数已验证且限流通过后再读订单，限制可被无效 Referer 驱动的 DB 查询量。
    # 缺参/跨源请求在上方直接拒绝，不消耗限流额度。
    order = await db.get(Order, resolved_order_id)
    if order is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="订单不存在或已关闭",
        )
    if order.user_id == current_user.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="不能接自己的订单",
        )
    # 指定派单：非指定人连验证码都不签发（与接单接口同一 403 文案），
    # 避免脚本为非指定单预取验证码。
    if (
        order.designated_booster_id is not None
        and order.designated_booster_id != current_user.id
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=ACCEPT_DESIGNATED_OTHER_DETAIL,
        )
    now = datetime.now(timezone.utc)
    deadline = order.deadline
    if deadline is not None:
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=timezone.utc)
        if deadline <= now:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="该订单当前不可接单",
            )
    if (
        order.is_archived
        or order.booster_id == current_user.id
        or order.status not in (OrderStatus.PENDING, OrderStatus.LOCKED)
        or order.claim_status != ClaimStatus.OPEN
        or int(order.claimed_count or 0) >= int(order.max_claims or 0)
        or (order.status == OrderStatus.LOCKED and int(order.max_claims or 0) <= 1)
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="该订单当前不可接单",
        )

    # 保证金接单闸门同样约束验证码签发：否则脚本可以在闸门前 3～5 秒
    # 预取并提前解好验证码，闸门一开立即提交；正常页面要等闸门开放后才能
    # 打开验证码弹窗，天然吃亏。这里与 accept_order 使用同一套档位/时间口径。
    #
    # 最低保证金硬门槛也在这里拦一道：验证码是接单的前置步骤，若等到
    # accept_order 才 403，用户会先解完一次验证码再被告知没资格。检测口径与
    # accept_order.check_min_deposit 完全一致（同一 service 方法）。
    _order_service = get_order_service(db)
    if order.min_deposit_required is not None:
        booster_balance = await _order_service.booster_deposit_balance(current_user.id)
        _order_service.check_min_deposit(order, booster_balance)

    deposit_on, wait_seconds = await _order_service.accept_window_wait(current_user)
    if deposit_on and wait_seconds > 0:
        published_at = order.created_at
        if published_at.tzinfo is None:
            published_at = published_at.replace(tzinfo=timezone.utc)
        opens_at = published_at + timedelta(seconds=wait_seconds)
        # 上面两次查库可能花掉几十毫秒；闸门判断用最新时间，避免用户正好
        # 在开放瞬间点击却因为旧 now 被判“还需等待 1 秒”。
        gate_now = datetime.now(timezone.utc)
        if gate_now < opens_at:
            remaining = int(math.ceil((opens_at - gate_now).total_seconds()))
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"该订单还需等待 {remaining} 秒才开放接单"
                    f"（当前保证金档位需等待 {wait_seconds} 秒）"
                ),
            )

    # PIL 图片生成放线程池，避免多人同时打开接单弹窗时阻塞事件循环
    captcha_id, png_bytes = await anyio.to_thread.run_sync(
        lambda: captcha_service.create(
            "accept", subject=resolved_order_id, user_id=current_user.id
        )
    )
    b64 = base64.b64encode(png_bytes).decode("ascii")
    return AcceptCaptchaResponse(
        captcha_id=captcha_id,
        image=f"data:image/png;base64,{b64}",
    )


@router.post(
    "/{order_id}/attachments",
    response_model=OrderAttachment,
    status_code=status.HTTP_201_CREATED,
    summary="上传订单图片附件",
)
async def upload_order_attachment(
    order_id: int,
    current_user: CurrentUser,
    db: DatabaseSession,
    attachment: UploadFile = File(...),
) -> OrderAttachment:
    """Upload one validated image after the order has been created."""
    order = await get_order_service(db).get_order_by_id(order_id, current_user)
    if current_user.role not in (UserRole.ADMIN, UserRole.USER) or (
        current_user.role != UserRole.ADMIN and order.user_id != current_user.id
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="无权修改此订单附件")
    attachments = _attachment_items(order)
    if len(attachments) >= 5:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="订单最多上传5张图片")
    data, suffix, content_type = await validate_image_upload(attachment, max_size_bytes=10 * 1024 * 1024)
    attachment_name = Path(attachment.filename or "attachment").name
    if not attachment_name or len(attachment_name) > 255:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="附件文件名无效")
    url = await save_image_bytes(data, suffix, "orders", db, content_type=content_type)
    item = OrderAttachment(
        url=url,
        name=attachment_name,
        size=len(data),
        content_type=content_type,
    )
    attachments.append(item)
    order.attachments = [entry.model_dump() for entry in attachments]
    await db.flush()
    return item


@router.delete(
    "/{order_id}/attachments/{attachment_index}",
    response_model=OrderResponse,
    summary="删除订单图片附件",
)
async def delete_order_attachment(
    order_id: int,
    attachment_index: int,
    current_user: CurrentUser,
    db: DatabaseSession,
) -> OrderResponse:
    order = await get_order_service(db).get_order_by_id(order_id, current_user)
    if current_user.role not in (UserRole.ADMIN, UserRole.USER) or (
        current_user.role != UserRole.ADMIN and order.user_id != current_user.id
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="无权修改此订单附件")
    attachments = _attachment_items(order)
    if attachment_index < 0 or attachment_index >= len(attachments):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="附件索引越界")
    item = attachments.pop(attachment_index)
    relative = item.url.removeprefix("/uploads/")
    upload_root = Path(settings.UPLOAD_DIR).resolve()
    file_path = (upload_root / relative).resolve()
    if upload_root.resolve() not in file_path.parents:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="附件路径无效")
    file_path.unlink(missing_ok=True)
    order.attachments = [entry.model_dump() for entry in attachments]
    await db.flush()
    await db.refresh(order)
    return OrderResponse.model_validate(order)


@router.post(
    "/{order_id}/deliver-attachments",
    response_model=OrderDeliveryAttachment,
    status_code=status.HTTP_201_CREATED,
    summary="上传交付附件",
)
async def upload_deliver_attachment(
    order_id: int,
    current_user: CurrentUser,
    db: DatabaseSession,
    attachment: UploadFile = File(..., description="交付图片附件"),
) -> OrderDeliveryAttachment:
    """Upload a validated delivery proof image for the caller's own claim.

    权限：仅已报名（存在 claim 且未结算）的打手；ADMIN 不参与交付走原有后台。
    校验：单张 <=10MB png/jpeg/webp，校验 Magic/MIME/扩展。
    存储：uploads/deliveries 随机文件名，返回 {url,name,size,content_type} 并
    append 到调用者自己 claim 的 delivery_attachments。
    限制：每个名额最多5张。
    """
    if current_user.role == UserRole.ADMIN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="管理员不参与交付附件")
    order_service = get_order_service(db)
    order, claim = await order_service.get_my_claim_for_delivery(order_id, current_user)

    items = _delivery_attachment_items(claim.delivery_attachments)
    if len(items) >= 5:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="每单最多上传5张交付附件")
    data_bytes, suffix, content_type = await validate_image_upload(attachment, max_size_bytes=10 * 1024 * 1024)
    attachment_name = Path(attachment.filename or "attachment").name
    if not attachment_name or len(attachment_name) > 255:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="附件文件名无效")
    url = await save_image_bytes(
        data_bytes, suffix, "deliveries", db, content_type=content_type
    )
    item = OrderDeliveryAttachment(
        url=url,
        name=attachment_name,
        size=len(data_bytes),
        content_type=content_type,
    )
    items.append(item)
    claim.delivery_attachments = [entry.model_dump() for entry in items]
    await db.flush()
    return item


@router.delete(
    "/{order_id}/deliver-attachments/{attachment_index}",
    response_model=OrderDeliveryAttachmentsResponse,
    summary="删除交付附件",
)
async def delete_deliver_attachment(
    order_id: int,
    attachment_index: int,
    current_user: CurrentUser,
    db: DatabaseSession,
) -> OrderDeliveryAttachmentsResponse:
    """Delete a delivery proof image by index from the caller's own claim."""
    if current_user.role == UserRole.ADMIN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="管理员不参与交付附件")
    order_service = get_order_service(db)
    order, claim = await order_service.get_my_claim_for_delivery(order_id, current_user)

    items = _delivery_attachment_items(claim.delivery_attachments)
    if attachment_index < 0 or attachment_index >= len(items):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="附件索引越界")
    item = items.pop(attachment_index)
    if not item.url.startswith("/uploads/deliveries/"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="附件路径无效")
    relative = item.url.removeprefix("/uploads/")
    upload_root = Path(settings.UPLOAD_DIR).resolve()
    file_path = (upload_root / relative).resolve()
    if upload_root not in file_path.parents:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="附件路径无效")
    claim.delivery_attachments = [entry.model_dump() for entry in items]
    await db.flush()
    await run_after_commit(lambda: _cleanup_rejected_delivery_files([item.url]))
    return OrderDeliveryAttachmentsResponse(delivery_attachments=items)


@router.get(
    "/claims/mine",
    response_model=MyOrderClaimListResponse,
    summary="我的报名记录",
    description="分页获取当前用户的订单报名记录（名额），按记录ID倒序，支持按状态与老板ID筛选",
)
async def list_my_claims(
    current_user: CurrentUser,
    db: DatabaseSession,
    status_filter: Annotated[
        str | None,
        Query(
            alias="status",
            description="按名额状态筛选：CLAIMED/DELIVERED/SETTLED/CANCELLED；CANCELLING=该名额有取消协商挂起（申请取消中）；AFTER_SALE=售后中（该名额所属订单存在进行中的售后申请）",
        ),
    ] = None,
    page: Annotated[
        int,
        Query(ge=1, description="页码"),
    ] = 1,
    page_size: Annotated[
        int,
        Query(ge=1, le=100, description="每页数量"),
    ] = 20,
    q: Annotated[
        str | None,
        Query(max_length=100, description="搜索订单号、接单记录号、标题、游戏或需求内容"),
    ] = None,
    boss_contact: Annotated[
        str | None,
        Query(description="按老板ID模糊筛选（打手检索自己接过谁的活）", max_length=64),
    ] = None,
) -> MyOrderClaimListResponse:
    """
    List the current user's claims (我的报名) with the parent order summary.

    - Non-admin accounts only (admins do not claim orders)
    - Ordered by claim id descending (newest first)
    - Each item carries the claim lifecycle fields plus an ``order`` summary
    - ``q`` accepts the parent order ID as the canonical number and also the
      claim record ID as a compatibility alias
    - ``boss_contact`` filters own claims by the boss contact ID (partial
      match); safe because the list only contains the caller's own claims
    """
    if current_user.role == UserRole.ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="管理员不参与报名，无法查看报名记录",
        )

    order_service = get_order_service(db)
    resolved_claim_status, cancel_pending_only, after_sale_only = (
        _resolve_claim_status_filter(status_filter)
    )
    items, total = await order_service.list_my_claims(
        current_user.id,
        status_filter=resolved_claim_status,
        page=page,
        page_size=page_size,
        q=q,
        boss_contact=boss_contact,
        cancel_pending_only=cancel_pending_only,
        after_sale_only=after_sale_only,
    )
    pages = (total + page_size - 1) // page_size if total > 0 else 0
    response = MyOrderClaimListResponse(
        items=[MyOrderClaimItem.model_validate(item) for item in items],
        total=total,
        page=page,
        page_size=page_size,
        pages=pages,
    )
    # COS 模式：报名列表里的订单缩略图与交付截图统一改写为预签名 URL。
    return await sign_urls_in_payload(db, response)


@router.get(
    "/{order_id}",
    response_model=OrderResponse,
    summary="获取订单详情",
    description="根据订单ID获取订单详细信息",
)
async def get_order(
    order_id: int,
    current_user: CurrentUser,
    db: DatabaseSession,
) -> OrderResponse:
    """
    Get order details by ID.

    Access control:
    - Users can only view their own orders
    - Boosters can view pending/claimable orders or orders they claimed
    - Admins can view all orders
    """
    order_service = get_order_service(db)

    order = await order_service.get_order_by_id(order_id, current_user)

    response = _serialize_order(order, current_user)
    response = await _enrich_order_response(db, response, order, current_user)
    # 接单验证码开关由服务端回填，详情页据此决定点「接手」是否先弹验证码。
    # 只在详情接口查询设置，列表接口保持默认 False（避免每页多一次单行查询）。
    setting = await get_or_create_site_setting(db)
    response.accept_captcha_required = bool(setting.accept_captcha_enabled)
    return response


@router.get(
    "/{order_id}/claims",
    response_model=OrderClaimListResponse,
    summary="获取订单报名名单",
    description="管理员查看订单的全部打手报名记录（按报名时间升序，标注首抢与名额状态）",
)
async def list_order_claims(
    order_id: int,
    current_user: CurrentUser,
    db: DatabaseSession,
) -> OrderClaimListResponse:
    """
    List booster claims (报名名单) for an order. ADMIN or order publisher.

    - Ordered by claim time ascending (earliest grab first)
    - is_first marks the claim whose booster is the order's current booster
    - Each claim carries its CLAIMED/DELIVERED/SETTLED lifecycle fields
    """
    result = await db.execute(select(Order.id, Order.user_id).where(Order.id == order_id))
    order_row = result.one_or_none()
    if order_row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="订单不存在",
        )
    # 人人可发单模式：发单用户自己管理/审核报名名单，管理员兜底
    if current_user.role != UserRole.ADMIN and order_row.user_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="只有订单发布人或管理员才能查看报名名单",
        )

    order_service = get_order_service(db)

    claims = await order_service.list_order_claims(order_id)

    response = OrderClaimListResponse(
        items=[OrderClaimItem.model_validate(claim) for claim in claims],
        total=len(claims),
    )
    # COS 模式：报名名单里的交付截图统一改写为预签名 URL。
    return await sign_urls_in_payload(db, response)


@router.put(
    "/{order_id}/claims/{claim_id}/review",
    response_model=OrderClaimItem,
    summary="审核交付记录",
    description="订单发布人或管理员可通过交付，或驳回并要求打手重新上传",
)
async def review_order_claim(
    order_id: int,
    claim_id: int,
    payload: ClaimReviewRequest,
    current_user: CurrentUser,
    db: DatabaseSession,
) -> OrderClaimItem:
    """
    Review one booster's delivered claim (名额审核).

    - Order publisher or ADMIN can review a DELIVERED claim
    - action=approve settles the payout; action=reject requires a reason and lets
      the booster replace the rejected submission
    - amount（可选）：部分到账金额，缺省按订单全额结算（上限 max(price, price_max)）
    - note（可选）：打款备注，随钱包流水留存
    - The order auto-completes when every claim is settled and the quota is
      exhausted (or claiming closed)
    """
    order_service = get_order_service(db)
    claim = await order_service.review_claim(
        order_id,
        claim_id,
        current_user,
        action=payload.action,
        payout_amount=payload.amount,
        note=payload.note,
        deduction=payload.deduction,
        rejection_reason=payload.reason,
    )
    rejected_urls = claim.pop("_rejected_attachment_urls", [])
    if rejected_urls:
        await run_after_commit(
            lambda: _cleanup_rejected_delivery_files(rejected_urls)
        )
    if payload.action == "reject":
        await notify_user(
            db,
            user_id=claim["booster_id"],
            type=NotificationType.ORDER_DELIVERED,
            title="订单交付被驳回",
            content=f"交付内容被驳回：{payload.reason}。请按原因修改后重新提交。",
            link=f"/orders/{order_id}",
            ref_id=order_id,
        )
    response = OrderClaimItem.model_validate(claim)
    # COS 模式：审核回显里的交付截图统一改写为预签名 URL。
    return await sign_urls_in_payload(db, response)


@router.put(
    "/{order_id}",
    response_model=OrderResponse,
    summary="更新订单",
    description="更新订单信息（仅限待接单状态）",
)
async def update_order(
    order_id: int,
    order_data: OrderUpdate,
    current_user: CurrentUser,
    db: DatabaseSession,
) -> OrderResponse:
    """
    Update order details.

    Only pending orders can be updated.
    Only order owner or admin can update.
    """
    order_service = get_order_service(db)

    order = await order_service.update_order(order_id, order_data, current_user)

    return OrderResponse.model_validate(order)


@router.put(
    "/{order_id}/accept",
    response_model=OrderResponse,
    summary="接受订单",
    description="非管理员用户接受订单（管理员请通过 /admin/orders/{id}/intervene 干预）",
)
async def accept_order(
    order_id: int,
    current_user: Annotated[User, Depends(get_current_booster)],
    db: DatabaseSession,
    request: Request,
    payload: OrderAcceptRequest | None = None,
) -> OrderResponse:
    """
    Accept an order as a booster.

    - Any non-admin authenticated user can accept orders
    - Only PENDING orders can be accepted
    - Cannot accept your own order
    - Admin state changes go through /admin/orders/{id}/intervene, not here
    - 后台开启「接单需要验证码」时必须携带 captcha_id/captcha_code；
      关闭时保持旧契约（可不带请求体）
    - 验证码绑定到当前用户与订单，跨单/跨账号提交一律 400
    """
    # 反自动化：脚本会在放行瞬间连发多张预取码；单用户 1 次/秒 + 同订单
    # 5 次/10 分钟，让它只能一秒试一张，无法靠 3 张码把命中率堆上去。
    enforce_user_limit(
        current_user.id,
        "accept",
        _ACCEPT_BURST_RATE[0],
        _ACCEPT_BURST_RATE[1],
        code="accept_rate_limited",
    )
    enforce_key_limit(
        f"accept:order:{current_user.id}:{order_id}",
        _ACCEPT_PER_ORDER_RATE[0],
        _ACCEPT_PER_ORDER_RATE[1],
        code="accept_rate_limited",
    )
    order_service = get_order_service(db)

    # 验证码闸门放在 accept_order 之前：避免校验失败时先改动任何订单/名额数据。
    setting = await get_or_create_site_setting(db)
    captcha_issued_at = None
    if setting.accept_captcha_enabled:
        if payload is None or not payload.captcha_id or not payload.captcha_code:
            raise _accept_captcha_invalid()
        # 在 verify 消费前记录签发时间，交给 accept_order 复核。即使别的入口
        # 绕过验证码接口的等待闸门提前发码，接单服务也会拒绝“闸门开放前签发”。
        captcha_issued_at = captcha_service.get_issued_at(payload.captcha_id)
        if captcha_issued_at is None:
            raise _accept_captcha_invalid()
        if not captcha_service.verify(
            payload.captcha_id,
            payload.captcha_code,
            "accept",
            subject=order_id,
            user_id=current_user.id,
        ):
            raise _accept_captcha_invalid()

    async with measure_stage(request, STAGE_ACCEPT_SERVICE):
        order = await order_service.accept_order(
            order_id,
            current_user,
            captcha_issued_at=captcha_issued_at,
        )

    async with measure_stage(request, STAGE_ACCEPT_SIDE_EFFECTS):
        await send_order_system_message(
            db=db,
            order_id=order.id,
            content=f"打手 {current_user.username} 已接手订单",
            meta_json={
                "event": "order_accepted",
                "order_id": order.id,
                "booster_id": current_user.id,
            },
        )
        await notify_user(
            db,
            user_id=order.user_id,
            type=NotificationType.ORDER_ACCEPTED,
            title="订单已被接手",
            content=f"打手 {current_user.username} 已接手您的订单「{order.game_name}」",
            link=f"/orders/{order.id}",
            ref_id=order.id,
        )

    # 消息/通知写入与订单不在同一加载上下文，序列化前刷新订单，
    # 防止 expired 属性在同步属性访问时触发 MissingGreenlet 500。
    await db.refresh(order)
    await broadcast_order_state_changed(
        order_id=order.id,
        status=order.status,
        claim_status=order.claim_status,
        claimed_count=order.claimed_count,
    )

    return OrderResponse.model_validate(order)


@router.put(
    "/{order_id}/deliver",
    response_model=OrderResponse,
    summary="结束订单",
    description="打手提交自己名额的交付汇报，等待老板/管理员逐个审核；订单保持可被其他打手报名",
)
async def deliver_order(
    order_id: int,
    current_user: CurrentUser,
    db: DatabaseSession,
    payload: OrderDeliverRequest | None = None,
) -> OrderResponse:
    """
    Booster ends their claim on the order.

    - Only boosters with a CLAIMED claim on the order can deliver
    - Only PENDING/LOCKED orders can be delivered against
    - The claim becomes DELIVERED; the order status is not changed
    - Admin-driven state changes go through /admin/orders/{id}/intervene
    """
    order_service = get_order_service(db)

    delivery_note = None
    if payload is not None:
        delivery_note = payload.delivery_note if payload.delivery_note is not None else payload.notes

    order, claim = await order_service.deliver_order(order_id, current_user, delivery_note=delivery_note)
    await send_order_system_message(
        db=db,
        order_id=order.id,
        content=f"打手 {current_user.username} 已结束订单，等待确认",
        meta_json={
            "event": "order_delivered",
            "order_id": order.id,
            "booster_id": current_user.id,
            "claim_id": claim.id,
        },
    )
    await notify_user(
        db,
        user_id=order.user_id,
        type=NotificationType.ORDER_DELIVERED,
        title="打手已结束订单",
        content=f"订单「{order.game_name}」打手已结束订单，请确认",
        link=f"/orders/{order.id}",
        ref_id=order.id,
    )

    # 消息/通知写入与订单不在同一加载上下文，序列化前刷新订单，
    # 防止 expired 属性在同步属性访问时触发 MissingGreenlet 500。
    await db.refresh(order)
    await db.refresh(claim)
    await broadcast_order_state_changed(
        order_id=order.id,
        status=order.status,
        claim_status=order.claim_status,
        claimed_count=order.claimed_count,
    )

    response = _serialize_order(order, current_user)
    claim_view = await order_service.get_order_claim_view(order, current_user)
    if claim_view is not None:
        response.my_claim = OrderClaimItem.model_validate(claim_view)
    return response


@router.put(
    "/{order_id}/confirm",
    response_model=OrderResponse,
    summary="确认完成",
    description="老板确认订单完成：结算全部待审核名额；可携带 amount 部分到账与 note 打款备注（仅单个待审核时）",
)
async def confirm_order(
    order_id: int,
    current_user: CurrentUser,
    db: DatabaseSession,
    payload: OrderConfirmRequest | None = None,
) -> OrderResponse:
    """
    Boss confirms order completion (compat endpoint).

    - Only order owner or admin can confirm
    - Settles every DELIVERED claim of the order at full price
    - payload.amount（可选）：仅当恰好一个待审核名额时可传，表示部分到账
    - payload.note（可选）：打款备注，随钱包流水留存
    - Order auto-completes when all claims are settled and the quota is full
    """
    order_service = get_order_service(db)

    payout_amount = payload.amount if payload else None
    note = (payload.note or None) if payload else None
    order = await order_service.confirm_order(
        order_id, current_user, payout_amount=payout_amount, note=note
    )
    await send_order_system_message(
        db=db,
        order_id=order.id,
        content="客户已确认完成，订单结束",
        meta_json={
            "event": "order_completed",
            "order_id": order.id,
        },
    )

    # Recalculate booster credit after order completion
    if order.booster_id:
        credit_service = get_credit_service(db)
        await credit_service.recalculate(order.booster_id)
        await notify_user(
            db,
            user_id=order.booster_id,
            type=NotificationType.ORDER_CONFIRMED,
            title="订单已确认完成",
            content=f"客户已确认订单「{order.game_name}」完成",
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


@router.put(
    "/{order_id}/cancel",
    response_model=OrderResponse,
    summary="取消订单",
    description="取消订单（仅限待接单状态）",
)
async def cancel_order(
    order_id: int,
    current_user: CurrentUser,
    db: DatabaseSession,
) -> OrderResponse:
    """
    Cancel an order.

    - Only order owner or admin can cancel
    - Only PENDING orders can be cancelled by users
    - Admin can cancel PENDING or LOCKED orders
    """
    order_service = get_order_service(db)

    order = await order_service.cancel_order(order_id, current_user)
    await send_order_system_message(
        db=db,
        order_id=order.id,
        content="订单已取消",
        meta_json={
            "event": "order_cancelled",
            "order_id": order.id,
            "operator_id": current_user.id,
        },
    )
    # Notify the other party：发布人取消时优先通知实际接单人，指定单尚未
    # 被接时通知指定人（否则取消通知会落空）。
    target_id = (
        (order.booster_id or order.designated_booster_id)
        if current_user.id == order.user_id
        else order.user_id
    )
    if target_id:
        await notify_user(
            db,
            user_id=target_id,
            type=NotificationType.ORDER_CANCELLED,
            title="订单已取消",
            content=f"订单「{order.game_name}」已被取消",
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


@router.post(
    "/{order_id}/cancel-requests",
    response_model=OrderCancelRequestItem,
    summary="发起单名额取消协商",
    description="发单员或该名额打手提出理由与赔偿金额，等待对方同意或拒绝；不经过管理员。",
)
async def create_order_cancel_request(
    order_id: int,
    payload: CreateOrderCancelRequest,
    current_user: CurrentUser,
    db: DatabaseSession,
) -> OrderCancelRequestItem:
    service = get_order_service(db)
    request = await service.create_cancel_request(
        order_id,
        current_user,
        claim_id=payload.claim_id,
        reason=payload.reason,
        compensation_amount=payload.compensation_amount,
    )
    order = await service.get_order_by_id(order_id, current_user)
    visible_items = await service.list_cancel_requests(order_id, current_user)
    item = next((entry for entry in visible_items if int(entry["id"]) == request.id), None)
    if item is None:
        raise HTTPException(status_code=500, detail="取消申请已创建但读取失败，请重新打开订单")

    if request.requester_role == "PUBLISHER":
        title = "发单员申请取消待你确认"
        content = (
            f"发单员对订单「{order.game_name}」的该接单名额提出取消协商，"
            f"拟从该打手扣除 ¥{request.compensation_amount} 补偿发单员"
            f"（按冻结赔付→可用余额→保证金顺序）。原因：{request.reason}"
        )
    else:
        title = "打手申请取消待你确认"
        content = (
            f"打手对订单「{order.game_name}」提出取消协商，"
            f"愿意赔偿发单员 ¥{request.compensation_amount}"
            f"（按冻结赔付→可用余额→保证金顺序）。原因：{request.reason}"
        )
    await send_order_system_message(
        db=db,
        order_id=order.id,
        content=f"{current_user.username} 发起了取消协商，等待对方同意或拒绝",
        meta_json={
            "event": "order_cancel_requested",
            "order_id": order.id,
            "claim_id": request.claim_id,
            "cancel_request_id": request.id,
            "operator_id": current_user.id,
            "reason": request.reason,
            "compensation_amount": str(request.compensation_amount),
        },
    )
    await notify_user(
        db,
        user_id=request.recipient_id,
        type=NotificationType.ORDER_CANCEL_REQUESTED,
        title=title,
        content=content,
        link=f"/orders/{order.id}",
        ref_id=order.id,
    )
    return OrderCancelRequestItem.model_validate(item)


@router.get(
    "/{order_id}/cancel-requests",
    response_model=OrderCancelRequestListResponse,
    summary="查看订单取消协商",
)
async def list_order_cancel_requests(
    order_id: int,
    current_user: CurrentUser,
    db: DatabaseSession,
) -> OrderCancelRequestListResponse:
    items = await get_order_service(db).list_cancel_requests(order_id, current_user)
    return OrderCancelRequestListResponse(
        items=[OrderCancelRequestItem.model_validate(item) for item in items]
    )


@router.post(
    "/{order_id}/cancel-requests/{request_id}/decision",
    response_model=OrderCancelRequestItem,
    summary="同意或拒绝取消协商",
    description="仅申请的另一方可以同意或拒绝；同意只取消该接单名额。",
)
async def decide_order_cancel_request(
    order_id: int,
    request_id: int,
    payload: DecideOrderCancelRequest,
    current_user: CurrentUser,
    db: DatabaseSession,
) -> OrderCancelRequestItem:
    service = get_order_service(db)
    request = await service.decide_cancel_request(
        order_id,
        request_id,
        current_user,
        action=payload.action,
        decision_reason=payload.decision_reason,
    )
    order = await service.get_order_by_id(order_id, current_user)
    visible_items = await service.list_cancel_requests(order_id, current_user)
    item = next((entry for entry in visible_items if int(entry["id"]) == request.id), None)
    if item is None:
        raise HTTPException(status_code=500, detail="取消协商处理成功但读取失败，请重新打开订单")

    if request.status == OrderCancelRequestStatus.APPROVED:
        outcome = "双方已同意取消该接单名额"
        if request.compensation_amount > Decimal("0"):
            outcome += f"，赔偿 ¥{request.compensation_amount} 已划转"
        for user_id in sorted({request.requester_id, request.recipient_id}):
            await notify_user(
                db,
                user_id=user_id,
                type=NotificationType.ORDER_CANCEL_REQUEST_RESOLVED,
                title="取消协商已同意",
                content=f"订单「{order.game_name}」：{outcome}",
                link=f"/orders/{order.id}",
                ref_id=order.id,
            )
        await send_order_system_message(
            db=db,
            order_id=order.id,
            content=f"取消协商已同意：订单名额 #{request.claim_id} 已取消",
            meta_json={
                "event": "order_cancel_request_approved",
                "order_id": order.id,
                "claim_id": request.claim_id,
                "cancel_request_id": request.id,
                "operator_id": current_user.id,
                "compensation_amount": str(request.compensation_amount),
            },
        )
        await broadcast_order_state_changed(
            order_id=order.id,
            status=order.status,
            claim_status=order.claim_status,
            claimed_count=order.claimed_count,
        )
    elif request.status == OrderCancelRequestStatus.REJECTED:
        reason_text = f"；对方备注：{request.decision_reason}" if request.decision_reason else ""
        await notify_user(
            db,
            user_id=request.requester_id,
            type=NotificationType.ORDER_CANCEL_REQUEST_RESOLVED,
            title="取消申请被拒绝",
            content=f"订单「{order.game_name}」的取消协商被对方拒绝{reason_text}，订单状态未改变",
            link=f"/orders/{order.id}",
            ref_id=order.id,
        )
        await send_order_system_message(
            db=db,
            order_id=order.id,
            content="取消协商被对方拒绝，订单与名额维持原状态",
            meta_json={
                "event": "order_cancel_request_rejected",
                "order_id": order.id,
                "claim_id": request.claim_id,
                "cancel_request_id": request.id,
                "operator_id": current_user.id,
                "decision_reason": request.decision_reason,
            },
        )
    else:
        await notify_user(
            db,
            user_id=request.requester_id,
            type=NotificationType.ORDER_CANCEL_REQUEST_RESOLVED,
            title="取消申请已关闭",
            content=f"订单「{order.game_name}」状态已变化，该取消申请已关闭",
            link=f"/orders/{order.id}",
            ref_id=order.id,
        )
    return OrderCancelRequestItem.model_validate(item)


@router.post(
    "/{order_id}/apply-cancel",
    response_model=OrderResponse,
    summary="旧版发单员直接取消接口（已停用）",
    description="取消流程已升级为双方协商，请刷新页面后重新发起。",
)
async def apply_cancel_order(
    order_id: int,
    current_user: CurrentUser,
    db: DatabaseSession,
) -> OrderResponse:
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="取消流程已升级为双方同意/拒绝，请刷新页面后重新发起",
    )


@router.post(
    "/{order_id}/request-cancel",
    response_model=OrderResponse,
    summary="旧版打手管理员裁决取消接口（已停用）",
    description="取消流程已升级为双方协商，不再经过管理员；请刷新页面。",
)
async def request_cancel_order(
    order_id: int,
    current_user: CurrentUser,
    db: DatabaseSession,
) -> OrderResponse:
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="取消流程已升级为双方同意/拒绝，请刷新页面后重新发起",
    )


@router.put(
    "/{order_id}/dispute",
    response_model=OrderResponse,
    summary="发起争议",
    description="对订单发起争议",
)
async def dispute_order(
    order_id: int,
    current_user: CurrentUser,
    db: DatabaseSession,
    reason: Annotated[
        str,
        Query(
            description="争议原因（必填，老板 2026-12-11 要求：非纠纷问题申请客服介入会扣 10 元服务费，必须让申请人写清理由）",
            min_length=1,
            max_length=500,
        ),
    ],
) -> OrderResponse:
    """
    Raise a dispute on an order.

    - Only order owner, assigned booster, or admin can dispute
    - Only LOCKED, DELIVERED, or COMPLETED orders can be disputed
    """
    order_service = get_order_service(db)

    order = await order_service.dispute_order(order_id, current_user, reason)
    await send_order_system_message(
        db=db,
        order_id=order.id,
        content=f"{current_user.username} 发起了纠纷",
        meta_json={
            "event": "order_disputed",
            "order_id": order.id,
            "operator_id": current_user.id,
            "reason": reason,
        },
    )
    target_id = order.booster_id if current_user.id == order.user_id else order.user_id
    if target_id:
        await notify_user(
            db,
            user_id=target_id,
            type=NotificationType.ORDER_DISPUTED,
            title="订单争议",
            content=f"订单「{order.game_name}」被发起争议",
            link=f"/orders/{order.id}",
            ref_id=order.id,
        )
    # 争议发起同时通知管理员（管理派单台路径），发起人是管理员时不再重复通知
    if current_user.role != UserRole.ADMIN:
        admin_result = await db.execute(
            select(User.id).where(User.role == UserRole.ADMIN, User.is_active.is_(True))
        )
        for (admin_id,) in admin_result.all():
            if admin_id == current_user.id:
                continue
            await notify_user(
                db,
                user_id=admin_id,
                type=NotificationType.ORDER_DISPUTED,
                title="订单争议待处理",
                content=f"订单 #{order.id}「{order.game_name}」被 {current_user.username} 发起争议",
                link=f"/admin/dispatch/{order.id}",
                ref_id=order.id,
            )

    await broadcast_order_state_changed(
        order_id=order.id,
        status=order.status,
        claim_status=order.claim_status,
        claimed_count=order.claimed_count,
    )

    return OrderResponse.model_validate(order)


@router.put(
    "/{order_id}/pay",
    response_model=OrderResponse,
    summary="确认支付",
    description="模拟支付订单",
)
async def pay_order(
    order_id: int,
    current_user: CurrentUser,
    db: DatabaseSession,
) -> OrderResponse:
    """Simulate payment for an order. Only order owner can pay."""
    order_service = get_order_service(db)
    order = await order_service.pay_order(order_id, current_user)
    return OrderResponse.model_validate(order)


@router.put(
    "/{order_id}/refund",
    response_model=OrderResponse,
    summary="退款",
    description="管理员退款（订单须为已取消或争议状态）",
)
async def refund_order(
    order_id: int,
    current_user: CurrentUser,
    db: DatabaseSession,
) -> OrderResponse:
    """Refund a paid order. Admin only, order must be CANCELLED or DISPUTED."""
    order_service = get_order_service(db)
    order = await order_service.refund_order(order_id, current_user)
    return OrderResponse.model_validate(order)


@router.put("/{order_id}/claim-control", response_model=OrderResponse, summary="订单抢单控制")
async def claim_control(order_id: int, payload: ClaimControlRequest, current_user: CurrentUser, db: DatabaseSession) -> OrderResponse:
    order = await get_order_service(db).claim_control(order_id, payload.action, current_user)
    await broadcast_order_state_changed(
        order_id=order.id,
        status=order.status,
        claim_status=order.claim_status,
        claimed_count=order.claimed_count,
    )
    return OrderResponse.model_validate(order)


@router.delete(
    "/{order_id}",
    response_model=MessageResponse,
    summary="删除订单",
    description="删除订单（仅限管理员）",
)
async def delete_order(
    order_id: int,
    current_user: CurrentUser,
    db: DatabaseSession,
) -> MessageResponse:
    """
    Delete an order (admin only).

    This is a soft operation - prefer using cancel/dispute for normal workflows.
    """
    if current_user.role != UserRole.ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="权限不足，只有管理员才能删除订单",
        )

    order_service = get_order_service(db)

    await order_service.delete_order(order_id, current_user)
    return MessageResponse(message="订单已删除", success=True)
