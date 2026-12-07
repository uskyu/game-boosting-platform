"""Administrator user management endpoints."""

from decimal import Decimal, InvalidOperation
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, field_validator
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError

from app.api.deps import DatabaseSession, get_current_admin
from app.core.security import ahash_password
from app.models.order import ClaimLifecycleStatus
from app.models.publish_permission_request import (
    PublishPermissionRequest,
    PublishPermissionStatus,
)
from app.models.user import User, UserRole
from app.models.user_wechat_binding import UserWechatBinding
from app.models.wallet import Wallet, WalletTransactionType
from app.schemas.admin_users import (
    AdminAdjustBalanceRequest,
    AdminResetPasswordRequest,
    AdminUserBalanceResponse,
    AdminUserBalanceSummary,
    AdminUserDetailResponse,
    AdminUserListResponse,
    AdminUserMessageResponse,
    AdminUserResponse,
    AdminUserRestrictionRequest,
    AdminUserStatusRequest,
    AdminUserUpdate,
    BulkPublishPermissionPreviewResponse,
    BulkPublishPermissionRequest,
    BulkPublishPermissionResponse,
)
from app.schemas.order import MyOrderClaimItem, MyOrderClaimListResponse
from app.schemas.wallet import WalletTransactionListResponse, WalletTransactionResponse
from app.services.order_service import get_order_service
from app.services.publish_permission_service import (
    auto_approve_pending_for_all_non_admin,
    auto_approve_pending_for_users,
)
from app.services.user_service import get_user_service
from app.services.wallet_service import get_wallet_service

router = APIRouter(prefix="/admin/users", tags=["admin-users"])


def _summary(wallet: Wallet | None) -> AdminUserBalanceSummary:
    return AdminUserBalanceSummary(
        available=wallet.available_balance if wallet else 0,
        frozen=wallet.frozen_balance if wallet else 0,
        deposit_balance=wallet.deposit_balance if wallet else 0,
        total_income=wallet.total_income if wallet else 0,
        total_withdrawn=wallet.total_withdrawn if wallet else 0,
    )


def _bulk_publish_values(can_publish: bool) -> dict:
    """批量调整发单权限的更新值。

    开通（true）必须同时清除 publish_banned，否则封禁用户拿到 can_publish
    仍然不能发单；禁止（false）只撤销开通，保留封禁标记不动。
    """
    values: dict = {"can_publish": can_publish}
    if can_publish:
        values["publish_banned"] = False
    return values


def _user_response(user: User, wallet: Wallet | None) -> AdminUserResponse:
    return AdminUserResponse(
        id=user.id,
        email=user.email,
        username=user.username,
        role=user.role,
        is_active=user.is_active,
        is_verified=user.is_verified,
        can_publish=user.can_publish,
        publish_banned=user.publish_banned,
        can_accept=user.can_accept,
        created_at=user.created_at,
        booster_quota=user.booster_quota,
        wallet=_summary(wallet),
    )


async def _load_user(user_id: int, db: DatabaseSession) -> User:
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="用户不存在")
    return user


@router.get("", response_model=AdminUserListResponse)
async def list_admin_users(
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    query: str | None = Query(None, max_length=100),
    role: UserRole | None = None,
    is_active: bool | None = None,
    can_publish: bool | None = Query(None),
    publish_banned: bool | None = Query(None),
    can_accept: bool | None = Query(None),
) -> AdminUserListResponse:
    filters = []
    if query and query.strip():
        term = f"%{query.strip()}%"
        filters.append(or_(User.email.ilike(term), User.username.ilike(term)))
    if role is not None:
        filters.append(User.role == role)
    if is_active is not None:
        filters.append(User.is_active.is_(is_active))
    # 权限筛选必须在 SQL 里做：前端过滤只能覆盖当前页，分页总数会算错
    if can_publish is not None:
        filters.append(User.can_publish.is_(can_publish))
    if publish_banned is not None:
        filters.append(User.publish_banned.is_(publish_banned))
    if can_accept is not None:
        filters.append(User.can_accept.is_(can_accept))

    total = int((await db.execute(select(func.count(User.id)).where(*filters))).scalar_one())
    result = await db.execute(
        select(User, Wallet).outerjoin(Wallet, Wallet.user_id == User.id)
        .where(*filters).order_by(User.created_at.desc(), User.id.desc())
        .offset((page - 1) * page_size).limit(page_size)
    )
    items = [_user_response(user, wallet) for user, wallet in result.all()]
    pages = (total + page_size - 1) // page_size if total else 0
    return AdminUserListResponse(items=items, total=total, page=page, page_size=page_size, pages=pages)


