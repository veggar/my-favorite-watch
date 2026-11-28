import logging
import os
import secrets
from functools import wraps
from urllib.parse import urlsplit

from flask import (
    Blueprint,
    current_app,
    flash,
    make_response,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from google_auth_oauthlib.flow import Flow
import google.auth.transport.requests
from google.auth.exceptions import RefreshError

from services import account_deletion
from services.errors import GoogleConnectionLost
from services.firestore_session import (
    apply_sheet_to_session,
    delete_all_device_sessions,
    delete_device_session,
    delete_legacy_document,
    get_device_session,
    get_refresh_token,
    get_user_config,
    migrate_legacy_user,
    save_device_session,
    update_refresh_token,
)
from services.google_credentials import (
    OAUTH_SCOPE_VERSION,
    SCOPES,
    TOKEN_URI,
    AUTH_URI,
    client_id as _client_id,
    client_secret as _client_secret,
    credentials_from_session,
    session_payload,
)
from services import server_session
from services.hybrid_session import mark_new_login
from services.color_world_link import app_playtest_url_from_env
from services.session_state import auth_timestamp, new_device_id
from services.user_identity import (
    USER_KEY_VERSION,
    UserIdentityError,
    user_key_from_id_token,
)

logger = logging.getLogger(__name__)

auth_bp = Blueprint("auth", __name__)

REDIRECT_URI = os.environ.get("REDIRECT_URI", "http://localhost:8090/auth/callback")

# 전환 기간 동안 남아 있는 예전 쿠키. 더 이상 발급하지 않고 로그아웃 시
# 삭제만 한다. Firebase Hosting 이 이 쿠키를 백엔드로 전달하지 않으므로
# 읽기 용도로도 쓸 수 없다.
LEGACY_DEVICE_COOKIE = "device_id"

# ── 인증 실패 코드 (P0-1) ─────────────────────────────────────────────────
# 화면에는 원인별 안내 문구와 추적용 코드만 노출하고, 실제 원인(예외 타입 ·
# state 불일치 여부)은 서버 로그에만 남긴다. OAuth code 와 state 값 자체는
# 어느 쪽에도 기록하지 않는다(security.md Sanitization).
AUTH_ERROR_MESSAGES = {
    "AUTH_STATE_MISSING": "로그인 요청 정보가 만료되었습니다. 다시 로그인해주세요.",
    "AUTH_STATE_MISMATCH": "로그인 요청을 확인하지 못했습니다. 다시 로그인해주세요.",
    "AUTH_DENIED": "Google 계정 접근이 승인되지 않았습니다. 다시 시도해주세요.",
    "AUTH_PROVIDER": "Google 인증 중 문제가 발생했습니다. 잠시 후 다시 시도해주세요.",
    "AUTH_TOKEN": "인증 토큰을 발급받지 못했습니다. 잠시 후 다시 시도해주세요.",
    "AUTH_IDENTITY": "계정 확인에 실패했습니다. 잠시 후 다시 시도해주세요.",
    "AUTH_HOST": "잘못된 주소로 접속했습니다. 공식 주소에서 다시 시도해주세요.",
    "AUTH_COOKIE_BLOCKED": (
        "브라우저 쿠키가 전달되지 않아 로그인을 완료할 수 없습니다. "
        "쿠키 차단 설정을 확인하거나 다른 브라우저에서 시도해주세요."
    ),
    # M5: refresh 가 invalid_grant 로 실패 (Google 계정에서 연결 해제·토큰 폐기)
    "AUTH_REVOKED": "Google 연결이 해제되었습니다. 다시 로그인해 주세요.",
    # M5: 그 밖의 refresh 실패 (기기 세션은 지우지 않음)
    "AUTH_REFRESH": "Google 인증을 갱신하지 못했습니다. 다시 로그인해 주세요.",
    # M6: 구버전 권한 범위 토큰 정리 후 재동의 요청
    "AUTH_RECONSENT": "Google 권한 범위가 바뀌어 한 번 더 로그인이 필요합니다. 다시 로그인해 주세요.",
}


def is_invalid_grant(exc: Exception) -> bool:
    """google-auth RefreshError 가 `invalid_grant` 인지 판별한다.

    google-auth 는 `RefreshError("invalid_grant: <설명>", {"error": "invalid_grant", ...})`
    형태로 던진다. 메시지 원문은 로그에 남기지 않는다.
    """
    for arg in getattr(exc, "args", ()):
        if isinstance(arg, dict) and arg.get("error") == "invalid_grant":
            return True
        if isinstance(arg, str) and arg.startswith("invalid_grant"):
            return True
    return False


def drop_auth_layer() -> None:
    """세션에서 인증 계층(access token · 표시 정보 · 인증 시각)만 제거한다."""
    for key in ("credentials", "user", "auth_at"):
        session.pop(key, None)


def handle_refresh_failure(exc: Exception, device_id: str | None) -> str:
    """refresh 실패 공통 처리 (M5). 로그인 화면 안내 코드를 돌려준다.

    `invalid_grant` 면 그 기기의 refresh token 은 다시 쓸 수 없으므로
    `device_sessions/{device_id}`(와 같은 ID 의 레거시 문서)를 즉시 삭제한다.
    다른 기기 문서와 `users/{user_key}` 는 그대로 둔다(재로그인 시 복원용).
    revoke 는 호출하지 않는다 — 이미 무효인 토큰이고, revoke 는 같은 계정의
    다른 기기까지 끊는다.
    """
    drop_auth_layer()
    if is_invalid_grant(exc):
        delete_device_session(device_id)
        logger.info("refresh failed with invalid_grant; device session removed")
        return "AUTH_REVOKED"
    logger.warning("token refresh failed (%s)", type(exc).__name__)
    return "AUTH_REFRESH"


def canonical_host() -> str:
    """운영에서 허용하는 공식 host. `REDIRECT_URI` 를 단일 기준으로 삼는다."""
    return urlsplit(REDIRECT_URI).netloc


def session_cookie_name() -> str:
    """현재 앱이 사용하는 세션 쿠키 이름(Firebase Hosting 제약으로 `__session`)."""
    return current_app.config.get("SESSION_COOKIE_NAME") or "session"


def _log_cookie_diagnostics() -> bool:
    """콜백 요청이 세션 쿠키를 실어 왔는지 기록하고 결과를 반환한다.

    쿠키 **이름만** 남긴다. 값에는 세션 서명과 식별자가 들어 있다.
    이름 목록만으로도 "쿠키가 아예 오지 않음(프록시·브라우저 차단)"과
    "쿠키는 왔는데 state 만 없음"을 구분할 수 있다.
    """
    name = session_cookie_name()
    present = name in request.cookies
    logger.info(
        "callback cookies=%s session_cookie=%s host=%s xf_host=%s xf_proto=%s fh_host=%s",
        sorted(request.cookies.keys()) or "[]",
        "present" if present else "MISSING",
        request.host,
        request.headers.get("X-Forwarded-Host", "-"),
        request.headers.get("X-Forwarded-Proto", "-"),
        request.headers.get("X-FH-Requested-Host", "-"),
    )
    return present


def _build_flow():
    client_config = {
        "web": {
            "client_id": _client_id(),
            "client_secret": _client_secret(),
            "auth_uri": AUTH_URI,
            "token_uri": TOKEN_URI,
            "redirect_uris": [REDIRECT_URI],
        }
    }
    return Flow.from_client_config(client_config, scopes=SCOPES, redirect_uri=REDIRECT_URI)


def _auth_failed(code: str):
    """추적 가능한 코드와 함께 로그인 화면으로 되돌린다."""
    return redirect(url_for("auth.login", e=code))


@auth_bp.route("/login")
def login():
    code = request.args.get("e", "")
    message = AUTH_ERROR_MESSAGES.get(code)
    notice_key = request.args.get("n", "")
    notice = account_deletion.NOTICE_MESSAGES.get(notice_key)
    return render_template(
        "login.html",
        error=message,
        error_code=code if message else "",
        notice=notice,
        notice_is_partial=notice_key == "DELETE_PARTIAL",
        google_connections_url=(
            account_deletion.GOOGLE_CONNECTIONS_URL
            if notice_key == "DELETE_REVOKE_UNKNOWN" else ""
        ),
        external_test_url=app_playtest_url_from_env(),
    )


@auth_bp.route("/auth/google")
def google_login():
    # 콜백은 REDIRECT_URI 의 host 로만 돌아온다. 다른 host 에서 시작하면
    # state 를 담은 세션 쿠키가 콜백 요청에 실리지 않아 로그인 루프가 된다.
    expected_host = canonical_host()
    if expected_host and request.host != expected_host:
        logger.warning("OAuth start blocked: request host does not match REDIRECT_URI host")
        return _auth_failed("AUTH_HOST")

    flow = _build_flow()
    # include_granted_scopes 는 반드시 "false" 로 둔다. "true" 면 기존 사용자가
    # 재동의할 때 이전에 승인한 drive.metadata.readonly 가 새 토큰에 다시
    # 포함되어 제한 범위 제거가 완료되지 않는다 (task-2026-08-004 §6.5).
    authorization_url, state = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="false",
        prompt="consent",
    )
    session["oauth_state"] = state
    if hasattr(flow, "code_verifier") and flow.code_verifier:
        session["code_verifier"] = flow.code_verifier
    elif hasattr(flow.oauth2session, "_code_verifier"):
        session["code_verifier"] = flow.oauth2session._code_verifier
    return redirect(authorization_url)


