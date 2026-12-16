"""Google 정책 정합 1·2단계 (리뷰 2026-11-28 §5.1 M1–M7, §5.2 O1) 회귀 테스트.

모든 Firestore 호출은 `tests/fake_firestore.py` 대역으로, 모든 Google 호출은
모킹한다. revoke 는 conftest 의 `revoke_calls` 가 가로채므로 실제 Google
엔드포인트로 요청이 나가지 않는다.

리뷰 §8 2단계 대응
    ① RefreshError → 리디렉션 루프 없음 + 기기 문서 삭제 (M5)
    ② revoke 200/400/timeout/5xx → done/unknown/retry (M4)
    ③ 삭제 중 처리 중이던 요청이 문서를 다시 만들지 않음 (O1, R1–R3)
       + 가드를 끄면 이 테스트가 실패함을 같은 시나리오로 보인다
    ④ 레거시 이메일 문서로 시트가 부활하지 않음 (R5)
    ⑤ v1 토큰은 재동의 전에 revoke, 새 토큰 뒤에는 revoke 없음 (M6)
    ⑥ 운영 이미지에 정책 이전 버전 포함 (M7) → test_policy_history_deploy.py
"""
from datetime import datetime, timedelta, timezone

import pytest
import requests
from flask import session
from google.auth.exceptions import RefreshError
from google.oauth2.credentials import Credentials

import app as app_module
from routes import auth as auth_module
from services import account_deletion as ad
from services import firestore_session as fs
from services import server_session
from services.session_state import auth_timestamp
from tests.fake_firestore import DELETE_FIELD, FakeFirestoreClient

USER_A = "v1_user-key-aaa"
USER_B = "v1_user-key-bbb"
EMAIL_A = "alice@example.com"


# ── 공통 픽스처 ──────────────────────────────────────────────────────────

@pytest.fixture
def db(monkeypatch):
    client = FakeFirestoreClient()
    monkeypatch.setattr(fs, "_db", client)
    monkeypatch.setattr(fs, "_DELETE_FIELD", DELETE_FIELD)
    monkeypatch.setattr(server_session, "_db", client)
    return client


@pytest.fixture
def no_sheets(monkeypatch):
    """사용자 Google Sheet 를 건드리는 호출이 하나라도 있으면 실패시킨다."""
    import services.google_sheets as gs

    def _forbidden(*args, **kwargs):
        raise AssertionError("이 흐름은 사용자 Google Sheet 를 호출하면 안 된다")

    for name in dir(gs):
        obj = getattr(gs, name)
        if callable(obj) and getattr(obj, "__module__", "") == gs.__name__:
            monkeypatch.setattr(gs, name, _forbidden)


def _client():
    app_module.app.config["TESTING"] = True
    return app_module.app.test_client()


def _expired_iso():
    return (datetime.now(timezone.utc) - timedelta(hours=1)).replace(tzinfo=None).isoformat()


def _future_iso():
    return (datetime.now(timezone.utc) + timedelta(hours=1)).replace(tzinfo=None).isoformat()


def _sign_in(client, device_id, user_key, *, token_expiry=None, email="", sheet_id="sheet-a"):
    """실제 콜백이 남기는 상태(기기 문서 + 세션)를 재현한다."""
    fs.save_device_session(device_id, user_key, f"refresh-{device_id}")
    if sheet_id:
        fs.save_user_sheet(user_key, sheet_id, "A 시트", "작품목록", allow_create=True)
    with client.session_transaction() as sess:
        sess.permanent = True
        sess["device_id"] = device_id
        sess["_csrf_token"] = "csrf"
        sess["credentials"] = {"token": f"access-{device_id}",
                               "expiry": token_expiry or _future_iso()}
        sess["user_key"] = user_key
        sess["user"] = {"email": email} if email else {}
        sess["auth_at"] = auth_timestamp()
        if sheet_id:
            sess["sheet_id"] = sheet_id
            sess["sheet_title"] = "A 시트"
            sess["worksheet_name"] = "작품목록"


def _invalid_grant(*_args, **_kwargs):
    raise RefreshError("invalid_grant: Token has been expired or revoked.",
                       {"error": "invalid_grant"})


