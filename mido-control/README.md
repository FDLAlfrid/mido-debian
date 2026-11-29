# mido-control

红米 Note4X / Debian + Phosh 的触屏控制中心。

## 功能

- **亮度**：无极调节（直接写 sysfs）
- **充电**：显示实测电流（`current_now`）、电压、插电状态、近 10 分钟电量趋势；可设快充/涓流电流与阈值；检测 charge-fix 服务冲突；每 30 秒记日志 `/var/log/mido-charge-history.log`
- **应用管理**：已安装包列表（真实大小、按大小排序/筛选）、应用/依赖分类、详情面板（图标/简介/版本）、`apt-mark hold` 保持版本、启动应用、安装/卸载/更新源

## 架构

GUI 以普通用户运行；需要 root 的操作经 `127.0.0.1:8899` 的 root 后端服务（`server.py`）执行，避免 polkit 密码弹窗遮挡屏幕键盘。

## 依赖

`python3 python3-gi gir1.2-gtk-3.0`

## 安装

```bash
python build.py
apt install -y ./mido-control_*.deb
systemctl restart mido-control       # 升级后重启后端
```
