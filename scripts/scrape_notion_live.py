#!/usr/bin/env python3
"""
불장단타왕 라이브 요약본 Notion 스크래핑 → SQLite DB

Usage:
    python scripts/scrape_notion_live.py
    python scripts/scrape_notion_live.py --output data/live_summaries.db
"""

import argparse
import json
import sqlite3
import time
import urllib.request
import http.cookiejar
from datetime import datetime
from pathlib import Path

SITE_BASE = "https://lydian-shadow-522.notion.site"
PARENT_PAGE_ID = "20e3d1e0-d90b-80b7-814b-e366bf5412a7"
SPACE_ID = "a5c49251-438f-41ae-98a9-8345e8bb48ca"

# 라이브 요약본 DB
COLLECTION_ID = "22c3d1e0-d90b-810a-bfba-000b9305441d"
COLLECTION_VIEW_ID = "22c3d1e0-d90b-81f6-a5f2-000cd3e3f116"

# 지난 라이브 요약본 모음집 (sub-page containing older entries)
ARCHIVE_PAGE_ID = "22c3d1e0-d90b-819d-a541-f3d99dd3e7ea"


UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


def create_opener():
    """Create URL opener with cookie support."""
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    # Visit parent page to get cookies
    req = urllib.request.Request(
        f"{SITE_BASE}/{PARENT_PAGE_ID.replace('-', '')}",
        headers={"User-Agent": UA},
    )
    opener.open(req)
    return opener


def api_post(opener, endpoint, payload):
    """POST to Notion internal API."""
    url = f"{SITE_BASE}/api/v3/{endpoint}"
    data = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, headers={
        "Content-Type": "application/json",
        "User-Agent": UA,
    })
    resp = opener.open(req)
    return json.loads(resp.read())


def query_collection(opener, collection_id, view_id):
    """Query a Notion collection and return page metadata."""
    result = api_post(opener, "queryCollection", {
        "source": {
            "type": "collection",
            "id": collection_id,
            "spaceId": SPACE_ID,
        },
        "collectionView": {
            "id": view_id,
            "spaceId": SPACE_ID,
        },
        "loader": {
            "type": "reducer",
            "reducers": {
                "collection_group_results": {
                    "type": "results",
                    "limit": 200,
                    "loadContentCover": False,
                }
            },
            "searchQuery": "",
            "userTimeZone": "Asia/Seoul",
        },
    })

    block_ids = result["result"]["reducerResults"]["collection_group_results"]["blockIds"]
    blocks = result["recordMap"]["block"]

    pages = []
    for bid in block_ids:
        if bid not in blocks:
            continue
        v = blocks[bid].get("value", {}).get("value", {})
        if v.get("type") != "page":
            continue
        props = v.get("properties", {})
        title_raw = props.get("title", [])
        title = "".join(p[0] for p in title_raw) if title_raw else ""
        created_time = v.get("created_time", 0)
        content_ids = v.get("content", [])
        tags_raw = props.get("T^Yq", [])  # multi_select field
        tags = "".join(p[0] for p in tags_raw).strip(",") if tags_raw else ""

        pages.append({
            "id": bid,
            "title": title,
            "created_time": created_time,
            "tags": tags,
            "content_block_ids": content_ids,
        })

    return pages


def extract_rich_text(title_raw):
    """Extract plain text from Notion rich text array."""
    if not title_raw:
        return ""
    return "".join(p[0] for p in title_raw)


def load_page_content(opener, page_id):
    """Load a page's content blocks and return markdown text."""
    try:
        result = api_post(opener, "loadPageChunk", {
            "page": {"id": page_id},
            "limit": 300,
            "cursor": {"stack": []},
            "chunkNumber": 0,
            "verticalColumns": False,
        })
    except Exception as e:
        print(f"  ⚠ Failed to load {page_id}: {e}")
        return ""

    blocks = result.get("recordMap", {}).get("block", {})

    # Find the page block to get content order
    page_block = blocks.get(page_id, {}).get("value", {}).get("value", {})
    content_ids = page_block.get("content", [])

    lines = []
    for cid in content_ids:
        if cid not in blocks:
            continue
        v = blocks[cid].get("value", {}).get("value", {})
        t = v.get("type", "")
        props = v.get("properties", {})
        text = extract_rich_text(props.get("title", []))

        if t == "image":
            src = v.get("format", {}).get("display_source", "")
            if src:
                lines.append(f"[이미지: {src}]")
        elif t == "divider":
            lines.append("---")
        elif t == "header":
            lines.append(f"# {text}")
        elif t == "sub_header":
            lines.append(f"## {text}")
        elif t == "sub_sub_header":
            lines.append(f"### {text}")
        elif t == "bulleted_list":
            lines.append(f"• {text}")
        elif t == "numbered_list":
            lines.append(f"- {text}")
        elif t == "toggle":
            lines.append(f"▶ {text}")
        elif t == "callout":
            icon = v.get("format", {}).get("page_icon", "")
            lines.append(f"{icon} {text}")
        elif t == "quote":
            lines.append(f"> {text}")
        elif t == "code":
            lang = v.get("properties", {}).get("language", [["text"]])[0][0]
            lines.append(f"```{lang}\n{text}\n```")
        elif t == "to_do":
            checked = v.get("properties", {}).get("checked", [["No"]])[0][0]
            mark = "☑" if checked == "Yes" else "☐"
            lines.append(f"{mark} {text}")
        elif text:
            lines.append(text)

    return "\n".join(lines)