def _user_doc_count(db, user_key):
    return {
        "device_sessions": sum(1 for d in db.docs(fs.DEVICE_SESSIONS_COLLECTION).values()
                               if d.get("user_key") == user_key),
        "server_sessions": sum(1 for d in db.docs(server_session.SESSIONS_COLLECTION).values()
                               if d.get("user_key") == user_key),
        "users": 1 if user_key in db.docs(fs.USERS_COLLECTION) else 0,
        "legacy": sum(1 for d in db.docs(fs.LEGACY_COLLECTION).values()
                      if d.get("user_key") == user_key),
    }


# ── ① M5: RefreshError / invalid_grant ──────────────────────────────────

def test_refresh_error_on_list_does_not_loop_and_removes_device_doc(db, monkeypatch):
    """재현(수정 전): `/` → 302 `/` → 302 `/` … 무한 루프, 기기 문서 잔존.

    수정 후: 첫 응답이 로그인 화면(AUTH_REVOKED)으로 가고 기기 문서가 지워진다.
    """
    client = _client()
    _sign_in(client, "dev-1", USER_A, token_expiry=_expired_iso())
    monkeypatch.setattr(Credentials, "refresh", _invalid_grant)

    resp = client.get("/")

    assert resp.status_code == 302
    assert resp.headers["Location"] == "/login?e=AUTH_REVOKED"
    assert fs.get_device_session("dev-1") is None
    # 로그인 화면은 루프 없이 안내 문구를 보여준다.
    body = client.get(resp.headers["Location"]).get_data(as_text=True)
    assert "Google 연결이 해제되었습니다. 다시 로그인해 주세요" in body
    with client.session_transaction() as sess:
        assert "credentials" not in sess
    # 사용자 설정은 재로그인 시 복원용으로 남는다 (리뷰 §6 처리표)
    assert fs.get_user_config(USER_A)["sheet_id"] == "sheet-a"


def test_refresh_error_on_json_endpoint_returns_401(db, monkeypatch):
    client = _client()
    _sign_in(client, "dev-1", USER_A, token_expiry=_expired_iso())
    monkeypatch.setattr(Credentials, "refresh", _invalid_grant)

    resp = client.post("/item/x/toggle-watched", json={"watched": True},
                       headers={"X-CSRF-Token": "csrf"})

    assert resp.status_code == 401
    assert resp.get_json()["code"] == "AUTH_REVOKED"
    assert fs.get_device_session("dev-1") is None


def test_refresh_error_inside_friendly_error_block_is_not_swallowed(db, monkeypatch):
    """설정 화면의 try/except(friendly_error) 안에서도 로그인으로 보낸다."""
    client = _client()
    _sign_in(client, "dev-1", USER_A, token_expiry=_expired_iso())
    monkeypatch.setattr(Credentials, "refresh", _invalid_grant)

    resp = client.post("/settings", data={"csrf_token": "csrf", "action": "rename_doc",
                                          "new_doc_title": "새 이름"})

    assert resp.headers["Location"] == "/login?e=AUTH_REVOKED"


def test_other_refresh_error_keeps_device_doc(db, monkeypatch):
    """invalid_grant 가 아닌 실패(일시 오류 가능)는 기기 문서를 지우지 않는다."""
    client = _client()
    _sign_in(client, "dev-1", USER_A, token_expiry=_expired_iso())

    def _other(*_a, **_k):
        raise RefreshError("temporarily_unavailable", {"error": "temporarily_unavailable"})

    monkeypatch.setattr(Credentials, "refresh", _other)
    resp = client.get("/")

    assert resp.headers["Location"] == "/login?e=AUTH_REFRESH"
    assert fs.get_device_session("dev-1") is not None


def test_auto_restore_invalid_grant_removes_device_doc(db, monkeypatch):
    """자동 복원 경로: 예전에는 아무것도 지우지 않고 return 했다(TTL 90일 잔존)."""
    client = _client()
    fs.save_device_session("dev-1", USER_A, "dead-refresh")
    with client.session_transaction() as sess:
        sess["device_id"] = "dev-1"
    monkeypatch.setattr(Credentials, "refresh", _invalid_grant)

    resp = client.get("/settings")

    assert resp.headers["Location"] == "/login?e=AUTH_REVOKED"
    assert fs.get_device_session("dev-1") is None


def test_unexpected_error_on_list_renders_error_page_instead_of_self_redirect(db, monkeypatch):
    """목록 화면 오류를 목록 화면으로 되돌리던 경로(루프 원인)도 막는다."""
    client = _client()
    _sign_in(client, "dev-1", USER_A)

    def _boom(*_a, **_k):
        raise requests.ConnectionError("network down")

    monkeypatch.setattr(auth_module, "credentials_from_session", _boom)
    resp = client.get("/")

    assert resp.status_code == 500
    assert "다시 시도" in resp.get_data(as_text=True)


