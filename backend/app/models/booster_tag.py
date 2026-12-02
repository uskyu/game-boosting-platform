"""打手标签模型。

后台可维护一组标签（例如「微信9群」），打手在个人资料里绑定其中一个。
v1 约定一个用户最多绑定一个标签，绑定可选且不影响接单。

``users.booster_tag_id`` 通过 FK ON DELETE SET NULL 指向本表；标签被停用或
删除时，订单等展示接口统一返回 null，不阻断任何业务流程。
"""

from sqlalchemy import Boolean, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin

DEFAULT_BOOSTER_TAG_COLOR = "#12B76A"


class BoosterTag(TimestampMixin, Base):
    """管理员维护的打手标签。"""

    __tablename__ = "booster_tags"

    id: Mapped[int] = mapped_column(
        primary_key=True,
        autoincrement=True,
    )
    name: Mapped[str] = mapped_column(
        String(30),
        unique=True,
        index=True,
        nullable=False,
    )
    color: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=DEFAULT_BOOSTER_TAG_COLOR,
        server_default=DEFAULT_BOOSTER_TAG_COLOR,
    )
    group_name: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )
    sort_order: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default="1",
    )
