#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""mido-github - GitHub 仓库浏览 / 下载客户端 (GTK3 触屏)
纯用户态运行。公开仓库无需 token；填 token 可提高 API 限额并访问私有仓库。
"""
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, GLib, Gdk, GdkPixbuf

import json, os, re, ssl, threading, urllib.request, urllib.error, urllib.parse, subprocess, time
try:
    from mido_update_btn import add_update_section
except Exception:
    add_update_section = None

CONF_DIR = os.path.expanduser("~/.config/mido-github")
CONF_FILE = os.path.join(CONF_DIR, "config.json")
CACHE_DIR = os.path.join(CONF_DIR, "avatars")
os.makedirs(CONF_DIR, exist_ok=True)
os.makedirs(CACHE_DIR, exist_ok=True)

DEFAULT_CONF = {
    "download_dir": os.path.expanduser("~/Downloads"),
    "token": "",
    "favorites": [],
    "mirror": "直连",          # 网络加速方式：直连 / 内置镜像 / 自定义
    "mirror_custom": "",       # 自定义镜像前缀，如 https://gh-proxy.com/
}
# 内置公共加速前缀；只用于 raw 内容和文件下载，API 保持直连以保护 token。
# 镜像可能失效，设置页可随时切换。
MIRRORS = {
    "直连": "",
    "gh-proxy": "https://gh-proxy.com/",
    "ghfast": "https://ghfast.top/",
    "moeyy": "https://github.moeyy.xyz/",
}
UA = {"User-Agent": "mido-github/0.1", "Accept": "application/vnd.github+json"}


def mirror_prefix():
    name = CONF.get("mirror", "直连")
    if name == "自定义":
        p = CONF.get("mirror_custom", "").strip()
    else:
        p = MIRRORS.get(name, "")
    return p.rstrip("/") + "/" if p else ""


def accel_url(url):
    """给 raw / codeload / release 下载加镜像前缀；API 与头像不受影响。"""
    p = mirror_prefix()
    if not p:
        return url
    if url.startswith(("https://raw.githubusercontent.com/",
                       "https://codeload.github.com/",
                       "https://github.com/",
                       "https://objects.githubusercontent.com/")):
        return p + url
    return url


def load_conf():
    c = dict(DEFAULT_CONF)
    try:
        with open(CONF_FILE) as f:
            c.update(json.load(f))
    except Exception:
        pass
    return c


def save_conf(c):
    try:
        with open(CONF_FILE, "w") as f:
            json.dump(c, f, ensure_ascii=False, indent=1)
    except Exception:
        pass


CONF = load_conf()


def api_get(path, raw=False, timeout=12):
    """调用 GitHub API；返回 dict 或 (raw text, ...)。出错返回 {'error': ...}。"""
    url = path if path.startswith("http") else "https://api.github.com" + path
    if raw:
        url = accel_url(url)
    h = dict(UA)
    if CONF.get("token"):
        h["Authorization"] = "Bearer " + CONF["token"]
    if raw:
        h["Accept"] = "application/octet-stream"
    try:
        req = urllib.request.Request(url, headers=h)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode("utf-8", "replace")
            if raw:
                return {"ok": True, "text": body}
            return json.loads(body)
    except urllib.error.HTTPError as e:
        msg = ""
        try:
            d = json.loads(e.read().decode("utf-8", "replace"))
            msg = d.get("message", "")
        except Exception:
            pass
        if e.code == 401:
            msg = "token 无效或已过期: " + msg
        elif e.code == 403:
            msg = "API 限额用尽或被限制: " + msg
        return {"error": msg or ("HTTP %d" % e.code)}
    except Exception as e:
        return {"error": str(e)}


def detect_sd():
    out = []
    try:
        with open("/proc/mounts") as f:
            for line in f:
                p = line.split()
                if len(p) < 3 or p[2] not in ("vfat", "exfat", "ntfs", "fuseblk"):
                    continue
                if p[1] in ("/", "/boot") or "snap" in p[1]:
                    continue
                if "mmcblk1" in p[0] or "/media" in p[1] or "/sdcard" in p[1]:
                    out.append(p[1])
    except Exception:
        pass
    return out


def human_size(n):
    try:
        n = float(n)
    except Exception:
        return "?"
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024 or u == "GB":
            return "%.0f %s" % (n, u)
        n /= 1024.0


def open_url(url):
    """不调用外部浏览器：把地址复制到剪贴板，避免拉起 Firefox 等应用。"""
    ok = copy_text(url)
    return ok


def copy_text(text):
    try:
        cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        cb.set_text(text, -1)
        cb.store()
        return True
    except Exception:
        return False


class App(Gtk.Window):
    def __init__(self):
        Gtk.Window.__init__(self, title="GitHub 仓库浏览器")
        # 与 mido-bili 一致：只设默认尺寸，不要在 realize 前 maximize
        # （Phosh/Wayland 下会导致窗口绘制成透明空白）
        try:
            _scr = Gdk.Screen.get_default()
            _w = min(720, _scr.get_width())
            _h = min(1280, int(_scr.get_height() * 0.88))
            self.set_default_size(_w, _h)
        except Exception:
            self.set_default_size(720, 1000)
        self.set_border_width(6)
        GLib.set_prgname("mido-github")
        self.notebook = Gtk.Notebook()
        self.status = Gtk.Statusbar()
        self.cid = self.status.get_context_id("m")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.pack_start(self.notebook, True, True, 0)
        box.pack_start(self.status, False, False, 0)
        self.add(box)
        self.downloads = []
        self.page_search()
        self.page_detail()
        self.page_downloads()
        self.page_settings()
        self.page_update()
        self.connect("destroy", Gtk.main_quit)
        self.show_all()

    def page_update(self):
        """独立更新页，避免更新按钮被挤出屏幕。"""
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        v.set_border_width(16)
        if add_update_section:
            add_update_section(self, v, "mido-github")
        self.tab(v, "更新")

    def msg(self, text):
        self.status.pop(self.cid)
        self.status.push(self.cid, text)

    def tab(self, w, label, scroll=True):
        if scroll:
            sw = Gtk.ScrolledWindow()
            sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            sw.set_overlay_scrolling(False)
            sw.add(w)
            w = sw
        self.notebook.append_page(w, Gtk.Label(label=label))

    # ---------- 搜索 ----------
    def page_search(self):
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        v.set_border_width(14)
        h = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.e_query = Gtk.Entry()
        self.e_query.set_placeholder_text("搜索仓库名 / 关键词 / 用户名")
        self.e_query.set_size_request(-1, 56)
        self.e_query.connect("activate", lambda w: self.do_search())
        h.pack_start(self.e_query, True, True, 0)
        b = Gtk.Button(label="搜索")
        b.connect("clicked", lambda w: self.do_search())
        b.set_size_request(110, 56)
        h.pack_start(b, False, False, 0)
        v.pack_start(h, False, False, 0)

        hf = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.cmb_sort = Gtk.ComboBoxText()
        for s, key in (("综合", ""), ("星标最多", "stars"), ("最近更新", "updated"),
                       ("分叉最多", "forks")):
            self.cmb_sort.append_text(s)
        self.cmb_sort.set_active(0)
        self.cmb_sort.set_size_request(150, 50)
        hf.pack_start(self.cmb_sort, False, False, 0)
        self.cmb_fav = Gtk.ComboBoxText()
        self.cmb_fav.set_size_request(-1, 50)
        hf.pack_start(self.cmb_fav, True, True, 0)
        bf = Gtk.Button(label="打开收藏")
        bf.connect("clicked", lambda w: self.open_favorite())
        bf.set_size_request(130, 50)
        hf.pack_start(bf, False, False, 0)
        v.pack_start(hf, False, False, 0)
        self.reload_favorites()

        self.store = Gtk.ListStore(str, int, str, str, str, str)  # full, stars, lang, desc, url, avatar
        self.store.set_sort_column_id(1, Gtk.SortType.DESCENDING)
        tv = Gtk.TreeView(model=self.store)
        tv.set_rules_hint(True)
        col = Gtk.TreeViewColumn("仓库", Gtk.CellRendererText(), text=0)
        col.set_expand(True)
        col.set_min_width(220)
        tv.append_column(col)
        c2 = Gtk.TreeViewColumn("星", Gtk.CellRendererText(), text=1)
        c2.set_min_width(70)
        tv.append_column(c2)
        c3 = Gtk.TreeViewColumn("语言", Gtk.CellRendererText(), text=2)
        c3.set_min_width(85)
        tv.append_column(c3)
        r = Gtk.CellRendererText()
        r.set_property("ellipsize", 3)
        c4 = Gtk.TreeViewColumn("简介", r, text=3)
        c4.set_expand(True)
        tv.append_column(c4)
        tv.connect("row-activated", self.on_repo_activated)
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sw.add(tv)
        sw.set_min_content_height(620)
        sw.set_vexpand(True)
        v.pack_start(sw, True, True, 0)
        self.sel = tv.get_selection()

        hb = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        b1 = Gtk.Button(label="查看详情")
        b1.connect("clicked", lambda w: self.show_selected())
        b2 = Gtk.Button(label="搜我的仓库")
        b2.connect("clicked", lambda w: self.search_mine())
        for b in (b1, b2):
            b.set_size_request(-1, 60)
            hb.pack_start(b, True, True, 0)
        v.pack_start(hb, False, False, 0)
        # 不整体滚动：搜索框固定在顶部，键盘弹出时不会被顶出可视区
        self.tab(v, "找仓库", scroll=False)

    def reload_favorites(self):
        self.cmb_fav.remove_all()
        for f in CONF.get("favorites", []):
            self.cmb_fav.append_text(f)
        if len(CONF.get("favorites", [])) > 0:
            self.cmb_fav.set_active(0)

    def open_favorite(self):
        f = self.cmb_fav.get_active_text()
        if f:
            self.load_repo(f)

    def do_search(self):
        q = self.e_query.get_text().strip()
        if not q:
            self.msg("请输入关键词")
            return
        self.msg("正在搜索 " + q + " ...")
        threading.Thread(target=self.search_worker, args=(q,), daemon=True).start()

    def search_mine(self):
        if not CONF.get("token"):
            self.msg("需要 token 才能列出自己的仓库，请在设置里填写")
            return
        self.msg("正在读取我的仓库 ...")
        threading.Thread(target=self.search_worker, args=("user:mine",), daemon=True).start()

    def search_worker(self, q):
        sort = "" if self.cmb_sort.get_active() == 0 else \
               ("stars" if self.cmb_sort.get_active() == 1 else
                "updated" if self.cmb_sort.get_active() == 2 else "forks")
        par = urllib.parse.urlencode({
            "q": q, "per_page": 40,
            **({"sort": sort, "order": "desc"} if sort else {})})
        r = api_get("/search/repositories?" + par)
        if r.get("error"):
            GLib.idle_add(self.msg, "搜索失败: " + r["error"])
            return
        items = r.get("items", [])
        rows = [[i.get("full_name", ""), i.get("stargazers_count", 0),
                 i.get("language") or "", i.get("description") or "",
                 i.get("html_url", ""),
                 (i.get("owner") or {}).get("avatar_url", "")] for i in items]
        def fill():
            self.store.clear()
            for row in rows:
                self.store.append(row)
            self.msg("找到 %d 个仓库" % len(rows))
        GLib.idle_add(fill)

    def on_repo_activated(self, tv, path, col):
        self.show_selected()

    def show_selected(self):
        model, it = self.sel.get_selected()
        if not it:
            self.msg("请先选中一个仓库")
            return
        self.load_repo(model.get_value(it, 0))

    def load_repo(self, full_name):
        self.msg("正在读取 " + full_name + " ...")
        threading.Thread(target=self.repo_worker, args=(full_name,), daemon=True).start()

    def repo_worker(self, full_name):
        # 第一步：只取仓库基本信息，立刻切到详情页，不让用户干等
        r = api_get("/repos/" + full_name, timeout=10)
        if r.get("error"):
            GLib.idle_add(self.msg, "读取失败: " + r["error"])
            return
        branch = r.get("default_branch", "master")
        avatar = (r.get("owner") or {}).get("avatar_url", "")
        GLib.idle_add(self.fill_detail, r, branch, avatar)
        # 第二步 / 第三步：Release 与 README 各自独立加载，互不阻塞
        threading.Thread(target=self.releases_worker, args=(full_name,), daemon=True).start()
        threading.Thread(target=self.readme_worker, args=(full_name, branch), daemon=True).start()

    def releases_worker(self, full_name):
        rel = api_get("/repos/" + full_name + "/releases?per_page=10", timeout=10)
        # releases 接口直接返回数组；旧代码误用 rel.get("data") 抛异常，导致详情永远填不出
        releases = rel if isinstance(rel, list) else []
        GLib.idle_add(self.fill_releases, releases)

    def readme_worker(self, full_name, branch):
        readme = api_get("https://raw.githubusercontent.com/%s/%s/README.md" %
                         (full_name, branch), raw=True, timeout=12)
        text = readme.get("text", "") if readme.get("ok") else "（没有 README 或读取失败，可换加速方式重试）"
        GLib.idle_add(self.fill_readme, text)

    def fill_detail(self, r, branch, avatar):
        self.cur_repo = r.get("full_name", "")
        self.cur_branch = branch
        # 描述含 & < > 或 emoji 时，直接 set_markup 会解析失败显示成错误字符。
        # 先转义再拼 markup，并加降级为纯文本。
        try:
            safe_name = GLib.markup_escape_text(self.cur_repo)
            safe_desc = GLib.markup_escape_text(r.get("description") or "")
            self.lbl_repo.set_markup("<b>%s</b>\n%s" % (safe_name, safe_desc))
        except Exception:
            self.lbl_repo.set_text("%s\n%s" % (self.cur_repo, r.get("description") or ""))
        self.lbl_meta.set_label("星 %s · 语言 %s · 分支 %s" %
                                (r.get("stargazers_count", 0), r.get("language") or "-", branch))
        self.buf.set_text("正在读取 README ...")
        self.load_avatar(avatar)
        self.notebook.set_current_page(1)
        self.msg("已载入 " + self.cur_repo + "，正在读取 Release / README")

    def fill_releases(self, releases):
        if not getattr(self, "cur_repo", ""):
            return
        self.rstore.clear()
        for rel in releases:
            for a in rel.get("assets", []):
                self.rstore.append([a.get("name", ""), human_size(a.get("size", 0)),
                                    a.get("browser_download_url", "")])
        if releases:
            self.msg("已载入 %d 个 Release" % len(releases))

    def fill_readme(self, text):
        if not getattr(self, "cur_repo", ""):
            return
        self.buf.set_text(text[:200000])

    def load_avatar(self, url):
        if not url:
            self.img_avatar.clear()
            return
        key = re.sub(r"[^A-Za-z0-9]", "_", url)[-80:] + ".png"
        path = os.path.join(CACHE_DIR, key)

        def work():
            data = None
            try:
                if os.path.exists(path):
                    data = open(path, "rb").read()
                else:
                    with urllib.request.urlopen(urllib.request.Request(
                            accel_url(url), headers={"User-Agent": "mido-github"}),
                            timeout=10) as f:
                        data = f.read()
                    open(path, "wb").write(data)
                loader = GdkPixbuf.PixbufLoader.new()
                loader.write(data)
                loader.close()
                pix = loader.get_pixbuf().scale_simple(96, 96, GdkPixbuf.InterpType.BILINEAR)
                GLib.idle_add(self.img_avatar.set_from_pixbuf, pix)
            except Exception:
                pass
        threading.Thread(target=work, daemon=True).start()

    # ---------- 详情 ----------
    def page_detail(self):
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        v.set_border_width(14)
        h = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.img_avatar = Gtk.Image()
        self.img_avatar.set_size_request(96, 96)
        h.pack_start(self.img_avatar, False, False, 0)
        vb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.lbl_repo = Gtk.Label(label="先搜索并选择一个仓库", xalign=0)
        self.lbl_repo.set_line_wrap(True)
        self.lbl_repo.set_name("repo")
        self.lbl_meta = Gtk.Label(label="", xalign=0)
        vb.pack_start(self.lbl_repo, True, True, 0)
        vb.pack_start(self.lbl_meta, False, False, 0)
        h.pack_start(vb, True, True, 0)
        v.pack_start(h, False, False, 0)

        hb = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        for label, fn in (("下载 ZIP", self.on_zip), ("打开网页", self.on_open_web),
                          ("复制地址", self.on_copy_url), ("收藏/取消", self.on_fav)):
            b = Gtk.Button(label=label)
            b.connect("clicked", fn)
            b.set_size_request(-1, 58)
            hb.pack_start(b, True, True, 0)
        v.pack_start(hb, False, False, 0)

        v.pack_start(Gtk.Label(label="<b>Release 文件（点两行下载）</b>",
                               use_markup=True, xalign=0), False, False, 0)
        self.rstore = Gtk.ListStore(str, str, str)
        tv = Gtk.TreeView(model=self.rstore)
        for title, n in (("文件", 0), ("大小", 1)):
            c = Gtk.TreeViewColumn(title, Gtk.CellRendererText(), text=n)
            c.set_expand(True)
            tv.append_column(c)
        tv.connect("row-activated", self.on_asset_activated)
        self.asset_sel = tv.get_selection()
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sw.add(tv)
        sw.set_min_content_height(220)
        v.pack_start(sw, False, False, 0)
        # 触屏单选下载：选中一个文件后点此按钮，不必双击
        bdl = Gtk.Button(label="下载选中的文件")
        bdl.connect("clicked", lambda w: self.on_asset_download())
        bdl.set_size_request(-1, 56)
        v.pack_start(bdl, False, False, 0)

        v.pack_start(Gtk.Label(label="<b>README</b>", use_markup=True, xalign=0), False, False, 0)
        tv2 = Gtk.TextView()
        tv2.set_editable(False)
        tv2.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.buf = tv2.get_buffer()
        sw2 = Gtk.ScrolledWindow()
        sw2.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sw2.add(tv2)
        sw2.set_min_content_height(360)
        v.pack_start(sw2, True, True, 0)
        self.tab(v, "详情", scroll=False)

    def need_repo(self):
        if not getattr(self, "cur_repo", ""):
            self.msg("请先选择一个仓库")
            return False
        return True

    def on_zip(self, w):
        if not self.need_repo():
            return
        url = "https://codeload.github.com/%s/zip/refs/heads/%s" % (self.cur_repo, self.cur_branch)
        name = self.cur_repo.replace("/", "-") + "-" + self.cur_branch + ".zip"
        self.add_download(name, url)

    def on_asset_activated(self, tv, path, col):
        model, it = tv.get_selection().get_selected()
        if it:
            self.add_download(model.get_value(it, 0), model.get_value(it, 2))

    def on_asset_download(self):
        model, it = self.asset_sel.get_selected()
        if not it:
            self.msg("请先在 Release 文件列表里选中一项")
            return
        self.add_download(model.get_value(it, 0), model.get_value(it, 2))

    def on_open_web(self, w):
        if self.need_repo():
            ok = open_url("https://github.com/" + self.cur_repo)
            self.msg("地址已复制，可在浏览器粘贴" if ok else "复制失败")

    def on_copy_url(self, w):
        if self.need_repo():
            self.msg("地址已复制" if copy_text("https://github.com/" + self.cur_repo) else "复制失败")

    def on_fav(self, w):
        if not self.need_repo():
            return
        fav = CONF.setdefault("favorites", [])
        if self.cur_repo in fav:
            fav.remove(self.cur_repo)
            self.msg("已取消收藏 " + self.cur_repo)
        else:
            fav.append(self.cur_repo)
            self.msg("已收藏 " + self.cur_repo)
        save_conf(CONF)
        self.reload_favorites()

    # ---------- 下载 ----------
    def page_downloads(self):
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        v.set_border_width(14)
        h = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        h.pack_start(Gtk.Label(label="保存到", xalign=0), False, False, 0)
        self.e_dir = Gtk.Entry(text=CONF.get("download_dir", ""))
        self.e_dir.set_size_request(-1, 52)
        h.pack_start(self.e_dir, True, True, 0)
        b = Gtk.Button(label="保存")
        b.connect("clicked", self.on_save_dir)
        b.set_size_request(100, 52)
        h.pack_start(b, False, False, 0)
        v.pack_start(h, False, False, 0)

        for sd in detect_sd():
            b = Gtk.Button(label="用 SD 卡: " + sd)
            b.connect("clicked", lambda w, d=sd: self.set_dir(d))
            b.set_size_request(-1, 52)
            v.pack_start(b, False, False, 0)

        self.dstore = Gtk.ListStore(str, str, str)  # 文件, 状态, url
        tv = Gtk.TreeView(model=self.dstore)
        for title, n in (("文件", 0), ("状态", 1)):
            c = Gtk.TreeViewColumn(title, Gtk.CellRendererText(), text=n)
            c.set_expand(True)
            tv.append_column(c)
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sw.add(tv)
        sw.set_min_content_height(560)
        sw.set_vexpand(True)
        v.pack_start(sw, True, True, 0)
        hb = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        b1 = Gtk.Button(label="复制下载路径")
        b1.connect("clicked", lambda w: self.msg(
            "路径已复制" if copy_text(CONF.get("download_dir", "~")) else "复制失败"))
        b2 = Gtk.Button(label="清除已完成")
        b2.connect("clicked", lambda w: [self.dstore.remove(it) for it in
                   [r.iter for r in self.dstore if str(r[1]).startswith(("完成", "失败"))]])
        for b in (b1, b2):
            b.set_size_request(-1, 60)
            hb.pack_start(b, True, True, 0)
        v.pack_start(hb, False, False, 0)
        self.tab(v, "下载", scroll=False)

    def set_dir(self, d):
        self.e_dir.set_text(d)
        self.on_save_dir(None)

    def on_save_dir(self, w):
        d = self.e_dir.get_text().strip()
        if not d:
            return
        os.makedirs(d, exist_ok=True)
        CONF["download_dir"] = d
        save_conf(CONF)
        self.msg("保存位置: " + d)

    def add_download(self, name, url):
        if not url:
            self.msg("该文件没有下载链接")
            return
        d = CONF.get("download_dir", os.path.expanduser("~/Downloads"))
        os.makedirs(d, exist_ok=True)
        it = self.dstore.append([name, "等待中", url])
        self.notebook.set_current_page(2)
        threading.Thread(target=self.download_worker, args=(it, name, url, d), daemon=True).start()

    def download_worker(self, it, name, url, d):
        def status(s):
            GLib.idle_add(self.set_row, it, 1, s)
        try:
            status("连接中")
            safe = re.sub(r"[^\w.\-]", "_", name) or "download"
            dest = os.path.join(d, safe)
            if os.path.exists(dest):
                base, ext = os.path.splitext(safe)
                dest = os.path.join(d, base + "-" + str(int(time.time())) + ext)
            tmp = dest + ".part"
            h = {"User-Agent": "mido-github/0.1"}
            if CONF.get("token"):
                h["Authorization"] = "Bearer " + CONF["token"]
            req = urllib.request.Request(accel_url(url), headers=h)
            with urllib.request.urlopen(req, timeout=30) as r, open(tmp, "wb") as f:
                total = int(r.headers.get("Content-Length", 0))
                got = 0
                while True:
                    chunk = r.read(262144)
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
                    if total:
                        status("%d%% (%s)" % (got * 100 // total, human_size(got)))
                    else:
                        status(human_size(got))
            os.replace(tmp, dest)
            status("完成: " + os.path.basename(dest))
            GLib.idle_add(self.msg, "下载完成: " + name)
        except Exception as e:
            status("失败: " + str(e)[:100])

    def set_row(self, it, col, val):
        try:
            self.dstore.set_value(it, col, val)
        except Exception:
            pass

    # ---------- 设置 ----------
    def page_settings(self):
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        v.set_border_width(16)
        v.pack_start(Gtk.Label(label="<b>GitHub 访问设置</b>", use_markup=True, xalign=0), False, False, 0)
        v.pack_start(Gtk.Label(label="公开仓库不需 token；不填时每小时约 60 次请求。"
                               "填 token 可提高限额，并能列出自己的私有仓库。", xalign=0,
                               wrap=True), False, False, 0)
        self.e_token = Gtk.Entry(text=CONF.get("token", ""))
        self.e_token.set_placeholder_text("GitHub Personal Access Token（可选）")
        self.e_token.set_visibility(False)
        self.e_token.set_size_request(-1, 56)
        v.pack_start(self.e_token, False, False, 0)
        b = Gtk.Button(label="保存 token")
        b.connect("clicked", self.on_save_token)
        b.set_size_request(-1, 60)
        v.pack_start(b, False, False, 0)
        v.pack_start(Gtk.Label(label="token 只保存在本机 ~/.config/mido-github/config.json",
                               xalign=0), False, False, 0)

        # 网络加速：只对 README / 镜像 / 下载生效，API 始终直连保护 token
        v.pack_start(Gtk.Label(label="<b>网络加速</b>（raw 文件与下载；API 始终直连）",
                               use_markup=True, xalign=0), False, False, 0)
        self.cmb_mirror = Gtk.ComboBoxText()
        for name in list(MIRRORS.keys()) + ["自定义"]:
            self.cmb_mirror.append_text(name)
        cur = CONF.get("mirror", "直连")
        idx = list(MIRRORS.keys()) + ["自定义"]
        self.cmb_mirror.set_active(idx.index(cur) if cur in idx else 0)
        self.cmb_mirror.set_size_request(-1, 52)
        self.cmb_mirror.connect("changed", self.on_save_mirror)
        v.pack_start(self.cmb_mirror, False, False, 0)
        self.e_mirror = Gtk.Entry(text=CONF.get("mirror_custom", ""))
        self.e_mirror.set_placeholder_text("自定义前缀，如 https://gh-proxy.com/")
        self.e_mirror.set_size_request(-1, 52)
        v.pack_start(self.e_mirror, False, False, 0)
        bb = Gtk.Button(label="保存自定义加速地址")
        bb.connect("clicked", self.on_save_mirror)
        bb.set_size_request(-1, 60)
        v.pack_start(bb, False, False, 0)
        v.pack_start(Gtk.Label(label="镜像可能失效，切换后重新进详情即可生效。",
                               xalign=0, wrap=True), False, False, 0)
        self.tab(v, "设置")

    def on_save_token(self, w):
        CONF["token"] = self.e_token.get_text().strip()
        save_conf(CONF)
        self.msg("token 已保存" if CONF["token"] else "token 已清空")

    def on_save_mirror(self, w):
        name = self.cmb_mirror.get_active_text() or "直连"
        CONF["mirror"] = name
        CONF["mirror_custom"] = self.e_mirror.get_text().strip()
        save_conf(CONF)
        self.msg("加速方式: " + name + ("（下次进详情生效）" if name != "直连" else ""))


def system_prefers_dark():
    import subprocess
    try:
        r = subprocess.run(
            ["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"],
            capture_output=True, text=True, timeout=5)
        return "dark" in (r.stdout or "").lower()
    except Exception:
        return False


def main():
    if system_prefers_dark():
        Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", True)
    provider = Gtk.CssProvider()
    # 中文 + emoji 字体回退，避免特殊符号显示成方框/错误字符
    provider.load_from_data(b"""
        .repo { font-size: 22px; font-weight: bold; }
        button { font-size: 18px; min-height: 56px; }
        entry { font-size: 17px; }
        label { font-size: 16px; }
        treeview { font-size: 15px; }
        notebook tab label { font-size: 17px; padding: 8px 12px; }
        * { font-family: 'Noto Sans CJK SC', 'Noto Color Emoji', 'DejaVu Sans', sans-serif; }
    """)
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    app = App()   # 保持引用，避免窗口对象被提前回收
    app.show_all()
    Gtk.main()


if __name__ == "__main__":
    main()
