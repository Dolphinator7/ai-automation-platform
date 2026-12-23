from __future__ import annotations
from datetime import datetime, timedelta, timezone
from uuid import uuid4
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app.config import Settings, settings
from app.database import Base, get_db, sqlalchemy_database_url
from app.identity import ROLE_PERMISSIONS, legacy_identity_headers_allowed, session_token_hash
from app.main import app
from app.models import AuthSession, AuditEvent, Membership, User, Workflow

@pytest.fixture
def identity_context(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'identity.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    monkeypatch.setattr(settings, "auth_mode", "production")
    monkeypatch.setattr(settings, "registration_enabled", True)
    monkeypatch.setattr(settings, "session_cookie_secure", True)
    def override_db():
        yield session
    app.dependency_overrides[get_db] = override_db
    client = TestClient(app, base_url="https://testserver")
    try:
        yield client, session
    finally:
        app.dependency_overrides.clear()
        client.close(); session.close(); engine.dispose()

def register(client, email="owner@example.com"):
    return client.post("/api/v1/auth/register", json={"email": email, "password": "CorrectHorseBattery7", "display_name": "Owner", "organisation_name": "Northwind Operations"})


def configure_production_database(monkeypatch, tmp_path):
    ca_file = tmp_path / "provider-postgres-ca.crt"
    ca_file.write_text("test-only CA fixture", encoding="ascii")
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+psycopg://db.example.com/atlasops?sslmode=verify-full",
    )
    monkeypatch.setenv("DATABASE_SSL_ROOT_CERT", str(ca_file))
    monkeypatch.setenv("RATE_LIMIT_REDIS_URL", "rediss://rate-limit.example.com:6380/0")
    monkeypatch.setenv("RATE_LIMIT_KEY_SECRET", "test-rate-limit-secret-with-at-least-32-characters")
    return ca_file


def test_register_login_me_cookie_and_logout(identity_context):
    client, db = identity_context
    created = register(client)
    assert created.status_code == 201
    assert "password_hash" not in created.json()["user"]
    assert "password" not in created.json()["user"]
    assert "atlas_session" not in created.json()
    assert created.cookies.get("atlas_session")
    assert "httponly" in created.headers["set-cookie"].lower()
    assert "secure" in created.headers["set-cookie"].lower()
    assert "samesite=lax" in created.headers["set-cookie"].lower()
    token = created.cookies["atlas_session"]
    stored = db.query(AuthSession).one()
    assert stored.token_hash == session_token_hash(token) and token not in stored.token_hash
    assert db.query(User).one().password_hash != "CorrectHorseBattery7"
    assert db.query(User).one().password_hash.startswith("scrypt$")
    first_token = client.cookies["atlas_session"]
    login = client.post("/api/v1/auth/login", json={"email": "owner@example.com", "password": "CorrectHorseBattery7"})
    assert login.status_code == 200
    assert "password_hash" not in login.json()["user"]
    assert "password" not in login.json()["user"]
    assert "atlas_session" not in login.json()
    assert client.cookies["atlas_session"] != first_token
    old_session = db.query(AuthSession).filter_by(token_hash=session_token_hash(first_token)).one()
    assert old_session.revoked_at is not None
    stale_client = TestClient(app, base_url="https://testserver")
    stale_client.cookies.set("atlas_session", first_token)
    assert stale_client.get("/api/v1/auth/me").status_code == 401
    stale_client.close()
    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200 and me.json()["role"] == "OWNER"
    current_token = client.cookies["atlas_session"]
    csrf = client.cookies.get("atlas_csrf")
    assert client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": csrf}).status_code == 204
    assert client.get("/api/v1/auth/me").status_code == 401
    assert db.query(AuthSession).filter_by(token_hash=session_token_hash(current_token)).one().revoked_at is not None
    assert all(token not in str(event.event_metadata) for event in db.query(AuditEvent).all())


