"""서비스 연결 해제 및 내 데이터 삭제 (M3 · M4 · M6, 2026-11-28).

사용자에게는 버튼 하나와 쉬운 메시지를 보여주되, 내부에서는 단계별 상태를
따로 유지한다. "revoke 응답 200", "로컬 삭제 완료", "Google grant 철회 확인"을
같은 것으로 취급하지 않는다.

    DONE     처리됨 (revoke: Google 이 200 으로 응답 / 로컬: 재조회 0건 확인)
    UNKNOWN  알 수 없음 (revoke 400 = 토큰을 쓸 수 없다는 뜻일 뿐 철회 증명이
             아니다. 보낼 토큰이 없을 때도 UNKNOWN)
    RETRY    다시 시도 필요 (네트워크 오류 · 5xx · 429, 또는 로컬 삭제 뒤에도
             문서가 남음)
    SKIPPED  수행하지 않음 (예: 검증된 이메일이 없어 레거시 이메일 문서를 맞춰
             볼 수 없음, 새 범위 토큰이 있어 구버전 토큰 revoke 를 하지 않음)

revoke 주의 (Google 원문)
    revoke 는 토큰 하나가 아니라 **프로젝트에 대한 사용자의 전체 grant** 를
    철회한다. 같은 계정의 다른 기기 토큰도 함께 무효가 된다. 그래서
    - 기기별 로그아웃(`/logout`)에는 revoke 를 붙이지 않는다.
    - 구버전 범위 토큰(M6)은 새 범위 토큰이 발급되기 **전**에만 revoke 한다.

이 모듈은 사용자 소유 Google Sheet 를 건드리지 않는다. `csv_import_staging`
(30분)과 `tmdb_jobs`(24시간)는 user_key 로 찾을 수 없으므로 TTL 에 맡긴다.
"""
from __future__ import annotations

import logging
import time

import requests

from services import firestore_session as fs
from services import server_session

logger = logging.getLogger(__name__)

REVOKE_URL = "https://oauth2.googleapis.com/revoke"
REVOKE_TIMEOUT_SECONDS = 10
REVOKE_ATTEMPTS = 2          # 토큰당 시도 횟수(RETRY 일 때만 재시도)
REVOKE_BACKOFF_SECONDS = 0.5

DONE = "done"
UNKNOWN = "unknown"
RETRY = "retry"
SKIPPED = "skipped"

LOCAL_STEPS = ("legacy_sessions", "device_sessions", "server_sessions", "users")

# 테스트에서 교체한다. 실제 Google 엔드포인트를 테스트가 부르지 않도록
# 호출 지점을 한 곳으로 모은다.
_http_post = requests.post
_sleep = time.sleep


# ── revoke ─────────────────────────────────────────────────────────────────

def revoke_token(token: str | None) -> str:
    """토큰 하나를 Google 에 revoke 요청하고 상태를 돌려준다 (1회 시도).

    200 → DONE, 400(invalid_token 등) → UNKNOWN, 5xx·429 → RETRY,
    네트워크 오류 → RETRY, 그 밖의 4xx → UNKNOWN, 토큰 없음 → UNKNOWN.
    토큰 값과 응답 본문은 로그에 남기지 않는다.
    """
    if not token:
        return UNKNOWN
    try:
        resp = _http_post(
            REVOKE_URL,
            data={"token": token},
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=REVOKE_TIMEOUT_SECONDS,
        )
    except requests.RequestException as e:
        logger.warning("token revoke request failed (%s)", type(e).__name__)
        return RETRY
    status = getattr(resp, "status_code", 0)
    if status == 200:
        return DONE
    if status == 429 or status >= 500:
        logger.warning("token revoke temporarily failed (HTTP %s)", status)
        return RETRY
    # 400 invalid_token: 이미 철회·만료된 토큰. 사용 불가지만 철회 증명은 아니다.
    logger.info("token revoke not confirmed (HTTP %s)", status)
    return UNKNOWN


