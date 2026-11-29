#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""mido-bili - B站客户端 GTK3 触屏前端
搜索 / 在线播放 / 下载(yt-dlp)，纯用户态运行，无需 root。
依赖: python3-gi, gir1.2-gtk-3.0, mpv, yt-dlp, ffmpeg
"""
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, GLib, Gdk, GdkPixbuf
import json, os, re, shutil, subprocess, threading, hashlib
import urllib.request
import bili_search
import bili_login
import bili_player
import bili_social
import qrcode
import io, time
try:
    from mido_update_btn import add_update_section
except Exception:
    add_update_section = None

CONF_DIR = os.path.expanduser("~/.config/mido-bili")
CONF_FILE = os.path.join(CONF_DIR, "config.json")
THUMB_DIR = os.path.join(CONF_DIR, "thumbs")
os.makedirs(CONF_DIR, exist_ok=True)
os.makedirs(THUMB_DIR, exist_ok=True)

UA = {"User-Agent": "Mozilla/5.0", "Referer": "https://www.bilibili.com/"}

DEFAULT_CONF = {
    "download_dir": os.path.expanduser("~/Videos"),
    "quality": "720",
    "hwdec": True,
    "player": "builtin",   # builtin / celluloid / mpv
    "danmaku": True,       # 内置播放器显示弹幕
    "fullscreen": False,   # 内置播放器默认窗口模式（控件可见）
}

QUALITY_FMT = {
    "1080": "bestvideo[height<=1080]+bestaudio/best[height<=1080]/best",
    "720": "bestvideo[height<=720]+bestaudio/best[height<=720]/best",
    "480": "bestvideo[height<=480]+bestaudio/best[height<=480]/best",
    "360": "bestvideo[height<=360]+bestaudio/best[height<=360]/best",
    "audio": "bestaudio/best",
}
QUALITY_LABELS = [("1080", "1080P 最高"), ("720", "720P"),
                  ("480", "480P 流畅"), ("360", "360P 省流"),
                  ("audio", "仅音频")]
PLAYER_LABELS = [("builtin", "内置播放器(带弹幕)"), ("celluloid", "Celluloid 外部"),
                 ("mpv", "mpv 外部")]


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


def detect_sd_mounts():
    """从 /proc/mounts 找 SD 卡类挂载点（vfat/exfat 的 mmcblk / media 路径）。"""
    out = []
    try:
        with open("/proc/mounts") as f:
            for line in f:
                parts = line.split()
                if len(parts) < 3:
                    continue
                dev, mnt, fstype = parts[0], parts[1], parts[2]
                if fstype not in ("vfat", "exfat", "ntfs", "fuseblk"):
                    continue
                if mnt in ("/", "/boot") or "snap" in mnt:
                    continue
                if "mmcblk1" in dev or "/media" in mnt or "/sdcard" in mnt:
                    out.append(mnt)
    except Exception:
        pass
    return out


def fmt_dur(sec):
    try:
        sec = int(sec)
    except Exception:
        return ""
    if sec <= 0:
        return ""
    m, s = divmod(sec, 60)
    if m >= 60:
        h, m = divmod(m, 60)
        return "%d:%02d:%02d" % (h, m, s)
    return "%d:%02d" % (m, s)


def fmt_count(n):
    try:
        n = int(n)
    except Exception:
        return "?"
    if n >= 100000000:
        return "%.1f亿" % (n / 1e8)
    if n >= 10000:
        return "%.1f万" % (n / 1e4)
    return str(n)


def search_bili(kw, n, cb):
    """后台调自研 WBI 签名搜索（节流+缓存+412退避），cb(ok, items, err)。"""
    def work():
        try:
            items = bili_search.search(kw)
            GLib.idle_add(cb, bool(items), items, "")
        except Exception as e:
            GLib.idle_add(cb, False, [], str(e))
    threading.Thread(target=work, daemon=True).start()


def fetch_thumb(url, cb):
    """下载缩略图到缓存（B站图床必须带 Referer），cb(path) 主线程回调。"""
    def work():
        if not url:
            GLib.idle_add(cb, None)
            return
        path = os.path.join(THUMB_DIR, hashlib.md5(url.encode()).hexdigest() + ".jpg")
        if not os.path.exists(path):
            try:
                data = bili_search.fetch_thumb(url)
                with open(path, "wb") as f:
                    f.write(data)
            except Exception:
                GLib.idle_add(cb, None)
                return
        GLib.idle_add(cb, path)
    threading.Thread(target=work, daemon=True).start()


def placeholder_pixbuf(w=150, h=94):
    """灰色占位图，避免显示 broken-image 问号。"""
    pb = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, w, h)
    pb.fill(0x808080ff)
    return pb


class DownloadItem:
    def __init__(self, title, url):
        self.title = title
        self.url = url
        self.proc = None
        self.bar = None
        self.btn = None
        self.cancel_btn = None


class App(Gtk.Window):
    def __init__(self):
        Gtk.Window.__init__(self, title="mido 哔哩哔哩")
        try:
            _scr = Gdk.Screen.get_default()
            _w = min(720, _scr.get_width())
            _h = min(1280, int(_scr.get_height() * 0.88))
            self.set_default_size(_w, _h)
        except Exception:
            self.set_default_size(720, 1000)
        self.set_border_width(8)
        self.cfg = load_conf()
        self.player_proc = None
        self.downloads = []
        self.notebook = Gtk.Notebook()
        self.statusbar = Gtk.Statusbar()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.pack_start(self.notebook, True, True, 0)
        box.pack_start(self.statusbar, False, False, 0)
        self.add(box)
        self.cid = self.statusbar.get_context_id("m")
        self.page_search()
        self.page_comments()
        self.page_history()
        self.page_fav()
        self.page_downloads()
        self.page_settings()
        self.page_update()
        self.connect("destroy", Gtk.main_quit)

    def tab(self, widget, label):
        self.notebook.append_page(widget, Gtk.Label(label=label))

    def page_update(self):
        """独立更新页，避免更新按钮被挤出屏幕。"""
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        v.set_border_width(16)
        if add_update_section:
            add_update_section(self, v, "mido-bili")
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sw.set_overlay_scrolling(False)
        sw.add(v)
        self.tab(sw, "更新")

    def msg(self, text):
        self.statusbar.pop(self.cid)
        self.statusbar.push(self.cid, text)

    # ---------- 搜索页 ----------
    def page_search(self):
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        v.set_border_width(10)

        h = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.search_entry = Gtk.Entry()
        self.search_entry.set_placeholder_text("搜索视频关键词…")
        self.search_entry.connect("activate", self.on_search)
        btn = Gtk.Button(label="搜索")
        btn.connect("clicked", self.on_search)
        h.pack_start(self.search_entry, True, True, 0)
        h.pack_start(btn, False, False, 0)
        v.pack_start(h, False, False, 0)

        self.search_state = Gtk.Label(label="")
        self.search_state.set_halign(Gtk.Align.START)
        v.pack_start(self.search_state, False, False, 0)

        self.result_list = Gtk.ListBox()
        self.result_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.result_list.connect("row-activated", self.on_result_info)
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sw.set_overlay_scrolling(False)
        sw.add(self.result_list)
        sw.set_vexpand(True)
        v.pack_start(sw, True, True, 0)

        hint = Gtk.Label(label="点结果行看简介详情；右侧按钮播放/下载")
        hint.set_opacity(0.6)
        hint.set_halign(Gtk.Align.START)
        v.pack_start(hint, False, False, 0)
        self.tab(v, "搜索")

    def on_search(self, w):
        kw = self.search_entry.get_text().strip()
        if not kw:
            return
        for c in self.result_list.get_children():
            self.result_list.remove(c)
        self.search_state.set_text("正在搜索「%s」…" % kw)
        self.msg("搜索中…")
        search_bili(kw, 20, self.on_search_done)

    def on_search_done(self, ok, items, err):
        if not ok:
            self.search_state.set_text("搜索失败" + (("：" + err) if err else ""))
            self.msg("搜索失败")
            return
        self.search_state.set_text("共 %d 条结果，封面加载中…" % len(items))
        self.msg("搜索完成，加载详情中")
        for it in items:
            self.add_result_row(it)

    def add_result_row(self, it):
        row = Gtk.ListBoxRow()
        row.set_margin_top(4)
        row.set_margin_bottom(4)
        h = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        h.set_border_width(6)

        img = Gtk.Image()
        img.set_from_pixbuf(placeholder_pixbuf())
        img.set_size_request(150, 94)
        h.pack_start(img, False, False, 0)

        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        v.set_hexpand(True)          # 占满剩余空间，把按钮挤到最右但不越界
        title = Gtk.Label(label=it["title"])
        title.set_halign(Gtk.Align.START)
        title.set_ellipsize(3)  # PANGO_ELLIPSIZE_END
        title.set_max_width_chars(18)
        title.set_line_wrap(True)
        title.set_lines(2)
        meta_parts = [x for x in (it["up"], it["dur"]) if x]
        meta_parts.append("播放 %s" % fmt_count(it.get("view", "")))
        meta_parts.append("弹幕 %s" % fmt_count(it.get("danmaku", "")))
        meta = Gtk.Label(label=" · ".join(x for x in meta_parts if x))
        meta.set_halign(Gtk.Align.START)
        meta.set_ellipsize(3)
        meta.set_max_width_chars(20)
        meta.set_opacity(0.65)
        v.pack_start(title, False, False, 0)
        v.pack_start(meta, False, False, 0)
        h.pack_start(v, True, True, 0)

        bts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        bts.set_size_request(76, -1)   # 固定按钮列宽度，长标题不再挤掉它
        bplay = Gtk.Button(label="播放")
        bplay.set_size_request(72, 44)
        bplay.connect("clicked", lambda b, u=it["url"], t=it["title"],
                      v=it.get("bvid", ""): self.play(u, t, v))
        bdl = Gtk.Button(label="下载")
        bdl.set_size_request(72, 44)
        bdl.connect("clicked", lambda b, t=it["title"], u=it["url"]: self.download(t, u))
        bts.pack_start(bplay, False, False, 0)
        bts.pack_start(bdl, False, False, 0)
        h.pack_start(bts, False, False, 0)

        row._item = it
        row._img = img
        row._meta = meta
        row.add(h)
        self.result_list.add(row)
        row.show_all()

        # 搜索已直接返回封面/简介/统计，只需下载封面图
        if it.get("thumb"):
            def got_thumb(path):
                if path:
                    try:
                        pb = GdkPixbuf.Pixbuf.new_from_file_at_size(path, 150, 94)
                        img.set_from_pixbuf(pb)
                    except Exception:
                        pass
            fetch_thumb(it["thumb"], got_thumb)

    def on_result_info(self, listbox, row):
        """点结果行弹出简介详情。"""
        it = getattr(row, "_item", None)
        if not it:
            return
        dlg = Gtk.Dialog(title="视频详情", transient_for=self, modal=True)
        dlg.add_buttons("关闭", Gtk.ResponseType.CLOSE)
        dlg.set_default_size(660, 700)
        box = dlg.get_content_area()
        box.set_spacing(10)
        box.set_border_width(14)
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        t = Gtk.Label(label="<b>%s</b>" % _esc(it["title"]))
        t.set_use_markup(True)
        t.set_halign(Gtk.Align.START)
        t.set_line_wrap(True)
        v.pack_start(t, False, False, 0)
        stats = " · ".join(x for x in (
            it["up"], it["dur"], "播放 %s" % fmt_count(it["view"]),
            "弹幕 %s" % fmt_count(it["danmaku"])) if x)
        st = Gtk.Label(label=stats)
        st.set_halign(Gtk.Align.START)
        st.set_opacity(0.7)
        v.pack_start(st, False, False, 0)
        dv = Gtk.Label(label=it.get("desc") or "（无简介）")
        dv.set_halign(Gtk.Align.START)
        dv.set_valign(Gtk.Align.START)
        dv.set_line_wrap(True)
        dv.set_selectable(False)
        v.pack_start(dv, False, False, 0)
        sw.add(v)
        box.pack_start(sw, True, True, 0)
        # 详情页直接跳评论/播放，省得手抄 BV 号
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        bcomment = Gtk.Button(label="看评论")
        bcomment.connect("clicked", lambda b, bv=it.get("bvid", ""): self.goto_comments(bv))
        bcomment.set_size_request(-1, 56)
        actions.pack_start(bcomment, True, True, 0)
        box.pack_start(actions, False, False, 0)
        box.show_all()
        dlg.run()
        dlg.destroy()

    def goto_comments(self, bvid):
        """从详情页跳到评论页并自动加载。"""
        if not bvid:
            return
        self.comment_entry.set_text(bvid)
        self.notebook.set_current_page(1)   # 评论页
        self.on_load_comments(None)

    # ---------- 播放 ----------
    def play(self, url, title="", bvid=""):
        pref = self.cfg.get("player", "builtin")
        cookies = bili_login.COOKIE_FILE if (
            bili_login.is_logged_in() and os.path.exists(bili_login.COOKIE_FILE)) else None

        if pref == "builtin":
            # 内置 libmpv 播放器（带弹幕）
            self.msg("打开内置播放器…")
            try:
                bili_player.open_player(
                    url, title, bvid=bvid,
                    quality=self.cfg.get("quality", "720"),
                    fullscreen=bool(self.cfg.get("fullscreen", False)),
                    cookie=cookies, hwdec=bool(self.cfg.get("hwdec", True)))
            except Exception as e:
                self.msg("内置播放器失败：%s，回退外部" % e)
                bili_player._fallback_external(url, cookies)
            return

        # 外部播放器
        fmt = QUALITY_FMT.get(self.cfg.get("quality", "720"), QUALITY_FMT["720"])
        use_cell = pref == "celluloid"
        if use_cell:
            args = ["celluloid", "--new-window"]
            if cookies:
                args.append("--mpv-ytdl-raw-options=cookies=" + cookies)
            args.append(url)
        else:
            args = ["mpv", "--ytdl-format=" + fmt]
            if cookies:
                args.append("--ytdl-raw-options=cookies=" + cookies)
            if self.cfg.get("fullscreen", False):
                args.append("--fullscreen")
            args.append("--hwdec=auto-safe" if self.cfg.get("hwdec")
                        else "--hwdec=no")
            args.append(url)
        try:
            with open(os.devnull, "wb") as dn:
                self.player_proc = subprocess.Popen(
                    args, stdout=dn, stderr=dn, preexec_fn=os.setpgrp)
            self.msg("已启动 %s 播放" % ("Celluloid" if use_cell else "mpv"))
        except Exception as e:
            self.msg("播放失败：%s" % e)

    # ---------- 通用：视频列表行（历史/收藏共用） ----------
    def video_row(self, it, meta_text=""):
        """构造一个带封面+标题+播放按钮的视频行，返回 (row, img)。"""
        row = Gtk.ListBoxRow()
        h = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        h.set_border_width(6)
        img = Gtk.Image()
        img.set_from_pixbuf(placeholder_pixbuf())
        img.set_size_request(150, 94)
        h.pack_start(img, False, False, 0)
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        v.set_hexpand(True)
        title = Gtk.Label(label=it.get("title", ""))
        title.set_halign(Gtk.Align.START)
        title.set_ellipsize(3)
        title.set_max_width_chars(20)
        title.set_line_wrap(True)
        title.set_lines(2)
        meta = Gtk.Label(label=meta_text or it.get("up", ""))
        meta.set_halign(Gtk.Align.START)
        meta.set_ellipsize(3)
        meta.set_opacity(0.65)
        v.pack_start(title, False, False, 0)
        v.pack_start(meta, False, False, 0)
        h.pack_start(v, True, True, 0)
        bplay = Gtk.Button(label="播放")
        bplay.set_size_request(72, 48)
        bplay.connect("clicked", lambda b, u=it.get("url", ""), t=it.get("title", ""),
                      vd=it.get("bvid", ""): self.play(u, t, vd))
        h.pack_start(bplay, False, False, 0)
        row.add(h)
        if it.get("thumb"):
            def got_thumb(path, img=img):
                if path:
                    try:
                        img.set_from_pixbuf(GdkPixbuf.Pixbuf.new_from_file_at_size(path, 150, 94))
                    except Exception:
                        pass
            fetch_thumb(it["thumb"], got_thumb)
        return row, img

    # ---------- 评论页 ----------
    def page_comments(self):
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        v.set_border_width(10)
        h = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.comment_entry = Gtk.Entry()
        self.comment_entry.set_placeholder_text("输入 BV 号，如 BV1xx411c7mD")
        self.comment_entry.connect("activate", self.on_load_comments)
        b = Gtk.Button(label="看评论")
        b.connect("clicked", self.on_load_comments)
        h.pack_start(self.comment_entry, True, True, 0)
        h.pack_start(b, False, False, 0)
        v.pack_start(h, False, False, 0)

        self.comment_state = Gtk.Label(label="")
        self.comment_state.set_halign(Gtk.Align.START)
        v.pack_start(self.comment_state, False, False, 0)

        self.comment_list = Gtk.ListBox()
        self.comment_list.set_selection_mode(Gtk.SelectionMode.NONE)
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sw.set_overlay_scrolling(False)
        sw.add(self.comment_list)
        sw.set_vexpand(True)
        v.pack_start(sw, True, True, 0)

        bh = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.b_more_comments = Gtk.Button(label="加载更多评论")
        self.b_more_comments.connect("clicked", self.on_more_comments)
        self.b_more_comments.set_sensitive(False)
        bh.pack_start(self.b_more_comments, True, True, 0)
        v.pack_start(bh, False, False, 0)
        self._comment_next = ""
        self._comment_aid = 0
        self.tab(v, "评论")

    def on_load_comments(self, w):
        bvid = self.comment_entry.get_text().strip()
        if not bvid:
            self.msg("请输入 BV 号")
            return
        if not bvid.upper().startswith("BV"):
            bvid = bvid  # 允许直接粘完整链接串，后面正则提取
        m = re.search(r"BV[0-9A-Za-z]+", bvid)
        bvid = m.group(0) if m else bvid
        self.comment_state.set_label("正在获取评论…")
        self._comment_next = ""

        def work():
            try:
                aid = bili_social.aid_from_bvid(bvid)
                if not aid:
                    raise RuntimeError("找不到该视频，请检查 BV 号")
                cs, nxt = bili_social.comments(aid)
                GLib.idle_add(self.on_comments_done, aid, cs, nxt, None)
            except Exception as e:
                GLib.idle_add(self.on_comments_done, 0, [], "", str(e))

        threading.Thread(target=work, daemon=True).start()

    def on_more_comments(self, w):
        if not self._comment_aid or not self._comment_next:
            return
        self.comment_state.set_label("加载更多评论…")

        def work():
            try:
                cs, nxt = bili_social.comments(self._comment_aid, self._comment_next)
                GLib.idle_add(self.on_comments_done, self._comment_aid, cs, nxt, None, True)
            except Exception as e:
                GLib.idle_add(self.msg, "加载失败：%s" % e)

        threading.Thread(target=work, daemon=True).start()

    def on_comments_done(self, aid, items, nxt, err, append=False):
        if err:
            self.comment_state.set_label("获取失败：%s" % err)
            self.b_more_comments.set_sensitive(False)
            return False
        if not append:
            for c in self.comment_list.get_children():
                self.comment_list.remove(c)
            self._comment_aid = aid
        for c in items:
            row = Gtk.ListBoxRow()
            vb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            vb.set_border_width(8)
            head = Gtk.Label(label="%s  ·  %s赞" % (
                c["user"], fmt_count(c.get("like", 0))))
            head.set_halign(Gtk.Align.START)
            head.set_opacity(0.7)
            txt = Gtk.Label(label=c["text"] or "（无文字）")
            txt.set_halign(Gtk.Align.START)
            txt.set_line_wrap(True)
            vb.pack_start(head, False, False, 0)
            vb.pack_start(txt, False, False, 0)
            row.add(vb)
            self.comment_list.add(row)
            row.show_all()
        self.comment_state.set_label("已加载 %d 条评论" % len(self.comment_list.get_children()))
        self._comment_next = nxt
        self.b_more_comments.set_sensitive(bool(nxt))
        return False

    # ---------- 历史页 ----------
    def page_history(self):
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        v.set_border_width(10)
        h = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        b = Gtk.Button(label="刷新观看历史")
        b.connect("clicked", self.on_load_history)
        b.set_size_request(-1, 56)
        h.pack_start(b, True, True, 0)
        self.b_more_history = Gtk.Button(label="更多")
        self.b_more_history.connect("clicked", self.on_more_history)
        self.b_more_history.set_sensitive(False)
        h.pack_start(self.b_more_history, False, False, 0)
        v.pack_start(h, False, False, 0)

        self.history_state = Gtk.Label(label="登录后点「刷新观看历史」")
        self.history_state.set_halign(Gtk.Align.START)
        v.pack_start(self.history_state, False, False, 0)

        self.history_list = Gtk.ListBox()
        self.history_list.set_selection_mode(Gtk.SelectionMode.NONE)
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sw.set_overlay_scrolling(False)
        sw.add(self.history_list)
        sw.set_vexpand(True)
        v.pack_start(sw, True, True, 0)
        self._history_cur = {}
        self.tab(v, "历史")

    def on_load_history(self, w):
        self.history_state.set_label("正在获取历史…")
        self._history_cur = {}
        def work():
            try:
                items, cur = bili_social.history()
                GLib.idle_add(self.on_history_done, items, cur, None)
            except Exception as e:
                GLib.idle_add(self.on_history_done, [], {}, str(e))
        threading.Thread(target=work, daemon=True).start()

    def on_more_history(self, w):
        cur = self._history_cur
        if not cur:
            return
        self.history_state.set_label("加载更多…")
        def work():
            try:
                items, nc = bili_social.history(cur.get("max", 0), cur.get("business", ""))
                GLib.idle_add(self.on_history_done, items, nc, None, True)
            except Exception as e:
                GLib.idle_add(self.msg, "加载失败：%s" % e)
        threading.Thread(target=work, daemon=True).start()

    def on_history_done(self, items, cur, err, append=False):
        if err:
            self.history_state.set_label("获取失败：%s" % err)
            self.b_more_history.set_sensitive(False)
            return False
        if not append:
            for c in self.history_list.get_children():
                self.history_list.remove(c)
        for it in items:
            when = time.strftime("%m-%d %H:%M", time.localtime(it["view_at"])) if it["view_at"] else ""
            meta = " · ".join(x for x in (it.get("up", ""), when) if x)
            row, _ = self.video_row(it, meta)
            self.history_list.add(row)
        self.history_state.set_label("共 %d 条观看记录" % len(self.history_list.get_children()))
        self._history_cur = cur
        self.b_more_history.set_sensitive(bool(cur.get("max")))
        return False

    # ---------- 收藏页 ----------
    def page_fav(self):
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        v.set_border_width(10)
        h = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        b = Gtk.Button(label="刷新收藏夹")
        b.connect("clicked", self.on_load_fav)
        b.set_size_request(-1, 56)
        h.pack_start(b, True, True, 0)
        v.pack_start(h, False, False, 0)

        self.fav_state = Gtk.Label(label="登录后点「刷新收藏夹」")
        self.fav_state.set_halign(Gtk.Align.START)
        v.pack_start(self.fav_state, False, False, 0)

        self.fav_combo = Gtk.ComboBoxText()
        self.fav_combo.connect("changed", self.on_fav_folder)
        v.pack_start(self.fav_combo, False, False, 0)

        self.fav_list = Gtk.ListBox()
        self.fav_list.set_selection_mode(Gtk.SelectionMode.NONE)
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sw.set_overlay_scrolling(False)
        sw.add(self.fav_list)
        sw.set_vexpand(True)
        v.pack_start(sw, True, True, 0)
        self._fav_folders = []
        self._fav_page = 1
        self.tab(v, "收藏")

    def on_load_fav(self, w):
        self.fav_state.set_label("正在获取收藏夹…")
        def work():
            try:
                folders = bili_social.fav_folders()
                GLib.idle_add(self.on_fav_folders_done, folders, None)
            except Exception as e:
                GLib.idle_add(self.on_fav_folders_done, [], str(e))
        threading.Thread(target=work, daemon=True).start()

    def on_fav_folders_done(self, folders, err):
        if err:
            self.fav_state.set_label("获取失败：%s" % err)
            return False
        self._fav_folders = folders
        self.fav_combo.remove_all()
        for f in folders:
            self.fav_combo.append_text("%s（%s）" % (f["title"], fmt_count(f["count"])))
        if folders:
            self.fav_combo.set_active(0)
            self.fav_state.set_label("共 %d 个收藏夹" % len(folders))
        else:
            self.fav_state.set_label("没有收藏夹")
        return False

    def on_fav_folder(self, combo):
        idx = combo.get_active()
        if idx < 0 or idx >= len(self._fav_folders):
            return
        self._fav_page = 1
        self.load_fav_videos(self._fav_folders[idx]["id"], append=False)

    def load_fav_videos(self, media_id, append=False):
        self.fav_state.set_label("正在获取收藏视频…")
        page = self._fav_page
        def work():
            try:
                items, more = bili_social.fav_videos(media_id, page)
                GLib.idle_add(self.on_fav_videos_done, items, more, None, append)
            except Exception as e:
                GLib.idle_add(self.on_fav_videos_done, [], False, str(e), append)
        threading.Thread(target=work, daemon=True).start()

    def on_fav_videos_done(self, items, more, err, append=False):
        if err:
            self.fav_state.set_label("获取失败：%s" % err)
            return False
        if not append:
            for c in self.fav_list.get_children():
                self.fav_list.remove(c)
        for it in items:
            when = time.strftime("%m-%d", time.localtime(it["fav_time"])) if it["fav_time"] else ""
            meta = " · ".join(x for x in (it.get("up", ""), when) if x)
            row, _ = self.video_row(it, meta)
            self.fav_list.add(row)
        self.fav_state.set_label("共 %d 个视频%s" % (
            len(self.fav_list.get_children()), " · 可翻页" if more else ""))
        # 底部加"下一页"按钮
        for c in list(self.fav_list.get_children()):
            if getattr(c, "_is_more", False):
                self.fav_list.remove(c)
        if more:
            mr = Gtk.ListBoxRow()
            mr._is_more = True
            mb = Gtk.Button(label="下一页")
            mb.connect("clicked", self.on_fav_next_page)
            mb.set_size_request(-1, 56)
            mr.add(mb)
            self.fav_list.add(mr)
            mr.show_all()
        return False

    def on_fav_next_page(self, w):
        idx = self.fav_combo.get_active()
        if idx < 0 or idx >= len(self._fav_folders):
            return
        self._fav_page += 1
        self.load_fav_videos(self._fav_folders[idx]["id"], append=True)

    # ---------- 下载页 ----------
    def page_downloads(self):
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        v.set_border_width(10)
        self.dl_list = Gtk.ListBox()
        self.dl_list.set_selection_mode(Gtk.SelectionMode.NONE)
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sw.set_overlay_scrolling(False)
        sw.add(self.dl_list)
        sw.set_vexpand(True)
        self.dl_empty = Gtk.Label(label="暂无下载任务\n在搜索页点「下载」添加任务")
        self.dl_empty.set_justify(Gtk.Justification.CENTER)
        v.pack_start(self.dl_empty, True, True, 0)
        v.pack_start(sw, True, True, 0)
        self.tab(v, "下载")

    def download(self, title, url):
        item = DownloadItem(title[:40], url)
        row = Gtk.ListBoxRow()
        row.set_margin_top(4)
        row.set_margin_bottom(4)
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        v.set_border_width(8)
        lbl = Gtk.Label(label=item.title)
        lbl.set_halign(Gtk.Align.START)
        lbl.set_ellipsize(3)
        lbl.set_max_width_chars(34)
        h = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        bar = Gtk.ProgressBar()
        bar.set_show_text(True)
        bar.set_text("准备中…")
        bar.set_pulse_step(0.04)
        bar.set_hexpand(True)
        stop = Gtk.Button(label="停")
        stop.set_size_request(64, 40)
        stop.connect("clicked", lambda b, it=item: self.cancel_download(it))
        h.pack_start(bar, True, True, 0)
        h.pack_start(stop, False, False, 0)
        v.pack_start(lbl, False, False, 0)
        v.pack_start(h, False, False, 0)
        row.add(v)
        self.dl_list.add(row)
        row.show_all()
        self.dl_empty.hide()
        item.bar = bar
        item.cancel_btn = stop
        self.downloads.append(item)
        self.notebook.set_current_page(1)
        self.start_download(item)

    def start_download(self, item):
        fmt = QUALITY_FMT.get(self.cfg.get("quality", "720"), QUALITY_FMT["720"])
        d = self.cfg.get("download_dir") or DEFAULT_CONF["download_dir"]
        os.makedirs(d, exist_ok=True)
        args = ["yt-dlp", "--newline", "--no-warnings", "-f", fmt,
                "-o", os.path.join(d, "%(title)s.%(ext)s")]
        if bili_login.is_logged_in() and os.path.exists(bili_login.COOKIE_FILE):
            args += ["--cookies", bili_login.COOKIE_FILE]
        args.append(item.url)
        item.bar.set_text("连接中…")
        try:
            item.proc = subprocess.Popen(
                args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, preexec_fn=os.setpgrp)
        except Exception as e:
            item.bar.set_text("失败：%s" % e)
            self.set_retry(item)
            return
        self.msg("下载中…")
        pat = re.compile(r"(\d+(?:\.\d+)?)%")
        errpat = re.compile(r"ERROR:\s*(.+)")
        item.cancel_btn.set_label("停")
        try:
            item.cancel_btn.disconnect(item._cid)
        except Exception:
            pass
        item._cid = item.cancel_btn.connect(
            "clicked", lambda b, it=item: self.cancel_download(it))

        def reader():
            last = 0.0
            last_err = ""
            pulse = True
            for line in item.proc.stdout:
                m = pat.search(line)
                if m:
                    pulse = False
                    try:
                        last = float(m.group(1))
                        GLib.idle_add(item.bar.set_fraction, last / 100.0)
                        GLib.idle_add(item.bar.set_text, "下载中 %d%%" % int(last))
                    except Exception:
                        pass
                me = errpat.search(line)
                if me:
                    last_err = me.group(1)[:120]
                elif pulse and ("[download]" in line or "Destination" in line):
                    GLib.idle_add(item.bar.pulse)
            rc = item.proc.wait()
            done = rc == 0
            GLib.idle_add(self.dl_finished, item, last, done, last_err)

        threading.Thread(target=reader, daemon=True).start()

    def set_retry(self, item):
        item.cancel_btn.set_label("重试")
        try:
            item.cancel_btn.disconnect(item._cid)
        except Exception:
            pass
        item._cid = item.cancel_btn.connect(
            "clicked", lambda b, it=item: self.start_download(it))

    def dl_finished(self, item, pct, done, last_err=""):
        if done:
            item.bar.set_fraction(1.0)
            item.bar.set_text("完成")
            self.msg("下载完成")
        elif item.proc and item.proc.returncode not in (0, None):
            item.bar.set_text("已取消")
            self.msg("下载已取消")
            self.set_retry(item)
        else:
            txt = "失败 %d%%" % int(pct) if pct else "失败"
            if last_err:
                txt += "：" + last_err
            item.bar.set_text(txt)
            self.msg(txt)
            self.set_retry(item)
        return False

    def cancel_download(self, item):
        if item.proc and item.proc.poll() is None:
            item.proc.terminate()

    # ---------- 设置页 ----------
    def page_settings(self):
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        v.set_border_width(16)

        t = Gtk.Label(label="<b>设置</b>")
        t.set_use_markup(True)
        t.set_halign(Gtk.Align.START)
        v.pack_start(t, False, False, 0)

        # ---- 扫码登录区 ----
        llogin = Gtk.Label(label="<b>账号（扫码登录，可选）</b>")
        llogin.set_use_markup(True)
        llogin.set_halign(Gtk.Align.START)
        v.pack_start(llogin, False, False, 0)

        self.login_lbl = Gtk.Label(label="未登录（搜索/播放/下载无需登录）")
        self.login_lbl.set_halign(Gtk.Align.START)
        self.login_lbl.set_line_wrap(True)
        v.pack_start(self.login_lbl, False, False, 0)
        self._refresh_login_lbl()

        hlogin = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        blogin = Gtk.Button(label="扫码登录")
        blogin.set_size_request(-1, 56)
        blogin.connect("clicked", self.on_login)
        blogout = Gtk.Button(label="退出登录")
        blogout.set_size_request(-1, 56)
        blogout.connect("clicked", self.on_logout)
        hlogin.pack_start(blogin, True, True, 0)
        hlogin.pack_start(blogout, True, True, 0)
        v.pack_start(hlogin, False, False, 0)

        l1 = Gtk.Label(label="下载保存位置")
        l1.set_halign(Gtk.Align.START)
        v.pack_start(l1, False, False, 0)

        self.dir_combo = Gtk.ComboBoxText.new_with_entry()
        self.dir_combo.append_text(self.cfg.get("download_dir", ""))
        self.dir_combo.set_active(0)
        v.pack_start(self.dir_combo, False, False, 0)

        hsd = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        bsd = Gtk.Button(label="检测 SD 卡")
        bsd.connect("clicked", self.on_detect_sd)
        bsel = Gtk.Button(label="浏览目录")
        bsel.connect("clicked", self.on_browse_dir)
        hsd.pack_start(bsd, True, True, 0)
        hsd.pack_start(bsel, True, True, 0)
        v.pack_start(hsd, False, False, 0)

        bmkdir = Gtk.Button(label="新建目录")
        bmkdir.set_size_request(-1, 56)
        bmkdir.connect("clicked", self.on_mkdir)
        v.pack_start(bmkdir, False, False, 0)

        l2 = Gtk.Label(label="视频画质")
        l2.set_halign(Gtk.Align.START)
        v.pack_start(l2, False, False, 0)
        self.q_combo = Gtk.ComboBoxText()
        for _, lab in QUALITY_LABELS:
            self.q_combo.append_text(lab)
        for i, (k, lab) in enumerate(QUALITY_LABELS):
            if k == self.cfg.get("quality", "720"):
                self.q_combo.set_active(i)
                break
        v.pack_start(self.q_combo, False, False, 0)

        l3 = Gtk.Label(label="播放器")
        l3.set_halign(Gtk.Align.START)
        v.pack_start(l3, False, False, 0)
        self.p_combo = Gtk.ComboBoxText()
        for _, lab in PLAYER_LABELS:
            self.p_combo.append_text(lab)
        cur = self.cfg.get("player", "auto")
        for i, (k, lab) in enumerate(PLAYER_LABELS):
            if k == cur:
                self.p_combo.set_active(i)
                break
        if self.p_combo.get_active() < 0:
            self.p_combo.set_active(0)
        v.pack_start(self.p_combo, False, False, 0)

        self.dm_chk = Gtk.CheckButton(label="内置播放器显示弹幕")
        self.dm_chk.set_active(bool(self.cfg.get("danmaku", True)))
        v.pack_start(self.dm_chk, False, False, 0)

        self.fs_chk = Gtk.CheckButton(label="播放时全屏")
        self.fs_chk.set_active(bool(self.cfg.get("fullscreen", True)))
        v.pack_start(self.fs_chk, False, False, 0)

        self.hw_chk = Gtk.CheckButton(label="硬件解码（花屏/卡死时关闭）")
        self.hw_chk.set_active(bool(self.cfg.get("hwdec", True)))
        v.pack_start(self.hw_chk, False, False, 0)

        bsave = Gtk.Button(label="保存设置")
        bsave.connect("clicked", self.on_save_conf)
        v.pack_start(bsave, False, False, 0)

        hint = Gtk.Label(
            label="720P 及以上下载需要 ffmpeg 合流。\n"
                  "B站防爬策略更新可能导致搜索/下载失效，升级 yt-dlp 可修复。")
        hint.set_opacity(0.6)
        hint.set_halign(Gtk.Align.START)
        v.pack_start(hint, False, False, 0)
        self.tab(v, "设置")

    def on_detect_sd(self, w):
        mounts = detect_sd_mounts()
        model = self.dir_combo.get_model()
        while model.get_iter_first() is not None:
            self.dir_combo.remove(0)
        if mounts:
            for m in mounts:
                self.dir_combo.append_text(m)
            self.dir_combo.set_active(0)
            self.msg("检测到 SD 卡挂载点：%s" % "、".join(mounts))
        else:
            self.dir_combo.append_text(self.cfg.get("download_dir", ""))
            self.dir_combo.set_active(0)
            self.msg("未检测到 SD 卡挂载点")

    def on_browse_dir(self, w):
        dlg = Gtk.FileChooserDialog(
            "选择下载目录", self, Gtk.FileChooserAction.SELECT_FOLDER,
            ("取消", Gtk.ResponseType.CANCEL, "选择", Gtk.ResponseType.OK))
        dlg.set_create_folders(True)
        try:
            r = dlg.run()
            if r == Gtk.ResponseType.OK:
                model = self.dir_combo.get_model()
                while model.get_iter_first() is not None:
                    self.dir_combo.remove(0)
                self.dir_combo.append_text(dlg.get_filename())
                self.dir_combo.set_active(0)
        finally:
            dlg.destroy()

    def on_mkdir(self, w):
        """在当前下载目录下新建子目录。"""
        entry = self.dir_combo.get_child()
        parent = (entry.get_text().strip() if entry else "") or \
            self.cfg.get("download_dir") or DEFAULT_CONF["download_dir"]
        dlg = Gtk.Dialog(title="新建目录", transient_for=self, modal=True)
        dlg.add_buttons("取消", Gtk.ResponseType.CANCEL,
                        "创建", Gtk.ResponseType.OK)
        dlg.set_default_size(520, 220)
        box = dlg.get_content_area()
        box.set_spacing(10)
        box.set_border_width(12)
        info = Gtk.Label(label="在 %s 下新建文件夹" % parent)
        info.set_halign(Gtk.Align.START)
        info.set_ellipsize(3)
        ent = Gtk.Entry()
        ent.set_placeholder_text("输入文件夹名称")
        box.pack_start(info, False, False, 0)
        box.pack_start(ent, False, False, 0)
        box.show_all()
        try:
            if dlg.run() == Gtk.ResponseType.OK:
                name = ent.get_text().strip()
                if name:
                    newdir = os.path.join(parent, name)
                    try:
                        os.makedirs(newdir, exist_ok=True)
                        model = self.dir_combo.get_model()
                        while model.get_iter_first() is not None:
                            self.dir_combo.remove(0)
                        self.dir_combo.append_text(newdir)
                        self.dir_combo.set_active(0)
                        self.msg("已创建目录 %s" % newdir)
                    except Exception as e:
                        self.msg("创建失败：%s" % e)
        finally:
            dlg.destroy()

    def on_save_conf(self, w):
        entry = self.dir_combo.get_child()
        d = entry.get_text().strip() if entry else ""
        if not d:
            d = DEFAULT_CONF["download_dir"]
        q = "720"
        idx = self.q_combo.get_active()
        if idx >= 0:
            q = QUALITY_LABELS[idx][0]
        p = "auto"
        idx = self.p_combo.get_active()
        if idx >= 0:
            p = PLAYER_LABELS[idx][0]
        self.cfg["download_dir"] = d
        self.cfg["quality"] = q
        self.cfg["player"] = p
        self.cfg["fullscreen"] = bool(self.fs_chk.get_active())
        self.cfg["hwdec"] = bool(self.hw_chk.get_active())
        self.cfg["danmaku"] = bool(self.dm_chk.get_active())
        save_conf(self.cfg)
        self.msg("设置已保存：下载到 %s" % d)

    # ---------- 扫码登录 ----------
    def _refresh_login_lbl(self):
        if bili_login.is_logged_in():
            name = bili_login.uname() or "已登录"
            self.login_lbl.set_label("✓ 已登录：%s（高画质/会员视频可用）" % name)
        else:
            self.login_lbl.set_label("未登录（搜索/播放/下载无需登录）")

    def on_logout(self, w):
        bili_login.logout()
        self._refresh_login_lbl()
        self.msg("已退出登录，Cookie 已删除")

    def on_login(self, w):
        """弹出扫码登录对话框：生成二维码 → 显示 → 后台轮询。"""
        try:
            qr_url, key, op, jar = bili_login.generate()
        except Exception as e:
            self.msg("生成二维码失败：%s" % e)
            return

        dlg = Gtk.Dialog(title="扫码登录", transient_for=self, modal=True)
        dlg.add_buttons("取消", Gtk.ResponseType.CANCEL)
        dlg.set_default_size(560, 720)
        box = dlg.get_content_area()
        box.set_spacing(10)
        box.set_border_width(16)

        title = Gtk.Label(label="<b>用 B站 App 扫码登录</b>")
        title.set_use_markup(True)
        box.pack_start(title, False, False, 0)
        tip = Gtk.Label(label="打开 B站 App → 我的 → 扫一扫 → 扫描下方二维码\n"
                              "（图片看不清可点「刷新二维码」）")
        tip.set_line_wrap(True)
        tip.set_halign(Gtk.Align.START)
        tip.set_opacity(0.8)
        box.pack_start(tip, False, False, 0)

        img = Gtk.Image()
        img.set_size_request(360, 360)
        box.pack_start(img, False, False, 0)
        try:
            qr = qrcode.QRCode(box_size=8, border=2)
            qr.add_data(qr_url)
            qr.make(fit=True)
            pil = qr.make_image(fill_color="black", back_color="white").convert("RGB")
            buf = io.BytesIO()
            pil.save(buf, format="PNG")
            data = buf.getvalue()
            loader = GdkPixbuf.PixbufLoader.new_with_type("png")
            loader.write(data)
            loader.close()
            img.set_from_pixbuf(loader.get_pixbuf())
        except Exception as e:
            img.set_from_icon_name("image-missing", Gtk.IconSize.DIALOG)
            self.msg("二维码生成失败：%s" % e)

        state = Gtk.Label(label="等待扫码…")
        state.set_line_wrap(True)
        box.pack_start(state, False, False, 0)
        dlg.show_all()

        stop = {"flag": False}
        gen = {"n": 0}

        def poll_loop():
            """后台线程：每 3 秒轮询一次，主线程回调更新状态。"""
            for _ in range(60):  # 最多 3 分钟
                if stop["flag"]:
                    return
                time.sleep(3)
                if stop["flag"]:
                    return
                try:
                    code, msg, data = bili_login.poll(op, jar, key)
                except Exception as e:
                    GLib.idle_add(state.set_label, "网络错误，重试中…（%s）" % str(e)[:40])
                    continue
                if code == bili_login.WAIT_SCAN:
                    GLib.idle_add(state.set_label, "等待扫码…")
                elif code == bili_login.WAIT_CONFIRM:
                    GLib.idle_add(state.set_label, "已扫码，请在手机上点「确认登录」")
                elif code == bili_login.DENIED:
                    GLib.idle_add(state.set_label, "已拒绝授权，可关闭重试")
                    return
                elif code == bili_login.EXPIRED:
                    GLib.idle_add(state.set_label, "二维码已过期，请关闭后重试")
                    return
                elif code == bili_login.SUCCESS:
                    def ok():
                        try:
                            vals = bili_login.save_cookies(jar, uname=data.get("uname", ""))
                            self._refresh_login_lbl()
                            self.msg("登录成功，Cookie 已保存")
                        except Exception as e:
                            self.msg("保存 Cookie 失败：%s" % e)
                        dlg.response(Gtk.ResponseType.OK)
                    GLib.idle_add(ok)
                    return
                else:
                    GLib.idle_add(state.set_label, "状态：%s（%s）" % (code, msg))
            GLib.idle_add(state.set_label, "二维码超时，请关闭后重试")

        def on_destroy(d):
            stop["flag"] = True

        dlg.connect("destroy", on_destroy)
        threading.Thread(target=poll_loop, daemon=True).start()
        dlg.run()
        stop["flag"] = True
        dlg.destroy()


def _esc(s):
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def apply_css():
    css = b"""
    button { font-size: 19px; min-height: 48px; }
    entry { font-size: 18px; }
    label { font-size: 17px; }
    notebook tab label { font-size: 18px; padding: 8px 14px; }
    progressbar { min-height: 28px; }
    """
    provider = Gtk.CssProvider()
    provider.load_from_data(css)
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), provider,
        Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


def system_prefers_dark():
    try:
        r = subprocess.run(
            ["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"],
            capture_output=True, text=True, timeout=5)
        return "dark" in (r.stdout or "").lower()
    except Exception:
        return False


if __name__ == "__main__":
    # Phosh 后台缩略图按 app_id 匹配 .desktop，默认 gui.py 会显示 ?
    GLib.set_prgname("mido-bili")
    GLib.set_application_name("哔哩哔哩")
    if system_prefers_dark():
        Gtk.Settings.get_default().set_property(
            "gtk-application-prefer-dark-theme", True)
    apply_css()
    win = App()
    win.show_all()
    # 最大化：Phosh 键盘弹出时会缩小窗口高度而非整体上推，
    # 搜索框等顶部控件保持在屏幕内可见。
    win.maximize()
    Gtk.main()