@auth_bp.route("/auth/callback")
def auth_callback():
    # ── 0. 쿠키 도달 여부 진단 (P0-5-4) ───────────────────────────────
    # Firebase Hosting 은 `__session` 외의 쿠키를 백엔드로 전달하지 않는다.
    # 쿠키가 아예 없으면 애플리케이션이 아니라 전달 경로의 문제다.
    cookie_present = _log_cookie_diagnostics()

    # ── 1. 공급자 오류 정규화 ──────────────────────────────────────────
    provider_error = request.args.get("error")
    if provider_error:
        # error_description 은 그대로 노출하지 않고 서버 로그에만 남긴다.
        logger.warning(
            "OAuth provider error: %s", "access_denied"
            if provider_error == "access_denied" else "other"
        )
        return _auth_failed(
            "AUTH_DENIED" if provider_error == "access_denied" else "AUTH_PROVIDER"
        )

    # ── 2. state 검증 (누락과 불일치를 구분) ──────────────────────────
    expected_state = session.pop("oauth_state", None)
    if not expected_state:
        if not cookie_present:
            # 세션 쿠키 자체가 도달하지 않았다. 프록시(Firebase Hosting)의
            # 쿠키 정책이나 브라우저 차단이 원인이며 코드로 복구할 수 없다.
            logger.warning("OAuth callback rejected: session cookie not delivered")
            return _auth_failed("AUTH_COOKIE_BLOCKED")
        logger.warning("OAuth callback rejected: oauth_state missing in session")
        return _auth_failed("AUTH_STATE_MISSING")
    if not secrets.compare_digest(request.args.get("state", ""), expected_state):
        logger.warning("OAuth callback rejected: oauth_state mismatch")
        return _auth_failed("AUTH_STATE_MISMATCH")

    # ── 3. 토큰 교환 ──────────────────────────────────────────────────
    flow = _build_flow()
    code_verifier = session.pop("code_verifier", None)
    if code_verifier:
        flow.code_verifier = code_verifier
    try:
        flow.fetch_token(authorization_response=request.url)
    except Exception as e:
        # 예외 문자열에는 code · client_secret 이 포함될 수 있어 타입만 남긴다.
        logger.warning("OAuth token exchange failed (%s)", type(e).__name__)
        return _auth_failed("AUTH_TOKEN")

    credentials = flow.credentials

    # ── 4. ID Token 검증 → HMAC 사용자 키 (P0-2) ──────────────────────
    try:
        user_key, claims = user_key_from_id_token(
            getattr(credentials, "id_token", None), _client_id()
        )
    except UserIdentityError as e:
        # UserIdentityError 메시지에는 sub · 이메일 · 토큰이 포함되지 않는다.
        logger.warning("User identity resolution failed: %s", e)
        return _auth_failed("AUTH_IDENTITY")

    # 기기 식별자는 쿠키가 아니라 세션 안에 있으므로, 세션을 비우기 전에
    # 꺼내 두었다가 다시 넣는다(같은 브라우저는 같은 기기로 유지).
    device_id = session.get("device_id") or new_device_id()

    # 계정 전환 시 이전 계정의 시트·설정이 남지 않도록 세션을 비우고 시작한다.
    session.clear()
    # 명시적 로그인이다. 이 요청만 서버 세션 문서를 새로 만들 수 있고,
    # 세션 ID 도 새로 발급된다 (O1, 세션 고정 방지).
    mark_new_login()
    # permanent 를 지정하지 않으면 브라우저 종료 시 사라지는 세션 쿠키가 되어
    # PERMANENT_SESSION_LIFETIME 이 적용되지 않는다.
    session.permanent = True
    # 세션에는 access token 과 만료 시각만 저장한다.
    # client_secret / refresh_token 은 Flask 세션 쿠키가 암호화되지 않으므로
    # 절대 담지 않는다. (security.md "Sanitization")
    session["credentials"] = session_payload(credentials)
    session["device_id"] = device_id
    session["user_key"] = user_key
    session["user_key_version"] = USER_KEY_VERSION
    # 이번 로그인이 어떤 OAuth 범위 구성으로 이뤄졌는지 기록 (task-2026-08-004)
    session["oauth_scope_version"] = OAUTH_SCOPE_VERSION
    # access token 계층의 신선도 기준 시각(조치안 개정 2판 2.2)
    session["auth_at"] = auth_timestamp()
    # 표시용 이름 · 프로필 이미지는 검증된 ID Token 클레임에서 가져오며
    # Flask 세션 수명 안에서만 사용한다(Firestore 에 저장하지 않는다).
    session["user"] = {
        "name": claims.get("name", ""),
        "picture": claims.get("picture", ""),
        "email": claims.get("email", ""),
    }

    # ── 5. 사용자 시트 설정 복원 (+ 레거시 1회 마이그레이션, P0-4) ────
    config = get_user_config(user_key)
    if config is None:
        # 신규 user_key 문서가 없을 때만, 현재 로그인 이메일과 정확히
        # 일치하는 레거시 문서를 한 번 조회해 시트 설정을 인수인계한다.
        config = migrate_legacy_user(user_key, claims.get("email", ""))
    apply_sheet_to_session(config)

    # ── 6. 기기 세션 저장 ─────────────────────────────────────────────
    existing = get_device_session(device_id)
    if existing and existing.get("user_key") and existing["user_key"] != user_key:
        # 같은 브라우저에서 계정이 바뀐 경우. 이전 계정의 refresh token 이
        # 남아 자동 복원되지 않도록 먼저 제거한다(조치안 7.3).
        logger.info("device session replaced due to account switch")
        delete_device_session(device_id)

    # 이 기기의 레거시 문서(구버전 범위 refresh token 보유 가능)는 새 토큰이
    # 발급된 지금 로컬에서만 지운다. 새 토큰 발급 **뒤**의 revoke 는 프로젝트
    # 전체 grant 를 철회해 방금 받은 토큰까지 무효화하므로 하지 않는다 (M6).
    delete_legacy_document(device_id)

    if credentials.refresh_token:
        # 새 refresh token 은 현재 SCOPES(v2: drive.file)로 발급된 것이므로
        # scope_version 을 함께 저장해 이후 자동 복원을 허용한다.
        if not save_device_session(device_id, user_key, credentials.refresh_token,
                                   OAUTH_SCOPE_VERSION):
            # 저장 실패로 로그인 자체를 막지는 않는다(조치안 9. 롤백 원칙).
            flash("자동 로그인 정보를 저장하지 못했습니다. 다음 접속 시 다시 로그인이 필요할 수 있습니다.", "error")
    else:
        # refresh token 이 없으면 자동 복원이 불가능하다. 이전 계정 문서가
        # 남아 잘못 복원되는 것을 막기 위해 기기 문서를 비워둔다.
        logger.warning("no refresh_token in token response; device session not stored")
        delete_device_session(device_id)

    # ── 7. 목적지 기록 (P0-1) ─────────────────────────────────────────
    has_sheet = bool(session.get("sheet_id"))
    logger.info("oauth callback success → %s", "/" if has_sheet else "/connect")
    dest = url_for("main.index") if has_sheet else url_for("sheet.connect")
    return redirect(dest)


