"""방침·약관 문구 정합 (리뷰 2026-11-28 §7.1 문구 A · §7.2 문구 B, M1 · M2)."""
import app as app_module


def _client():
    app_module.app.config["TESTING"] = True
    return app_module.app.test_client()


def test_privacy_has_limited_use_statement_and_corrected_email_sentence():
    body = _client().get("/privacy").get_data(as_text=True)
    assert "Limited Use 요구사항" in body
    assert "workspace-api-user-data-developer-policy" in body
    assert "AI·머신러닝 모델 학습에 사용하지 않으며" in body
    # M2: 사실과 다른 문장 제거, 서버 세션 보관 사실 명시
    # (변경 요약에는 "이전 문구"로 인용되므로 본문 문장 전체로 확인한다)
    assert "계정을 표시하기 위해 사용하며, 서버 저장소에 원문으로 저장하지 않습니다" not in body
    assert "서버 세션에 보관하며" in body
    # 문구 B: 삭제 기능과 TTL 대상 명시
    assert "서비스 연결 해제 및 내 데이터 삭제" in body
    assert "최대 30분" in body and "최대 24시간" in body
    assert "Google 시트의 작품 기록은 삭제되지 않습니다" in body


def test_terms_article_10_points_to_self_service_delete():
    body = _client().get("/terms").get_data(as_text=True)
    assert "서비스 연결 해제 및 내 데이터 삭제" in body
    assert "설정 화면에서 직접 하거나" in body


# ── 2026-11-28 시행 확정 (변경 요약 · 시행일 검사 · 1시간 버전 보존) ─────────

import pytest  # noqa: E402

from services import policy_history, site_info  # noqa: E402


def test_privacy_has_change_summary_with_effective_date(monkeypatch):
    monkeypatch.setenv("POLICY_EFFECTIVE_DATE", "2026-11-28")
    body = _client().get("/privacy").get_data(as_text=True)
    assert "변경 요약 (2026-11-28 시행)" in body
    for fact in ("Limited Use", "서버 저장소에 원문으로 저장하지 않습니다\"였습니다",
                 "서비스 연결 해제 및 내 데이터 삭제", "이전 버전 목록"):
        assert fact in body
    # 요약이 본문보다 앞에 온다
    assert body.index("변경 요약") < body.index("1. 개인정보처리자")


def test_terms_has_one_line_pointer(monkeypatch):
    monkeypatch.setenv("POLICY_EFFECTIVE_DATE", "2026-11-28")
    body = _client().get("/terms").get_data(as_text=True)
    assert "2026-11-28 시행 개정: 제10조" in body
    assert "/privacy#changes" in body
    assert body.index("시행 개정") < body.index("제1조 목적")


def test_privacy_discloses_one_hour_version_retention():
    body = _client().get("/privacy").get_data(as_text=True)
    assert "최대 1시간 동안 내부적으로 남을 수 있으며" in body


def test_content_date_is_after_every_archived_snapshot():
    latest = policy_history.latest_archived_date()
    assert latest == "2026-08-20"
    assert site_info.POLICY_CONTENT_DATE == "2026-11-28"
    assert site_info.POLICY_CONTENT_DATE > latest


@pytest.mark.parametrize("value, ok", [
    ("2026-11-28", True),
    ("2026-12-01", True),
    ("2026-08-20", False),   # 예전 시행일 — 새 본문을 옛 날짜로 게시하는 사고
    ("2026-11-27", False),
    ("", False),
    (None, False),
    ("2026/11/28", False),
    ("[시행일 미설정]", False),
])
def test_effective_date_problem(value, ok):
    assert (site_info.effective_date_problem(value) is None) is ok


def test_env_example_and_deploy_script_carry_new_date():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    assert "POLICY_EFFECTIVE_DATE=2026-11-28" in (root / ".env.example").read_text(encoding="utf-8")
    deploy = (root / "scripts" / "deploy.sh").read_text(encoding="utf-8")
    # 배포 명령에서 준 값이 .env 보다 우선하고, 시행일 검사를 통과해야 배포된다
    assert '_POLICY_EFFECTIVE_DATE_OVERRIDE="${POLICY_EFFECTIVE_DATE:-}"' in deploy
    assert deploy.index("_POLICY_EFFECTIVE_DATE_OVERRIDE=") < deploy.index('source "$PROJECT_ROOT/.env"')
    assert "effective_date_problem" in deploy
    assert "POLICY_EFFECTIVE_DATE=${POLICY_EFFECTIVE_DATE}" in deploy
