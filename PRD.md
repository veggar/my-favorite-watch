# My Favorite Watch — 구글 시트 기반 영상 작품 기록 관리 앱 기능 정의서

> 마지막 업데이트: 2026-11-28

---

## 1. 목적

사용자가 Google 계정으로 로그인한 후, 본인의 Google Sheet를 연결하여
영화, 다큐멘터리, 애니메이션, 드라마 등 영상 작품의 관람 기록을 모바일 웹앱에서
조회, 정렬, 등록, 수정, 삭제할 수 있도록 한다.

제목 등록 시 TMDb API를 통해 해당 작품의 공식 링크·공식 평점·원제를 자동으로 연결하며,
링크는 카드 내 🔗 아이콘으로 표시하여 빠른 작품 정보 접근을 가능하게 한다.

---

## 2. 범위

### 2.1 포함 범위

- Google 로그인
- Google Sheet 연결 (신규 생성 / 기존 URL 연결)
- 타 Google Sheet에서 데이터 가져오기
- CSV / Excel 파일 가져오기 (인코딩 자동 감지, 중복 건너뜀)
- 목록 조회
- 검색 (제목 / 전체 필드)
- 카테고리 · 관람 여부 필터
- 정렬 (8가지 기준)
- 등록 (TMDb 자동 연결 포함)
- 수정 (수정 모달, TMDb 수동 업데이트 버튼)
- 삭제 (삭제 워크시트 이관)
- 삭제된 항목 조회 및 복구
- 설정 관리 (문서명 · 워크시트명 변경, 기본 정렬 저장)
- Firestore 기반 서버 세션 및 refresh_token 자동 세션 복원
- 개인정보처리방침·이용약관 콘텐츠 초안 관리
- Cloud Run 배포 구성

### 2.2 제외 범위

- 다중 사용자 협업 기능
- 별도 관리자 페이지
- 외부 공유 기능
- 소셜 기능 (팔로우, 댓글 등)
- IMDb / 나무위키 연동 (현재 TMDb 전용)

---

## 3. 데이터 모델

### 3.1 기본 컬럼 (Google Sheet 헤더 순서)

| 컬럼 | 설명 |
|------|------|
| id | 고유 식별자 (UUID v4, 등록 시 자동 생성) |
| title | 작품 제목 |
| titleLink | TMDb 작품 페이지 URL (자동 수집 또는 수동 입력) |
| originalTitle | 원제 (TMDb `original_title` / `original_name`, 자동 수집) |
| genre | 장르 자유 입력 (예: 액션, SF) |
| category | 작품 구분 (영화 / 드라마 / 다큐 / 애니 / 기타) |
| watched | 관람 여부 (true / false 문자열) |
| rating | 개인 평점 (0.0 ~ 5.0, 0.5 단위) |
| officialRating | 공식 평점 (TMDb `vote_average`, 소수점 1자리) |
| watchedAt | 관람 날짜 (ISO 형식, watched=true일 때만 유효) |
| registeredAt | 등록 일시 (ISO, 자동 입력) |
| updatedAt | 수정 일시 (ISO, 자동 갱신) |
| review | 간단 후기 (자유 텍스트) |
| synopsis | 간략한 내용 요약 (자유 텍스트) |

### 3.2 삭제 워크시트 추가 컬럼

- 워크시트명: `삭제`
- 위 14개 컬럼 + `deletedAt` (삭제 일시 ISO)

### 3.3 category 허용값

- 영화 / 드라마 / 다큐 / 애니 / 기타

---

## 4. 인증 및 권한

### 4.1 로그인 방식

- Google OAuth 2.0 (PKCE 지원)
- 필요 스코프: `openid`, `userinfo.email`, `userinfo.profile`, `spreadsheets`, `drive.file`
- `drive.file`은 사용자가 Google Picker에서 직접 선택하거나 앱이 생성한
  파일에만 접근하는 파일 단위(비민감) 범위다. Drive 전체 메타데이터를 읽는
  `drive.metadata.readonly`는 요청하지 않는다 (task-2026-08-004).
- OAuth 동의 범위 구성에는 `scope_version`(현재 2)을 두고 기기 세션 문서에
  함께 저장한다. 구버전 범위로 발급된 refresh token은 자동 복원 단계(재동의
  **전**)에서 Google에 revoke를 요청한 뒤 로컬에서 삭제하고, 사용자를 새 범위
  재동의로 보낸다(2026-11-28 M6). 같은 계정에 새 범위 토큰이 이미 있거나
  확인할 수 없으면(user_key 없는 레거시 문서) revoke는 하지 않고 로컬 삭제만
  한다 — revoke는 프로젝트 grant 전체를 철회해 새 토큰까지 끊기 때문이다.
  revoke가 일시 실패하면 문서를 남겨 다음 접속에서 다시 시도한다. 로그인
  콜백(새 토큰 발급 뒤)에서는 revoke하지 않는다.
- 재동의 요청 시 `include_granted_scopes=false`로 두어 이전에 승인한
  제한 범위가 새 토큰에 다시 포함되지 않게 한다.

### 4.1.1 사용자 식별자

- 사용자 식별에 **이메일을 사용하지 않는다.** 이메일은 변경될 수 있고 후보
  공간이 좁아 사전 대입으로 추정하기 쉽다.
- 로그인 시 ID Token의 서명·`iss`·`aud`·`exp`를 검증한 뒤 Google OIDC `sub`를
  얻고, 서버 비밀키 기반 HMAC을 적용한 값을 내부 사용자 키로 쓴다.

  ```text
  user_key = "v1_" + BASE64URL(HMAC-SHA-256(USER_KEY_HMAC_SECRET, sub))
  ```

- 키 없는 SHA-256, 고정 공개 Salt, 레코드별 임의 Salt는 사용하지 않는다.
  (레코드별 Salt는 멀티 디바이스의 결정적 조회를 깨뜨린다)
- `USER_KEY_HMAC_SECRET`은 최소 32바이트이며 `FLASK_SECRET_KEY`와 공유하지
  않는다. 운영에서는 Secret Manager로만 주입한다.
- 키 회전에 대비해 `user_key_version`을 함께 저장한다.
- HMAC 적용은 유출 시 직접 식별 위험을 줄이는 안전조치이며, 개인정보 처리
  의무를 면제하지 않는다.

### 4.1.2 저장 개인정보 범위

- Firestore에 이메일·이름·프로필 이미지 URL 원문을 저장하지 않는다.
- 표시용 이름·프로필은 검증된 ID Token 클레임에서 읽어 Flask 세션 수명
  안에서만 사용한다. 세션 자동 복원 시에는 표시 정보가 비어 있을 수 있으며
  화면은 이 상태를 정상으로 처리한다.