@auth_bp.route("/logout", methods=["POST"])
def logout():
    """현재 기기만 로그아웃한다. 다른 기기 세션은 유지된다."""
    delete_device_session(session.get("device_id"))
    session.clear()
    resp = make_response(redirect(url_for("auth.login")))
    # 전환 기간 동안 남아 있을 수 있는 예전 쿠키를 함께 정리한다.
    resp.delete_cookie(LEGACY_DEVICE_COOKIE)
    return resp


@auth_bp.route("/logout-all", methods=["POST"])
def logout_all():
    """전체 로그아웃 — 같은 계정의 모든 기기 세션을 무효화한다.

    - `device_sessions`(refresh token) 삭제 → 재발급 차단
    - `server_sessions` 삭제 → 서버 측 세션이 즉시 무효화된다. 다른 기기
      쿠키에는 session_id 만 남아 있고, 다음 요청에서 문서를 찾지 못해
      재인증이 요구된다 (task-2026-08-003).
    - Firestore 미구성 폴백(쿠키 직저장) 환경에서만 기존처럼 access token
      만료까지의 지연이 남는다 (조치안 개정 2판 2.4).
    """
    user_key = session.get("user_key")
    if user_key:
        device_count = delete_all_device_sessions(user_key)
        server_count = server_session.delete_all_sessions_for_user(user_key)
        logger.info(
            "full logout: %d device session(s), %d server session(s) removed",
            device_count, server_count,
        )
    session.clear()
    resp = make_response(redirect(url_for("auth.login")))
    resp.delete_cookie(LEGACY_DEVICE_COOKIE)
    return resp


