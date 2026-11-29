# mido-deepseek

红米 Note4X / Debian + Phosh 上的触屏 DeepSeek 客户端。

## 设计

内嵌 WebKitGTK 渲染控件（**不是外部浏览器窗口**，不依赖 Firefox/Chromium），登录态持久化在 `~/.local/share/mido-deepseek/webdata`。带软件渲染回退参数规避 Adreno GPU 透明问题。

工具条：后退 / 前进 / 刷新 / 首页登录 / 新对话。

> 历史教训：WebKit 透明空白的根因是窗口 realize 前调用 `maximize()` + 未保留窗口引用，已修复。v0.2 曾改用 Firefox `--app`，卸载 Firefox 后即空白，已弃用。

## 依赖

`python3 python3-gi gir1.2-gtk-3.0 gir1.2-webkit2-4.1`

## 构建 / 安装

```bash
python build.py
apt install -y ./mido-deepseek_*.deb
```

## 排查

启动日志：`~/.local/share/mido-deepseek/start.log`（能看到 WebKit 是否 load FINISHED）。
