# mido-bili

红米 Note4X / Debian + Phosh 上的触屏 B站客户端（GTK3，纯 Python，普通用户运行）。

## 功能

- **搜索**：关键词搜索，带封面缩略图、UP主、时长、播放/弹幕数、简介；自研 WBI 签名 + buvid Cookie + 节流 + 412 退避，规避 B站风控
- **播放**：内置播放器（libmpv 嵌入，自带弹幕叠加，可从 XML 转 ASS）或外部 Celluloid/mpv
- **评论**：输入 BV 号（或从视频详情一键跳转）看评论，支持翻页
- **历史**：登录后查看云端观看记录，支持翻页
- **收藏**：登录后列出收藏夹及其中视频，支持翻页
- **下载**：yt-dlp 下载，画质/目录可选，自动识别 SD 卡
- **扫码登录**：B站 passport 二维码协议，Cookie 只存本机 `~/.config/mido-bili/`

## 依赖

`python3-gi gir1.2-gtk-3.0 mpv yt-dlp ffmpeg python3-qrcode python3-mpv`

## 构建 / 安装

```bash
python build.py                    # 产出 mido-bili_<版本>_all.deb
apt install -y ./mido-bili_*.deb
```

## 模块

| 文件 | 作用 |
|---|---|
| `gui.py` | GTK 界面：搜索/评论/历史/收藏/下载/设置 六个页 |
| `bili_search.py` | 搜索 API + WBI 签名 + 缓存/退避/封面下载 |
| `bili_login.py` | 扫码登录 + Cookie 持久化 |
| `bili_social.py` | 评论/历史/收藏 API |
| `bili_player.py` | 内嵌 mpv 播放器 + 弹幕转换 |