@router.post(
    "/bulk-publish-permission",
    response_model=BulkPublishPermissionResponse,
    summary="批量调整发单权限",
)
async def bulk_update_publish_permission(
    payload: BulkPublishPermissionRequest,
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
) -> BulkPublishPermissionResponse:
    """批量解禁/禁止发单：勾选用户或全部未禁用非管理员账号。

    开通发单权限时顺带把这些用户待审核的自助申请置为已通过
    （decision_reason=管理员直接开通）；批量场景不逐人发通知。
    """
    if payload.scope == "selected":
        # 去重，避免重复 id 把 skipped 算重；ADMIN 与不存在的 id 计入 skipped
        unique_ids = sorted(set(payload.user_ids or []))
        result = await db.execute(
            select(User.id).where(
                User.id.in_(unique_ids),
                User.role != UserRole.ADMIN,
            )
        )
        target_ids = [int(uid) for uid in result.scalars().all()]
        skipped = len(unique_ids) - len(target_ids)
        if target_ids:
            values = _bulk_publish_values(payload.can_publish)
            await db.execute(
                update(User).where(User.id.in_(target_ids)).values(**values)
            )
            if payload.can_publish:
                await auto_approve_pending_for_users(db, current_admin.id, target_ids)
        return BulkPublishPermissionResponse(updated=len(target_ids), skipped=skipped)

    # 全量分支：一条 UPDATE 直接改库，不把全部非管理员 ID 物化进内存
    result = await db.execute(
        update(User)
        .where(
            User.role != UserRole.ADMIN,
            User.is_active.is_(True),
        )
        .values(**_bulk_publish_values(payload.can_publish))
    )
    updated = int(result.rowcount or 0)
    if payload.can_publish:
        await auto_approve_pending_for_all_non_admin(db, current_admin.id)
    return BulkPublishPermissionResponse(updated=updated, skipped=0)


@router.get(
    "/bulk-publish-permission/preview",
    response_model=BulkPublishPermissionPreviewResponse,
    summary="全量批量调整发单权限影响预览",
)
async def preview_bulk_update_publish_permission(
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
) -> BulkPublishPermissionPreviewResponse:
    """全量操作会影响多少启用中的非管理员，其中多少人当前有待审核申请。"""
    eligible = int(
        (
            await db.execute(
                select(func.count(User.id)).where(
                    User.role != UserRole.ADMIN,
                    User.is_active.is_(True),
                )
            )
        ).scalar_one()
    )
    pending = int(
        (
            await db.execute(
                select(func.count(PublishPermissionRequest.user_id.distinct()))
                .select_from(PublishPermissionRequest)
                .join(User, User.id == PublishPermissionRequest.user_id)
                .where(
                    PublishPermissionRequest.status == PublishPermissionStatus.PENDING,
                    User.role != UserRole.ADMIN,
                    User.is_active.is_(True),
                )
            )
        ).scalar_one()
    )
    return BulkPublishPermissionPreviewResponse(eligible=eligible, pending=pending)


