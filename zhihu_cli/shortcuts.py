"""Keyboard state and clipboard for the answer reader."""

from __future__ import annotations

import base64
import os
import re
import subprocess
import sys

import click


def _copy_id(value: str) -> bool:
    """Prefer a local clipboard. OSC 52 has no success acknowledgement."""
    commands = []
    if not os.environ.get("SSH_CONNECTION"):
        if sys.platform == "darwin":
            commands.append(["pbcopy"])
        if os.environ.get("WAYLAND_DISPLAY"):
            commands.append(["wl-copy"])
        if os.environ.get("DISPLAY"):
            commands.extend([["xclip", "-selection", "clipboard"], ["xsel", "-ib"]])
    for command in commands:
        try:
            result = subprocess.run(
                command,
                input=value.encode("ascii"),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0:
            return True

    encoded = base64.b64encode(value.encode("ascii")).decode("ascii")
    click.echo(f"\033]52;c;{encoded}\a", nl=False, color=True)
    return False


class ReaderKeys:
    def __init__(self, answer: dict, answer_id: int | str):
        self.ids = {
            "a": ("回答", answer.get("id") or answer_id),
            "u": ("作者", (answer.get("author") or {}).get("id")),
            "q": ("问题", (answer.get("question") or {}).get("id")),
        }
        self.offset = 0
        self.copying = False
        self.message = ""

    @property
    def hint(self) -> str:
        if self.copying:
            return "复制 ID   a 回答   u 作者   q 问题   Esc 取消"
        return self.message or "j ↓   k ↑   c 复制 ID   q 退出"

    def handle(self, key: str, maximum: int) -> bool:
        """Return False to leave the reader. Copy is a two-key command."""
        self.message = ""
        key = key.lower()
        if key in ("\x03", "\x04"):
            return False
        if self.copying:
            self.copying = False
            if key in self.ids:
                label, value = self.ids[key]
                if not value or not re.fullmatch(r"[a-zA-Z0-9_-]+", str(value)):
                    self.message = f"没有可复制的{label} ID"
                elif _copy_id(str(value)):
                    self.message = f"已复制{label} ID  {value}"
                else:
                    self.message = f"已请求终端复制{label} ID  {value}"
        elif key == "c":
            self.copying = True
        elif key == "j":
            self.offset = min(maximum, self.offset + 1)
        elif key == "k":
            self.offset = max(0, self.offset - 1)
        elif key in ("q", "\r", "\n", "\x1b"):
            return False
        return True
