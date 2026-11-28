"""공개 문서(개인정보처리방침·이용약관)에 들어가는 운영 주체 정보 (P0-4).

운영자명·연락처는 개인정보에 해당하므로 저장소에 하드코딩하지 않고 환경 변수로
주입한다 (`.claude/rules/security.md` "No Hardcoding"). 값이 비어 있으면 화면에
플레이스홀더와 "설정 필요" 안내가 노출되므로, 배포 전에 누락을 알아챌 수 있다.

필요한 환경 변수는 `.env.example` 과 `SETUP.md` 에 정리되어 있다.
"""

from __future__ import annotations

import os

# (환경 변수, 화면 표시용 이름, 미설정 시 표시할 플레이스홀더)
_FIELDS = (
    ("operator", "SERVICE_OPERATOR", "운영 주체", "[운영 주체 미설정]"),
    ("contact_email", "PRIVACY_CONTACT_EMAIL", "개인정보 문의 이메일", "[문의 이메일 미설정]"),
    ("service_url", "SERVICE_URL", "서비스 주소", "[서비스 주소 미설정]"),
    ("effective_date", "POLICY_EFFECTIVE_DATE", "시행일", "[시행일 미설정]"),
)

# 현재 템플릿(templates/privacy.html · terms.html) 본문이 작성된 개정의 시행일.
# 본문을 바꿀 때마다 이 값과 화면 상단 "변경 요약"을 함께 갱신한다.
# 배포 시 `POLICY_EFFECTIVE_DATE` 는 이 값 이상이어야 한다(scripts/deploy.sh 검사).
# 예전 본문의 시행일로 새 본문을 게시하는 사고를 막는다(2026-08-23 Picker 전환 때
# 시행일이 바뀌지 않은 전례가 있다).
POLICY_CONTENT_DATE = "2026-11-28"

# 이 값들이 비어 있으면 Google OAuth 앱 검증 제출 요건(P0-2)을 충족하지 못한다.
REQUIRED_KEYS = ("operator", "contact_email", "service_url", "effective_date")


def effective_date_problem(effective_date: str | None) -> str | None:
    """배포할 시행일이 현재 본문과 맞지 않으면 사람이 읽을 이유를 돌려준다.

    - 비어 있음
    - `YYYY-MM-DD` 형식이 아님
    - 현재 본문의 개정일(`POLICY_CONTENT_DATE`)보다 이름
    - 보관된 이전 버전 스냅샷의 날짜와 같거나 이름 (그 날짜는 이미 지난 본문)
    """
    import re

    from services import policy_history

    value = (effective_date or "").strip()
    if not value:
        return "POLICY_EFFECTIVE_DATE 가 비어 있습니다."
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return f"POLICY_EFFECTIVE_DATE 형식이 YYYY-MM-DD 가 아닙니다: {value}"
    if value < POLICY_CONTENT_DATE:
        return (f"POLICY_EFFECTIVE_DATE({value}) 가 현재 방침·약관 본문의 개정일"
                f"({POLICY_CONTENT_DATE})보다 이릅니다.")
    latest = policy_history.latest_archived_date()
    if latest and value <= latest:
        return (f"POLICY_EFFECTIVE_DATE({value}) 가 보관된 이전 버전 날짜({latest})보다 "
                "늦지 않습니다.")
    return None


def policy_context() -> dict:
    """방침·약관 템플릿에 넘길 컨텍스트를 만든다.

    반환 형태::

        {
            "operator": "표시할 값",
            ...,
            "missing": [{"key": ..., "env": "SERVICE_OPERATOR", "label": "운영 주체"}],
            "is_complete": bool,
        }
    """
    values: dict = {}
    missing: list[dict] = []

    for key, env_name, label, placeholder in _FIELDS:
        raw = (os.environ.get(env_name) or "").strip()
        values[key] = raw or placeholder
        if not raw:
            missing.append({"key": key, "env": env_name, "label": label})

    values["missing"] = missing
    values["is_complete"] = not missing
    return values