def get_archive_page_ids(opener):
    """Get page IDs from the '지난 라이브 요약본 모음집' page."""
    try:
        result = api_post(opener, "loadPageChunk", {
            "page": {"id": ARCHIVE_PAGE_ID},
            "limit": 300,
            "cursor": {"stack": []},
            "chunkNumber": 0,
            "verticalColumns": False,
        })
    except Exception as e:
        print(f"⚠ Failed to load archive page: {e}")
        return []

    blocks = result.get("recordMap", {}).get("block", {})
    page_block = blocks.get(ARCHIVE_PAGE_ID, {}).get("value", {}).get("value", {})
    content_ids = page_block.get("content", [])

    # These content IDs are sub-pages (links to individual summaries)
    archive_pages = []
    for cid in content_ids:
        if cid not in blocks:
            continue
        v = blocks[cid].get("value", {}).get("value", {})
        if v.get("type") == "page":
            props = v.get("properties", {})
            title_raw = props.get("title", [])
            title = extract_rich_text(title_raw)
            created_time = v.get("created_time", 0)
            content_block_ids = v.get("content", [])
            archive_pages.append({
                "id": cid,
                "title": title,
                "created_time": created_time,
                "tags": "",
                "content_block_ids": content_block_ids,
            })

    return archive_pages


def create_db(db_path):
    """Create SQLite database schema."""
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS live_summaries (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            created_date TEXT NOT NULL,
            created_ts INTEGER NOT NULL,
            tags TEXT DEFAULT '',
            content TEXT NOT NULL,
            word_count INTEGER DEFAULT 0,
            scraped_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_created_date ON live_summaries(created_date)
    """)
    conn.commit()
    return conn


def main():
    parser = argparse.ArgumentParser(description="불장단타왕 라이브 요약본 스크래퍼")
    parser.add_argument("--output", "-o", default="data/live_summaries.db",
                        help="SQLite DB 출력 경로 (default: data/live_summaries.db)")
    args = parser.parse_args()

    db_path = Path(args.output)
    db_path.parent.mkdir(parents=True, exist_ok=True)

    print("🔌 Notion 연결 중...")
    opener = create_opener()

    # Step 1: Get recent pages from main collection
    print("\n📋 최근 라이브 요약본 조회 중...")
    recent_pages = query_collection(opener, COLLECTION_ID, COLLECTION_VIEW_ID)
    # Filter out non-summary pages (parent page, archive page)
    recent_pages = [
        p for p in recent_pages
        if p["title"] and p["id"] not in (PARENT_PAGE_ID, ARCHIVE_PAGE_ID)
        and "모음집" not in p["title"]
        and "가입자 전용" not in p["title"]
    ]
    print(f"  최근 요약본: {len(recent_pages)}개")

    # Step 2: Get archive pages
    print("\n📦 지난 요약본 모음집 조회 중...")
    archive_pages = get_archive_page_ids(opener)
    print(f"  지난 요약본: {len(archive_pages)}개")

    # Combine and deduplicate
    all_pages = {p["id"]: p for p in recent_pages}
    for p in archive_pages:
        if p["id"] not in all_pages:
            all_pages[p["id"]] = p
    all_pages_list = sorted(all_pages.values(), key=lambda x: x["created_time"], reverse=True)
    print(f"\n📊 총 요약본: {len(all_pages_list)}개")

    # Step 3: Create DB and scrape content
    conn = create_db(str(db_path))
    now = datetime.now().isoformat()

    # Check existing entries
    existing = set(row[0] for row in conn.execute("SELECT id FROM live_summaries").fetchall())
    new_pages = [p for p in all_pages_list if p["id"] not in existing]
    print(f"  기존: {len(existing)}개, 신규: {len(new_pages)}개")

    if not new_pages:
        print("\n✅ 모든 요약본이 이미 DB에 있습니다.")
        conn.close()
        return

    print(f"\n📥 {len(new_pages)}개 페이지 콘텐츠 로딩 중...")
    for i, page in enumerate(new_pages):
        dt_str = datetime.fromtimestamp(page["created_time"] / 1000).strftime("%Y-%m-%d") if page["created_time"] else "unknown"
        print(f"  [{i+1}/{len(new_pages)}] {dt_str} {page['title'][:50]}")

        content = load_page_content(opener, page["id"])
        word_count = len(content)

        conn.execute(
            "INSERT OR REPLACE INTO live_summaries (id, title, created_date, created_ts, tags, content, word_count, scraped_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (page["id"], page["title"], dt_str, page["created_time"], page["tags"], content, word_count, now),
        )
        conn.commit()

        # Rate limiting
        if i < len(new_pages) - 1:
            time.sleep(0.3)

    # Summary
    total = conn.execute("SELECT COUNT(*) FROM live_summaries").fetchone()[0]
    total_words = conn.execute("SELECT SUM(word_count) FROM live_summaries").fetchone()[0] or 0
    date_range = conn.execute("SELECT MIN(created_date), MAX(created_date) FROM live_summaries").fetchone()

    print(f"\n✅ 완료!")
    print(f"  DB: {db_path}")
    print(f"  총 요약본: {total}개")
    print(f"  총 글자수: {total_words:,}자")
    print(f"  기간: {date_range[0]} ~ {date_range[1]}")
    conn.close()


if __name__ == "__main__":
    main()
