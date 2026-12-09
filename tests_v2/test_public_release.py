"""Release boundaries: secrets fail closed; archives match exact Git blobs."""
import hashlib
import zipfile

import pytest

from scripts.package_release import validate_release_paths, verify_archive


@pytest.mark.parametrize("path", [
    "db.local.json", "db_v2.local.json", ".env", ".env.production",
    "runs/request.json", "output/personal_resume.txt", "data/raw/sample.csv",
    "data/mind/raw/train/news.tsv", "data/vector_store/snapshot.json",
    "data/knowledge/catalog.jsonl", ".runtime/pgdata/config", ".venv/pyvenv.cfg",
    "data/mind/rec_daily.csv", "eval/v2/results.test.json", "eval/v2/train.json",
    "app/__pycache__/code.pyc", "../outside.txt", "/absolute.txt",
])
def test_private_and_generated_files_cannot_enter_release(path):
    with pytest.raises(RuntimeError, match="private/generated"):
        validate_release_paths([path])


def test_public_fixtures_results_and_license_are_kept():
    validate_release_paths([
        ".env.example", ".github/workflows/ci.yml", "LICENSE", "README.md",
        "data/fixtures/rec_daily.synthetic.csv", "data/mind/LICENSE.source.txt",
        "eval/PUBLIC_RESULTS.json",
    ])


def git_blob(content):
    return hashlib.sha1(b"blob " + str(len(content)).encode() + b"\0" + content).hexdigest()


def test_archive_matches_file_names_and_content(tmp_path):
    content = b"public source\n"
    path = tmp_path / "source.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("README.md", content)
    expected = {"README.md": git_blob(content)}
    assert verify_archive(path, expected) == {"README.md": hashlib.sha256(content).hexdigest()}
    with pytest.raises(RuntimeError, match="bytes differ"):
        verify_archive(path, {"README.md": git_blob(b"changed")})
    with pytest.raises(RuntimeError, match="file list differs"):
        verify_archive(path, {**expected, "missing.py": git_blob(b"")})
