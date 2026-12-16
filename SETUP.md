# My Favorite Watch — 설정 가이드

로컬 개발 환경 구성부터 Cloud Run 배포, 배포 후 1회성 설정까지 다룬다.
기능 정의는 `PRD.md`, 작업 규칙은 `CLAUDE.md`를 따른다.

- 대상 버전: v1.6.1
- 런타임: Python 3.14 / Flask (SSR)
- 배포: Cloud Run (`asia-northeast3`)

---

## 1. 패키지 설치

```bash
pip install -r requirements.txt          # 실행
pip install -r requirements-dev.txt      # 실행 + 테스트(pytest)
```

---

## 2. Google Cloud 프로젝트 준비

1. [Google Cloud Console](https://console.cloud.google.com)에서 프로젝트 생성 (예: `my-favorite-watch`)
2. **API 및 서비스 → 라이브러리**에서 다음을 사용 설정
   - `Google Sheets API`
   - `Google Drive API` (`drive.file` 파일 단위 접근 · 새 시트 생성)
   - `Google Picker API` (Drive에서 시트 선택 UI · task-2026-08-004)
   - `Cloud Firestore API`

### 2.1 신규 프로젝트의 Firebase Hosting 사이트 생성

2026-10-15 이후 생성한 Firebase 프로젝트는 프로젝트 생성 또는 기존 Google Cloud
프로젝트에 Firebase를 추가할 때 기본 Hosting 사이트가 자동으로 만들어지지 않는다.
신규 프로젝트·재해복구 프로젝트·교체 프로젝트에서는 첫 Hosting 배포 전에 사이트를
명시적으로 확인하고, 없을 때만 생성한다. 기존 운영 사이트를 다시 만들거나 삭제하지 않는다.
기존 Google Cloud 프로젝트가 `firebase projects:list`에 없으면 먼저 Firebase 콘솔 또는
`firebase projects:addfirebase "$PROJECT_ID"`로 Firebase 리소스를 추가한다.

```bash
PROJECT_ID=my-favorite-watch
SITE_ID="$PROJECT_ID"

firebase hosting:sites:list --project="$PROJECT_ID"

# 목록에 기본 사이트가 없을 때만 실행한다.
firebase hosting:sites:create "$SITE_ID" --project="$PROJECT_ID"
```

- CI/CD 서비스 계정에는 `firebasehosting.sites.create` 권한이 있어야 한다.
- 사이트 ID는 Firebase 전체에서 고유하다. 프로젝트 ID를 사용할 수 없으면 고유한
  `SITE_ID`를 정하고 `.web.app` 주소, DNS, OAuth 승인 URI, 운영 문서를 함께 갱신한다.
- 비대화형(Non-interactive) 배포는 사이트를 자동 생성한다고 가정하지 않는다.
- Firebase 콘솔에서만 사이트를 만들고 관리하는 경우에는 위 CLI 생성 단계가 필요 없다.
- 참고: [Firebase Hosting REST 배포 절차](https://firebase.google.com/docs/hosting/api-deploy)

---

## 3. OAuth 동의 화면 · 클라이언트 ID

### 3.1 동의 화면

1. **API 및 서비스 → OAuth 동의 화면** → User Type **외부**
2. 앱 이름 · 지원 이메일 입력
3. 범위 추가

   | 스코프 | 용도 |
   |----|----|
   | `openid`, `userinfo.email`, `userinfo.profile` | 로그인 · 사용자 식별 |
   | `spreadsheets` | 시트 읽기/쓰기 |
   | `drive.file` | 사용자가 Picker에서 선택하거나 앱이 생성한 파일에 대한 파일 단위 접근 (비민감) |

   기존에 사용하던 `drive.metadata.readonly`(제한 범위)는 더 이상 요청하지
   않는다. 코드 배포와 기존 사용자 재동의가 끝난 뒤 콘솔 데이터 액세스에서
   제거한다 (task-2026-08-004 §10).

> ⚠️ **테스트 모드에서는 Google이 refresh token을 7일 후 만료시킨다.**
> 이 경우 `device_id` 기반 90일 자동 로그인 유지(PRD §4.2)가 일반 사용자에게
> 동작하지 않는다. 일반 공개 전에 **프로덕션 게시 + 앱 검증**이 필요하다.
> `spreadsheets`는 민감 스코프이므로 여전히 검증 대상이며(통상 2~6주),
> `drive.file`은 비민감 범위라 별도 심사 대상이 아니다.

> ℹ️ **기존 사용자 1회 재동의 (scope migration)**: 구버전 범위로 발급된
> refresh token은 `scope_version` 미기록/구버전으로 판별되어 자동 복원이
> 중단되고, 다음 접속 시 로그인 화면에서 새 범위(`drive.file`)로 한 번
> 재동의하게 된다. 기존 시트 연결 정보(`users/{user_key}`)는 유지된다.

4. 앱 검증 제출 시 **개인정보처리방침 링크**에 `{공개 주소}/privacy`를,
   **홈페이지 URL**에 서비스 주소를 입력한다. 라우트는 구현되어 있지만
   ([운영자 입력 필요]가 채워지지 않으면 화면에 "설정 필요" 경고가 노출된다),
   본 문서의 5절 `SERVICE_OPERATOR` / `PRIVACY_CONTACT_EMAIL` / `SERVICE_URL` /
   `POLICY_EFFECTIVE_DATE`를 채우고, `docs/legal/privacy-policy-draft.md` ·
   `docs/legal/terms-of-service-draft.md`의 "배포 전 필수 확인" 체크리스트와
   법률 전문가 검토를 마친 뒤 제출한다.
5. 이후 방침·약관 **콘텐츠를 수정하기 전에는 반드시** 아래 명령으로 현재
   라이브 버전을 스냅샷으로 얼려 둔다. 그래야 "이전 버전을 함께 제공"하는
   요건을 지킬 수 있다(자동화되어 있지 않으므로 잊으면 이전 버전이 유실된다).

   ```bash
   python3 scripts/archive_policy_snapshot.py both
   ```

   스냅샷은 `legal_history/{privacy,terms}/{시행일}.html`에 저장되며 운영
   이미지에 포함된다(예전 위치 `docs/legal/history/`는 `.gcloudignore`의
   `docs/` 규칙 때문에 배포되지 않았다 — 2026-11-28 M7). 같은 시행일 스냅샷이
   이미 있으면 `--slug 2026-08-20_v2`처럼 파일명만 따로 지정한다. 콘텐츠를
   바꾼 뒤에는 배포 전에 `POLICY_EFFECTIVE_DATE`를 새 시행일로 바꾼다.

### 3.2 클라이언트 ID

1. **API 및 서비스 → 사용자 인증 정보 → OAuth 클라이언트 ID 만들기**
2. 애플리케이션 유형: **웹 애플리케이션**
3. **승인된 리디렉션 URI** 등록
   - 로컬: `http://localhost:8090/auth/callback`
   - 운영: `https://mfw.worldapex.studio/auth/callback`
   - (도메인 매핑 전 확인용) `https://<service>-<project-number>.asia-northeast3.run.app/auth/callback`

   > 운영 도메인은 `mfw.worldapex.studio`이며 Cloud Run 도메인 매핑으로 연결되어 있다.
   > 등록된 URI와 `REDIRECT_URI` 값이 한 글자라도 다르면 `redirect_uri_mismatch`가 발생한다.

4. **승인된 자바스크립트 원본** 등록 — Picker 의 GIS 토큰 발급에 필요하다
   - 운영: `https://mfw.worldapex.studio`
   - 로컬: `http://localhost:8090`
5. **클라이언트 ID**와 **클라이언트 보안 비밀** 복사

### 3.3 Google Picker 브라우저 API 키 (task-2026-08-004)

`/connect` 의 "Drive에서 선택" 기능에 필요하다. 미설정 시 해당 탭이 숨겨지고
URL 연결 · 새 시트 생성만 제공된다.

1. **API 및 서비스 → 사용자 인증 정보 → API 키 만들기**
2. 발급 직후 반드시 제한을 건다 (브라우저에 노출되는 공개 키이므로 필수):
   - **애플리케이션 제한**: HTTP 리퍼러
     - 운영 키: `https://mfw.worldapex.studio/*`
     - 개발 키: `http://localhost:8090/*` (운영 키와 **분리 발급**)
   - **API 제한**: `Google Picker API` 만 허용
3. `.env` 의 `GOOGLE_PICKER_API_KEY` 에 넣는다. Secret Manager 대상은
   아니지만, **제한 없는 키로는 배포하지 않는다** (배포 전 점검 체크리스트).
4. Cloud 프로젝트 **번호**(Picker `setAppId()` 값)를
   `GOOGLE_CLOUD_PROJECT_NUMBER` 에 넣는다.

   ```bash
   gcloud projects describe {PROJECT_ID} --format="value(projectNumber)"
   ```

수동 검증 (로컬 · 운영 공통):

- [ ] `/connect` 에서 "Drive에서 선택" 클릭 → Google 동의(drive.file) → Picker 팝업 표시
- [ ] Google Sheets 만 목록에 보이고 복수 선택이 불가능한지
- [ ] 선택 → 서버 검증 후 연결 성공, 취소 → 연결 상태 변화 없음
- [ ] 로그인 계정과 다른 Google 계정으로 선택 시 "시트 접근 권한이 없습니다" 안내
- [ ] 팝업 차단 상태에서 안내 문구와 URL 연결 유도가 표시되는지
- [ ] Picker 키 미설정 환경에서 URL 연결 · 새 시트 생성이 정상 동작하는지

---

## 4. TMDb API 키 (선택)

[TMDb 설정 → API](https://www.themoviedb.org/settings/api)에서 API Key(v3 auth)를 발급한다.

미설정 시 앱은 정상 동작하며 **TMDb 자동 보강(링크 · 공식 평점 · 원제)만 생략**된다.

---

## 5. 환경 변수

`.env.example`을 복사해 `.env`를 만든다. `.env`는 `.gitignore`에 포함되어 커밋되지 않는다.

```bash
cp .env.example .env
```

| 변수 | 필수 | 기본값 | 설명 |
|----|----|----|----|
| `GOOGLE_CLIENT_ID` | ✅ | — | OAuth 클라이언트 ID |
| `GOOGLE_CLIENT_SECRET` | ✅ | — | OAuth 클라이언트 보안 비밀 |
| `FLASK_SECRET_KEY` | ✅ | — | 세션 서명 키. **운영 환경에서 미설정 시 앱이 시작되지 않는다** |
| `USER_KEY_HMAC_SECRET` | ✅(운영) | — | 내부 사용자 키 생성용 HMAC 키. 최소 32바이트. **운영에서는 Secret Manager 로만 주입한다**(5.1). 로컬은 미설정 시 개발 전용 고정 키로 폴백한다 |
| `REDIRECT_URI` | ✅ | `http://localhost:8090/auth/callback` | OAuth 콜백. 3.2에 등록한 값과 정확히 일치해야 한다. 운영은 `https://mfw.worldapex.studio/auth/callback` |
| `APP_ENV` | | `production` | `development` 지정 시 HTTP 허용 · 디버그 로그 · 쿠키 Secure 해제 |
| `TMDB_API_KEY` | | (빈 값) | 없으면 TMDb 보강 생략 |
| `GOOGLE_PICKER_API_KEY` | | (빈 값) | Picker 전용 브라우저 API 키(3.3). 없으면 "Drive에서 선택" 탭 숨김. 리퍼러 + Picker API 제한 필수 |
| `GOOGLE_CLOUD_PROJECT_NUMBER` | | (빈 값) | Picker `setAppId()` 용 Cloud 프로젝트 번호(3.3) |
| `AUTH_FRESHNESS_HOURS` | | `12` | access token 계층의 신선도. 초과 시 세션에서 토큰을 폐기하고 Firestore refresh token으로 재발급한다. 미설정 시 `SESSION_LIFETIME_HOURS` 값을 사용한다 |
| `SESSION_LIFETIME_HOURS` | | `12` | (구 변수) `AUTH_FRESHNESS_HOURS`의 폴백. 쿠키 수명은 90일 고정이며 이 값이 아니다 |
| `TMDB_ENRICH_CHUNK` | | `15` | 한 요청에서 동기 보강할 항목 수. 늘리면 요청 시간이 길어져 타임아웃 위험이 커진다 |
| `PUBLIC_BASE_URL` | | `https://mfw.worldapex.studio` | **배포 스크립트 전용.** Cloud Run에 주입할 `REDIRECT_URI`의 기준 주소 |
| `SERVICE_OPERATOR` | ✅(공개 전) | (빈 값) | `/privacy`, `/terms`에 표시할 운영 주체명. 개인정보이므로 코드에 하드코딩하지 않는다. 미설정 시 화면에 "[운영 주체 미설정]"이 노출된다 |
| `PRIVACY_CONTACT_EMAIL` | ✅(공개 전) | (빈 값) | `/privacy`, `/terms`에 표시할 문의 이메일 |
| `SERVICE_URL` | ✅(공개 전) | `PUBLIC_BASE_URL` | `/privacy`, `/terms`에 표시할 서비스 주소 |
| `POLICY_EFFECTIVE_DATE` | ✅(공개 전) | (빈 값) | `/privacy`, `/terms`의 시행일. 현재 본문은 `2026-11-28` 개정(`services/site_info.py` `POLICY_CONTENT_DATE`). `deploy.sh`는 이 값이 본문 개정일보다 이르거나 보관된 이전 버전 날짜 이하이면 배포를 멈춘다. 배포 명령 앞에 `POLICY_EFFECTIVE_DATE=2026-11-28 bash scripts/deploy.sh`처럼 지정하면 `.env`보다 우선한다(다음 배포에서 옛 값으로 돌아가지 않도록 `.env`도 맞춘다) |
| `COLOR_WORLD_APP_CAMPAIGN_ID` | | (빈 값) | 로그인 화면 "컬러로 세계여행 테스트 참여" 버튼의 campaign ID(9.2). 없거나 형식이 틀리면 버튼 숨김. 재빌드 없이 Cloud Run 설정으로 변경 가능 |

`FLASK_SECRET_KEY` 생성:

```bash
python3 -c "import secrets; print(secrets.token_hex(32))"
```

### 5.1 사용자 식별 키(HMAC)

사용자 식별에 이메일을 쓰지 않는다. 로그인 시 검증한 Google OIDC `sub`에
서버 비밀키 기반 HMAC을 적용한 값을 내부 사용자 키로 사용한다.

```text
user_key = "v1_" + BASE64URL(HMAC-SHA-256(USER_KEY_HMAC_SECRET, sub))
```

키 요건

- 최소 32바이트의 독립 난수. `FLASK_SECRET_KEY`와 **같은 값을 쓰면 앱이 거부한다.**
- 운영에서는 `.env`나 일반 Cloud Run 환경 변수가 아니라 Secret Manager로 주입한다.
- 키를 바꾸면 모든 `user_key`가 바뀌어 기존 시트 연결이 끊긴다. 회전은
  `user_key_version`을 올리는 마이그레이션 계획과 함께 수행한다.

Secret Manager 등록 (최초 1회)

```bash
PROJECT_ID=my-favorite-watch
PROJECT_NUMBER=$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')

gcloud services enable secretmanager.googleapis.com --project="$PROJECT_ID"

python3 -c "import secrets; print(secrets.token_urlsafe(48))" \
  | tr -d '\n' \
  | gcloud secrets create user-key-hmac-secret \
      --project="$PROJECT_ID" --replication-policy=automatic --data-file=-

gcloud secrets add-iam-policy-binding user-key-hmac-secret \
  --project="$PROJECT_ID" \
  --member="serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
  --role="roles/secretmanager.secretAccessor"
```

`scripts/deploy.sh`는 배포 전에 이 시크릿의 존재를 확인하고
`--set-secrets USER_KEY_HMAC_SECRET=user-key-hmac-secret:latest`로 주입한다.
시크릿 이름을 바꾸려면 `USER_KEY_SECRET_NAME` 환경 변수로 덮어쓴다.

> 로컬 개발에서 `.env`에 값을 넣지 않으면 경고 로그와 함께 개발 전용 고정
> 키를 사용한다. 운영에서는 폴백하지 않고 로그인이 `AUTH_IDENTITY` 오류로
> 실패한다(이메일 저장으로 되돌아가지 않는다).

---

## 6. Firestore 설정

장기 로그인 유지(`refresh_token`)와 TMDb 보강 진행 상태를 저장한다.

### 6.1 데이터베이스 생성

[Firestore 콘솔](https://console.cloud.google.com/firestore) → **네이티브 모드**

| 항목 | 값 |
|----|----|
| 리전 | `asia-northeast3` |
| **데이터베이스 ID** | **`refresh-token`** |

> ⚠️ 앱이 `Client(database="refresh-token")`으로 접속하므로
> **기본 데이터베이스(`(default)`)가 아니라 이 이름으로 생성해야 한다.**

### 6.2 컬렉션

| 컬렉션 | 문서 ID | 내용 |
|----|----|----|
| `users` | `user_key` | 시트 연결 설정(`sheet_id` / `sheet_title` / `worksheet_name`), `schema_version` |
| `device_sessions` | `device_id` | `user_key`, `refresh_token`, `expires_at`(90일) |
| `tmdb_jobs` | `item_id` | TMDb 보강 진행 상태(`status`), `expires_at` |
| `server_sessions` | `sha256(session_id)` | 서버 측 세션(`credentials` · `user_key` · `user` · 시트 캐시 · `auth_at`), `expires_at`(90일) |
| `csv_import_staging` | `sha256(staging_id)` | CSV/Excel 가져오기 미리보기 파싱 결과(`items`), `expires_at`(30분). 등록 완료 시 즉시 삭제 |
| `sessions` (레거시) | `device_id` | 이전 스키마. 전환 기간 동안 읽기 전용으로만 사용한다 |

모든 컬렉션은 앱이 자동 생성하므로 미리 만들 필요는 없다.

**저장하지 않는 값**: 이메일, 이름, 프로필 이미지 URL은 어느 컬렉션에도
저장하지 않는다. 표시용 정보는 Flask 세션 수명 안에서만 사용한다.

**레거시 전환**: 기존 `sessions` 문서는 해당 사용자가 다시 로그인하거나
자동 복원될 때 점진적으로 이전된다. 이전 시 시트 설정은 `users`로 옮기고
`email`·`user` 필드는 삭제하며, 아직 재로그인하지 않은 다른 기기의 자동
복원을 위해 `refresh_token`만 남는다. 안정화 후 컬렉션을 삭제한다.

### 6.3 권한

Cloud Run 서비스 계정에 Firestore 접근 권한을 부여한다.

```bash
PROJECT_ID=my-favorite-watch
PROJECT_NUMBER=$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')

gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
  --role="roles/datastore.user"
```

### 6.4 로컬 개발 시 ADC

```bash
gcloud auth application-default login
```

> Firestore 미설정 상태에서도 앱은 동작한다. 다만 다음 기능이 비활성화된다.
> - 자동 로그인 유지 (세션 만료 시 재로그인 필요)
> - 액세스 토큰 자동 갱신 (`refresh_token`을 세션에 두지 않으므로)
> - TMDb 보강 진행 상태 공유 (프로세스 메모리로 폴백)

---

## 7. 로컬 실행

```bash
python3 app.py
```

→ <http://localhost:8090>

`APP_ENV=development`일 때만 HTTP 콜백이 허용된다(`OAUTHLIB_INSECURE_TRANSPORT`).
운영 환경에서는 절대 켜지 않는다.

---

## 8. 테스트

의존성이 설치된 환경에서 실행한다. 가상환경을 쓰는 것을 권장한다.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt

python3 -m pytest tests/ -v
```

| 파일 | 대상 |
|----|----|
| `conftest.py` | 테스트 환경 격리 (아래 참조) |
| `fake_firestore.py` | 인메모리 Firestore 대역 (테스트 헬퍼) |
| `test_google_credentials.py` | 세션 쿠키에 비밀 값이 없는지 (P0-1) |
| `test_tmdb_tracker.py` | 보강 상태가 프로세스 경계를 넘어 공유되는지 (P0-3) |
| `test_tmdb_enrich_chunk.py` | 청크 동기 보강 · 부분 실패 격리 (P0-3) |
| `test_session_lifetime.py` | 세션 수명 2계층 구조 (P0-5) |
| `test_error_sanitization.py` | 예외 원문 비노출 (P0-6) |
| `test_user_identity.py` | 검증된 `sub` 기반 HMAC 사용자 키 |
| `test_multidevice_privacy.py` | 멀티 디바이스 · 계정 격리 · 개인정보 최소화 · 콜백 진단 |
| `test_server_session.py` | 서버 측 세션 — 쿠키에는 `_sid`만, 민감 값은 Firestore (task-2026-08-003) |

### 8.1 환경 변수 격리

테스트는 `tests/conftest.py`가 지정한 테스트 전용 값으로만 동작한다.
셸에 실제 값이 export 되어 있어도(예: 로컬 실행을 위해 `set -a; source .env`
를 한 경우) 그 값이 테스트로 새어 들어가지 않는다.

이 격리가 없으면 각 모듈의 `os.environ.setdefault()`가 무시되어

- 테스트가 실제 클라이언트 ID와 비교하다 실패하고,
- 실패 메시지에 실제 자격증명이 그대로 출력된다.

같은 이유로 `TMDB_API_KEY`도 빈 값으로 고정해 외부 호출을 막는다.
특정 값을 바꿔야 하는 테스트는 `monkeypatch.setenv()`를 사용한다.

---

## 9. Cloud Run 배포

```bash
bash scripts/deploy.sh
```

사전 조건

1. `gcloud auth login` 완료
2. `.env`에 필수 값이 모두 채워져 있을 것
3. 3.2의 승인된 리디렉션 URI에 `https://mfw.worldapex.studio/auth/callback` 이 등록되어 있을 것
4. 9.1의 도메인 매핑이 `Ready` 상태일 것

배포 스크립트는 로컬 `.env`의 `REDIRECT_URI`(localhost) 대신
`PUBLIC_BASE_URL`(기본값 `https://mfw.worldapex.studio`) 기준 콜백 URI를
Cloud Run 환경 변수로 주입한다.

대상 변경은 환경 변수로 조정한다.

```bash
GOOGLE_CLOUD_PROJECT=<project> CLOUD_RUN_REGION=<region> bash scripts/deploy.sh

# 도메인 매핑 없이 Cloud Run 기본 URL로 배포·검증할 때
PUBLIC_BASE_URL="https://my-favorite-watch-641162137323.asia-northeast3.run.app" \
  bash scripts/deploy.sh
```

### 9.0 도메인 경로 구조 (중요)

```text
브라우저 ──▶ Firebase Hosting(CDN) ──rewrite──▶ Cloud Run
mfw.worldapex.studio   my-favorite-watch.web.app   my-favorite-watch / asia-northeast3
```

DNS(Porkbun): `mfw` → CNAME `my-favorite-watch.web.app`
구성 사본과 제약은 [`hosting/README.md`](hosting/README.md) 참조.

**애플리케이션에 직접 영향을 주는 제약**

1. Firebase Hosting은 백엔드로 **`__session` 쿠키만 전달**한다. 다른 이름의 쿠키는
   제거되어 Cloud Run에 도달하지 않는다. 그래서 세션 쿠키 이름이 `__session`이고
   기기 식별자(`device_id`)는 별도 쿠키가 아니라 세션 내부 필드다.
   **새 쿠키를 추가하는 변경은 이 환경에서 동작하지 않는다.**
2. 동적 응답은 CDN 캐시 대상이 되지 않도록 앱이 `Cache-Control: private, no-store`를 붙인다.
3. `firebase-public/`에 `index.html`이 있으면 `/`가 Cloud Run에 도달하지 않는다.
4. 백엔드 응답 대기 한도는 60초다(`TMDB_ENRICH_CHUNK` 기본값 유지 근거).

Cloud Run 배포와 Hosting 배포는 독립이다. 서비스 이름·리전이 그대로면
Cloud Run만 배포하면 된다.

### 9.0.1 Cloud Build 작업자 VM 릴리스 채널

`gcloud run deploy --source .`는 이 저장소의 `Dockerfile`을 Cloud Build에서 빌드한다.
Cloud Build 작업자 VM의 기본값은 2027-03-28에 `legacy`에서 `regular` 채널로
바뀐다. 채널은 호스트 Docker·Debian 버전에만 적용되며, `Dockerfile`의 기본 이미지와
컨테이너 내부 Python 패키지 버전은 별도로 관리한다.

기본값 전환 전에 같은 커밋을 `legacy`와 `regular`로 각각 비운영 이미지로 빌드하고,
빌드 성공·경고·소요 시간·이미지 기동을 비교한다. 아래 명령은 Cloud Build 비용과
Artifact Registry 이미지 쓰기가 발생하므로 실행 승인을 받은 뒤 사용한다.

```bash
PROJECT_ID=my-favorite-watch
REGION=asia-northeast3
REVISION="$(git rev-parse --short HEAD)"
IMAGE_BASE="${REGION}-docker.pkg.dev/${PROJECT_ID}/cloud-run-source-deploy/my-favorite-watch"

gcloud builds submit . --project="$PROJECT_ID" --region="$REGION" \
  --tag="${IMAGE_BASE}:worker-legacy-${REVISION}" --worker-release=legacy
gcloud builds submit . --project="$PROJECT_ID" --region="$REGION" \
  --tag="${IMAGE_BASE}:worker-regular-${REVISION}" --worker-release=regular
```

- `regular` 검증이 통과하면 보안 업데이트 주기가 짧은 `regular`를 기본 선택으로 기록한다.
- `stable`은 실제 호환성 문제가 있어 추가 검증 기간이 필요할 때만 사용한다.
- 현재 `gcloud run deploy --source` 흐름은 채널을 명시하지 않으므로 기본 채널을 따른다.
  채널을 지속적으로 고정해야 하면 `cloudbuild.yaml`의
  `options.workerRelease`로 이미지를 먼저 빌드하고 `gcloud run deploy --image`로
  배포하는 2단계 흐름으로 전환한다. 이 전환은 별도 변경·검증 대상으로 처리한다.
- 테스트 이미지를 운영 서비스에 배포하지 않는다. 이미지 기동 검증은 별도 테스트
  서비스에서 수행하고 OAuth·Firestore 운영 데이터를 사용하지 않는다.
- 참고: [Cloud Build 릴리스 채널](https://docs.cloud.google.com/build/docs/release-channels)

### 9.1 커스텀 도메인 (`mfw.worldapex.studio`)

도메인은 Porkbun에서 구매했고, Cloud Run 도메인 매핑으로 서비스에 연결한다.

1. Google Search Console에서 `worldapex.studio` 소유권 확인
   (Porkbun DNS에 TXT 레코드 추가)
2. 도메인 매핑 생성

   ```bash
   gcloud beta run domain-mappings create \
     --service my-favorite-watch \
     --domain mfw.worldapex.studio \
     --region asia-northeast3
   ```

3. 출력된 레코드를 **Porkbun DNS**에 등록한다.
   서브도메인이므로 통상 `CNAME  mfw → ghs.googlehosted.com.` 한 건이다.
   Porkbun 기본 파킹 레코드(`ALIAS`/`A`)가 `mfw`에 남아 있으면 먼저 삭제한다.
4. 상태 확인 — `CERTIFICATE_PENDING`이 사라지고 `Ready`가 될 때까지 기다린다
   (DNS 전파 + 인증서 발급에 보통 15분~수 시간).

   ```bash
   gcloud beta run domain-mappings describe \
     --domain mfw.worldapex.studio --region asia-northeast3
   ```

5. `https://mfw.worldapex.studio/` 접속 확인 후,
   3.2의 승인된 리디렉션 URI와 자바스크립트 원본에 새 도메인이 등록되어 있는지 재확인한다.

> ⚠️ 도메인을 바꾸면 `REDIRECT_URI`도 함께 바뀐다.
> OAuth 클라이언트 등록값 · `scripts/deploy.sh`의 `PUBLIC_BASE_URL` · 실제 접속 주소
> 셋이 모두 일치해야 한다. 하나라도 어긋나면 로그인 시 `redirect_uri_mismatch`가 발생한다.

### 9.2 컬러로 세계여행 테스트 참여 버튼 (브랜치 배포)

로그인 화면 버튼은 `claude/color-world-app-button` 브랜치에만 있고 `master`에 병합하지
않는다. 어느 브랜치를 checkout 해서 `scripts/deploy.sh`를 실행하느냐로 운영 화면이
정해진다. 배포 출력의 `소스:`·`테스트 참여 campaign:` 줄로 확인한다.

**브랜치 배포 전에** 지금 traffic을 받는 revision을 "안전한 revision"으로 기록한다
(이름·image digest·환경 변수·secret 참조·traffic 비율). 롤백 B의 대상이다.

```bash
gcloud run services describe my-favorite-watch --region asia-northeast3 \
  --format='value(status.traffic)'
gcloud run revisions describe <안전한 revision> --region asia-northeast3
```

| 동작 | 방법 | 재빌드 | 결과 |
|---|---|---|---|
| 변경 반영 | 브랜치 checkout, `.env`에 승인된 `COLOR_WORLD_APP_CAMPAIGN_ID` → `bash scripts/deploy.sh` | 예 | 버튼 노출 |
| 롤백 A (소스 재배포 복구) | `master` checkout → `bash scripts/deploy.sh` | 예 (빌드·배포 수 분) | `master` 코드, `--set-env-vars` 전체 교체로 변수 제거 → 버튼 없음 |
| 롤백 B (빠른 traffic 롤백) | 배포 전에 기록한 안전한 revision으로 traffic 100% | 아니오 | 그 revision 그대로. traffic이 그 revision에 고정된다 |
| campaign ID 변경 | `--update-env-vars` (아래) | 아니오 (같은 image로 새 revision) | 링크 ID만 변경 |
| 버튼만 숨김 | `--remove-env-vars` (아래) | 아니오 (새 revision) | 버튼 없음, 브랜치 코드 유지 |

```bash
# campaign ID 변경 / 버튼만 숨김 — 브랜치 revision이 서비스 중일 때만
gcloud run services update my-favorite-watch --region asia-northeast3 \
  --update-env-vars COLOR_WORLD_APP_CAMPAIGN_ID=<승인된 ID>
gcloud run services update my-favorite-watch --region asia-northeast3 \
  --remove-env-vars COLOR_WORLD_APP_CAMPAIGN_ID

# 롤백 B — 배포 전에 기록한 안전한 revision으로 이동
gcloud run services update-traffic my-favorite-watch --region asia-northeast3 \
  --to-revisions <안전한 revision>=100
```

롤백 B 뒤 traffic 복귀 (자동 다음 단계가 아니다)

- 롤백 B 뒤에는 traffic이 안전한 revision에 고정되어, 이후 배포한 revision은 traffic을 받지 않는다.
- `--to-latest`를 바로 실행하지 않는다. 그 시점 latest가 문제를 일으킨 브랜치 revision이면 롤백이 되돌려진다.
- 원인을 고친 새 revision을 배포한 뒤, 그 revision의 image digest·환경 변수·secret 참조를 확인하고
  revision URL로 `/login` smoke를 마친다. 그다음 **별도 승인**을 받아 그 revision 이름을 지정해 옮긴다.

```bash
gcloud run services update-traffic my-favorite-watch --region asia-northeast3 \
  --to-revisions <확인한 새 revision>=100
```

주의

- 모두 운영 쓰기다. 실행 전 승인을 받고, 전후로 image digest·환경 변수·secret 참조·traffic을
  확인한다. campaign ID를 바꾼 뒤에는 `/login`의 링크에 `campaign` query 하나만 있는지 본다.
- `deploy.sh`는 `--set-env-vars`로 전체를 교체한다. 런타임에서만 바꾼 campaign ID는 로컬
  `.env`와 맞추지 않으면 다음 브랜치 배포 때 옛 값으로 돌아간다. 맞출 수 없으면 배포를 멈춘다.
- 버튼이 `master`에 없으므로 `master`의 다른 기능을 배포하면 버튼이 사라진다. 버튼을 유지하려면
  `master`를 이 브랜치로 가져와(브랜치 쪽 merge/rebase) 배포한다. 브랜치를 `master`로
  병합하지 않는다.
- campaign ID는 `^[a-z][a-z0-9-]{2,40}$` 형식에 `-app`으로 끝나야 한다. 앞뒤 공백·쉼표 등이 있으면
  앱은 버튼을 숨기고 `deploy.sh`는 배포를 멈춘다. 형식 검사는 manifest 승인 여부를 증명하지 않으므로,
  설정 전 승인값과 대조한다.

### gunicorn 구성

```
--workers 2 --threads 8 --timeout 120
```

- 보강 진행 상태를 Firestore에 두므로 **워커를 1개로 줄일 필요가 없다.**
  `--no-cpu-throttling` / `--max-instances 1` 같은 회피 설정도 불필요하다.
- `--timeout 120`은 청크 동기 보강(기본 15건)의 외부 API 지연을 감안한 값이다.
  `TMDB_ENRICH_CHUNK`를 늘린다면 이 값도 함께 검토한다.

---

## 10. 배포 후 1회성 설정

**배포 직후 한 번만** 수행한다. 재구축·프로젝트 이전 시에도 다시 필요하다.

### 10.1 `tmdb_jobs` TTL 정책 (필수)

TMDb 보강 진행 상태 문서는 완료 후 쓸모가 없다. 정리하지 않으면 계속 쌓인다.
앱은 문서에 `expires_at`(생성 + 24시간)을 기록하므로, TTL 정책만 걸어주면 자동 삭제된다.

```bash
gcloud firestore fields ttls update expires_at \
  --collection-group=tmdb_jobs \
  --database=refresh-token \
  --project=my-favorite-watch \
  --enable-ttl
```

> ⚠️ `--database=refresh-token`을 **반드시** 지정한다.
> 생략하면 `(default)` 데이터베이스에 적용되어 아무 효과가 없다.

콘솔로 설정하는 경우:

1. [Firestore Databases](https://console.cloud.google.com/firestore/databases) → **`refresh-token`** 선택
2. 왼쪽 메뉴 **Time-to-live** → **정책 만들기**
3. 컬렉션 그룹 `tmdb_jobs`, 타임스탬프 필드 `expires_at`
4. **만료 오프셋은 0으로 둔다.** 앱이 이미 `now + 24h`를 계산해 저장하므로 오프셋을 주면 이중 적용된다
5. 만들기

확인:

```bash
gcloud firestore fields ttls list --database=refresh-token
```

동작 특성

- 활성화까지 **최소 10분 이상** 걸린다
- 삭제는 즉시가 아니라 **만료 후 통상 24시간 이내**다
- 정책 적용 시점에 이미 만료된 기존 문서도 일괄 정리된다
- TTL 삭제도 document delete 과금에 포함된다 (항목당 1건이라 규모상 무시 가능)

### 10.2 `expires_at` 단일 필드 색인 면제 (권장)

Firestore는 기본적으로 모든 필드에 단일 필드 색인을 만드는데,
**타임스탬프 필드 색인은 핫스팟을 유발**한다(Google 권고사항).
`expires_at`은 쿼리에 사용하지 않으므로 면제하는 편이 좋다.

```bash
gcloud firestore indexes fields update expires_at \
  --collection-group=tmdb_jobs \
  --database=refresh-token \
  --project=my-favorite-watch \
  --disable-indexes
```

### 10.3 `device_sessions` TTL 정책 (필수)

`device_id` 쿠키는 90일이지만 Firestore 문서는 영구 잔존한다
(`refresh_token` 포함). 앱이 `expires_at`을 마지막 사용 시각 + 90일로
계산해 저장하므로, 오프셋 없이 TTL만 켠다.

```bash
gcloud firestore fields ttls update expires_at \
  --collection-group=device_sessions \
  --database=refresh-token \
  --project=my-favorite-watch \
  --enable-ttl

gcloud firestore indexes fields update expires_at \
  --collection-group=device_sessions \
  --database=refresh-token \
  --project=my-favorite-watch \
  --disable-indexes
```

### 10.3.1 `server_sessions` TTL 정책 (필수)

서버 측 세션 문서(access token · user_key · 시트 캐시)는 앱이
`expires_at`(마지막 저장 + 90일)을 기록한다. 만료 문서는 조회 시에도
삭제되지만, 다시 방문하지 않는 브라우저의 문서는 TTL로 정리해야 한다.

```bash
gcloud firestore fields ttls update expires_at \
  --collection-group=server_sessions \
  --database=refresh-token \
  --project=my-favorite-watch \
  --enable-ttl

gcloud firestore indexes fields update expires_at \
  --collection-group=server_sessions \
  --database=refresh-token \
  --project=my-favorite-watch \
  --disable-indexes
```

> 문서 키는 `session_id`의 sha256 해시라서 문서 키만으로는 유효한 쿠키를
> 만들 수 없다. 전체 로그아웃(`/logout-all`)은 `user_key` 동일 문서를 즉시
> 삭제하므로 TTL과 무관하게 동작한다.

### 10.3.2 `csv_import_staging` TTL 정책 (필수)

CSV/Excel 가져오기 미리보기 파싱 결과(후기·줄거리 등 개인정보 포함 가능)를
담는 문서다. 등록을 완료하면 `services/csv_import_staging.py`가 즉시
삭제하지만, 미리보기 후 등록하지 않고 이탈한 문서는 TTL로 정리해야 한다.
앱이 `expires_at`(저장 + 30분)을 기록하므로 오프셋 없이 TTL만 켠다.

```bash
gcloud firestore fields ttls update expires_at \
  --collection-group=csv_import_staging \
  --database=refresh-token \
  --project=my-favorite-watch \
  --enable-ttl

gcloud firestore indexes fields update expires_at \
  --collection-group=csv_import_staging \
  --database=refresh-token \
  --project=my-favorite-watch \
  --disable-indexes
```

> 문서 키는 staging id의 sha256 해시다(원본은 세션 쿠키에만 있음). TTL
> 활성화까지 최소 10분이 걸리므로, 그 사이 미완료 가져오기가 있어도 최대
> 30분(TTL) + 활성화 지연만큼만 노출 창이 늘어난다.

### 10.4 레거시 `sessions` 컬렉션 정리 (전환 기간)

레거시 문서는 재로그인·자동 복원 시 신규 구조로 옮겨지며 원문 개인정보가
제거된다. 미접속 계정의 문서는 `updated_at` 기준 TTL로 정리한다.

```bash
gcloud firestore fields ttls update updated_at \
  --collection-group=sessions \
  --database=refresh-token \
  --project=my-favorite-watch \
  --enable-ttl \
  --expiration-offset=90d
```

> `updated_at`은 마지막 사용 시각이므로 **오프셋 90d를 지정**한다.
> 안정화 기간이 끝나면 애플리케이션의 레거시 읽기 경로를 제거한 뒤
> 컬렉션 자체를 삭제한다.

### 10.4.1 레거시 `sessions` 이메일 조회 인덱스 (조건부, P1-4)

레거시 마이그레이션(`migrate_legacy_user`)은 `email` 단일 필드 equality
쿼리(`limit 20`)라 기본 인덱스로 동작한다. 다만 같은 이메일의 레거시 문서가
20개를 넘으면 최신 문서가 잘려 시트 인수인계가 부정확해질 수 있다.
그 경우에만 `email` + `updated_at`(내림차순) 복합 인덱스를 추가하고 쿼리에
`order_by`를 붙인다. 전환 기간 종료 후 레거시 경로와 함께 제거한다.

### 10.5 마이그레이션 진행 확인

값 자체는 로그에 남기지 않는다. 잔여 원문 문서 수만 집계한다.

```bash
# 원문 email 필드가 남아 있는 레거시 문서 수 (Firestore 콘솔 쿼리 빌더 사용)
#   컬렉션: sessions / 필터: email != null
```

### 10.6 참고 문서

- [Manage data retention with TTL policies — Firestore](https://cloud.google.com/firestore/native/docs/ttl)
- [gcloud firestore fields ttls update](https://cloud.google.com/sdk/gcloud/reference/firestore/fields/ttls/update)

---

## 11. 배포 후 점검

- [ ] 미등록 계정으로 로그인 → 시트 연결 플로우 정상 동작
- [ ] 로그아웃 → 재로그인 시 시트 연결 정보가 유지되는지
- [ ] 브라우저에 `__session` 쿠키가 생기고 콜백 요청에 함께 전달되는지 (DevTools)
- [ ] `Set-Cookie`가 `__session` **하나만** 나가는지 (다른 쿠키는 Firebase가 제거한다)
- [ ] 동적 페이지 응답에 `Cache-Control: private, no-store`가 붙는지
- [ ] 기기 2대에서 같은 계정 로그인 → `device_id`는 다르고 `user_key`는 같은지
- [ ] 한 기기 로그아웃 후 다른 기기 세션이 유지되는지
- [ ] 같은 브라우저에서 계정을 바꿨을 때 이전 계정 시트가 보이지 않는지
- [ ] Firestore `users` · `device_sessions` 문서에 이메일·이름·프로필 URL이 없는지
- [ ] Cloud Run 기본 URL로 접근 시 `mfw.worldapex.studio`로 308 이동하는지
- [ ] 100건 이상 CSV 가져오기 → 전 항목이 완료 상태로 수렴하는지
- [ ] 보강 진행 중 새로고침 → 진행률이 유지되고 자동 재개되는지
- [ ] `gcloud firestore fields ttls list --database=refresh-token` → 정책 `ACTIVE`
- [ ] 세션 쿠키를 디코드했을 때 `client_secret` · `refresh_token`이 없는지
- [ ] 세션 쿠키를 디코드했을 때 `credentials` · `user_key` · `user` 없이 `_sid`만 있는지 (서버 측 세션, task-2026-08-003)
- [ ] 로그인 후 Firestore `server_sessions`에 문서가 생기고, 로그아웃 시 삭제되는지
- [ ] `server_sessions` TTL 정책이 `ACTIVE`인지 (10.3.1)
- [ ] `device_sessions` TTL 정책이 `ACTIVE`인지 (10.3, 2026-08-21 적용 완료)
- [ ] `csv_import_staging` TTL 정책이 `ACTIVE`인지 (10.3.2)
- [ ] CSV/Excel 업로드 미리보기 직후 세션 쿠키를 디코드했을 때 `csv_import_data`(구 키)가 아니라 `csv_staging_id`만 있고, 파싱한 후기·줄거리 원문이 쿠키 어디에도 없는지
- [ ] `/connect` 의 "Drive에서 선택" → Picker 표시 → 선택한 시트 연결 성공 (3.3 수동 검증 체크리스트)
- [ ] Cloud Run 로그에 Picker 토큰 · `GOOGLE_PICKER_API_KEY` · 시트 ID 원문이 출력되지 않는지
- [ ] 새 로그인의 동의 화면에 Drive 전체 권한이 아니라 "선택한 파일" 문구(drive.file)만 표시되는지
- [ ] 기존 사용자(구 범위 refresh token)가 자동 복원 대신 재동의 경로로 이동하고, 재동의 후 시트 연결이 유지되는지
- [ ] 재동의 완료 사용자 확산 후 콘솔 데이터 액세스에서 `drive.metadata.readonly` 제거 (task-2026-08-004 §10)

---

## 12. 지원 규모 제약 (P1-5)

목록 조회 · 등록 · 중복 검사는 워크시트 전체를 읽는 구조다.
**지원 상한은 워크시트당 2,000행**으로 안내한다. 이를 넘으면 목록 로딩과
등록 응답이 눈에 띄게 느려질 수 있다(Google Sheets API 응답 크기 비례).

- 상한 초과가 필요해지면: 중복 검사용 조회를 필요한 열(`id` · 제목)로
  축소하고, 목록 조회에 페이지네이션을 도입한다 (후속 작업).

---

## 13. 자주 겪는 문제

| 증상 | 원인 · 조치 |
|----|----|
| `FLASK_SECRET_KEY 환경 변수가 설정되지 않았습니다` | 운영 환경에서 필수. `.env` 확인 |
| `redirect_uri_mismatch` | `REDIRECT_URI`와 OAuth 클라이언트에 등록한 URI 불일치. 프로토콜·포트·경로까지 정확히 일치해야 한다. 운영은 `https://mfw.worldapex.studio/auth/callback` (9.1 참조) |
| 커스텀 도메인 접속 시 404 / 인증서 오류 | 도메인 매핑이 아직 `Ready`가 아니거나 Porkbun DNS에 파킹 레코드가 남아 있는 경우. 9.1의 4번으로 상태를 확인한다 |
| 로그인이 7일마다 풀림 | OAuth 동의 화면이 테스트 모드. 3.1 참조 |
| 매 로그인마다 동의 화면 반복 | `routes/auth.py`의 `prompt="consent"` 고정 (개선 예정) |
| 보강 진행률이 멈춤 | `TMDB_API_KEY` 미설정이거나 Firestore 권한 부족. 서버 로그 확인 |
| `tmdb_jobs` 문서가 계속 쌓임 | 10.1 TTL 정책 미설정 |
| 로컬에서 1시간 후 API 호출 실패 | Firestore 미구성으로 토큰 갱신 불가. 6.4의 ADC 설정 |