@auth_bp.route("/account/delete", methods=["POST"])
def delete_account():
    """서비스 연결 해제 및 내 데이터 삭제 (M3 · M4).

    - Google 에 접근 권한 철회(revoke)를 먼저 요청한다. 일시 오류(RETRY)면
      아무것도 지우지 않고 설정 화면으로 돌아가 다시 시도하게 한다.
    - 서버 저장 데이터(레거시 세션 · 기기 세션 · 서버 세션 · 사용자 설정)를
      지우고 재조회로 0건을 확인한다. 같은 계정의 다른 기기도 로그아웃된다.
    - 이용자 Google Sheet 의 작품 기록은 건드리지 않는다.
    - 레거시 이메일 문서는 이번 로그인에서 검증된 이메일과 정확히 일치할
      때만 지운다(자동 복원 세션에는 이메일이 없어 SKIPPED).
    """
    if not _is_authenticated():
        return redirect(url_for("auth.login"))
    user_key = session.get("user_key")
    creds_data = session.get("credentials") or {}
    verified_email = (session.get("user") or {}).get("email", "")
    result = account_deletion.delete_account(
        user_key,
        device_id=session.get("device_id", ""),
        access_token=creds_data.get("token"),
        verified_email=verified_email,
    )
    if result["aborted"]:
        flash(account_deletion.ABORTED_MESSAGE, "error")
        return redirect(request.referrer or url_for("settings.settings"))

    session.clear()
    resp = make_response(
        redirect(url_for("auth.login", n=account_deletion.notice_code(result)))
    )
    resp.delete_cookie(LEGACY_DEVICE_COOKIE)
    return resp


