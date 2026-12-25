#!/usr/bin/env python3
"""Check the text-only Skill submission constraints using only the standard library."""

from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
import re
import sys


ALLOWED_SUFFIXES = {".md", ".py", ".json", ".yaml", ".yml", ".txt", ".csv", ".toml", ".xml"}
SECRET_PATTERNS = [
    re.compile(r"asp_[A-Za-z0-9]{20,}"),
    re.compile(r"PLAYGROUND_TOKEN\s*=", re.I),
    re.compile(r"BOHR_ACCESS_KEY\s*=", re.I),
]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    errors: list[str] = []
    warnings: list[str] = []
    files = [p for p in root.rglob("*") if p.is_file() or p.is_symlink()]
    if not (root / "SKILL.md").is_file():
        errors.append("root SKILL.md is missing")
    if not (root / "SUBMISSION.md").is_file():
        errors.append("root SUBMISSION.md is missing")
    if len(files) > 50:
        errors.append(f"file count {len(files)} exceeds 50")
    total = 0
    for path in files:
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            errors.append(f"symlink forbidden: {relative}")
            continue
        size = path.stat().st_size
        total += size
        if size > 500 * 1024:
            errors.append(f"file exceeds 500KB: {relative}")
        if path.suffix.lower() not in ALLOWED_SUFFIXES:
            errors.append(f"non-text or unapproved suffix: {relative}")
        data = path.read_bytes()
        if b"\x00" in data:
            errors.append(f"binary NUL byte: {relative}")
            continue
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as error:
            errors.append(f"not UTF-8: {relative}: {error}")
            continue
        if any(pattern.search(text) for pattern in SECRET_PATTERNS):
            errors.append(f"credential-like content: {relative}; value not reported")
        author_path_pattern = re.compile(r"[A-Za-z]:\\(?![0-9abfnrtvxsd])" + "|" + "/" + "(?:Users|home)/", re.I)
        if author_path_pattern.search(text):
            errors.append(f"author-machine absolute path: {relative}")
        if path.suffix == ".py":
            try:
                ast.parse(text, filename=relative)
            except SyntaxError as error:
                errors.append(f"Python syntax: {relative}: {error}")
        if path.suffix == ".json":
            try:
                json.loads(text)
            except json.JSONDecodeError as error:
                errors.append(f"JSON syntax: {relative}: {error}")
    if total > 2 * 1024 * 1024:
        errors.append(f"total size {total} exceeds 2MB")

    skill_path = root / "SKILL.md"
    if skill_path.is_file():
        text = skill_path.read_text(encoding="utf-8")
        match = re.match(r"^---\n(.*?)\n---\n", text, re.S)
        if not match:
            errors.append("SKILL.md has no valid frontmatter delimiters")
        else:
            keys = []
            values = {}
            for line in match.group(1).splitlines():
                if re.match(r"^[A-Za-z_][A-Za-z0-9_-]*:", line):
                    key, value = line.split(":", 1)
                    keys.append(key)
                    values[key] = value.strip()
            if set(keys) != {"name", "description"} or len(keys) != 2:
                errors.append(f"frontmatter must contain only name and description; found {keys}")
            if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", values.get("name", "")) or len(values.get("name", "")) >= 64:
                errors.append("frontmatter name is not lowercase kebab-case under 64 characters")
            if not values.get("description"):
                errors.append("description is empty")
        for reference in sorted(set(re.findall(r"`((?:scripts|references|assets)/[^`]+)`", text))):
            if any(char in reference for char in "*$"):
                continue
            if not (root / reference).exists():
                errors.append(f"referenced resource missing: {reference}")
    submission = root / "SUBMISSION.md"
    if submission.is_file():
        text = submission.read_text(encoding="utf-8")
        for heading in ("好任务", "好作品", "好效果"):
            if heading not in text:
                errors.append(f"SUBMISSION.md missing section: {heading}")
    github = root / "GITHUB_URL.txt"
    if github.exists():
        first = github.read_text(encoding="utf-8").splitlines()[0:1]
        if not first or not re.match(r"^https://github\.com/[^\s]+", first[0]):
            warnings.append("GITHUB_URL.txt has no valid public GitHub URL on its first line")
    report = {
        "root": str(root), "file_count": len(files), "total_bytes": total,
        "errors": errors, "warnings": warnings,
        "status": "passed" if not errors else "failed",
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
