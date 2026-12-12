"""后台「嫌疑打手」接口（老板 2026-12-11 需求）。

只读聚合：把库里既有的接单/撤销/赔付/售后/交付节奏数据汇总成嫌疑列表，
让老板不再需要把订单号发给管理员人工排查。

边界（重要）：
- 不提供「一键封号」：处置仍走既有 ``PUT /admin/users/{id}/restriction``
  的 ``can_accept``，让管理员在用户详情里确认后操作。
- 不自动拦截：本接口只读，任何写操作都不在这里发生。
"""

from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import DatabaseSession, get_current_admin
from app.models.user import User
from app.services.booster_risk_service import (
    DEFAULT_AFTER_SALE_COUNT_THRESHOLD,
    DEFAULT_CANCEL_MIN_SAMPLES,
    DEFAULT_CANCEL_RATE_THRESHOLD,
    DEFAULT_FAST_DELIVERY_COUNT_THRESHOLD,
    DEFAULT_PENALTY_COUNT_THRESHOLD,
    SUSPICIOUS_FAST_DELIVERY_SECONDS,
    RiskThresholds,
    get_booster_risk_service,
)

router = APIRouter(prefix="/admin/risk", tags=["admin-risk"])

# 规则标识 → 中文名，前端据此渲染命中标签。
RULE_LABELS: dict[str, str] = {
    "high_cancel_rate": "撤销率偏高",
    "fast_delivery": "接单后极快交付",
    "penalty_deducted": "被扣赔付/售后款",
    "after_sale": "售后发起偏多",
}

# 状态枚举 → 中文名。反查结果直接给中文，禁止把 CLAIMED/SETTLED 这类
# 枚举值甩给管理员看（老板 2026-12-12：看不懂）。
ORDER_STATUS_LABELS: dict[str, str] = {
    "PENDING": "待接单",
    "LOCKED": "进行中",
    "DELIVERED": "待确认",
    "COMPLETED": "已完成",
    "DISPUTED": "争议中",
    "CANCELLED": "已取消",
}

CLAIM_STATUS_LABELS: dict[str, str] = {
    "CLAIMED": "进行中",
    "DELIVERED": "已交付待审核",
    "SETTLED": "已结算",
    "CANCELLED": "已撤销",
}


class TimelineStep(BaseModel):
    """时间轴上的一个节点。"""

    key: str = Field(description="节点标识：published/claimed/delivered/approved/settled")
    label: str = Field(description="节点中文名")
    at: str | None = Field(default=None, description="节点时间（UTC，ISO 8601）；未到达为 null")
    gap_seconds: int | None = Field(
        default=None, description="距上一个已到达节点的秒数；首节点或未到达为 null"
    )
    anomalous: bool = Field(
        default=False, description="该节点时间早于上一节点（数据异常，如人工修单）"
    )


class OrderTimeline(BaseModel):
    """订单/名额的全流程时间轴与各段耗时。"""

    steps: list[TimelineStep] = Field(description="按时间顺序的节点")
    total_seconds: int | None = Field(
        default=None, description="从发布到最远已到达节点的总秒数"
    )


class RiskBoosterItem(BaseModel):
    """嫌疑打手一行。"""

    booster_id: int = Field(description="打手用户ID")
    username: str = Field(description="打手用户名")
    deposit_balance: Decimal = Field(description="当前保证金余额")
    credit_score: int | None = Field(default=None, description="信用分（可能未结算过，为 null）")
    total_claims: int = Field(default=0, description="窗口内接单名额数")
    cancelled_claims: int = Field(default=0, description="窗口内被撤销的名额数")
    cancel_rate: float = Field(default=0.0, description="撤销率（0-1）")
    penalty_count: int = Field(default=0, description="窗口内被扣赔付/售后款次数")
    penalty_amount: Decimal = Field(default=Decimal("0.00"), description="窗口内被扣款合计（元）")
    after_sale_count: int = Field(default=0, description="窗口内被发起售后次数")
    fast_delivery_count: int = Field(default=0, description="窗口内极快交付次数")
    hit_rules: list[str] = Field(default_factory=list, description="命中的规则 key")
    hit_rule_labels: list[str] = Field(default_factory=list, description="命中规则的中文名")
    evidence: dict[str, list[int]] = Field(
        default_factory=dict, description="规则 key → 相关订单号（最多 10 条）"
    )


class RiskBoosterListResponse(BaseModel):
    """嫌疑打手列表响应。"""

    days: int = Field(description="统计窗口天数")
    scanned_boosters: int = Field(description="窗口内有接单记录的打手数（分母）")
    total: int = Field(description="返回条数")
    items: list[RiskBoosterItem] = Field(description="嫌疑打手（按命中规则数、扣款金额降序）")
    rule_labels: dict[str, str] = Field(description="规则 key 到中文名的映射")
    fast_delivery_seconds: int = Field(description="「极快交付」判定阈值（秒）")
    thresholds: dict[str, float] = Field(description="本次扫描使用的阈值")


