"""Kitty graphics backend implemented through ``kitten icat``."""

from __future__ import annotations

import base64
import fcntl
import math
import os
import secrets
import shutil
import struct
import subprocess
import sys
import termios
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import BinaryIO

from PIL import Image

from .model import TerminalCapabilities

_PLACEHOLDER = "\U0010eeee"
_DIACRITICS = tuple(
    chr(int(code, 16))
    for code in """
0305 030D 030E 0310 0312 033D 033E 033F 0346 034A 034B 034C 0350 0351 0352 0357
035B 0363 0364 0365 0366 0367 0368 0369 036A 036B 036C 036D 036E 036F 0483 0484
0485 0486 0487 0592 0593 0594 0595 0597 0598 0599 059C 059D 059E 059F 05A0 05A1
05A8 05A9 05AB 05AC 05AF 05C4 0610 0611 0612 0613 0614 0615 0616 0617 0657 0658
0659 065A 065B 065D 065E 06D6 06D7 06D8 06D9 06DA 06DB 06DC 06DF 06E0 06E1 06E2
06E4 06E7 06E8 06EB 06EC 0730 0732 0733 0735 0736 073A 073D 073F 0740 0741 0743
0745 0747 0749 074A 07EB 07EC 07ED 07EE 07EF 07F0 07F1 07F3 0816 0817 0818 0819
081B 081C 081D 081E 081F 0820 0821 0822 0823 0825 0826 0827 0829 082A 082B 082C
082D 0951 0953 0954 0F82 0F83 0F86 0F87 135D 135E 135F 17DD 193A 1A17 1A75 1A76
1A77 1A78 1A79 1A7A 1A7B 1A7C 1B6B 1B6D 1B6E 1B6F 1B70 1B71 1B72 1B73 1CD0 1CD1
1CD2 1CDA 1CDB 1CE0 1DC0 1DC1 1DC3 1DC4 1DC5 1DC6 1DC7 1DC8 1DC9 1DCB 1DCC 1DD1
1DD2 1DD3 1DD4 1DD5 1DD6 1DD7 1DD8 1DD9 1DDA 1DDB 1DDC 1DDD 1DDE 1DDF 1DE0 1DE1
1DE2 1DE3 1DE4 1DE5 1DE6 1DFE 20D0 20D1 20D4 20D5 20D6 20D7 20DB 20DC 20E1 20E7
20E9 20F0 2CEF 2CF0 2CF1 2DE0 2DE1 2DE2 2DE3 2DE4 2DE5 2DE6 2DE7 2DE8 2DE9 2DEA
2DEB 2DEC 2DED 2DEE 2DEF 2DF0 2DF1 2DF2 2DF3 2DF4 2DF5 2DF6 2DF7 2DF8 2DF9 2DFA
2DFB 2DFC 2DFD 2DFE 2DFF A66F A67C A67D A6F0 A6F1 A8E0 A8E1 A8E2 A8E3 A8E4 A8E5
""".split()
)
_GRAPHICS_CHUNK_SIZE = 4096


@dataclass(frozen=True)
class UnicodePlaceholder:
    text: str
    red: int
    green: int
    blue: int
    columns: int
    image_id: int


def _find_kitten() -> str | None:
    return shutil.which("kitten")


def _is_kitty_terminal() -> bool:
    """Return whether Kitty identifies itself through its environment."""
    return bool(os.environ.get("KITTY_WINDOW_ID")) or os.environ.get("TERM") == "xterm-kitty"


def _tmux_passthrough_enabled() -> bool:
    if not os.environ.get("TMUX"):
        return True
    for command in (
        ["tmux", "show-options", "-p", "-v", "allow-passthrough"],
        ["tmux", "show-options", "-g", "-v", "allow-passthrough"],
    ):
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        value = result.stdout.strip().lower()
        if result.returncode == 0 and value:
            return value in {"on", "all"}
    return False


