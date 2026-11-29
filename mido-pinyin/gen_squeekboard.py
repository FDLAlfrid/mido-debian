#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用 mido-pinyin 的词库生成 squeekboard 自定义布局 custom.yaml。

原理：squeekboard 是 Phosh 的系统输入法，按钮的 text 可以直接提交中文，
不需要 ibus，也不依赖任何候选面板。本脚本生成三级视图：
  拼音声母 -> 音节 -> 候选汉字
"""
import json, os, sys

LIB = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                   "src/usr/local/lib/mido-pinyin")
OUT = sys.argv[1] if len(sys.argv) > 1 else "custom.yaml"
USER_FILE = os.path.expanduser("~/.local/share/mido-pinyin/user_freq.json")

chars = json.load(open(os.path.join(LIB, "pinyin-table.json"), encoding="utf-8"))
words = json.load(open(os.path.join(LIB, "words-table.json"), encoding="utf-8"))
try:
    user = json.load(open(USER_FILE, encoding="utf-8"))
except Exception:
    user = {}

COMMON_WORDS = [
    "你好", "谢谢", "不客气", "再见", "对不起", "没关系", "请问", "是的", "不是",
    "好的", "可以", "没有", "现在", "今天", "明天", "昨天", "我们", "你们", "他们",
    "什么", "怎么", "为什么", "中国", "手机", "电脑", "时间", "朋友", "工作", "生活",
    "喜欢", "需要", "帮助", "开心", "辛苦", "早上好", "晚上好", "我爱你", "哈哈哈",
]

# 每个音节取前 12 个候选；用户选过的字排前面
MAX_CAND = 12
# 只保留纯 a-z 音节；词库里带有 ê/ń 之类的扩展拼写，键盘上用不到
syllables = sorted(s for s in chars if s and all("a" <= c <= "z" for c in s))

def initial_of(s):
    return s[0]

views = {}
buttons = {}

def cview(name):
    return "c_" + name

def add_button(name, label=None, view=None, outline="change-view"):
    if name in buttons:
        return
    d = {"outline": outline}
    if label:
        d["label"] = label
    if view:
        d["action"] = {"set_view": view}
    buttons[name] = d

# 基础视图：声母
rows = []
initials = sorted(set(initial_of(s) for s in syllables))
for i in range(0, len(initials), 10):
    rows.append(" ".join("k_" + x for x in initials[i:i + 10]))
rows.append("BackSpace words")
rows.append("preferences space Return")
views["base"] = rows
for x in initials:
    add_button("k_" + x, x.upper(), "p_" + x)
add_button("words", "词", "words")
add_button("BackSpace", outline="special-2")
buttons["BackSpace"]["icon"] = "edit-clear-symbolic"
buttons["BackSpace"]["action"] = "erase"
add_button("preferences", outline="special")
buttons["preferences"]["icon"] = "keyboard-mode-symbolic"
buttons["preferences"]["action"] = "show_prefs"
add_button("space", outline="spaceline")
buttons["space"]["text"] = " "
add_button("Return", outline="special-3")
buttons["Return"]["icon"] = "key-enter"
buttons["Return"]["keysym"] = "Return"

# 每个声母的音节视图
for initial in initials:
    syls = [s for s in syllables if initial_of(s) == initial]
    pview = "p_" + initial
    prows = [" ".join("s_" + s for s in syls[j:j + 8]) for j in range(0, len(syls), 8)]
    prows.append("BackSpace back")
    views[pview] = prows
    for s in syls:
        add_button("s_" + s, s, cview(s))
    add_button("back", "拼音", "base")
    add_button("back_" + initial, "返回", pview)

# 每个音节的候选视图
for s in syllables:
    cand = []
    raw = chars[s]
    for ch in raw:
        if ch in cand:
            continue
        cand.append(ch)
        if len(cand) >= MAX_CAND:
            break
    cand.sort(key=lambda c: -user.get(c, 0))
    cv = cview(s)
    vrows = [" ".join(cand[j:j + 8]) for j in range(0, len(cand), 8)]
    vrows.append("BackSpace back_" + initial_of(s))
    views[cv] = vrows
    # 候选字直接用字符本身作为按钮名，squeekboard 会原样提交

# 常用词视图
views["words"] = [" ".join(COMMON_WORDS[j:j + 8]) for j in range(0, len(COMMON_WORDS), 8)]
views["words"].append("BackSpace back")

# 生成 YAML
def q(x):
    return '"' + str(x).replace('\\', '\\\\').replace('"', '\\"') + '"'

lines = ["# 由 mido-pinyin 词库生成，放入 ~/.local/share/squeekboard/keyboards/custom.yaml",
         "---", "outlines:",
         "    default:       { width: 35.657, height: 52 }",
         "    change-view:   { width: 53.485, height: 52 }",
         "    spaceline:     { width: 142.63, height: 52 }",
         "    special:       { width: 44.571, height: 52 }",
         "    special-2:     { width: 53.485, height: 52 }",
         "    special-3:     { width: 62.399, height: 52 }",
         "", "views:"]
for name, rows in views.items():
    lines.append("    %s:" % name)
    for row in rows:
        lines.append("        - " + q(row))
lines += ["", "buttons:"]
for name, props in buttons.items():
    lines.append("    " + q(name) + ":")
    for k, v in props.items():
        if k == "action" and isinstance(v, dict):
            lines.append("        action:")
            for kk, vv in v.items():
                lines.append("            %s: %s" % (kk, q(vv)))
        else:
            lines.append("        %s: %s" % (k, q(v)))

with open(OUT, "w", encoding="utf-8") as f:
    f.write("\n".join(lines) + "\n")
print("wrote", OUT, "views:", len(views), "bytes:", os.path.getsize(OUT))
