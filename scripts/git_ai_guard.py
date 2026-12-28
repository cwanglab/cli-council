# Copyright (c) 2026 wanglab @ Heriot-Watt (Heriot-Watt University)
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
# Original repository: https://github.com/cwanglab/cli-council

"""Remove assistant credits before commit. Reject them in published Git objects."""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import subprocess
import sys
import unicodedata


# Only match identities and explicit attribution lines. Discussion of the CLIs
# in a subject, code, documentation or a human trailer is normal in this repo.
TOOLS = (
    r"claude|anthropic|codex|open[- ]?ai|chatgpt|gpt[- ]?[345]|gemini|google[- ]?ai|"
    r"kimi|moonshot(?:ai)?|(?:github[- ]?)?copilot|cursor(?:agent)?|devin|aider|"
    r"windsurf|codeium|amazon[- ]?q|qwen|deepseek|grok|opencode|cline|roo[- ]?code|"
    r"ai[- ]?(?:assistant|agent|bot|pair[- ]?programmer)"
)
TOOL = re.compile(rf"\b(?:{TOOLS})\b", re.I)
BOT_NAME = re.compile(
    rf"(?:{TOOLS})(?:code|cli|bot|agent)?(?:[- ._()]+(?:{TOOLS}|code|ai|bot|agent|cli|"
    r"assist(?:ant)?|coding|opus|sonnet|haiku|fable|pro|flash|model|auto|[kv]?\d+))*"
    r"\)?(?:\s*\[bot\])?", re.I)
BOT_ADDRESS = re.compile(
    rf"(?:^|\+)(?:{TOOLS})(?:[-_.]?(?:code|cli|agent|bot|ai)|\[bot\])*@"
    r"|@(?:[\w-]+\.)*(?:anthropic\.com|claude\.ai|openai\.com|cursor\.(?:com|sh)|"
    r"copilot\.github\.com|gemini\.google\.com|kimi\.com|moonshot\.(?:cn|ai)|devin\.ai)$", re.I)
CREDIT = re.compile(
    r"(?:ai[- ])?(?:(?:co[- ]?)?author(?:ed)?|signed[- ]off|assisted|reviewed|written|"
    r"created|implemented|developed|committed|suggested|paired|generated)[- ]by\s*:\s*(.*)", re.I)
GENERATED = re.compile(
    r"(?:(?:code|ai)[- ])?(?:generated|created|written|built|implemented|developed|assisted|"
    r"powered|co[- ]?authored)[- ]+(?:with|using|by|via)[:\s]+(.+)", re.I)
SESSION = re.compile(rf"(?:{TOOLS})(?:[- ]code)?[- _]session(?:[- _]id)?\s*[:=]", re.I)


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", "--no-replace-objects", *args])


def bot(identity: str) -> bool:
    name, _, rest = unicodedata.normalize("NFKC", identity).partition("<")
    address = rest.partition(">")[0].strip()
    return bool(BOT_NAME.fullmatch(name.strip()) or BOT_ADDRESS.search(address or name.strip()))


def credit(line: str) -> bool:
    text = unicodedata.normalize("NFKC", line).lstrip(" \t#/*>-+🤖\ufe0f\ufeff")
    text = text.removeprefix("<!--").strip().removesuffix("-->").removesuffix("*/").strip()
    if SESSION.match(text):
        return True
    match = CREDIT.fullmatch(text)
    if match and bot(match[1]):
        return True
    match = GENERATED.fullmatch(text)
    return bool(match and TOOL.search(match[1]))


def clean(path: Path) -> None:
    for role in ("AUTHOR", "COMMITTER"):
        if bot(git("var", f"GIT_{role}_IDENT").decode(errors="replace")):
            raise SystemExit(f"AI {role.lower()} identity rejected. Set a human or project identity.")
    raw = path.read_bytes()
    kept = b"".join(line for line in raw.splitlines(keepends=True)
                    if not credit(line.decode(errors="replace")))
    if kept != raw:
        path.write_bytes(kept)


def check_object(kind: bytes, raw: bytes, label: str) -> None:
    if kind in (b"commit", b"tag"):
        headers, _, raw = raw.partition(b"\n\n")
        for line in headers.splitlines():
            role, _, value = line.partition(b" ")
            if role in (b"author", b"committer", b"tagger") and bot(value.decode(errors="replace")):
                raise SystemExit(f"AI {role.decode()} identity in {label}")
    elif kind != b"blob" or b"\0" in raw[:8192]:
        return
    for number, line in enumerate(raw.decode(errors="replace").splitlines(), 1):
        if credit(line):
            raise SystemExit(f"AI attribution in {label} at line {number}")


def check(tips: list[str]) -> None:
    # Inspect immutable objects, including intermediate commits and removed
    # files. Walk new and force-pushed refs even when the old tip is unavailable.
    objects = git("rev-list", "--objects", *tips, "--").splitlines()
    with subprocess.Popen(["git", "--no-replace-objects", "cat-file", "--batch"],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as batch:
        for entry in objects:
            oid = entry.split(b" ", 1)[0]
            batch.stdin.write(oid + b"\n")
            batch.stdin.flush()
            _, kind, size = batch.stdout.readline().split()
            raw = batch.stdout.read(int(size))
            if batch.stdout.read(1) != b"\n":
                raise SystemExit("Incomplete Git object")
            check_object(kind, raw, entry.decode(errors="replace"))
        batch.stdin.close()
        if batch.wait():
            raise SystemExit("Git object inspection failed")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("clean").add_argument("message", type=Path)
    commands.add_parser("check").add_argument("revision", nargs="?", default="HEAD")
    commands.add_parser("pre-push")
    args = parser.parse_args()
    if args.action == "clean":
        clean(args.message)
    elif args.action == "check":
        check([git("rev-parse", "--verify", "--end-of-options", args.revision).decode().strip()])
    else:
        tips = []
        for update in sys.stdin:
            _, oid, _, _ = update.split()
            if not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", oid):
                raise SystemExit("Invalid pre-push object ID")
            if int(oid, 16):  # deleted refs have no local tip
                tips.append(oid)
        if tips:
            check(tips)


if __name__ == "__main__":
    main()