class RiskEvidenceItem(BaseModel):
    """一个名额的明细行。"""

    order_id: int
    game_name: str | None = None
    price: str
    claim_status: str
    claim_status_label: str = ""
    order_status: str
    order_status_label: str = ""
    claimed_at: str | None = None
    delivered_at: str | None = None
    approved_at: str | None = None
    settled_at: str | None = None
    claim_to_deliver_seconds: int | None = Field(
        default=None, description="接单到交付的秒数；未交付为 null"
    )
    timeline: OrderTimeline


class RiskEvidenceResponse(BaseModel):
    """证据下钻响应。"""

    booster_id: int
    days: int
    items: list[RiskEvidenceItem]


class OrderLookupOrderInfo(BaseModel):
    """反查到的订单基本信息。"""

    id: int
    title: str | None = None
    game_name: str | None = None
    price: str
    status: str
    status_label: str = Field(description="订单状态中文名")
    created_at: str | None = None
    publisher_name: str | None = Field(default=None, description="发单人用户名")
    publisher_id: int | None = Field(default=None, description="发单人用户ID")
    max_claims: int = Field(default=1, description="名额上限")
    claimed_count: int = Field(default=0, description="已接名额数")


class OrderLookupClaim(BaseModel):
    """该订单上某个名额的接单人 + 本单表现 + 历史画像。"""

    booster_id: int
    booster_name: str
    claim_status: str = Field(description="名额状态：CLAIMED/DELIVERED/SETTLED/CANCELLED")
    claim_status_label: str = Field(description="名额状态中文名")
    claimed_at: str | None = None
    delivered_at: str | None = None
    approved_at: str | None = None
    settled_at: str | None = None
    claim_to_deliver_seconds: int | None = Field(
        default=None, description="接单到交付秒数；未交付为 null"
    )
    timeline: OrderTimeline = Field(description="发布→接单→交付→审核→结算 各段耗时")
    approved_deduction: str | None = Field(default=None, description="审核时扣除的炸单赔偿")
    delivery_rejection_reason: str | None = Field(
        default=None, description="交付被驳回的原因（最近一次）"
    )
    delivery_rejected_at: str | None = Field(
        default=None, description="交付被驳回的时间（最近一次）"
    )
    penalty_on_this_order: str = Field(
        default="0.00", description="本单实际扣划的打手款项合计"
    )
    # 历史画像（窗口内，与嫌疑列表同口径）
    deposit_balance: str = "0.00"
    credit_score: int | None = None
    total_claims: int = 0
    cancelled_claims: int = 0
    cancel_rate: float = 0.0
    penalty_count: int = 0
    penalty_amount: str = "0.00"
    after_sale_count: int = 0
    fast_delivery_count: int = 0
    hit_rules: list[str] = Field(default_factory=list, description="命中的规则 key")
    hit_rule_labels: list[str] = Field(default_factory=list, description="规则中文名")


class OrderLookupResponse(BaseModel):
    """订单号反查结果。"""

    order: OrderLookupOrderInfo
    has_claim: bool = Field(description="该订单是否已被接单")
    claims: list[OrderLookupClaim] = Field(
        default_factory=list, description="各名额的接单人（未被接单时为空）"
    )
    profile_days: int = Field(description="历史画像统计窗口天数")