def test_device_logout_never_revokes(db, revoke_calls):
    """revoke 는 프로젝트 grant 전체를 끊으므로 기기별 로그아웃에 붙이지 않는다."""
    client = _client()
    _sign_in(client, "dev-1", USER_A)
    fs.save_device_session("dev-2", USER_A, "refresh-dev-2")

    client.post("/logout", data={"csrf_token": "csrf"})

    assert revoke_calls.tokens == []
    assert fs.get_device_session("dev-2") is not None


# ── ② M4: revoke 응답 → 상태 ────────────────────────────────────────────

@pytest.mark.parametrize("status, expected", [
    (200, ad.DONE),
    (400, ad.UNKNOWN),   # invalid_token: 사용 불가일 뿐 철회 증명이 아니다
    (401, ad.UNKNOWN),
    (429, ad.RETRY),
    (500, ad.RETRY),
    (503, ad.RETRY),
])
def test_revoke_status_mapping(revoke_calls, status, expected):
    revoke_calls.respond(lambda token: status)
    assert ad.revoke_token("tok") == expected


@pytest.mark.parametrize("exc", [requests.Timeout("t"), requests.ConnectionError("c")])
def test_revoke_network_error_is_retry(revoke_calls, exc):
    def _raise(token):
        raise exc
    revoke_calls.respond(_raise)
    assert ad.revoke_token("tok") == ad.RETRY


def test_revoke_without_token_is_unknown_and_sends_nothing(revoke_calls):
    assert ad.revoke_token("") == ad.UNKNOWN
    assert ad.revoke_any([]) == ad.UNKNOWN
    assert revoke_calls.tokens == []


def test_revoke_any_stops_after_first_success(revoke_calls):
    revoke_calls.respond(lambda token: 400 if token == "dead" else 200)
    assert ad.revoke_any(["dead", "live", "other"]) == ad.DONE
    assert revoke_calls.tokens == ["dead", "live"]


def test_revoke_retry_is_retried_then_reported(revoke_calls):
    revoke_calls.respond(lambda token: 503)
    assert ad.revoke_with_retry("tok") == ad.RETRY
    assert revoke_calls.tokens == ["tok"] * ad.REVOKE_ATTEMPTS


# ── M3: 버튼 하나 삭제 흐름 ─────────────────────────────────────────────

def test_delete_account_removes_everything_and_revokes(db, revoke_calls, no_sheets):
    client = _client()
    _sign_in(client, "dev-1", USER_A, email=EMAIL_A)
    fs.save_device_session("dev-2", USER_A, "refresh-dev-2")
    server_session.save_session("other-sid", {"user_key": USER_A, "credentials": {"token": "x"}})
    # 다른 계정 문서는 건드리지 않는다
    fs.save_device_session("dev-b", USER_B, "refresh-b")
    fs.save_user_sheet(USER_B, "sheet-b", "B", "작품목록", allow_create=True)

    resp = client.post("/account/delete", data={"csrf_token": "csrf"})

    assert resp.headers["Location"] == "/login?n=DELETE_DONE"
    assert revoke_calls.tokens[0] == "refresh-dev-1"  # 현재 기기 토큰을 먼저
    assert _user_doc_count(db, USER_A) == {
        "device_sessions": 0, "server_sessions": 0, "users": 0, "legacy": 0}
    assert fs.get_device_session("dev-b") is not None
    assert fs.get_user_config(USER_B)["sheet_id"] == "sheet-b"
    body = client.get(resp.headers["Location"]).get_data(as_text=True)
    assert "삭제와 연결 해제가 완료되었습니다." in body


def test_delete_account_revoke_400_reports_unknown(db, revoke_calls):
    client = _client()
    _sign_in(client, "dev-1", USER_A)
    revoke_calls.respond(lambda token: 400)

    resp = client.post("/account/delete", data={"csrf_token": "csrf"})

    assert resp.headers["Location"] == "/login?n=DELETE_REVOKE_UNKNOWN"
    assert _user_doc_count(db, USER_A)["device_sessions"] == 0
    body = client.get(resp.headers["Location"]).get_data(as_text=True)
    assert "Google 계정의 연결 상태를 확인하지 못했으니" in body
    assert ad.GOOGLE_CONNECTIONS_URL in body


