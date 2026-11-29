#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""mido-pinyin - 手机本地拼音选字面板
输入拼音 -> 显示候选汉字/词组 -> 点选拼成句子 -> 复制，
然后在任意 App 输入框长按粘贴。不依赖网络、不依赖系统输入法框架。
数据来自 pypinyin 词典（MIT），已按现代汉语常用度排序。
"""
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, Gdk, GLib
import json, os, signal
import subprocess, time
import pinyin_core

LIB = "/usr/local/lib/mido-pinyin"
ENGINE = pinyin_core.PinyinEngine()

PAGE = 24          # 每页候选数
COLS = 6           # 网格列数（触屏大按钮）

# 剪贴板持有守护：Wayland 下源进程退出=剪贴板丢失，
# 复制时启动一个独立小进程持有内容，主程序可安全退出。
SHARE = os.path.expanduser("~/.local/share/mido-pinyin")
HOLDER_TXT = os.path.join(SHARE, "clipboard.txt")
HOLDER_PID = os.path.join(SHARE, "clipboard-holder.pid")


def own_clipboard(text):
    """设置剪贴板，并交给常驻守护进程持有，避免退出后内容消失。"""
    Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(text, -1)
    try:
        os.makedirs(SHARE, exist_ok=True)
        # 结束上一个守护进程，避免多个进程同时抢剪贴板
        try:
            with open(HOLDER_PID) as f:
                old = int(f.read().strip())
            os.kill(old, signal.SIGTERM)
        except Exception:
            pass
        with open(HOLDER_TXT, "w", encoding="utf-8") as f:
            f.write(text)
        devnull = open(os.devnull, "wb")
        p = subprocess.Popen(
            ["/usr/bin/python3", os.path.join(LIB, "clipboard_holder.py"), HOLDER_TXT],
            stdin=devnull, stdout=devnull, stderr=devnull, start_new_session=True)
        devnull.close()
        with open(HOLDER_PID, "w") as f:
            f.write(str(p.pid))
    except Exception:
        # 守护失败也不影响本进程内的复制
        pass


class App(Gtk.Window):
    def __init__(self):
        Gtk.Window.__init__(self, title="拼音选字")
        self.set_default_size(720, 1280)
        self.set_border_width(8)
        self.page = 0
        self.cands = []

        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        v.set_border_width(10)
        self.add(v)

        # 输入拼音
        self.entry = Gtk.Entry()
        self.entry.set_placeholder_text("输入拼音开头即可预测，如 nih / xiex")
        self.entry.connect("changed", self.on_input)
        self.entry.connect("activate", self.on_first_candidate)
        v.pack_start(self.entry, False, False, 0)

        self.info = Gtk.Label(label="输入拼音后点选汉字；可连续选字组词")
        self.info.set_halign(Gtk.Align.START)
        v.pack_start(self.info, False, False, 0)

        # 候选网格
        self.grid = Gtk.Grid()
        self.grid.set_column_homogeneous(True)
        self.grid.set_row_spacing(6)
        self.grid.set_column_spacing(6)
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sw.set_overlay_scrolling(False)
        sw.add(self.grid)
        sw.set_vexpand(True)
        v.pack_start(sw, True, True, 0)

        # 翻页
        nav = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        bprev = Gtk.Button(label="上一页")
        bprev.connect("clicked", self.on_page, -1)
        bnext = Gtk.Button(label="下一页")
        bnext.connect("clicked", self.on_page, 1)
        self.page_lbl = Gtk.Label(label="第 1 页")
        nav.pack_start(bprev, True, True, 0)
        nav.pack_start(self.page_lbl, True, True, 0)
        nav.pack_start(bnext, True, True, 0)
        v.pack_start(nav, False, False, 0)

        # 结果区
        bresult = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.result = Gtk.Entry()
        self.result.set_placeholder_text("选中的文字会出现在这里")
        self.result.set_size_request(-1, 64)
        self.result.get_style_context().add_class("pinyin-result")
        bcopy = Gtk.Button(label="复制")
        bcopy.set_size_request(120, 64)
        bcopy.connect("clicked", self.on_copy)
        bresult.pack_start(self.result, True, True, 0)
        bresult.pack_start(bcopy, False, False, 0)
        v.pack_start(bresult, False, False, 0)

        ops = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        bdel = Gtk.Button(label="删一字")
        bdel.connect("clicked", self.on_backspace)
        bclear = Gtk.Button(label="清空")
        bclear.connect("clicked", self.on_clear)
        bdone = Gtk.Button(label="复制并退出")
        bdone.connect("clicked", self.on_copy_exit)
        self.b_cloud = Gtk.Button(label="云拼音:开" if ENGINE.cloud_enabled else "云拼音:关")
        self.b_cloud.connect("clicked", self.on_cloud)
        for b in (bdel, bclear, bdone, self.b_cloud):
            ops.pack_start(b, True, True, 0)
        v.pack_start(ops, False, False, 0)

        self.connect("destroy", Gtk.main_quit)
        self.render()

    def on_input(self, w):
        self.page = 0
        self.render()

    def on_page(self, w, direction):
        total_pages = max(1, (len(self.cands) + PAGE - 1) // PAGE)
        self.page = (self.page + direction) % total_pages
        self.render()

    def candidates(self):
        """复用 pinyin_core：本地词库 + 用户习惯排序，可选云候选。"""
        return ENGINE.candidates(self.entry.get_text(), limit=24,
                                 with_cloud=ENGINE.cloud_enabled)

    def on_cloud(self, w):
        ENGINE.set_cloud(not ENGINE.cloud_enabled)
        self.b_cloud.set_label("云拼音:开" if ENGINE.cloud_enabled else "云拼音:关")
        self.render()

    def render(self):
        for c in self.grid.get_children():
            self.grid.remove(c)
        self.cands = self.candidates()
        total_pages = max(1, (len(self.cands) + PAGE - 1) // PAGE)
        self.page_lbl.set_label("第 %d/%d 页" % (self.page + 1, total_pages))
        if not self.cands:
            self.info.set_label("输入拼音后点选汉字；可连续选字组词")
            self.grid.attach(Gtk.Label(label="无候选字，试试拼音开头，如 nih 出你好"), 0, 0, COLS, 1)
            return
        self.info.set_label("共 %d 个候选，点字加入下方文本框" % len(self.cands))
        start = self.page * PAGE
        chunk = self.cands[start:start + PAGE]
        for i, ch in enumerate(chunk):
            b = Gtk.Button(label=ch)
            b.get_style_context().add_class("pinyin-cand")
            b.set_size_request(90, 76)
            b.connect("clicked", self.on_pick, ch)
            self.grid.attach(b, i % COLS, i // COLS, 1, 1)
        self.grid.show_all()

    def on_pick(self, w, ch):
        self.result.set_text(self.result.get_text() + ch)
        ENGINE.learn(ch)      # 学习用户习惯：选过的词下次优先
        # 选字后清空拼音框，方便下一个字
        self.entry.set_text("")

    def on_first_candidate(self, w):
        if self.cands:
            self.on_pick(None, self.cands[0])

    def on_backspace(self, w):
        s = self.result.get_text()
        if s:
            self.result.set_text(s[:-1])

    def on_clear(self, w):
        self.result.set_text("")
        self.entry.set_text("")

    def on_copy(self, w):
        text = self.result.get_text()
        if not text:
            return
        own_clipboard(text)
        self.info.set_label("已复制：%s（到目标 App 长按粘贴）" % text[:20])

    def on_copy_exit(self, w):
        self.on_copy(w)
        # 给守护进程 0.4 秒接管剪贴板，再退出主程序
        GLib.timeout_add(400, self._quit)
        return True

    def _quit(self):
        Gtk.main_quit()
        return False


def _dark():
    try:
        r = subprocess.run(
            ["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"],
            capture_output=True, text=True, timeout=5)
        return "dark" in (r.stdout or "").lower()
    except Exception:
        return False


def main():
    GLib.set_prgname("mido-pinyin")
    GLib.set_application_name("拼音选字")
    if _dark():
        Gtk.Settings.get_default().set_property(
            "gtk-application-prefer-dark-theme", True)
    css = b"""
    button { font-size: 22px; min-height: 64px; }
    entry { font-size: 20px; }
    label { font-size: 17px; }
    .pinyin-result { font-size: 28px; }
    .pinyin-cand { font-size: 30px; }
    """
    provider = Gtk.CssProvider()
    provider.load_from_data(css)
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), provider,
        Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    App().show_all()
    try:
        with open(os.path.expanduser("~/.local/share/mido-pinyin-started"), "w") as f:
            f.write(time.strftime("%F %T") + " started OK\n")
    except Exception:
        pass
    Gtk.main()


if __name__ == "__main__":
    import traceback
    try:
        main()
    except Exception:
        # 崩溃写日志，避免"透明无窗口"却无从诊断
        log = os.path.expanduser("~/.local/share/mido-pinyin-error.log")
        try:
            os.makedirs(os.path.dirname(log), exist_ok=True)
            with open(log, "w", encoding="utf-8") as f:
                f.write(traceback.format_exc())
        except Exception:
            pass
        raise