@router.get(
    "/boosters",
    response_model=RiskBoosterListResponse,
    summary="嫌疑打手列表",
)
async def list_risk_boosters(
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
    days: int = Query(30, ge=1, le=180, description="统计窗口天数"),
    only_hits: bool = Query(True, description="只看命中规则的；false 返回窗口内全部有接单记录的打手"),
    limit: int = Query(100, ge=1, le=500),
    cancel_rate: float = Query(
        DEFAULT_CANCEL_RATE_THRESHOLD, ge=0, le=1, description="撤销率阈值"
    ),
    cancel_min_samples: int = Query(
        DEFAULT_CANCEL_MIN_SAMPLES, ge=1, le=100, description="撤销率规则的最小样本数"
    ),
    penalty_count: int = Query(
        DEFAULT_PENALTY_COUNT_THRESHOLD, ge=1, le=100, description="扣款次数阈值"
    ),
    after_sale_count: int = Query(
        DEFAULT_AFTER_SALE_COUNT_THRESHOLD, ge=1, le=100, description="售后次数阈值"
    ),
    fast_delivery_count: int = Query(
        DEFAULT_FAST_DELIVERY_COUNT_THRESHOLD, ge=1, le=100, description="极快交付次数阈值"
    ),
) -> RiskBoosterListResponse:
    """按窗口聚合出疑似问题打手。

    规则分开列、不合成总分：接单后极快交付（疑似假交付）与撤销/扣款密集
    （履约质量差）是两类不同问题，合成单一分数会互相稀释，管理员也无法
    判断重点。每一项都带证据订单号，可直接点进去看。
    """
    thresholds = RiskThresholds(
        cancel_rate=cancel_rate,
        cancel_min_samples=cancel_min_samples,
        penalty_count=penalty_count,
        after_sale_count=after_sale_count,
        fast_delivery_count=fast_delivery_count,
    )
    service = get_booster_risk_service(db)
    # 分母：窗口内有接单记录的打手数，让管理员知道「命中几条 / 总共几个」。
    scanned = await service.scan(
        days=days, thresholds=thresholds, only_hits=False, limit=10_000
    )
    rows = await service.scan(
        days=days, thresholds=thresholds, only_hits=only_hits, limit=limit
    )

    items = [
        RiskBoosterItem(
            booster_id=row.booster_id,
            username=row.username,
            deposit_balance=row.deposit_balance,
            credit_score=row.credit_score,
            total_claims=row.total_claims,
            cancelled_claims=row.cancelled_claims,
            cancel_rate=row.cancel_rate,
            penalty_count=row.penalty_count,
            penalty_amount=row.penalty_amount,
            after_sale_count=row.after_sale_count,
            fast_delivery_count=row.fast_delivery_count,
            hit_rules=row.hit_rules,
            hit_rule_labels=[RULE_LABELS.get(key, key) for key in row.hit_rules],
            evidence=row.evidence,
        )
        for row in rows
    ]
    return RiskBoosterListResponse(
        days=days,
        scanned_boosters=len(scanned),
        total=len(items),
        items=items,
        rule_labels=RULE_LABELS,
        fast_delivery_seconds=SUSPICIOUS_FAST_DELIVERY_SECONDS,
        thresholds={
            "cancel_rate": cancel_rate,
            "cancel_min_samples": float(cancel_min_samples),
            "penalty_count": float(penalty_count),
            "after_sale_count": float(after_sale_count),
            "fast_delivery_count": float(fast_delivery_count),
        },
    )


@router.get(
    "/boosters/{booster_id}/evidence",
    response_model=RiskEvidenceResponse,
    summary="嫌疑打手订单明细（证据下钻）",
)
async def risk_booster_evidence(
    booster_id: int,
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
    days: int = Query(30, ge=1, le=180),
) -> RiskEvidenceResponse:
    """返回该打手窗口内的名额明细（含接单→交付耗时），供管理员核对。"""
    service = get_booster_risk_service(db)
    payload = await service.booster_evidence(booster_id, days=days)
    items = []
    for item in payload["items"]:
        item["claim_status_label"] = CLAIM_STATUS_LABELS.get(
            item["claim_status"], item["claim_status"]
        )
        item["order_status_label"] = ORDER_STATUS_LABELS.get(
            item["order_status"], item["order_status"]
        )
        items.append(RiskEvidenceItem(**item))
    return RiskEvidenceResponse(
        booster_id=payload["booster_id"],
        days=payload["days"],
        items=items,
    )


@router.get(
    "/order-lookup",
    response_model=OrderLookupResponse,
    summary="按订单号反查接单打手",
    description=(
        "老板把订单号发过来时用它一步查出：这单谁接的、本单表现（撤销/交付耗时/"
        "扣款/驳回原因）、以及该打手在统计窗口内的历史风险画像。订单本身不受"
        "窗口限制，旧单也能查。"
    ),
)
async def lookup_order_booster(
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
    order_id: int = Query(ge=1, description="订单号"),
    days: int = Query(30, ge=1, le=180, description="历史画像统计窗口天数"),
) -> OrderLookupResponse:
    """按订单号反查接单打手及风险画像。

    与嫌疑列表同口径（复用同一聚合 service），避免两处数字不一致。
    """
    service = get_booster_risk_service(db)
    payload = await service.lookup_by_order_id(order_id, days=days)
    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"订单 #{order_id} 不存在",
        )
    claims = [
        OrderLookupClaim(
            **item,
            claim_status_label=CLAIM_STATUS_LABELS.get(
                item.get("claim_status", ""), item.get("claim_status", "")
            ),
            hit_rule_labels=[RULE_LABELS.get(k, k) for k in item.get("hit_rules", [])],
        )
        for item in payload["claims"]
    ]
    order_info = payload["order"]
    order_info["status_label"] = ORDER_STATUS_LABELS.get(
        order_info.get("status", ""), order_info.get("status", "")
    )
    return OrderLookupResponse(
        order=OrderLookupOrderInfo(**order_info),
        has_claim=payload["has_claim"],
        claims=claims,
        profile_days=payload["profile_days"],
    )


