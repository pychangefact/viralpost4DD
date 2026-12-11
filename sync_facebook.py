#!/usr/bin/env python3
"""
Facebook 专页抓取 —— 搭配 sync_content.py 使用
------------------------------------------------
名单:Supabase 的 competitors 表里 tracker = 'FB'、active = true 的账号。
      username 只填专页名(例:babyloondeco),不要贴链接。

省钱设计:不用 Apify 的日期筛选(那个每篇加价),抓回来后自己按 DAYS_BACK 过滤;
每个专页最多抓 RESULTS_LIMIT 篇(预设 20)。

Env(必填): APIFY_TOKEN, SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY
Env(可选): DAYS_BACK, RESULTS_LIMIT, 以及 sync_content.py 的其他门槛
"""

import os
import re
import sys
import urllib.parse
from datetime import datetime, timedelta, timezone

# 要在 import sync_content 之前设好,它一载入就会读这些值
os.environ["TRACKER"] = "FB"
os.environ["RESULTS_LIMIT"] = os.environ.get("RESULTS_LIMIT") or "20"

import sync_content as sc  # noqa: E402


def slug_of(value):
    """'facebook.com/Nike/'、'@Nike'、'Nike' 都变成 'nike'。"""
    v = (value or "").strip()
    if "facebook.com" in v.lower():
        parsed = urllib.parse.urlparse(v if "://" in v else "https://" + v)
        pid = urllib.parse.parse_qs(parsed.query).get("id")
        if pid:
            return pid[0]
        parts = [p for p in parsed.path.split("/") if p]
        v = parts[0] if parts else ""
    return v.strip().lstrip("@").lower()


def to_ig_shape(item):
    """把 Facebook 帖子改成 sync_content.to_rows 看得懂的格式。"""
    url = item.get("url") or item.get("topLevelUrl") or ""
    pid = str(item.get("postId") or "")
    if item.get("error") or not pid or not re.match(r"https://(www\.)?facebook\.com/", url):
        return None
    media = item.get("media") or []
    first = media[0] if media and isinstance(media[0], dict) else {}
    kinds = {str(m.get("__typename") or "") for m in media if isinstance(m, dict)}
    if "/reel/" in url:
        kind = "Reel"
    elif "Video" in kinds or "/videos/" in url or item.get("viewsCount"):
        kind = "Video"
    elif len(media) > 1:
        kind = "Sidecar"
    else:
        kind = "Image"
    text = item.get("text") or ""
    return {
        "shortCode": "fb_" + pid,
        "ownerUsername": slug_of(item.get("inputUrl") or item.get("facebookUrl")),
        "caption": text,
        "type": kind,
        "likesCount": item.get("likes") or 0,
        "commentsCount": item.get("comments") or 0,
        "timestamp": item.get("time") or item.get("timestamp"),
        "displayUrl": first.get("thumbnail"),
        "hashtags": re.findall(r"#(\w+)", text),
        "_url": url,
    }


def main():
    token = (os.environ.get("APIFY_TOKEN") or "").strip()
    if not token or not sc.SUPABASE_URL or not os.environ.get("SUPABASE_SERVICE_ROLE_KEY"):
        print("ERROR: APIFY_TOKEN / SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY required")
        sys.exit(1)

    rows = sc.sb("competitors?select=username&tracker=eq.FB&active=is.true")
    names = sorted({s for s in (slug_of(r.get("username")) for r in rows) if s})
    if not names:
        print("[FB] competitors 表里没有 tracker = FB 的账号,跳过。")
        return
    print(f"[FB] {len(names)} 个专页: {', '.join(names)}")
    start = [{"url": f"https://www.facebook.com/{n}"} for n in names]

    pages = sc.run_actor(token, "apify~facebook-pages-scraper",
                         {"startUrls": start}, "FB 1 粉丝数")
    followers = {}
    for p in pages:
        count = p.get("followers") or p.get("likes") or 0
        try:
            count = int(count)
        except (TypeError, ValueError):
            continue
        for key in ("inputUrl", "facebookUrl", "pageUrl", "pageName"):
            s = slug_of(str(p.get(key) or ""))
            if s in names and count:
                followers[s] = count
    missing = [n for n in names if n not in followers]
    if missing:
        print(f"  WARNING: 拿不到粉丝数,这些专页不会入库: {', '.join(missing)}")

    items = sc.run_actor(token, "apify~facebook-posts-scraper",
                         {"startUrls": start, "resultsLimit": sc.RESULTS_LIMIT},
                         "FB 2 帖子")
    posts = {}
    for it in items:
        p = to_ig_shape(it)
        if p:
            posts[p["shortCode"]] = p
    cutoff = (datetime.now(timezone.utc) - timedelta(days=sc.DAYS_BACK)).date().isoformat()
    fresh = {k: p for k, p in posts.items()
             if (sc.parse_date(p["timestamp"]) or "") >= cutoff}
    print(f"  抓到 {len(items)} 篇,可用 {len(posts)} 篇,{sc.DAYS_BACK} 天内 {len(fresh)} 篇")

    out = sc.to_rows(list(fresh.values()), followers,
                     datetime.now(timezone.utc).date().isoformat())
    for r in out:
        r["post_url"] = fresh[r["post_id"]]["_url"]
    if not out:
        print("[FB] 没有帖子入库。")
        return
    sc.sb("posts?on_conflict=post_id", method="POST", data=out,
          prefer="resolution=merge-duplicates,return=minimal")
    print(f"[FB] 写入 {len(out)} 篇。Done.")


if __name__ == "__main__":
    main()
