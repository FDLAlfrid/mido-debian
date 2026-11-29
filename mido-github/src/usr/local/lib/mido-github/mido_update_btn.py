#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""通用更新按钮：调用控制中心后端的 /update/check 与 /update/install。
用法：
  from mido_update_btn import add_update_section
  add_update_section(self, v, "mido-github")   # v 是设置页 Gtk.Box
控件 app 需有 self.msg(text) 方法（状态栏）。
"""
import json, urllib.request, threading
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, GLib

BASE = "http://127.0.0.1:8899"


def _token():
    try:
        with open("/etc/mido-control-token") as f:
            return f.read().strip()
    except Exception:
        return "mido-control"


def _api(path, data=None, timeout=120):
    try:
        if data is None:
            req = urllib.request.Request(BASE + path)
        else:
            req = urllib.request.Request(
                BASE + path, data=json.dumps(data).encode("utf-8"),
                headers={"Content-Type": "application/json"})
        req.add_header("X-Token", _token())
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as e:
        return {"ok": False, "error": str(e)}


def add_update_section(app, box, pkg):
    """在 box 里加一个"软件更新"区，检查并安装指定包的最新版。"""
    frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    frame.pack_start(Gtk.Label(label="<b>软件更新</b>（通过控制中心从 GitHub 安装最新版）",
                               use_markup=True, xalign=0), False, False, 0)
    lbl = Gtk.Label(label="点『检查更新』查看是否有新版本", xalign=0)
    lbl.set_line_wrap(True)
    frame.pack_start(lbl, False, False, 0)
    h = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    b_chk = Gtk.Button(label="检查更新")
    b_inst = Gtk.Button(label="安装最新版")
    for b in (b_chk, b_inst):
        b.set_size_request(-1, 56)
        h.pack_start(b, True, True, 0)
    frame.pack_start(h, False, False, 0)
    box.pack_start(frame, False, False, 0)

    state = {"deb": ""}

    def check(w):
        app.msg("正在检查更新 ...")
        def work():
            r = _api("/update/check?pkg=" + pkg, timeout=90)
            GLib.idle_add(done_check, r)
        threading.Thread(target=work, daemon=True).start()

    def done_check(r):
        if not r.get("ok"):
            lbl.set_label("检查失败: " + str(r.get("error", "")))
            return False
        items = r.get("items", [])
        if not items:
            lbl.set_label("未找到 " + pkg + " 的发布包")
            return False
        it = items[0]
        state["deb"] = it.get("deb", "")
        if it.get("available"):
            lbl.set_label("<b>有新版本：%s → %s</b>，点『安装最新版』" %
                         (it.get("local", "-"), it.get("remote", "")))
            lbl.set_use_markup(True)
        elif not it.get("installed"):
            lbl.set_label("尚未安装，最新版 %s，可直接安装" % it.get("remote", ""))
        else:
            lbl.set_label("已是最新版 " + it.get("local", ""))
        return False

    def install(w):
        if not state["deb"]:
            app.msg("请先点『检查更新』")
            return
        d = Gtk.MessageDialog(app, Gtk.DialogFlags.MODAL, Gtk.MessageType.QUESTION,
                              Gtk.ButtonsType.YES_NO,
                              "下载并安装 %s？\n需要几分钟，期间请勿关闭。" % state["deb"])
        res = d.run(); d.destroy()
        if res != Gtk.ResponseType.YES:
            return
        app.msg("正在安装 " + state["deb"] + " ...")
        def work():
            r = _api("/update/install", {"deb": state["deb"]}, timeout=660)
            GLib.idle_add(done_install, r)
        threading.Thread(target=work, daemon=True).start()

    def done_install(r):
        if r.get("ok"):
            app.msg("安装成功，重启本应用生效")
            lbl.set_label("安装成功，请重启应用")
        else:
            app.msg("安装失败: " + str(r.get("error") or r.get("output", "")[:120]))
        return False

    b_chk.connect("clicked", check)
    b_inst.connect("clicked", install)
