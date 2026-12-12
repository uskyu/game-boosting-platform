"""后台「嫌疑打手」聚合查询（老板 2026-12-11 需求）。

动机：老板现在发现可疑打手后，需要把订单发给管理员人工排查。这里把已经
存在于库里的行为数据一次性聚合出来，让后台直接看到「谁有问题、问题是
哪几类、证据是哪几单」，不需要新建埋点或后台表。

设计原则：
- **只读**：本服务不做任何写操作，也不自动封号。误判会直接掐断真实打手的
  收入，处置动作仍由管理员在用户管理里手动「禁止接单」。
- **规则分开列，不合成总分**：两类信号性质不同（接单后极快交付＝疑似假
  交付；撤单/被扣款密度高＝履约质量差），合成一个分数会互相稀释，管理员
  也没法判断到底该看哪个。
- **窗口可调**：默认近 30 天，按北京时间自然日回溯。
- **零 N+1**：所有指标用少量 GROUP BY 聚合查询一次取回，再在 Python 里
  按打手合并。

数据来源（全部是既有列，无新增）：
- ``order_claims``：接单时间、交付时间、名额状态（撤销）。
- ``orders``：订单状态、发布时间（算抢单速度）、取消时间。
- ``wallet_transactions``：四类赔付/扣划金额与次数。
- ``order_after_sales``：售后发起次数。
- ``wallets``：当前保证金余额。
- ``users``：信用分与历史统计快照。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import case, func, literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.order import ClaimLifecycleStatus, Order, OrderClaim, OrderStatus
from app.models.order_after_sale import OrderAfterSale
from app.models.user import User, UserRole
from app.models.wallet import Wallet, WalletTransaction, WalletTransactionType

logger = logging.getLogger(__name__)

_ZERO = Decimal("0.00")

# 「接单后极快交付」判定阈值（秒）。真人跑一单绝不可能在 5 分钟内完成，
# 只有直接提交假截图才会这么快。阈值取保守值，避免误报。
SUSPICIOUS_FAST_DELIVERY_SECONDS = 300

# 单条规则的默认命中门槛，可在请求里覆盖。
DEFAULT_CANCEL_RATE_THRESHOLD = 0.25  # 撤销率 ≥ 25%
DEFAULT_CANCEL_MIN_SAMPLES = 4  # 且窗口内至少 4 个名额（避免 1/1 就报警）
DEFAULT_PENALTY_COUNT_THRESHOLD = 2  # 赔付/扣划 ≥ 2 次
DEFAULT_AFTER_SALE_COUNT_THRESHOLD = 2  # 售后 ≥ 2 次
DEFAULT_FAST_DELIVERY_COUNT_THRESHOLD = 2  # 极快交付 ≥ 2 次


@dataclass
class BoosterRiskRow:
    """一个打手的嫌疑聚合结果。

    每项规则独立记账：命中就填证据，不命中就留空。前端据此分行展示，
    不把多个规则压成一个不透明的分数。
    """

    booster_id: int
    username: str
    deposit_balance: Decimal
    credit_score: int | None
    total_claims: int = 0
    cancelled_claims: int = 0
    cancel_rate: float = 0.0
    penalty_count: int = 0
    penalty_amount: Decimal = _ZERO
    after_sale_count: int = 0
    fast_delivery_count: int = 0
    hit_rules: list[str] = field(default_factory=list)
    # rule key -> 该规则对应的订单号（最多保留前若干条，避免响应过大）
    evidence: dict[str, list[int]] = field(default_factory=dict)


@dataclass
class RiskThresholds:
    cancel_rate: float = DEFAULT_CANCEL_RATE_THRESHOLD
    cancel_min_samples: int = DEFAULT_CANCEL_MIN_SAMPLES
    penalty_count: int = DEFAULT_PENALTY_COUNT_THRESHOLD
    after_sale_count: int = DEFAULT_AFTER_SALE_COUNT_THRESHOLD
    fast_delivery_count: int = DEFAULT_FAST_DELIVERY_COUNT_THRESHOLD


class BoosterRiskService:
    """嫌疑打手聚合。只读，不写库。"""

    MAX_EVIDENCE_PER_RULE = 10

    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def scan(
        self,
        *,
        days: int = 30,
        thresholds: RiskThresholds | None = None,
        only_hits: bool = True,
        limit: int = 100,
    ) -> list[BoosterRiskRow]:
        """返回按命中规则数、处罚金额排序的嫌疑打手列表。

        ``only_hits=False`` 时返回窗口内所有有接单记录的打手（用于观察
        阈值是否设置合理，避免「阈值太松 → 永远空列表」的错觉）。
        """
        thresholds = thresholds or RiskThresholds()
        since = datetime.now(timezone.utc) - timedelta(days=max(1, days))
        # 数据库里是 naive UTC，比较前去掉 tzinfo，避免 MySQL 隐式转换
        since_naive = since.replace(tzinfo=None)

        rows: dict[int, BoosterRiskRow] = {}

        await self._collect_claim_stats(rows, since_naive, thresholds)
        if not rows:
            return []
        await self._collect_penalty_stats(rows, since_naive, thresholds)
        await self._collect_after_sale_stats(rows, since_naive, thresholds)
        await self._attach_user_facts(rows)

        result = list(rows.values())
        if only_hits:
            result = [row for row in result if row.hit_rules]
        result.sort(
            key=lambda row: (len(row.hit_rules), row.penalty_amount, row.cancel_rate),
            reverse=True,
        )
        return result[:limit]

    # ------------------------------------------------------------------
    # 名额层：撤销率 + 极快交付
    # ------------------------------------------------------------------
    async def _collect_claim_stats(
        self,
        rows: dict[int, BoosterRiskRow],
        since_naive: datetime,
        thresholds: RiskThresholds,
    ) -> None:
        cancelled = ClaimLifecycleStatus.CANCELLED.value
        settled = ClaimLifecycleStatus.SETTLED.value

        # 一次分组统计：总数 / 撤销数，顺便取打手 ID —— 不做逐人查询。
        stats_stmt = (
            select(
                OrderClaim.booster_id,
                func.count(OrderClaim.id).label("total"),
                func.sum(
                    case((OrderClaim.status == cancelled, 1), else_=0)
                ).label("cancelled"),
                func.sum(
                    case((OrderClaim.status == settled, 1), else_=0)
                ).label("settled"),
            )
            .where(OrderClaim.created_at >= since_naive)
            .group_by(OrderClaim.booster_id)
        )
        for booster_id, total, cancelled_count, _settled in (
            await self._db.execute(stats_stmt)
        ).all():
            total = int(total or 0)
            if total <= 0:
                continue
            cancelled_count = int(cancelled_count or 0)
            rows[int(booster_id)] = BoosterRiskRow(
                booster_id=int(booster_id),
                username="",
                deposit_balance=_ZERO,
                credit_score=None,
                total_claims=total,
                cancelled_claims=cancelled_count,
                cancel_rate=round(cancelled_count / total, 4),
            )

        # 撤销率规则：既要比例高，也要有足够样本，避免 1 单撤 1 单就报警。
        for row in rows.values():
            if (
                row.total_claims >= thresholds.cancel_min_samples
                and row.cancel_rate >= thresholds.cancel_rate
            ):
                row.hit_rules.append("high_cancel_rate")

        # 极快交付：接单到交付 ≤ 阈值秒。只有确实交付过的名额才有 delivered_at。
        fast_seconds = func.timestampdiff(
            # 与 credit_service 同一写法：literal_column 传单位
            literal_column("SECOND"),
            OrderClaim.created_at,
            OrderClaim.delivered_at,
        )
        fast_stmt = (
            select(OrderClaim.booster_id, OrderClaim.order_id)
            .where(
                OrderClaim.created_at >= since_naive,
                OrderClaim.delivered_at.is_not(None),
                fast_seconds >= 0,
                fast_seconds <= SUSPICIOUS_FAST_DELIVERY_SECONDS,
            )
            .order_by(OrderClaim.delivered_at.desc())
        )
        for booster_id, order_id in (await self._db.execute(fast_stmt)).all():
            row = rows.get(int(booster_id))
            if row is None:
                continue
            row.fast_delivery_count += 1
            bucket = row.evidence.setdefault("fast_delivery", [])
            if len(bucket) < self.MAX_EVIDENCE_PER_RULE:
                bucket.append(int(order_id))

        for row in rows.values():
            if row.fast_delivery_count >= thresholds.fast_delivery_count:
                row.hit_rules.append("fast_delivery")

        # 撤销证据：只给命中撤销率的打手回填订单号，其余不打这条查询。
        cancel_hit_ids = [
            row.booster_id for row in rows.values() if "high_cancel_rate" in row.hit_rules
        ]
        if not cancel_hit_ids:
            return
        cancel_stmt = (
            select(OrderClaim.booster_id, OrderClaim.order_id)
            .where(
                OrderClaim.created_at >= since_naive,
                OrderClaim.status == cancelled,
                OrderClaim.booster_id.in_(cancel_hit_ids),
            )
            .order_by(OrderClaim.created_at.desc())
        )
        for booster_id, order_id in (await self._db.execute(cancel_stmt)).all():
            row = rows.get(int(booster_id))
            if row is None:
                continue
            bucket = row.evidence.setdefault("high_cancel_rate", [])
            if len(bucket) < self.MAX_EVIDENCE_PER_RULE:
                bucket.append(int(order_id))

    # ------------------------------------------------------------------
    # 钱包层：赔付/扣划次数与金额
    # ------------------------------------------------------------------
    async def _collect_penalty_stats(
        self,
        rows: dict[int, BoosterRiskRow],
        since_naive: datetime,
        thresholds: RiskThresholds,
    ) -> None:
        penalty_types = (
            WalletTransactionType.COMPENSATION_DEDUCT,
            WalletTransactionType.CANCEL_COMPENSATION_DEDUCT,
            WalletTransactionType.AFTERSALE_DEDUCTION,
            WalletTransactionType.AFTERSALE_DEPOSIT_DEDUCTION,
        )
        stmt = (
            select(
                WalletTransaction.booster_id,
                func.count(WalletTransaction.id).label("cnt"),
                # 金额列存的是负值，取绝对值汇总，便于后台直读
                func.sum(func.abs(WalletTransaction.amount)).label("amount"),
            )
            .where(
                WalletTransaction.created_at >= since_naive,
                WalletTransaction.type.in_(penalty_types),
                WalletTransaction.booster_id.is_not(None),
            )
            .group_by(WalletTransaction.booster_id)
        )
        for booster_id, cnt, amount in (await self._db.execute(stmt)).all():
            row = rows.get(int(booster_id))
            if row is None:
                # 窗口内没有名额记录但被扣过款：同样值得列入
                row = BoosterRiskRow(
                    booster_id=int(booster_id),
                    username="",
                    deposit_balance=_ZERO,
                    credit_score=None,
                )
                rows[int(booster_id)] = row
            row.penalty_count = int(cnt or 0)
            row.penalty_amount = Decimal(str(amount or 0)).quantize(Decimal("0.01"))
            if row.penalty_count >= thresholds.penalty_count:
                row.hit_rules.append("penalty_deducted")

        penalty_hit_ids = [
            row.booster_id for row in rows.values() if "penalty_deducted" in row.hit_rules
        ]
        if not penalty_hit_ids:
            return
        evidence_stmt = (
            select(WalletTransaction.booster_id, WalletTransaction.order_id)
            .where(
                WalletTransaction.created_at >= since_naive,
                WalletTransaction.type.in_(penalty_types),
                WalletTransaction.booster_id.in_(penalty_hit_ids),
                WalletTransaction.order_id.is_not(None),
            )
            .order_by(WalletTransaction.created_at.desc())
        )
        for booster_id, order_id in (await self._db.execute(evidence_stmt)).all():
            row = rows.get(int(booster_id))
            if row is None:
                continue
            bucket = row.evidence.setdefault("penalty_deducted", [])
            if order_id is not None and int(order_id) not in bucket and len(bucket) < self.MAX_EVIDENCE_PER_RULE:
                bucket.append(int(order_id))

    # ------------------------------------------------------------------
    # 售后：发起次数
    # ------------------------------------------------------------------
    async def _collect_after_sale_stats(
        self,
        rows: dict[int, BoosterRiskRow],
        since_naive: datetime,
        thresholds: RiskThresholds,
    ) -> None:
        stmt = (
            select(
                OrderAfterSale.booster_id,
                func.count(OrderAfterSale.id).label("cnt"),
            )
            .where(OrderAfterSale.created_at >= since_naive)
            .group_by(OrderAfterSale.booster_id)
        )
        for booster_id, cnt in (await self._db.execute(stmt)).all():
            row = rows.get(int(booster_id))
            if row is None:
                continue
            row.after_sale_count = int(cnt or 0)
            if row.after_sale_count >= thresholds.after_sale_count:
                row.hit_rules.append("after_sale")

        hit_ids = [row.booster_id for row in rows.values() if "after_sale" in row.hit_rules]
        if not hit_ids:
            return
        evidence_stmt = (
            select(OrderAfterSale.booster_id, OrderAfterSale.order_id)
            .where(
                OrderAfterSale.created_at >= since_naive,
                OrderAfterSale.booster_id.in_(hit_ids),
            )
            .order_by(OrderAfterSale.created_at.desc())
        )
        for booster_id, order_id in (await self._db.execute(evidence_stmt)).all():
            row = rows.get(int(booster_id))
            if row is None:
                continue
            bucket = row.evidence.setdefault("after_sale", [])
            if len(bucket) < self.MAX_EVIDENCE_PER_RULE:
                bucket.append(int(order_id))

    # ------------------------------------------------------------------
    # 用户信息 + 当前保证金（一次 IN 查询）
    # ------------------------------------------------------------------
    async def _attach_user_facts(self, rows: dict[int, BoosterRiskRow]) -> None:
        if not rows:
            return
        ids = list(rows.keys())
        stmt = (
            select(
                User.id,
                User.username,
                User.credit_score,
                func.coalesce(Wallet.deposit_balance, 0).label("deposit_balance"),
            )
            .outerjoin(Wallet, Wallet.user_id == User.id)
            .where(User.id.in_(ids))
        )
        for user_id, username, credit_score, deposit_balance in (
            await self._db.execute(stmt)
        ).all():
            row = rows.get(int(user_id))
            if row is None:
                continue
            row.username = username or f"用户 #{user_id}"
            row.credit_score = int(credit_score) if credit_score is not None else None
            row.deposit_balance = Decimal(str(deposit_balance or 0)).quantize(
                Decimal("0.01")
            )

    # ------------------------------------------------------------------
    # 证据下钻：某个打手的嫌疑订单明细
    # ------------------------------------------------------------------
    async def booster_evidence(
        self, booster_id: int, *, days: int = 30
    ) -> dict[str, Any]:
        """返回该打手窗口内的订单级明细，供后台点开一行查看。"""
        since_naive = (
            datetime.now(timezone.utc) - timedelta(days=max(1, days))
        ).replace(tzinfo=None)
        stmt = (
            select(
                OrderClaim.order_id,
                OrderClaim.status,
                OrderClaim.created_at,
                OrderClaim.delivered_at,
                Order.game_name,
                Order.price,
                Order.status.label("order_status"),
            )
            .join(Order, Order.id == OrderClaim.order_id)
            .where(
                OrderClaim.booster_id == booster_id,
                OrderClaim.created_at >= since_naive,
            )
            .order_by(OrderClaim.created_at.desc())
            .limit(200)
        )
        items = []
        for row in (await self._db.execute(stmt)).all():
            delivered = row.delivered_at
            created = row.created_at
            seconds = None
            if delivered is not None and created is not None:
                delta = delivered - created
                seconds = int(delta.total_seconds())
            items.append(
                {
                    "order_id": int(row.order_id),
                    "game_name": row.game_name,
                    "price": str(row.price),
                    "claim_status": row.status.value
                    if hasattr(row.status, "value")
                    else str(row.status),
                    "order_status": row.order_status.value
                    if hasattr(row.order_status, "value")
                    else str(row.order_status),
                    "claimed_at": row.created_at.isoformat() if row.created_at else None,
                    "delivered_at": delivered.isoformat() if delivered else None,
                    "claim_to_deliver_seconds": seconds,
                }
            )
        return {"booster_id": booster_id, "days": days, "items": items}


def get_booster_risk_service(db: AsyncSession) -> BoosterRiskService:
    return BoosterRiskService(db)
