"""Administrator endpoints for site branding settings."""

from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, File, UploadFile, status

from app.api.deps import DatabaseSession, get_current_admin
from app.api.endpoints.site import get_or_create_site_setting
from app.api.order_events import broadcast_hall_sort_changed
from app.core.config import settings
from app.models.site_setting import SiteSetting
from app.models.user import User
from app.schemas.site_setting import SiteSettingResponse, SiteSettingUpdate
from app.schemas.user import MessageResponse
from app.services.file_service import save_image_upload
from app.services.site_setting_service import invalidate_hall_sort_cache

router = APIRouter(prefix="/admin/site", tags=["admin-site"])


def _remove_site_file(url: str | None) -> None:
    if not url or not url.startswith("/uploads/site/"):
        return
    root = Path(settings.UPLOAD_DIR).resolve()
    candidate = (root / url.removeprefix("/uploads/")).resolve()
    if candidate.parent == root / "site" and candidate.is_file():
        candidate.unlink(missing_ok=True)


@router.put("/settings", response_model=SiteSettingResponse, summary="修改站点设置")
async def update_site_settings(
    payload: SiteSettingUpdate,
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
) -> SiteSetting:
    setting = await get_or_create_site_setting(db)
    setting.site_name = payload.site_name
    setting.site_description = payload.site_description
    # 大厅「今日已接单」区块全站开关：仅当显式传入时才覆盖（None=不改动）
    if payload.hall_recent_claims_enabled is not None:
        setting.hall_recent_claims_enabled = payload.hall_recent_claims_enabled
    # 安全设置：同样仅在显式传入时覆盖
    if payload.registration_captcha_enabled is not None:
        setting.registration_captcha_enabled = payload.registration_captcha_enabled
    if payload.accept_captcha_enabled is not None:
        setting.accept_captcha_enabled = payload.accept_captcha_enabled
    if payload.max_online_devices is not None:
        setting.max_online_devices = payload.max_online_devices
    # 登录保持天数：None=不改动；只影响之后建立的登录会话
    if payload.login_session_days is not None:
        setting.login_session_days = payload.login_session_days
    # 微信扫码登录总开关：None=不改动；显式 False 必须生效
    if payload.wechat_auth_enabled is not None:
        setting.wechat_auth_enabled = payload.wechat_auth_enabled
    # 标题关键词替换规则：None=不改动；[]=关闭全部替换
    if payload.order_title_replacements is not None:
        setting.order_title_replacements = [
            rule.model_dump() for rule in payload.order_title_replacements
        ]
    # 页脚 HTML：字段出现即覆盖（空串=清空不显示），未传字段则保持不变
    if "footer_html" in payload.model_fields_set:
        setting.footer_html = (payload.footer_html or "").strip() or None
    # 申请平台介入提示 HTML：字段出现即覆盖。显式 null 落 NULL（读取侧回退
    # 默认文案），空串落空串（管理员显式清空不显示），未传字段则保持不变。
    if "intervention_notice_html" in payload.model_fields_set:
        setting.intervention_notice_html = payload.intervention_notice_html
    # 新注册默认权限：None=不改动；必须用 is not None 判断，显式 False 要生效
    if payload.registration_default_can_publish is not None:
        setting.registration_default_can_publish = payload.registration_default_can_publish
    if payload.registration_default_can_accept is not None:
        setting.registration_default_can_accept = payload.registration_default_can_accept
    if payload.publish_permission_apply_enabled is not None:
        setting.publish_permission_apply_enabled = payload.publish_permission_apply_enabled
    # 全站发单权限总开关：同样必须用 is not None 判断，显式 False 要生效
    if payload.publish_permission_required is not None:
        setting.publish_permission_required = payload.publish_permission_required
    # 大厅排序模式：None=不改动；只有真正变化时才让在线大厅刷新。
    # 懒创建的新行在 flush 前该属性尚未赋值（Python default 在 INSERT 时生效），
    # 因此旧值按列默认 NEWEST 归一化，避免「本来就是默认值」被误判为变化。
    old_hall_sort_mode = setting.hall_sort_mode or "NEWEST"
    if payload.hall_sort_mode is not None:
        setting.hall_sort_mode = payload.hall_sort_mode
    # 客服 / 社群二维码：字段出现即覆盖（null/空串=清空），未传字段保持不变。
    # 值变化时记下旧文件，flush 后从磁盘删除，避免留下孤儿图片。
    removed_qr_urls: list[str | None] = []
    if "customer_service_qr_url" in payload.model_fields_set:
        new_qr_url = (payload.customer_service_qr_url or "").strip() or None
        if new_qr_url != setting.customer_service_qr_url:
            removed_qr_urls.append(setting.customer_service_qr_url)
        setting.customer_service_qr_url = new_qr_url
    if "community_qr_url" in payload.model_fields_set:
        new_qr_url = (payload.community_qr_url or "").strip() or None
        if new_qr_url != setting.community_qr_url:
            removed_qr_urls.append(setting.community_qr_url)
        setting.community_qr_url = new_qr_url
    setting.updated_by = current_admin.id
    await db.flush()
    await db.refresh(setting)
    for removed_url in removed_qr_urls:
        _remove_site_file(removed_url)
    # 进程内缓存失效：放在 refresh 之后、事务 commit 之前。极端情况下另一个
    # 工作进程/请求可能在本事务提交前的一瞬读到旧值，但缓存 15 秒内自愈，
    # 这个窗口可以接受，且不必为此引入跨进程失效机制。
    invalidate_hall_sort_cache()
    if setting.hall_sort_mode != old_hall_sort_mode:
        # 排序方向变了：广播给在线大厅（post-commit 注册，回滚时自动作废）
        await broadcast_hall_sort_changed(sort_mode=setting.hall_sort_mode)
    return setting


