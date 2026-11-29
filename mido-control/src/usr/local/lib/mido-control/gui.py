#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""mido 控制中心 - GTK3 触控前端（以普通用户运行）
通过本地 HTTP 调用 root 后台服务，所有提权操作无密码弹窗。
"""
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, GLib, Gdk, GdkPixbuf
import os, json, urllib.request, urllib.error, threading, subprocess

BASE = "http://127.0.0.1:8899"


def token():
    try:
        with open("/etc/mido-control-token") as f:
            return f.read().strip()
    except Exception:
        return "mido-control"


def api(path, data=None, timeout=10):
    try:
        if data is None:
            req = urllib.request.Request(BASE + path)
        else:
            body = json.dumps(data).encode("utf-8")
            req = urllib.request.Request(BASE + path, data=body,
                                         headers={"Content-Type": "application/json"})
        req.add_header("X-Token", token())
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8"))
        except Exception:
            return {"ok": False, "error": str(e)}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def long_api(path, data, cb):
    """耗时 apt 操作放线程，等待后端真正完成（920s 与后端 timeout 一致）。
    cb(ok, text) 在主线程调用。"""
    def work():
        r = api(path, data, timeout=920)
        text = r.get("output") or r.get("error") or ("OK" if r.get("ok") else "失败")
        GLib.idle_add(cb, bool(r.get("ok")), text)
    threading.Thread(target=work, daemon=True).start()


def wrap_scroll(w):
    """页面整体放进可滚动容器，竖屏内容再多也不会互相遮挡。"""
    sw = Gtk.ScrolledWindow()
    sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    sw.set_overlay_scrolling(False)
    sw.add(w)
    return sw


def human_size(kb):
    try:
        kb = int(kb)
    except Exception:
        return "?"
    if kb >= 1024:
        return "%.1f MB" % (kb / 1024.0)
    return "%d KB" % kb


class App(Gtk.Window):
    def __init__(self):
        Gtk.Window.__init__(self, title="mido 控制中心")
        try:
            _scr = Gdk.Screen.get_default()
            _w = min(720, _scr.get_width())
            _h = min(1280, int(_scr.get_height() * 0.88))
            self.set_default_size(_w, _h)
        except Exception:
            self.set_default_size(720, 1000)
        self.set_border_width(8)
        self.search_text = ""
        self.notebook = Gtk.Notebook()
        self.statusbar = Gtk.Statusbar()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.pack_start(self.notebook, True, True, 0)
        box.pack_start(self.statusbar, False, False, 0)
        self.add(box)
        self.cid = self.statusbar.get_context_id("m")
        self.page_display()
        self.page_charge()
        self.page_apps()
        self.page_sources()
        self.page_processes()
        self.page_update()
        self.connect("destroy", Gtk.main_quit)
        GLib.timeout_add(3000, self.refresh_status)
        self.refresh_status()

    def tab(self, widget, label, scroll=True):
        # 应用页 scroll=False：列表占满剩余空间，避免内外双层滚动抢手势
        self.notebook.append_page(wrap_scroll(widget) if scroll else widget,
                                  Gtk.Label(label=label))

    def msg(self, text):
        self.statusbar.pop(self.cid)
        self.statusbar.push(self.cid, text)

    # ---------- 显示/亮度 ----------
    def page_display(self):
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        v.set_border_width(16)
        title = Gtk.Label(label="<b>屏幕亮度 · 无极调节</b>")
        title.set_use_markup(True)
        v.pack_start(title, False, False, 0)

        r = api("/status")
        data = r.get("data", {})
        try:
            mx = int(data.get("max_brightness", 4095))
            cur = int(data.get("brightness", mx))
        except Exception:
            mx, cur = 4095, 4095
        pct = int(cur * 100 / mx) if mx else 100

        self.lbl_pct = Gtk.Label(label="%d%%" % pct)
        self.lbl_pct.set_name("big")
        v.pack_start(self.lbl_pct, False, False, 0)

        self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 1, 100, 1)
        self.scale.set_value(pct)
        self.scale.set_digits(0)
        self.scale.set_size_request(-1, 80)
        self.scale.connect("value-changed", self.on_scale_preview)
        self.scale.connect("button-release-event", self.on_scale_commit)
        v.pack_start(self.scale, False, False, 0)

        h = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        b1 = Gtk.Button(label="− 减10%")
        b1.connect("clicked", lambda w: self.adjust(-10))
        b2 = Gtk.Button(label="+ 加10%")
        b2.connect("clicked", lambda w: self.adjust(10))
        b3 = Gtk.Button(label="最亮")
        b3.connect("clicked", lambda w: self.setpct(100))
        b4 = Gtk.Button(label="省电 40%")
        b4.connect("clicked", lambda w: self.setpct(40))
        for b in (b1, b2, b3, b4):
            b.set_size_request(-1, 64)
            h.pack_start(b, True, True, 0)
        v.pack_start(h, False, False, 0)
        self.tab(v, "亮度")

    def on_scale_preview(self, scale):
        # 拖动时只更新数字，不写 sysfs，避免触屏卡顿
        self.lbl_pct.set_label("%d%%" % int(scale.get_value()))

    def on_scale_commit(self, scale, event):
        self.setpct(int(scale.get_value()), from_scale=True)
        return False

    def adjust(self, delta):
        p = int(self.scale.get_value()) + delta
        p = max(1, min(100, p))
        self.scale.set_value(p)

    def setpct(self, pct, from_scale=False):
        r = api("/status").get("data", {})
        try:
            mx = int(r.get("max_brightness", 4095))
        except Exception:
            mx = 4095
        val = max(1, int(mx * pct / 100))
        res = api("/brightness", {"value": val})
        if res.get("ok"):
            self.lbl_pct.set_label("%d%%" % pct)
            if not from_scale:
                self.scale.set_value(pct)
            self.msg("亮度已设为 %d%%" % pct)
        else:
            self.msg("失败: %s" % res.get("error"))

    # ---------- 充电 ----------
    def page_charge(self):
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        v.set_border_width(16)
        title = Gtk.Label(label="<b>充电精细化管理</b>")
        title.set_use_markup(True)
        v.pack_start(title, False, False, 0)

        r = api("/status").get("data", {})
        c = r.get("config", {})
        self.lbl_bat = Gtk.Label(label="电量: %s%%   状态: %s" %
                                 (r.get("capacity", "?"), r.get("status", "?")))
        self.lbl_bat.set_name("big")
        self.lbl_flow = Gtk.Label(label="正在读取实测电流...")
        self.lbl_flow.set_name("flow")
        self.lbl_cur = Gtk.Label(label="写入的电流限值: %s µA" % r.get("limit", "?"))
        self.lbl_detail = Gtk.Label(label="")
        self.lbl_trend = Gtk.Label(label="")
        self.lbl_warn = Gtk.Label(label="")
        self.lbl_warn.set_line_wrap(True)
        for w in (self.lbl_bat, self.lbl_flow, self.lbl_cur,
                  self.lbl_detail, self.lbl_trend, self.lbl_warn):
            w.set_xalign(0)
            v.pack_start(w, False, False, 0)

        v.pack_start(Gtk.Label(
            label="判断依据看「实测电流」：系统状态 Full 也可能只是电量计误判。",
            xalign=0), False, False, 0)

        # 快捷档位：一键设为"平时电流"并立即应用
        v.pack_start(Gtk.Label(label="<b>平时电流快捷档（点击立即生效）</b>",
                               use_markup=True, xalign=0), False, False, 0)
        hq = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        for label, ua in (("涓流 0.3A", 300000), ("0.5A", 500000), ("1A", 1000000),
                          ("1.5A", 1500000), ("2A", 2000000)):
            b = Gtk.Button(label=label)
            b.connect("clicked", lambda w, u=ua: self.quick_current(u))
            b.set_size_request(-1, 64)
            hq.pack_start(b, True, True, 0)
        v.pack_start(hq, False, False, 0)

        grid = Gtk.Grid(column_spacing=10, row_spacing=10)
        self.e_normal = Gtk.Entry(text=str(c.get("normal_current", "2000000")))
        self.e_trickle = Gtk.Entry(text=str(c.get("trickle_current", "300000")))
        self.e_th = Gtk.Entry(text=str(c.get("trickle_threshold", "90")))
        self.e_int = Gtk.Entry(text=str(c.get("interval", "30")))
        rows = [
            ("平时电流 (µA)", self.e_normal, "如 2000000 = 2A 快充"),
            ("涓流电流 (µA)", self.e_trickle, "如 300000 = 0.3A 护电池"),
            ("涓流阈值 (%)", self.e_th, "电量达到此值转涓流"),
            ("检查间隔 (秒)", self.e_int, "最小 5 秒"),
        ]
        for i, (lab, ent, tip) in enumerate(rows):
            grid.attach(Gtk.Label(label=lab, xalign=0), 0, i, 1, 1)
            ent.set_size_request(220, 56)
            ent.set_tooltip_text(tip)
            grid.attach(ent, 1, i, 1, 1)
        v.pack_start(grid, False, False, 0)

        h = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        b_apply = Gtk.Button(label="保存全部设置")
        b_apply.connect("clicked", self.on_charge_apply)
        b_apply.set_size_request(-1, 64)
        h.pack_start(b_apply, True, True, 0)
        b_now = Gtk.Button(label="临时设涓流")
        b_now.connect("clicked", lambda w: self.on_charge_now(int(self.e_trickle.get_text() or 300000)))
        b_now.set_size_request(-1, 64)
        h.pack_start(b_now, True, True, 0)
        v.pack_start(h, False, False, 0)
        self.tab(v, "充电")

    def quick_current(self, ua):
        """一键档位：写入平时电流并立即应用全部配置。"""
        self.e_normal.set_text(str(ua))
        self.on_charge_apply(None)

    def on_charge_apply(self, w):
        data = {}
        for key, ent in (("normal_current", self.e_normal), ("trickle_current", self.e_trickle),
                         ("trickle_threshold", self.e_th), ("interval", self.e_int)):
            try:
                data[key] = int(ent.get_text())
            except Exception:
                self.msg("请输入数字: " + key)
                return
        r = api("/charge-config", data)
        if r.get("ok"):
            self.msg("已保存，当前电流 %s µA" % r.get("applied", "?"))
        else:
            self.msg("失败: " + str(r.get("error")))
        self.refresh_status()

    def on_charge_now(self, val):
        r = api("/charge", {"current": val})
        if r.get("ok"):
            self.msg("电流已临时设为 %s µA" % val)
        else:
            self.msg("失败")
        self.refresh_status()

    # ---------- 应用管理 ----------
    def page_apps(self):
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        v.set_border_width(16)
        title = Gtk.Label(label="<b>应用管理（搜索 / 安装 / 卸载）</b>")
        title.set_use_markup(True)
        v.pack_start(title, False, False, 0)

        # 搜索/安装
        h = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.e_pkg = Gtk.Entry()
        self.e_pkg.set_placeholder_text("搜索已装包 / 输入包名安装")
        self.e_pkg.set_size_request(-1, 56)
        self.e_pkg.connect("changed", self.on_search)
        h.pack_start(self.e_pkg, True, True, 0)
        self.b_inst = Gtk.Button(label="安装")
        self.b_inst.connect("clicked", self.on_install)
        self.b_inst.set_size_request(110, 56)
        h.pack_start(self.b_inst, False, False, 0)
        v.pack_start(h, False, False, 0)

        # 第二行：类型筛选 + 大小筛选
        hf = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.cmb_kind = Gtk.ComboBoxText()
        for label in ("全部", "仅应用", "仅依赖", "已保持版本"):
            self.cmb_kind.append_text(label)
        self.cmb_kind.set_active(0)
        self.cmb_kind.connect("changed", self.on_kind_filter)
        self.cmb_kind.set_size_request(150, 52)
        hf.pack_start(self.cmb_kind, False, False, 0)
        self.size_filter = 0  # KB 阈值，0 = 全部
        self.cmb_filter = Gtk.ComboBoxText()
        for label in ("不限大小", "≥1MB", "≥10MB", "≥50MB"):
            self.cmb_filter.append_text(label)
        self.cmb_filter.set_active(0)
        self.cmb_filter.connect("changed", self.on_size_filter)
        self.cmb_filter.set_size_request(150, 52)
        hf.pack_start(self.cmb_filter, False, False, 0)
        hf.pack_start(Gtk.Label(label="应用=桌面有图标，依赖=库和服务",
                                xalign=0), True, True, 0)
        v.pack_start(hf, False, False, 0)

        # 已安装列表：store(可排序) → filter(筛选) → sort(转发排序给视图)
        # 注意：TreeModelFilter 本身不可排序，必须加 TreeModelSort 层，列头点击才生效
        # 列: 包名, 版本, 大小KB, 大小显示, 类型, 保持
        self.store = Gtk.ListStore(str, str, int, str, str, str)
        self.store.set_sort_column_id(0, Gtk.SortType.ASCENDING)
        self.filter = self.store.filter_new()
        self.filter.set_visible_func(self.apps_visible)
        self.sortmod = Gtk.TreeModelSort(model=self.filter)
        tv = Gtk.TreeView(model=self.sortmod)
        tv.set_rules_hint(True)
        rend_name = Gtk.CellRendererText()
        rend_name.set_property("ellipsize", 3)
        col_name = Gtk.TreeViewColumn("包/应用", rend_name, text=0)
        col_name.set_sort_column_id(0)
        col_name.set_resizable(True)
        col_name.set_min_width(160)
        col_name.set_expand(True)
        col_kind = Gtk.TreeViewColumn("类型", Gtk.CellRendererText(), text=4)
        col_kind.set_sort_column_id(4)
        col_kind.set_min_width(60)
        col_ver = Gtk.TreeViewColumn("版本", Gtk.CellRendererText(), text=1)
        col_ver.set_sort_column_id(1)
        col_ver.set_min_width(110)
        rend_size = Gtk.CellRendererText()
        rend_size.set_property("xalign", 1.0)
        col_size = Gtk.TreeViewColumn("大小", rend_size, text=3)
        col_size.set_sort_column_id(2)
        col_size.set_min_width(90)
        col_hold = Gtk.TreeViewColumn("保持", Gtk.CellRendererText(), text=5)
        col_hold.set_sort_column_id(5)
        col_hold.set_min_width(55)
        for c in (col_name, col_kind, col_ver, col_size, col_hold):
            tv.append_column(c)
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sw.add(tv)
        sw.set_min_content_height(280)
        sw.set_vexpand(True)
        v.pack_start(sw, True, True, 0)

        self.sel = tv.get_selection()
        self.sel.connect("changed", self.on_app_selected)
        self.lbl_count = Gtk.Label(label="加载中...", xalign=0)
        v.pack_start(self.lbl_count, False, False, 0)

        # 详情面板：图标 + 名称 + 简介 + 元数据
        hd = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.img_app = Gtk.Image()
        self.img_app.set_size_request(64, 64)
        hd.pack_start(self.img_app, False, False, 0)
        vb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.lbl_app_title = Gtk.Label(label="选中包查看详情", xalign=0)
        self.lbl_app_title.set_name("appname")
        self.lbl_app_desc = Gtk.Label(label="", xalign=0)
        self.lbl_app_desc.set_line_wrap(True)
        self.lbl_app_meta = Gtk.Label(label="", xalign=0)
        self.lbl_app_meta.set_line_wrap(True)
        for w in (self.lbl_app_title, self.lbl_app_desc, self.lbl_app_meta):
            vb.pack_start(w, False, False, 0)
        hd.pack_start(vb, True, True, 0)
        v.pack_start(hd, False, False, 0)

        hb = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.b_hold = Gtk.Button(label="保持版本")
        self.b_hold.set_tooltip_text("保持后 apt 升级不会动这个包的版本")
        self.b_hold.connect("clicked", self.on_hold)
        self.b_launch = Gtk.Button(label="启动应用")
        self.b_launch.connect("clicked", self.on_launch)
        self.b_rm = Gtk.Button(label="卸载")
        self.b_rm.connect("clicked", self.on_remove)
        self.b_up = Gtk.Button(label="更新源")
        self.b_up.connect("clicked", self.on_update)
        self.b_clean = Gtk.Button(label="清理孤儿")
        self.b_clean.connect("clicked", self.on_autoremove)
        for b in (self.b_hold, self.b_launch, self.b_rm, self.b_up, self.b_clean):
            b.set_size_request(-1, 64)
            hb.pack_start(b, True, True, 0)
        v.pack_start(hb, False, False, 0)

        self.logview = Gtk.TextView()
        self.logview.set_editable(False)
        self.logview.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.logbuf = self.logview.get_buffer()
        sw2 = Gtk.ScrolledWindow()
        sw2.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sw2.add(self.logview)
        sw2.set_min_content_height(96)
        v.pack_start(sw2, False, False, 0)
        self.tab(v, "应用", scroll=False)

        threading.Thread(target=self.load_apps, daemon=True).start()

    def set_busy(self, busy, text=None):
        """apt 操作进行中禁用全部操作按钮，防止并发请求撞系统锁。"""
        self._busy = busy
        for b in (self.b_inst, self.b_rm, self.b_up, self.b_clean, self.b_hold):
            b.set_sensitive(not busy)
        if text:
            self.msg(text)

    def apps_visible(self, model, it, data):
        if self.size_filter and model.get_value(it, 2) < self.size_filter:
            return False
        kind = getattr(self, "kind_filter", 0)
        is_app = model.get_value(it, 4) == "应用"
        if kind == 1 and not is_app:
            return False
        if kind == 2 and is_app:
            return False
        if kind == 3 and not model.get_value(it, 5):
            return False
        if not self.search_text:
            return True
        return (self.search_text in model.get_value(it, 0).lower() or
                self.search_text in (getattr(self, "apps_data", {}).get(
                    model.get_value(it, 0), {}).get("appname") or "").lower())

    def on_size_filter(self, combo):
        self.size_filter = (0, 1024, 10240, 51200)[combo.get_active()]
        self.filter.refilter()
        self.update_count()

    def on_kind_filter(self, combo):
        self.kind_filter = combo.get_active()
        self.filter.refilter()
        self.update_count()

    def on_search(self, e):
        self.search_text = e.get_text().strip().lower()
        self.filter.refilter()
        self.update_count()

    def update_count(self):
        n = len(list(self.filter))
        active = (self.search_text or self.size_filter or getattr(self, "kind_filter", 0))
        self.lbl_count.set_label("匹配 %d 个包" % n if active else "共 %d 个已安装包" % n)

    def load_apps(self):
        r = api("/apps")
        apps = r.get("data", [])
        def fill():
            self.store.clear()
            self.apps_data = {}
            for a in apps:
                size = int(a.get("size", 0) or 0)
                self.apps_data[a["name"]] = a
                self.store.append([
                    a["name"], a["version"], size, human_size(size),
                    "应用" if a.get("desktop") else "依赖",
                    "保持" if a.get("hold") else "",
                ])
            self.update_count()
        GLib.idle_add(fill)

    def selected_app(self):
        model, it = self.sel.get_selected()
        if not it:
            return None
        name = model.get_value(it, 0)
        return getattr(self, "apps_data", {}).get(name)

    def on_app_selected(self, sel):
        a = self.selected_app()
        if not a:
            return
        title = a.get("appname") or a["name"]
        self.lbl_app_title.set_label("%s  ·  %s" % (title, a["name"]))
        self.lbl_app_desc.set_label(a.get("description") or a.get("comment") or "（无简介）")
        parts = ["版本 %s" % a.get("version", "?"),
                 "大小 %s" % human_size(a.get("size", 0)),
                 "类型 %s" % ("桌面应用" if a.get("desktop") else "依赖/服务"),
                 "保持版本 %s" % ("是" if a.get("hold") else "否")]
        self.lbl_app_meta.set_label("   ".join(parts))
        self.b_hold.set_label("取消保持" if a.get("hold") else "保持版本")
        self.b_launch.set_sensitive(bool(a.get("desktop")))
        self.load_app_icon(a.get("icon", ""))

    def load_app_icon(self, icon):
        def work():
            pix = None
            try:
                if icon and os.path.exists(icon):
                    pix = GdkPixbuf.Pixbuf.new_from_file_at_size(icon, 64, 64)
                elif icon:
                    pix = Gtk.IconTheme.get_default().load_icon(icon, 64, 0)
            except Exception:
                pass
            if pix is None:
                pix = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, 64, 64)
                pix.fill(0xddddddff)
            GLib.idle_add(self.img_app.set_from_pixbuf, pix)
        threading.Thread(target=work, daemon=True).start()

    def on_hold(self, w):
        a = self.selected_app()
        if not a:
            self.msg("请先选中一个包")
            return
        action = "unhold" if a.get("hold") else "hold"
        r = api("/app/hold", {"name": a["name"], "action": action})
        if r.get("ok"):
            self.msg(("已保持 " if action == "hold" else "已取消保持 ") + a["name"])
            self.load_apps()
        else:
            self.msg("失败: " + str(r.get("error") or r.get("output") or ""))

    def on_launch(self, w):
        a = self.selected_app()
        if not a or not a.get("desktop"):
            self.msg("这个包没有桌面入口")
            return
        try:
            subprocess.Popen(["gtk-launch", a["desktop"]])
            self.msg("正在启动 " + (a.get("appname") or a["name"]))
        except Exception as e:
            self.msg("启动失败: " + str(e))

    def log(self, text):
        self.logbuf.set_text(text or "")
        self.msg((text or "")[-120:])

    def on_install(self, w):
        if getattr(self, "_busy", False):
            return
        name = self.e_pkg.get_text().strip()
        if not name:
            self.msg("请输入包名")
            return
        self.set_busy(True, "正在安装 %s ... 请等底部日志显示完成" % name)
        self.log("正在安装 %s ..." % name)
        long_api("/app/install", {"name": name},
                 lambda ok, t: (self.log(t), self.set_busy(False), self.load_apps()))

    def on_remove(self, w):
        if getattr(self, "_busy", False):
            return
        model, it = self.sel.get_selected()
        if not it:
            self.msg("请先选中一个包")
            return
        name = model.get_value(it, 0)
        d = Gtk.MessageDialog(self, 0, Gtk.MessageType.QUESTION, Gtk.ButtonsType.YES_NO,
                              "确定卸载 %s ?" % name)
        if d.run() == Gtk.ResponseType.YES:
            d.destroy()
            self.set_busy(True, "正在卸载 %s ... 请等待完成" % name)
            self.log("正在卸载 %s ..." % name)
            long_api("/app/remove", {"name": name},
                     lambda ok, t: (self.log(t), self.set_busy(False), self.load_apps()))
        else:
            d.destroy()

    def on_update(self, w):
        if getattr(self, "_busy", False):
            return
        self.set_busy(True, "正在更新软件源 ... 请等待完成")
        self.log("正在更新软件源 ...")
        long_api("/apt-update", {}, lambda ok, t: (self.log(t), self.set_busy(False)))

    def on_autoremove(self, w):
        if getattr(self, "_busy", False):
            return
        d = Gtk.MessageDialog(self, 0, Gtk.MessageType.QUESTION, Gtk.ButtonsType.YES_NO,
                              "清理所有孤儿依赖包（autoremove --purge）?")
        if d.run() == Gtk.ResponseType.YES:
            d.destroy()
            self.set_busy(True, "正在清理孤儿包 ... 请等待完成")
            self.log("正在清理 ...")
            long_api("/app/autoremove", {},
                     lambda ok, t: (self.log(t), self.set_busy(False), self.load_apps()))
        else:
            d.destroy()

    # ---------- 后台进程 / 自动清理 ----------
    CAT_TEXT = {"core": "核心", "optional": "可关", "extra": "看需求", "unknown": "未知"}

    def page_processes(self):
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        v.set_border_width(16)
        title = Gtk.Label(label="<b>后台进程 · 分析与清理</b>")
        title.set_use_markup(True)
        v.pack_start(title, False, False, 0)

        self.lbl_metrics = Gtk.Label(label="正在分析后台 ...", xalign=0)
        self.lbl_metrics.set_line_wrap(True)
        v.pack_start(self.lbl_metrics, False, False, 0)
        self.lbl_save = Gtk.Label(label="", xalign=0)
        self.lbl_save.set_line_wrap(True)
        v.pack_start(self.lbl_save, False, False, 0)

        h = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        b_ref = Gtk.Button(label="刷新")
        b_ref.connect("clicked", lambda w: self.load_procs())
        b_ref.set_size_request(100, 56)
        h.pack_start(b_ref, False, False, 0)
        b_opt = Gtk.Button(label="一键优化")
        b_opt.set_tooltip_text("结束可关进程 + 禁用其开机自启，保留核心服务")
        b_opt.connect("clicked", self.on_optimize)
        b_opt.set_size_request(160, 56)
        h.pack_start(b_opt, False, False, 0)
        b_kill = Gtk.Button(label="结束选中")
        b_kill.connect("clicked", self.on_kill_proc)
        b_kill.set_size_request(140, 56)
        h.pack_start(b_kill, False, False, 0)
        v.pack_start(h, False, False, 0)

        # 进程: pid,user,rss,rss显示,name,cmd,cat,desc
        self.proc_store = Gtk.ListStore(int, str, int, str, str, str, str, str)
        tv = Gtk.TreeView(model=self.proc_store)
        tv.set_rules_hint(True)
        for label, col, width in (("PID", 0, 75), ("内存", 3, 90),
                                  ("进程", 4, 150), ("类别", 6, 75), ("说明", 7, 0)):
            rend = Gtk.CellRendererText()
            rend.set_property("ellipsize", 3)
            c = Gtk.TreeViewColumn(label, rend, text=col)
            c.set_sort_column_id(col)
            if width:
                c.set_min_width(width)
            else:
                c.set_expand(True)
            tv.append_column(c)
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sw.add(tv)
        sw.set_min_content_height(260)
        sw.set_vexpand(True)
        v.pack_start(sw, True, True, 0)
        self.proc_sel = tv.get_selection()
        self.proc_sel.connect("changed", self.on_proc_selected)
        self.lbl_proc_detail = Gtk.Label(label="选中进程查看详情", xalign=0)
        self.lbl_proc_detail.set_line_wrap(True)
        v.pack_start(self.lbl_proc_detail, False, False, 0)

        # 开机自启列表
        v.pack_start(Gtk.Label(label="<b>开机自启项</b>（禁用后下次登录不再启动）",
                               use_markup=True, xalign=0), False, False, 0)
        self.auto_store = Gtk.ListStore(str, str, str)
        atv = Gtk.TreeView(model=self.auto_store)
        for label, col, width in (("项目", 1, 200), ("状态", 2, 80), ("命令", 0, 0)):
            rend = Gtk.CellRendererText()
            rend.set_property("ellipsize", 3)
            c = Gtk.TreeViewColumn(label, rend, text=col)
            if width:
                c.set_min_width(width)
            else:
                c.set_expand(True)
            atv.append_column(c)
        asw = Gtk.ScrolledWindow()
        asw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        asw.add(atv)
        asw.set_min_content_height(130)
        v.pack_start(asw, False, False, 0)
        self.auto_sel = atv.get_selection()
        ha2 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        b_dis = Gtk.Button(label="禁用选中自启项")
        b_dis.connect("clicked", lambda w: self.on_autostart(False))
        b_dis.set_size_request(-1, 56)
        ha2.pack_start(b_dis, True, True, 0)
        b_en = Gtk.Button(label="恢复选中自启项")
        b_en.connect("clicked", lambda w: self.on_autostart(True))
        b_en.set_size_request(-1, 56)
        ha2.pack_start(b_en, True, True, 0)
        v.pack_start(ha2, False, False, 0)

        # 自动清理设置
        auto = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        auto.pack_start(Gtk.Label(label="<b>自动清理</b>（每 2 分钟清一次黑名单进程）",
                                  use_markup=True, xalign=0), False, False, 0)
        ha = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.sw_auto = Gtk.Switch()
        self.sw_auto.set_size_request(60, 48)
        ha.pack_start(self.sw_auto, False, False, 0)
        ha.pack_start(Gtk.Label(label="启用", xalign=0), False, False, 0)
        auto.pack_start(ha, False, False, 0)
        self.e_black = Gtk.Entry()
        self.e_black.set_placeholder_text("进程名，逗号分隔，如 gnome-software,chatty")
        self.e_black.set_size_request(-1, 56)
        auto.pack_start(self.e_black, False, False, 0)
        b_save = Gtk.Button(label="保存自动清理设置")
        b_save.connect("clicked", self.on_save_autoclean)
        b_save.set_size_request(-1, 56)
        auto.pack_start(b_save, False, False, 0)
        v.pack_start(auto, False, False, 0)

        self.tab(v, "后台", scroll=False)
        self.load_procs()

    def page_update(self):
        """独立的软件更新页，避免塞进不滚动的后台页导致按钮超出屏幕。"""
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        v.set_border_width(16)
        v.pack_start(Gtk.Label(label="<b>软件更新</b>（从 GitHub 检查并安装最新版）",
                               use_markup=True, xalign=0), False, False, 0)
        v.pack_start(Gtk.Label(label="手机需能访问 GitHub；下载失败会自动尝试镜像。",
                               xalign=0, wrap=True), False, False, 0)
        hu = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        b_chk = Gtk.Button(label="检查更新")
        b_chk.connect("clicked", self.on_check_update)
        b_chk.set_size_request(160, 56)
        hu.pack_start(b_chk, False, False, 0)
        b_all = Gtk.Button(label="更新全部")
        b_all.connect("clicked", lambda w: self.on_update_all())
        b_all.set_size_request(160, 56)
        hu.pack_start(b_all, False, False, 0)
        v.pack_start(hu, False, False, 0)
        self.upd_store = Gtk.ListStore(str, str, str, str, str)  # pkg, local, remote, status, deb
        utv = Gtk.TreeView(model=self.upd_store)
        for label, col, width in (("软件", 0, 150), ("已装", 1, 90),
                                  ("最新", 2, 90), ("状态", 3, 110)):
            rend = Gtk.CellRendererText()
            c = Gtk.TreeViewColumn(label, rend, text=col)
            c.set_min_width(width)
            utv.append_column(c)
        usw = Gtk.ScrolledWindow()
        usw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        usw.set_overlay_scrolling(False)
        usw.add(utv)
        usw.set_min_content_height(220)
        usw.set_vexpand(True)
        v.pack_start(usw, True, True, 0)
        self.upd_sel = utv.get_selection()
        b_inst = Gtk.Button(label="更新选中项")
        b_inst.connect("clicked", self.on_install_update)
        b_inst.set_size_request(-1, 56)
        v.pack_start(b_inst, False, False, 0)

        self.tab(v, "更新")
        self.on_check_update(None)

    def load_procs(self):
        def work():
            r = api("/analyze", timeout=30)
            GLib.idle_add(self._fill_procs, r)
            a = api("/autoclean")
            GLib.idle_add(self._fill_autoclean, a)
        threading.Thread(target=work, daemon=True).start()

    def _fill_procs(self, r):
        if not r.get("ok"):
            self.msg("分析失败: " + str(r.get("error", "")))
            return False
        m = r.get("metrics") or {}
        self.lbl_metrics.set_label(
            "内存 可用 %d / %d MB    负载 %s    温度 %.0f°C" %
            (m.get("mem_available", 0) // 1024, m.get("mem_total", 0) // 1024,
             "/".join(str(x) for x in m.get("load", [])) or "?", m.get("temp", 0)))
        save = r.get("save_kb", 0) // 1024
        self.lbl_save.set_label(
            "<b>可释放约 %d MB</b>（可关+看需求进程合计，一键优化会清掉它们）" % save
            if save else "没有检测到可优化进程")
        self.lbl_save.set_use_markup(True)
        self.proc_store.clear()
        for p in r.get("procs", []):
            cat = p.get("category", "unknown")
            self.proc_store.append([
                p["pid"], p.get("user", ""), p["rss"],
                "%.1f MB" % (p["rss"] / 1024.0),
                p.get("name", ""), p.get("cmd", ""),
                self.CAT_TEXT.get(cat, cat), p.get("desc", "")])
        # autostart
        self.auto_store.clear()
        for e in r.get("autostart", []):
            self.auto_store.append([
                e.get("exec", ""), e.get("name", ""),
                "已禁用" if e.get("hidden") else "启用"])
        return False

    def _fill_autoclean(self, a):
        if a.get("ok"):
            d = a["data"]
            self.sw_auto.set_active(bool(d.get("enabled")))
            if not self.e_black.get_text():
                self.e_black.set_text(d.get("blacklist", ""))
        return False

    def on_proc_selected(self, sel):
        model, it = sel.get_selected()
        if not it:
            return
        name = model.get_value(it, 4)
        cmd = model.get_value(it, 5)
        cat = model.get_value(it, 6)
        desc = model.get_value(it, 7)
        self.lbl_proc_detail.set_label("%s · %s\n%s\n%s" % (name, cat, desc, cmd[:120]))

    def on_optimize(self, w):
        d = Gtk.MessageDialog(
            self, Gtk.DialogFlags.MODAL, Gtk.MessageType.QUESTION, Gtk.ButtonsType.YES_NO,
            "一键优化会：\n1) 结束『可关』『看需求』进程\n2) 禁用它们的开机自启\n\n"
            "核心服务（桌面/合成器/键盘/安全）不会被碰。\n确定继续？")
        res = d.run()
        d.destroy()
        if res != Gtk.ResponseType.YES:
            return
        self.msg("正在优化后台 ...")
        def work():
            r = api("/proc/optimize", {}, timeout=60)
            GLib.idle_add(self._opt_done, r)
        threading.Thread(target=work, daemon=True).start()

    def _opt_done(self, r):
        if r.get("ok"):
            killed = r.get("killed", [])
            dis = r.get("disabled", [])
            self.msg("已结束 %d 个进程，禁用 %d 个自启项" % (len(killed), len(dis)))
        else:
            self.msg("优化失败: " + str(r.get("error", "")))
        GLib.timeout_add(600, self.load_procs)
        return False

    def on_autostart(self, enable):
        model, it = self.auto_sel.get_selected()
        if not it:
            self.msg("请先选中一个自启项")
            return
        # store 列: exec, name, status —— 需要从 exec 反查文件名，用 name 匹配不可靠
        # 用额外请求取列表并按 name+exec 唯一确定
        name = model.get_value(it, 1)
        cmd = model.get_value(it, 0)
        r0 = api("/analyze", timeout=30)
        fn = ""
        for e in r0.get("autostart", []):
            if e.get("name") == name and e.get("exec") == cmd:
                fn = e.get("file", "")
                break
        if not fn:
            self.msg("找不到对应的自启项")
            return
        r = api("/autostart", {"file": fn, "disable": not enable})
        self.msg(("已恢复 " if enable else "已禁用 ") + name if r.get("ok")
                 else "操作失败: " + str(r.get("error", "")))
        GLib.timeout_add(500, self.load_procs)

    def on_kill_proc(self, w):
        model, it = self.proc_sel.get_selected()
        if not it:
            self.msg("请先选中一个进程")
            return
        pid = model.get_value(it, 0)
        name = model.get_value(it, 4)
        cat = model.get_value(it, 6)
        if cat == "核心":
            self.msg("系统关键进程，拒绝结束")
            return
        d = Gtk.MessageDialog(self, Gtk.DialogFlags.MODAL, Gtk.MessageType.QUESTION,
                              Gtk.ButtonsType.YES_NO,
                              "确定结束进程 %s (PID %s)？" % (name, pid))
        res = d.run()
        d.destroy()
        if res != Gtk.ResponseType.YES:
            return
        r = api("/proc/kill", {"pid": pid})
        self.msg(("已结束 " + name) if r.get("ok") else ("失败: " + str(r.get("error", ""))))
        GLib.timeout_add(500, self.load_procs)

    def on_save_autoclean(self, w):
        r = api("/autoclean", {
            "enabled": self.sw_auto.get_active(),
            "blacklist": self.e_black.get_text(),
        })
        self.msg("自动清理设置已保存" if r.get("ok") else "保存失败")

    # ---------- 在线更新 ----------
    def on_check_update(self, w, force=False):
        self.msg("正在检查 GitHub 更新 ...")
        def work():
            r = api("/update/check", {"force": 1} if force else {}, timeout=90)
            GLib.idle_add(self._fill_updates, r)
        threading.Thread(target=work, daemon=True).start()

    def _fill_updates(self, r):
        if not r.get("ok"):
            self.msg("检查更新失败: " + str(r.get("error", "")))
            return False
        self.upd_store.clear()
        n = 0
        for it in r.get("items", []):
            if it.get("available"):
                status = "有更新"
                n += 1
            elif not it.get("installed"):
                status = "未安装"
            else:
                status = "已是最新"
            self.upd_store.append([
                it["pkg"], it.get("local") or "-", it.get("remote", ""),
                status, it.get("deb", "")])
        tag = r.get("tag", "")
        stale = "（缓存）" if r.get("stale") else ""
        self.msg("检查完成：%d 个可更新 · 版本 %s%s" % (n, tag, stale))
        return False

    def on_install_update(self, w):
        model, it = self.upd_sel.get_selected()
        if not it:
            self.msg("请先选中一个软件")
            return
        pkg = model.get_value(it, 0)
        deb = model.get_value(it, 4)
        status = model.get_value(it, 3)
        if status == "已是最新":
            self.msg(pkg + " 已是最新版")
            return
        d = Gtk.MessageDialog(
            self, Gtk.DialogFlags.MODAL, Gtk.MessageType.QUESTION, Gtk.ButtonsType.YES_NO,
            "确定下载并安装 %s 吗？\n安装需要几分钟，期间请勿关闭。" % deb)
        res = d.run(); d.destroy()
        if res != Gtk.ResponseType.YES:
            return
        self._do_install(deb)

    def on_update_all(self):
        targets = [row[4] for row in self.upd_store if row[3] in ("有更新", "未安装")]
        if not targets:
            self.msg("没有需要更新的软件")
            return
        d = Gtk.MessageDialog(
            self, Gtk.DialogFlags.MODAL, Gtk.MessageType.QUESTION, Gtk.ButtonsType.YES_NO,
            "将依次安装 %d 个更新，可能需要几分钟。\n确定继续？" % len(targets))
        res = d.run(); d.destroy()
        if res != Gtk.ResponseType.YES:
            return
        self._install_queue = list(targets)
        self._next_install()

    def _next_install(self):
        if not getattr(self, "_install_queue", []):
            self.msg("全部更新完成")
            GLib.timeout_add(600, lambda: (self.on_check_update(None, True), False)[1])
            return
        deb = self._install_queue.pop(0)
        self._do_install(deb, queue=True)

    def _do_install(self, deb, queue=False):
        self.msg("正在安装 " + deb + " ...")
        def work():
            r = api("/update/install", {"deb": deb}, timeout=660)
            GLib.idle_add(self._install_done, deb, r, queue)
        threading.Thread(target=work, daemon=True).start()

    def _install_done(self, deb, r, queue):
        if r.get("ok"):
            via = r.get("via", "direct")
            self.msg("已安装 " + deb + "（下载源: %s）" % via)
        else:
            self.msg("安装失败 " + deb + ": " + str(r.get("error") or r.get("output", "")[:200]))
        if queue:
            GLib.timeout_add(500, self._next_install)
        else:
            GLib.timeout_add(600, lambda: (self.on_check_update(None, True), False)[1])
        return False

    # ---------- 软件源 ----------
    def page_sources(self):
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        v.set_border_width(16)
        title = Gtk.Label(label="<b>软件源地址（继承系统原有配置）</b>")
        title.set_use_markup(True)
        v.pack_start(title, False, False, 0)

        # 源文件列表：占约 1/3 高度，内容列自适应宽度+省略号
        self.src_store = Gtk.ListStore(str, str)
        tv = Gtk.TreeView(model=self.src_store)
        tv.set_rules_hint(True)
        rend_f = Gtk.CellRendererText()
        rend_f.set_property("ellipsize", 3)
        col_f = Gtk.TreeViewColumn("文件", rend_f, text=0)
        col_f.set_min_width(200)
        rend_c = Gtk.CellRendererText()
        rend_c.set_property("ellipsize", 3)
        col_c = Gtk.TreeViewColumn("内容", rend_c, text=1)
        col_c.set_expand(True)
        tv.append_column(col_f)
        tv.append_column(col_c)
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sw.add(tv)
        sw.set_vexpand(True)
        v.pack_start(sw, True, True, 0)
        self.src_sel = tv.get_selection()

        self.lbl_src = Gtk.Label(label="点击上方文件查看/编辑内容", xalign=0)
        v.pack_start(self.lbl_src, False, False, 0)

        # 编辑区：占剩余约一半高度
        self.e_src = Gtk.TextView()
        self.e_src.set_wrap_mode(Gtk.WrapMode.NONE)
        sw2 = Gtk.ScrolledWindow()
        sw2.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sw2.add(self.e_src)
        sw2.set_vexpand(True)
        sw2.set_min_content_height(240)
        v.pack_start(sw2, True, True, 0)
        self.src_buf = self.e_src.get_buffer()
        tv.get_selection().connect("changed", self.on_src_select)

        h = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        b_save = Gtk.Button(label="保存此源")
        b_save.connect("clicked", self.on_src_save)
        b_save.set_size_request(-1, 64)
        h.pack_start(b_save, True, True, 0)
        b_reload = Gtk.Button(label="刷新列表")
        b_reload.connect("clicked", lambda w: threading.Thread(target=self.load_sources, daemon=True).start())
        b_reload.set_size_request(-1, 64)
        h.pack_start(b_reload, True, True, 0)
        v.pack_start(h, False, False, 0)
        self.tab(v, "软件源")
        threading.Thread(target=self.load_sources, daemon=True).start()

    def load_sources(self):
        r = api("/sources")
        data = r.get("data", [])
        def fill():
            self.src_store.clear()
            for f in data:
                self.src_store.append([f["file"], f["content"].replace("\n", " ")])
        GLib.idle_add(fill)

    def on_src_select(self, sel):
        model, it = sel.get_selected()
        if not it:
            return
        path = model.get_value(it, 0)
        r = api("/sources").get("data", [])
        for f in r:
            if f["file"] == path:
                self.src_buf.set_text(f["content"])
                self._src_path = path
                self.lbl_src.set_label("正在编辑: %s" % path)
                break

    def on_src_save(self, w):
        if not hasattr(self, "_src_path"):
            self.msg("请先选择一个源文件")
            return
        text = self.src_buf.get_text(self.src_buf.get_start_iter(),
                                     self.src_buf.get_end_iter(), True)
        r = api("/source", {"file": self._src_path, "content": text})
        self.msg("已保存（已自动备份原文件）" if r.get("ok") else "失败: " + str(r.get("error")))

    # ---------- 状态刷新 ----------
    def refresh_status(self):
        r = api("/status")
        if r.get("ok"):
            d = r["data"]
            cap = d.get("capacity", "?")
            self.lbl_bat.set_label("电量: %s%%   状态: %s" % (cap, d.get("status", "?")))
            self.lbl_cur.set_label("写入的电流限值: %s µA（这是设置值，不是实测）" %
                                   d.get("limit", "?"))
            flow = d.get("flow")
            cur = d.get("current_now", 0)
            ma = cur / 1000.0 if isinstance(cur, int) else 0
            flow_text = {
                "charging": ("<b>正在充电</b>  实测电流 +%.0f mA" % ma, "#e57373"),
                "full": ("已充满或已停止充电  实测电流 +%.0f mA" % ma, "#81c784"),
                "idle": ("已插电源但未进电  实测电流 +%.0f mA" % ma, "#ffb74d"),
                "unplugged": ("未插电源（放电中）  实测电流 %+.0f mA" % ma, "#90a4ae"),
            }.get(flow, ("实测电流: %s µA" % cur, "#ffffff"))
            self.lbl_flow.set_markup('<span foreground="%s">%s</span>' % flow_text)
            volt = d.get("voltage_now", 0) / 1000000.0
            self.lbl_detail.set_label(
                "电池电压 %.2f V   电源插入: %s   系统状态: %s" %
                (volt, "是" if d.get("charger_online") else "否", d.get("status", "?")))
            t = d.get("trend")
            self.lbl_trend.set_label(
                "近 %.0f 分钟电量变化: %+d%%（%d 次采样）" %
                (t["minutes"], t["delta"], t["samples"]) if t else "正在积累电量采样...")
            if d.get("charge_fix"):
                self.lbl_warn.set_markup(
                    '<span foreground="#ffb74d">注意：charge-fix.service 正在每秒覆写电流限值，'
                    '本页的档位设置会被它覆盖。要停用：sudo systemctl disable --now charge-fix.service</span>')
            else:
                self.lbl_warn.set_label("")
        return True


def system_prefers_dark():
    """跟随系统深色模式（GNOME/Phosh color-scheme）。"""
    try:
        r = subprocess.run(
            ["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"],
            capture_output=True, text=True, timeout=5)
        return "dark" in (r.stdout or "").lower()
    except Exception:
        return False


def main():
    # Phosh 后台缩略图/任务列表按 app_id 匹配 .desktop，默认是 gui.py 所以显示 ?
    GLib.set_prgname("mido-control")
    GLib.set_application_name("mido 控制中心")
    if system_prefers_dark():
        Gtk.Settings.get_default().set_property(
            "gtk-application-prefer-dark-theme", True)
    css = b"""
    .big { font-size: 42px; }
    .flow { font-size: 24px; font-weight: bold; }
    button { font-size: 19px; min-height: 56px; }
    entry { font-size: 18px; }
    label { font-size: 17px; }
    notebook tab label { font-size: 18px; padding: 8px 14px; }
    treeview { font-size: 16px; }
    """
    provider = Gtk.CssProvider()
    provider.load_from_data(css)
    Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), provider,
                                             Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    App().show_all()
    Gtk.main()


if __name__ == "__main__":
    main()