def test_cors_preflight_allows_manual_trigger_idempotency_header(identity_context):
    client, _db = identity_context
    origin = settings.cors_origins[0]
    response = client.options(
        "/api/v1/workflows/workflow-id/trigger",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "idempotency-key",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin
    assert "idempotency-key" in response.headers["access-control-allow-headers"].lower()


def test_auth_failures_safe_duplicate_email_and_password_policy(identity_context):
    client, _ = identity_context
    assert register(client).status_code == 201
    assert register(client).status_code == 409
    weak = client.post("/api/v1/auth/register", json={"email":"weak@example.com", "password":"short", "display_name":"Weak", "organisation_name":"Weak Org"})
    assert weak.status_code == 422
    bad_login = client.post("/api/v1/auth/login", json={"email":"owner@example.com", "password":"WrongPassword77"})
    assert bad_login.status_code == 401 and bad_login.json()["error"]["message"] == "Email or password is incorrect."
    assert client.post("/api/v1/auth/login", json={"email":"OWNER@example.com", "password":"CorrectHorseBattery7"}).status_code == 200


def test_missing_account_runs_dummy_password_verification(monkeypatch, identity_context):
    from app.authentication import providers

    _client, db = identity_context
    attempted_hashes = []
    monkeypatch.setattr(
        providers,
        "verify_password",
        lambda _password, encoded: attempted_hashes.append(encoded) or False,
    )

    assert providers.local_identity_provider.authenticate(
        db, "missing@example.com", "IncorrectPassword77"
    ) is None
    assert attempted_hashes == [providers._DUMMY_PASSWORD_HASH]


def test_disabled_user_cannot_login_or_use_existing_session(identity_context):
    client, db = identity_context
    assert register(client, "disabled@example.com").status_code == 201
    user = db.query(User).filter_by(email="disabled@example.com").one()
    user.status = "INACTIVE"
    db.commit()

    denied_login = client.post(
        "/api/v1/auth/login",
        json={"email": "disabled@example.com", "password": "CorrectHorseBattery7"},
    )
    assert denied_login.status_code == 401
    assert denied_login.json()["error"]["message"] == "Email or password is incorrect."
    assert client.get("/api/v1/auth/me").status_code == 401
    assert client.get("/api/v1/workflows").status_code == 401


def test_production_rejects_identity_headers_and_uses_membership(identity_context):
    client, db = identity_context
    org_id = register(client).json()["organisation"]["id"]
    client.cookies.clear()
    assert client.get("/api/v1/workflows", headers={"X-Tenant-ID": org_id}).status_code == 403
    assert client.get("/api/v1/workflows", headers={"X-Actor-ID": "victim"}).status_code == 403
    assert client.post("/api/v1/auth/login", json={"email":"owner@example.com", "password":"CorrectHorseBattery7"}).status_code == 200
    assert client.get("/api/v1/workflows", headers={"X-Tenant-ID": org_id}).status_code == 403
    assert client.get("/api/v1/workflows", headers={"X-Organisation-ID": str(uuid4())}).status_code == 403
    assert client.get("/api/v1/workflows").status_code == 200
    assert db.query(Membership).count() == 1
    user_id = db.query(User).filter_by(email="owner@example.com").one().id
    created = client.post(
        "/api/v1/workflows",
        headers={"X-CSRF-Token": client.cookies["atlas_csrf"]},
        json={
            "name": "Identity-attributed workflow",
            "definition": {
                "trigger": {"type": "webhook"},
                "steps": [{"id": "normalize", "type": "HTTP_REQUEST", "config": {"url": "https://api.example.com/leads"}}],
            },
        },
    )
    assert created.status_code == 201
    assert db.query(Workflow).filter_by(id=created.json()["id"]).one().created_by == user_id

def test_cookie_mutations_require_csrf(identity_context):
    client, db = identity_context
    created = register(client)
    assert created.status_code == 201
    organisation_id = created.json()["organisation"]["id"]
    user_id = db.query(User).filter_by(email="owner@example.com").one().id
    assert client.post("/api/v1/organisations", json={"name":"No CSRF Org"}).status_code == 403
    assert client.put("/api/v1/workflows/unknown/draft", json={}).status_code == 403
    assert client.patch(f"/api/v1/organisations/{organisation_id}", json={"name":"No CSRF Org"}).status_code == 403
    assert client.delete(f"/api/v1/organisations/{organisation_id}/members/{user_id}").status_code == 403
    assert client.post(
        "/api/v1/organisations",
        headers={"Origin": "https://attacker.example", "Sec-Fetch-Site": "cross-site"},
        data={"name": "Cross-site form"},
    ).status_code == 403
    token = client.cookies["atlas_csrf"]
    assert client.patch(
        f"/api/v1/organisations/{organisation_id}",
        json={"name":"Invalid CSRF Org"}, headers={"X-CSRF-Token":"invalid"},
    ).status_code == 403
    assert client.post(
        "/api/v1/organisations",
        json={"name":"Protected Org"},
        headers={"X-CSRF-Token":token, "X-Organisation-ID":organisation_id},
    ).status_code == 201

def test_session_expiry_and_registration_configuration(identity_context, monkeypatch):
    client, db = identity_context
    assert register(client).status_code == 201
    token = client.cookies["atlas_session"]
    row = db.query(AuthSession).filter_by(token_hash=session_token_hash(token)).one()
    row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1); db.commit()
    assert client.get("/api/v1/auth/me").status_code == 401
    monkeypatch.setattr(settings, "registration_enabled", False); client.cookies.clear()
    assert register(client, "disabled@example.com").status_code == 403

