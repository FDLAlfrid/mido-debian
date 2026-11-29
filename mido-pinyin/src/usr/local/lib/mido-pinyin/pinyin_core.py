#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""mido-pinyin 核心引擎（纯标准库，可复用）。

GUI / 未来的输入法前端 / 其他 mido 应用都可以 import 这个模块，
共用同一份词表、用户习惯和云候选开关。
"""
import json, os, time, urllib.request, urllib.parse

LIB = "/usr/local/lib/mido-pinyin"
DATA_DIR = os.path.expanduser("~/.local/share/mido-pinyin")
CONF_DIR = os.path.expanduser("~/.config/mido-pinyin")
USER_FILE = os.path.join(DATA_DIR, "user_freq.json")
CONF_FILE = os.path.join(CONF_DIR, "config.json")
os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(CONF_DIR, exist_ok=True)


def _load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


class PinyinEngine:
    def __init__(self, cloud=None):
        self.chars = _load_json(os.path.join(LIB, "pinyin-table.json"), {})
        self.words = _load_json(os.path.join(LIB, "words-table.json"), {})
        self.user = _load_json(USER_FILE, {})       # {"词": 次数}
        conf = _load_json(CONF_FILE, {})
        self.cloud_enabled = bool(conf.get("cloud", False)) if cloud is None else cloud
        self.cloud_url = conf.get("cloud_url", "https://www.google.com/inputtools/request")

    # ---------- 拼音 -> 候选 ----------
    def candidates(self, pinyin, limit=24, with_cloud=False):
        """本地候选 + 用户习惯加权；with_cloud=True 时追加云候选（网络可用才行）。"""
        s = (pinyin or "").strip().lower()
        if not s:
            return []
        out = []
        if s in self.words:
            out.extend(self.words[s])
        last = s.split("/")[-1].strip()
        if last in self.chars:
            out.extend(self.chars[last])
        if with_cloud and self.cloud_enabled:
            out.extend(self.cloud_candidates(s))
        seen = set()
        out = [c for c in out if c and not (c in seen or seen.add(c))]
        # 用户选过的词优先，其次保持词库原顺序（已按常用度排好）
        out.sort(key=lambda c: (-self.user.get(c, 0),))
        return out[:limit]

    def cloud_candidates(self, pinyin):
        """简单云拼音：Google Input Tools 的非官方接口，失败静默返回空列表。"""
        if not self.cloud_enabled:
            return []
        try:
            url = self.cloud_url + "?" + urllib.parse.urlencode({
                "ime": "pinyin", "text": pinyin})
            req = urllib.request.Request(url, headers={"User-Agent": "mido-pinyin/0.1"})
            with urllib.request.urlopen(req, timeout=4) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
            return list(data[1][0][1])[:20]
        except Exception:
            return []

    # ---------- 学习用户习惯 ----------
    def learn(self, word, weight=1):
        if not word:
            return
        self.user[word] = self.user.get(word, 0) + weight
        self.save_user()

    def forget(self, word):
        if word in self.user:
            del self.user[word]
            self.save_user()

    def save_user(self):
        tmp = USER_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.user, f, ensure_ascii=False)
        os.replace(tmp, USER_FILE)

    def set_cloud(self, enabled, url=None):
        conf = _load_json(CONF_FILE, {})
        conf["cloud"] = bool(enabled)
        if url:
            conf["cloud_url"] = url
        tmp = CONF_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(conf, f, ensure_ascii=False, indent=1)
        os.replace(tmp, CONF_FILE)
        self.cloud_enabled = bool(enabled)
        if url:
            self.cloud_url = url

    def stats(self):
        return {"chars": len(self.chars), "words": len(self.words),
                "learned": len(self.user), "cloud": self.cloud_enabled}


if __name__ == "__main__":
    import sys
    e = PinyinEngine()
    s = " ".join(sys.argv[1:]).strip()
    if s:
        # 供其他程序调用：python3 pinyin_core.py nihao
        for c in e.candidates(s, limit=24, with_cloud=True):
            print(c)
    else:
        print(e.stats())