class KittyImageBackend:
    """Detect Kitty support and display cached image files."""

    def __init__(
        self,
        *,
        is_tty: bool | None = None,
        output: BinaryIO | None = None,
    ):
        self.is_tty = is_tty
        self.output = output
        self._inline_cache: dict[tuple[Path, int], UnicodePlaceholder] = {}
        # Zellij speaks KGP directly even when it inherited an outer TMUX.
        self.passthrough = "none" if os.environ.get("ZELLIJ") else "detect"

    @classmethod
    def clear_cache(cls):
        cls._detect.cache_clear()

    def capabilities(self) -> TerminalCapabilities:
        is_tty = sys.stdout.isatty() if self.is_tty is None else self.is_tty
        return self._detect(
            is_tty,
            _find_kitten() if is_tty else None,
            self.passthrough,
            _is_kitty_terminal(),
            bool(os.environ.get("TMUX")),
        )

    @staticmethod
    @lru_cache(maxsize=1)
    def _detect(
        is_tty: bool, kitten: str | None, passthrough: str, native_kitty: bool, tmux: bool
    ) -> TerminalCapabilities:
        if not is_tty:
            return TerminalCapabilities(False, False, reason="输出不是交互式终端")

        if not kitten:
            return TerminalCapabilities(True, False, reason="未找到 kitten 命令")

        if passthrough == "detect":
            if tmux and not _tmux_passthrough_enabled():
                return TerminalCapabilities(True, False, reason="tmux allow-passthrough 未开启")
            if native_kitty:
                return TerminalCapabilities(True, True, backend_name="kitty")

        try:
            result = subprocess.run(
                [
                    kitten,
                    "icat",
                    "--detect-support",
                    f"--passthrough={passthrough}",
                    "--detection-timeout=2",
                    "--stdin=no",
                ],
                # icat writes its terminal capability query to stdout.  It must
                # inherit the terminal here; piping stdout makes every real
                # capability probe time out and report unsupported.
                stderr=subprocess.PIPE,
                timeout=3,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            result = None

        if result is not None and result.returncode == 0:
            return TerminalCapabilities(True, True, backend_name="kitty")
        return TerminalCapabilities(True, False, reason="终端不支持 Kitty 图片协议")

    def display(self, path: Path) -> bool:
        if not path.is_file():
            return False
        kitten = _find_kitten()
        if not kitten:
            return False
        try:
            sys.stdout.flush()
            result = subprocess.run(
                [
                    kitten,
                    "icat",
                    "--stdin=no",
                    "--align=left",
                    "--fit=width",
                    "--scale-up=no",
                    f"--passthrough={self.passthrough}",
                    "--transfer-mode=stream",
                    str(path),
                ],
                stderr=subprocess.PIPE,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return result.returncode == 0

    def display_inline(self, path: Path) -> UnicodePlaceholder | None:
        """Upload an image as a one-row virtual placement and return its placeholders."""
        if not path.is_file():
            return None
        try:
            with Image.open(path) as image:
                width, height = image.size
            if width <= 0 or height <= 0:
                return None
            columns = self._inline_columns(width, height)
            cache_key = (path.resolve(), columns)
            cached = self._inline_cache.get(cache_key)
            if cached is not None:
                return cached
            image_id = secrets.randbelow(0xFFFFFFFF) + 1
            payload = base64.standard_b64encode(path.read_bytes())
            self._transmit_virtual_placement(payload, image_id, columns)
        except (OSError, ValueError):
            return None

        red = image_id & 0xFF
        green = (image_id >> 8) & 0xFF
        blue = (image_id >> 16) & 0xFF
        high = (image_id >> 24) & 0xFF
        text = "".join(
            _PLACEHOLDER + _DIACRITICS[0] + _DIACRITICS[column] + _DIACRITICS[high]
            for column in range(columns)
        )
        placeholder = UnicodePlaceholder(text, red, green, blue, columns, image_id)
        self._inline_cache[cache_key] = placeholder
        return placeholder

    def _inline_columns(self, width: int, height: int) -> int:
        cell_width, cell_height = self._cell_size()
        columns = math.ceil((width / height) * (cell_height / cell_width))
        return max(1, min(columns, len(_DIACRITICS)))

    def _cell_size(self) -> tuple[float, float]:
        stream = self.output or getattr(sys.stdout, "buffer", sys.stdout)
        try:
            rows, columns, pixel_width, pixel_height = struct.unpack(
                "HHHH",
                fcntl.ioctl(stream.fileno(), termios.TIOCGWINSZ, b"\0" * 8),
            )
            if rows and columns and pixel_width and pixel_height:
                return pixel_width / columns, pixel_height / rows
        except (AttributeError, OSError, TypeError, ValueError):
            pass
        return 8.0, 16.0

    def _transmit_virtual_placement(self, payload: bytes, image_id: int, columns: int):
        stream = self.output or getattr(sys.stdout, "buffer", sys.stdout)
        chunks = [
            payload[index : index + _GRAPHICS_CHUNK_SIZE]
            for index in range(0, len(payload), _GRAPHICS_CHUNK_SIZE)
        ] or [b""]
        for index, chunk in enumerate(chunks):
            more = int(index < len(chunks) - 1)
            if index == 0:
                control = (
                    f"a=T,f=100,t=d,i={image_id},q=2,U=1,c={columns},r=1,m={more}"
                ).encode()
            else:
                control = f"m={more}".encode()
            command = b"\x1b_G" + control + b";" + chunk + b"\x1b\\"
            if os.environ.get("TMUX"):
                command = b"\x1bPtmux;" + command.replace(b"\x1b", b"\x1b\x1b") + b"\x1b\\"
            stream.write(command)
        stream.flush()