- 애플리케이션 로그에 이메일, `sub`, `user_key`, access/refresh token,
  OAuth code·state를 기록하지 않는다.

### 4.2 세션 관리

#### 전달 제약 (Firebase Hosting)

커스텀 도메인(`mfw.worldapex.studio`)은 Firebase Hosting을 경유해 Cloud Run으로
전달된다. Firebase Hosting은 백엔드로 요청을 넘길 때 **`__session`이라는 이름의
쿠키 하나만 통과시키고 나머지 쿠키는 모두 제거**한다. 따라서

- 세션 쿠키 이름은 `__session`이어야 한다.
- 쿠키를 두 개 이상 쓸 수 없다. `device_id`는 별도 쿠키가 아니라 세션 내부 필드다.
- 새로운 쿠키를 추가하는 설계는 이 환경에서 동작하지 않는다.

#### 수명 2계층

쿠키가 하나이므로 수명 분리를 코드로 강제한다.

| 계층 | 값 | 담당 | 강제 방식 |
|----|----|----|----|
| 기기 계층 | 90일 | 쿠키의 `_sid`·`device_id`, Firestore의 기기·서버 세션 | `__session` 쿠키와 Firestore 문서의 `expires_at`을 요청마다 슬라이딩 갱신 |
| 인증 계층 | 12시간 (`AUTH_FRESHNESS_HOURS`, 기본값은 기존 `SESSION_LIFETIME_HOURS` 재사용) | 서버 세션의 access token·표시 정보 | `auth_at`을 요청마다 검사해 초과 시 `credentials`·`user` 제거 |

- 인증 계층이 만료되면 같은 요청에서 `device_id` → Firestore `refresh_token`으로
  access token을 재발급하고 `auth_at`을 갱신한다. 사용자에게 재로그인은 발생하지 않는다.
- `auth_at`이 없는 세션(이전 스키마)도 만료로 취급해 재구성한다.
- 미래 시각이나 형식이 깨진 `auth_at`은 신뢰하지 않는다.

#### 저장 위치

- Flask 라우트는 동일한 `session` API를 사용하지만, 운영 환경에서는
  `HybridSessionInterface`가 저장 위치를 분리한다.
  - 서명된 `__session` 쿠키: 예측 불가능한 세션 식별자 `_sid`, `device_id`,
    OAuth state·PKCE verifier, CSRF 값과 일시적 UI·가져오기 상태
  - Firestore `server_sessions`: access token, `user_key`, 표시용 사용자 정보,
    시트 연결 캐시, `auth_at`
- Firestore `refresh-token` 데이터베이스는 다음 컬렉션을 사용한다.

  | 컬렉션 | 문서 ID | 내용 |
  |----|----|----|
  | `users` | `user_key` | 시트 연결 설정(사용자당 1개) |
  | `device_sessions` | `device_id` | `user_key`, `refresh_token`, `expires_at`(90일) |
  | `server_sessions` | `sha256(session_id)` | access token·사용자 키·표시 정보·시트 캐시·`auth_at`, `expires_at`(90일) |
  | `tmdb_jobs` | `item_id` | TMDb 보강 상태, `expires_at` |

- 같은 계정은 모든 기기에서 같은 `user_key`를 쓰므로 시트 설정이 공유되고,
  refresh token은 기기별로 분리된다.
- 자동 복원 조회 순서: `device_sessions/{device_id}` → `users/{user_key}`
- 기기 로그아웃(`/logout`)은 해당 기기의 `device_sessions`와 현재
  `server_sessions` 문서를 삭제한다. 전체 로그아웃(`/logout-all`)은 같은
  `user_key`의 모든 기기·서버 세션 문서를 삭제해 다음 요청부터 즉시
  재인증을 요구한다. 두 로그아웃 모두 Google revoke는 하지 않는다.
- **서비스 연결 해제 및 내 데이터 삭제**(`POST /account/delete`, 2026-11-28
  M3·M4): 설정 화면(및 시트 미연결 상태의 `/connect`)의 버튼 하나와 확인
  모달로 실행한다. 처리 순서는 `services/account_deletion.py`를 따른다.
  1. 대상 조회: 같은 `user_key`의 `device_sessions`·레거시 `sessions`, 검증된
     로그인 이메일과 정확히 일치하는 레거시 이메일 문서, `users/{user_key}`
  2. `POST https://oauth2.googleapis.com/revoke` (현재 기기 refresh token 우선,
     하나라도 200이면 중단). 200 → `done`, 400 → `unknown`(사용 불가일 뿐 철회
     증명 아님), 네트워크·5xx·429 → `retry`, 토큰 없음 → `unknown`.
     `retry`이면 **아무것도 지우지 않고** 설정 화면에서 다시 시도하게 한다.
  3. 로컬 삭제(레거시 → 기기 세션 → 서버 세션 → 사용자 문서) 후 컬렉션별
     재조회로 0건을 확인해야 `done`. 남으면 한 번 더 지우고, 그래도 남으면
     `retry`로 보고한다.
  4. `csv_import_staging`(30분)·`tmdb_jobs`(24시간)는 user_key로 찾을 수 없어
     TTL에 맡긴다. 이용자 Google Sheet는 건드리지 않는다.
  5. 결과 문구: 전부 완료 "삭제와 연결 해제가 완료되었습니다." / revoke
     `unknown` "서버 데이터는 삭제되었습니다. Google 계정의 연결 상태를 확인하지
     못했으니 …" / 로컬 `retry` "일부 처리가 지연되고 있습니다 …"
- **refresh 실패(M5)**: `invalid_grant`이면 그 기기의 `device_sessions`(와 같은
  ID의 레거시 문서)를 즉시 삭제하고 세션의 인증 계층을 비운 뒤
  `/login?e=AUTH_REVOKED`("Google 연결이 해제되었습니다. 다시 로그인해 주세요")로
  보낸다. JSON 요청은 401. 그 밖의 refresh 실패는 기기 문서를 지우지 않고
  `AUTH_REFRESH`로 보낸다. 목록 화면 오류를 목록 화면으로 되돌리던 리디렉션
  루프는 오류 화면(`templates/error.html`)으로 바꿨다.
- **재생성 방지(O1)**: 요청 처리 중의 쓰기는 "문서가 있을 때만 갱신"이다
  (`server_sessions` 저장, `touch_device_session`, `update_refresh_token`,
  `clear_user_sheet`는 Firestore `update()` 전제 조건). 새 문서는 로그인
  콜백(세션 ID 재발급)과, 같은 계정의 `device_sessions` 문서가 살아 있는
  경우(자동 복원·시트 연결)에만 만든다. 툼스톤 문서는 두지 않는다.