# =============================================================================
# 打手反查：输入打手 ID / 昵称 → 他的风险画像 + 接单列表
# =============================================================================


class BoosterLookupClaimItem(BaseModel):
    """打手反查里的单条接单记录（含全流程时间轴）。"""

    order_id: int
    title: str | None = None
    game_name: str | None = None
    price: str = "0.00"
    order_status: str = ""
    order_status_label: str = ""
    claim_status: str = ""
    claim_status_label: str = ""
    timeline: OrderTimeline


class BoosterLookupResponse(BaseModel):
    """打手反查结果。"""

    booster_id: int
    username: str
    deposit_balance: str = "0.00"
    credit_score: int | None = None
    # 风险画像（窗口内）
    profile_days: int
    total_claims: int = 0
    cancelled_claims: int = 0
    cancel_rate: float = 0.0
    penalty_count: int = 0
    penalty_amount: str = "0.00"
    after_sale_count: int = 0
    fast_delivery_count: int = 0
    hit_rules: list[str] = Field(default_factory=list)
    hit_rule_labels: list[str] = Field(default_factory=list)
    # 接单列表（分页）
    claims_total: int = 0
    claims_page: int = 1
    claims_page_size: int = 20
    claims: list[BoosterLookupClaimItem] = Field(default_factory=list)


@router.get(
    "/booster-lookup",
    response_model=BoosterLookupResponse,
    summary="按打手 ID 反查风险画像与接单列表",
    description=(
        "管理员输入打手用户 ID，一次拿到：该打手在统计窗口内的风险画像"
        "（与嫌疑列表同口径）+ 他的接单记录列表（支持状态筛选与关键词搜索）。"
    ),
)
async def lookup_booster(
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
    booster_id: int = Query(ge=1, description="打手用户 ID"),
    days: int = Query(30, ge=1, le=180, description="画像统计窗口天数"),
    status_filter: Annotated[
        str | None,
        Query(alias="status", description="按接单状态筛选：CLAIMED/DELIVERED/SETTLED/CANCELLED"),
    ] = None,
    q: Annotated[
        str | None,
        Query(max_length=100, description="搜索订单号、标题或游戏"),
    ] = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
) -> BoosterLookupResponse:
    """按打手 ID 反查：风险画像 + 接单列表（每条带全流程时间轴）。

    画像与嫌疑列表共用同一个聚合 service，避免两处数字对不上；
    接单列表**不按窗口过滤**（要看全历史），画像按窗口。
    """
    from app.models.order import ClaimLifecycleStatus

    target = (
        await db.execute(
            select(User.username).where(User.id == booster_id)
        )
    ).scalar_one_or_none()
    if target is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"用户 #{booster_id} 不存在",
        )

    # 1. 风险画像：复用嫌疑列表的聚合逻辑，取该打手那一行
    risk_service = get_booster_risk_service(db)
    all_rows = await risk_service.scan(
        days=days,
        thresholds=RiskThresholds(),
        only_hits=False,
        limit=10_000,
    )
    profile = next((r for r in all_rows if r.booster_id == booster_id), None)

    # 2. 接单列表：带时间轴，状态筛选值非法时忽略而不是 500
    claim_status = None
    if status_filter:
        try:
            claim_status = ClaimLifecycleStatus(status_filter)
        except ValueError:
            claim_status = None
    raw_claims, total = await risk_service.booster_claims_with_timeline(
        booster_id,
        status=claim_status,
        keyword=q,
        page=page,
        page_size=page_size,
    )

    claims = [
        BoosterLookupClaimItem(
            **item,
            order_status_label=ORDER_STATUS_LABELS.get(
                item["order_status"], item["order_status"]
            ),
            claim_status_label=CLAIM_STATUS_LABELS.get(
                item["claim_status"], item["claim_status"]
            ),
        )
        for item in raw_claims
    ]

    return BoosterLookupResponse(
        booster_id=booster_id,
        username=target,
        deposit_balance=str(profile.deposit_balance) if profile else "0.00",
        credit_score=profile.credit_score if profile else None,
        profile_days=days,
        total_claims=profile.total_claims if profile else 0,
        cancelled_claims=profile.cancelled_claims if profile else 0,
        cancel_rate=profile.cancel_rate if profile else 0.0,
        penalty_count=profile.penalty_count if profile else 0,
        penalty_amount=str(profile.penalty_amount) if profile else "0.00",
        after_sale_count=profile.after_sale_count if profile else 0,
        fast_delivery_count=profile.fast_delivery_count if profile else 0,
        hit_rules=profile.hit_rules if profile else [],
        hit_rule_labels=[
            RULE_LABELS.get(k, k) for k in (profile.hit_rules if profile else [])
        ],
        claims_total=total,
        claims_page=page,
        claims_page_size=page_size,
        claims=claims,
    )
