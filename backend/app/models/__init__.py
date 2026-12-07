"""
Models package.
Exports all SQLAlchemy ORM models for the application.
"""

from app.models.base import Base, TimestampMixin
from app.models.announcement import Announcement, AnnouncementFrequency, AnnouncementView
from app.models.booster_service import BoosterService
from app.models.booster_tag import BoosterTag
from app.models.chat import (
    Conversation,
    ConversationParticipant,
    ConversationType,
    Message,
    MessageDeletion,
    MessageType,
)
from app.models.deposit import (
    DEFAULT_DEPOSIT_RETURN_COOLDOWN_DAYS,
    DEFAULT_DEPOSIT_TIERS,
    DepositSetting,
    DepositTier,
)
from app.models.database_backup import (
    STATUS_FAILED,
    STATUS_RUNNING,
    STATUS_SUCCESS,
    TRIGGER_MANUAL,
    TRIGGER_SCHEDULED,
    DatabaseBackup,
)
from app.models.game import Game, GameCategory, GamePlatform
from app.models.notification import Notification, NotificationType, UserPreference
from app.models.payment_gateway import PaymentGateway
from app.models.payment_setting import PaymentSetting
from app.models.publish_permission_request import (
    PublishPermissionRequest,
    PublishPermissionStatus,
)
from app.models.publisher_blacklist import PublisherBlacklist
from app.models.push_subscription import PushSubscription
from app.models.order import Order, OrderStatus, PaymentStatus
from app.models.order_after_sale import AfterSaleStatus, OrderAfterSale
from app.models.order_cancel_request import OrderCancelRequest, OrderCancelRequestStatus
from app.models.order_template import OrderTemplate
from app.models.platform_income import PlatformIncome
from app.models.recharge import RechargeOrder, RechargeStatus
from app.models.review import Review
from app.models.service_fee import ServiceFeeSetting
from app.models.site_setting import SiteSetting
from app.models.storage_migration import StorageMigration
# 预签名 URL 复用台账：必须在 Base.metadata 里注册，测试库 create_all 才会建表
from app.models.signed_url_cache import SignedUrlCache
from app.models.user import BoosterApplicationStatus, User, UserRole
from app.models.user_session import UserSession
from app.models.user_wechat_binding import UserWechatBinding
from app.models.wallet import Wallet, WalletTransaction, WalletTransactionType
from app.models.withdrawal import WithdrawalChannel, WithdrawalRequest, WithdrawalStatus
from app.models.withdrawal_channel_settings import WithdrawalChannelSetting
from app.models.withdrawal_payout_batch import (
    WithdrawalPayoutBatch,
    WithdrawalPayoutBatchStatus,
    WithdrawalPayoutCategory,
)
from app.models.withdrawal_rule import WithdrawalRefreshMode, WithdrawalRuleSetting

__all__ = [
    "Base",
    "Announcement",
    "AnnouncementFrequency",
    "AnnouncementView",
    "AfterSaleStatus",
    "BoosterApplicationStatus",
    "BoosterService",
    "BoosterTag",
    "Conversation",
    "ConversationParticipant",
    "ConversationType",
    "DatabaseBackup",
    "DEFAULT_DEPOSIT_RETURN_COOLDOWN_DAYS",
    "DEFAULT_DEPOSIT_TIERS",
    "DepositSetting",
    "DepositTier",
    "Game",
    "GameCategory",
    "GamePlatform",
    "Message",
    "MessageDeletion",
    "MessageType",
    "Notification",
    "NotificationType",
    "Order",
    "OrderAfterSale",
    "OrderCancelRequest",
    "OrderCancelRequestStatus",
    "OrderStatus",
    "OrderTemplate",
    "PaymentGateway",
    "PaymentSetting",
    "PaymentStatus",
    "PlatformIncome",
    "RechargeOrder",
    "RechargeStatus",
    "Review",
    "ServiceFeeSetting",
    "SiteSetting",
    "SignedUrlCache",
    "STATUS_FAILED",
    "STATUS_RUNNING",
    "STATUS_SUCCESS",
    "StorageMigration",
    "TimestampMixin",
    "TRIGGER_MANUAL",
    "TRIGGER_SCHEDULED",
    "User",
    "UserPreference",
    "UserRole",
    "UserSession",
    "UserWechatBinding",
    "PublishPermissionRequest",
    "PublishPermissionStatus",
    "PublisherBlacklist",
    "PushSubscription",
    "Wallet",
    "WalletTransaction",
    "WalletTransactionType",
    "WithdrawalChannel",
    "WithdrawalChannelSetting",
    "WithdrawalPayoutBatch",
    "WithdrawalPayoutBatchStatus",
    "WithdrawalPayoutCategory",
    "WithdrawalRefreshMode",
    "WithdrawalRequest",
    "WithdrawalRuleSetting",
    "WithdrawalStatus",
]
