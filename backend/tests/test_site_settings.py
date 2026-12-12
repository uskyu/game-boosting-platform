"""Focused tests for public and administrator site settings."""

from io import BytesIO

import pytest
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.site_setting import DEFAULT_INTERVENTION_NOTICE_HTML
from app.services.html_sanitizer import sanitize_announcement_html
from tests.conftest import auth_header

_png = BytesIO()
Image.new("RGB", (2, 2), "red").save(_png, format="PNG")
_PNG = _png.getvalue()


async def test_public_settings_are_lazy_created(client: AsyncClient):
    response = await client.get("/site/settings")
    assert response.status_code == 200
    data = response.json()
    assert data["id"] == 1
    assert data["site_name"] == "游戏服务平台"
    assert data["site_logo_url"] is None
    assert data["logo_recommendation"]
    # 全站发单权限总开关默认要求已开通发单权限，且公开可读
    assert data["publish_permission_required"] is True
    # 登录保持天数默认 7 天，公开可读（前端后台表单据此回填）
    assert data["login_session_days"] == 7


async def test_admin_can_update_settings_and_upload_delete_logo(
    client: AsyncClient, admin_user: dict, monkeypatch, tmp_path
):
    from app.core import config

    monkeypatch.setattr(config.settings, "UPLOAD_DIR", str(tmp_path))
    headers = auth_header(admin_user)
    response = await client.put(
        "/admin/site/settings",
        json={"site_name": "新平台", "site_description": "平台简介"},
        headers=headers,
    )
    assert response.status_code == 200
    assert response.json()["site_name"] == "新平台"

    response = await client.put(
        "/admin/site/logo",
        files={"logo": ("logo.png", BytesIO(_PNG), "image/png")},
        headers=headers,
    )
    assert response.status_code == 200
    logo_url = response.json()["site_logo_url"]
    logo_path = tmp_path / "site" / logo_url.rsplit("/", 1)[-1]
    assert logo_path.is_file()

    response = await client.delete("/admin/site/logo", headers=headers)
    assert response.status_code == 200
    assert not logo_path.exists()
    assert (await client.get("/site/settings")).json()["site_logo_url"] is None


async def test_site_logo_normalizes_mismatched_and_rejects_oversized_files(
    client: AsyncClient, admin_user: dict, monkeypatch, tmp_path
):
    from app.core import config

    monkeypatch.setattr(config.settings, "UPLOAD_DIR", str(tmp_path))
    headers = auth_header(admin_user)
    response = await client.put(
        "/admin/site/logo",
        files={"logo": ("logo.exe", BytesIO(_PNG), "application/octet-stream")},
        headers=headers,
    )
    assert response.status_code == 200
    assert response.json()["site_logo_url"].endswith(".jpg")
    response = await client.put(
        "/admin/site/logo",
        files={"logo": ("logo.png", BytesIO(b"x" * (10 * 1024 * 1024 + 1)), "image/png")},
        headers=headers,
    )
    assert response.status_code == 400


FOOTER_HTML = (
    '<a href="https://beian.miit.gov.cn/" target="_blank" rel="noopener">'
    "粤ICP备2026000001号</a>"
)


async def test_footer_html_can_be_set_cleared_and_is_public(
    client: AsyncClient, admin_user: dict
):
    """页脚备案 HTML：保存后公开可读；不传保持不变；空串清空。"""
    headers = auth_header(admin_user)

    response = await client.put(
        "/admin/site/settings",
        json={"site_name": "平台", "footer_html": FOOTER_HTML},
        headers=headers,
    )
    assert response.status_code == 200
    assert response.json()["footer_html"] == FOOTER_HTML
    # 前台读公开接口就能拿到（页脚据此渲染）
    assert (await client.get("/site/settings")).json()["footer_html"] == FOOTER_HTML

    # 未传该字段：保持原值，不能被别的设置保存操作清空
    response = await client.put(
        "/admin/site/settings",
        json={"site_name": "平台改名"},
        headers=headers,
    )
    assert response.json()["footer_html"] == FOOTER_HTML

    # 空串表示清空（页脚不显示）
    response = await client.put(
        "/admin/site/settings",
        json={"site_name": "平台改名", "footer_html": ""},
        headers=headers,
    )
    assert response.json()["footer_html"] is None
    assert (await client.get("/site/settings")).json()["footer_html"] is None


@pytest.mark.parametrize(
    "html",
    [
        "<script>alert(1)</script>",
        '<div onclick="steal()">x</div>',
        '<a href="javascript:alert(1)">x</a>',
        '<iframe src="https://evil.example"></iframe>',
    ],
)
async def test_footer_html_rejects_script_content(
    client: AsyncClient, admin_user: dict, html: str
):
    """页脚 HTML 会渲染给所有访客，脚本类内容必须在保存处拒绝。"""
    response = await client.put(
        "/admin/site/settings",
        json={"site_name": "平台", "footer_html": html},
        headers=auth_header(admin_user),
    )
    assert response.status_code == 422


