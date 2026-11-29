# mido-pinyin + mido-pinyin-keyboard

Phosh/Wayland 下中文输入的两种方案。

## mido-pinyin（离线选字面板）

一个普通 GTK 应用：输入拼音开头即可预测候选（如 `nih` → 你好，`xiexie` → 谢谢），点选后进入结果框，再复制到目标 App 粘贴。

- 前缀预测 + 高频字排序 + 常用词补充表
- 学习用户习惯：选过的词下次排前（存 `~/.local/share/mido-pinyin/user_freq.json`）
- 可选云拼音（默认关，Google Input Tools 接口，失败静默跳过）
- 命令行调用：`python3 /usr/local/lib/mido-pinyin/pinyin_core.py nihao`

依赖：`python3-gi gir1.2-gtk-3.0`

## mido-pinyin-keyboard（系统级键盘）

把词库做成 squeekboard 自定义布局，安装后在任意 App 里直接打中文，无需剪贴板中转。

- 三级键盘：声母 → 音节 → 候选汉字，按钮直接提交中文
- 另有常用词快捷页
- 安装后需切换输入源（见下）

依赖：`squeekboard`

### 启用键盘

布局装到 `~/.local/share/squeekboard/keyboards/custom.yaml`，然后：

```bash
gsettings set org.gnome.desktop.input-sources sources "[('xkb', 'us'), ('xkb', 'custom')]"
gsettings set org.gnome.desktop.input-sources current 1
```

点输入框，键盘地球图标切换；或在设置里选 "A user-defined custom layout"。

> 注意：`gsettings` 必须在**图形会话用户**下执行。串口若是独立会话，需先 `export DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$(id -u)/bus`。