def revoke_with_retry(token: str | None) -> str:
    """RETRY 인 동안 짧게 재시도한다."""
    state = UNKNOWN
    for attempt in range(REVOKE_ATTEMPTS):
        state = revoke_token(token)
        if state != RETRY:
            return state
        if attempt + 1 < REVOKE_ATTEMPTS:
            _sleep(REVOKE_BACKOFF_SECONDS)
    return state


def revoke_any(tokens) -> str:
    """토큰을 순서대로 revoke 하다가 하나라도 200 이면 DONE.

    한 번 성공하면 프로젝트 grant 전체가 철회되므로 나머지는 보내지 않는다.
    성공이 없고 하나라도 RETRY 이면 RETRY, 아니면 UNKNOWN(토큰 없음 포함).
    """
    seen: set[str] = set()
    any_retry = False
    for token in tokens:
        if not token or token in seen:
            continue
        seen.add(token)
        state = revoke_with_retry(token)
        if state == DONE:
            return DONE
        if state == RETRY:
            any_retry = True
    return RETRY if any_retry else UNKNOWN


# ── M6: 구버전 범위 토큰 정리 ────────────────────────────────────────────────

def retire_outdated_device_token(device_id: str, ctx: dict) -> str:
    """구버전 범위(scope_version < 현재)로 발급된 기기 토큰을 정리한다.

    순서: revoke(조건부) → 로컬 삭제. 자동 복원 단계, 즉 **재동의 전**에만
    호출한다. 로그인 콜백(새 토큰 발급 뒤)에서는 절대 호출하지 않는다.

    revoke 조건: 같은 계정에 현재 범위로 발급된 다른 기기 토큰이 **없음이
    확인된** 경우. 이미 있거나(새 토큰 발급 후) 확인할 수 없으면(user_key
    없는 레거시 문서, 조회 실패) revoke 하면 새 토큰까지 무효가 될 수 있으므로
    SKIPPED 로 두고 로컬 삭제만 한다.

    revoke 가 RETRY 면 로컬 문서를 남겨 다음 접속에서 다시 시도한다.
    반환: revoke 상태 (DONE / UNKNOWN / RETRY / SKIPPED)
    """
    user_key = ctx.get("user_key") or ""
    newer = (
        fs.has_current_scope_device(user_key, exclude_device_id=device_id)
        if user_key else None
    )
    if newer is False:
        state = revoke_with_retry(ctx.get("refresh_token"))
    else:
        state = SKIPPED
    if state == RETRY:
        logger.info("outdated-scope token revoke deferred; local document kept for retry")
        return state
    # 기기 문서와 같은 ID 의 레거시 문서를 함께 지운다.
    fs.delete_device_session(device_id)
    logger.info("outdated-scope token retired (revoke=%s)", state)
    return state


# ── M3 · M4: 계정 데이터 삭제 ───────────────────────────────────────────────

def _collect_tokens(docs: dict, device_id: str, access_token: str | None) -> list[str]:
    """revoke 에 쓸 토큰 목록. 현재 기기의 refresh token 을 먼저 시도한다."""
    current, others = [], []
    for _ref, data in docs["device"] + docs["legacy_key"] + docs["legacy_email"]:
        token = data.get("refresh_token")
        if not token:
            continue
        (current if _ref.id == device_id else others).append(token)
    tokens = current + others
    if access_token:
        tokens.append(access_token)  # refresh token 이 하나도 없을 때의 대안
    return tokens


def _delete_pass(user_key: str, docs: dict) -> None:
    # 순서 (O1): 레거시 → 기기 세션 → 서버 세션 → 사용자 문서.
    # 레거시·기기 문서가 자동 복원과 새 문서 생성의 근거이므로 먼저 지워,
    # 처리 중인 요청이 서버 세션·사용자 문서를 다시 만들지 못하게 한다.
    fs.delete_refs(docs["legacy_key"] + docs["legacy_email"])
    fs.delete_refs(docs["device"])
    server_session.delete_all_sessions_for_user(user_key)
    if docs["user"]:
        fs.delete_user(user_key)


def _remaining(user_key: str, verified_email: str) -> dict | None:
    docs = fs.account_documents(user_key, verified_email)
    servers = server_session.count_sessions_for_user(user_key)
    if docs is None or servers is None:
        return None
    return {
        "docs": docs,
        "legacy_sessions": len(docs["legacy_key"]) + len(docs["legacy_email"]),
        "device_sessions": len(docs["device"]),
        "server_sessions": servers,
        "users": 1 if docs["user"] else 0,
    }


