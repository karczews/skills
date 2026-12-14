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
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
MARKETPLACE = ROOT / ".claude-plugin/marketplace.json"
# semver.org 2.0.0: no leading zeros, no empty identifiers.
IDENT = r"(?:0|[1-9][0-9]*|[0-9A-Za-z-]*[A-Za-z-][0-9A-Za-z-]*)"
SEMVER = re.compile(
    r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    rf"(?:-({IDENT}(?:\.{IDENT})*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?\Z"
)
# Names only Claude Code knows. Plain words like Read or Bash are left out:
# skills use them as English.
CLAUDE_ONLY = re.compile(
    r"\$ARGUMENTS\b|\$\{?CLAUDE_PLUGIN_ROOT\}?|\b(?:AskUserQuestion|TodoWrite|TaskCreate|"
    r"TaskUpdate|TaskGet|TaskList|TaskStop|ExitPlanMode|EnterPlanMode|NotebookEdit|WebFetch|WebSearch|SlashCommand)\b"
)
REFERENCE = re.compile(r"^ {0,3}\[[^\]\n]+\]:[ \t]*(<[^>\n]*>|\S+)", re.M)
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})[^\n]*\n.*?(?:^ {0,3}\1[`~]*[ \t]*$|\Z)", re.S | re.M)
INLINE_CODE = re.compile(r"(`+)[^`].*?\1", re.S)

problems: list[str] = []


def problem(path: Path, message: str) -> None:
    problems.append(f"{path.relative_to(ROOT)}: {message}")


def load_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as error:
        problem(path, f"cannot read: {error}")
        return None
    if not isinstance(data, dict):
        problem(path, "top level must be a JSON object")
        return None
    return data


def frontmatter_name(skill: Path) -> str | None:
    text = skill.read_text()
    match = re.match(r"---\n(.*?)\n---\n", text, re.S)
    if not match:
        problem(skill, "no frontmatter block")
        return None
    # A quoted scalar, or a plain one that ends at a " #" comment.
    name = re.search(r"""^name:[ \t]*(?:"([^"\n]*)"|'([^'\n]*)'|([^#\n]*?))[ \t]*(?:[ \t]#.*)?$""",
                     match.group(1), re.M)
    value = next((group for group in name.groups() if group is not None), "") if name else ""
    if not value:
        problem(skill, "frontmatter has no name")
        return None
    return value


def prose(text: str) -> str:
    """Drop fenced and inline code, where links are examples."""
    return INLINE_CODE.sub("", FENCE.sub("", text))


def link_targets(text: str) -> list[str]:
    """Destinations of inline links, as CommonMark reads them: <...>, or a run
    without spaces whose parentheses balance. Then reference definitions."""
    targets = []
    for start in (match.end() for match in re.finditer(r"\]\(", text)):
        rest = text[start:].lstrip(" \t")
        if rest.startswith("<"):
            end = rest.find(">")
            if end > 0 and "\n" not in rest[:end]:
                targets.append(rest[1:end])
            continue
        depth, end = 0, 0
        while end < len(rest) and not rest[end].isspace():
            if rest[end] == "(":
                depth += 1
            elif rest[end] == ")":
                if depth == 0:
                    break
                depth -= 1
            end += 1
        if end:
            targets.append(rest[:end])
    for match in REFERENCE.finditer(text):
        target = match.group(1)
        targets.append(target[1:-1] if target.startswith("<") else target)
    return targets


def check_skill(skill: Path) -> None:
    name = frontmatter_name(skill)
    if name is not None and name != skill.parent.name:
        problem(skill, f"frontmatter name {name!r} does not match folder {skill.parent.name!r}")
    text = skill.read_text()
    # Code formatting does not make a tool name portable, so scan all of it.
    for match in CLAUDE_ONLY.finditer(text):
        problem(skill, f"{match.group(0)} works only in Claude Code (see AGENTS.md)")
    for link in link_targets(prose(text)):
        path = unquote(link.split("#")[0].split("?")[0])
        if not path or re.match(r"[A-Za-z][A-Za-z0-9+.-]*:", path):
            continue
        if not (skill.parent / path).exists():
            problem(skill, f"link target {link!r} does not exist")


def check_plugin(entry: dict) -> None:
    name = entry.get("name")
    source = entry.get("source")
    if not isinstance(source, str) or not source.startswith("./"):
        problem(MARKETPLACE, f"entry {name!r}: source must be a ./ path in this repo")
        return
    plugin = (ROOT / source).resolve()
    if plugin.parent != (ROOT / "plugins").resolve():
        problem(MARKETPLACE, f"entry {name!r}: source must be a folder directly under ./plugins")
        return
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


def semver_key(version: str) -> tuple | None:
    """Sort key for semver.org precedence: a prerelease ranks below its release;
    numeric identifiers compare as numbers and rank below alphanumeric ones."""
    match = SEMVER.match(version)
    if not match:
        return None
    major, minor, patch, prerelease = match.groups()
    core = (int(major), int(minor), int(patch))
    if prerelease is None:
        return core + (1, ())
    identifiers = tuple((0, int(part), "") if part.isdigit() else (1, 0, part)
                        for part in prerelease.split("."))
    return core + (0, identifiers)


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
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        problem(MARKETPLACE, "plugins must be a list of objects")
        entries = []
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