def test_role_permission_matrix_is_central_and_explicit():
    assert set(ROLE_PERMISSIONS) == {"OWNER", "ADMIN", "MEMBER", "OPERATOR", "DEVELOPER", "VIEWER"}
    assert "credentials.manage" in ROLE_PERMISSIONS["OWNER"]
    assert "credentials.manage" not in ROLE_PERMISSIONS["DEVELOPER"]
    assert "executions.run" in ROLE_PERMISSIONS["OPERATOR"]
    assert "workflows.edit" not in ROLE_PERMISSIONS["VIEWER"]
    assert "organisation.manage" in ROLE_PERMISSIONS["ADMIN"]
    assert "workflows.edit" in ROLE_PERMISSIONS["MEMBER"]
    assert "credentials.manage" not in ROLE_PERMISSIONS["MEMBER"]
    assert "approvals.decide" not in ROLE_PERMISSIONS["MEMBER"]


def test_member_role_and_admin_owner_protection(identity_context):
    owner_client, db = identity_context
    owner_response = register(owner_client, "owner@example.com")
    organisation_id = owner_response.json()["organisation"]["id"]
    owner_csrf = owner_client.cookies.get("atlas_csrf")
    assert owner_csrf is not None
    second_owner_client = TestClient(app, base_url="https://testserver")
    second_owner_response = register(second_owner_client, "second-owner@example.com")
    admin_client = TestClient(app, base_url="https://testserver")
    register(admin_client, "admin@example.com")
    admin_csrf = admin_client.cookies.get("atlas_csrf")
    assert admin_csrf is not None
    member_client = TestClient(app, base_url="https://testserver")
    register(member_client, "member@example.com")

    def add_member(email, role):
        return owner_client.post(
            f"/api/v1/organisations/{organisation_id}/members",
            json={"email": email, "role": role},
            headers={"X-CSRF-Token": owner_csrf},
        )

    assert add_member("second-owner@example.com", "OWNER").status_code == 201
    assert add_member("admin@example.com", "ADMIN").status_code == 201
    added_member = add_member("member@example.com", "MEMBER")
    assert added_member.status_code == 201
    assert added_member.json()["role"] == "MEMBER"
    assert member_client.get(
        "/api/v1/workflows",
        headers={"X-Organisation-ID": organisation_id},
    ).status_code == 200
    member_csrf = member_client.cookies.get("atlas_csrf")
    assert member_csrf is not None
    denied_credential_write = member_client.post(
        "/api/v1/credentials",
        headers={
            "X-Organisation-ID": organisation_id,
            "X-CSRF-Token": member_csrf,
        },
        json={"name": "blocked", "provider": "HTTP", "secret": {"token": "not-a-real-secret"}},
    )
    assert denied_credential_write.status_code == 403

    second_owner_id = second_owner_response.json()["user"]["id"]
    demotion = admin_client.patch(
        f"/api/v1/organisations/{organisation_id}/members/{second_owner_id}",
        json={"role": "VIEWER"},
        headers={"X-CSRF-Token": admin_csrf},
    )
    removal = admin_client.delete(
        f"/api/v1/organisations/{organisation_id}/members/{second_owner_id}",
        headers={"X-CSRF-Token": admin_csrf},
    )
    assert demotion.status_code == 403
    assert removal.status_code == 403
    assert db.query(Membership).filter_by(user_id=second_owner_id, tenant_id=organisation_id).one().role == "OWNER"

    second_owner_client.close()
    admin_client.close()
    member_client.close()


