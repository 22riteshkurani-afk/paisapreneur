import os
import subprocess
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from backend.app import app
from backend.services.production import RATE_LIMITERS


def test_app_imports_when_started_from_backend_directory():
    backend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    proc = subprocess.run(
        [sys.executable, "-c", "import app"],
        cwd=backend_dir,
        capture_output=True,
        text=True,
    )

    assert proc.returncode == 0, proc.stderr.strip()


def test_chat_endpoint_returns_payload():
    client = app.test_client()
    response = client.post(
        "/api/chat",
        json={"message": "Help me create a strong career summary"},
    )

    assert response.status_code == 200
    data = response.get_json()
    assert "response" in data
    assert isinstance(data["response"], str)


def test_chat_endpoint_rate_limited_after_many_requests():
    client = app.test_client()
    RATE_LIMITERS["ai"]._requests.clear()

    response = None
    for _ in range(21):
        response = client.post(
            "/api/chat",
            json={"message": "Rate limit test"},
        )
        if response.status_code == 429:
            break

    assert response is not None
    assert response.status_code == 429


def test_user_profile_endpoint_round_trip():
    client = app.test_client()
    unique_email = f"profile.user.{os.urandom(4).hex()}@example.com"
    response = client.post(
        "/api/auth/register",
        json={"email": unique_email, "password": "Password123!", "full_name": "Profile User"},
    )

    assert response.status_code == 201, response.get_data(as_text=True)
    token = response.get_json()["access_token"]

    profile_get = client.get(
        "/api/profile",
        headers={"Authorization": f"Bearer {token}"},
    )
    print("profile_get body:", profile_get.get_data(as_text=True))
    assert profile_get.status_code == 200

    payload = {"full_name": "Updated Profile User", "headline": "Product Builder", "location": "Remote"}
    profile_put = client.put(
        "/api/profile",
        json=payload,
        headers={"Authorization": f"Bearer {token}"},
    )
    assert profile_put.status_code == 200, profile_put.get_data(as_text=True)
    body = profile_put.get_json()
    assert body["profile"]["full_name"] == "Updated Profile User"
    assert body["profile"]["headline"] == "Product Builder"


def _register_test_user(client):
    unique_email = f"auth.user.{os.urandom(4).hex()}@example.com"
    resp = client.post(
        "/api/auth/register",
        json={
            "email": unique_email,
            "password": "Password123!",
            "full_name": "Auth Test User",
        },
    )
    assert resp.status_code == 201, resp.get_data(as_text=True)
    return unique_email, resp.get_json()


def test_protected_routes_reject_missing_and_invalid_tokens():
    client = app.test_client()
    protected_requests = [
        ("GET", "/api/auth/me"),
        ("GET", "/api/auth/onboarding-status"),
        ("POST", "/api/auth/complete-onboarding"),
        ("POST", "/api/auth/logout"),
        ("GET", "/api/profile"),
        ("POST", "/api/resume/generate"),
        ("GET", "/api/resume/1/export/pdf"),
        ("GET", "/api/resume/1/export/docx"),
        ("GET", "/api/jobs/search"),
        ("GET", "/api/passport/profile"),
    ]

    for method, path in protected_requests:
        missing = client.open(path, method=method)
        assert missing.status_code == 401, f"{method} {path} returned {missing.status_code} without token"

        invalid = client.open(
            path,
            method=method,
            headers={"Authorization": "Bearer not-a-valid-jwt"},
        )
        assert invalid.status_code == 401, f"{method} {path} returned {invalid.status_code} with invalid token"


def test_auth_login_me_refresh_onboarding_and_logout_flow():
    client = app.test_client()
    email, reg_data = _register_test_user(client)

    access_token = reg_data["access_token"]
    refresh_token = reg_data["refresh_token"]

    # Login with registered credentials
    login_resp = client.post(
        "/api/auth/login",
        json={"email": email, "password": "Password123!"},
    )
    assert login_resp.status_code == 200
    assert login_resp.get_json()["user"]["email"] == email

    # Wrong password rejected
    bad_login = client.post(
        "/api/auth/login",
        json={"email": email, "password": "WrongPassword!"},
    )
    assert bad_login.status_code == 401

    # /api/auth/me returns current user with access token
    me_resp = client.get(
        "/api/auth/me",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert me_resp.status_code == 200
    assert me_resp.get_json()["user"]["email"] == email

    # Refresh token must NOT be accepted on access-only endpoints
    profile_with_refresh = client.get(
        "/api/profile",
        headers={"Authorization": f"Bearer {refresh_token}"},
    )
    assert profile_with_refresh.status_code == 401

    # Access token must NOT be accepted on /api/auth/refresh
    refresh_with_access = client.post(
        "/api/auth/refresh",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert refresh_with_access.status_code == 401

    # Refresh token works on /api/auth/refresh and returns a usable access token
    refresh_resp = client.post(
        "/api/auth/refresh",
        headers={"Authorization": f"Bearer {refresh_token}"},
    )
    assert refresh_resp.status_code == 200
    new_access_token = refresh_resp.get_json()["access_token"]
    assert new_access_token

    # Onboarding status and completion work with refreshed access token
    status_before = client.get(
        "/api/auth/onboarding-status",
        headers={"Authorization": f"Bearer {new_access_token}"},
    )
    assert status_before.status_code == 200
    assert status_before.get_json()["onboarding_completed"] is False

    complete_resp = client.post(
        "/api/auth/complete-onboarding",
        headers={"Authorization": f"Bearer {new_access_token}"},
    )
    assert complete_resp.status_code == 200
    assert complete_resp.get_json()["user"]["onboarding_completed"] is True

    # Logout succeeds with valid access token
    logout_resp = client.post(
        "/api/auth/logout",
        headers={"Authorization": f"Bearer {new_access_token}"},
    )
    assert logout_resp.status_code == 200
    assert logout_resp.get_json()["success"] is True


def test_protected_resume_and_module_routes_accept_valid_token():
    client = app.test_client()
    _, reg_data = _register_test_user(client)
    headers = {"Authorization": f"Bearer {reg_data['access_token']}"}

    gen = client.post("/api/resume/generate", json={"prompt": "Senior Engineer"}, headers=headers)
    assert gen.status_code == 200
    assert "content" in gen.get_json()

    pdf = client.get("/api/resume/1/export/pdf", headers=headers)
    assert pdf.status_code == 200
    assert pdf.get_json()["ok"] is True

    docx = client.get("/api/resume/1/export/docx", headers=headers)
    assert docx.status_code == 200
    assert docx.get_json()["ok"] is True

    passport = client.get("/api/passport/profile", headers=headers)
    assert passport.status_code == 200
    assert "profile" in passport.get_json()


def test_production_requires_jwt_secret_key():
    backend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    env = os.environ.copy()
    env["FLASK_ENV"] = "production"
    env.pop("JWT_SECRET_KEY", None)
    env.pop("SECRET_KEY", None)
    proc = subprocess.run(
        [sys.executable, "-c", "import app"],
        cwd=backend_dir,
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode != 0
    assert "JWT_SECRET_KEY" in proc.stderr


def test_invalid_jwt_identity_is_rejected_cleanly():
    from backend.auth.utils import parse_user_id

    assert parse_user_id("42") == 42
    assert parse_user_id(7) == 7
    assert parse_user_id(None) is None
    assert parse_user_id("") is None
    assert parse_user_id("not-an-int") is None
    assert parse_user_id(True) is None

