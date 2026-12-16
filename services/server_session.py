"""서버 측 세션 저장소 — Firestore `server_sessions` 컬렉션 (task-2026-08-003).

브라우저 쿠키에는 예측 불가능한 `session_id` 만 두고, 민감한 세션 값
(access token · user_key · 표시용 사용자 정보 · 시트 캐시)은 이 모듈이
Firestore 에 보관한다.

구조 (task-003 §2)

    server_sessions/{sha256(session_id)}
        device_id                       # 운영 진단용 (쿠키의 값이 원본)
        user_key
        credentials                     # {token, expiry} — access token 만
        user                            # {name, email, picture} 표시용 · 단기
        sheet_id, sheet_title, worksheet_name
        auth_at
        created_at, updated_at, expires_at, schema_version

설계 원칙
    - 문서 키는 `session_id` 원본이 아니라 **sha256 해시**다. Firestore
      열람 권한이 있어도 문서 키만으로는 유효한 쿠키를 만들 수 없다.
    - `save_session` 은 **전체 치환**(merge 아님)이다. 인증 신선도 만료로
      `session.pop("credentials")` 가 일어나면 다음 저장에서 문서에서도
      해당 키가 사라져야 한다.
    - Firestore 미구성(로컬 개발) 시 모든 함수는 조용히 실패값을 반환하고,
      `services.hybrid_session` 이 쿠키 직저장 폴백으로 동작한다.

존재 전제 쓰기 (O1, 2026-11-28)
    전체 로그아웃·계정 삭제와 동시에 처리 중이던 요청이 끝나면서
    `ref.set()` 으로 이미 지운 문서를 다시 만드는 문제(R1)가 있었다.
    이제 기존 세션 저장은 `update()`(Firestore 의 "문서가 있어야 함"
    전제 조건)로만 하고, 문서가 사라졌으면 `GONE` 을 돌려준다. 새 문서
    생성(`create=True`)은 로그인 콜백 또는 살아 있는 기기 세션이 확인된
    경우에만 `HybridSessionInterface` 가 요청한다. 삭제 표시(툼스톤)
    문서는 두지 않는다.
"""
import hashlib
import logging
import secrets
from datetime import datetime, timedelta, timezone

from services import firestore_session as _fs

logger = logging.getLogger(__name__)

SESSIONS_COLLECTION = "server_sessions"
SCHEMA_VERSION = 1

# 쿠키 수명(DEVICE_SESSION_DAYS = 90일)과 반드시 일치시킨다.
# password-manager 는 30일이라 값이 다르다 — 이 프로젝트 기준을 따른다.
SESSION_TTL_DAYS = 90

SESSION_ID_BYTES = 32

# 서버 측에만 보관하는 세션 키 (task-003 §3.2). 존재 전제 쓰기에서 세션에서
# 빠진 키를 문서에서도 지우기 위해 이 모듈이 기준 목록을 가진다.
SERVER_SIDE_KEYS = frozenset({
    "credentials", "user_key", "user",
    "sheet_id", "sheet_title", "worksheet_name",
    "auth_at",
})

# write_session() 결과
SAVED = "saved"      # 저장됨
GONE = "gone"        # 문서가 이미 삭제됨 → 다시 만들지 않음(로그아웃 상태로 처리)
FAILED = "failed"    # 저장소 오류

try:
    from google.api_core.exceptions import NotFound as _NotFound
except Exception:  # pragma: no cover
    class _NotFound(Exception):
        pass

try:
    from google.cloud.firestore import DELETE_FIELD as _DELETE_FIELD
except Exception:  # pragma: no cover
    _DELETE_FIELD = None

# firestore_session 과 같은 클라이언트(database="refresh-token")를 재사용한다.
# 두 번째 Client 생성을 피하고, 자격증명 유무 판단도 한 곳으로 모은다.
_db = _fs.get_db()


def is_configured() -> bool:
    """Firestore 저장소를 사용할 수 있는지."""
    return _db is not None


def new_session_id() -> str:
    """예측 불가능한 세션 식별자를 발급한다 (256bit)."""
    return secrets.token_urlsafe(SESSION_ID_BYTES)


