"""M7: 정책 이전 버전 스냅샷이 운영 이미지에 포함되는지 확인한다.

`gcloud run deploy --source .` 는 `.gcloudignore` 로 업로드 대상을 거르고,
Cloud Build 의 Docker 빌드는 `.dockerignore` 로 다시 거른다. 예전 위치
`docs/legal/history/` 는 두 파일의 `docs/` 규칙에 걸려 라이브
`/privacy/history/<slug>` 가 404 였다(리뷰 2026-11-28 §3.1).

두 무시 파일의 규칙을 gitignore/dockerignore 방식으로 해석해, 스냅샷 경로와
그 상위 디렉터리 어느 것도 제외되지 않는지 본다. 예외(`!`) 규칙에 기대지
않는다 — 상위 디렉터리가 제외되면 gitignore 계열은 하위 파일을 되살릴 수
없기 때문이다.
"""
from fnmatch import fnmatch
from pathlib import Path

import pytest

import services.policy_history as ph

ROOT = Path(__file__).resolve().parent.parent
IGNORE_FILES = (".gcloudignore", ".dockerignore")


def _patterns(name):
    lines = (ROOT / name).read_text(encoding="utf-8").splitlines()
    return [ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith("#")]


def _ignored(rel_path: str, patterns) -> list[str]:
    """rel_path 나 그 상위 경로를 제외하는 (예외가 아닌) 규칙 목록."""
    parts = rel_path.split("/")
    prefixes = ["/".join(parts[: i + 1]) for i in range(len(parts))]
    hits = []
    for pat in patterns:
        if pat.startswith("!") or pat.startswith("#!include"):
            continue
        p = pat.rstrip("/").lstrip("/")
        for prefix in prefixes:
            name = prefix.rsplit("/", 1)[-1]
            if fnmatch(prefix, p) or ("/" not in p and fnmatch(name, p)):
                hits.append(pat)
    return hits


def _snapshot_files():
    return sorted(
        p.relative_to(ROOT).as_posix() for p in ph.HISTORY_ROOT.rglob("*.html")
    )


def test_history_root_is_repo_level_legal_history():
    assert ph.HISTORY_ROOT == ROOT / "legal_history"
    assert ph.HISTORY_ROOT.is_dir()


def test_snapshots_exist_for_both_documents():
    files = _snapshot_files()
    assert any(f.startswith("legal_history/privacy/") for f in files)
    assert any(f.startswith("legal_history/terms/") for f in files)


@pytest.mark.parametrize("ignore_file", IGNORE_FILES)
def test_snapshots_are_not_excluded_from_deploy(ignore_file):
    patterns = _patterns(ignore_file)
    for rel in _snapshot_files():
        assert not _ignored(rel, patterns), (
            f"{ignore_file} 가 {rel} 를 배포에서 제외한다: {_ignored(rel, patterns)}"
        )


@pytest.mark.parametrize("ignore_file", IGNORE_FILES)
def test_old_location_would_have_been_excluded(ignore_file):
    """검사기 자체가 예전 결함(docs/ 제외)을 잡아내는지 확인한다."""
    assert _ignored("docs/legal/history/privacy/2026-08-20.html", _patterns(ignore_file))


def test_dockerfile_copies_whole_context():
    assert "COPY . ." in (ROOT / "Dockerfile").read_text(encoding="utf-8")