- 같은 브라우저에서 계정을 전환하면 `user_key`가 달라지므로 이전 계정의
  시트가 노출되지 않는다. 기기 문서의 `user_key`가 바뀌면 이전 계정의
  refresh token을 먼저 제거한다.
- 레거시 `sessions` 컬렉션은 전환 기간 동안 읽기 경로만 유지하며, 접근
  시점에 신규 구조로 이전하고 원문 개인정보를 제거한다. 이전은 현재 로그인
  이메일이 기존 문서의 이메일과 정확히 일치할 때만 수행한다.
- `__session` 쿠키는 HttpOnly / SameSite=Lax / 운영 환경 Secure 옵션으로 90일 유지
- 인증 계층이 비어 있어도 세션의 `device_id`와 Firestore 저장값으로 Google 인증 세션 자동 복원
- 재로그인 시 Firestore에 저장된 시트 연결 정보를 세션으로 복원한다
- 세션에 시트 정보가 없는 상태에서 Firestore 문서를 갱신할 때 기존 시트 연결 정보를 빈 값으로 덮어쓰지 않는다
- 토큰 만료 시 자동 갱신

#### 세션 수명 기준

- Flask 기본값 31일을 그대로 두지 않는다. 값을 명시하지 않으면 의도하지 않은 수명이 적용된다.
- 쿠키 만료 시각은 요청마다 연장된다(`SESSION_REFRESH_EACH_REQUEST`). 따라서 90일은
  **마지막 사용 시점 기준**이며, 계속 사용하는 사용자는 재로그인 없이 유지된다.
- 90일 이상 미사용 시에만 재로그인이 필요하다.
- 운영 쿠키의 인증 핸들은 예측 불가능한 세션 식별자이며, 사용자 표시 정보와
  OAuth 토큰은 서버 측에 둔다. `HttpOnly`·`Secure`·`SameSite=Lax`와 Firestore
  문서 ID 해시로 탈취·열람 위험을 줄인다. CSV·Excel 가져오기 파싱 결과도
  `services/csv_import_staging.py`를 통해 Firestore(또는 로컬 폴백 시 프로세스
  메모리)에 두고, 쿠키에는 `csv_staging_id`만 남긴다(2026-08-20 개선 완료).
- Firestore가 구성된 운영 환경에서 전체 로그아웃은 모든 서버 세션 문서를
  삭제하므로 다른 기기의 남은 쿠키도 다음 요청부터 사용할 수 없다. Firestore
  미구성 로컬 폴백에서는 전체 세션 값이 서명 쿠키에 저장되므로 이 즉시 무효화
  보장이 적용되지 않는다.
- 전제: OAuth 동의 화면이 프로덕션으로 게시되어 있어야 한다. 테스트 모드에서는 Google이 refresh token을 7일 후 만료시키므로 위 90일 기준이 성립하지 않는다.
- 도메인이 바뀌면 이전 도메인의 쿠키는 전달되지 않는다. 기기별 1회 재로그인을
  정상 동작으로 정의하며, 쿠키 복사나 `SESSION_COOKIE_DOMAIN` 공유는 하지 않는다.

#### 인증 실패 처리

- 운영에서 공식 host(`REDIRECT_URI`의 host)가 아닌 주소로 접근하면 canonical
  URL로 308 리디렉션한다. 다른 host에서 로그인을 시작하면 `state`를 담은 세션
  쿠키가 콜백에 실리지 않아 로그인 루프가 발생하기 때문이다.
- 콜백 실패는 화면에 추적 가능한 코드로만 노출하고 원인은 서버 로그에 남긴다.

  | 코드 | 원인 |
  |----|----|
  | `AUTH_HOST` | 공식 host가 아닌 주소에서 로그인 시작 |
  | `AUTH_COOKIE_BLOCKED` | 세션 쿠키가 콜백 요청에 도달하지 않음(프록시 쿠키 정책·브라우저 차단) |
  | `AUTH_STATE_MISSING` | 쿠키는 도달했으나 세션에 `oauth_state` 없음(만료·재방문) |
  | `AUTH_STATE_MISMATCH` | `state` 불일치 |
  | `AUTH_DENIED` | 사용자가 Google 동의를 거부 |
  | `AUTH_PROVIDER` | 그 외 Google 반환 오류 |
  | `AUTH_TOKEN` | 토큰 교환 실패 |
  | `AUTH_IDENTITY` | ID Token 검증 또는 사용자 키 생성 실패 |

- 콜백 성공 시 목적지(`/` 또는 `/connect`)를 로그로 남긴다. OAuth code와
  state 값은 어느 로그에도 기록하지 않는다.
- 콜백에서는 수신 쿠키의 **이름 목록**과 요청 host 관련 헤더를 기록해
  전달 경로 문제와 애플리케이션 문제를 구분한다. 쿠키 **값**은 기록하지 않는다.

### 4.3 시트 접근 권한

- 사용자가 지정한 Google Sheet에 대해 읽기/쓰기 가능해야 함

### 4.4 설정 완료 조건

- Google 로그인 완료 → Google Sheet 지정 완료 후 목록 화면 진입

---

## 5. 화면 구성

| 화면 | URL 경로 |
|------|---------|
| 로그인 | `/login` |
| 시트 연결/생성 | `/connect` |
| 타 시트 가져오기 | `/import-sheet` |
| CSV 가져오기 | `/upload-csv` |
| 목록 (메인 / 삭제된 항목 탭) | `/` |
| 설정 | `/settings` |
| 개인정보처리방침 | `/privacy` (라우트·템플릿 구현 완료, 실제 공개는 운영 정보 확정·법률 검토 후) |
| 이용약관 | `/terms` (라우트·템플릿 구현 완료, 실제 공개는 운영 정보 확정·법률 검토 후) |

등록 및 수정은 목록 화면 내 슬라이드 업 모달로 처리한다.

### 5.1 법률 문서 공개 요건

- 개인정보처리방침 콘텐츠 초안: `docs/legal/privacy-policy-draft.md`
- 이용약관 콘텐츠 초안: `docs/legal/terms-of-service-draft.md`
- `/privacy`, `/terms` 라우트(`routes/site.py`)와 템플릿
  (`templates/privacy.html`, `templates/terms.html`)은 구현되어 있으며
  로그인 없이 열 수 있다. 로그인 화면 하단과 설정 화면에서 링크를 제공한다.
- 운영 주체명·문의 이메일·서비스 주소·시행일은 코드에 하드코딩하지 않고
  `SERVICE_OPERATOR` / `PRIVACY_CONTACT_EMAIL` / `SERVICE_URL` /
  `POLICY_EFFECTIVE_DATE` 환경 변수로 주입한다(`services/site_info.py`).
  미설정 시 화면에 "[운영 주체 미설정]" 등 자리표시자와 경고 배너가 노출되고,
  설정 화면과 `scripts/deploy.sh` 배포 전 출력에도 경고가 표시된다.
