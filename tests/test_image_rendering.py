"""Contract tests for safe Kitty image rendering."""

from __future__ import annotations

import io
from pathlib import Path
from unittest.mock import MagicMock, patch

from click.testing import CliRunner
from PIL import Image
from rich.console import Console

from zhihu_cli.commands.content import answer, feeds, pick
from zhihu_cli.rendering.graphics import GraphicsRenderer
from zhihu_cli.rendering.html_parser import HtmlParser
from zhihu_cli.rendering.kitty import KittyImageBackend, UnicodePlaceholder
from zhihu_cli.rendering.media_fetcher import MediaFetcher, is_trusted_image_url
from zhihu_cli.rendering.model import (
    FormulaBlock,
    ImageBlock,
    InlineFormulaSegment,
    ParagraphBlock,
    RenderOptions,
    TerminalCapabilities,
    TextSegment,
)


def test_parser_preserves_text_image_text_order():
    document = HtmlParser().parse(
        '<p>before<img src="https://pic.zhimg.com/photo.jpg" alt="photo">after</p>'
    )

    assert len(document.blocks) == 3
    assert isinstance(document.blocks[0], ParagraphBlock)
    assert isinstance(document.blocks[1], ImageBlock)
    assert isinstance(document.blocks[2], ParagraphBlock)
    assert "before" in document.blocks[0].segments[0].text
    assert "after" in document.blocks[2].segments[0].text


def test_parser_promotes_image_wrapped_in_a_link():
    document = HtmlParser().parse(
        '<p><a href="https://www.zhihu.com/photo">'
        '<img src="https://pic.zhimg.com/wrapped.jpg" alt="wrapped"></a></p>'
    )

    assert document.blocks == [ImageBlock(url="https://pic.zhimg.com/wrapped.jpg", alt="wrapped")]


def test_parser_uses_data_actualsrc_before_src():
    document = HtmlParser().parse(
        '<img src="https://pic.zhimg.com/thumb.jpg" '
        'data-actualsrc="https://pic.zhimg.com/original.jpg">'
    )

    assert document.blocks == [ImageBlock(url="https://pic.zhimg.com/original.jpg")]


def test_parser_uses_last_srcset_candidate():
    document = HtmlParser().parse(
        '<img src="https://pic.zhimg.com/fallback.jpg" srcset="https://pic.zhimg.com/small.jpg 1x, '
        'https://pic.zhimg.com/large.jpg 2x">'
    )

    assert document.blocks == [ImageBlock(url="https://pic.zhimg.com/large.jpg")]


def test_parser_deduplicates_figure_noscript_fallback():
    document = HtmlParser().parse(
        "<figure>"
        '<noscript><img data-original="https://pic.zhimg.com/photo.jpg"></noscript>'
        '<img class="lazy" data-original="https://pic.zhimg.com/photo.jpg">'
        "</figure>"
    )

    assert document.blocks == [ImageBlock(url="https://pic.zhimg.com/photo.jpg")]


def test_parser_preserves_noscript_only_figure():
    document = HtmlParser().parse(
        '<figure><noscript><img src="https://pic.zhimg.com/fallback.jpg"></noscript></figure>'
    )

    assert document.blocks == [ImageBlock(url="https://pic.zhimg.com/fallback.jpg")]


def test_trusted_url_matching_rejects_spoofed_domains():
    assert is_trusted_image_url("https://pic.zhimg.com/image.jpg")
    assert is_trusted_image_url("https://www.zhihu.com/image.jpg")
    assert not is_trusted_image_url("https://evil-zhimg.com/image.jpg")
    assert not is_trusted_image_url("https://zhimg.com.attacker.test/image.jpg")
    assert not is_trusted_image_url("http://pic.zhimg.com/image.jpg")


def test_third_party_image_is_not_fetched():
    output = io.StringIO()
    console = Console(file=output, width=80, color_system=None)
    fetcher = MagicMock()
    backend = MagicMock()
    renderer = GraphicsRenderer(
        console=console,
        media_fetcher=fetcher,
        image_backend=backend,
    )

    renderer.render(
        [ImageBlock(url="https://images.example.com/tracker.gif")],
        RenderOptions(media="auto", is_tty=True),
    )

    fetcher.fetch_image.assert_not_called()
    backend.capabilities.assert_not_called()
    assert "第三方图片，出于安全考虑未加载" in output.getvalue()