INTERVENTION_HTML = (
    "<b>申请平台介入前请先与发单人协商</b>，"
    '<a href="https://example.com/help">查看介入规则</a>'
)


async def test_intervention_notice_uses_default_when_column_is_null(
    client: AsyncClient, db_session: AsyncSession
):
    """数据库列为 NULL 时，公开接口返回内置默认文案。"""
    from app.models.site_setting import SiteSetting

    setting = (
        await db_session.execute(select(SiteSetting).where(SiteSetting.id == 1))
    ).scalar_one()
    setting.intervention_notice_html = None
    await db_session.commit()

    response = await client.get("/site/settings")
    assert response.status_code == 200
    assert (
        response.json()["intervention_notice_html"]
        == DEFAULT_INTERVENTION_NOTICE_HTML
    )


async def test_intervention_notice_is_saved_sanitized_and_public(
    client: AsyncClient, admin_user: dict
):
    """正常 HTML 保存后，后台响应与公开接口都返回清洗后的内容。"""
    cleaned = sanitize_announcement_html(INTERVENTION_HTML)
    response = await client.put(
        "/admin/site/settings",
        json={
            "site_name": "平台",
            "intervention_notice_html": INTERVENTION_HTML,
        },
        headers=auth_header(admin_user),
    )
    assert response.status_code == 200
    assert response.json()["intervention_notice_html"] == cleaned
    # 正常排版标签与链接保留，清洗只补全安全属性
    assert "<b>" in cleaned
    assert "<a" in cleaned

    public = await client.get("/site/settings")
    assert public.status_code == 200
    assert public.json()["intervention_notice_html"] == cleaned


async def test_intervention_notice_strips_dangerous_html(
    client: AsyncClient, admin_user: dict
):
    """脚本、内嵌框架、javascript: 链接在保存时被清洗掉。"""
    unsafe_html = (
        "<b>提示</b><script>alert(1)</script>"
        '<iframe src="https://evil.example"></iframe>'
        '<a href="javascript:alert(1)">点我</a>'
    )
    response = await client.put(
        "/admin/site/settings",
        json={"site_name": "平台", "intervention_notice_html": unsafe_html},
        headers=auth_header(admin_user),
    )
    assert response.status_code == 200
    saved = response.json()["intervention_notice_html"]
    lowered = saved.lower()
    assert "<script" not in lowered
    assert "javascript:" not in lowered
    assert "<iframe" not in lowered
    # 正常文本仍保留
    assert "提示" in saved

    public = await client.get("/site/settings")
    assert public.status_code == 200
    assert public.json()["intervention_notice_html"] == saved


async def test_intervention_notice_empty_clears_and_omission_keeps_value(
    client: AsyncClient, admin_user: dict
):
    """省略字段保持原值；空串保存后返回空串；显式 null 回退默认文案。"""
    headers = auth_header(admin_user)
    cleaned = sanitize_announcement_html(INTERVENTION_HTML)

    response = await client.put(
        "/admin/site/settings",
        json={"site_name": "平台", "intervention_notice_html": INTERVENTION_HTML},
        headers=headers,
    )
    assert response.json()["intervention_notice_html"] == cleaned

    # 省略该字段：保持原值，不能被其他设置保存操作清空
    response = await client.put(
        "/admin/site/settings",
        json={"site_name": "平台改名"},
        headers=headers,
    )
    assert response.json()["intervention_notice_html"] == cleaned
    assert (await client.get("/site/settings")).json()[
        "intervention_notice_html"
    ] == cleaned

    # 空串：管理员显式清空，前台不显示
    response = await client.put(
        "/admin/site/settings",
        json={"site_name": "平台改名", "intervention_notice_html": ""},
        headers=headers,
    )
    assert response.status_code == 200
    assert response.json()["intervention_notice_html"] == ""
    assert (await client.get("/site/settings")).json()["intervention_notice_html"] == ""

    # 显式 null：落 NULL，读取侧回退默认文案
    response = await client.put(
        "/admin/site/settings",
        json={"site_name": "平台改名", "intervention_notice_html": None},
        headers=headers,
    )
    assert response.status_code == 200
    assert (
        response.json()["intervention_notice_html"]
        == DEFAULT_INTERVENTION_NOTICE_HTML
    )
    assert (
        (await client.get("/site/settings")).json()["intervention_notice_html"]
        == DEFAULT_INTERVENTION_NOTICE_HTML
    )


