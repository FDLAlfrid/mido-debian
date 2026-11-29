#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""剪贴板持有守护进程。

Wayland 下剪贴板是"谁复制谁持有"：源进程一退出，内容立即消失。
本进程由「拼音选字」在复制时启动，接管剪贴板后进入主循环常驻，
因此即使主程序窗口关闭，切到别的应用依然能粘贴。

用法: clipboard_holder.py <文本文件路径>
文本走文件而不走命令行参数，避免手机 C locale 下中文乱码。
"""
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, Gdk
import sys


def main():
    if len(sys.argv) < 2:
        return
    try:
        with open(sys.argv[1], encoding="utf-8") as f:
            text = f.read()
    except Exception:
        return
    if not text:
        return
    clip = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
    clip.set_text(text, -1)
    # 若合成器提供 clipboard manager，再存一份做双保险；没有也无所谓
    try:
        clip.store()
    except Exception:
        pass
    # 常驻主循环持有 selection；不设定时器，避免覆盖用户后来的复制
    Gtk.main()


if __name__ == "__main__":
    main()
