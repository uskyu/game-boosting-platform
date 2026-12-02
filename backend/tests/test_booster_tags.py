"""打手标签功能测试。

覆盖：公开启用标签列表、后台 CRUD 权限与校验、个人绑定/解绑、接单标签
强制与接单时快照（改绑/清空/停用/删除后旧名额仍显示原标签、无启用标签时
兼容放行），以及标签硬删除后 FK 清空绑定。
"""

from decimal import Decimal

from httpx import AsyncClient
from sqlalchemy import func, select, update

from app.models.booster_service import BoosterService
from app.models.game import Game, GameCategory, GamePlatform
from app.models.order import OrderClaim
from app.models.user import User, UserRole
from tests.conftest import auth_header

PASSWORD = "Passw0rd123"


async def _create_tag(
    client: AsyncClient,
    admin_user: dict,
    *,
    name: str,
    color: str = "#12B76A",
    group_name: str | None = "微信群",
    sort_order: int = 0,
    is_active: bool = True,
) -> dict:
    resp = await client.post(
        "/admin/booster-tags",
        json={
            "name": name,
            "color": color,
            "group_name": group_name,
            "sort_order": sort_order,
            "is_active": is_active,
        },
        headers=auth_header(admin_user),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _bind_tag(client: AsyncClient, user: dict, tag_id: int | None) -> dict:
    resp = await client.put(
        "/users/me/booster-tag",
        json={"tag_id": tag_id},
        headers=auth_header(user),
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _register_booster(
    client: AsyncClient,
    db_session,
    make_captcha,
    *,
    email: str,
    username: str,
) -> dict:
    resp = await client.post(
        "/auth/register",
        json={
            "email": email,
            "username": username,
            "password": PASSWORD,
            **make_captcha(),
        },
    )
    assert resp.status_code in (200, 201), resp.text

    result = await db_session.execute(select(User).where(User.email == email))
    user = result.scalar_one()
    user.role = UserRole.BOOSTER
    user.booster_quota = 5
    await db_session.commit()

    login = await client.post(
        "/auth/login", json={"email": email, "password": PASSWORD}
    )
    assert login.status_code == 200, login.text
    return login.json()


async def _fund(client: AsyncClient, admin_user: dict, user: dict, amount=500) -> None:
    resp = await client.post(
        f"/admin/wallets/{user['user']['id']}/adjust",
        json={"amount": amount, "reason": "booster tag test"},
        headers=auth_header(admin_user),
    )
    assert resp.status_code in (200, 201), resp.text


async def _create_order(
    client: AsyncClient, publisher: dict, *, max_claims: int = 1
) -> dict:
    resp = await client.post(
        "/orders/create",
        json={
            "game_name": "王者荣耀",
            "title": "打手标签测试订单",
            "current_rank": "钻石",
            "target_rank": "王者",
            "price": "100.00",
            "boss_contact": "TAG-0001",
            "max_claims": max_claims,
        },
        headers=auth_header(publisher),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# 公开列表 / 权限
# ---------------------------------------------------------------------------


async def test_public_list_only_active_and_sorted(
    client: AsyncClient, admin_user: dict
):
    late = await _create_tag(
        client, admin_user, name="排序后", sort_order=20, color="#8B5CF6"
    )
    first = await _create_tag(
        client, admin_user, name="排序前", sort_order=10, group_name=None
    )
    same_order = await _create_tag(
        client, admin_user, name="同序后建", sort_order=10
    )
    inactive = await _create_tag(
        client, admin_user, name="停用标签", sort_order=0, is_active=False
    )

    resp = await client.get("/site/booster-tags")
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert [item["id"] for item in items] == [
        first["id"],
        same_order["id"],
        late["id"],
    ]
    assert inactive["id"] not in {item["id"] for item in items}
    for item in items:
        assert set(item) == {"id", "name", "color", "group_name", "sort_order"}


async def test_non_admin_cannot_manage_tags(
    client: AsyncClient, registered_user: dict
):
    unauth = await client.get("/admin/booster-tags")
    assert unauth.status_code == 401

    denied = await client.get(
        "/admin/booster-tags", headers=auth_header(registered_user)
    )
    assert denied.status_code == 403

    create_denied = await client.post(
        "/admin/booster-tags",
        json={"name": "无权限标签"},
        headers=auth_header(registered_user),
    )
    assert create_denied.status_code == 403


# ---------------------------------------------------------------------------
# 后台 CRUD
# ---------------------------------------------------------------------------


async def test_admin_crud_rename_deactivate_and_delete(
    client: AsyncClient, admin_user: dict
):
    created = await _create_tag(
        client,
        admin_user,
        name="微信9群",
        color="#12B76A",
        group_name="微信群",
        sort_order=10,
    )
    assert created["name"] == "微信9群"
    assert created["color"] == "#12B76A"
    assert created["sort_order"] == 10
    assert created["is_active"] is True
    assert {"created_at", "updated_at"} <= set(created)

    renamed = await client.put(
        f"/admin/booster-tags/{created['id']}",
        json={"name": "微信10群", "sort_order": 30},
        headers=auth_header(admin_user),
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["name"] == "微信10群"
    assert renamed.json()["sort_order"] == 30
    # 未提交字段保持原值
    assert renamed.json()["group_name"] == "微信群"

    deactivated = await client.put(
        f"/admin/booster-tags/{created['id']}",
        json={"is_active": False, "group_name": None},
        headers=auth_header(admin_user),
    )
    assert deactivated.status_code == 200, deactivated.text
    assert deactivated.json()["is_active"] is False
    assert deactivated.json()["group_name"] is None

    admin_list = await client.get(
        "/admin/booster-tags", headers=auth_header(admin_user)
    )
    assert admin_list.status_code == 200, admin_list.text
    listed = admin_list.json()["items"]
    assert created["id"] in {item["id"] for item in listed}
    assert all(
        {"id", "name", "color", "group_name", "sort_order", "is_active",
         "created_at", "updated_at"} == set(item)
        for item in listed
    )

    deleted = await client.delete(
        f"/admin/booster-tags/{created['id']}",
        headers=auth_header(admin_user),
    )
    assert deleted.status_code == 204, deleted.text
    listed_after = (
        await client.get("/admin/booster-tags", headers=auth_header(admin_user))
    ).json()["items"]
    assert created["id"] not in {item["id"] for item in listed_after}


async def test_admin_rejects_duplicate_name_and_invalid_fields(
    client: AsyncClient, admin_user: dict
):
    original = await _create_tag(client, admin_user, name="重复标签")

    duplicate = await client.post(
        "/admin/booster-tags",
        json={"name": "重复标签"},
        headers=auth_header(admin_user),
    )
    assert duplicate.status_code in (400, 409), duplicate.text
    assert "标签名称已存在" in duplicate.json()["detail"]

    duplicate_update = await client.put(
        f"/admin/booster-tags/{original['id']}",
        json={"name": "重复标签"},
        headers=auth_header(admin_user),
    )
    # 改成自己当前的名字不算冲突
    assert duplicate_update.status_code == 200, duplicate_update.text

    other = await _create_tag(client, admin_user, name="另一个标签")
    conflict_update = await client.put(
        f"/admin/booster-tags/{other['id']}",
        json={"name": "重复标签"},
        headers=auth_header(admin_user),
    )
    assert conflict_update.status_code in (400, 409), conflict_update.text
    assert "标签名称已存在" in conflict_update.json()["detail"]

    invalid_color = await client.post(
        "/admin/booster-tags",
        json={"name": "非法颜色", "color": "red"},
        headers=auth_header(admin_user),
    )
    assert invalid_color.status_code in (400, 422), invalid_color.text

    too_long = await client.post(
        "/admin/booster-tags",
        json={"name": "名" * 31},
        headers=auth_header(admin_user),
    )
    assert too_long.status_code == 422, too_long.text

    missing = await client.put(
        "/admin/booster-tags/999999",
        json={"name": "不存在"},
        headers=auth_header(admin_user),
    )
    assert missing.status_code == 404


# ---------------------------------------------------------------------------
# 个人标签绑定
# ---------------------------------------------------------------------------


async def test_my_tag_bind_unbind_and_validation(
    client: AsyncClient, registered_user: dict, admin_user: dict, db_session
):
    active = await _create_tag(client, admin_user, name="微信9群")
    inactive = await _create_tag(
        client, admin_user, name="已停用标签", is_active=False
    )

    initial = await client.get(
        "/users/me/booster-tag", headers=auth_header(registered_user)
    )
    assert initial.status_code == 200
    assert initial.json() == {"tag": None}

    bound = await _bind_tag(client, registered_user, active["id"])
    assert bound["tag"] == {
        "id": active["id"],
        "name": "微信9群",
        "color": "#12B76A",
        "group_name": "微信群",
    }

    fetched = await client.get(
        "/users/me/booster-tag", headers=auth_header(registered_user)
    )
    assert fetched.status_code == 200
    assert fetched.json()["tag"] == bound["tag"]

    missing = await client.put(
        "/users/me/booster-tag",
        json={"tag_id": 999999},
        headers=auth_header(registered_user),
    )
    assert missing.status_code == 400, missing.text
    assert missing.json()["detail"] == "标签不存在或已停用"

    disabled = await client.put(
        "/users/me/booster-tag",
        json={"tag_id": inactive["id"]},
        headers=auth_header(registered_user),
    )
    assert disabled.status_code == 400, disabled.text
    assert disabled.json()["detail"] == "标签不存在或已停用"
    # 失败绑定不能改动已有绑定
    assert (
        await client.get(
            "/users/me/booster-tag", headers=auth_header(registered_user)
        )
    ).json()["tag"] == bound["tag"]

    unbound = await _bind_tag(client, registered_user, None)
    assert unbound == {"tag": None}
    tag_id = (
        await db_session.execute(
            select(User.booster_tag_id).where(
                User.id == registered_user["user"]["id"]
            )
        )
    ).scalar_one()
    assert tag_id is None


# ---------------------------------------------------------------------------
# 订单展示
# ---------------------------------------------------------------------------


async def test_order_detail_list_and_claims_include_each_booster_tag(
    client: AsyncClient,
    admin_user: dict,
    registered_user: dict,
    booster_user: dict,
    db_session,
    make_captcha,
):
    first_booster = booster_user
    second_booster = await _register_booster(
        client,
        db_session,
        make_captcha,
        email="booster-tag-2@example.com",
        username="TagBooster2",
    )

    tag_one = await _create_tag(
        client, admin_user, name="微信9群", color="#12B76A", group_name="微信群"
    )
    tag_two = await _create_tag(
        client, admin_user, name="微信10群", color="#8B5CF6", group_name="微信群"
    )
    await _bind_tag(client, first_booster, tag_one["id"])
    await _bind_tag(client, second_booster, tag_two["id"])

    publisher = registered_user
    await _fund(client, admin_user, publisher)
    order = await _create_order(client, publisher, max_claims=2)

    accept_one = await client.put(
        f"/orders/{order['id']}/accept", headers=auth_header(first_booster)
    )
    assert accept_one.status_code == 200, accept_one.text
    accept_two = await client.put(
        f"/orders/{order['id']}/accept", headers=auth_header(second_booster)
    )
    assert accept_two.status_code == 200, accept_two.text

    detail = await client.get(
        f"/orders/{order['id']}", headers=auth_header(publisher)
    )
    assert detail.status_code == 200, detail.text
    detail_body = detail.json()
    assert detail_body["booster_id"] == first_booster["user"]["id"]
    assert detail_body["booster_tag"] == {
        "id": tag_one["id"],
        "name": "微信9群",
        "color": "#12B76A",
        "group_name": "微信群",
    }

    # 非管理员查看者自己的 my_claim 也回填对应标签。
    second_detail = await client.get(
        f"/orders/{order['id']}", headers=auth_header(second_booster)
    )
    assert second_detail.status_code == 200, second_detail.text
    assert second_detail.json()["my_claim"]["booster_tag"]["id"] == tag_two["id"]

    listing = await client.get(
        "/orders/",
        headers=auth_header(publisher),
        params={"mine_published": True, "page_size": 100},
    )
    assert listing.status_code == 200, listing.text
    listed = next(
        item for item in listing.json()["items"] if item["id"] == order["id"]
    )
    assert listed["booster_tag"]["id"] == tag_one["id"]

    claims = await client.get(
        f"/orders/{order['id']}/claims", headers=auth_header(publisher)
    )
    assert claims.status_code == 200, claims.text
    by_booster = {
        item["booster_id"]: item["booster_tag"] for item in claims.json()["items"]
    }
    assert by_booster[first_booster["user"]["id"]]["id"] == tag_one["id"]
    assert by_booster[second_booster["user"]["id"]]["id"] == tag_two["id"]

    # 停用标签后，旧订单/名单仍显示接单时的快照标签（快照冻结）。
    await client.put(
        f"/admin/booster-tags/{tag_one['id']}",
        json={"is_active": False},
        headers=auth_header(admin_user),
    )

    detail_after = (
        await client.get(
            f"/orders/{order['id']}", headers=auth_header(publisher)
        )
    ).json()
    assert detail_after["booster_tag"] == {
        "id": tag_one["id"],
        "name": "微信9群",
        "color": "#12B76A",
        "group_name": "微信群",
    }

    listing_after = await client.get(
        "/orders/",
        headers=auth_header(publisher),
        params={"mine_published": True, "page_size": 100},
    )
    listed_after = next(
        item
        for item in listing_after.json()["items"]
        if item["id"] == order["id"]
    )
    assert listed_after["booster_tag"]["id"] == tag_one["id"]

    claims_after = (
        await client.get(
            f"/orders/{order['id']}/claims", headers=auth_header(publisher)
        )
    ).json()["items"]
    by_booster_after = {
        item["booster_id"]: item["booster_tag"] for item in claims_after
    }
    assert by_booster_after[first_booster["user"]["id"]]["id"] == tag_one["id"]
    assert by_booster_after[second_booster["user"]["id"]]["id"] == tag_two["id"]


async def test_delete_tag_clears_user_binding_via_fk(
    client: AsyncClient,
    admin_user: dict,
    booster_user: dict,
    db_session,
):
    tag = await _create_tag(client, admin_user, name="待删除标签")
    await _bind_tag(client, booster_user, tag["id"])

    deleted = await client.delete(
        f"/admin/booster-tags/{tag['id']}", headers=auth_header(admin_user)
    )
    assert deleted.status_code == 204, deleted.text

    # FK ON DELETE SET NULL 在测试 MySQL 库上应清空用户绑定。
    bound_tag_id = (
        await db_session.execute(
            select(User.booster_tag_id).where(
                User.id == booster_user["user"]["id"]
            )
        )
    ).scalar_one()
    assert bound_tag_id is None

    current = await client.get(
        "/users/me/booster-tag", headers=auth_header(booster_user)
    )
    assert current.status_code == 200
    assert current.json() == {"tag": None}


# ---------------------------------------------------------------------------
# 接单标签强制 + 接单时快照
# ---------------------------------------------------------------------------


async def _count_claims(db_session, order_id: int) -> int:
    return int(
        (
            await db_session.execute(
                select(func.count(OrderClaim.id)).where(
                    OrderClaim.order_id == order_id
                )
            )
        ).scalar_one()
    )


async def _get_claim(db_session, order_id: int, booster_id: int) -> OrderClaim:
    return (
        await db_session.execute(
            select(OrderClaim).where(
                OrderClaim.order_id == order_id,
                OrderClaim.booster_id == booster_id,
            )
        )
    ).scalar_one()


async def test_accept_requires_bound_tag_when_active_tags_exist(
    client: AsyncClient,
    admin_user: dict,
    registered_user: dict,
    booster_user: dict,
    db_session,
):
    active = await _create_tag(
        client, admin_user, name="微信9群", color="#12B76A", group_name="微信群"
    )
    publisher = registered_user
    await _fund(client, admin_user, publisher)
    order = await _create_order(client, publisher)

    # 有启用标签但打手未绑定：拒绝接单（结构化 detail 供前端识别）。
    rejected = await client.put(
        f"/orders/{order['id']}/accept", headers=auth_header(booster_user)
    )
    assert rejected.status_code == 400, rejected.text
    assert rejected.json()["detail"] == {
        "code": "booster_tag_required",
        "message": "请先绑定打手标签后再接单",
    }
    # 拒绝发生在权威写入前：名额/订单状态都没有变化。
    assert await _count_claims(db_session, order["id"]) == 0
    # MySQL 默认 REPEATABLE READ：结束只读事务，后续断言才能看到接单写入。
    await db_session.commit()
    detail = await client.get(
        f"/orders/{order['id']}", headers=auth_header(publisher)
    )
    assert detail.json()["claimed_count"] == 0
    assert detail.json()["booster_id"] is None

    # 绑定后接单成功，详情与报名名单显示接单时的标签。
    await _bind_tag(client, booster_user, active["id"])
    accepted = await client.put(
        f"/orders/{order['id']}/accept", headers=auth_header(booster_user)
    )
    assert accepted.status_code == 200, accepted.text

    detail_after = (
        await client.get(
            f"/orders/{order['id']}", headers=auth_header(publisher)
        )
    ).json()
    expected_tag = {
        "id": active["id"],
        "name": "微信9群",
        "color": "#12B76A",
        "group_name": "微信群",
    }
    assert detail_after["booster_tag"] == expected_tag

    claims = (
        await client.get(
            f"/orders/{order['id']}/claims", headers=auth_header(publisher)
        )
    ).json()["items"]
    assert claims[0]["booster_tag"] == expected_tag

    # 快照字段与接单时的标签完整一致。
    claim_row = (
        await db_session.execute(
            select(OrderClaim).where(
                OrderClaim.order_id == order["id"],
                OrderClaim.booster_id == booster_user["user"]["id"],
            )
        )
    ).scalar_one()
    assert claim_row.booster_tag_id == active["id"]
    assert claim_row.booster_tag_name == "微信9群"
    assert claim_row.booster_tag_color == "#12B76A"
    assert claim_row.booster_tag_group_name == "微信群"


async def test_claim_tag_snapshot_frozen_after_rebind_and_clear(
    client: AsyncClient,
    admin_user: dict,
    registered_user: dict,
    booster_user: dict,
):
    original = await _create_tag(
        client, admin_user, name="原标签", color="#12B76A", group_name="微信群"
    )
    replacement = await _create_tag(
        client, admin_user, name="新标签", color="#8B5CF6", group_name="TG群"
    )
    await _bind_tag(client, booster_user, original["id"])

    publisher = registered_user
    await _fund(client, admin_user, publisher)
    order = await _create_order(client, publisher)
    accepted = await client.put(
        f"/orders/{order['id']}/accept", headers=auth_header(booster_user)
    )
    assert accepted.status_code == 200, accepted.text

    # 改绑到另一个标签后，旧订单仍显示接单时的原标签。
    await _bind_tag(client, booster_user, replacement["id"])
    detail = (
        await client.get(
            f"/orders/{order['id']}", headers=auth_header(publisher)
        )
    ).json()
    assert detail["booster_tag"]["id"] == original["id"]
    assert detail["booster_tag"]["name"] == "原标签"

    # 清除绑定后仍保持原快照（实时绑定与名额彻底解耦）。
    await _bind_tag(client, booster_user, None)
    detail_cleared = (
        await client.get(
            f"/orders/{order['id']}", headers=auth_header(publisher)
        )
    ).json()
    assert detail_cleared["booster_tag"]["id"] == original["id"]
    assert detail_cleared["booster_tag"]["color"] == "#12B76A"

    # 查看者自己的 my_claim 同样使用快照，不受实时绑定影响。
    own_view = await client.get(
        f"/orders/{order['id']}", headers=auth_header(booster_user)
    )
    assert own_view.status_code == 200, own_view.text
    assert own_view.json()["my_claim"]["booster_tag"]["id"] == original["id"]

    claims = (
        await client.get(
            f"/orders/{order['id']}/claims", headers=auth_header(publisher)
        )
    ).json()["items"]
    assert claims[0]["booster_tag"]["id"] == original["id"]

    # 我的报名列表同样显示接单时快照（不依赖实时绑定）。
    mine = await client.get(
        "/orders/claims/mine", headers=auth_header(booster_user)
    )
    assert mine.status_code == 200, mine.text
    my_item = next(
        item for item in mine.json()["items"] if item["order_id"] == order["id"]
    )
    assert my_item["booster_tag"]["id"] == original["id"]


async def test_claim_tag_snapshot_survives_tag_deactivate_and_delete(
    client: AsyncClient,
    admin_user: dict,
    registered_user: dict,
    booster_user: dict,
    db_session,
):
    original = await _create_tag(
        client, admin_user, name="待停用标签", color="#F04438", group_name="微信群"
    )
    other = await _create_tag(client, admin_user, name="另一个启用标签")
    await _bind_tag(client, booster_user, original["id"])

    publisher = registered_user
    await _fund(client, admin_user, publisher)
    order = await _create_order(client, publisher)
    accepted = await client.put(
        f"/orders/{order['id']}/accept", headers=auth_header(booster_user)
    )
    assert accepted.status_code == 200, accepted.text

    # 停用原标签：旧 claim 仍显示快照。
    deactivated = await client.put(
        f"/admin/booster-tags/{original['id']}",
        json={"is_active": False},
        headers=auth_header(admin_user),
    )
    assert deactivated.status_code == 200, deactivated.text
    detail = (
        await client.get(
            f"/orders/{order['id']}", headers=auth_header(publisher)
        )
    ).json()
    assert detail["booster_tag"] == {
        "id": original["id"],
        "name": "待停用标签",
        "color": "#F04438",
        "group_name": "微信群",
    }
    claims = (
        await client.get(
            f"/orders/{order['id']}/claims", headers=auth_header(publisher)
        )
    ).json()["items"]
    assert claims[0]["booster_tag"]["id"] == original["id"]

    # 此时系统还有别的启用标签，未绑定启用标签的打手新接单被拒。
    blocked_order = await _create_order(client, publisher)
    blocked = await client.put(
        f"/orders/{blocked_order['id']}/accept", headers=auth_header(booster_user)
    )
    assert blocked.status_code == 400, blocked.text
    assert blocked.json()["detail"]["code"] == "booster_tag_required"

    # 硬删除原标签：FK 清空绑定，但旧 claim 的快照仍完整保留。
    deleted = await client.delete(
        f"/admin/booster-tags/{original['id']}", headers=auth_header(admin_user)
    )
    assert deleted.status_code == 204, deleted.text
    bound_tag_id = (
        await db_session.execute(
            select(User.booster_tag_id).where(
                User.id == booster_user["user"]["id"]
            )
        )
    ).scalar_one()
    assert bound_tag_id is None
    detail_deleted = (
        await client.get(
            f"/orders/{order['id']}", headers=auth_header(publisher)
        )
    ).json()
    assert detail_deleted["booster_tag"]["id"] == original["id"]
    assert detail_deleted["booster_tag"]["name"] == "待停用标签"


async def test_accept_without_tag_allowed_when_no_active_tags_exist(
    client: AsyncClient,
    admin_user: dict,
    registered_user: dict,
    booster_user: dict,
    db_session,
):
    # 只有停用标签（等于系统没有任何启用标签）：兼容存量，允许未绑定接单。
    await _create_tag(client, admin_user, name="仅停用标签", is_active=False)

    publisher = registered_user
    await _fund(client, admin_user, publisher)
    order = await _create_order(client, publisher)
    accepted = await client.put(
        f"/orders/{order['id']}/accept", headers=auth_header(booster_user)
    )
    assert accepted.status_code == 200, accepted.text

    detail = (
        await client.get(
            f"/orders/{order['id']}", headers=auth_header(publisher)
        )
    ).json()
    assert detail["booster_tag"] is None

    claim_row = (
        await db_session.execute(
            select(OrderClaim).where(
                OrderClaim.order_id == order["id"],
                OrderClaim.booster_id == booster_user["user"]["id"],
            )
        )
    ).scalar_one()
    assert claim_row.booster_tag_id is None
    assert claim_row.booster_tag_name is None
    assert claim_row.booster_tag_color is None
    assert claim_row.booster_tag_group_name is None


async def test_legacy_claim_without_snapshot_falls_back_to_live_tag(
    client: AsyncClient,
    admin_user: dict,
    registered_user: dict,
    booster_user: dict,
    db_session,
):
    tag = await _create_tag(
        client, admin_user, name="旧数据回退标签", color="#0BA5EC", group_name="TG群"
    )
    await _bind_tag(client, booster_user, tag["id"])

    publisher = registered_user
    await _fund(client, admin_user, publisher)
    order = await _create_order(client, publisher)
    accepted = await client.put(
        f"/orders/{order['id']}/accept", headers=auth_header(booster_user)
    )
    assert accepted.status_code == 200, accepted.text

    # 模拟功能上线前的 claim：清空快照列，实时绑定仍为启用标签。
    await db_session.execute(
        update(OrderClaim)
        .where(
            OrderClaim.order_id == order["id"],
            OrderClaim.booster_id == booster_user["user"]["id"],
        )
        .values(
            booster_tag_id=None,
            booster_tag_name=None,
            booster_tag_color=None,
            booster_tag_group_name=None,
        )
    )
    await db_session.commit()

    expected = {
        "id": tag["id"],
        "name": "旧数据回退标签",
        "color": "#0BA5EC",
        "group_name": "TG群",
    }
    detail = (
        await client.get(
            f"/orders/{order['id']}", headers=auth_header(publisher)
        )
    ).json()
    assert detail["booster_tag"] == expected
    claims = (
        await client.get(
            f"/orders/{order['id']}/claims", headers=auth_header(publisher)
        )
    ).json()["items"]
    assert claims[0]["booster_tag"] == expected
    mine = await client.get(
        "/orders/claims/mine", headers=auth_header(booster_user)
    )
    assert mine.status_code == 200, mine.text
    my_item = next(
        item for item in mine.json()["items"] if item["order_id"] == order["id"]
    )
    assert my_item["booster_tag"] == expected

    # 停用实时标签后，无快照的旧 claim 没有可回退标签，展示 null。
    await client.put(
        f"/admin/booster-tags/{tag['id']}",
        json={"is_active": False},
        headers=auth_header(admin_user),
    )
    detail_after = (
        await client.get(
            f"/orders/{order['id']}", headers=auth_header(publisher)
        )
    ).json()
    assert detail_after["booster_tag"] is None


async def _create_service_card(db_session, booster_id: int) -> int:
    game = Game(
        name="标签快照服务游戏",
        category=GameCategory.MOBA,
        platform=GamePlatform.PC,
        service_template={},
    )
    db_session.add(game)
    await db_session.commit()
    await db_session.refresh(game)
    service = BoosterService(
        booster_id=booster_id,
        game_id=game.id,
        title="标签快照服务卡",
        service_type="陪玩",
        price_per_hour=Decimal("50.00"),
        is_available=True,
        order_count=0,
    )
    db_session.add(service)
    await db_session.commit()
    await db_session.refresh(service)
    return service.id


async def test_service_card_claim_snapshots_bound_tag_and_stays_frozen(
    client: AsyncClient,
    admin_user: dict,
    booster_user: dict,
    db_session,
):
    """服务卡下单不阻断无标签打手，但绑了标签时必须固化接单时快照。"""
    original = await _create_tag(
        client, admin_user, name="服务卡标签", color="#F79009", group_name="微信群"
    )
    await _bind_tag(client, booster_user, original["id"])
    service_id = await _create_service_card(
        db_session, booster_user["user"]["id"]
    )

    created = await client.post(
        f"/services/{service_id}/order",
        json={"price": "100.00"},
        headers=auth_header(admin_user),
    )
    assert created.status_code == 201, created.text
    order_id = created.json()["id"]
    # 结束 db_session 在建服务卡后开启的只读事务，确保能看到接口写入的 claim。
    await db_session.commit()

    claim = await _get_claim(
        db_session, order_id, booster_user["user"]["id"]
    )
    assert claim.booster_tag_id == original["id"]
    assert claim.booster_tag_name == "服务卡标签"
    assert claim.booster_tag_color == "#F79009"
    assert claim.booster_tag_group_name == "微信群"

    # 改绑并清空实时标签后，旧服务卡订单仍显示接单时的快照。
    replacement = await _create_tag(client, admin_user, name="服务卡新标签")
    await _bind_tag(client, booster_user, replacement["id"])
    detail = await client.get(
        f"/orders/{order_id}", headers=auth_header(admin_user)
    )
    assert detail.status_code == 200, detail.text
    assert detail.json()["booster_tag"]["id"] == original["id"]

    await _bind_tag(client, booster_user, None)
    detail_cleared = (
        await client.get(
            f"/orders/{order_id}", headers=auth_header(admin_user)
        )
    ).json()
    assert detail_cleared["booster_tag"]["id"] == original["id"]
    assert detail_cleared["booster_tag"]["name"] == "服务卡标签"


async def test_admin_assign_claim_snapshots_bound_tag(
    client: AsyncClient,
    admin_user: dict,
    booster_user: dict,
    db_session,
):
    """后台派单不阻断无标签打手；绑了标签时 claim 固化接单时快照。"""
    tag = await _create_tag(
        client, admin_user, name="派单标签", color="#7A5AF8", group_name="TG群"
    )
    await _bind_tag(client, booster_user, tag["id"])
    order = await _create_order(client, admin_user)

    assigned = await client.put(
        f"/admin/orders/{order['id']}/assign",
        json={"booster_id": booster_user["user"]["id"]},
        headers=auth_header(admin_user),
    )
    assert assigned.status_code == 200, assigned.text

    claim = await _get_claim(
        db_session, order["id"], booster_user["user"]["id"]
    )
    assert claim.booster_tag_id == tag["id"]
    assert claim.booster_tag_name == "派单标签"
    assert claim.booster_tag_color == "#7A5AF8"
    assert claim.booster_tag_group_name == "TG群"

    # 清除实时绑定后旧派单 claim 仍显示快照。
    await _bind_tag(client, booster_user, None)
    detail = (
        await client.get(
            f"/orders/{order['id']}", headers=auth_header(admin_user)
        )
    ).json()
    assert detail["booster_tag"]["id"] == tag["id"]