def test_production_forces_session_auth_even_when_legacy_mode_is_set(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "auth_mode", "development")
    assert legacy_identity_headers_allowed() is False


@pytest.mark.parametrize("app_env", ["staging", "prod", "production"])
def test_non_development_environments_reject_legacy_identity_headers(monkeypatch, app_env):
    monkeypatch.setattr(settings, "app_env", app_env)
    monkeypatch.setattr(settings, "auth_mode", "development")
    assert legacy_identity_headers_allowed() is False


@pytest.mark.parametrize(("app_env", "auth_mode"), [("development", "development"), ("test", "test")])
def test_legacy_identity_headers_require_explicit_development_or_test_mode(monkeypatch, app_env, auth_mode):
    monkeypatch.setattr(settings, "app_env", app_env)
    monkeypatch.setattr(settings, "auth_mode", auth_mode)
    assert legacy_identity_headers_allowed() is True


def test_production_environment_forces_auth_mode_and_secure_cookies(monkeypatch, tmp_path):
    from cryptography.fernet import Fernet

    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("AUTH_MODE", "development")
    monkeypatch.setenv("AUTH_COOKIE_SECURE", "false")
    monkeypatch.setenv("CORS_ORIGINS", "https://console.example.com")
    monkeypatch.setenv("CREDENTIAL_ENCRYPTION_KEYS", Fernet.generate_key().decode("ascii"))
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://atlasops:strong-password@db/atlasops")
    configure_production_database(monkeypatch, tmp_path)
    production = Settings.from_env()
    assert production.auth_mode == "production"
    assert production.session_cookie_secure is True
    assert production.cors_origins == ["https://console.example.com"]


def test_staging_forces_secure_auth_mode_and_secure_cookies(monkeypatch, tmp_path):
    from cryptography.fernet import Fernet

    monkeypatch.setenv("APP_ENV", "staging")
    monkeypatch.setenv("AUTH_MODE", "development")
    monkeypatch.setenv("AUTH_COOKIE_SECURE", "false")
    monkeypatch.setenv("CORS_ORIGINS", "https://staging.example.com")
    monkeypatch.setenv("CREDENTIAL_ENCRYPTION_KEYS", Fernet.generate_key().decode("ascii"))
    configure_production_database(monkeypatch, tmp_path)

    staging = Settings.from_env()

    assert staging.auth_mode == "staging"
    assert staging.session_cookie_secure is True
    assert staging.cors_origins == ["https://staging.example.com"]


def test_staging_requires_postgresql_full_tls_verification(monkeypatch, tmp_path):
    monkeypatch.setenv("APP_ENV", "staging")
    monkeypatch.setenv("AUTH_MODE", "staging")
    configure_production_database(monkeypatch, tmp_path)
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://db.example.com/atlasops?sslmode=require")

    with pytest.raises(ValueError, match="sslmode=verify-full"):
        Settings.from_env()