async def test_intervention_notice_response_sanitizes_unsafe_legacy_value(
    client: AsyncClient, db_session: AsyncSession
):
    """读取侧兜底：即使旧数据/绕过接口写入危险 HTML，公开响应也会清洗。"""
    from app.models.site_setting import SiteSetting

    setting = (
        await db_session.execute(select(SiteSetting).where(SiteSetting.id == 1))
    ).scalar_one()
    setting.intervention_notice_html = (
        "<b>提示</b><script>alert(1)</script>"
        '<iframe src="https://evil.example"></iframe>'
        '<a href="javascript:alert(2)">点我</a>'
    )
    await db_session.commit()

    response = await client.get("/site/settings")
    assert response.status_code == 200
    saved = response.json()["intervention_notice_html"]
    lowered = saved.lower()
    assert "<script" not in lowered
    assert "javascript:" not in lowered
    assert "<iframe" not in lowered
    assert "提示" in saved


async def test_customer_service_and_community_qr_upload_replace_delete(
    client: AsyncClient, admin_user: dict, monkeypatch, tmp_path
):
    """客服 / 社群二维码：上传写入 /uploads/site/、公开可读、替换删旧文件、删除清空。"""
    from app.core import config

    monkeypatch.setattr(config.settings, "UPLOAD_DIR", str(tmp_path))
    headers = auth_header(admin_user)
    cases = [
        ("customer-service-qr", "customer_service_qr_url"),
        ("community-qr", "community_qr_url"),
    ]

    for endpoint, field in cases:
        # 默认未配置
        assert (await client.get("/site/settings")).json()[field] is None

        response = await client.put(
            f"/admin/site/{endpoint}",
            files={"qr": ("qr.png", BytesIO(_PNG), "image/png")},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        first_url = response.json()[field]
        assert first_url.endswith(".png")
        # 必须落在 site 子目录下，_remove_site_file 才能清理
        assert first_url.startswith("/uploads/site/")
        first_path = tmp_path / "site" / first_url.rsplit("/", 1)[-1]
        assert first_path.is_file()
        # 公开接口立即可读（个人中心据此渲染，无需登录）
        assert (await client.get("/site/settings")).json()[field] == first_url

        # 替换：新文件写入，旧文件从磁盘删除
        response = await client.put(
            f"/admin/site/{endpoint}",
            files={"qr": ("qr2.png", BytesIO(_PNG), "image/png")},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        second_url = response.json()[field]
        assert second_url != first_url
        second_path = tmp_path / "site" / second_url.rsplit("/", 1)[-1]
        assert second_path.is_file()
        assert not first_path.exists()

        # 删除：清空列并删掉当前文件
        response = await client.delete(f"/admin/site/{endpoint}", headers=headers)
        assert response.status_code == 200, response.text
        assert response.json()[field] is None
        assert not second_path.exists()
        assert (await client.get("/site/settings")).json()[field] is None


async def test_qr_upload_requires_admin(client: AsyncClient):
    """二维码上传/删除仅管理员可用；未登录返回 401。"""
    for endpoint in ("customer-service-qr", "community-qr"):
        response = await client.put(
            f"/admin/site/{endpoint}",
            files={"qr": ("qr.png", BytesIO(_PNG), "image/png")},
        )
        assert response.status_code in (401, 403)
        response = await client.delete(f"/admin/site/{endpoint}")
        assert response.status_code in (401, 403)


async def test_qr_urls_clearable_via_generic_settings_put(
    client: AsyncClient, admin_user: dict, monkeypatch, tmp_path
):
    """通用站点设置保存接口也能清空/设置二维码 URL（字段出现即覆盖）。"""
    from app.core import config

    monkeypatch.setattr(config.settings, "UPLOAD_DIR", str(tmp_path))
    headers = auth_header(admin_user)
    response = await client.put(
        "/admin/site/customer-service-qr",
        files={"qr": ("qr.png", BytesIO(_PNG), "image/png")},
        headers=headers,
    )
    qr_url = response.json()["customer_service_qr_url"]
    assert qr_url

    # 未传该字段：保持不变
    response = await client.put(
        "/admin/site/settings",
        json={"site_name": "平台改名"},
        headers=headers,
    )
    assert response.json()["customer_service_qr_url"] == qr_url

    # 显式 null：清空
    response = await client.put(
        "/admin/site/settings",
        json={"site_name": "平台改名", "customer_service_qr_url": None},
        headers=headers,
    )
    assert response.status_code == 200
    assert response.json()["customer_service_qr_url"] is None
    assert (await client.get("/site/settings")).json()["customer_service_qr_url"] is None
