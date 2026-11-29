#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""B站搜索模块：WBI 签名 + buvid Cookie + 请求节流 + 结果缓存 + 412 退避重试。
替代 yt-dlp 的 bilisearch（2026 年该接口频繁触发 412）。
搜索接口直接返回封面/简介/播放数/弹幕数，无需再逐个调 view API。
全部使用标准库，无第三方依赖。
"""
import hashlib
import html
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request

UA = (
    "Mozilla/5.0 (X11; Linux aarch64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
BASE_HEADERS = {
    "User-Agent": UA,
    "Referer": "https://www.bilibili.com/",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
}

# WBI 签名置换表（B站固定算法）
MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
    22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
]

_lock = threading.Lock()
_last_request = 0.0
_cache = {}          # keyword -> (timestamp, items)
CACHE_TTL = 600      # 10 分钟内同关键词直接用缓存
MIN_INTERVAL = 3.0   # 请求最小间隔（秒），防 412
_buvid = None
_mixin_key = None


def _get(url, headers=None, timeout=20):
    h = dict(BASE_HEADERS)
    # 若已扫码登录，带上鉴权 Cookie（提升画质/绕过部分风控）
    try:
        import bili_login
        ck = bili_login.load_cookie_header()
        if ck:
            h["Cookie"] = ck
    except Exception:
        pass
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace"), r.headers


def _init_session():
    """获取 buvid3/buvid4 Cookie 和 WBI 签名密钥，全局缓存。"""
    global _buvid, _mixin_key
    if _buvid and _mixin_key:
        return
    # buvid
    try:
        body, _ = _get("https://api.bilibili.com/x/frontend/finger/spi", timeout=15)
        d = json.loads(body)
        b3 = (d.get("data") or {}).get("b_3", "")
        b4 = (d.get("data") or {}).get("b_4", "")
        if b3 and b4:
            _buvid = "buvid3=%s; buvid4=%s" % (b3, b4)
    except Exception:
        pass
    if not _buvid:
        # 回退：任何 bilibili 页面都会 Set-Cookie 发 buvid3
        try:
            _, hdr = _get("https://www.bilibili.com/", timeout=15)
            sc = hdr.get("Set-Cookie", "") or ""
            m3 = re.search(r"buvid3=([^;]+)", sc)
            if m3:
                _buvid = "buvid3=" + m3.group(1)
        except Exception:
            pass
    if not _buvid:
        _buvid = ""
    # WBI keys
    try:
        body, _ = _get("https://api.bilibili.com/x/web-interface/nav", timeout=15)
        d = json.loads(body)
        wbi = (d.get("data") or {}).get("wbi_img", {})
        img = wbi.get("img_url", "").split("/")[-1].split(".")[0]
        sub = wbi.get("sub_url", "").split("/")[-1].split(".")[0]
        raw = img + sub
        if len(raw) >= 64:
            _mixin_key = "".join(raw[i] for i in MIXIN_KEY_ENC_TAB)[:32]
    except Exception:
        pass
    if not _mixin_key:
        _mixin_key = ""


def _wbi_sign(params):
    params = dict(params)
    params["wts"] = int(time.time())
    if _mixin_key:
        query = urllib.parse.urlencode(sorted(params.items()))
        params["w_rid"] = hashlib.md5(
            (query + _mixin_key).encode("utf-8")).hexdigest()
    return params


def _clean(s):
    return html.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()


def _fmt_dur(s):
    """B站搜索返回 'mm:ss' 或 'hh:mm:ss'。"""
    try:
        parts = [int(x) for x in str(s).split(":")]
        if len(parts) == 2:
            return "%d:%02d" % (parts[0], parts[1])
        if len(parts) == 3:
            return "%d:%02d:%02d" % tuple(parts)
    except Exception:
        pass
    return str(s or "")


def _do_search(kw, page=1, retry=2):
    """真正发请求。412 时指数退避重试。"""
    _init_session()
    params = _wbi_sign({
        "search_type": "video", "keyword": kw, "page": page,
        "page_size": 20, "order": "totalrank",
    })
    url = ("https://api.bilibili.com/x/web-interface/search/type?"
           + urllib.parse.urlencode(params))
    headers = {}
    if _buvid:
        headers["Cookie"] = _buvid
    delay = 3
    for attempt in range(retry + 1):
        try:
            body, _ = _get(url, headers=headers, timeout=25)
            d = json.loads(body)
            code = d.get("code")
            if code == 0:
                data = d.get("data") or {}
                items = []
                for r in (data.get("result") or []):
                    bvid = r.get("bvid") or ""
                    if not bvid:
                        continue
                    items.append({
                        "title": _clean(r.get("title")),
                        "url": "https://www.bilibili.com/video/" + bvid,
                        "bvid": bvid,
                        "up": r.get("author", ""),
                        "dur": _fmt_dur(r.get("duration")),
                        "view": r.get("play", 0),
                        "danmaku": r.get("video_review", 0),
                        "thumb": r.get("pic", ""),
                        "desc": _clean(r.get("description", "")),
                    })
                return items
            if code in (-412, -352, -403) or code == 412:
                if attempt < retry:
                    time.sleep(delay)
                    delay *= 2
                    _init_session()  # 刷新 cookie/key
                    continue
                raise RuntimeError("B站风控拦截（%s），请稍后再试或减少搜索频率" % code)
            raise RuntimeError("B站返回错误 %s：%s" % (
                code, str(d.get("message", ""))[:80]))
        except urllib.error.HTTPError as e:
            if e.code == 412 and attempt < retry:
                time.sleep(delay)
                delay *= 2
                _init_session()
                continue
            if e.code == 412:
                raise RuntimeError("B站风控拦截（412），请稍后再试或减少搜索频率")
            raise RuntimeError("网络错误 HTTP %d" % e.code)
        except RuntimeError:
            raise
        except Exception as e:
            if attempt < retry:
                time.sleep(delay)
                delay *= 2
                continue
            raise RuntimeError("搜索失败：%s" % str(e)[:100])


def search(kw, page=1):
    """对外接口：带节流 + 10 分钟缓存，返回 items 列表。
    失败抛 RuntimeError，附带中文提示。"""
    global _last_request
    kw = (kw or "").strip()
    if not kw:
        return []
    with _lock:
        cached = _cache.get(kw)
        if cached and time.time() - cached[0] < CACHE_TTL:
            return cached[1]
        wait = MIN_INTERVAL - (time.time() - _last_request)
        if wait > 0:
            time.sleep(wait)
        items = _do_search(kw, page)
        _last_request = time.time()
        _cache[kw] = (time.time(), items)
        # 简单裁剪缓存，避免长时间运行内存增长
        if len(_cache) > 40:
            for k in sorted(_cache, key=lambda k: _cache[k][0])[:20]:
                del _cache[k]
        return items


def fetch_thumb(url, timeout=20):
    """下载缩略图（B站图床必须带 Referer）。
    搜索 API 返回的 pic 常是 '//i0.hdslb.com/...' 协议相对 URL，
    urllib 不认，必须补成 https: 开头。"""
    if not url:
        raise ValueError("empty thumb url")
    if url.startswith("//"):
        url = "https:" + url
    elif url.startswith("http://"):
        url = "https://" + url[7:]
    req = urllib.request.Request(url, headers=BASE_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(300000)