def test_delete_account_revoke_timeout_deletes_nothing(db, revoke_calls):
    """revoke 가 RETRY 면 토큰을 지우지 않아야 다시 시도할 수 있다."""
    client = _client()
    _sign_in(client, "dev-1", USER_A)

    def _timeout(token):
        raise requests.Timeout("slow")
    revoke_calls.respond(_timeout)

    resp = client.post("/account/delete", data={"csrf_token": "csrf"},
                       headers={"Referer": "http://localhost/settings"})

    assert resp.headers["Location"].endswith("/settings")
    counts = _user_doc_count(db, USER_A)
    assert counts["device_sessions"] == 1 and counts["users"] == 1 and counts["server_sessions"] == 1
    with client.session_transaction() as sess:
        assert sess.get("user_key") == USER_A  # 로그인 유지 → 다시 시도 가능
    page = client.get("/settings").get_data(as_text=True)
    assert ad.ABORTED_MESSAGE in page


def test_delete_account_without_any_token_is_unknown(db, revoke_calls):
    """토큰이 하나도 없으면 revoke=unknown. 로컬 삭제는 진행한다."""
    server_session.save_session("sid", {"user_key": USER_A})
    result = ad.delete_account(USER_A)
    assert result["revoke"] == ad.UNKNOWN
    assert ad.local_cleanup_done(result)
    assert ad.notice_code(result) == "DELETE_REVOKE_UNKNOWN"


def test_requery_catches_document_recreated_during_deletion(db, monkeypatch):
    """삭제 직후 경합으로 다시 생긴 문서를 재조회가 찾아 한 번 더 지운다."""
    fs.save_device_session("dev-1", USER_A, "r1")
    original = server_session.delete_all_sessions_for_user
    calls = {"n": 0}

    def _racy_delete(user_key):
        n = original(user_key)
        calls["n"] += 1
        if calls["n"] == 1:  # 첫 삭제 직후 처리 중이던 요청이 다시 썼다고 가정
            server_session.save_session("late-sid", {"user_key": user_key})
        return n

    monkeypatch.setattr(server_session, "delete_all_sessions_for_user", _racy_delete)
    result = ad.delete_account(USER_A)

    assert calls["n"] == 2
    assert result["server_sessions"] == ad.DONE
    assert _user_doc_count(db, USER_A)["server_sessions"] == 0


def test_requery_reports_retry_when_documents_survive(db, monkeypatch):
    """지워지지 않은 문서가 남으면 DONE 으로 보고하지 않는다."""
    fs.save_device_session("dev-1", USER_A, "r1")
    monkeypatch.setattr(fs, "delete_refs", lambda refs: False)  # 삭제가 실패하는 저장소

    result = ad.delete_account(USER_A)

    assert result["device_sessions"] == ad.RETRY
    assert not ad.local_cleanup_done(result)
    assert ad.notice_code(result) == "DELETE_PARTIAL"


def test_other_devices_are_logged_out_after_delete(db):
    a, b = _client(), _client()
    _sign_in(a, "dev-a", USER_A)
    _sign_in(b, "dev-b", USER_A)
    b.get("/settings")  # B 는 서버 세션이 있는 로그인 상태
    assert b.get("/settings").status_code == 200

    a.post("/account/delete", data={"csrf_token": "csrf"})

    resp = b.get("/settings")
    assert resp.status_code == 302 and resp.headers["Location"].startswith("/login")
    assert _user_doc_count(db, USER_A) == {
        "device_sessions": 0, "server_sessions": 0, "users": 0, "legacy": 0}


def test_delete_button_and_confirm_text_on_settings(db):
    client = _client()
    _sign_in(client, "dev-1", USER_A)
    body = client.get("/settings").get_data(as_text=True)
    assert "서비스 연결 해제 및 내 데이터 삭제" in body
    assert 'action="/account/delete"' in body
    assert "Google 시트에 저장된 작품 기록은 삭제되지 않습니다." in body
    assert "모든 기기에서 로그아웃됩니다." in body
    assert "confirm-modal.js" in body


def test_delete_button_on_connect_page_uses_confirm_modal(db):
    client = _client()
    _sign_in(client, "dev-1", USER_A, sheet_id="")
    body = client.get("/connect").get_data(as_text=True)
    assert 'action="/account/delete"' in body
    assert "data-confirm=" in body and "confirm-modal.js" in body


