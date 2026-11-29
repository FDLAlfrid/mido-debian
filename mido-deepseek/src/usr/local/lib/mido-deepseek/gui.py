#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""mido-deepseek - DeepSeek 网页版独立客户端 (WebKitGTK, GTK3 触屏)
登录态独立持久化，复用 mido-webapp 的透明渲染回退参数。
"""
import os

# 必须在导入 GTK/WebKit 之前设置：Adreno 506 上 DMABUF 渲染会导致透明空白
os.environ.setdefault("WEBKIT_DISABLE_DMABUF_RENDERER", "1")
os.environ.setdefault("WEBKIT_DISABLE_COMPOSITING_MODE", "1")
os.environ.setdefault("GSK_RENDERER", "cairo")

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import Gtk, GLib, WebKit2, Gdk

HOME = "https://chat.deepseek.com/"
UA = ("Mozilla/5.0 (Linux; Android 13; Pixel 5) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36")
STORAGE = os.path.expanduser("~/.local/share/mido-deepseek")
os.makedirs(STORAGE, exist_ok=True)


class App(Gtk.Window):
    def __init__(self):
        Gtk.Window.__init__(self, title="DeepSeek")
        GLib.set_prgname("mido-deepseek")
        self.set_default_size(720, 1280)
        self.maximize()
        self.set_border_width(0)

        mgr = WebKit2.WebsiteDataManager(persistent_storage_path=STORAGE)
        ctx = WebKit2.WebContext.new_with_website_data_manager(mgr)
        self.view = WebKit2.WebView.new_with_context(ctx)
        st = self.view.get_settings()
        st.set_user_agent(UA)
        st.set_enable_smooth_scrolling(True)
        st.set_enable_javascript(True)
        self.view.set_zoom_level(1.15)
        self.view.connect("load-changed", self.on_load)
        self.view.connect("create", self.on_create)

        hb = Gtk.HeaderBar()
        hb.set_show_close_button(True)
        hb.set_title("DeepSeek")
        for icon, tip, fn in (
                ("go-previous-symbolic", "后退", lambda b: self.view.go_back()),
                ("go-next-symbolic", "前进", lambda b: self.view.go_forward()),
                ("view-refresh-symbolic", "刷新", lambda b: self.view.reload())):
            b = Gtk.Button.new_from_icon_name(icon, Gtk.IconSize.LARGE_TOOLBAR)
            b.set_tooltip_text(tip)
            b.connect("clicked", fn)
            hb.pack_start(b)
        for label, fn in (("首页/登录", lambda b: self.view.load_uri(HOME)),
                          ("新对话", self.new_chat)):
            b = Gtk.Button(label=label)
            b.set_size_request(-1, 52)
            b.connect("clicked", fn)
            hb.pack_end(b)
        self.set_titlebar(hb)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        box.pack_start(self.view, True, True, 0)
        self.status = Gtk.Label(label="正在打开 DeepSeek ...", xalign=0)
        self.status.set_size_request(-1, 34)
        box.pack_start(self.status, False, False, 0)
        self.add(box)
        self.view.load_uri(HOME)
        self.connect("delete-event", Gtk.main_quit)
        self.show_all()

    def on_load(self, view, event):
        if event == WebKit2.LoadEvent.STARTED:
            self.status.set_label("正在加载 ...")
        elif event == WebKit2.LoadEvent.FINISHED:
            self.status.set_label("已就绪 · 登录状态会保存在本机")

    def on_create(self, view, action):
        """登录弹窗（验证码/第三方）用新窗口打开，关闭后不影响主窗口。"""
        win = Gtk.Window(title="DeepSeek 登录")
        win.set_default_size(520, 800)
        w = WebKit2.WebView.new_with_related_view(view)
        w.connect("create", self.on_create)
        win.add(w)
        action.activate_with_widget(w, 0)
        win.show_all()
        return True

    def new_chat(self, b):
        # DeepSeek 首页即新对话入口
        self.view.load_uri(HOME)


def main():
    provider = Gtk.CssProvider()
    provider.load_from_data(b"""
        headerbar button { min-height: 48px; min-width: 48px; font-size: 16px; }
        label { font-size: 14px; }
    """)
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    App()
    Gtk.main()


if __name__ == "__main__":
    main()
