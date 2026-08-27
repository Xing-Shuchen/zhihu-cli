"""Tests for browse-history (最近浏览) client methods and CLI command."""

from __future__ import annotations

import json
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from zhihu_cli.cli import cli
from zhihu_cli.client import ZhihuClient

_CLIENT_PATCH = "zhihu_cli.client.ZhihuClient"


def _make_response(status_code=200, json_data=None, text=""):
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text
    resp.json.return_value = json_data if json_data is not None else {}
    return resp


@pytest.fixture()
def client():
    c = ZhihuClient({"z_c0": "test_token", "_xsrf": "xsrf", "d_c0": "dc0"})
    yield c
    c.close()


def _history_item(
    content_type="answer",
    token="2058482339227947461",
    question_token="2001069406009184896",
    read_time=1787843085,
    title="示例问题标题",
    author="示例作者",
    url=None,
    summary="正文摘要不应出现在表格里",
):
    item = {
        "card_type": "single_card",
        "data": {
            "header": {"icon": "https://picx.zhimg.com/icon.png", "title": title},
            "matrix": [{"type": "text", "data": {"text": "5512 赞同 · 189 评论"}}],
            "action": {
                "type": "router",
                "url": url
                or f"https://www.zhihu.com/question/{question_token}/answer/{token}",
            },
            "extra": {
                "content_token": token,
                "content_type": content_type,
                "read_time": read_time,
                "question_token": question_token,
                "share_info": None,
                "mcn_source": "",
            },
        },
    }
    if content_type != "question":
        item["data"]["content"] = {
            "author_name": author,
            "summary": summary,
            "cover_image": "",
        }
    return item


@pytest.fixture()
def mock_history_page():
    return {
        "paging": {
            "is_end": False,
            "is_start": True,
            "next": "https://www.zhihu.com/api/v4/unify-consumption/read_history?limit=10&offset=10",
            "previous": "",
            "totals": 3000,
        },
        "data": [
            _history_item(),
            _history_item(
                content_type="question",
                token="2072655890835153560",
                question_token="",
                read_time=1787815176,
                title="示例问题本身",
                url="https://www.zhihu.com/question/2072655890835153560",
            ),
            _history_item(
                content_type="pin",
                token="2075981128931004795",
                question_token="",
                read_time=1787810105,
                title="某人的想法",
                author="",
                url="https://www.zhihu.com/pin/2075981128931004795",
            ),
        ],
    }


class TestGetBrowseHistory:
    def test_requests_correct_endpoint_and_params(self, client):
        with patch.object(
            client._session,
            "get",
            return_value=_make_response(200, json_data={"data": [], "paging": {}}),
        ) as mock_get:
            client.get_browse_history(limit=20, offset=40)
        url = mock_get.call_args[0][0]
        params = mock_get.call_args[1]["params"]
        assert url == "https://www.zhihu.com/api/v4/unify-consumption/read_history"
        assert params == {"offset": 40, "limit": 20}

    def test_returns_parsed_json(self, client, mock_history_page):
        with patch.object(
            client._session, "get", return_value=_make_response(200, json_data=mock_history_page)
        ):
            result = client.get_browse_history()
        assert result["paging"]["totals"] == 3000
        assert len(result["data"]) == 3

    def test_401_raises_login_error(self, client):
        from zhihu_cli.exceptions import LoginError

        with patch.object(client._session, "get", return_value=_make_response(401)):
            with pytest.raises(LoginError):
                client.get_browse_history()

    def test_get_browse_history_info(self, client):
        payload = {"disabled": False, "count": 3000, "has_batch_report": False}
        with patch.object(
            client._session, "get", return_value=_make_response(200, json_data=payload)
        ) as mock_get:
            result = client.get_browse_history_info()
        assert mock_get.call_args[0][0] == "https://www.zhihu.com/api/v4/read_history/total"
        assert result["disabled"] is False
        assert result["count"] == 3000


@pytest.fixture()
def runner():
    return CliRunner()


class TestHistoryCommand:
    def _invoke(self, runner, mock_client, args):
        with patch(_CLIENT_PATCH, return_value=mock_client):
            return runner.invoke(cli, ["history", *args])

    def test_table_output(self, runner, mock_history_page):
        mc = MagicMock()
        mc.get_browse_history.return_value = mock_history_page
        mc.__enter__ = MagicMock(return_value=mc)
        mc.__exit__ = MagicMock(return_value=False)
        result = self._invoke(runner, mc, [])
        assert result.exit_code == 0
        assert "示例问题标题" in result.output
        assert "answer" in result.output
        assert "question" in result.output
        assert "pin" in result.output
        # 正文摘要不出现在表格输出
        assert "正文摘要" not in result.output
        # 翻页提示
        assert "--offset 10" in result.output

    def test_viewed_time_rendered_from_read_time(self, runner, mock_history_page):
        mc = MagicMock()
        mc.get_browse_history.return_value = mock_history_page
        mc.__enter__ = MagicMock(return_value=mc)
        mc.__exit__ = MagicMock(return_value=False)
        result = self._invoke(runner, mc, [])
        expected = datetime.fromtimestamp(1787843085).strftime("%m-%d %H:%M")
        assert expected in result.output

    def test_json_output_is_raw_api_payload(self, runner, mock_history_page):
        mc = MagicMock()
        mc.get_browse_history.return_value = mock_history_page
        mc.__enter__ = MagicMock(return_value=mc)
        mc.__exit__ = MagicMock(return_value=False)
        result = self._invoke(runner, mc, ["--json"])
        assert result.exit_code == 0
        parsed = json.loads(result.output)
        assert parsed["paging"]["totals"] == 3000
        assert parsed["data"][0]["data"]["extra"]["content_type"] == "answer"

    def test_empty_history(self, runner):
        mc = MagicMock()
        mc.get_browse_history.return_value = {"paging": {"is_end": True}, "data": []}
        mc.__enter__ = MagicMock(return_value=mc)
        mc.__exit__ = MagicMock(return_value=False)
        result = self._invoke(runner, mc, [])
        assert result.exit_code == 0
        assert "No browse history" in result.output

    def test_info_flag(self, runner):
        mc = MagicMock()
        mc.get_browse_history_info.return_value = {
            "disabled": False,
            "count": 3000,
            "has_batch_report": False,
        }
        mc.__enter__ = MagicMock(return_value=mc)
        mc.__exit__ = MagicMock(return_value=False)
        result = self._invoke(runner, mc, ["--info"])
        assert result.exit_code == 0
        assert "on" in result.output
        assert "3000" in result.output

    def test_info_flag_disabled(self, runner):
        mc = MagicMock()
        mc.get_browse_history_info.return_value = {"disabled": True, "count": 0}
        mc.__enter__ = MagicMock(return_value=mc)
        mc.__exit__ = MagicMock(return_value=False)
        result = self._invoke(runner, mc, ["--info"])
        assert result.exit_code == 0
        assert "disabled" in result.output

    def test_api_error_exits_nonzero(self, runner):
        mc = MagicMock()
        mc.get_browse_history.side_effect = RuntimeError("boom")
        mc.__enter__ = MagicMock(return_value=mc)
        mc.__exit__ = MagicMock(return_value=False)
        result = self._invoke(runner, mc, [])
        assert result.exit_code == 1