@router.put("/logo", response_model=SiteSettingResponse, summary="上传站点 Logo")
async def upload_site_logo(
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
    logo: UploadFile = File(...),
) -> SiteSetting:
    setting = await get_or_create_site_setting(db)
    old_url = setting.site_logo_url
    new_url = await save_image_upload(
        logo, "site", max_size_bytes=10 * 1024 * 1024, db=db
    )
    setting.site_logo_url = new_url
    setting.updated_by = current_admin.id
    await db.flush()
    _remove_site_file(old_url)
    await db.refresh(setting)
    return setting


@router.delete("/logo", response_model=MessageResponse, summary="删除站点 Logo")
async def delete_site_logo(
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
) -> MessageResponse:
    setting = await get_or_create_site_setting(db)
    old_url = setting.site_logo_url
    setting.site_logo_url = None
    setting.updated_by = current_admin.id
    await db.flush()
    _remove_site_file(old_url)
    return MessageResponse(message="站点 Logo 已恢复默认", success=True)


@router.put(
    "/customer-service-qr",
    response_model=SiteSettingResponse,
    summary="上传客服二维码",
)
async def upload_customer_service_qr(
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
    qr: UploadFile = File(...),
) -> SiteSetting:
    setting = await get_or_create_site_setting(db)
    old_url = setting.customer_service_qr_url
    new_url = await save_image_upload(
        qr, "site", max_size_bytes=10 * 1024 * 1024, db=db
    )
    setting.customer_service_qr_url = new_url
    setting.updated_by = current_admin.id
    await db.flush()
    _remove_site_file(old_url)
    await db.refresh(setting)
    return setting


@router.delete(
    "/customer-service-qr",
    response_model=SiteSettingResponse,
    summary="删除客服二维码",
)
async def delete_customer_service_qr(
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
) -> SiteSetting:
    setting = await get_or_create_site_setting(db)
    old_url = setting.customer_service_qr_url
    setting.customer_service_qr_url = None
    setting.updated_by = current_admin.id
    await db.flush()
    _remove_site_file(old_url)
    await db.refresh(setting)
    return setting


@router.put(
    "/community-qr",
    response_model=SiteSettingResponse,
    summary="上传社群二维码",
)
async def upload_community_qr(
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
    qr: UploadFile = File(...),
) -> SiteSetting:
    setting = await get_or_create_site_setting(db)
    old_url = setting.community_qr_url
    new_url = await save_image_upload(
        qr, "site", max_size_bytes=10 * 1024 * 1024, db=db
    )
    setting.community_qr_url = new_url
    setting.updated_by = current_admin.id
    await db.flush()
    _remove_site_file(old_url)
    await db.refresh(setting)
    return setting


@router.delete(
    "/community-qr",
    response_model=SiteSettingResponse,
    summary="删除社群二维码",
)
async def delete_community_qr(
    db: DatabaseSession,
    current_admin: Annotated[User, Depends(get_current_admin)],
) -> SiteSetting:
    setting = await get_or_create_site_setting(db)
    old_url = setting.community_qr_url
    setting.community_qr_url = None
    setting.updated_by = current_admin.id
    await db.flush()
    _remove_site_file(old_url)
    await db.refresh(setting)
    return setting
