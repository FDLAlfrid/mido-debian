# mido-debian

红米 Note 4X（代号 **mido**，骁龙 625 / PMI8996）运行 **Debian 13 trixie + Phosh（Wayland）** 的适配笔记，以及一组自研的触屏原生应用（全部为 Debian `.deb` 包）。

> 目标：让这台老手机成为一台真正可用、触控友好的 Linux 小设备。上游内核适配参考 [calico-cat-3333/debian-on-mido](https://github.com/calico-cat-3333/debian-on-mido)。

---

## 一、文档

| 文档 | 内容 |
|---|---|
| [docs/file-transfer.md](docs/file-transfer.md) | PC → 手机传文件的可靠方案（HTTP over WiFi），串口 ZMODEM 的坑 |
| [docs/fixes.md](docs/fixes.md) | 充电不进 / 键盘不弹 / 假黑屏 / 系统清理 等问题的根因与最小修复 |

## 二、应用一览

| 应用 | 当前版本 | 作用 | 关键依赖 |
|---|---|---|---|
| [mido-control](mido-control/) | 1.3.4 | 触屏控制中心：亮度无极调节、充电实测电流/趋势、应用管理（分类/详情/保持版本） | python3-gi, gtk3 |
| [mido-bili](mido-bili/) | 0.4.0 | B站客户端：搜索缩略图、扫码登录、内置播放器+弹幕、评论、观看历史、收藏、下载 | mpv, yt-dlp, ffmpeg, python3-mpv, python3-qrcode |
| [mido-pinyin](mido-pinyin/) | 0.1.4 | 离线拼音选字面板：输入拼音开头即预测候选，学习用户习惯，可选云拼音 | python3-gi, gtk3 |
| [mido-pinyin-keyboard](mido-pinyin-keyboard/) | 0.1.0 | 系统级中文键盘：把拼音词库做成 squeekboard 自定义布局，任意 App 可打中文 | squeekboard |
| [mido-github](mido-github/) | 0.1.2 | GitHub 仓库浏览/下载客户端：搜索、README、Release、ZIP 下载、收藏当下载站 | python3-gi, gtk3 |
| [mido-deepseek](mido-deepseek/) | 0.3.0 | DeepSeek 客户端：内嵌 WebKit 窗口，登录态本地持久化（不依赖外部浏览器） | gir1.2-webkit2-4.1 |
| [mido-webapp](mido-webapp/) | 1.3 | 通用网页应用壳：单图标选择页，站点可在配置文件自定义 | gir1.2-webkit2-4.1 |
| [mido-clipboard](mido-clipboard/) | 0.1.0 | 剪贴板中转工具（早期方案，通常不需要） | python3-gi, gtk3 |

## 三、硬件 / 软件环境

- SoC：MSM8953（骁龙 625），PMI8996 充电管理芯片
- 内存 3GB（可用约 2.7GB），屏幕 1080×1920
- 系统：Debian 13 trixie，Phosh / phoc / squeekboard，GDM3 拉起会话
- GPU：Adreno 506，freedreno（mesa-libgallium）正常；Vulkan（turnip）已删以省空间

## 四、构建与安装

所有应用均为纯 Python 自打包，**在 Windows 上也能构建**（无需 `dpkg-deb`）：

```bash
cd <应用目录> && python build.py     # 产出 <应用>_<版本>_all.deb
```

成品在 PC 的 HTTP 服务目录，手机端安装：

```bash
cd /tmp
wget http://<PC的IP>:8000/<包名>.deb
md5sum <包名>.deb                    # 与 PC 端对照
apt install -y ./<包名>.deb           # 自动补依赖
```

> 升级控制中心需额外 `systemctl restart mido-control` 重启 root 后端。

> ⚠️ 自打包要点：`data.tar` 必须包含所有父目录条目（`./usr/` 等），否则 dpkg 报"没有那个文件或目录"。各 `build.py` 已处理。

## 五、串口操作提示

串口默认可能以 root 登录。若以 user 登录（推荐，避免 gsettings 改错用户），注意：

```bash
echo $DBUS_SESSION_BUS_ADDRESS        # 为空则 gsettings 会失败
export DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$(id -u)/bus
sudo -i                               # 需要 root 操作时临时提权，exit 返回 user
```

## 六、几个关键结论（避免重复踩坑）

1. **充电**：`input_current_limit` 锁 100mA（被识别为 SDP）会导致插入即断；写到 2A 恢复。状态栏不显示充电是驱动 bug，看实测电流请用控制中心或 sysfs。
2. **中文输入**：Phosh 禁用 ibus 面板，ibus 方案走不通；`mido-pinyin-keyboard` 用 squeekboard 自定义布局直接提交中文，是已验证可用的系统级方案。im-config 的 ibus/xim/cjkv 是 X11 遗留配置，Phosh 下无效，不要动。
3. **WebKit 透明空白**：根因是在窗口 realize 前调用 `maximize()` + 未保留窗口引用，不是 Adreno 渲染问题；配套软件渲染回退参数见 mido-deepseek / mido-webapp。
4. **B站 412 风控**：弃用 yt-dlp bilisearch，改用自研 WBI 签名 + buvid Cookie + 节流 + 退避，见 mido-bili/bili_search.py。

## 七、许可与致谢

自研部分可自由使用与修改。第三方依赖（yt-dlp、mpv、qrcode、pypinyin 词库等）各自遵循其许可，详见对应项目。