def get_credentials():
    """세션의 access token 으로 Credentials 를 재구성하고 만료 시 갱신한다.

    refresh_token 은 세션이 아니라 Firestore 에 있으므로, 갱신이 실제로
    필요한 시점에만 device_id 로 조회한다(요청마다 조회하지 않는다).

    refresh 가 실패하면 `GoogleConnectionLost` 를 던진다(M5). 전역 핸들러가
    로그인 화면(JSON 요청은 401)으로 보낸다.
    """
    creds_data = session.get("credentials")
    if not creds_data:
        return None

    creds = credentials_from_session(creds_data)
    if creds.token and not creds.expired:
        return creds

    device_id = session.get("device_id")
    refresh_token = get_refresh_token(device_id)
    if not refresh_token:
        # Firestore 미구성(로컬 개발) 등으로 갱신이 불가능한 경우.
        # 만료된 토큰 그대로 반환하면 API 호출이 실패하고 전역 에러 핸들러가
        # 로그인 화면으로 유도한다.
        return creds

    creds = credentials_from_session(creds_data, refresh_token)
    try:
        creds.refresh(google.auth.transport.requests.Request())
    except RefreshError as e:
        # M5: 전역 핸들러가 main.index 로 되돌리면 같은 예외가 반복되어
        # 리디렉션 루프가 된다. 인증 계층을 비우고 로그인 화면으로 보낸다.
        raise GoogleConnectionLost(handle_refresh_failure(e, device_id)) from None
    session["credentials"] = session_payload(creds)
    # 저장된 refresh token 으로 재발급했으므로 단기 계층도 신선해진다.
    session["auth_at"] = auth_timestamp()
    if creds.refresh_token and creds.refresh_token != refresh_token:
        update_refresh_token(device_id, creds.refresh_token)
    return creds


def _is_authenticated() -> bool:
    """user_key 가 없는 세션은 이전 스키마의 잔여 세션이므로 재로그인시킨다."""
    return bool(session.get("credentials")) and bool(session.get("user_key"))


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not _is_authenticated():
            return redirect(url_for("auth.login"))
        return f(*args, **kwargs)
    return decorated


def sheet_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not _is_authenticated():
            return redirect(url_for("auth.login"))
        if not session.get("sheet_id"):
            return redirect(url_for("sheet.connect"))
        return f(*args, **kwargs)
    return decorated