- 현재 본문의 개정일은 `services/site_info.py`의 `POLICY_CONTENT_DATE`
  (2026-11-28)이다. `scripts/deploy.sh`는 `POLICY_EFFECTIVE_DATE`가 이 값보다
  이르거나 `legal_history/` 스냅샷 날짜 이하이면 배포를 멈춘다. 배포 명령에서
  `POLICY_EFFECTIVE_DATE=... bash scripts/deploy.sh`로 지정한 값이 `.env`보다
  우선한다. `/privacy` 상단에는 개정 "변경 요약", `/terms` 상단에는 한 줄 안내를
  둔다(본문을 바꿀 때 함께 갱신).
- 위 4개 환경 변수를 채우는 것과 별개로, 두 초안 문서의 "배포 전 필수 확인"
  체크리스트(운영 주체 소재지, 준거법 공식 확정, 수탁자 정확한 법인명, 국외
  이전 국가, 법률 전문가 최종 검토 등)가 남아 있는 동안에는 실제 서비스로
  공개하지 않는다.
- 개인정보처리방침·이용약관 변경 시 시행일과 이전 버전을 함께 제공한다.
  `services/policy_history.py`가 `legal_history/{privacy,terms}/{시행일}.html`에
  스냅샷을 보관하고, `/privacy/history`·`/terms/history`에서 열람할 수 있다.
  콘텐츠를 바꾸기 **전에** `python3 scripts/archive_policy_snapshot.py
  {privacy|terms|both}`로 현재 라이브 화면을 얼려 저장한 뒤 수정한다(수동
  절차 — 자동화되어 있지 않으므로 잊으면 이전 버전이 유실된다).
- 코드·템플릿은 완료됐지만 콘텐츠 확정이 남아 있으므로 P0-4는 **부분 완료**로
  관리한다.

---

## 6. 목록 화면 기능

### 6.1 기본 구조

- 상단 고정 헤더: 앱명(My Favorite Watch), 앱 버전, 로그인 계정명, 설정 버튼
- 툴바: 검색창 + 범위 셀렉트 / 카테고리 칩 / 관람 여부 칩 / 정렬 셀렉트 / `+ 등록` 버튼
- 결과 요약 (필터 적용 시 "N개 (전체 M개)")
- 작품 카드 목록
- 탭: 작품 목록 / 삭제된 항목

### 6.2 작품 카드 규칙

각 작품은 독립된 카드로 표시된다.

**카드 1행 (주요 정보)**
- 제목 텍스트
- titleLink가 있으면 🔗 아이콘 (클릭 시 TMDb 페이지 새 탭 열기)
- TMDb 검색 진행 중인 경우 상태 아이콘 (⏳ 대기 / 🔍 검색 중 / ✕ 정보 없음)
- category 배지 (파란 배지)
- genre 배지 (회색 배지, 있을 때만 표시)
- 나의 평점(⭐) / 공식 평점(🎬) — 있을 때만 표시

**카드 2행 (부수 정보)**
- 관람일, 등록일 (작은 흐린 텍스트)

**관람 여부 UI**
- 카드 우측: "✓ 관람 완료" / "♥ 보고 싶어요" 토글 버튼
- 관람 완료: 연한 청록 배경 + 청록 좌측 테두리
- 보고 싶어요: 연한 노랑 배경 + 주황 좌측 테두리
- 전환 즉시 Google Sheet에 AJAX로 반영 (페이지 새로고침 없음)

### 6.3 카드 펼침/접기

- 카드 클릭 시 후기 / 내용 요약 영역 토글
- 펼침 상태에서 수정 버튼 / 삭제 버튼 노출

### 6.4 검색 포커스

- 검색어 입력 후 자동 검색(400ms 디바운스) 실행 후 검색창 포커스 유지
- 카테고리·관람 여부 필터 칩 선택 후에도 검색창 자동 포커스 복귀

### 6.5 가져오기 알림 배너

- CSV / 시트 가져오기 완료 후 목록 상단에 성공 메시지 배너 표시
- 브라우저가 요청 단위 TMDb 청크 보강을 진행하는 동안 진행률
  `N% (M/total)` 실시간 업데이트

---

## 7. 검색 기능

### 7.1 검색 대상

- 기본: `title`
- 전체 검색 모드: `title`, `genre`, `review`, `synopsis`

### 7.2 검색 방식

- 부분 일치, 대소문자 구분 없음
- 검색어 입력 400ms 후 자동 실행 (엔터 불필요)
- ✕ 버튼으로 검색어 즉시 초기화

### 7.3 필터

- category 필터: 전체 / 영화 / 드라마 / 다큐 / 애니 / 기타 (칩 UI)
- 관람 여부 필터: 전체 / 관람 완료 / 보고 싶어요 (칩 UI)

---

## 8. 정렬 기능

| 키 | 표시명 |
|----|--------|
| `registered_desc` | 최근 등록일순 (기본값) |
| `registered_asc` | 오래된 등록일순 |
| `updated_desc` | 최근 수정일순 |
| `title_asc` | 제목 오름차순 |
| `title_desc` | 제목 내림차순 |
| `watched_desc` | 관람일 최신순 |
| `rating_desc` | 평점 높은순 |
| `rating_asc` | 평점 낮은순 |

설정 화면에서 기본 정렬 저장 가능.

---

## 9. TMDb 자동 연결 기능

### 9.1 TMDb API 사용

- `/3/search/movie`, `/3/search/tv` 엔드포인트 사용
- API 키 미설정 시 전체 기능 자동 스킵 (오류 없이 동작)

### 9.2 수집 항목

| 필드 | TMDb 원본 |
|------|-----------|
| titleLink | `https://www.themoviedb.org/{movie|tv}/{id}` |
| officialRating | `vote_average` (소수점 1자리) |
| originalTitle | `original_title` (영화) / `original_name` (TV) |

### 9.3 검색 우선순위

- 드라마 카테고리: TV 검색 우선 → 없으면 영화 검색
- 그 외: 영화 검색 우선 → 없으면 TV 검색

### 9.4 동작 시점

| 시점 | 방식 |
|------|------|
| 신규 등록 (수동) | 저장 시 동기 검색 |
| CSV / 시트 가져오기 | 목록 화면에서 브라우저가 `/item/tmdb-enrich-chunk`를 반복 호출해 요청 단위 동기 보강 |
| 수정 모달 "↺ TMDb로 업데이트" 버튼 | AJAX 즉시 검색 후 폼 갱신 |
| 제목 변경 후 저장 | 링크 재검색 여부 확인 팝업 |