@router.get("/{user_id}", response_model=AdminUserDetailResponse)
async def get_admin_user(
    user_id: int,
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
) -> AdminUserDetailResponse:
    user = await _load_user(user_id, db)
    wallet = (await db.execute(select(Wallet).where(Wallet.user_id == user_id))).scalar_one_or_none()
    return AdminUserDetailResponse(**_user_response(user, wallet).model_dump(), phone=user.phone, bio=user.bio)


@router.patch("/{user_id}", response_model=AdminUserDetailResponse)
async def update_admin_user(
    user_id: int,
    payload: AdminUserUpdate,
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
) -> AdminUserDetailResponse:
    user = await _load_user(user_id, db)
    data = payload.model_dump(exclude_unset=True)
    # 显式传 publish_banned=null 视为不修改，避免把非空列写成 NULL；
    # 其余已传字段语义保持不变。
    if "publish_banned" in data and data["publish_banned"] is None:
        data.pop("publish_banned")
        payload = AdminUserUpdate(**data)
    if not data:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="没有可更新的字段")
    # 「开通发单」与「封禁发单」是互斥语义：同时为 true 会让最终状态取决于
    # 字段应用顺序，直接在入口拒绝，和 restrictions 端点保持一致。
    if data.get("can_publish") is True and data.get("publish_banned") is True:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="不能同时开通和封禁发单",
        )
    if data.get("role") is not None:
        if user_id == current_admin.id and data["role"] != UserRole.ADMIN:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="不能降级自己的管理员角色")
        if data["role"] not in (UserRole.ADMIN, UserRole.BOOSTER):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="角色仅支持 管理员/打手 两种")
    new_username = data.get("username")
    if new_username is not None and new_username != user.username:
        duplicate = await db.execute(
            select(User.id).where(User.username == new_username, User.id != user.id)
        )
        if duplicate.scalar_one_or_none() is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="用户名已被占用")
    try:
        # 管理员后台改名不受 90 天冷却限制
        user = await get_user_service(db).update_user(user, payload, bypass_username_cooldown=True)
    except IntegrityError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="用户名已被占用") from exc
    # 管理员直接开通发单权限时，同时解除封禁并顺带通过待审核的自助申请；
    # 仅撤销开通（false）时保留封禁标记。
    if data.get("can_publish") is True:
        user.publish_banned = False
        await auto_approve_pending_for_users(db, current_admin.id, [user.id])
    wallet = (await db.execute(select(Wallet).where(Wallet.user_id == user_id))).scalar_one_or_none()
    return AdminUserDetailResponse(**_user_response(user, wallet).model_dump(), phone=user.phone, bio=user.bio)


@router.post("/{user_id}/reset-password", response_model=AdminUserMessageResponse)
async def reset_admin_user_password(
    user_id: int,
    payload: AdminResetPasswordRequest,
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
) -> AdminUserMessageResponse:
    user = await _load_user(user_id, db)
    if user.role == UserRole.ADMIN:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="管理员密码不能在用户管理中重置，请本人到设置页验证当前密码后修改",
        )
    from app.core.post_commit import run_after_commit
    from app.services import user_session_service
    from app.services.connection_manager import get_connection_manager

    user.hashed_password = await ahash_password(payload.password)
    # 会话版本自增：被盗号场景下，重置密码必须同时让攻击者手里的令牌失效，
    # 否则改完密码盗号者照样能用。管理员自己不受影响（不重置自己的密码）。
    user.token_version += 1
    await user_session_service.revoke_all(db, user_id, "admin_reset")
    # 密码由管理员重置 = 账号控制权已交回管理员，原微信绑定一并解除，
    # 避免旧微信继续扫码进入该账号。与密码更新同一个事务提交。
    wechat_result = await db.execute(
        delete(UserWechatBinding).where(UserWechatBinding.user_id == user_id)
    )
    removed_wechat_binding = bool(wechat_result.rowcount)
    await db.flush()
    await run_after_commit(
        lambda: get_connection_manager().close_user_connections(user_id)
    )
    message = (
        "密码已重置，微信绑定已解除，该用户已退出登录"
        if removed_wechat_binding
        else "密码已重置，该用户已退出登录"
    )
    return AdminUserMessageResponse(message=message)


