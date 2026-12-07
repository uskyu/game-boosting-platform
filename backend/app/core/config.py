"""
Application configuration module using pydantic-settings.
Loads environment variables for database, API keys, and security settings.
"""

import json
from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """
    Application settings loaded from environment variables.
    All sensitive configuration is externalized for security.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Database Configuration
    DB_URL: str
    # The browser talks to the API, never to MySQL directly.  Keep the pool
    # tunable from environment variables so production can be adjusted without
    # a code change.
    DB_POOL_SIZE: int = 40
    DB_MAX_OVERFLOW: int = 20
    DB_POOL_TIMEOUT: int = 10
    DB_POOL_RECYCLE: int = 1200
    DB_CONNECT_TIMEOUT: int = 5
    DB_HEALTH_TIMEOUT: int = 3
    # mysqldump 可执行文件路径。生产镜像通过 apt 安装 default-mysql-client，
    # 命令就在 PATH 里；本地开发可指向具体的 mysqldump.exe 绝对路径。
    MYSQLDUMP_BIN: str = "mysqldump"

    # DeepSeek API Configuration
    DEEPSEEK_API_KEY: str

    # Security Configuration
    SECRET_KEY: str

    # JWT Configuration
    # 120 分钟：打手挂大厅页为主，短令牌会让 WS 重连频繁撞上过期窗口
    # （401 刷新竞态在弱网手机上表现就是「老掉线」）；刷新令牌仍是 7 天。
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 120
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7
    ALGORITHM: str = "HS256"

    # Application Configuration
    APP_NAME: str = "Game Boosting Platform"
    DEBUG: bool = False
    API_V1_PREFIX: str = "/api/v1"
    BACKEND_CORS_ORIGINS: str = (
        "http://localhost,http://127.0.0.1,http://localhost:3000,http://127.0.0.1:3000"
    )

    # Bootstrap admin account – credentials MUST be set via environment variables.
    # The defaults below are intentionally invalid so the app cannot start with
    # a well-known password.
    DEFAULT_ADMIN_EMAIL: str = "admin@gameboost.com"
    DEFAULT_ADMIN_USERNAME: str = "SystemAdmin"
    DEFAULT_ADMIN_PASSWORD: str = ""

    # 首次部署初始化 site_settings 时的默认权限（只在该行不存在时生效，
    # 之后管理员在后台的修改不会因重启被覆盖）。生产站保持 true；
    # 新站可在 .env 设 REGISTRATION_DEFAULT_CAN_PUBLISH=false。
    REGISTRATION_DEFAULT_CAN_PUBLISH: bool = True
    REGISTRATION_DEFAULT_CAN_ACCEPT: bool = True
    PUBLISH_PERMISSION_APPLY_ENABLED: bool = True
    # 全站发单权限总开关的初始值（同样只在 site_settings 行不存在时生效）。
    # 生产站保持 true；之后以后台「站点管理」里的开关为准。
    PUBLISH_PERMISSION_REQUIRED: bool = True

    # File upload
    UPLOAD_DIR: str = "uploads"

    # 通知保留期：发单会给全站活跃用户各写一条「新订单发布」广播，表会持续
    # 增长；后台任务按保留天数分批清理过期广播（其他类型通知与系统公告不删），
    # 避免无上限堆积拖慢写入与查询。
    NOTIFICATION_RETENTION_DAYS: int = 2
    NOTIFICATION_CLEANUP_BATCH_SIZE: int = 2000
    NOTIFICATION_CLEANUP_INTERVAL_SECONDS: int = 6 * 3600

    # Wallet: platform commission rate charged on order settlement.
    # Booster income = order_price * (1 - COMMISSION_RATE), rounded to cents.
    COMMISSION_RATE: float = 0.0

    # 可信反向代理（CIDR 或 IP，逗号分隔）。用于从 X-Forwarded-For 回溯真实
    # 客户端 IP：只有直连对端落在这些网段时才采信该头部，否则忽略以防伪造。
    # 留空表示信任全部私网段（容器/宿主机互连的默认情形）。
    TRUSTED_PROXY_IPS: str = ""

    # 限流：验证码按「场景+来源」分桶；接单抢单场景明显高于注册，
    # 因此分开配置。60 秒滑动窗口内的允许次数。
    CAPTCHA_RATE_LIMIT_REGISTER: int = 20
    CAPTCHA_RATE_LIMIT_ACCEPT: int = 60

    # 反自动化限流总开关（大厅列表/摘要/接单验证码/接单尝试）。生产默认开启；
    # 测试环境在 conftest 里关闭，避免既有用例连续请求触发 429；需要验证
    # 限流的用例会显式打开。
    RATE_LIMIT_ENABLED: bool = True

    PUSH_VAPID_PUBLIC_KEY: str = ""
    PUSH_VAPID_PRIVATE_KEY: str = ""
    PUSH_VAPID_SUBJECT: str = "mailto:admin@example.com"
    PUSH_ENABLED: bool = False

    # 微信开放平台网站应用（扫码登录）。默认全部留空 = 未配置，
    # /auth/wechat/status 会返回 configured=false；后台还需打开
    # site_settings.wechat_auth_enabled 才会真正对外提供入口。
    WECHAT_APP_ID: str = ""
    WECHAT_APP_SECRET: SecretStr = SecretStr("")
    # 微信回调地址，必须与开放平台后台登记的授权回调域一致，例如
    # https://api.example.com/api/v1/auth/wechat/callback
    WECHAT_REDIRECT_URI: str = ""
    # 生产站走 HTTPS，默认 Secure；本地 http 调试可设 false。
    WECHAT_COOKIE_SECURE: bool = True
    # 一次扫码流程内各短令牌的有效期（秒）
    WECHAT_STATE_TTL_SECONDS: int = 600
    WECHAT_PENDING_TTL_SECONDS: int = 1200
    WECHAT_TICKET_TTL_SECONDS: int = 120
    WECHAT_HTTP_TIMEOUT_SECONDS: float = 8.0

    @property
    def wechat_configured(self) -> bool:
        """AppID、AppSecret、回调地址三项都配置后才算可用。"""
        return bool(
            (self.WECHAT_APP_ID or "").strip()
            and self.WECHAT_APP_SECRET.get_secret_value().strip()
            and (self.WECHAT_REDIRECT_URI or "").strip()
        )

    @property
    def cors_origins(self) -> list[str]:
        """
        Parse CORS origins from environment.
        Supports either:
        - comma-separated string
        - JSON array string
        """
        raw = (self.BACKEND_CORS_ORIGINS or "").strip()
        if not raw:
            return []

        if raw.startswith("["):
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    return [str(item).strip() for item in parsed if str(item).strip()]
            except json.JSONDecodeError:
                pass

        return [item.strip() for item in raw.split(",") if item.strip()]

    @property
    def trusted_proxy_ips(self) -> list[str]:
        """可信反向代理列表；空列表表示使用「全部私网段」默认值。"""
        raw = (self.TRUSTED_PROXY_IPS or "").strip()
        if not raw:
            return []
        return [item.strip() for item in raw.split(",") if item.strip()]


@lru_cache
def get_settings() -> Settings:
    """
    Returns cached settings instance.
    Using lru_cache ensures settings are only loaded once.
    """
    return Settings()


settings = get_settings()