### 9.5 청크 검색 진행 표시

- 목록 카드에 ⏳→🔍 아이콘 실시간 표시 (2초 폴링)
- 검색 완료 시 아이콘 제거, 🔗 아이콘 자동 노출
- TMDb에서 찾지 못한 경우 ✕ 아이콘 표시
- 보강 대상은 기본 15건씩 요청 수명 안에서 처리한다. 데몬 스레드를 사용하지
  않으며 진행 상태는 Firestore `tmdb_jobs`에 저장해 워커·인스턴스 간 공유한다.
- Firestore 미구성 로컬 환경에서는 프로세스 메모리로 폴백한다.

### 9.6 Rate Limit

- 배치 처리 시 항목 간 0.1초 대기 (TMDb 40req/10s 제한 준수)

### 9.7 수동 링크 입력

- 사용자가 직접 URL 입력 가능, 자동 검색보다 우선 적용

---

## 10. 등록 기능

### 10.1 진입 방식

- 목록 화면 툴바 `+ 등록` 버튼 → 슬라이드 업 모달

### 10.2 입력 항목

| 항목 | 필수 | 비고 |
|------|------|------|
| title | 필수 | |
| category | 필수 | 영화/드라마/다큐/애니/기타 |
| genre | 선택 | 자유 입력 |
| watched | 필수 | 기본값 false |
| watchedAt | 조건부 | watched=true일 때 입력 가능 |
| rating | 선택 | 0~5, 0.5 단위 슬라이더 |
| officialRating | 선택 | 자동 수집, 수동 수정 가능 |
| originalTitle | 선택 | 자동 수집, 수동 수정 가능 |
| titleLink | 선택 | 자동 검색, 수동 입력 가능 |
| review | 선택 | |
| synopsis | 선택 | |

### 10.3 저장 시 자동 처리

- id (UUID v4) 자동 생성
- registeredAt / updatedAt 자동 입력
- titleLink 미입력 시 TMDb 자동 검색 (동기)

---

## 11. 수정 기능

### 11.1 진입 방식

- 카드 펼침 → 수정 버튼 클릭 → 슬라이드 업 모달

### 11.2 수정 가능 항목

- title, category, genre, watched, watchedAt, rating, officialRating, originalTitle, titleLink, review, synopsis

### 11.3 수정 시 자동 처리

- updatedAt 자동 갱신
- title 변경 감지 시 "링크 재검색 여부" 확인 팝업

### 11.4 "↺ TMDb로 업데이트" 버튼

- 수정 모달에만 표시
- 클릭 시 현재 제목으로 TMDb 즉시 검색
- titleLink, officialRating, originalTitle 폼 필드에 즉시 반영
- 시트에도 즉시 저장

---

## 12. 삭제 기능

### 12.1 삭제 단위

- 작품 단위 삭제 (카드 펼침 → 삭제 버튼 → 확인 팝업)

### 12.2 삭제 처리 방식

- 원본 워크시트에서 행 제거
- `삭제` 워크시트에 복사본 + `deletedAt` 필드 추가 이관

### 12.3 삭제된 항목 복구

- 목록 화면의 `삭제된 항목` 탭에서 삭제 워크시트 데이터를 조회
- 복구 버튼 클릭 시 `삭제` 워크시트의 행을 원본 워크시트로 다시 추가
- 복구된 항목은 `updatedAt`을 복구 시점으로 갱신
- 복구 완료 후 `삭제` 워크시트의 해당 행 제거

---

## 13. 데이터 가져오기

### 13.1 시트 연결/생성 (`/connect`)

연결 화면은 아래 단계로 진행한다.

#### 13.1.1 저장된 연결 정보 우선 사용

- 이전에 연결한 시트 정보가 있으면 연결 화면을 거치지 않고 목록 화면으로 진입한다
- 로그인한 계정의 검증된 `sub`로 만든 `user_key`를 기준으로
  `users/{user_key}` 문서를 직접 조회한다. 이메일 기반 조회는 신규 경로에서
  사용하지 않는다.
- 레거시 `sessions` 문서의 시트 설정은 신규 사용자 문서가 아직 없고 현재
  로그인 이메일과 정확히 일치할 때만 한 번 이전한다.
- 세션이 만료되어 재로그인한 경우에도 시트를 다시 설정하도록 요구하지 않는다

#### 13.1.2 Google Picker 로 시트 선택 (기본 권장 경로)

- 저장된 연결 정보가 없으면 자동 Drive 검색 없이 세 가지 연결 방식을
  명시적으로 제공한다: **Google Drive에서 선택** / **시트 URL 직접 입력** /
  **새 시트 만들기**
- "Google Drive에서 선택"은 Google Picker 를 사용한다.
  - Picker 는 사용자 버튼 클릭 시에만 열리며, 이때 브라우저가 GIS Token
    Model 로 `drive.file` 단일 범위의 단기 access token 을 발급받는다
  - 이 토큰은 JavaScript 메모리에서 Picker 생성에만 사용하고 DOM ·
    localStorage · sessionStorage · 쿠키 · URL · 서버 로그에 저장하지 않으며,
    완료 · 취소 · 오류 후 참조를 제거한다
  - 서버 세션의 복합 범위 access/refresh token 은 브라우저에 노출하지 않는다
  - Google 스프레드시트 MIME 유형만 표시하고 한 번에 한 파일만 선택할 수 있다
  - 취소하면 연결 상태를 변경하지 않는다
  - 선택된 문서의 `id`만 서버(`POST /connect/use-picked`)에 전달하고, 서버가
    Sheets API 로 접근 권한 · 문서 존재를 재검증한 뒤 **서버가 조회한 실제
    제목**으로 저장한다 (클라이언트가 보낸 제목은 신뢰하지 않는다)
- Picker 설정(`GOOGLE_PICKER_API_KEY` · `GOOGLE_CLOUD_PROJECT_NUMBER`)이
  없거나 JavaScript 를 사용할 수 없는 환경에서는 "Drive에서 선택" 탭을
  노출하지 않고 URL 직접 연결과 새 시트 생성만 제공한다

#### 13.1.3 URL 직접 연결 · 새 시트 생성

- **기존 시트 연결**: Google Sheet URL 입력 → 접근 권한 확인 → `My Favorite Watch` 워크시트 자동 생성(없는 경우) → 세션에 저장
- **새 시트 생성**: 문서명 + 워크시트명 입력 → Google Drive에 새 문서 생성 → 워크시트 + 헤더 자동 초기화
- 두 경로는 Picker 도입 전과 동일하게 유지된다 (Picker 실패 시의 대체 경로)