@router.post("/{user_id}/status", response_model=AdminUserDetailResponse)
async def set_admin_user_status(
    user_id: int,
    payload: AdminUserStatusRequest,
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
) -> AdminUserDetailResponse:
    user = await _load_user(user_id, db)
    if user.id == current_admin.id and not payload.is_active:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="不能禁用自己的账户")
    user.is_active = payload.is_active
    if not payload.is_active:
        # 禁用账号：吊销全部设备会话，并断开已建立的 WebSocket
        # （旧实现只挡住新请求，已有长连接会继续收消息）。
        from app.core.post_commit import run_after_commit
        from app.services import user_session_service
        from app.services.connection_manager import get_connection_manager

        await user_session_service.revoke_all(db, user_id, "disabled")
        await run_after_commit(
            lambda: get_connection_manager().close_user_connections(
                user_id, reason="account disabled"
            )
        )
    await db.flush()
    wallet = (await db.execute(select(Wallet).where(Wallet.user_id == user_id))).scalar_one_or_none()
    return AdminUserDetailResponse(**_user_response(user, wallet).model_dump(), phone=user.phone, bio=user.bio)


@router.post("/{user_id}/restrictions", response_model=AdminUserDetailResponse)
async def set_admin_user_restrictions(
    user_id: int,
    payload: AdminUserRestrictionRequest,
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
) -> AdminUserDetailResponse:
    """单独禁止/恢复某用户的发单或接单权限，与全局封号解耦。"""
    user = await _load_user(user_id, db)
    if user_id == current_admin.id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="不能给自己设置管控限制")
    data = payload.model_dump(exclude_unset=True)
    updates = {
        k: v
        for k, v in data.items()
        if k in ("can_publish", "can_accept", "publish_banned") and v is not None
    }
    if not updates:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="没有可更新的限制字段")
    # 开通与封禁互斥；同时为 true 时不能靠字段顺序决定最终状态。
    if updates.get("can_publish") is True and updates.get("publish_banned") is True:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="不能同时开通和封禁发单",
        )
    # 开通发单权限同时解除封禁；单独传 publish_banned=false 只解封、不动开通。
    if updates.get("can_publish") is True:
        updates["publish_banned"] = False
    for field, value in updates.items():
        setattr(user, field, value)
    # 管理员直接解禁发单时，顺带把待审核申请置为通过；禁发单不影响申请
    if updates.get("can_publish") is True:
        await auto_approve_pending_for_users(db, current_admin.id, [user.id])
    await db.flush()
    wallet = (await db.execute(select(Wallet).where(Wallet.user_id == user_id))).scalar_one_or_none()
    return AdminUserDetailResponse(**_user_response(user, wallet).model_dump(), phone=user.phone, bio=user.bio)


@router.post("/{user_id}/adjust-balance", response_model=AdminUserBalanceResponse)
async def adjust_admin_user_balance(
    user_id: int,
    payload: AdminAdjustBalanceRequest,
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
) -> AdminUserBalanceResponse:
    await _load_user(user_id, db)
    wallet_service = get_wallet_service(db)
    wallet = await wallet_service.get_or_create_wallet(user_id)
    transaction = await wallet_service.admin_adjust(
        wallet, amount=payload.amount, operator_id=current_admin.id, reason=payload.reason
    )
    await db.refresh(wallet)
    return AdminUserBalanceResponse(
        available=wallet.available_balance,
        frozen=wallet.frozen_balance,
        deposit_balance=wallet.deposit_balance,
        total_income=wallet.total_income,
        total_withdrawn=wallet.total_withdrawn,
        transaction_id=transaction.id,
    )


