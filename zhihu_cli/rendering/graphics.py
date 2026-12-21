"""Render semantic document blocks with Rich and Kitty graphics."""

from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import replace

from rich import box
from rich.console import Console
from rich.markup import escape as rich_escape
from rich.padding import Padding
from rich.panel import Panel
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

from .kitty import KittyImageBackend, UnicodePlaceholder
from .media_fetcher import MediaFetcher, is_trusted_image_url
from .model import (
    Block,
    BlockquoteBlock,
    CodeBlock,
    FormulaBlock,
    HeadingBlock,
    HorizontalRule,
    ImageBlock,
    InlineFormulaSegment,
    ListBlock,
    ParagraphBlock,
    RenderOptions,
    TableBlock,
    TextSegment,
)


class GraphicsRenderer:
    """Render an ordered sequence of document blocks."""

    def __init__(
        self,
        *,
        console: Console | None = None,
        media_fetcher: MediaFetcher | None = None,
        image_backend: KittyImageBackend | None = None,
    ):
        self.console = console or Console()
        self.media_fetcher = media_fetcher
        self.image_backend = image_backend
        self._warned_backend = False
        self._requires_truecolor = False

    def render(self, blocks: Iterable[Block], options: RenderOptions):
        for block in blocks:
            self._render_block(block, options)

    def _render_block(self, block: Block, options: RenderOptions):
        if isinstance(block, ParagraphBlock):
            self._print(self._segments_text(block.segments, options), options)
        elif isinstance(block, HeadingBlock):
            text = self._segments_text(block.segments, options)
            text.stylize("bold")
            self._print(text, options)
        elif isinstance(block, CodeBlock):
            renderable = Syntax(
                block.code,
                block.language or "text",
                theme="monokai",
                line_numbers=False,
                word_wrap=True,
            )
            self._print(renderable, options)
        elif isinstance(block, BlockquoteBlock):
            self._render_container(block.blocks, options, quote=True)
        elif isinstance(block, ListBlock):
            for index, item in enumerate(block.items, 1):
                prefix = f"{index}. " if block.ordered else "• "
                self._render_container(item, options, prefix=prefix)
        elif isinstance(block, TableBlock):
            self._print(self._rich_table(block), options)
        elif isinstance(block, HorizontalRule):
            self._print(Text("─" * 50, style="dim"), options)
        elif isinstance(block, FormulaBlock):
            self._render_formula(block, options)
        elif isinstance(block, ImageBlock):
            self._render_image(block, options)

    def _render_formula(self, block: FormulaBlock, options: RenderOptions):
        if options.formula == "off":
            return
        if options.media == "off":
            self._print(Text(block.tex, style="italic"), options)
            return

        backend = self.image_backend or KittyImageBackend(is_tty=options.is_tty)
        self.image_backend = backend
        if options.media != "on":
            capabilities = backend.capabilities()
            if not capabilities.supports_images:
                self._print(Text(block.tex, style="italic"), options)
                return

        fetcher = self.media_fetcher or MediaFetcher()
        self.media_fetcher = fetcher
        path = fetcher.render_formula(block.tex, theme=self._formula_theme())
        if path is None or not backend.display(path):
            self._print(Text(block.tex, style="italic"), options)

    @staticmethod
    def _formula_theme() -> str:
        """Infer a readable formula theme, defaulting to dark terminals."""
        colorfgbg = os.environ.get("COLORFGBG", "")
        try:
            background = int(colorfgbg.rsplit(";", 1)[-1])
        except ValueError:
            return "dark"
        return "light" if 7 <= background <= 15 else "dark"

    def _render_image(self, block: ImageBlock, options: RenderOptions):
        if not is_trusted_image_url(block.url):
            self._print(
                Text(f"第三方图片，出于安全考虑未加载：{block.url}", style="yellow"),
                options,
            )
            return

        if options.media == "off":
            self._print(self._image_fallback(block), options)
            return

        backend = self.image_backend or KittyImageBackend(is_tty=options.is_tty)
        self.image_backend = backend
        if options.media != "on":
            capabilities = backend.capabilities()
            if not capabilities.supports_images:
                if capabilities.is_tty and not self._warned_backend:
                    reason = capabilities.reason or "终端不支持图片"
                    self.console.print(
                        f"[warning]![/warning] {rich_escape(reason)}，已使用文本回退"
                    )
                    self._warned_backend = True
                self._print(self._image_fallback(block), options)
                return

        fetcher = self.media_fetcher or MediaFetcher()
        self.media_fetcher = fetcher
        path = fetcher.fetch_image(block.url)
        if path is None:
            reason = fetcher.last_error or "图片加载失败"
            self._print(Text(f"{reason}：{block.url}", style="yellow"), options)
            return

        if not backend.display(path):
            if not self._warned_backend:
                self.console.print("[warning]![/warning] Kitty 图片显示失败，已使用文本回退")
                self._warned_backend = True
            self._print(self._image_fallback(block), options)
            return

        if block.caption:
            self._print(Text(block.caption, style="dim italic"), options)

    @staticmethod
    def _image_fallback(block: ImageBlock) -> Text:
        label = block.alt or block.caption or "图片"
        return Text(f"[图片：{label}] {block.url}")

    def _segments_text(self, segments, options: RenderOptions) -> Text:
        result = Text()
        for segment in segments:
            if isinstance(segment, TextSegment):
                result.append(Text.from_markup(segment.text))
            elif isinstance(segment, InlineFormulaSegment) and options.formula == "text":
                result.append(self._inline_formula_text(segment.tex, options))
        return result

    def _inline_formula_text(self, tex: str, options: RenderOptions) -> Text:
        fallback = Text(f"${tex}$", style="italic")
        if options.media == "off":
            return fallback

        backend = self.image_backend or KittyImageBackend(is_tty=options.is_tty)
        self.image_backend = backend
        if options.media != "on" and not backend.capabilities().supports_images:
            return fallback

        fetcher = self.media_fetcher or MediaFetcher()
        self.media_fetcher = fetcher
        path = fetcher.render_formula(tex, theme=self._formula_theme())
        if path is None:
            return fallback
        placeholder = backend.display_inline(path)
        if not isinstance(placeholder, UnicodePlaceholder):
            return fallback
        color = f"rgb({placeholder.red},{placeholder.green},{placeholder.blue})"
        # The foreground color is protocol data: it carries the low 24 bits of
        # the Kitty image ID. It must survive NO_COLOR and Rich color downgrade.
        self._requires_truecolor = True
        return Text(placeholder.text, style=color)

    def _render_container(
        self,
        blocks: Iterable[Block],
        options: RenderOptions,
        *,
        prefix: str = "",
        quote: bool = False,
    ):
        # A Rich panel cannot contain terminal graphics. Flush text runs before
        # emitting an image or nested container, then resume at the same indent.
        nested = replace(options, indent=options.indent + " " * (len(prefix) or 2))
        text = Text(prefix)

        def flush():
            if not text:
                return
            if quote:
                self._print(Panel(text, border_style="dim", padding=(1, 2)), options)
            else:
                self._print(text, options)

        for block in blocks:
            if isinstance(block, (ParagraphBlock, HeadingBlock)):
                if text.plain != prefix:
                    text.append("\n")
                text.append(self._segments_text(block.segments, options))
            else:
                flush()
                self._render_block(block, nested)
                if not quote:
                    options = nested
                text = Text()
                prefix = ""
        flush()

    @staticmethod
    def _rich_table(block: TableBlock) -> Table:
        table = Table(
            show_header=bool(block.headers),
            header_style="bold cyan",
            box=box.ROUNDED,
            padding=(0, 1),
        )
        column_count = max(
            [len(block.headers), *(len(row) for row in block.rows)],
            default=0,
        )
        for index in range(column_count):
            heading = block.headers[index] if index < len(block.headers) else ""
            table.add_column(Text(heading))
        for row in block.rows:
            padded = (*row, *("" for _ in range(column_count - len(row))))
            table.add_row(*(Text(cell) for cell in padded))
        return table

    def _print(self, renderable, options: RenderOptions):
        if options.indent:
            renderable = Padding(renderable, (0, 0, 0, len(options.indent)))
        console = self.console
        if self._requires_truecolor:
            protocol_environ = {
                **os.environ,
                "TERM": "xterm-kitty",
            }
            protocol_environ.pop("NO_COLOR", None)
            console = Console(
                file=self.console.file,
                width=self.console.width,
                force_terminal=True,
                color_system="truecolor",
                no_color=False,
                _environ=protocol_environ,
            )
        try:
            console.print(renderable, highlight=False)
        finally:
            self._requires_truecolor = False