#### 13.1.4 결과 처리

- 성공 시: "'{시트명}' 시트에 연결되었습니다." 메시지를 잠시 표시한 뒤 별도 조작 없이 목록 화면으로 자동 이동한다
- 실패 시: 자동 이동하지 않고 실패 원인을 화면에 표시한다. "다시 시도" 및 "이전" 버튼을 제공하여 사용자의 다음 입력을 기다린다
- JavaScript를 사용할 수 없는 환경에서는 기존 폼 POST 방식으로 동작한다 (폴백)

### 13.2 타 Google Sheet에서 가져오기 (`/import-sheet`)

1. 소스 시트 URL 입력 → 워크시트 목록 미리보기
2. 가져올 워크시트 선택 후 가져오기 실행
3. **중복 처리**: 제목(소문자) 기준 기존 항목과 비교, 중복 건너뜀
4. 성공 시 즉시 목록으로 리디렉션
5. 목록 화면에서 요청 단위 청크 방식으로 TMDb 보강

### 13.3 CSV / Excel 파일 가져오기 (`/upload-csv`)

**지원 파일**

- `.csv`
- `.xlsx`
- `.xls`

**지원 컬럼 형식**

| 컬럼 위치 | 필드 |
|-----------|------|
| 0 | 관람여부 (`v` 또는 `✓` = 관람 완료, 빈값 = 보고 싶어요) |
| 1 | 장르 (카테고리 키워드 자동 추론: 애니/드라마/다큐/교육/역사 등) |
| 2 | 제목 |
| 3 | 평점 (`A+`, `A`, `B+`, `B`, `B-`, `C+`, `C`, `C-` → 숫자 변환) |
| 4 | 등록날짜 (`2020.01.03`, `2021.11.x`, `2025. 11. 23` 등 파싱) |
| 5 | 관람날짜 |
| 6 | 간단후기 |

- 인코딩 자동 감지: utf-8 → utf-8-sig → cp949 → euc-kr 순서
- 첫 행 헤더 자동 감지 및 스킵
- 제목 없는 행 자동 스킵

**가져오기 흐름**

1. CSV 또는 Excel 파일 선택 → 미리보기 (최대 50건) + 요약 통계 (전체/관람/보고싶어요/카테고리별)
2. 등록하기 클릭 → **중복 확인** (기존 제목 소문자 비교) → **배치 저장** (단일 API 호출)
3. 즉시 목록으로 리디렉션 (저장 완료)
4. 목록 화면에서 브라우저가 요청 단위 청크 방식으로 TMDb 보강 진행
5. 목록 페이지에서 진행률 실시간 표시

---

## 14. 설정 기능 (`/settings`)

| 기능 | 설명 |
|------|------|
| 계정 정보 표시 | 로그인한 Google 계정 이름/이메일. 세션 자동 복원 상태에서는 저장하지 않으므로 표시되지 않는다 |
| 연결된 시트 정보 | 문서명 / 워크시트명 |
| 문서명 변경 | Google Drive 문서 이름 변경 |
| 워크시트명 변경 | 워크시트(탭) 이름 변경 |
| 기본 정렬 저장 | 현재 정렬 기준을 기본값으로 저장 |
| 시트 연결 해제 | 세션과 `users/{user_key}` 문서의 시트 정보 초기화 (시트 데이터 삭제 없음) |
| 이 기기에서 로그아웃 | 현재 기기 세션만 삭제. 다른 기기의 로그인은 유지된다 |
| 모든 기기에서 로그아웃 | 같은 계정의 모든 기기·서버 세션 삭제 (`/logout-all`) |
| 서비스 연결 해제 및 내 데이터 삭제 | Google revoke 요청 + 서버 저장정보(사용자 설정·기기·서버·레거시 세션) 삭제, 모든 기기 로그아웃. Google Sheet 원본은 유지 (`/account/delete`) |

---

## 15. 유효성 검증

### 15.1 등록/수정 필수값

- title, category, watched

### 15.2 허용 정책

- genre, rating, watchedAt, review, synopsis, titleLink, originalTitle, officialRating은 비필수
- watched=false이면 watchedAt 저장 시 빈 문자열 처리
- rating: 0.0~5.0 범위, 0.5 단위 슬라이더

---

## 16. 상태 관리

### 16.1 쿠키 상태 (`__session`)

| 키 | 내용 |
|----|------|
| `_sid` | 서버 세션 원본을 찾는 256bit 임의 식별자 |
| `device_id` | 브라우저 기기 식별자 |
| `oauth_state`, `code_verifier` | OAuth 요청 검증용 임시 값 |
| `_csrf_token` | CSRF 검증 값 |
| `default_sort`, `import_success`, `tmdb_pending_ids` 등 | UI 설정과 일시적 진행 상태 |
| `csv_staging_id` | CSV·Excel 미리보기와 등록 사이를 잇는 조회용 식별자. 파싱 결과 원문은 `csv_import_staging` Firestore 컬렉션(문서 키는 이 식별자의 sha256 해시, 로컬 폴백 시 프로세스 메모리)에 30분 TTL로 두고 등록 시점에 1회 소비 후 즉시 삭제한다 |

쿠키는 서명되지만 암호화되지 않는다. 따라서 access/refresh token,
`user_key`, 사용자 표시 정보, 시트 연결 캐시, 가져오기 파싱 결과 원문은
운영 쿠키에 저장하지 않는다(2026-08-20 `csv_import_data` → `csv_staging_id`
전환으로 마지막 예외 항목 해소).

### 16.2 Firestore 영구·서버 상태

| 컬렉션 | 저장 항목 | 보존 기준 |
|------|------|------|
| `users/{user_key}` | `sheet_id`, `sheet_title`, `worksheet_name`, 스키마·키 버전, 생성·갱신 시각 | 시트 연결 해제 또는 삭제 요청 시까지 |
| `device_sessions/{device_id}` | `user_key`, `refresh_token`, 스키마·키 버전, 생성·갱신·만료 시각 | 마지막 사용 후 90일, 로그아웃 시 즉시 삭제 |
| `server_sessions/{sha256(session_id)}` | access token·만료 시각, `user_key`, 표시용 사용자 정보, 시트 캐시, `auth_at` | 마지막 사용 후 90일, 로그아웃 시 즉시 삭제 |
| `tmdb_jobs/{item_id}` | `status`, 생성·갱신·만료 시각 | 완료 후 TTL 정리 대상 |

- 레거시 `sessions/{device_id}`는 전환 기간에만 읽고, 이전 시 이메일·이름·
  프로필 URL 원문을 제거한다.
- `expires_at` 필드는 코드에서 기록하지만 실제 자동 삭제에는 Firestore TTL
  정책이 `ACTIVE`여야 한다. 운영 상태는 배포 체크리스트로 별도 검증한다.

