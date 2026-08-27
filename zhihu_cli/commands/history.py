"""Browse-history command: fetch the account's 最近浏览 (recently viewed) feed."""

from __future__ import annotations

import json
import sys
from contextlib import contextmanager
from datetime import datetime
from urllib.parse import parse_qs, urlparse

import click

from ..display import (
    console,
    make_table,
    print_error,
    print_hint,
    print_info,
    strip_html,
)


@contextmanager
def _get_client():
    from ..auth import cookie_str_to_dict, get_cookie_string
    from ..client import ZhihuClient

    cookie = get_cookie_string()
    if not cookie:
        print_error("Not authenticated — run [bold]zhihu login[/bold]")
        sys.exit(1)
    with ZhihuClient(cookie_str_to_dict(cookie)) as client:
        yield client


def _parse_history_item(item: dict) -> dict:
    """Extract display fields from one read_history card."""
    data = item.get("data") or {}
    header = data.get("header") or {}
    content = data.get("content") or {}
    extra = data.get("extra") or {}
    action = data.get("action") or {}
    read_time = extra.get("read_time")
    viewed_at = ""
    if isinstance(read_time, (int, float)) and read_time > 0:
        viewed_at = datetime.fromtimestamp(read_time).strftime("%m-%d %H:%M")
    return {
        "content_type": extra.get("content_type") or "—",
        "read_time": read_time if isinstance(read_time, (int, float)) else None,
        "viewed_at": viewed_at or "—",
        "title": strip_html(header.get("title") or "") or "—",
        "author_name": (content.get("author_name") or "").strip() or "—",
        "url": action.get("url") or "",
        "content_token": str(extra.get("content_token") or "") or None,
    }


@click.command()
@click.option("-l", "--limit", default=10, help="Number of items", show_default=True)
@click.option("--offset", default=0, help="Pagination offset (from paging.next)", show_default=True)
@click.option("--info", is_flag=True, help="Show recording status (disabled / total count)")
@click.option("--json", "as_json", is_flag=True, help="Output raw JSON")
def history(limit: int, offset: int, info: bool, as_json: bool):
    """Show your browsing history (最近浏览)."""
    with _get_client() as client:
        try:
            if info:
                info_data = client.get_browse_history_info()
                if as_json:
                    click.echo(json.dumps(info_data, indent=2, ensure_ascii=False))
                    return
                if info_data.get("disabled"):
                    print_info("Browsing history recording is disabled")
                else:
                    print_info(
                        f"Browsing history recording is on · {info_data.get('count', '?')} records"
                    )
                return

            results = client.get_browse_history(limit=limit, offset=offset)
            data = results.get("data", [])
            paging = results.get("paging", {})
        except Exception as e:
            print_error(f"Failed to fetch browse history: {e}")
            sys.exit(1)

        if as_json:
            click.echo(json.dumps(results, indent=2, ensure_ascii=False))
            return

        if not data:
            print_info("No browse history")
            return

        table = make_table(" Browsing History (最近浏览) ")
        table.add_column("#", style="dim", width=4)
        table.add_column("Time", width=11)
        table.add_column("Type", width=9)
        table.add_column("Title", ratio=1)
        table.add_column("Author", width=14)

        rows = [_parse_history_item(item) for item in data]
        for i, row in enumerate(rows, 1):
            table.add_row(
                str(i), row["viewed_at"], row["content_type"], row["title"], row["author_name"]
            )

        console.print()
        console.print(table)
        next_url = paging.get("next") or ""
        if not paging.get("is_end") and next_url and "offset=" in next_url:
            try:
                qs = parse_qs(urlparse(next_url).query)
                next_offset = (qs.get("offset") or [None])[0]
                if next_offset:
                    print_hint(f"Next page: zhihu history --offset {next_offset} -l {limit}")
            except Exception:
                pass
        console.print()
