"""打手标签功能测试。

覆盖：公开启用标签列表、后台 CRUD 权限与校验、个人绑定/解绑、订单详情/
列表/报名名单的标签回填（含停用返回 null），以及标签硬删除后 FK 清空绑定。
"""

from httpx import AsyncClient
from sqlalchemy import select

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

    # 停用标签后订单/列表/名单统一返回 null，不报错。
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
    assert detail_after["booster_tag"] is None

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
    assert listed_after["booster_tag"] is None

    claims_after = (
        await client.get(
            f"/orders/{order['id']}/claims", headers=auth_header(publisher)
        )
    ).json()["items"]
    by_booster_after = {
        item["booster_id"]: item["booster_tag"] for item in claims_after
    }
    assert by_booster_after[first_booster["user"]["id"]] is None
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
