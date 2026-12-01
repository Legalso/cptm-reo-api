"""Link de nova senha: o admin gera, a pessoa troca a senha e já entra (uso único)."""

import uuid

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import create_invite_token
from app.models.audit_log import AuditLog
from app.models.enums import Role
from app.models.user import User
from tests.conftest import DEFAULT_PASSWORD, UserFactory, auth_headers

NEW_PASSWORD = "Senha-nova-456"


async def _link(client: AsyncClient, user: User, headers: dict[str, str]) -> dict[str, str]:
    resp = await client.post(f"/usuarios/{user.id}/redefinir-senha", headers=headers)
    assert resp.status_code == 201
    return resp.json()  # type: ignore[no-any-return]


async def test_admin_generates_link_and_user_resets_password(
    client: AsyncClient,
    make_user: UserFactory,
    admin: User,
    admin_headers: dict[str, str],
    session: AsyncSession,
) -> None:
    user = await make_user(Role.TECHNICIAN)
    link = await _link(client, user, admin_headers)
    assert link["email"] == user.email
    assert link["link"].endswith(f"/redefinir-senha/{link['token']}")

    reset = await client.post(
        "/auth/senha/redefinir", json={"token": link["token"], "senha": NEW_PASSWORD}
    )
    assert reset.status_code == 200
    assert reset.json()["user"]["id"] == str(user.id)
    assert "password_hash" not in reset.json()["user"]

    old = await client.post("/auth/login", json={"login": user.email, "password": DEFAULT_PASSWORD})
    assert old.status_code == 401
    new = await client.post("/auth/login", json={"login": user.email, "password": NEW_PASSWORD})
    assert new.status_code == 200

    actions = (
        await session.scalars(
            select(AuditLog.action)
            .where(AuditLog.entity_id == user.id)
            .order_by(AuditLog.created_at)
        )
    ).all()
    assert actions == ["password_reset_link", "password_reset"]


async def test_link_is_single_use(
    client: AsyncClient, make_user: UserFactory, admin_headers: dict[str, str]
) -> None:
    user = await make_user()
    token = (await _link(client, user, admin_headers))["token"]
    first = await client.post(
        "/auth/senha/redefinir", json={"token": token, "password": NEW_PASSWORD}
    )
    assert first.status_code == 200

    again = await client.post(
        "/auth/senha/redefinir", json={"token": token, "password": "Outra-senha-789"}
    )
    assert again.status_code == 401
    assert again.json()["code"] == "invalid_token"


async def test_other_token_types_and_garbage_are_rejected(
    client: AsyncClient, make_user: UserFactory
) -> None:
    user = await make_user()
    invite, _ = create_invite_token(
        email="x@cptm.sp.gov.br", name="X", role=Role.OPERATOR, registration=None
    )
    for token in (invite, auth_headers(user)["Authorization"].removeprefix("Bearer "), "a" * 40):
        resp = await client.post(
            "/auth/senha/redefinir", json={"token": token, "password": NEW_PASSWORD}
        )
        assert resp.status_code == 401
        assert resp.json()["code"] == "invalid_token"


async def test_reset_validation(client: AsyncClient) -> None:
    short = await client.post(
        "/auth/senha/redefinir", json={"token": "x" * 20, "password": "curta"}
    )
    assert short.status_code == 422
    missing = await client.post("/auth/senha/redefinir", json={"password": NEW_PASSWORD})
    assert missing.status_code == 422


async def test_link_permissions(
    client: AsyncClient, make_user: UserFactory, admin_headers: dict[str, str]
) -> None:
    user = await make_user()
    url = f"/usuarios/{user.id}/redefinir-senha"
    assert (await client.post(url)).status_code == 401
    for role in (Role.SUPERVISOR, Role.OPERATOR):
        resp = await client.post(url, headers=auth_headers(await make_user(role)))
        assert resp.status_code == 403
    missing = await client.post(f"/usuarios/{uuid.uuid4()}/redefinir-senha", headers=admin_headers)
    assert missing.status_code == 404
    bad_id = await client.post("/usuarios/nao-e-uuid/redefinir-senha", headers=admin_headers)
    assert bad_id.status_code == 422


async def test_inactive_user_gets_no_link_and_old_link_stops_working(
    client: AsyncClient,
    make_user: UserFactory,
    admin_headers: dict[str, str],
    session: AsyncSession,
) -> None:
    inactive = await make_user(active=False)
    resp = await client.post(f"/usuarios/{inactive.id}/redefinir-senha", headers=admin_headers)
    assert resp.status_code == 409
    assert resp.json()["code"] == "user_inactive"

    # Link gerado quando a pessoa estava ativa não serve depois que ela é desativada.
    user = await make_user()
    token = (await _link(client, user, admin_headers))["token"]
    user.active = False
    await session.flush()
    late = await client.post(
        "/auth/senha/redefinir", json={"token": token, "password": NEW_PASSWORD}
    )
    assert late.status_code == 401
    assert late.json()["code"] == "inactive_user"