class AdminAdjustDepositRequest(BaseModel):
    """管理员调保证金请求：有符号金额（正存入 / 负扣出），备注必填。"""

    delta: Decimal
    remark: str

    @field_validator("remark")
    @classmethod
    def validate_remark(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("请填写调整备注")
        return value

    @field_validator("delta", mode="before")
    @classmethod
    def validate_delta(cls, value: object) -> Decimal:
        try:
            amount = Decimal(str(value).replace("¥", "").replace("元", "").replace(",", "").strip())
        except (InvalidOperation, ValueError) as exc:
            raise ValueError("调整金额必须是有效数字") from exc
        if not amount.is_finite():
            raise ValueError("调整金额必须是有效数字")
        return amount


@router.post("/{user_id}/adjust-deposit", response_model=AdminUserBalanceResponse)
async def adjust_admin_user_deposit(
    user_id: int,
    payload: AdminAdjustDepositRequest,
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
) -> AdminUserBalanceResponse:
    """管理员调整用户保证金（独立余额池，不动可用余额）。

    delta 为正存入、为负扣出；扣出后保证金不得为负（否则 400），
    每次调整都会落一条 WalletTransaction 流水。
    """
    await _load_user(user_id, db)
    wallet_service = get_wallet_service(db)
    wallet = await wallet_service.get_or_create_wallet(user_id)
    transaction = await wallet_service.adjust_deposit(
        wallet,
        delta=payload.delta,
        tx_type=(
            WalletTransactionType.DEPOSIT_TRANSFER_IN
            if payload.delta > 0
            else WalletTransactionType.DEPOSIT_TRANSFER_OUT
        ),
        operator_id=current_admin.id,
        remark=payload.remark,
    )
    await db.refresh(wallet)
    return AdminUserBalanceResponse(
        available=wallet.available_balance,
        frozen=wallet.frozen_balance,
        deposit_balance=wallet.deposit_balance,
        total_income=wallet.total_income,
        total_withdrawn=wallet.total_withdrawn,
        transaction_id=transaction.id,
    )


@router.get("/{user_id}/orders", response_model=MyOrderClaimListResponse)
async def list_admin_user_orders(
    user_id: int,
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
    status_filter: Annotated[
        ClaimLifecycleStatus | None,
        Query(alias="status", description="按接单状态筛选：CLAIMED/DELIVERED/SETTLED/CANCELLED"),
    ] = None,
    page: Annotated[int, Query(ge=1, description="页码")] = 1,
    page_size: Annotated[int, Query(ge=1, le=100, description="每页数量")] = 20,
    q: Annotated[
        str | None,
        Query(max_length=100, description="搜索订单号、接单记录号、标题、游戏或需求内容"),
    ] = None,
) -> MyOrderClaimListResponse:
    """管理员查看某用户（打手身份）的全部接单记录，支持状态筛选与搜索。"""
    await _load_user(user_id, db)
    items, total = await get_order_service(db).list_my_claims(
        user_id,
        status_filter=status_filter,
        page=page,
        page_size=page_size,
        q=q,
    )
    pages = (total + page_size - 1) // page_size if total > 0 else 0
    return MyOrderClaimListResponse(
        items=[MyOrderClaimItem.model_validate(item) for item in items],
        total=total,
        page=page,
        page_size=page_size,
        pages=pages,
    )


@router.get("/{user_id}/transactions", response_model=WalletTransactionListResponse)
async def list_admin_user_transactions(
    user_id: int,
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> WalletTransactionListResponse:
    """指定用户的余额增减明细（时间倒序，含关联订单号与备注）。"""
    await _load_user(user_id, db)
    wallet_service = get_wallet_service(db)
    transactions, total = await wallet_service.list_transactions(
        user_id, page=page, page_size=page_size
    )
    pages = (total + page_size - 1) // page_size
    return WalletTransactionListResponse(
        items=[WalletTransactionResponse.model_validate(tx) for tx in transactions],
        total=total,
        page=page,
        page_size=page_size,
        pages=pages,
    )
