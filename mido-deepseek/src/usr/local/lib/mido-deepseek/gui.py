#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""mido-deepseek - DeepSeek 内嵌客户端 (WebKitGTK, GTK3 触屏)

不依赖任何外部浏览器。WebKit 渲染控件嵌在自己的窗口里。
登录态独立持久化到 ~/.local/share/mido-deepseek。
0.3.0: 修复 realize 前 maximize 导致的透明空白；加入启动日志。
"""
import os, sys, traceback

LOG = os.path.expanduser("~/.local/share/mido-deepseek/start.log")
os.makedirs(os.path.dirname(LOG), exist_ok=True)


def log(msg):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (msg, ""))
    except Exception:
        pass


log("=== start 0.3.6 ===")
# 渲染模式：默认硬件加速。早期误判透明空白是 Adreno 问题加的软件回退
# 会让 WebKit 走纯 CPU 渲染，点击/输入延迟数秒像卡死。真因其实是 realize 前
# maximize（已修），默认不再强制回退。若透明空白复发，可写配置文件切回：
#   mkdir -p ~/.config/mido-deepseek && echo software > ~/.config/mido-deepseek/render-mode
RENDER_CONF = os.path.expanduser("~/.config/mido-deepseek/render-mode")
try:
    render_mode = open(RENDER_CONF).read().strip().lower()
except Exception:
    render_mode = ""
if render_mode == "software":
    os.environ["WEBKIT_DISABLE_DMABUF_RENDERER"] = "1"
    os.environ["WEBKIT_DISABLE_COMPOSITING_MODE"] = "1"
    os.environ["GSK_RENDERER"] = "cairo"
    log("render mode: SOFTWARE (config=%s) - slow! delete %s for hardware" %
        (RENDER_CONF, RENDER_CONF))
    log("WARNING: software rendering makes typing laggy. "
        "Only keep if hardware causes transparent window.")
else:
    log("render mode: HARDWARE (default)")

try:
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("WebKit2", "4.1")
    from gi.repository import Gtk, GLib, WebKit2, Gdk
    log("imports ok")
except Exception:
    log("IMPORT FAIL:\n" + traceback.format_exc())
    raise

HOME = "https://chat.deepseek.com/"
UA = ("Mozilla/5.0 (Linux; Android 13; Pixel 5) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36")
STORAGE = os.path.expanduser("~/.local/share/mido-deepseek/webdata")
os.makedirs(STORAGE, exist_ok=True)


class App(Gtk.Window):
    def __init__(self):
        Gtk.Window.__init__(self, title="DeepSeek")
        GLib.set_prgname("mido-deepseek")
        GLib.set_application_name("DeepSeek")
        self.set_default_size(720, 1280)
        self.set_border_width(0)
        log("window created")

        # 正确属性名是 base_data_directory / base_cache_directory；
        # 老写法 persistent_storage_path 在 4.1 上不存在，会直接抛 TypeError。
        # 任何一步失败都回退到默认 WebContext，保证窗口至少能显示、能加载。
        try:
            mgr = WebKit2.WebsiteDataManager(
                base_data_directory=STORAGE,
                base_cache_directory=STORAGE,
            )
            ctx = WebKit2.WebContext.new_with_website_data_manager(mgr)
            self.view = WebKit2.WebView.new_with_context(ctx)
            log("webcontext created with persistent storage")
        except Exception:
            log("custom webcontext failed, fallback to default:\n" + traceback.format_exc())
            self.view = WebKit2.WebView.new_with_context(WebKit2.WebContext.get_default())
            log("webview created with default context")
        st = self.view.get_settings()
        st.set_user_agent(UA)
        # 轻量模式：关掉滚动特效降低渲染负担；JavaScript 必须开否则页面不可用。
        # 方法名在不同 WebKitGTK 版本有差异，逐个 try 避免某个不存在就崩溃。
        def try_set(obj, name, val):
            try:
                getattr(obj, name)(val)
            except Exception:
                log("settings skip " + name)
        try_set(st, "set_enable_smooth_scrolling", False)
        try_set(st, "set_enable_javascript", True)
        try_set(st, "set_enable_accelerated_2d_canvas", False)
        try_set(st, "set_enable_webaudio", False)
        self.view.set_zoom_level(1.15)
        # 触屏下 WebView 默认可能拿不到键盘焦点，导致光标不出现、无法输入。
        # 显式声明可聚焦，并在 realize / 页面加载完成后抓取焦点。
        for fn in (lambda: self.view.set_can_focus(True),
                   lambda: self.view.set_focus_on_click(True),
                   lambda: self.view.grab_focus()):
            try:
                fn()
            except Exception:
                log("focus setup skip:\n" + traceback.format_exc())
        self.view.connect("realize", lambda w: self._focus())
        # 点任意位置先确保 WebView 有焦点，输入框光标才会出现
        self.view.connect("button-press-event", self.on_button_press)
        self.view.connect("load-changed", self.on_load)
        self.view.connect("create", self.on_create)
        log("webview created, focus requested")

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
        log("ui assembled, load_uri called")

    def _focus(self):
        try:
            self.view.grab_focus()
            log("focus grabbed: %s" % self.view.is_focus())
        except Exception:
            pass

    def on_button_press(self, view, event):
        # 返回 False 让事件继续传给 WebKit 处理输入框，不拦截点击
        try:
            if not view.is_focus():
                view.grab_focus()
                log("focus grabbed on button press")
        except Exception:
            pass
        return False

    def focus_login_field(self):
        """登录页输入框处理：
        1) 把 type=tel / inputmode=numeric 改成普通 text，避免系统弹数字键盘
           （Phosh 上数字键盘布局异常时会只剩一个奇怪的键盘、无法输入）；
        2) 聚焦可见的手机号/验证码框，唤起软键盘。
        """
        js = """
        (function(){
          var ins = document.querySelectorAll('input, textarea');
          var target = null, changed = 0;
          for (var i=0;i<ins.length;i++){
            var e=ins[i], t=(e.type||'').toLowerCase();
            var ph=e.placeholder||'', im=(e.getAttribute('inputmode')||'').toLowerCase();
            // 数字/电话输入改成普通文本，让系统弹标准全键盘（仍可输数字）
            if (t==='tel' || im==='numeric' || im==='tel'){
              try {
                e.setAttribute('type','text');
                e.removeAttribute('inputmode');
                changed++;
              } catch(ex){}
            }
            if (!target && e.offsetWidth>0 && e.offsetHeight>0 &&
                /手机|phone|mobile|验证码|code|verification|密码|password/i.test(ph)){
              target=e;
            }
          }
          if (target){ target.focus(); target.click(); }
          return 'changed:'+changed+' target:'+(target?(target.placeholder||target.type):'none');
        })();
        """
        def done(result, *_):
            try:
                val = result.get_js_value() if hasattr(result, "get_js_value") else result
                log("js focus: " + str(val)[:120])
            except Exception:
                pass
        try:
            self.view.run_javascript(js, None, done, None)
        except Exception:
            log("js focus skip:\n" + traceback.format_exc())

    def on_load(self, view, event):
        if event == WebKit2.LoadEvent.STARTED:
            self.status.set_label("正在加载 ...")
            log("load STARTED")
        elif event == WebKit2.LoadEvent.FINISHED:
            self.status.set_label("已就绪 · 点输入框即可打字；登录状态保存在本机")
            log("load FINISHED")
            # 页面重载后焦点会丢，延迟再抓一次
            GLib.timeout_add(300, lambda: (self._focus(), False)[1])
            # 登录页输入框可能是延迟渲染的，1.2s / 3s / 6s 各处理一次：
            # 改数字键盘为普通键盘 + 聚焦唤起软键盘
            for delay in (1200, 3000, 6000):
                GLib.timeout_add(delay, lambda: (self.focus_login_field(), False)[1])
        elif event == WebKit2.LoadEvent.FAILED:
            self.status.set_label("加载失败 · 点刷新重试，或检查网络")
            log("load FAILED")

    def on_create(self, view, action):
        log("popup window requested")
        win = Gtk.Window(title="DeepSeek 登录")
        win.set_default_size(520, 800)
        w = WebKit2.WebView.new_with_related_view(view)
        w.connect("create", self.on_create)
        try:
            w.set_can_focus(True)
            w.set_focus_on_click(True)
            w.connect("realize", lambda x: x.grab_focus())
            w.connect("button-press-event", lambda x, e: (x.grab_focus(), False)[1])
        except Exception:
            log("popup focus skip:\n" + traceback.format_exc())
        win.add(w)
        action.activate_with_widget(w, 0)
        win.show_all()
        return True

    def new_chat(self, b):
        self.view.load_uri(HOME)


def main():
    if system_prefers_dark():
        Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", True)
    provider = Gtk.CssProvider()
    provider.load_from_data(b"""
        headerbar button { min-height: 48px; min-width: 48px; font-size: 16px; }
        label { font-size: 15px; }
    """)
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    win = App()          # 保留对象引用，避免被 GC 回收
    win.show_all()
    log("show_all done")
    # 不在 __init__ 里 maximize；窗口显示后再最大化，避免 realize 前绘制成透明
    win.maximize()
    log("maximize done, entering main loop")
    Gtk.main()


def system_prefers_dark():
    try:
        import subprocess
        r = subprocess.run(
            ["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"],
            capture_output=True, text=True, timeout=5)
        return "dark" in (r.stdout or "").lower()
    except Exception:
        return False


if __name__ == "__main__":
    try:
        main()
    except Exception:
        log("FATAL:\n" + traceback.format_exc())
        raise
