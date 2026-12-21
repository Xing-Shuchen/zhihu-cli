"""Answer shortcuts and the questions → pick workflow."""

import json
from contextlib import nullcontext
from unittest.mock import ANY, patch

import pytest
from click.testing import CliRunner

from zhihu_cli.cli import cli
from zhihu_cli.rendering.reader import Page, read_answer
from zhihu_cli.shortcuts import ReaderKeys, _copy_id

ANSWER = {"id": 2028092745122682066, "question": {"id": "656237434"}, "content": "Body"}


@pytest.mark.parametrize(
    ("sequence", "expected"),
    [
        ("ca", "2028092745122682066"),
        ("CU", "abcdef987"),
        ("cQ", "656237434"),
    ],
)
def test_copy_keeps_position(sequence, expected):
    keys = ReaderKeys({**ANSWER, "author": {"id": "abcdef987", "url_token": "slug"}}, 1)
    with patch("zhihu_cli.shortcuts._copy_id") as copy:
        assert keys.handle("j", 10)
        assert keys.handle(sequence[0], 10)
        assert keys.copying
        assert keys.handle(sequence[1], 10)
        assert not keys.copying
        assert keys.offset == 1
        copy.assert_called_once_with(expected)
        assert not keys.handle("q", 10)


def test_cancel_and_missing_ids():
    keys = ReaderKeys({}, 123)
    with patch("zhihu_cli.shortcuts._copy_id") as copy:
        for key in "c\x1bcu cq":
            assert keys.handle(key, 0)
        copy.assert_not_called()
        assert "没有" in keys.hint


def test_reader_scroll_limits():
    keys = ReaderKeys(ANSWER, 1)
    for key in "kJJj":
        assert keys.handle(key, 2)
    assert keys.offset == 2
    for key in "Kkk":
        assert keys.handle(key, 2)
    assert keys.offset == 0


def test_reader_handles_queued_keys_and_restores_screen(capsys):
    packets = iter(["jj", "c", "q", "k", "q"])
    with (
        patch("zhihu_cli.rendering.reader._keyboard", return_value=nullcontext(packets.__next__)),
        patch("shutil.get_terminal_size", return_value=(80, 4)),
        patch("zhihu_cli.shortcuts._copy_id") as copy,
    ):
        read_answer(ANSWER, 1, lambda output, _: output.print("one\ntwo\nthree\nfour\nfive"))
    text = capsys.readouterr().out
    assert text.index("1/3") < text.index("3/3") < text.index("2/3")
    assert text.endswith("\033[?25h\033[?1049l")
    copy.assert_called_once_with("656237434")


def test_reader_clips_image_above_footer(tmp_path):
    from PIL import Image

    path = tmp_path / "tall.png"
    Image.new("RGB", (100, 400)).save(path)
    page = Page(10, 6)
    page.pixels = (100, 120)
    page.console.print("first")
    assert page.display(path)
    page.console.print("last")
    page.flush_text()
    assert len(page.lines) == 22
    with patch("zhihu_cli.rendering.reader.subprocess.run") as run:
        page.draw(0)
        assert "--place=10x4@0x1" in run.call_args.args[0]
        page.draw(6)
        assert "--place=10x5@0x0" in run.call_args.args[0]
        page.draw(17)
        assert "--place=10x4@0x0" in run.call_args.args[0]


def test_remote_copy_requests_osc52(capsys, monkeypatch):
    monkeypatch.setenv("SSH_CONNECTION", "remote")
    with patch("subprocess.run") as run:
        assert not _copy_id("12345")
    run.assert_not_called()
    assert capsys.readouterr().out == "\x1b]52;c;MTIzNDU=\x07"


def test_questions_then_pick(tmp_path):
    runner = CliRunner()
    assert "answers" not in cli.commands
    cache = tmp_path / "feed_cache.json"
    with (
        patch("zhihu_cli.commands.content.FEED_CACHE_FILE", cache),
        patch("zhihu_cli.commands.content._get_client") as get_client,
        patch("zhihu_cli.commands.content.interactive", side_effect=bool),
        patch("zhihu_cli.commands.content.read_answer") as keys,
    ):
        client = get_client.return_value.__enter__.return_value
        client.get_question_answers.return_value = {"data": [ANSWER]}
        client.get_answer.return_value = ANSWER
        result = runner.invoke(cli, ["questions", "656237434", "-p", "2", "-l", "3"])
        assert result.exit_code == 0, result.output
        client.get_question_answers.assert_called_once_with(
            656237434, offset=3, limit=3, sort_by="default"
        )
        assert json.loads(cache.read_text()) == [ANSWER]
        result = runner.invoke(cli, ["pick", "1"])
        assert result.exit_code == 0, result.output
        keys.assert_called_once_with(ANSWER, ANSWER["id"], ANY)
        keys.reset_mock()
        assert runner.invoke(cli, ["pick", "1", "--no-keys"]).exit_code == 0
        keys.assert_not_called()


def test_noninteractive_answer_does_not_read_keys():
    with (
        patch("zhihu_cli.commands.content._get_client") as get_client,
        patch("zhihu_cli.commands.content.read_answer") as getchar,
    ):
        client = get_client.return_value.__enter__.return_value
        client.get_answer.return_value = ANSWER
        for args in ([], ["--json"], ["--no-keys"]):
            result = CliRunner().invoke(cli, ["answer", "123", *args])
            assert result.exit_code == 0, result.output
            if "--json" in args:
                assert json.loads(result.output) == ANSWER
        getchar.assert_not_called()


def test_shortcuts_follow_empty_comments():
    with (
        patch("zhihu_cli.commands.content._get_client") as get_client,
        patch("zhihu_cli.commands.content.interactive", side_effect=bool),
        patch("zhihu_cli.commands.content.read_answer") as keys,
    ):
        client = get_client.return_value.__enter__.return_value
        client.get_answer.return_value = ANSWER
        client.get_answer_comments.return_value = {"data": []}
        result = CliRunner().invoke(cli, ["answer", "123", "--comments"])
        assert result.exit_code == 0, result.output
        keys.assert_called_once_with(ANSWER, 123, ANY)