def test_delete_requires_csrf(db, revoke_calls):
    client = _client()
    _sign_in(client, "dev-1", USER_A)
    client.post("/account/delete", data={})
    assert revoke_calls.tokens == []
    assert _user_doc_count(db, USER_A)["device_sessions"] == 1


# ── ③ O1: 처리 중이던 요청의 재생성 방지 (R1–R3) ─────────────────────────

def _inflight_scenario(db, monkeypatch, *, expired_auth=False):
    """기기 B 의 요청이 처리되는 도중 기기 A 가 계정을 삭제한다.

    B 의 요청은 그 뒤에 (1) access token 갱신 결과를 세션에 쓰고(R1),
    (2) 기기 문서 TTL 연장·refresh token 갱신을 시도하고(R2), (3) 시트 연결을
    저장한다(R3). 반환: 요청이 끝난 뒤 남은 USER_A 문서 수.
    """
    b = _client()
    _sign_in(b, "dev-b", USER_A)
    fs.save_device_session("dev-a", USER_A, "refresh-dev-a")
    if expired_auth:
        # 자동 복원 경로: 쿠키의 서버 세션이 없고 기기 문서로 복원되는 요청
        with b.session_transaction() as sess:
            for key in ("credentials", "auth_at"):
                sess.pop(key, None)
        server_session.delete_all_sessions_for_user(USER_A)

        class _Creds:
            token = "restored"
            expiry = None
            refresh_token = "refresh-dev-b"

            def refresh(self, request):
                return None

        monkeypatch.setattr(app_module, "_build_credentials", lambda token, refresh_token: _Creds())

    def _inflight_view():
        ad.delete_account(USER_A)              # 다른 기기에서 동시에 삭제
        session["credentials"] = {"token": "refreshed", "expiry": _future_iso()}
        session["sheet_id"] = "sheet-new"
        fs.touch_device_session("dev-b")
        fs.update_refresh_token("dev-b", "rotated-refresh")
        fs.update_sheet_from_session(USER_A)
        return "ok"

    views = app_module.app.view_functions
    original = views["settings.settings"]
    views["settings.settings"] = _inflight_view
    try:
        assert b.get("/settings").status_code == 200
    finally:
        views["settings.settings"] = original
    return _user_doc_count(db, USER_A), b


def test_inflight_request_after_delete_does_not_recreate_docs(db, monkeypatch):
    counts, b = _inflight_scenario(db, monkeypatch)
    assert counts == {"device_sessions": 0, "server_sessions": 0, "users": 0, "legacy": 0}
    assert db.docs(fs.DEVICE_SESSIONS_COLLECTION) == {}
    # 그 기기는 다음 요청에서 로그인 화면으로 간다(쿠키 폴백으로 살아나지 않음)
    resp = b.get("/settings")
    assert resp.status_code == 302 and resp.headers["Location"].startswith("/login")


def test_inflight_auto_restore_after_delete_does_not_recreate_server_session(db, monkeypatch):
    counts, _b = _inflight_scenario(db, monkeypatch, expired_auth=True)
    assert counts == {"device_sessions": 0, "server_sessions": 0, "users": 0, "legacy": 0}


def _disable_o1_guard(monkeypatch):
    """O1 이전 구현(존재 확인 없는 set/merge)으로 되돌린다."""
    def _old_write(session_id, payload, *, create=False):
        ref = server_session._db.collection(server_session.SESSIONS_COLLECTION).document(
            server_session._hash(session_id))
        ref.set(dict(payload, expires_at=server_session._expires_at()))  # 존재 확인 없음
        return server_session.SAVED

    def _old_anchor(device_id, user_key):
        return True

    def _old_touch(device_id):
        fs._db.collection(fs.DEVICE_SESSIONS_COLLECTION).document(device_id).set(
            {"updated_at": fs._now(), "expires_at": fs._expires_at()}, merge=True)

    def _old_update_refresh(device_id, refresh_token):
        fs._db.collection(fs.DEVICE_SESSIONS_COLLECTION).document(device_id).set(
            {"refresh_token": refresh_token}, merge=True)

    def _old_save_sheet(user_key):
        fs._db.collection(fs.USERS_COLLECTION).document(user_key).set(
            {"sheet_id": session.get("sheet_id", "")}, merge=True)

    monkeypatch.setattr(server_session, "write_session", _old_write)
    monkeypatch.setattr(fs, "device_session_belongs_to", _old_anchor)
    monkeypatch.setattr(fs, "touch_device_session", _old_touch)
    monkeypatch.setattr(fs, "update_refresh_token", _old_update_refresh)
    monkeypatch.setattr(fs, "update_sheet_from_session", _old_save_sheet)