def test_staging_rejects_http_cors_origins(monkeypatch, tmp_path):
    from cryptography.fernet import Fernet

    monkeypatch.setenv("APP_ENV", "staging")
    monkeypatch.setenv("AUTH_MODE", "staging")
    monkeypatch.setenv("CORS_ORIGINS", "http://staging.example.com")
    monkeypatch.setenv("CREDENTIAL_ENCRYPTION_KEYS", Fernet.generate_key().decode("ascii"))
    configure_production_database(monkeypatch, tmp_path)

    with pytest.raises(ValueError, match="HTTPS origins"):
        Settings.from_env()


def test_explicit_production_auth_mode_enables_production_configuration(monkeypatch, tmp_path):
    from cryptography.fernet import Fernet

    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("AUTH_MODE", "production")
    monkeypatch.setenv("AUTH_COOKIE_SECURE", "false")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://user:pass@localhost/atlasops")
    monkeypatch.setenv("CORS_ORIGINS", "https://console.example.com")
    monkeypatch.setenv("CREDENTIAL_ENCRYPTION_KEYS", Fernet.generate_key().decode("ascii"))
    configure_production_database(monkeypatch, tmp_path)
    production = Settings.from_env()
    assert production.auth_mode == "production"
    assert production.session_cookie_secure is True


def test_unknown_auth_mode_is_rejected(monkeypatch):
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("AUTH_MODE", "dev")
    with pytest.raises(ValueError, match="AUTH_MODE must be"):
        Settings.from_env()


def test_production_requires_an_explicit_database_url(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_SSL_ROOT_CERT", raising=False)
    with pytest.raises(ValueError, match="DATABASE_URL must be configured in production"):
        Settings.from_env()


def test_production_rejects_sqlite_database_url(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("DATABASE_URL", "sqlite:///./atlasops.db")
    with pytest.raises(ValueError, match="must use PostgreSQL"):
        Settings.from_env()


def test_production_rejects_http_cors_origin_and_invalid_encryption_key(monkeypatch, tmp_path):
    from cryptography.fernet import Fernet

    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("DATABASE_URL", "postgresql://atlasops:example@db/atlasops")
    monkeypatch.setenv("CORS_ORIGINS", "http://console.example.com")
    monkeypatch.setenv("CREDENTIAL_ENCRYPTION_KEYS", Fernet.generate_key().decode("ascii"))
    configure_production_database(monkeypatch, tmp_path)
    with pytest.raises(ValueError, match="HTTPS origins"):
        Settings.from_env()

    monkeypatch.setenv("CORS_ORIGINS", "https://console.example.com")
    monkeypatch.setenv("CREDENTIAL_ENCRYPTION_KEYS", "not-a-fernet-key")
    with pytest.raises(ValueError, match="valid Fernet keys"):
        Settings.from_env()


def test_production_rejects_unrestricted_forwarded_headers(monkeypatch, tmp_path):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("DATABASE_URL", "postgresql://atlasops:example@db/atlasops")
    monkeypatch.setenv("CORS_ORIGINS", "https://console.example.com")
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "*")
    configure_production_database(monkeypatch, tmp_path)
    with pytest.raises(ValueError, match="must not trust all proxy sources"):
        Settings.from_env()


def test_postgresql_urls_use_the_declared_psycopg_driver():
    assert sqlalchemy_database_url("postgresql://db/app") == "postgresql+psycopg://db/app"
    assert sqlalchemy_database_url("postgresql+psycopg://db/app") == "postgresql+psycopg://db/app"


@pytest.mark.parametrize("sslmode", ["", "require", "verify-ca", "prefer", "disable"])
def test_production_requires_postgresql_full_tls_verification(monkeypatch, tmp_path, sslmode):
    monkeypatch.setenv("APP_ENV", "production")
    configure_production_database(monkeypatch, tmp_path)
    query = f"?sslmode={sslmode}" if sslmode else ""
    monkeypatch.setenv(
        "DATABASE_URL",
        f"postgresql+psycopg://db.example.com/atlasops{query}",
    )
    with pytest.raises(ValueError, match="sslmode=verify-full"):
        Settings.from_env()


def test_production_requires_an_existing_explicit_postgresql_ca(monkeypatch, tmp_path):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+psycopg://db.example.com/atlasops?sslmode=verify-full",
    )
    monkeypatch.delenv("DATABASE_SSL_ROOT_CERT", raising=False)
    with pytest.raises(ValueError, match="requires DATABASE_SSL_ROOT_CERT"):
        Settings.from_env()

    monkeypatch.setenv("DATABASE_SSL_ROOT_CERT", str(tmp_path / "missing.crt"))
    with pytest.raises(ValueError, match="absolute, readable file"):
        Settings.from_env()