def test_media_off_does_not_probe_kitty():
    output = io.StringIO()
    backend = MagicMock()
    renderer = GraphicsRenderer(
        console=Console(file=output, width=80, color_system=None),
        image_backend=backend,
    )

    renderer.render(
        [ImageBlock(url="https://pic.zhimg.com/photo.jpg", alt="Photo")],
        RenderOptions(media="off", is_tty=True),
    )

    backend.capabilities.assert_not_called()
    assert "Photo" in output.getvalue()


def test_media_on_bypasses_capability_probe(tmp_path: Path):
    image_path = tmp_path / "photo.jpg"
    image_path.write_bytes(b"image")
    output = io.StringIO()
    backend = MagicMock()
    backend.display.return_value = True
    fetcher = MagicMock()
    fetcher.fetch_image.return_value = image_path
    renderer = GraphicsRenderer(
        console=Console(file=output, width=80, color_system=None),
        media_fetcher=fetcher,
        image_backend=backend,
    )

    renderer.render(
        [ImageBlock(url="https://pic.zhimg.com/photo.jpg", alt="Photo")],
        RenderOptions(media="on", is_tty=True),
    )

    backend.capabilities.assert_not_called()
    backend.display.assert_called_once_with(image_path)


def test_formula_is_rendered_as_cached_png(tmp_path: Path):
    fetcher = MediaFetcher(cache_dir=tmp_path / "media")

    first = fetcher.render_formula(r"x=\frac{-b\pm\sqrt{b^2-4ac}}{2a}", theme="dark")
    second = fetcher.render_formula(r"x=\frac{-b\pm\sqrt{b^2-4ac}}{2a}", theme="dark")

    assert first is not None
    assert first == second
    assert first.suffix == ".png"
    assert first.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")

    with Image.open(first).convert("RGBA") as rendered:
        alpha = rendered.getchannel("A")
        assert alpha.getextrema() == (0, 255)
        assert rendered.getpixel((rendered.width // 2, 0))[3] == 0
        assert not any(
            red > 245 and green > 245 and blue > 245 and opacity == 255
            for red, green, blue, opacity in rendered.get_flattened_data()
        )


def test_formula_uses_times_new_roman_font(tmp_path: Path):
    fetcher = MediaFetcher(cache_dir=tmp_path / "media")
    observed = {}

    def inspect_mathtext_config(*args, **kwargs):
        from matplotlib import rcParams

        observed["fontset"] = rcParams["mathtext.fontset"]
        observed["roman"] = rcParams["mathtext.rm"]
        raise RuntimeError("stop after inspecting arguments")

    with patch("matplotlib.mathtext.math_to_image") as math_to_image:
        math_to_image.side_effect = inspect_mathtext_config
        assert fetcher.render_formula(r"E=mc^2") is None

    font = math_to_image.call_args.kwargs["prop"]
    assert font.get_family() == ["Times New Roman"]
    assert font.get_math_fontfamily() == "custom"
    assert observed == {"fontset": "custom", "roman": "Times New Roman"}


def test_invalid_formula_reports_failure(tmp_path: Path):
    fetcher = MediaFetcher(cache_dir=tmp_path / "media")

    assert fetcher.render_formula(r"\not-a-real-command{", theme="dark") is None
    assert fetcher.last_error == "公式渲染失败"


def test_block_formula_uses_kitty_backend(tmp_path: Path):
    formula_path = tmp_path / "formula.png"
    formula_path.write_bytes(b"png")
    output = io.StringIO()
    backend = MagicMock()
    backend.capabilities.return_value = TerminalCapabilities(
        is_tty=True,
        supports_images=True,
        backend_name="kitty",
    )
    backend.display.return_value = True
    fetcher = MagicMock()
    fetcher.render_formula.return_value = formula_path
    renderer = GraphicsRenderer(
        console=Console(file=output, width=80, color_system=None),
        media_fetcher=fetcher,
        image_backend=backend,
    )

    renderer.render(
        [FormulaBlock(tex=r"E=mc^2")],
        RenderOptions(media="auto", formula="text", is_tty=True),
    )

    fetcher.render_formula.assert_called_once_with(r"E=mc^2", theme="dark")
    backend.display.assert_called_once_with(formula_path)
    assert "E=mc^2" not in output.getvalue()


def test_block_formula_falls_back_to_tex_when_rendering_fails():
    output = io.StringIO()
    backend = MagicMock()
    backend.capabilities.return_value = TerminalCapabilities(
        is_tty=True,
        supports_images=True,
        backend_name="kitty",
    )
    fetcher = MagicMock()
    fetcher.render_formula.return_value = None
    renderer = GraphicsRenderer(
        console=Console(file=output, width=80, color_system=None),
        media_fetcher=fetcher,
        image_backend=backend,
    )

    renderer.render(
        [FormulaBlock(tex=r"\unsupported")],
        RenderOptions(media="auto", formula="text", is_tty=True),
    )

    assert r"\unsupported" in output.getvalue()


def test_kitty_inline_formula_uses_unicode_placeholder_protocol(tmp_path: Path):
    image_path = tmp_path / "formula.png"
    Image.new("RGBA", (32, 16), (255, 255, 255, 0)).save(image_path)
    protocol = io.BytesIO()
    backend = KittyImageBackend(is_tty=True, output=protocol)

    with (
        patch.object(backend, "_cell_size", return_value=(8.0, 16.0)),
        patch("zhihu_cli.rendering.kitty.secrets.randbelow", return_value=0x01020303),
        patch.dict("os.environ", {}, clear=True),
    ):
        placeholder = backend.display_inline(image_path)

    assert placeholder is not None
    assert placeholder.image_id == 0x01020304
    assert placeholder.columns == 4
    assert (placeholder.red, placeholder.green, placeholder.blue) == (4, 3, 2)
    assert placeholder.text.count("\U0010eeee") == 4
    assert placeholder.text.startswith("\U0010eeee\u0305\u0305\u030d")
    command = protocol.getvalue()
    assert command.startswith(b"\x1b_G")
    assert b"a=T,f=100,t=d,i=16909060,q=2,U=1,c=4,r=1,m=0;" in command
    assert command.endswith(b"\x1b\\")


def test_kitty_inline_formula_wraps_graphics_commands_for_tmux(tmp_path: Path):
    image_path = tmp_path / "formula.png"
    Image.new("RGBA", (8, 16), (255, 255, 255, 0)).save(image_path)
    protocol = io.BytesIO()
    backend = KittyImageBackend(is_tty=True, output=protocol)

    with (
        patch.object(backend, "_cell_size", return_value=(8.0, 16.0)),
        patch.dict("os.environ", {"TMUX": "/tmp/tmux,1,0"}, clear=True),
    ):
        assert backend.display_inline(image_path) is not None

    command = protocol.getvalue()
    assert command.startswith(b"\x1bPtmux;\x1b\x1b_G")
    assert command.endswith(b"\x1b\x1b\\\x1b\\")


def test_kitty_inline_formula_reuses_virtual_placement(tmp_path: Path):
    image_path = tmp_path / "formula.png"
    Image.new("RGBA", (8, 16), (255, 255, 255, 0)).save(image_path)
    protocol = io.BytesIO()
    backend = KittyImageBackend(is_tty=True, output=protocol)

    with (
        patch.object(backend, "_cell_size", return_value=(8.0, 16.0)),
        patch.dict("os.environ", {}, clear=True),
    ):
        first = backend.display_inline(image_path)
        second = backend.display_inline(image_path)

    assert first == second
    assert protocol.getvalue().count(b"a=T,f=100") == 1


def test_inline_formula_is_rendered_as_unicode_placeholder(tmp_path: Path):
    formula_path = tmp_path / "formula.png"
    formula_path.write_bytes(b"png")
    output = io.StringIO()
    backend = MagicMock()
    backend.capabilities.return_value = TerminalCapabilities(
        is_tty=True,
        supports_images=True,
        backend_name="kitty",
    )
    backend.display_inline.return_value = UnicodePlaceholder(
        text="\U0010eeee\u0305\u0305\u0305",
        red=1,
        green=2,
        blue=3,
        columns=1,
        image_id=0x030201,
    )
    fetcher = MagicMock()
    fetcher.render_formula.return_value = formula_path
    renderer = GraphicsRenderer(
        console=Console(
            file=output,
            width=80,
            color_system=None,
            no_color=True,
        ),
        media_fetcher=fetcher,
        image_backend=backend,
    )

    renderer.render(
        [
            ParagraphBlock(
                (
                    InlineFormulaSegment(tex=r"E=mc^2"),
                )
            )
        ],
        RenderOptions(media="auto", formula="text", is_tty=True),
    )

    fetcher.render_formula.assert_called_once_with(r"E=mc^2", theme="dark")
    backend.display_inline.assert_called_once_with(formula_path)
    assert "\U0010eeee" in output.getvalue()
    assert "\x1b[38;2;1;2;3m" in output.getvalue()
    assert "$E=mc^2$" not in output.getvalue()


def test_inline_formula_falls_back_when_placeholder_upload_fails(tmp_path: Path):
    formula_path = tmp_path / "formula.png"
    formula_path.write_bytes(b"png")
    output = io.StringIO()
    backend = MagicMock()
    backend.display_inline.return_value = None
    fetcher = MagicMock()
    fetcher.render_formula.return_value = formula_path
    renderer = GraphicsRenderer(
        console=Console(file=output, width=80, color_system=None),
        media_fetcher=fetcher,
        image_backend=backend,
    )

    renderer.render(
        [ParagraphBlock((InlineFormulaSegment(tex=r"E=mc^2"),))],
        RenderOptions(media="on", formula="text", is_tty=True),
    )

    assert "$E=mc^2$" in output.getvalue()


def test_inline_formula_placeholder_participates_in_rich_wrapping(tmp_path: Path):
    formula_path = tmp_path / "formula.png"
    formula_path.write_bytes(b"png")
    output = io.StringIO()
    backend = MagicMock()
    backend.display_inline.return_value = UnicodePlaceholder(
        text="".join(f"\U0010eeee\u0305{column}\u0305" for column in "\u0305\u030d\u030e\u0310"),
        red=1,
        green=2,
        blue=3,
        columns=4,
        image_id=0x030201,
    )
    fetcher = MagicMock()
    fetcher.render_formula.return_value = formula_path
    renderer = GraphicsRenderer(
        console=Console(file=output, width=5, color_system=None),
        media_fetcher=fetcher,
        image_backend=backend,
    )

    renderer.render(
        [
            ParagraphBlock(
                (
                    TextSegment("ab"),
                    InlineFormulaSegment(tex="x"),
                    TextSegment("cd"),
                )
            )
        ],
        RenderOptions(media="on", formula="text", is_tty=True),
    )

    lines = output.getvalue().splitlines()
    assert len(lines) == 2
    assert sum(line.count("\U0010eeee") for line in lines) == 4
    assert lines[-1].endswith("cd")


def test_kitty_display_scales_width_without_height_limit(tmp_path: Path):
    image_path = tmp_path / "photo.gif"
    image_path.write_bytes(b"GIF89a")
    completed = MagicMock(returncode=0)

    with (
        patch("zhihu_cli.rendering.kitty._find_kitten", return_value="/usr/bin/kitten"),
        patch("zhihu_cli.rendering.kitty.subprocess.run", return_value=completed) as run,
    ):
        assert KittyImageBackend(is_tty=True).display(image_path)

    command = run.call_args.args[0]
    assert "--fit=width" in command
    assert "--scale-up=no" in command
    assert "--transfer-mode=stream" in command
    assert not any(argument.startswith("--place") for argument in command)
    assert "--loop=0" not in command


def test_backend_failure_warning_is_emitted_once():
    output = io.StringIO()
    backend = MagicMock()
    backend.capabilities.return_value = TerminalCapabilities(
        is_tty=True,
        supports_images=False,
        reason="tmux allow-passthrough 未开启",
    )
    renderer = GraphicsRenderer(
        console=Console(file=output, width=80, color_system=None),
        image_backend=backend,
    )

    renderer.render(
        [
            ImageBlock(url="https://pic.zhimg.com/one.jpg"),
            ImageBlock(url="https://pic.zhimg.com/two.jpg"),
        ],
        RenderOptions(media="auto", is_tty=True),
    )

    assert output.getvalue().count("tmux allow-passthrough 未开启") == 1


def test_answer_and_pick_expose_media_option():
    runner = CliRunner()

    assert "--media [auto|on|off]" in runner.invoke(answer, ["--help"]).output
    assert "--media [auto|on|off]" in runner.invoke(pick, ["--help"]).output


def test_zellij_probes_and_displays_directly_even_with_outer_tmux(tmp_path):
    path = tmp_path / "image.png"
    path.touch()
    env = {"TMUX": "outer", "ZELLIJ": "0", "KITTY_WINDOW_ID": "1"}
    with (
        patch.dict("os.environ", env, clear=True),
        patch("zhihu_cli.rendering.kitty._find_kitten", return_value="/bin/kitten"),
        patch("zhihu_cli.rendering.kitty.subprocess.run") as run,
    ):
        KittyImageBackend.clear_cache()
        run.return_value.returncode = 0
        backend = KittyImageBackend(is_tty=True)
        assert backend.capabilities().supports_images
        assert backend.display(path)
        assert run.call_count == 2
        probe, display = [call.args[0] for call in run.call_args_list]
        assert "--detect-support" in probe
        assert "--passthrough=none" in probe and "--passthrough=none" in display
        assert "--transfer-mode=stream" in display
        assert not KittyImageBackend(is_tty=False).capabilities().supports_images


def test_tmux_without_zellij_preserves_passthrough_detection(tmp_path):
    path = tmp_path / "image.png"
    path.touch()
    with (
        patch.dict("os.environ", {"TMUX": "outer"}, clear=True),
        patch("zhihu_cli.rendering.kitty._find_kitten", return_value="/bin/kitten"),
        patch("zhihu_cli.rendering.kitty.subprocess.run") as run,
    ):
        run.return_value.returncode = 0
        assert KittyImageBackend(is_tty=True).display(path)
        assert "--passthrough=detect" in run.call_args.args[0]


def test_nested_answer_images_render_in_order_with_captions_and_fallback(tmp_path):
    html = (
        '<div><blockquote><p>before</p><figure><noscript><img src="//pic.zhimg.com/a.jpg">'
        '</noscript><img data-actualsrc="//pic.zhimg.com/a.jpg" src="data:image/png;base64,">'
        '<figcaption>caption</figcaption></figure><p>after</p></blockquote>'
        '<ol><li>first<img src="https://pic.zhimg.com/b.jpg">second</li>'
        '<li>third<img src="https://pic.zhimg.com/c.jpg">last</li></ol></div>'
    )
    output = io.StringIO()
    fetcher = MagicMock()
    fetcher.fetch_image.side_effect = [tmp_path / "a.jpg", tmp_path / "b.jpg", None]
    fetcher.last_error = "图片下载失败"
    backend = MagicMock()
    backend.display.side_effect = lambda path: output.write(f"<{path.name}>")
    renderer = GraphicsRenderer(
        console=Console(file=output, width=100, color_system=None),
        media_fetcher=fetcher,
        image_backend=backend,
    )
    renderer.render(HtmlParser().parse(html).blocks, RenderOptions(media="on", is_tty=True))
    text = output.getvalue()
    markers = [
        "before", "<a.jpg>", "caption", "after", "1. first", "<b.jpg>", "second",
        "2. third", "图片下载失败", "c.jpg", "last",
    ]
    positions = [text.index(marker) for marker in markers]
    assert positions == sorted(positions)
    assert [call.args[0] for call in fetcher.fetch_image.call_args_list] == [
        f"https://pic.zhimg.com/{name}.jpg" for name in "abc"
    ]


def test_feeds_uses_answer_renderer_and_respects_media_off():
    html = '<p>before<img src="https://pic.zhimg.com/a.jpg">after</p>'
    with (
        patch("zhihu_cli.commands.content._get_client") as get_client,
        patch("zhihu_cli.commands.content.DocumentRenderer") as renderer,
    ):
        client = get_client.return_value.__enter__.return_value
        client.get_feed.return_value = {"data": [{"target": {"id": 1, "type": "answer"}}]}
        client.get_answer.return_value = {"content": html}
        runner = CliRunner()
        result = runner.invoke(feeds, ["-c", "0"])
        assert result.exit_code == 0, result.output
        render = renderer.return_value.render
        render.assert_called_once()
        assert render.call_args.args == (html,)
        assert render.call_args.kwargs["media"] == "auto"

        result = runner.invoke(feeds, ["-c", "0", "--media", "off"])
        assert result.exit_code == 0, result.output
        render.assert_called_once()