def test_inflight_scenario_detects_recreation_when_guard_disabled(db, monkeypatch):
    """같은 시나리오를 O1 이전 구현으로 돌리면 문서가 되살아난다.

    즉 위 테스트는 가드가 빠지면 실패한다(재현 근거: R1·R2·R3).
    """
    _disable_o1_guard(monkeypatch)
    counts, _b = _inflight_scenario(db, monkeypatch)
    assert counts["server_sessions"] >= 1   # R1
    assert "dev-b" in db.docs(fs.DEVICE_SESSIONS_COLLECTION)  # R2 (user_key 없는 고아 문서)
    assert counts["users"] == 1             # R3


def test_new_server_session_requires_live_device_anchor(db):
    """구 형식 쿠키(서버 측 값이 쿠키에 직접 있음)라도 기기 문서가 없으면
    서버 세션을 새로 만들지 않는다."""
    client = _client()
    with client.session_transaction() as sess:  # 기기 문서 없이 서버 측 값만
        sess["device_id"] = "dev-x"
        sess["credentials"] = {"token": "t", "expiry": _future_iso()}
        sess["user_key"] = USER_A
    assert _user_doc_count(db, USER_A)["server_sessions"] == 0
    with client.session_transaction() as sess:
        assert "credentials" not in sess


def test_login_callback_rotates_session_id_and_creates_docs(db, monkeypatch):
    """정당한 재생성(R8): 명시적 로그인은 새 문서를 만든다. 세션 ID 도 바뀐다."""
    client = _client()
    _sign_in(client, "dev-1", USER_A)
    old_keys = set(db.docs(server_session.SESSIONS_COLLECTION))
    ad.delete_account(USER_A)

    _callback_login(client, monkeypatch, USER_A, EMAIL_A)

    new_keys = set(db.docs(server_session.SESSIONS_COLLECTION))
    assert len(new_keys) == 1 and not (new_keys & old_keys)
    assert fs.get_device_session("dev-1")["user_key"] == USER_A


# ── ④ R5: 레거시 이메일 문서가 시트를 되살리지 않음 ────────────────────────

class _FakeCreds:
    def __init__(self, refresh_token="new-refresh"):
        self.token = "access"
        self.expiry = None
        self.refresh_token = refresh_token
        self.id_token = "id-token"


class _FakeFlow:
    def __init__(self, creds):
        self.credentials = creds
        self.code_verifier = None

    def fetch_token(self, authorization_response=None):
        return None


def _callback_login(client, monkeypatch, user_key, email, refresh_token="new-refresh"):
    monkeypatch.setattr(auth_module, "_build_flow", lambda: _FakeFlow(_FakeCreds(refresh_token)))
    monkeypatch.setattr(auth_module, "user_key_from_id_token",
                        lambda raw, aud: (user_key, {"email": email, "name": "n", "picture": ""}))
    with client.session_transaction() as sess:
        sess["oauth_state"] = "st"
    return client.get("/auth/callback?state=st&code=c")


def _seed_unmigrated_legacy(db, device_id, email):
    db.docs(fs.LEGACY_COLLECTION)[device_id] = {
        "email": email, "refresh_token": f"legacy-{device_id}",
        "sheet_id": "legacy-sheet", "sheet_title": "옛 시트", "worksheet_name": "작품목록",
        "updated_at": datetime.now(timezone.utc),
    }


def test_legacy_email_doc_does_not_resurrect_sheet_after_delete(db, monkeypatch, revoke_calls):
    client = _client()
    fs.save_user_sheet(USER_A, "sheet-a", "A", "작품목록", allow_create=True)
    _seed_unmigrated_legacy(db, "old-phone", EMAIL_A)
    # users 문서가 이미 있으므로 로그인 때 마이그레이션이 돌지 않아 레거시 문서가 남는다
    _callback_login(client, monkeypatch, USER_A, EMAIL_A)
    assert "old-phone" in db.docs(fs.LEGACY_COLLECTION)

    resp = client.post("/account/delete", data={"csrf_token": _csrf(client)})
    assert resp.headers["Location"] == "/login?n=DELETE_DONE"
    assert db.docs(fs.LEGACY_COLLECTION) == {}

    resp = _callback_login(_client(), monkeypatch, USER_A, EMAIL_A)
    assert resp.headers["Location"].endswith("/connect")  # 시트가 부활하지 않는다
    assert fs.get_user_config(USER_A) is None


