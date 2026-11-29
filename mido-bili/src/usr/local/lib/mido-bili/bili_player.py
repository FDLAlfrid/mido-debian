#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""mido-bili 内置播放器：GTK3 窗口 + libmpv 嵌入 + B站弹幕(ASS)。
- 视频：python3-mpv 用 wid 嵌入 Gtk.DrawingArea（Wayland 走 XWayland，失败回退独立窗口）
- 弹幕：下载 B站弹幕 XML(gzip) → 转 ASS → 作为外挂字幕叠加
- 控制：播放/暂停、进度拖动、音量、全屏，全部大按钮触屏友好
"""
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, GLib, Gdk
import os, re, gzip, zlib, io, html, threading, tempfile, subprocess, locale

import bili_search
import bili_login

# libmpv 需要 C locale 处理数字
try:
    locale.setlocale(locale.LC_NUMERIC, "C")
except Exception:
    pass

CACHE = os.path.expanduser("~/.config/mido-bili/danmaku")
os.makedirs(CACHE, exist_ok=True)


def _http_bytes(url, timeout=20):
    """按二进制下载，自动处理 gzip（弹幕接口是 gzip 压缩）。"""
    import urllib.request
    h = dict(bili_search.BASE_HEADERS)
    ck = bili_login.load_cookie_header()
    if ck:
        h["Cookie"] = ck
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read()
        enc = (r.headers.get("Content-Encoding") or "").lower()
    if enc == "gzip" or (data[:2] == b"\x1f\x8b"):
        try:
            data = gzip.decompress(data)
        except Exception:
            pass
    elif enc == "deflate":
        # B站弹幕接口用 deflate，不是 gzip
        try:
            data = zlib.decompress(data)
        except Exception:
            try:
                data = zlib.decompress(data, -15)  # raw deflate
            except Exception:
                pass
    return data


def get_cid(bvid):
    """bvid → cid（弹幕接口需要 cid）。"""
    body, _ = bili_search._get(
        "https://api.bilibili.com/x/web-interface/view?bvid=" + bvid)
    import json
    d = json.loads(body)
    return (d.get("data") or {}).get("cid")


def _ass_time(sec):
    """秒 → ASS 时间戳 H:MM:SS.cc。"""
    if sec < 0:
        sec = 0
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    cs = int((sec - int(sec)) * 100)
    return "%d:%02d:%02d.%02d" % (h, m, s, cs)


def _ass_color(dec):
    """B站十进制 RGB → ASS &HAABBGGRR&。"""
    try:
        n = int(dec) & 0xFFFFFF
    except Exception:
        n = 0xFFFFFF
    r = (n >> 16) & 0xFF
    g = (n >> 8) & 0xFF
    b = n & 0xFF
    return "&H00%02X%02X%02X&" % (b, g, r)


def fetch_danmaku_ass(bvid, cb):
    """后台下载弹幕并转 ASS，cb(path) 主线程回调。path 失败时为 None。"""
    def work():
        path = None
        try:
            cid = get_cid(bvid)
            if not cid:
                raise RuntimeError("无法获取 cid")
            raw = _http_bytes("https://comment.bilibili.com/%s.xml" % cid)
            text = raw.decode("utf-8", "replace")
            # <d p="时间,模式,字号,颜色,...">文字</d>
            items = re.findall(r'<d\s+p="([^"]*)"[^>]*>(.*?)</d>', text, re.S)
            lines = [
                "[Script Info]",
                "ScriptType: v4.00+",
                "PlayResX: 1280",
                "PlayResY: 720",
                "WrapStyle: 0",
                "",
                "[V4+ Styles]",
                "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding",
                "Style: Default,Sans,36,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,2,0,8,10,10,10,1",
                "",
                "[Events]",
                "Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text",
            ]
            for p, content in items:
                parts = p.split(",")
                if len(parts) < 4:
                    continue
                try:
                    t = float(parts[0])
                except Exception:
                    continue
                color = _ass_color(parts[3])
                mode = parts[1] if len(parts) > 1 else "1"
                txt = html.unescape(content).replace("\n", " ").replace("{", "(").replace("}", ")")
                txt = txt.replace("\\", "")
                if not txt.strip():
                    continue
                end = _ass_time(t + 8)
                start = _ass_time(t)
                # mode 1/2/3=滚动，4=底部，5=顶部，6/7=反转
                if mode in ("4",):
                    pos = "\\an2\\pos(640,680)"
                elif mode in ("5",):
                    pos = "\\an8\\pos(640,40)"
                else:
                    # 滚动：从右到左
                    pos = "\\an8\\move(1300,60,-300,60)"
                line = "Dialogue: 0,%s,%s,Default,,0,0,0,,{\\c%s%s}%s" % (
                    start, end, color, pos, txt)
                lines.append(line)
                if len(lines) > 3000:   # 限制数量，避免卡
                    break
            path = os.path.join(CACHE, bvid.replace("/", "_") + ".ass")
            with open(path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines))
        except Exception as e:
            path = None
            GLib.idle_add(_log_dm, "弹幕失败: %s" % e)
        GLib.idle_add(cb, path)

    def _log_dm(msg):
        print("[bili_player]", msg)
        return False

    threading.Thread(target=work, daemon=True).start()


class PlayerWindow(Gtk.Window):
    """内嵌 libmpv 的播放窗口，自带大控件。"""

    def __init__(self, url, title, bvid="", quality="720", fullscreen=False,
                 cookie=None, hwdec=True):
        Gtk.Window.__init__(self, title=title[:40] or "mido 播放器")
        self.set_default_size(720, 500)
        self.url = url
        self.bvid = bvid
        self.quality = quality
        self.cookie = cookie
        self.mpv = None
        self.ass_path = None
        self._seeking = False

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.add(box)

        # 视频显示区（必须先 show 才能拿 window xid）
        self.video = Gtk.DrawingArea()
        self.video.set_hexpand(True)
        self.video.set_vexpand(True)
        self.video.set_size_request(640, 360)
        self.video.modify_bg(Gtk.StateType.NORMAL, Gdk.Color(0, 0, 0))
        box.pack_start(self.video, True, True, 0)

        # 进度条
        self.scale = Gtk.Scale.new_with_range(
            Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        self.scale.set_draw_value(False)
        self.scale.connect("button-press-event", self._on_seek_start)
        self.scale.connect("button-release-event", self._on_seek_end)
        box.pack_start(self.scale, False, False, 0)

        # 控制按钮（大按钮，触屏友好）
        cb = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        cb.set_border_width(6)
        self.play_btn = Gtk.Button(label="暂停")
        self.play_btn.set_size_request(120, 60)
        self.play_btn.connect("clicked", self._toggle)
        bback = Gtk.Button(label="后退10秒")
        bback.set_size_request(140, 60)
        bback.connect("clicked", lambda w: self._seek_by(-10))
        bfw = Gtk.Button(label="前进10秒")
        bfw.set_size_request(140, 60)
        bfw.connect("clicked", lambda w: self._seek_by(10))
        self.dm_btn = Gtk.Button(label="弹幕:开")
        self.dm_btn.set_size_request(120, 60)
        self.dm_btn.connect("clicked", self._toggle_dm)
        bfull = Gtk.Button(label="全屏")
        bfull.set_size_request(100, 60)
        bfull.connect("clicked", lambda w: self._fullscreen())
        for b in (bback, self.play_btn, bfw, self.dm_btn, bfull):
            cb.pack_start(b, True, True, 0)
        box.pack_start(cb, False, False, 0)

        self.status = Gtk.Label(label="加载中…")
        self.status.set_halign(Gtk.Align.START)
        box.pack_start(self.status, False, False, 0)

        self.connect("destroy", self._on_destroy)
        self.show_all()

        # 启动 libmpv（窗口 show 之后）
        GLib.idle_add(self._init_player, fullscreen, hwdec)

        # 后台下弹幕
        if bvid:
            fetch_danmaku_ass(bvid, self._on_ass)

    def _init_player(self, fullscreen, hwdec):
        try:
            import mpv
            wid = None
            try:
                wid = str(self.video.get_property("window").get_xid())
            except Exception:
                wid = None
            opts = dict(
                ytdl=True,
                input_default_bindings=True,
                input_vo_keyboard=True,
                osc=False,             # 用我们自己的控件
                fullscreen=fullscreen,
                hwdec="auto-safe" if hwdec else "no",
                ytdl_format=QUALITY_FMT.get(self.quality, QUALITY_FMT["720"]),
                keep_open="yes",
            )
            if self.cookie and os.path.exists(self.cookie):
                opts["ytdl_raw_options"] = "cookies=%s" % self.cookie
            if wid:
                opts["wid"] = wid
            self.mpv = mpv.MPV(**opts)
            self.mpv.observe_property("time-pos", self._on_time)
            self.mpv.observe_property("pause", self._on_pause)
            self.mpv.play(self.url)
            self.status.set_label("播放中：" + (self.get_title() or ""))
            GLib.timeout_add(500, self._tick)
        except Exception as e:
            self.status.set_label("内置播放器失败：%s" % e)
            # 回退外部播放器
            GLib.idle_add(self._fallback)
        return False

    def _fallback(self):
        args = ["celluloid", "--new-window", self.url]
        if not subprocess.call(["which", "celluloid"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0:
            args = ["mpv", self.url]
        try:
            subprocess.Popen(args, preexec_fn=os.setpgrp)
            self.status.set_label("已调用外部播放器")
        except Exception as e:
            self.status.set_label("无法启动播放器：%s" % e)
        return False

    def _on_ass(self, path):
        self.ass_path = path
        if path and self.mpv:
            try:
                self.mpv.sub_add(path)
                self.status.set_label("弹幕已加载")
            except Exception:
                pass
        return False

    def _toggle_dm(self, w):
        if not self.mpv:
            return
        try:
            cur = self.mpv.sub_visibility
            new = False if cur else True
            self.mpv.sub_visibility = new
            self.dm_btn.set_label("弹幕:" + ("开" if new else "关"))
        except Exception:
            pass

    def _toggle(self, w):
        if self.mpv:
            try:
                self.mpv.pause = not self.mpv.pause
            except Exception:
                pass

    def _seek_by(self, sec):
        if self.mpv:
            try:
                self.mpv.command("seek", sec, "relative")
            except Exception:
                pass

    def _on_seek_start(self, w, e):
        self._seeking = True

    def _on_seek_end(self, w, e):
        self._seeking = False
        if self.mpv:
            try:
                pct = self.scale.get_value() / 100.0
                dur = self.mpv.duration or 0
                if dur > 0:
                    self.mpv.command("seek", pct * dur, "absolute")
            except Exception:
                pass

    def _on_time(self, name, value):
        if value is None:
            return
        GLib.idle_add(self._set_time, value)

    def _set_time(self, t):
        if self.mpv and not self._seeking:
            try:
                dur = self.mpv.duration or 0
                if dur > 0:
                    self.scale.set_value(t / dur * 100)
                self.status.set_label("%s / %s" % (_fmt(t), _fmt(dur)))
            except Exception:
                pass
        return False

    def _on_pause(self, name, value):
        def upd():
            self.play_btn.set_label("播放" if value else "暂停")
            return False
        GLib.idle_add(upd)

    def _tick(self):
        if self.mpv and not self.mpv.core_idle:
            return True
        return True   # 持续轮询，窗口关闭时随 destroy 结束

    def _fullscreen(self):
        try:
            self.set_fullscreen(not self.get_window().get_state() & Gdk.WindowState.FULLSCREEN)
        except Exception:
            pass

    def _on_destroy(self, w):
        if self.mpv:
            try:
                self.mpv.terminate()
            except Exception:
                pass
        Gtk.main_quit()


QUALITY_FMT = {
    "1080": "bestvideo[height<=1080]+bestaudio/best[height<=1080]/best",
    "720": "bestvideo[height<=720]+bestaudio/best[height<=720]/best",
    "480": "bestvideo[height<=480]+bestaudio/best[height<=480]/best",
    "360": "bestvideo[height<=360]+bestaudio/best[height<=360]/best",
    "audio": "bestaudio/best",
}


def _fmt(sec):
    try:
        sec = int(sec)
        return "%02d:%02d" % (sec // 60, sec % 60)
    except Exception:
        return "0:00"


def _fallback_external(url, cookie=None):
    """内置播放器彻底失败时，回退到外部播放器。"""
    args = ["celluloid", "--new-window"]
    if cookie and os.path.exists(cookie):
        args.append("--mpv-ytdl-raw-options=cookies=" + cookie)
    args.append(url)
    try:
        subprocess.Popen(args, preexec_fn=os.setpgrp)
    except Exception:
        subprocess.Popen(["mpv", url], preexec_fn=os.setpgrp)


def open_player(url, title, bvid="", quality="720", fullscreen=False,
                cookie=None, hwdec=True):
    """供 gui.py 调用：打开内置播放器窗口（独立 GTK main loop）。"""
    PlayerWindow(url, title, bvid, quality, fullscreen, cookie, hwdec)
    Gtk.main()
