#!/usr/bin/env python3
"""Check the repo conventions that `claude plugin validate` does not: names agree
across a plugin's directory, plugin.json, main SKILL.md and marketplace entry;
every marketplace source exists and every plugin is listed; versions are semver
and match; each skill's frontmatter name matches its folder; relative links in
SKILL.md resolve; SKILL.md avoids what only Claude Code understands. With
--base REF, also require a version bump in every plugin changed since REF.
Exits 1 and lists every problem found."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MARKETPLACE = ROOT / ".claude-plugin/marketplace.json"
SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")
# Names only Claude Code knows. Plain words like Read or Bash are left out:
# skills use them as English.
CLAUDE_ONLY = re.compile(
    r"\$ARGUMENTS\b|\$\{?CLAUDE_PLUGIN_ROOT\}?|\b(?:AskUserQuestion|TodoWrite|TaskCreate|"
    r"TaskUpdate|ExitPlanMode|EnterPlanMode|NotebookEdit|WebFetch|WebSearch|SlashCommand)\b"
)
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")

problems: list[str] = []


def problem(path: Path, message: str) -> None:
    problems.append(f"{path.relative_to(ROOT)}: {message}")


def load_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError) as error:
        problem(path, f"cannot read: {error}")
        return None


def frontmatter_name(skill: Path) -> str | None:
    text = skill.read_text()
    match = re.match(r"---\n(.*?)\n---\n", text, re.S)
    if not match:
        problem(skill, "no frontmatter block")
        return None
    name = re.search(r"^name:\s*['\"]?([^'\"\n]+?)['\"]?\s*$", match.group(1), re.M)
    if not name:
        problem(skill, "frontmatter has no name")
        return None
    return name.group(1)


def prose(text: str) -> str:
    """Drop fenced and inline code, where links and tool names are examples."""
    text = re.sub(r"^(```|~~~).*?^\1", "", text, flags=re.S | re.M)
    return re.sub(r"`[^`\n]*`", "", text)


def check_skill(skill: Path) -> None:
    name = frontmatter_name(skill)
    if name is not None and name != skill.parent.name:
        problem(skill, f"frontmatter name {name!r} does not match folder {skill.parent.name!r}")
    text = prose(skill.read_text())
    for match in CLAUDE_ONLY.finditer(text):
        problem(skill, f"{match.group(0)} works only in Claude Code (see AGENTS.md)")
    for match in LINK.finditer(text):
        target = match.group(1).split("#")[0]
        if not target or re.match(r"[a-z][a-z0-9+.-]*:", target):
            continue
        if not (skill.parent / target).exists():
            problem(skill, f"link target {match.group(1)!r} does not exist")


def check_plugin(entry: dict) -> None:
    name = entry.get("name")
    source = entry.get("source")
    if not isinstance(source, str) or not source.startswith("./"):
        problem(MARKETPLACE, f"entry {name!r}: source must be a ./ path in this repo")
        return
    plugin = (ROOT / source).resolve()
    if not plugin.is_dir():
        problem(MARKETPLACE, f"entry {name!r}: source {source} does not exist")
        return
    if plugin.name != name:
        problem(MARKETPLACE, f"entry {name!r}: directory is named {plugin.name!r}")

    manifest_path = plugin / ".claude-plugin/plugin.json"
    manifest = load_json(manifest_path)
    if manifest is None:
        return
    if manifest.get("name") != name:
        problem(manifest_path, f"name {manifest.get('name')!r} differs from marketplace entry {name!r}")
    version = manifest.get("version")
    if not isinstance(version, str) or not SEMVER.match(version):
        problem(manifest_path, f"version {version!r} is not semver")
    if entry.get("version") != version:
        problem(MARKETPLACE, f"entry {name!r}: version {entry.get('version')!r} differs from plugin.json {version!r}")

    main_skill = plugin / "skills" / str(name) / "SKILL.md"
    if not main_skill.is_file():
        problem(manifest_path, f"main skill {main_skill.relative_to(ROOT)} is missing")
    for skill in sorted(plugin.glob("skills/*/SKILL.md")):
        check_skill(skill)


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout


def semver_key(version: str) -> tuple[int, ...] | None:
    match = SEMVER.match(version)
    return tuple(int(part) for part in match.groups()) if match else None


def check_bumps(base: str, entries: list[dict]) -> None:
    merge_base = git("merge-base", base, "HEAD").strip()
    for entry in entries:
        source = str(entry.get("source", "")).removeprefix("./")
        if not source or not git("diff", "--name-only", merge_base, "--", source).strip():
            continue
        manifest_path = ROOT / source / ".claude-plugin/plugin.json"
        try:
            old = json.loads(git("show", f"{merge_base}:{source}/.claude-plugin/plugin.json")).get("version")
        except subprocess.CalledProcessError:
            continue  # new plugin: nothing to bump from
        new = (load_json(manifest_path) or {}).get("version")
        old_key, new_key = semver_key(str(old)), semver_key(str(new))
        if old_key and new_key and new_key <= old_key:
            problem(manifest_path, f"plugin changed since {base} but version {new} is not above {old}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", help="git ref to compare against for the version-bump check")
    args = parser.parse_args()

    marketplace = load_json(MARKETPLACE)
    entries = (marketplace or {}).get("plugins", [])
    for entry in entries:
        check_plugin(entry)
    listed = {(ROOT / str(entry.get("source", ""))).resolve() for entry in entries}
    for plugin in sorted((ROOT / "plugins").iterdir()):
        if plugin.is_dir() and plugin.resolve() not in listed:
            problem(plugin, "plugin has no entry in .claude-plugin/marketplace.json")
    if args.base:
        check_bumps(args.base, entries)

    for line in problems:
        print(line, file=sys.stderr)
    if problems:
        print(f"check-plugins: {len(problems)} problem(s)", file=sys.stderr)
        return 1
    print("check-plugins: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
