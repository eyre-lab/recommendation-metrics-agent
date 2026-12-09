"""Package exactly a clean Git HEAD; refuse credentials and generated data.

Run after reviewing and committing the public source tree. The ZIP has the same
paths and bytes as HEAD. A SHA256 manifest is written beside it, never injected
into the source archive. No Git initialization, commit or network operation runs.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PRIVATE_DIRECTORIES = {
    ".git", ".venv", "venv", ".runtime", ".deps_validator", "__pycache__",
    ".pytest_cache", "tmp", "runs", "output", "dist", "build",
}
GENERATED_DATA = ("data/raw/", "data/mind/raw/", "data/vector_store/", "data/knowledge/")


def validate_release_paths(paths):
    """Fail rather than silently making the archive differ from Git."""
    for name in paths:
        path = PurePosixPath(name)
        parts = path.parts
        leaf = path.name.lower()
        if (path.is_absolute() or not parts or ".." in parts
                or any(part in PRIVATE_DIRECTORIES or part.endswith(".egg-info") for part in parts)
                or name.startswith(GENERATED_DATA)
                or (name.startswith("data/") and not name.startswith("data/fixtures/") and not name.endswith((".md", "LICENSE.source.txt")))
                or (name.startswith("eval/") and leaf.endswith(".json") and name != "eval/PUBLIC_RESULTS.json")
                or (leaf.startswith("db") and leaf.endswith(".local.json"))
                or (leaf == ".env" or leaf.startswith(".env.")) and leaf != ".env.example"
                or leaf.endswith((".pyc", ".pyo", ".log", ".pid"))):
            raise RuntimeError(f"Remove this private/generated path from Git before release: {name}")


def git_bytes(root, *args):
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True)
    if result.returncode:
        reason = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"Git command failed: {reason}")
    return result.stdout


def head_files(root):
    result = {}
    for entry in git_bytes(root, "ls-tree", "-rz", "HEAD").split(b"\0"):
        if not entry:
            continue
        metadata, _, raw_name = entry.partition(b"\t")
        mode, kind, object_id = metadata.decode("ascii").split()
        name = raw_name.decode("utf-8")
        if mode not in {"100644", "100755"} or kind != "blob":
            raise RuntimeError(f"Release expects regular source files, found mode {mode}: {name}")
        result[name] = object_id
    if not result:
        raise RuntimeError("HEAD contains no source files. Review and commit the public repository first.")
    validate_release_paths(result)
    return result


def verify_archive(path, expected):
    """Check paths and Git blob identity, including export-subst side effects."""
    hashes = {}
    with zipfile.ZipFile(path) as archive:
        entries = [entry for entry in archive.infolist() if not entry.is_dir()]
        names = [entry.filename for entry in entries]
        if len(names) != len(set(names)) or set(names) != set(expected):
            raise RuntimeError("ZIP file list differs from Git HEAD; check export-ignore attributes.")
        validate_release_paths(names)
        if archive.testzip() is not None:
            raise RuntimeError("Release ZIP CRC check failed")
        for entry in entries:
            content = archive.read(entry)
            oid = expected[entry.filename]
            algorithm = "sha256" if len(oid) == 64 else "sha1"
            actual = hashlib.new(algorithm, b"blob " + str(len(content)).encode() + b"\0" + content).hexdigest()
            if actual != oid:
                raise RuntimeError(f"ZIP bytes differ from Git HEAD: {entry.filename}")
            hashes[entry.filename] = hashlib.sha256(content).hexdigest()
    return dict(sorted(hashes.items()))


def package_release(root, output):
    root, output = Path(root).resolve(), Path(output).resolve()
    top = Path(git_bytes(root, "rev-parse", "--show-toplevel").decode("utf-8").strip()).resolve()
    if top != root:
        raise RuntimeError("Run this script from a standalone RecScope Git checkout.")
    if git_bytes(root, "status", "--porcelain", "--untracked-files=all").strip():
        raise RuntimeError("Review and commit all public changes first; release requires a clean Git worktree.")
    expected = head_files(root)
    commit = git_bytes(root, "rev-parse", "HEAD").decode("ascii").strip()
    if output == root or output in (root / name for name in expected):
        raise RuntimeError("Release output must not overwrite a source file.")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="recscope-release-") as temporary:
        staged = Path(temporary) / "source.zip"
        git_bytes(root, "archive", "--format=zip", f"--output={staged}", "HEAD")
        hashes = verify_archive(staged, expected)
        archive_bytes = staged.read_bytes()
    output.write_bytes(archive_bytes)
    manifest = {"commit": commit, "archive_sha256": hashlib.sha256(archive_bytes).hexdigest(),
                "files": hashes, "policy": "Exact paths and bytes of clean Git HEAD; no bundled runtime or raw data."}
    manifest_path = output.with_suffix(".manifest.json")
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return output, manifest_path, len(hashes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist/recscope-source.zip")
    args = parser.parse_args()
    try:
        archive, manifest, count = package_release(ROOT, args.output)
    except (RuntimeError, OSError) as exc:
        parser.exit(1, f"Release stopped: {exc}\n")
    print(f"Verified {count} files from Git HEAD: {archive}\nSHA256 manifest: {manifest}")


if __name__ == "__main__":
    main()
