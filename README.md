# mido-debian

小米红米 Note 4X（代号 **mido**，骁龙 625 / PMI8996）刷 **Debian 13 trixie + Phosh (Wayland)** 主线内核（6.16.3-calicocat-msm8953+）的适配笔记，以及自研触屏控制中心 **mido-control**。

> 参考上游项目：[calico-cat-3333/debian-on-mido](https://github.com/calico-cat-3333/debian-on-mido)

## 目录

| 内容 | 说明 |
|---|---|
| [docs/file-transfer.md](docs/file-transfer.md) | PC → 手机传文件的可靠方案（HTTP over WiFi），以及串口 ZMODEM 的坑 |
| [docs/fixes.md](docs/fixes.md) | 充电不进 / 键盘不弹 / 假黑屏 / 系统清理优化 等问题的根因与最小修复 |
| [mido-control/](mido-control/) | 触屏控制中心源码：亮度无极调节、充电精细管理、免密应用管理 |

## 硬件/软件概况

- SoC：MSM8953（骁龙 625），PMI8996 充电管理芯片
- 内存 3GB（可用约 2.7G），屏幕 1080x1920
- 系统：Debian 13 trixie，Phosh 0.46 / phoc / squeekboard，GDM3 拉起会话
- GPU：Adreno 506，freedreno (mesa-libgallium) 正常工作，Vulkan (turnip) 已删（连带省 190MB LLVM）

## mido-control 简介

针对手机触屏场景的控制中心，解决两个核心痛点：

1. **polkit 密码弹窗遮挡 squeekboard 键盘** —— GUI 以普通用户运行，提权操作全部经 `127.0.0.1:8899` 的 root 后端服务执行，全程无弹窗；
2. **充电精细化** —— 平时电流 / 涓流电流 / 涓流阈值可视化设置，常驻服务自动在快充和涓流间切换。

构建（Windows 无 dpkg-deb 也可）：

```bash
python3 build.py   # 产出 mido-control_<版本>_all.deb
```

安装到手机：

```bash
dpkg -i mido-control_*_all.deb
systemctl restart mido-control   # 升级时需重启后端
```

> ⚠️ 自打包注意：`data.tar` 必须包含所有父目录条目（`./usr/` 等），否则 dpkg 报“没有那个文件或目录”。`build.py` 已处理。