### 16.3 TMDb 진행 상태 (`services/tmdb_tracker.py`)

- 상태값: `pending` / `searching` / `done` / `not_found`
- 운영에서는 Firestore `tmdb_jobs`로 워커·인스턴스 간 상태를 공유한다.
- Firestore 미구성 로컬 환경에서만 프로세스 메모리 딕셔너리로 폴백하며,
  이 경우 서버 재시작 시 상태가 초기화된다.

---

## 17. 에러 처리

| 케이스 | 처리 방식 |
|--------|----------|
| 로그인 실패 | 재시도 안내 |
| 시트 접근 권한 없음 (403) | "접근 권한이 없습니다" 메시지 |
| 시트 없음 (404) | "시트를 찾을 수 없습니다" 메시지 |
| 목록 로드 실패 | 오류 배너 + 재시도 버튼 |
| TMDb 검색 실패 | 링크 없이 작품 저장, 사용자 알림 없음 |
| CSV 인코딩 불인식 | "UTF-8 또는 EUC-KR 파일 사용 안내" |
| CSRF 검증 실패 | "잘못된 요청입니다. 페이지를 새로고침 후 다시 시도해주세요." 안내 |
| 수정 충돌 | `updatedAt` 비교 후 최신 내용 확인 안내 |
| Picker 취소 | 연결 상태를 변경하지 않고 선택 화면 유지 |
| Picker 팝업 차단 | 팝업 허용 안내 + URL 직접 연결 유도 |
| Picker 계정 불일치 (선택 계정 ≠ 로그인 계정) | 서버 재검증에서 403 → "시트 접근 권한이 없습니다" + 재선택/URL 연결 안내 |
| Picker 설정 누락·스크립트 로드 실패 | "Drive에서 선택" 비활성, URL 직접 연결·새 시트 생성 탭으로 유도 |
| refresh `invalid_grant` (외부 철회·토큰 폐기) | 기기 세션 삭제 → 로그인 화면 "Google 연결이 해제되었습니다. 다시 로그인해 주세요" (JSON 401) |
| 계정 삭제 중 revoke 일시 실패 | 아무것도 지우지 않고 설정 화면에 "일부 처리가 지연되고 있습니다 …" + 같은 버튼으로 재시도 |

---

## 18. 보안

- Google OAuth 2.0 + PKCE 인증
- OAuth 권한은 파일 단위 선택 모델로 최소화: Drive 전체 메타데이터 검색 없이
  사용자가 Picker에서 직접 선택하거나 앱이 생성한 파일에만 접근하는
  `drive.file`(비민감 범위)만 사용
- 외부 API 키 (TMDb, Google) 는 `.env` 서버 환경 변수 관리
- 클라이언트에 API 키 미노출. 단, Picker 브라우저 API 키
  (`GOOGLE_PICKER_API_KEY`)는 Picker 프로토콜상 브라우저에 노출되는 공개
  식별자이므로 예외이며, HTTP 리퍼러 제한 + Google Picker API 제한을 전제로
  한다 (제한 없는 키 배포 금지)
- 운영 환경에서 `FLASK_SECRET_KEY` 미설정 시 앱 시작 실패
- POST/PUT/PATCH/DELETE 요청 CSRF 토큰 검증
- 세션 쿠키: HttpOnly, SameSite=Lax, 운영 환경 Secure
- 운영 쿠키에는 access/refresh token, 사용자 표시 정보, 시트 캐시, 가져오기
  파싱 결과 원문을 두지 않는다. CSV/Excel 파싱 결과는 `services/csv_import_staging.py`가
  서버 측(Firestore, 로컬 폴백 시 프로세스 메모리)에 30분 TTL로 보관한다
- 예외 원문을 화면에 노출하지 않는다. 사용자에게는 `services/errors.py`의 정제된 안내 문구만 보여주고, 원본 예외와 스택은 서버 로그에만 기록한다
- 개발 환경에서만 `OAUTHLIB_INSECURE_TRANSPORT=1` (HTTP 허용), `OAUTHLIB_RELAX_TOKEN_SCOPE=1`

---

## 19. 기술 구현

### 19.1 프레임워크

- **언어**: Python 3.14+ (로컬), Python 3.14-slim (Docker)
- **웹 프레임워크**: Flask 3.x (SSR, Jinja2 템플릿)
- **세션**: Flask API 호환 하이브리드 세션 + Firestore 서버 세션·refresh_token 저장
- **배포 런타임**: gunicorn + Cloud Run

### 19.2 외부 서비스

| 서비스 | 용도 |
|--------|------|
| Google OAuth 2.0 | 사용자 인증 |
| Google Sheets API v4 | 데이터 읽기/쓰기 |
| Google Drive API | 시트 생성, 문서명 변경 |
| TMDb API v3 | 작품 링크·공식 평점·원제 수집 |
| Firestore | 사용자 설정, 기기별 refresh_token, 서버 세션, TMDb 작업 상태 |

### 19.3 주요 패키지

```
flask==3.1.0
gunicorn==23.0.0
google-auth==2.38.0
google-auth-oauthlib==1.2.1
google-api-python-client==2.166.0
google-cloud-firestore==2.20.2
requests==2.32.3
python-dotenv==1.1.0
Werkzeug==3.1.3
openpyxl==3.1.5
```

### 19.4 파일 구조

