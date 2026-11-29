#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""mido-bili - B站客户端 GTK3 触屏前端
搜索 / 在线播放(mpv) / 下载(yt-dlp)，纯用户态运行，无需 root 后端。
依赖: python3-gi, gir1.2-gtk-3.0, mpv, yt-dlp
"""
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, GLib, GdkPixbuf
import json, os, re, subprocess, threading, hashlib
import urllib.request

CONF_DIR = os.path.expanduser("~/.config/mido-bili")
CONF_FILE = os.path.join(CONF_DIR, "config.json")
THUMB_DIR = os.path.join(CONF_DIR, "thumbs")
os.makedirs(CONF_DIR, exist_ok=True)
os.makedirs(THUMB_DIR, exist_ok=True)

DEFAULT_CONF = {
    "download_dir": os.path.expanduser("~/Videos"),
    "quality": "720",
    "hwdec": True,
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


def search_bili(kw, n, cb):
    """后台调 yt-dlp 搜索，cb(ok, items, err) 主线程回调。"""
    def work():
        try:
            p = subprocess.run(
                ["yt-dlp", "--flat-playlist", "--dump-json",
                 "--no-warnings", "bilisearch%d:%s" % (n, kw)],
                capture_output=True, text=True, timeout=180)
        except Exception as e:
            GLib.idle_add(cb, False, [], str(e))
            return
        items = []
        for line in p.stdout.splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                e = json.loads(line)
            except Exception:
                continue
            thumb = None
            for t in reversed(e.get("thumbnails") or []):
                u = t.get("url") if isinstance(t, dict) else t
                if u:
                    thumb = u
                    break
            vid = e.get("url") or e.get("id") or ""
            if vid and not vid.startswith("http"):
                vid = "https://www.bilibili.com/video/" + vid
            if not vid:
                continue
            items.append({
                "title": e.get("title") or "?",
                "url": vid,
                "dur": fmt_dur(e.get("duration")),
                "up": e.get("uploader") or e.get("uploader_id") or "",
                "thumb": thumb,
            })
        err = ""
        if p.stderr.strip():
            err = p.stderr.strip().splitlines()[-1][:200]
        GLib.idle_add(cb, bool(items), items, err)
    threading.Thread(target=work, daemon=True).start()


def fetch_thumb(url, cb):
    """下载缩略图到缓存（B站图床必须带 Referer），cb(path) 主线程回调。"""
    def work():
        path = os.path.join(THUMB_DIR, hashlib.md5(url.encode()).hexdigest() + ".jpg")
        if not os.path.exists(path):
            try:
                req = urllib.request.Request(url, headers={
                    "User-Agent": "Mozilla/5.0",
                    "Referer": "https://www.bilibili.com/"})
                with urllib.request.urlopen(req, timeout=25) as r, open(path, "wb") as f:
                    f.write(r.read(300000))
            except Exception:
                GLib.idle_add(cb, None)
                return
        GLib.idle_add(cb, path)
    threading.Thread(target=work, daemon=True).start()


class DownloadItem:
    def __init__(self, title, url):
        self.title = title
        self.url = url
        self.proc = None
        self.bar = None
        self.status = None


class App(Gtk.Window):
    def __init__(self):
        Gtk.Window.__init__(self, title="mido 哔哩哔哩")
        self.set_default_size(720, 1280)
        self.set_border_width(8)
        self.cfg = load_conf()
        self.player = None
        self.downloads = []
        self.notebook = Gtk.Notebook()
        self.statusbar = Gtk.Statusbar()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.pack_start(self.notebook, True, True, 0)
        box.pack_start(self.statusbar, False, False, 0)
        self.add(box)
        self.cid = self.statusbar.get_context_id("m")
        self.page_search()
        self.page_downloads()
        self.page_settings()
        self.connect("destroy", Gtk.main_quit)

    def tab(self, widget, label):
        self.notebook.append_page(widget, Gtk.Label(label=label))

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
        self.result_list.set_selection_mode(Gtk.SelectionMode.NONE)
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sw.set_overlay_scrolling(False)
        sw.add(self.result_list)
        sw.set_vexpand(True)
        v.pack_start(sw, True, True, 0)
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
        self.search_state.set_text("共 %d 条结果" % len(items))
        self.msg("搜索完成")
        for it in items:
            self.add_result_row(it)

    def add_result_row(self, it):
        row = Gtk.ListBoxRow()
        row.set_margin_top(4)
        row.set_margin_bottom(4)
        h = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        h.set_border_width(6)

        img = Gtk.Image()
        img.set_size_request(150, 94)
        h.pack_start(img, False, False, 0)

        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        title = Gtk.Label(label=it["title"])
        title.set_halign(Gtk.Align.START)
        title.set_ellipsize(3)  # PANGO_ELLIPSIZE_END
        title.set_max_width_chars(24)
        title.set_lines(2)
        title.set_line_wrap(True)
        meta = Gtk.Label(label=" ".join(x for x in (it["up"], it["dur"]) if x))
        meta.set_halign(Gtk.Align.START)
        meta.set_opacity(0.65)
        v.pack_start(title, False, False, 0)
        v.pack_start(meta, False, False, 0)
        h.pack_start(v, True, True, 0)

        bts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        bplay = Gtk.Button(label="播放")
        bplay.set_size_request(72, 44)
        bplay.connect("clicked", lambda b, u=it["url"]: self.play(u))
        bdl = Gtk.Button(label="下载")
        bdl.set_size_request(72, 44)
        bdl.connect("clicked", lambda b, t=it["title"], u=it["url"]: self.download(t, u))
        bts.pack_start(bplay, False, False, 0)
        bts.pack_start(bdl, False, False, 0)
        h.pack_start(bts, False, False, 0)

        row.add(h)
        self.result_list.add(row)
        row.show_all()

        if it.get("thumb"):
            def done(path, im=img):
                if path:
                    try:
                        pb = GdkPixbuf.Pixbuf.new_from_file_at_size(path, 150, 94)
                        im.set_from_pixbuf(pb)
                    except Exception:
                        pass
            fetch_thumb(it["thumb"], done)

    # ---------- 播放 ----------
    def play(self, url):
        fmt = QUALITY_FMT.get(self.cfg.get("quality", "720"), QUALITY_FMT["720"])
        args = ["mpv", "--ytdl-format=" + fmt]
        args.append("--hwdec=auto-safe" if self.cfg.get("hwdec") else "--hwdec=no")
        args.append(url)
        if self.player and self.player.poll() is None:
            self.player.terminate()
        try:
            with open(os.devnull, "wb") as dn:
                self.player = subprocess.Popen(
                    args, stdout=dn, stderr=dn,
                    preexec_fn=os.setpgrp)
            self.msg("mpv 播放中")
        except Exception as e:
            self.msg("播放失败：%s" % e)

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
        bar.set_hexpand(True)
        cancel = Gtk.Button(label="停")
        cancel.set_size_request(52, 40)
        cancel.connect("clicked", lambda b, it=item: self.cancel_download(it))
        h.pack_start(bar, True, True, 0)
        h.pack_start(cancel, False, False, 0)
        v.pack_start(lbl, False, False, 0)
        v.pack_start(h, False, False, 0)
        row.add(v)
        self.dl_list.add(row)
        row.show_all()
        self.dl_empty.hide()
        item.bar = bar
        self.downloads.append(item)
        self.notebook.set_current_page(1)
        self.start_download(item)

    def start_download(self, item):
        fmt = QUALITY_FMT.get(self.cfg.get("quality", "720"), QUALITY_FMT["720"])
        d = self.cfg.get("download_dir") or DEFAULT_CONF["download_dir"]
        os.makedirs(d, exist_ok=True)
        args = ["yt-dlp", "--newline", "--no-warnings", "-f", fmt,
                "-o", os.path.join(d, "%(title)s.%(ext)s"), item.url]
        try:
            item.proc = subprocess.Popen(
                args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, preexec_fn=os.setpgrp)
        except Exception as e:
            item.bar.set_text("失败：%s" % e)
            return
        self.msg("下载中…")
        pat = re.compile(r"(\d+(?:\.\d+)?)%")

        def reader():
            last = 0.0
            for line in item.proc.stdout:
                m = pat.search(line)
                if m:
                    try:
                        last = float(m.group(1))
                    except Exception:
                        pass
            rc = item.proc.wait()
            done = rc == 0
            GLib.idle_add(self.dl_finished, item, last, done)

        threading.Thread(target=reader, daemon=True).start()

    def dl_finished(self, item, pct, done):
        if done:
            item.bar.set_fraction(1.0)
            item.bar.set_text("完成")
            self.msg("下载完成")
        elif item.proc and item.proc.returncode not in (0, None):
            item.bar.set_text("已取消")
            self.msg("下载已取消")
        else:
            item.bar.set_text("失败 %d%%" % int(pct))
            self.msg("下载失败")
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

        self.hw_chk = Gtk.CheckButton(label="硬件解码（花屏/卡死时关闭）")
        self.hw_chk.set_active(bool(self.cfg.get("hwdec", True)))
        v.pack_start(self.hw_chk, False, False, 0)

        bsave = Gtk.Button(label="保存设置")
        bsave.connect("clicked", self.on_save_conf)
        v.pack_start(bsave, False, False, 0)

        hint = Gtk.Label(
            label="提示：B站防爬策略更新可能导致搜索/下载失效，\n"
                  "升级系统里的 yt-dlp 可修复。默认搜索 20 条。")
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
        dlg.set_create_folders(True)  # 允许在浏览时直接新建文件夹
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
        self.cfg["download_dir"] = d
        self.cfg["quality"] = q
        self.cfg["hwdec"] = bool(self.hw_chk.get_active())
        save_conf(self.cfg)
        self.msg("设置已保存：下载到 %s" % d)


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
    from gi.repository import Gdk
    # Phosh 后台缩略图按 app_id 匹配 .desktop，默认 gui.py 会显示 ?
    GLib.set_prgname("mido-bili")
    GLib.set_application_name("哔哩哔哩")
    if system_prefers_dark():
        Gtk.Settings.get_default().set_property(
            "gtk-application-prefer-dark-theme", True)
    apply_css()
    win = App()
    win.show_all()
    Gtk.main()
