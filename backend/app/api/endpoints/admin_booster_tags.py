"""管理员：打手标签 CRUD。

路由前缀 ``/admin/booster-tags``，全部要求 ``get_current_admin``。
删除为硬删除，``users.booster_tag_id`` 由 FK ON DELETE SET NULL 自动清空；
标签停用/删除不会阻断接单，订单展示侧统一返回 null。
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.api.deps import DatabaseSession, get_current_admin
from app.models.booster_tag import BoosterTag
from app.models.user import User
from app.schemas.booster_tag import (
    BoosterTagAdminItem,
    BoosterTagAdminListResponse,
    BoosterTagCreate,
    BoosterTagUpdate,
)

router = APIRouter(prefix="/admin/booster-tags", tags=["admin-booster-tags"])

_DUPLICATE_NAME_DETAIL = "标签名称已存在"


async def _get_tag_or_404(db, tag_id: int) -> BoosterTag:
    tag = await db.get(BoosterTag, tag_id)
    if tag is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="标签不存在",
        )
    return tag


async def _ensure_name_available(
    db, name: str, *, exclude_id: int | None = None
) -> None:
    query = select(BoosterTag.id).where(BoosterTag.name == name)
    if exclude_id is not None:
        query = query.where(BoosterTag.id != exclude_id)
    existing_id = (await db.execute(query.limit(1))).scalar_one_or_none()
    if existing_id is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_DUPLICATE_NAME_DETAIL,
        )


def _admin_item(tag: BoosterTag) -> BoosterTagAdminItem:
    return BoosterTagAdminItem.model_validate(tag)


@router.get(
    "",
    response_model=BoosterTagAdminListResponse,
    summary="标签列表（含停用）",
)
async def list_booster_tags(
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
) -> BoosterTagAdminListResponse:
    result = await db.execute(
        select(BoosterTag).order_by(BoosterTag.sort_order.asc(), BoosterTag.id.asc())
    )
    return BoosterTagAdminListResponse(
        items=[_admin_item(tag) for tag in result.scalars().all()]
    )


@router.post(
    "",
    response_model=BoosterTagAdminItem,
    status_code=status.HTTP_201_CREATED,
    summary="创建标签",
)
async def create_booster_tag(
    payload: BoosterTagCreate,
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
) -> BoosterTagAdminItem:
    await _ensure_name_available(db, payload.name)
    tag = BoosterTag(
        name=payload.name,
        color=payload.color,
        group_name=payload.group_name,
        sort_order=payload.sort_order,
        is_active=payload.is_active,
    )
    db.add(tag)
    try:
        await db.flush()
    except IntegrityError as exc:
        # 并发创建同名标签时，唯一索引是最终防线。
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_DUPLICATE_NAME_DETAIL,
        ) from exc
    await db.refresh(tag)
    return _admin_item(tag)


@router.put(
    "/{tag_id}",
    response_model=BoosterTagAdminItem,
    summary="修改标签（部分字段）",
)
async def update_booster_tag(
    tag_id: int,
    payload: BoosterTagUpdate,
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
) -> BoosterTagAdminItem:
    tag = await _get_tag_or_404(db, tag_id)
    updates = payload.model_dump(exclude_unset=True)

    for field in ("name", "color", "sort_order", "is_active"):
        if field in updates and updates[field] is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"字段 {field} 不能为 null",
            )
    if "name" in updates:
        await _ensure_name_available(db, updates["name"], exclude_id=tag.id)

    for field, value in updates.items():
        setattr(tag, field, value)

    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_DUPLICATE_NAME_DETAIL,
        ) from exc
    await db.refresh(tag)
    return _admin_item(tag)


@router.delete(
    "/{tag_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="删除标签（硬删除）",
)
async def delete_booster_tag(
    tag_id: int,
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
) -> Response:
    tag = await _get_tag_or_404(db, tag_id)
    await db.delete(tag)
    await db.flush()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
