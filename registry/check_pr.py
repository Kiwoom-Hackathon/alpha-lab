"""Validate candidate files from Git objects using only the base checkout's code."""

import argparse
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from uuid import UUID

from .pool import PAIR, invalid, read_pair, validate


def git(*args):
    return subprocess.check_output(["git", *args])


def check(base, head, author):
    changed = (
        git("diff", "--no-renames", "--name-only", "-z", base, head)
        .decode()
        .strip("\0")
        .split("\0")
    )

    def metadata(path):
        return path in (
            "alpha_pool/README.md",
            "alpha_pool/schema/strategy.schema.json",
        )

    if not any(p.startswith("alpha_pool/") and not metadata(p) for p in changed):
        return
    invalid(
        git("merge-base", base, head).strip() != git("rev-parse", base).strip(),
        "최신 main과 동기화하세요",
    )
    base_sha = git("rev-parse", base).decode().strip()
    for p in changed:
        parts = p.split("/")
        invalid(
            len(parts) != 3 or parts[0] != "alpha_pool" or parts[2] not in PAIR,
            "등록 PR은 두 파일만 허용",
        )
        invalid(
            str(UUID(parts[1])) != parts[1]
            or git("ls-tree", base, "--", "/".join(parts[:2])),
            "기존 전략 변경 금지",
        )
    with TemporaryDirectory() as temp:
        root = Path(temp)
        listing = git("ls-tree", "-r", "-z", head, "--", "alpha_pool/").split(b"\0")
        for entry in filter(None, listing):
            attr, path = entry.decode().split("\t", 1)
            if metadata(path):
                continue
            _, folder, name = path.split("/")
            mode, kind, oid = attr.split()
            invalid(
                str(UUID(folder)) != folder
                or name not in PAIR
                or mode != "100644"
                or kind != "blob",
                "파일 형식 오류",
            )
            invalid(int(git("cat-file", "-s", oid)) > 1024 * 1024, "파일 크기 초과")
            (root / folder).mkdir(exist_ok=True)
            (root / folder / name).write_bytes(git("cat-file", "blob", oid))
        rows = []
        for folder in root.iterdir():
            meta, series = read_pair(folder)
            if f"alpha_pool/{folder.name}/strategy.json" in changed:
                invalid(meta["pool_commit"] != base_sha, "최신 풀에서 다시 내보내세요")
                invalid(meta["author"].lower() != author.lower(), "PR 작성자 불일치")
            rows.append((meta, series))
        validate(rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for key in ("base", "head", "author"):
        parser.add_argument(key)
    check(**vars(parser.parse_args()))
