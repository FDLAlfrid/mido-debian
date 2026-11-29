#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""mido-bili 社交功能：评论 / 观看历史 / 收藏夹。

复用 bili_login 的 Cookie 和 bili_search 的请求节流/风控退避。
所有接口只读，失败抛 RuntimeError 附中文提示。
"""
import json
import re
import html
import time
import threading
import urllib.parse
import urllib.request

import bili_login
import bili_search

_lock = threading.Lock()
_last = 0.0
MIN_INTERVAL = 1.0          # 社交接口比搜索轻，1 秒节流即可


def _clean(s):
    return html.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()


def _get(path, params, retry=2):
    """带登录 Cookie 的 GET；风控/5xx 退避重试。"""
    global _last
    bili_search._init_session()   # 确保有 buvid3/buvid4，降低风控概率
    url = "https://api.bilibili.com" + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    with _lock:
        wait = MIN_INTERVAL - (time.time() - _last)
        if wait > 0:
            time.sleep(wait)
        delay = 2
        for attempt in range(retry + 1):
            try:
                body, _ = bili_search._get(url, timeout=25)
                _last = time.time()
                d = json.loads(body)
                code = d.get("code")
                if code == 0:
                    return d.get("data") or {}
                if code in (-412, -352, -403) or code == 412:
                    if attempt < retry:
                        time.sleep(delay)
                        delay *= 2
                        continue
                    raise RuntimeError("B站风控拦截，请稍后再试")
                if code in (-101, -4001, -4002):
                    raise RuntimeError("需要先扫码登录")
                raise RuntimeError("接口错误 %s：%s" % (
                    code, str(d.get("message", ""))[:60]))
            except urllib.error.HTTPError as e:
                if attempt < retry:
                    time.sleep(delay)
                    delay *= 2
                    continue
                raise RuntimeError("网络错误 HTTP %d" % e.code)
            except RuntimeError:
                raise
            except Exception as e:
                if attempt < retry:
                    time.sleep(delay)
                    delay *= 2
                    continue
                raise RuntimeError("请求失败：%s" % str(e)[:80])
    raise RuntimeError("请求失败")


def require_login():
    if not bili_login.is_logged_in():
        raise RuntimeError("此功能需要扫码登录，请到设置页登录")


def my_mid():
    """从登录摘要里取自己的 mid（DedeUserID）。"""
    try:
        with open(bili_login.COOKIE_JSON, encoding="utf-8") as f:
            d = json.load(f)
        return str((d.get("cookies") or {}).get("DedeUserID", ""))
    except Exception:
        return ""


def comments(aid, next_cursor="", mode=3):
    """评论列表。返回 (评论列表, 下一游标)。

    aid 是数字稿件 id；从 bvid 转换需先查 view API。
    mode: 3=最新 2=最热。评论接口游客可读，但登录后更稳。
    """
    # 优先免签旧接口（游客可读、稳定）；分页用 pn，返回结构含 cursor.next
    params = {"type": 1, "oid": aid, "mode": mode, "ps": 20}
    if next_cursor and str(next_cursor).isdigit():
        params["pn"] = int(next_cursor)
    else:
        params["pn"] = 1
    try:
        data = _get("/x/v2/reply/main", params, retry=1)
    except RuntimeError as e:
        # 风控时降级 WBI 签名版（需 mixin key，成功率高）
        if "风控" in str(e):
            signed = bili_search._wbi_sign(dict(params))
            data = _get("/x/v2/reply/wbi/main", signed, retry=1)
        else:
            raise
    replies = data.get("replies") or []
    out = []
    for r in replies:
        if not r:
            continue
        member = r.get("member") or {}
        content = r.get("content") or {}
        out.append({
            "user": member.get("uname", ""),
            "text": _clean(content.get("message", "")),
            "like": r.get("like", 0),
            "time": r.get("ctime", 0),
        })
    return out, str(data.get("cursor", {}).get("next", "") or "")


def aid_from_bvid(bvid):
    """bvid → aid（评论接口用数字 oid）。"""
    data = _get("/x/web-interface/view", {"bvid": bvid})
    return data.get("aid", 0)


def history(max_view_at=0, max_business=""):
    """观看历史。返回 (条目列表, 下一游标 dict)。"""
    require_login()
    params = {"ps": 20}
    if max_view_at:
        params["max"] = max_view_at
    if max_business:
        params["business"] = max_business
    data = _get("/x/web-interface/history/cursor", params)
    items = []
    for r in (data.get("list") or []):
        if r.get("business") != "archive":   # 只保留视频，跳过直播/专栏
            continue
        items.append({
            "title": _clean(r.get("title", "")),
            "bvid": r.get("bvid", ""),
            "url": "https://www.bilibili.com/video/" + r.get("bvid", ""),
            "up": (r.get("owner") or {}).get("name", ""),
            "view_at": r.get("view_at", 0),
            "progress": r.get("progress", 0),
            "thumb": r.get("pic", ""),
        })
    cur = data.get("cursor") or {}
    return items, {"max": cur.get("max", 0), "business": cur.get("business", "")}


def fav_folders():
    """我的收藏夹列表。返回 [{id, title, count}]。"""
    require_login()
    mid = my_mid()
    if not mid:
        raise RuntimeError("无法获取用户 ID，请重新扫码登录")
    data = _get("/x/v3/fav/folder/created/list-all", {"up_mid": mid})
    out = []
    for f in (data or []):
        out.append({
            "id": f.get("id", 0),
            "title": f.get("title", ""),
            "count": (f.get("cnt_info") or {}).get("collect", 0),
        })
    return out


def fav_videos(media_id, pn=1):
    """某收藏夹里的视频。返回 (视频列表, 是否还有下一页)。"""
    require_login()
    data = _get("/x/v3/fav/resource/list", {
        "media_id": media_id, "pn": pn, "ps": 20, "platform": "web", "type": 0,
    })
    out = []
    for m in (data.get("medias") or []):
        if m.get("type") != 2:      # 2=视频
            continue
        bvid = m.get("bvid", "")
        out.append({
            "title": _clean(m.get("title", "")),
            "bvid": bvid,
            "url": "https://www.bilibili.com/video/" + bvid,
            "up": (m.get("owner") or {}).get("name", ""),
            "fav_time": m.get("fav_time", 0),
            "thumb": m.get("cover", ""),
        })
    return out, bool(data.get("has_more"))


if __name__ == "__main__":
    import sys
    cmd = sys.argv[1] if len(sys.argv) > 1 else "folders"
    if cmd == "folders":
        for f in fav_folders():
            print(f)
    elif cmd == "history":
        items, cur = history()
        for i in items[:5]:
            print(i["title"], i["up"])
        print("cursor", cur)
    elif cmd == "comments":
        aid = aid_from_bvid(sys.argv[2])
        cs, nxt = comments(aid)
        for c in cs[:5]:
            print(c["user"], ":", c["text"][:40])
        print("next", nxt)