def delete_account(user_key: str, *, device_id: str = "",
                   access_token: str | None = None,
                   verified_email: str = "") -> dict:
    """계정의 서버 저장 데이터를 삭제하고 Google 에 접근 권한 철회를 요청한다.

    반환 예::

        {"aborted": False, "revoke": "done",
         "legacy_sessions": "done", "device_sessions": "done",
         "server_sessions": "done", "users": "done",
         "legacy_email": "done" | "skipped"}

    - 대상 조회 실패, 또는 revoke 가 RETRY 이면 **아무것도 지우지 않고**
      `aborted=True` 로 돌려준다(다시 시도하면 처음부터 같은 순서로 진행).
    - 로컬 단계는 삭제 뒤 **재조회로 0건을 확인**해야 DONE 이다. 처리 중인
      요청이 그 사이 문서를 다시 쓴 경우를 대비해 한 번 더 지우고 재조회한다.
    """
    result = {"aborted": False, "revoke": UNKNOWN,
              "legacy_email": DONE if verified_email else SKIPPED}
    for step in LOCAL_STEPS:
        result[step] = RETRY

    docs = fs.account_documents(user_key, verified_email)
    if docs is None or not server_session.is_configured():
        result["aborted"] = True
        result["revoke"] = RETRY
        logger.warning("account deletion aborted: storage lookup failed")
        return result

    result["revoke"] = revoke_any(_collect_tokens(docs, device_id, access_token))
    if result["revoke"] == RETRY:
        result["aborted"] = True
        logger.warning("account deletion aborted before local cleanup: revoke must be retried")
        return result

    remaining = None
    for _pass in range(2):
        _delete_pass(user_key, docs)
        remaining = _remaining(user_key, verified_email)
        if remaining is None:
            break
        if not any(remaining[step] for step in LOCAL_STEPS):
            break
        docs = remaining["docs"]  # 다시 생긴 문서를 한 번 더 지운다

    for step in LOCAL_STEPS:
        result[step] = DONE if (remaining is not None and remaining[step] == 0) else RETRY
    if verified_email and result["legacy_sessions"] != DONE:
        result["legacy_email"] = RETRY

    logger.info(
        "account deletion finished: revoke=%s legacy=%s device=%s server=%s users=%s legacy_email=%s",
        result["revoke"], result["legacy_sessions"], result["device_sessions"],
        result["server_sessions"], result["users"], result["legacy_email"],
    )
    return result


def local_cleanup_done(result: dict) -> bool:
    return all(result.get(step) == DONE for step in LOCAL_STEPS)


# ── 사용자 안내 문구 (리뷰 §5.4) ────────────────────────────────────────────

GOOGLE_CONNECTIONS_URL = "https://myaccount.google.com/connections"

NOTICE_MESSAGES = {
    "DELETE_DONE": "삭제와 연결 해제가 완료되었습니다.",
    "DELETE_REVOKE_UNKNOWN": (
        "서버 데이터는 삭제되었습니다. Google 계정의 연결 상태를 확인하지 못했으니 "
        "Google 계정 > 보안 > 타사 연결에서 확인해 주세요."
    ),
    "DELETE_PARTIAL": (
        "일부 처리가 지연되고 있습니다. 다시 로그인한 뒤 설정의 "
        "\"서비스 연결 해제 및 내 데이터 삭제\"를 한 번 더 눌러 주세요."
    ),
}

# 아무것도 지우지 않은 상태로 설정 화면에 남을 때의 문구
ABORTED_MESSAGE = (
    "일부 처리가 지연되고 있습니다. 아직 아무것도 삭제되지 않았으니 "
    "잠시 뒤 다시 시도해 주세요."
)


def notice_code(result: dict) -> str:
    if not local_cleanup_done(result):
        return "DELETE_PARTIAL"
    if result.get("revoke") == DONE:
        return "DELETE_DONE"
    return "DELETE_REVOKE_UNKNOWN"