def test_production_accepts_ca_certificate_in_database_url(monkeypatch, tmp_path):
    from urllib.parse import quote

    from cryptography.fernet import Fernet

    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("CORS_ORIGINS", "https://console.example.com")
    monkeypatch.setenv("CREDENTIAL_ENCRYPTION_KEYS", Fernet.generate_key().decode("ascii"))
    ca_file = tmp_path / "provider-postgres-ca.crt"
    ca_file.write_text("test-only CA fixture", encoding="ascii")
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+psycopg://db.example.com/atlasops"
        f"?sslmode=verify-full&sslrootcert={quote(str(ca_file))}",
    )
    monkeypatch.delenv("DATABASE_SSL_ROOT_CERT", raising=False)
    production = Settings.from_env()
    assert production.database_ssl_root_cert is None


def test_database_connect_args_pass_ca_certificate_to_psycopg(tmp_path):
    from app.database import database_connect_args

    ca_file = tmp_path / "provider-postgres-ca.crt"
    ca_file.write_text("test-only CA fixture", encoding="ascii")
    assert database_connect_args(
        "postgresql+psycopg://db.example.com/atlasops",
        str(ca_file),
    ) == {"sslrootcert": str(ca_file)}
    assert database_connect_args("sqlite:///./test.db") == {"check_same_thread": False}
    with pytest.raises(ValueError, match="requires a PostgreSQL"):
        database_connect_args("sqlite:///./test.db", str(ca_file))


def test_admin_can_manage_organisation_settings(identity_context):
    owner_client, db = identity_context
    created = register(owner_client, "owner-admin@example.com")
    org_id = created.json()["organisation"]["id"]
    other_client = TestClient(app, base_url="https://testserver")
    other = register(other_client, "second-admin@example.com")
    assert other.status_code == 201
    invite = owner_client.post(
        f"/api/v1/organisations/{org_id}/members",
        json={"email": "second-admin@example.com", "role": "ADMIN"},
        headers={"X-CSRF-Token": owner_client.cookies["atlas_csrf"]},
    )
    assert invite.status_code == 201
    patch_response = other_client.patch(
        f"/api/v1/organisations/{org_id}",
        json={"name": "Northwind Admin Managed"},
        headers={"X-CSRF-Token": other_client.cookies["atlas_csrf"]},
    )
    assert patch_response.status_code == 200
    assert patch_response.json()["name"] == "Northwind Admin Managed"
    other_client.close()


def test_development_selectors_and_authenticated_identity_precedence(identity_context, monkeypatch):
    client, _ = identity_context
    monkeypatch.setattr(settings, "auth_mode", "development")
    selected = "unprovisioned-development-tenant"
    assert client.get("/api/v1/workflows", headers={"X-Tenant-ID": selected, "X-Actor-ID": "dev-user"}).status_code == 200
    monkeypatch.setattr(settings, "auth_mode", "production")
    created = register(client, "precedence@example.com")
    org_id = created.json()["organisation"]["id"]
    response = client.get("/api/v1/workflows", headers={"X-Tenant-ID": "attacker-selected-org"})
    assert response.status_code == 403  # cookie session is valid, but production rejects the legacy selector


