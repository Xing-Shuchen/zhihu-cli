"""A scrollable answer on the alternate screen, including inline Kitty images."""

from __future__ import annotations

import io
import math
import os
import secrets
import select
import shutil
import subprocess
import sys
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import click
from PIL import Image
from rich.console import Console
from rich.text import Text

from ..display import ZHIHU_THEME
from ..shortcuts import ReaderKeys
from .graphics import GraphicsRenderer
from .kitty import KittyImageBackend
from .renderer import DocumentRenderer


@dataclass
class Picture:
    path: Path
    top: int
    rows: int
    image_id: int


def _pixels(width: int, height: int) -> tuple[int, int]:
    try:
        result = subprocess.run(
            ["kitten", "icat", "--print-window-size"],
            capture_output=True,
            text=True,
            timeout=2,
            check=True,
        )
        x, y = map(int, result.stdout.strip().split("x"))
        if x >= width and y >= height:
            return x, y
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return width * 10, height * 20


class Page(KittyImageBackend):
    """Collect wrapped Rich lines and reserve rows for each image."""

    def __init__(self, width: int, height: int):
        super().__init__(is_tty=True)
        self.width, self.height = width, height
        self.buffer = io.StringIO()
        self.console = Console(
            file=self.buffer, width=width, theme=ZHIHU_THEME, force_terminal=True
        )
        self.lines: list[str] = []
        self.pictures: list[Picture] = []
        self.pixels: tuple[int, int] | None = None

    def flush_text(self):
        self.lines.extend(self.buffer.getvalue().splitlines())
        self.buffer.seek(0)
        self.buffer.truncate()

    def display(self, path: Path) -> bool:
        try:
            with Image.open(path) as image:
                w, h = image.size
        except (OSError, ValueError):
            return False
        if not self.pixels:
            self.pixels = _pixels(self.width, self.height)
        px, py = self.pixels
        rows = max(1, math.ceil(h * min(1, px / w) * self.height / py))
        self.flush_text()
        self.pictures.append(Picture(path, len(self.lines), rows, secrets.randbelow(2**24 - 1) + 1))
        self.lines.extend([""] * rows)
        return True

    def draw_picture(self, picture: Picture, offset: int):
        """Clip to the visible rows so scrolling never covers text or the footer."""
        assert self.pixels
        px, py = self.pixels
        start = max(0, offset - picture.top)
        end = min(picture.rows, offset + self.height - 1 - picture.top)
        y = max(0, picture.top - offset)
        if start >= end:
            return
        data = None
        try:
            if start or end < picture.rows:
                with Image.open(picture.path) as image:
                    scale = max(1, image.width / px) * py / self.height
                    box = (
                        0,
                        round(start * scale),
                        image.width,
                        min(image.height, round(end * scale)),
                    )
                    buf = io.BytesIO()
                    image.crop(box).convert("RGBA").save(buf, "PNG", compress_level=1)
                    data = buf.getvalue()
            subprocess.run(
                [
                    "kitten",
                    "icat",
                    "--align=left",
                    "--transfer-mode=stream",
                    f"--passthrough={self.passthrough}",
                    f"--use-window-size={self.width},{self.height},{px},{py}",
                    f"--image-id={picture.image_id}",
                    f"--place={self.width}x{end - start}@0x{y}",
                    *(["--stdin=yes"] if data else ["--stdin=no", str(picture.path)]),
                ],
                input=data,
                stderr=subprocess.PIPE,
                timeout=10,
                check=True,
            )
        except (ValueError, OSError, subprocess.SubprocessError):
            click.echo(f"\033[{y + 1};1H[图片显示失败]", nl=False, color=True)

    def visible_pictures(self, offset: int):
        for picture in self.pictures:
            if picture.top >= offset + self.height - 1:
                break
            if picture.top + picture.rows > offset:
                yield picture

    def draw(self, offset: int):
        visible = self.lines[offset : offset + self.height - 1]
        text = "".join(f"\033[{i};1H{line}" for i, line in enumerate(visible, 1))
        click.echo("\033[2J" + text, nl=False, color=True)
        for picture in self.visible_pictures(offset):
            self.draw_picture(picture, offset)

    def clear_images(self, offset: int):
        for picture in self.visible_pictures(offset):
            click.echo(f"\033_Ga=d,d=I,i={picture.image_id},q=2\033\\", nl=False, color=True)


def interactive(keys: bool) -> bool:
    return keys and sys.stdin.isatty() and sys.stdout.isatty() and os.getenv("TERM") != "dumb"


@contextmanager
def _keyboard():
    """Keep input unbuffered between frames without flushing queued keystrokes."""
    if os.name == "nt":
        yield click.getchar
        return

    import termios
    import tty

    fd = sys.stdin.fileno()
    original = termios.tcgetattr(fd)

    def receive():
        if not select.select([fd], [], [], 0.25)[0]:
            return None  # Recheck the window dimensions.
        return os.read(fd, 256).decode("utf-8", "replace")

    try:
        tty.setcbreak(fd, termios.TCSANOW)
        yield receive
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, original)


def read_answer(
    answer: dict, answer_id: int | str, render: Callable[[Console, DocumentRenderer], None]
):
    keys = ReaderKeys(answer, answer_id)
    page = None
    previous = None
    last_status = None
    click.echo("\033[?1049h\033[?25l\033[H 正在加载回答…", nl=False, color=True)
    try:
        with _keyboard() as receive:
            while True:
                width, height = shutil.get_terminal_size()
                width, height = max(1, width), max(2, height)
                if not page or (page.width, page.height) != (width, height):
                    if page and previous is not None:
                        page.clear_images(previous)
                    previous = None
                    page = Page(width, height)
                    graphics = GraphicsRenderer(console=page.console, image_backend=page)
                    render(page.console, DocumentRenderer(console=page.console, graphics=graphics))
                    page.flush_text()
                maximum = max(0, len(page.lines) - height + 1)
                keys.offset = min(maximum, keys.offset)
                if previous != keys.offset:
                    if previous is not None:
                        page.clear_images(previous)
                    previous = keys.offset
                    page.draw(previous)
                    last_status = None
                status = Text(f" {keys.hint}    {keys.offset + 1}/{maximum + 1} ")
                status.truncate(width, pad=True)
                if last_status != status.plain:
                    click.echo(
                        f"\033[{height};1H\033[7m{status.plain}\033[0m", nl=False, color=True
                    )
                    last_status = status.plain
                packet = receive()
                if packet is None:
                    continue
                if not packet:
                    break
                packet = packet.replace("\033[A", "k").replace("\033[B", "j")
                for key in packet:
                    if not keys.handle(key, maximum):
                        return
    except (EOFError, KeyboardInterrupt):
        pass
    finally:
        if page and previous is not None:
            page.clear_images(previous)
        click.echo("\033[?25h\033[?1049l", nl=False, color=True)
