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
    assert "서버 저장소에 원문으로 저장하지 않습니다" not in body
    assert "서버 세션에 보관하며" in body
    # 문구 B: 삭제 기능과 TTL 대상 명시
    assert "서비스 연결 해제 및 내 데이터 삭제" in body
    assert "최대 30분" in body and "최대 24시간" in body
    assert "Google 시트의 작품 기록은 삭제되지 않습니다" in body


def test_terms_article_10_points_to_self_service_delete():
    body = _client().get("/terms").get_data(as_text=True)
    assert "서비스 연결 해제 및 내 데이터 삭제" in body
    assert "설정 화면에서 직접 하거나" in body
