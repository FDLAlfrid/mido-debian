# mido Debian 适配问题修复笔记（精华版）

只记录根因和最小修复，弯路已剔除。

## 1. 充电充不进去（插上瞬充即断）

**根因**：USB 口被识别为 SDP 模式，`input_current_limit` 锁定 100mA，充电 IC 拒绝启动充电。

**诊断**：

```bash
cat /sys/class/power_supply/qcom-smbchg-usb/input_current_limit   # 100000 = 100mA，异常
cat /sys/class/power_supply/qcom-battery/status                   # Not charging / Discharging
```

**修复**：把输入电流写到 2A 后立即恢复充电。持久化方案见 mido-control 的充电守护（`charge_loop`），逻辑：

- 电量 < 阈值(默认 90%) → 写 `2000000`（快充）
- 电量 ≥ 阈值 → 写 `300000`（涓流护电池）
- 每 30 秒检查一次，读不到电量时默认快充

**已知驱动层 bug**（无解，绕过）：Phosh 状态栏不显示充电状态。查看真实状态：

```bash
upower -i /org/freedesktop/UPower/devices/battery
# 或 cat /sys/class/power_supply/qcom-battery/{capacity,status}
```

## 2. 键盘（squeekboard）不自动弹出 / 中文输入

**根因**：给 `/etc/environment` 写入 `GTK_IM_MODULE=ibus` 等变量后，应用改走 ibus 通道，不再上报 Wayland `text-input` 协议，phoc 收不到“聚焦输入框”信号 → 键盘不弹。

**修复**：删除这些变量，恢复 Wayland 原生输入通道：

```bash
sed -i '/GTK_IM_MODULE=/d; /QT_IM_MODULE=/d; /XMODIFIERS=/d' /etc/environment
systemctl restart gdm3
```

**中文输入的现状结论**：
- **ibus 方案在 Phosh 上走不通**：Phosh 会话以 `ibus-daemon --panel disable` 启动，禁用了面板，引擎即使激活（`ibus engine libpinyin`）也没有候选词 UI（这是走过的弯路，勿重复）；
- 正确路线是 **fcitx5**（自带 layer-shell 候选词窗口，phoc 原生支持）：`apt install fcitx5 fcitx5-chinese-addons fcitx5-frontend-gtk3`，代价是键盘可能需要手动呼出；
- 什么都不装时 squeekboard 弹出正常，只是没有中文。

## 3. “黑屏”其实是假黑屏

**现象**：屏幕看着像关机，其实亮着。

**根因**：环境光传感器自动亮度误判，背光被压到 2%（40/4095）。

**修复**：

```bash
gsettings set org.gnome.settings-daemon.plugins.power ambient-enabled false  # 关自动亮度
brightnessctl set 800                                                        # 手动设亮度 (max 4095)
gsettings set org.gnome.desktop.session idle-delay 300                       # 锁屏延时
```

**注意**：`sleep-inactive-ac-type` 改 `nothing` 只防自动挂起，防不了自动熄屏，两者是不同配置。

## 4. 左上角闪横线 / 电量计 -110 超时

**现象**：屏幕左上角闪横线；日志刷 `qcom-fg: Failed to request SRAM access: -110`、`Unable to get temperature, disabling`。

**根因**：显示链路状态残留 / PMIC 电量计进入坏状态，普通 reboot 不一定能复位。

**修复**：**完全断电关机 → 等 1-2 分钟 → 冷启动**（让 PMIC 彻底掉电复位）。dmesg 确认显示驱动无 DSI/panel 报错，GPU 固件 `a530_pm4.fw` 延迟加载成功属正常。

## 5. 系统清理（安全腾出 700MB+）

```bash
# 1. 删 locales-all 前必须先生成中文 locale，否则界面变英文
printf 'zh_CN.UTF-8 UTF-8\nen_US.UTF-8 UTF-8\n' > /etc/locale.gen
apt install -y locales && locale-gen

# 2. 清理无用大包（模拟先看，再真删）
apt purge -s gnome-user-docs gnome-backgrounds pocketsphinx-en-us \
  anthy-common fonts-wqy-zenhei mesa-vulkan-drivers libqt6webengine6-data locales-all
apt purge -y <确认无误的包列表>
apt autoremove --purge -y    # 会连带清掉 libllvm19 (~120MB)
```

要点：
- **mesa-vulkan-drivers 可以删**：Debian 打包强制依赖 120MB 的 libllvm19，手机无 Vulkan 应用纯属浪费；**freedreno GL（mesa-libgallium）是桌面渲染依赖，绝不能删**；
- `apt purge` 前先 `-s` 模拟，确认 `Remv` 列表里没有 phosh/phoc/gdm3 再执行；
- `apt autoremove` 后跑 `dpkg -l | grep ^ii` 抽查关键包，误删及时 `apt install` 找回。

## 6. 内存/调度优化

```bash
# zram：zstd 压缩 + 25% 内存占比（3GB 机约 700MB swap）
printf 'ALGO=zstd\nPERCENT=25\n' > /etc/default/zramswap
systemctl restart zramswap && zramctl

# CPU 调度：schedutil 自适应（主线内核默认已是，确认即可）
cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor   # 期望 schedutil
```

## 7. Phosh 桌面杂项

- **应用网格默认只显示“移动友好”应用**，自装的桌面应用不显示时，在应用列表里切换“显示全部”；
- **卸载软件等弹窗会压在键盘上面**（Phosh 已知层级问题），涉及确认框的操作建议走串口命令而非 GUI；
- 桌面突然“点不亮”先查亮度/锁屏，再查 `systemctl status gdm3` 和 `ps aux | grep phoc`，显示进程全在跑就是假黑屏（见第 3 节）。

## 8. 诊断命令速查

```bash
# 充电
cat /sys/class/power_supply/qcom-battery/{capacity,status}
cat /sys/class/power_supply/qcom-smbchg-usb/input_current_limit

# 显示
cat /sys/class/backlight/*/brightness     # 当前亮度
brightnessctl set 800                     # 设亮度

# GPU（确认 freedreno 正常）
ls -la /dev/dri/                          # 应有 renderD128
dmesg | grep -E 'a530|msm_dpu' | tail

# 系统日志错误
journalctl -b -p err --no-pager | tail -20
```
