# mido-github

红米 Note4X / Debian + Phosh 上的触屏 GitHub 客户端（GTK3，**纯 GTK，不依赖任何浏览器**）。

## 功能

- 搜索仓库、按星标排序、看 README 与仓库信息
- 查看 Release 资源列表，下载 ZIP / Release 文件到指定目录（自动识别 SD 卡）
- 收藏夹当"下载站"用
- 可选填 Personal Access Token 访问私有仓库 / 列自己的项目

设置存 `~/.config/mido-github/config.json`，头像缓存同目录。

## 依赖

`python3-gi gir1.2-gtk-3.0`

> "网页打开"按钮不启动外部浏览器，改为复制地址到剪贴板。

## 构建 / 安装

```bash
python build.py
apt install -y ./mido-github_*.deb
```