def _hash(session_id: str) -> str:
    """문서 키용 해시. 원본 session_id 는 어디에도 저장하지 않는다."""
    return hashlib.sha256(session_id.encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _expires_at() -> datetime:
    return _now() + timedelta(days=SESSION_TTL_DAYS)


def get_session(session_id: str) -> dict | None:
    """세션 값을 조회한다. 만료된 문서는 삭제하고 None 을 반환한다."""
    if _db is None or not session_id:
        return None
    try:
        ref = _db.collection(SESSIONS_COLLECTION).document(_hash(session_id))
        doc = ref.get()
        if not doc.exists:
            return None
        data = doc.to_dict() or {}
        expires_at = data.get("expires_at")
        if expires_at is not None and expires_at < _now():
            ref.delete()
            return None
        return data
    except Exception as e:
        logger.warning("Server session lookup failed (%s)", type(e).__name__)
        return None


def save_session(session_id: str, payload: dict) -> bool:
    """세션 문서를 만들거나 **전체 치환**한다(merge 아님).

    존재 여부와 상관없이 쓰므로 로그인 콜백처럼 생성이 정당한 경로에서만
    쓴다. 요청 종료 시 저장은 `write_session(create=False)` 를 쓴다.
    """
    return write_session(session_id, payload, create=True) == SAVED


def write_session(session_id: str, payload: dict, *, create: bool = False) -> str:
    """세션 값을 저장하고 `SAVED` / `GONE` / `FAILED` 중 하나를 돌려준다.

    create=True  : 문서를 만들거나 전체 치환한다.
    create=False : 문서가 **있을 때만** 갱신한다(Firestore `update()` 의
                   존재 전제 조건이라 확인과 쓰기 사이 경합이 없다). 세션에서
                   빠진 서버 측 키는 삭제 필드로 지워 전체 치환과 같은 결과를
                   낸다. 문서가 없으면 다시 만들지 않고 `GONE` 을 돌려준다.
    """
    if _db is None or not session_id:
        return FAILED
    doc = dict(payload)
    doc["updated_at"] = _now()
    doc["expires_at"] = _expires_at()
    doc["schema_version"] = SCHEMA_VERSION
    try:
        ref = _db.collection(SESSIONS_COLLECTION).document(_hash(session_id))
        if create:
            existing = ref.get()
            created_at = (existing.to_dict() or {}).get("created_at") if existing.exists else None
            doc["created_at"] = created_at or _now()
            ref.set(doc)  # merge=False — 전체 치환
            return SAVED
        if _DELETE_FIELD is not None:
            for key in SERVER_SIDE_KEYS - set(payload):
                doc[key] = _DELETE_FIELD
        ref.update(doc)
        return SAVED
    except _NotFound:
        logger.info("server session document gone; stale write skipped")
        return GONE
    except Exception as e:
        logger.warning("Server session save failed (%s)", type(e).__name__)
        return FAILED


def count_sessions_for_user(user_key: str) -> int | None:
    """같은 user_key 의 세션 문서 수. 조회 실패 시 None (계정 삭제 재확인용)."""
    if _db is None or not user_key:
        return None
    try:
        return sum(
            1 for _ in _db.collection(SESSIONS_COLLECTION)
            .where("user_key", "==", user_key).stream()
        )
    except Exception as e:
        logger.warning("Server session count failed (%s)", type(e).__name__)
        return None


def delete_session(session_id: str) -> None:
    """개별 로그아웃 — 이 세션 문서만 삭제한다."""
    if _db is None or not session_id:
        return
    try:
        _db.collection(SESSIONS_COLLECTION).document(_hash(session_id)).delete()
    except Exception as e:
        logger.warning("Server session delete failed (%s)", type(e).__name__)


def delete_all_sessions_for_user(user_key: str) -> int:
    """전체 로그아웃 — 같은 user_key 의 모든 세션 문서를 삭제한다."""
    if _db is None or not user_key:
        return 0
    deleted = 0
    try:
        docs = (
            _db.collection(SESSIONS_COLLECTION)
            .where("user_key", "==", user_key)
            .stream()
        )
        for doc in docs:
            doc.reference.delete()
            deleted += 1
    except Exception as e:
        logger.warning("Server session bulk delete failed (%s)", type(e).__name__)
    return deleted