def test_legacy_email_doc_of_other_email_is_kept(db):
    _seed_unmigrated_legacy(db, "someone", "other@example.com")
    result = ad.delete_account(USER_A, verified_email=EMAIL_A)
    assert ad.local_cleanup_done(result)
    assert "someone" in db.docs(fs.LEGACY_COLLECTION)


def test_restored_session_without_email_skips_legacy_email_match(db):
    """자동 복원 세션에는 검증된 이메일이 없어 레거시 이메일 문서를 맞춰 볼
    수 없다(SKIPPED). 이메일로 사용자를 추정하지 않는다 — 남은 위험으로 보고."""
    _seed_unmigrated_legacy(db, "old-phone", EMAIL_A)
    result = ad.delete_account(USER_A, verified_email="")
    assert result["legacy_email"] == ad.SKIPPED
    assert "old-phone" in db.docs(fs.LEGACY_COLLECTION)


def _csrf(client):
    with client.session_transaction() as sess:
        if not sess.get("_csrf_token"):
            sess["_csrf_token"] = "csrf"
        return sess["_csrf_token"]


# ── ⑤ M6: 구버전 범위 토큰 ──────────────────────────────────────────────

def _visit_with_device(device_id):
    client = _client()
    with client.session_transaction() as sess:
        sess["device_id"] = device_id
    return client, client.get("/settings")


def test_v1_token_is_revoked_before_reconsent_and_deleted(db, revoke_calls):
    fs.save_device_session("old", USER_A, "v1-refresh", scope_version=1)
    _client_, resp = _visit_with_device("old")
    assert revoke_calls.tokens == ["v1-refresh"]
    assert fs.get_device_session("old") is None
    assert resp.headers["Location"] == "/login?e=AUTH_RECONSENT"


def test_v1_token_not_revoked_when_account_already_has_new_token(db, revoke_calls):
    """다른 기기에 v2 토큰이 있으면 revoke 가 그 토큰까지 끊으므로 로컬 삭제만."""
    fs.save_device_session("old", USER_A, "v1-refresh", scope_version=1)
    fs.save_device_session("new", USER_A, "v2-refresh")
    _visit_with_device("old")
    assert revoke_calls.tokens == []
    assert fs.get_device_session("old") is None
    assert fs.get_device_session("new") is not None


def test_v1_revoke_retry_keeps_doc_for_next_visit(db, revoke_calls):
    fs.save_device_session("old", USER_A, "v1-refresh", scope_version=1)
    revoke_calls.respond(lambda token: 503)
    _client_, resp = _visit_with_device("old")
    assert fs.get_device_session("old") is not None
    assert resp.headers["Location"] == "/login"  # 자동 복원 없이 로그인 필요


def test_legacy_v1_without_user_key_is_deleted_without_revoke(db, revoke_calls):
    """user_key 없는 레거시 문서는 새 토큰 존재 여부를 확인할 수 없어 revoke 하지 않는다."""
    db.docs(fs.LEGACY_COLLECTION)["old"] = {"refresh_token": "legacy-v1"}
    _visit_with_device("old")
    assert revoke_calls.tokens == []
    assert "old" not in db.docs(fs.LEGACY_COLLECTION)


def test_login_callback_never_revokes_and_drops_legacy_doc(db, monkeypatch, revoke_calls):
    """새 토큰 발급 뒤(콜백)에는 revoke 하지 않는다. 이 기기 레거시 문서는 로컬 삭제."""
    client = _client()
    fs.save_device_session("dev-1", USER_A, "v1-refresh", scope_version=1)
    db.docs(fs.LEGACY_COLLECTION)["dev-1"] = {"refresh_token": "legacy-v1", "user_key": USER_A}
    with client.session_transaction() as sess:
        sess["device_id"] = "dev-1"

    _callback_login(client, monkeypatch, USER_A, EMAIL_A, refresh_token="v2-refresh")

    assert revoke_calls.tokens == []
    doc = fs.get_device_session("dev-1")
    assert doc["refresh_token"] == "v2-refresh" and doc["scope_version"] == 2
    assert "dev-1" not in db.docs(fs.LEGACY_COLLECTION)
