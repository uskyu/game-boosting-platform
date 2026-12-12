"""Platform-wide site settings (a single logical row)."""

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from app.models.base import Base

if TYPE_CHECKING:
    from app.models.user import User


class SiteSetting(Base):
    """The platform's public branding and description settings."""

    __tablename__ = "site_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False, default=1)
    site_name: Mapped[str] = mapped_column(String(200), nullable=False, default="游戏服务平台")
    site_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    site_logo_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    favicon_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # 客服 / 社群二维码（2026-12-11）：管理员在后台「站点管理」上传，
    # 个人中心「我的服务」里展示给所有用户扫码。两张都是公开资源，
    # 走 /uploads/site/ 普通静态路径，不做签名 URL；NULL 表示后台未配置。
    customer_service_qr_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    community_qr_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # 大厅「今日已接单」区块全站开关：默认开，管理员可在站点设置里整体关闭
    hall_recent_claims_enabled: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=True, server_default="1"
    )
    # 安全设置（2026-10-22）：两个验证码开关 + 同时在线设备上限。
    # 放在站点设置里是为了复用现有单行配置与后台页面；公开可读，前端据此
    # 决定注册页是否渲染验证码、接单弹窗是否提示设备上限。
    registration_captcha_enabled: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=True, server_default="1"
    )
    accept_captcha_enabled: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=False, server_default="0"
    )
    # 0 = 不限制；正数 = 同一账号最多同时登录的设备数，超限挤掉最早登录的
    max_online_devices: Mapped[int] = mapped_column(
        Integer(), nullable=False, default=2, server_default="2"
    )
    # 登录保持天数（2026-11-26）：刷新令牌与设备会话的绝对有效期，1-365 天。
    # 后台修改只影响之后建立的登录会话，已在线的会话保持登录时的到期时间。
    login_session_days: Mapped[int] = mapped_column(
        Integer(), nullable=False, default=7, server_default="7"
    )
    # 微信扫码登录/注册/绑定总开关（2026-12-07）：默认关闭。开启后仍要求
    # 服务端配置了 AppID/AppSecret/回调地址，否则 /auth/wechat/status 会
    # 返回 enabled=false，避免未配置站点把用户引到无效的微信二维码。
    wechat_auth_enabled: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=False, server_default="0"
    )
    # 订单标题关键词替换规则（2026-11-02）：JSON 数组，元素
    # {"original": "名牌", "replacement": "【MP】"}；NULL=默认规则。
    # 发单/改单时由 order_service 按此规则替换标题，聊天订单卡片同步。
    order_title_replacements: Mapped[list[dict] | None] = mapped_column(
        JSON, nullable=True
    )
    # 页脚底部自定义 HTML（2026-11-06）：主要用于展示 ICP 备案号与备案链接。
    # 由管理员在站点设置里填写，前台渲染在整页最底部；NULL/空串 = 不显示。
    footer_html: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 申请平台介入提示（2026-12-03）：后台可编辑，存清洗后的 HTML；
    # NULL 表示使用默认文案，空串表示管理员显式清空不显示。
    intervention_notice_html: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 单账号权限默认值（2026-11-07）：一套代码服务多站。生产站保持默认允许
    # 发单/接单；新站首次部署可通过 env 把发单默认关掉，再让用户自助申请、
    # 管理员审核。后台修改只影响之后注册的新用户，不回溯老用户。
    registration_default_can_publish: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=True, server_default="1"
    )
    registration_default_can_accept: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=True, server_default="1"
    )
    # 是否允许无发单权限的用户自助提交申请；关闭后只能由管理员直接开通。
    publish_permission_apply_enabled: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=True, server_default="1"
    )
    # 全站发单权限总开关（2026-11-12）：true=非管理员必须已开通发单权限
    # （can_publish=true 且 publish_banned=false）才能发单；false=全站开放，
    # 未被封禁发单的非管理员都可发单。管理员始终不受此开关限制。
    publish_permission_required: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=True, server_default="1"
    )
    # 大厅公共列表排序模式（2026-11-22）：NEWEST=发布时间倒序（原有行为），
    # OLDEST=发布时间正序（老单优先）。只作用于公开大厅列表；「我的派单」
    # 与后台派单管理列表始终按发布时间倒序，不受该设置影响。
    hall_sort_mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default="NEWEST", server_default="NEWEST"
    )
    # 文件存储方式（2026-11-22）：LOCAL=本地磁盘（默认，与历史行为一致），
    # COS=腾讯云对象存储。上传写入与读取路径由 storage_service 按此开关分流；
    # 切换前后台会先做连通性测试，失败不允许落库。
    storage_mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default="LOCAL", server_default="LOCAL"
    )
    # COS 凭据：存的是 encrypt_text 的密文，任何接口都不下发明文
    # （后台只回「前 4 位 + **** + 后 2 位」的掩码）。
    cos_secret_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    cos_secret_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 非敏感配置：桶名、地域、可选 CDN 域名。
    cos_bucket: Mapped[str | None] = mapped_column(String(100), nullable=True)
    cos_region: Mapped[str | None] = mapped_column(String(50), nullable=True)
    cos_cdn_domain: Mapped[str | None] = mapped_column(String(200), nullable=True)
    updated_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(), default=func.now(), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    # 可自定义通知提示音（2026-11-22）：JSON，四个固定槽位
    # （new_order / claimed / cancel_requested / chat_message），每个槽位
    # {"url": str|None, "volume": int 0-100, "enabled": bool}。url=None 表示
    # 使用内置默认音频（/sounds/*.wav 或 WebAudio 合成音）；NULL 整列表示
    # 四个槽位全部默认。由 /admin/sounds 专用端点读写，站点设置保存接口不碰它。
    notification_sounds: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # 数据库容灾备份（2026-11-26）：定时把 MySQL dump 成 gzip 传到腾讯云 COS。
    # 同一条后台任务每 15 秒轮询一次，是否真正执行由 enabled + 到期时间决定。
    # interval 的业务范围 5-1440 分钟由 API 层校验，调度器只做兜底夹取。
    db_backup_enabled: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=False, server_default="0"
    )
    db_backup_interval_minutes: Mapped[int] = mapped_column(
        Integer(), nullable=False, default=60, server_default="60"
    )
    db_backup_retention_count: Mapped[int] = mapped_column(
        Integer(), nullable=False, default=48, server_default="48"
    )
    db_backup_prefix: Mapped[str] = mapped_column(
        String(120), nullable=False, default="db-backups", server_default="db-backups"
    )
    db_backup_include_notifications: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=False, server_default="0"
    )
    # 管理员手动备份请求时间（naive UTC）。调度器看到非空即消费并强制跑一次，
    # 即使 db_backup_enabled=false；跑之前清空，避免重启后重复触发。
    db_backup_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(), nullable=True
    )

    updater: Mapped["User | None"] = relationship("User", foreign_keys=[updated_by], lazy="noload")