```
app.py                      # Flask 앱, 보안 설정, Firestore 세션 자동 복원
routes/
  auth.py                   # Google OAuth, 기기·전체 로그아웃, 데코레이터
  main.py                   # 목록 화면
  item.py                   # 등록/수정/삭제/AJAX 엔드포인트
  sheet.py                  # 시트 연결/가져오기/CSV 업로드
  settings.py               # 설정 화면
  site.py                   # /privacy, /terms, /manifest.webmanifest, /favicon.ico
services/
  google_sheets.py          # Sheets API 래퍼 (CRUD, 배치 저장, 삭제 이관)
  google_credentials.py     # OAuth 자격증명 최소 직렬화·복원
  firestore_session.py      # 사용자 설정·기기 refresh_token 저장소
  hybrid_session.py         # 쿠키와 서버 저장소를 분리하는 SessionInterface
  server_session.py         # Firestore server_sessions 저장소
  session_state.py          # 인증 신선도·기기 식별자 헬퍼
  user_identity.py          # 검증된 Google sub 기반 HMAC 사용자 키
  errors.py                 # 사용자용 오류 메시지 정제
  tmdb.py                   # TMDb 검색, 요청 단위 청크 보강
  tmdb_tracker.py           # Firestore 기반 TMDb 진행 상태 추적
  csv_import.py             # CSV/Excel 파싱, 날짜·평점 변환
  csv_import_staging.py     # 가져오기 파싱 결과 서버 측 단기 저장 (P0-4 부속)
  import_plan.py            # 가져오기 전 추가·중복 건수 계산 (P2-4)
  site_info.py              # 방침·약관 운영 주체 정보 (환경 변수 주입, P0-4)
  policy_history.py         # 방침·약관 이전 버전 스냅샷 저장·조회 (P0-4 부속)
  account_deletion.py       # revoke · 계정 데이터 삭제 · 구버전 토큰 정리 (M3·M4·M6)
templates/
  login.html                # 로그인
  list.html                 # 목록 메인
  partials/item_form.html   # 등록/수정 공통 폼
  partials/head_meta.html   # PWA·초기 로딩 공통 <head> (P2-1, P2-2)
  partials/boot_loading.html # "Now Loading" 표시 (P2-2)
  partials/import_plan.html # 가져오기 영향 범위 표시 (P2-4)
  connect.html              # 시트 연결
  import_sheet.html         # 시트 가져오기
  upload_csv.html           # CSV 가져오기
  privacy.html              # 개인정보처리방침 (P0-4)
  terms.html                # 이용약관 (P0-4)
  legal_history_list.html   # 방침·약관 이전 버전 목록 (P0-4 부속)
  settings.html             # 설정
  error.html                # 목록 화면 오류(재시도) — 리디렉션 루프 방지 (M5)
  partials/delete_account.html # "서비스 연결 해제 및 내 데이터 삭제" 버튼 (M3)
legal_history/              # 방침·약관 이전 버전 스냅샷 (배포 이미지 포함, M7)
docs/legal/
  privacy-policy-draft.md   # 개인정보처리방침 콘텐츠 초안
  terms-of-service-draft.md # 이용약관 콘텐츠 초안
static/
  css/style.css
  js/main.js
  js/confirm-modal.js       # 앱 스타일 확인 모달 (P2-3)
  icons/, favicon.ico        # PWA 아이콘 (P2-1)
scripts/
  deploy.sh                 # Cloud Run 배포 스크립트
  generate_icons.py         # PWA 아이콘 PNG 재생성 (수동 실행 도구)
  archive_policy_snapshot.py # 방침·약관 콘텐츠 변경 전 이전 버전 스냅샷 저장 (수동 실행 도구)
Dockerfile                  # Cloud Run 컨테이너 이미지
version.py                  # 앱 버전
```

### 19.5 런타임 설정

- 포트: 8090
- 실행: `export $(cat .env | xargs) && python3 app.py`
- Cloud Run 실행: `gunicorn --bind "0.0.0.0:${PORT}" --workers 2 --threads 8 --timeout 120 app:app`
- 필수 환경 변수: `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `FLASK_SECRET_KEY`,
  `USER_KEY_HMAC_SECRET`, `REDIRECT_URI`
- 선택 환경 변수: `TMDB_API_KEY` (미설정 시 TMDb 기능 전체 스킵)
- 배포 선택 환경 변수: `GOOGLE_CLOUD_PROJECT`, `CLOUD_RUN_REGION`, `PUBLIC_BASE_URL`
- 환경 구분: `APP_ENV=development|production`
- 운영 도메인: `https://mfw.worldapex.studio` (Porkbun 구매 + Cloud Run 도메인 매핑).
  운영 `REDIRECT_URI`는 `https://mfw.worldapex.studio/auth/callback`이며,
  배포 스크립트가 `PUBLIC_BASE_URL` 기준으로 주입한다. 설정 절차는 `SETUP.md` §9.1 참조.

---

## 20. 완료 기준

| 기능 | 상태 |
|------|------|
| Google 로그인 | ✅ |
| Google Sheet 신규 생성 / URL 연결 | ✅ |
| 목록 조회 | ✅ |
| 제목 / 전체 검색 (디바운스) | ✅ |
| 검색·필터 후 검색창 포커스 유지 | ✅ |
| category / 관람 여부 필터 | ✅ |
| 8가지 정렬 기준 | ✅ |
| 등록 (TMDb 자동 연결 포함) | ✅ |
| 수정 모달 (원제·링크·평점 포함) | ✅ |
| 수정 모달 TMDb 업데이트 버튼 | ✅ |
| 삭제 (삭제 워크시트 이관) | ✅ |
| 삭제된 항목 조회 및 복구 | ✅ |
| 카드 클릭 후기/요약 펼침 | ✅ |
| 관람 여부 토글 (AJAX) | ✅ |
| 카드 내 🔗 아이콘으로 TMDb 링크 표시 | ✅ |
| 타 Google Sheet 가져오기 (중복 건너뜀) | ✅ |
| CSV 가져오기 (문자 평점·날짜 변환, 50건 미리보기) | ✅ |
| Excel(.xlsx/.xls) 가져오기 | ✅ |
| CSV "보고 싶어요" 항목 정상 가져오기 | ✅ |
| 배치 저장 (단일 API 호출) | ✅ |
| 요청 단위 TMDb 청크 보강 (가져오기 후 브라우저 반복 호출) | ✅ |
| TMDb 진행 상태 아이콘 실시간 표시 | ✅ |
| 진행률 % 배너 | ✅ |
| 원제(originalTitle) 수집 및 표시 | ✅ |
| 설정 (문서명·워크시트명 변경, 기본 정렬) | ✅ |
| Firestore 서버 세션 및 refresh_token 자동 세션 복원 | ✅ |
| 서비스 연결 해제 및 내 데이터 삭제 (revoke 포함) | 🟡 (코드 완료, 배포·시행일 확정 전) |
| refresh 실패 정리 · 리디렉션 루프 제거 · 구버전 토큰 revoke | 🟡 (코드 완료, 배포 전) |
| 방침 이전 버전 운영 열람 (`legal_history/`) | 🟡 (코드 완료, 배포 전) |
| CSRF 및 세션 쿠키 보안 설정 | ✅ |
| 수정 충돌 방지(optimistic locking) | ✅ |
| Cloud Run 배포 구성 | ✅ |
| 헤더 버전·사용자명 표시 | ✅ |
| `/privacy`, `/terms` 라우트·템플릿 및 로그인 화면 링크 | 🟡 (코드 완료, 콘텐츠 확정·법률 검토 후 실제 공개) |
| PWA (manifest, favicon, 홈 화면 아이콘) | ✅ |
| 초기 로딩 표시 ("Now Loading") | ✅ |
| 앱 스타일 확인 모달 (삭제·로그아웃·가져오기) | ✅ |
| 가져오기 전 영향 범위(추가/중복 건수) 미리 확인 | ✅ |