def test_membership_scoped_role_and_final_owner_guard(identity_context):
    owner_client, db = identity_context
    created = register(owner_client, "first@example.com")
    org_id = created.json()["organisation"]["id"]
    owner = db.query(User).filter_by(email="first@example.com").one()
    token = owner_client.cookies["atlas_csrf"]
    last_owner = owner_client.patch(
        f"/api/v1/organisations/{org_id}/members/{owner.id}",
        json={"role":"VIEWER", "status":"INACTIVE"}, headers={"X-CSRF-Token":token},
    )
    assert last_owner.status_code == 409
    last_owner_delete = owner_client.delete(
        f"/api/v1/organisations/{org_id}/members/{owner.id}",
        headers={"X-CSRF-Token": token},
    )
    assert last_owner_delete.status_code == 409

    other_client = TestClient(app, base_url="https://testserver")
    other = register(other_client, "second@example.com")
    assert other.status_code == 201
    csrf = owner_client.cookies.get("atlas_csrf")
    assert csrf is not None
    invited = owner_client.post(
        f"/api/v1/organisations/{org_id}/members",
        json={"email":"second@example.com", "role":"VIEWER"}, headers={"X-CSRF-Token":csrf},
    )
    assert invited.status_code == 201
    assert db.query(AuditEvent).filter_by(event_type="member_added", entity_id=other.json()["user"]["id"]).count() == 1
    changed = owner_client.patch(
        f"/api/v1/organisations/{org_id}/members/{other.json()['user']['id']}",
        json={"role": "DEVELOPER"}, headers={"X-CSRF-Token": csrf},
    )
    assert changed.status_code == 200
    assert db.query(AuditEvent).filter_by(event_type="member_role_changed", entity_id=other.json()["user"]["id"]).count() == 1
    other_client.cookies.update(other.cookies)
    read = other_client.get("/api/v1/workflows", headers={"X-Organisation-ID":org_id})
    assert read.status_code == 200
    other_csrf = other_client.cookies.get("atlas_csrf") or ""
    denied = other_client.post(
        "/api/v1/credentials",
        headers={"X-Organisation-ID":org_id, "X-CSRF-Token":other_csrf},
        json={"name":"blocked","provider":"HTTP","secret":{"token":"not-a-real-secret"}},
    )
    assert denied.status_code == 403
    foreign = other_client.get("/api/v1/organisations/" + str(uuid4()) + "/members", headers={"X-Organisation-ID":org_id})
    assert foreign.status_code == 403
    removed = owner_client.delete(
        f"/api/v1/organisations/{org_id}/members/{other.json()['user']['id']}",
        headers={"X-CSRF-Token": csrf},
    )
    assert removed.status_code == 204
    assert db.query(AuditEvent).filter_by(event_type="member_removed", entity_id=other.json()["user"]["id"]).count() == 1
    assert other_client.get("/api/v1/workflows", headers={"X-Organisation-ID": org_id}).status_code == 403
    other_client.close()


def test_production_webhook_derives_tenant_from_signed_workflow(identity_context):
    from app.models import Workflow, WorkflowVersion
    client, db = identity_context
    created = register(client, "hook-owner@example.com")
    tenant_id = created.json()["organisation"]["id"]
    user = db.query(User).filter_by(email="hook-owner@example.com").one()
    workflow_id = str(uuid4()); version_id = str(uuid4())
    workflow = Workflow(id=workflow_id, tenant_id=tenant_id, name="Signed hook", status="PUBLISHED", created_by=user.id, current_version_id=version_id, published_version_id=version_id)
    version = WorkflowVersion(id=version_id, workflow_id=workflow_id, version=1, status="PUBLISHED", definition={"trigger":{"type":"webhook","signature":{"type":"hmac_sha256","credential_id":"missing-credential"}},"steps":[]}, created_by=user.id)
    db.add_all([workflow, version]); db.commit()
    client.cookies.clear()
    response = client.post(f"/api/v1/webhooks/{workflow_id}", json={"event":"ok"}, headers={"X-Correlation-ID":"webhook-safe-id"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "WEBHOOK_SIGNATURE_INVALID"
    arbitrary = client.post(f"/api/v1/webhooks/{workflow_id}", json={"event":"ok"}, headers={"X-Tenant-ID":tenant_id})
    assert arbitrary.status_code == 403
