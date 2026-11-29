#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""mido-pinyin 核心引擎（纯标准库，可复用）。

GUI / 未来的输入法前端 / 其他 mido 应用都可以 import 这个模块，
共用同一份词表、用户习惯和云候选开关。
"""
import json, os, time, bisect, urllib.request, urllib.parse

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
    # 伪音节：pypinyin 把语气词/"嗯"类错映射成单个 n/ng/m/hm，这些"精确匹配"
    # 只会挤掉真正常用的候选，前缀匹配时降级处理。
    FAKE_SYLLABLES = {"n", "ng", "m", "hm", "hng"}
    # 高频单字优先序列（现代汉语常用字，靠前的优先加权）
    COMMON_CHARS = "的一是在不了有和人这中大为上个国我以要他时来用们生到作地于出就分对成会可主发年动同工也能下过子说产种面而方后多定行学法所民得经十三之进着等部度家电力里如水化高自二理起小物现实加量都两体制机当使点从业本去把性好应开它合还因由其些然前外天政四日那社义事平形相全表间样与关各重新线内数正心反你明看原又么利比或但质气第此道向命知常论依洛仙歌华春秋雪梦夜光影音画书名花月风山水" 

    def __init__(self, cloud=None):
        self.chars = _load_json(os.path.join(LIB, "pinyin-table.json"), {})
        self.words = _load_json(os.path.join(LIB, "words-table.json"), {})
        # 常用词补充表：覆盖 pypinyin 词典缺失的日常词（谢谢/在吗/设置…），补充词优先
        extra = _load_json(os.path.join(LIB, "extra-words.json"), {})
        self.common_words = set()
        for key, vals in extra.items():
            self.words[key] = list(dict.fromkeys(list(vals) + self.words.get(key, [])))
            self.common_words.update(vals)
        # 单字高频权重：越靠前权重越高，用于候选排序
        self._char_rank = {ch: i for i, ch in enumerate(self.COMMON_CHARS)}
        # 排序键 + 前缀范围缓存：前缀预测要按字符串起始查，避免每次全表扫描
        self._char_keys = sorted(self.chars.keys())
        self._word_keys = sorted(self.words.keys())
        self.user = _load_json(USER_FILE, {})       # {"词": 次数}
        conf = _load_json(CONF_FILE, {})
        self.cloud_enabled = bool(conf.get("cloud", False)) if cloud is None else cloud
        self.cloud_url = conf.get("cloud_url", "https://www.google.com/inputtools/request")

    def _prefix_range(self, keys, prefix):
        """返回排序键里以 prefix 开头的 [起点, 终点) 区间，O(log N)。"""
        lo = bisect.bisect_left(keys, prefix)
        hi = bisect.bisect_left(keys, prefix + "\uffff", lo)
        return lo, hi

    # ---------- 拼音 -> 候选 ----------
    def candidates(self, pinyin, limit=24, with_cloud=False):
        """前缀预测：输入部分拼音即可出候选（如 ni→你, nih→你好）。

        优先级：精确匹配 > 最短补全 > 更长的词；用户选过的词再加权提前。
        """
        s = (pinyin or "").strip().lower().replace("'", "").replace(" ", "")
        if not s:
            return []

        scored = []  # (rank, subrank, 候选)
        # 1) 单字表：精确及前缀补全（ni→你泥逆；n→那些年呢…）
        lo, hi = self._prefix_range(self._char_keys, s)
        if hi > lo:
            for key in self._char_keys[lo:hi]:
                exact = (key == s)
                extra = len(key) - len(s)          # 需要补几个字母
                fake = key in self.FAKE_SYLLABLES
                # 精确匹配 rank 0；前缀补全按额外字母数排；伪音节降级
                rank = (0 if exact else 1 + min(extra, 6)) + (30 if fake else 0)
                for i, ch in enumerate(self.chars[key][:80]):
                    # 高频字（的一是在不了…）压到最前
                    hot = self._char_rank.get(ch, 999)
                    # 高频字全局序号排在前面；非高频字按词库顺序，但设上限避免淹没
                    sub = hot if hot != 999 else 200 + min(i, 60)
                    scored.append((rank, sub, ch))
        # 2) 词组表：精确及前缀补全（nih→你好/nihao；zhonggu→中国）
        lo, hi = self._prefix_range(self._word_keys, s)
        if hi > lo:
            for key in self._word_keys[lo:hi]:
                exact = (key == s)
                extra = len(key) - len(s)
                # 词组整体排在单字之后；补充的常用词（谢谢/在吗）提到词组最前
                rank = (0 if exact else 1 + min(extra, 6)) + 20
                for i, w in enumerate(self.words[key][:30]):
                    # 生僻叠字四字词（井井有条/竭竭…）大量堆叠，统一降级到词组末尾；
                    # 常用补充词仍提到最前，普通词按词库顺序。
                    if len(w) == 4 and w[0] == w[1]:
                        sub = 100 + i          # 叠字成语排词组最后
                    elif w in self.common_words:
                        sub = -10              # 补充常用词最优先
                    else:
                        sub = i
                    scored.append((rank, sub, w))
        if with_cloud and self.cloud_enabled:
            for i, c in enumerate(self.cloud_candidates(s)):
                scored.append((60, i, c))

        # 排序：先 rank，再词库/高频顺序，用户习惯加权（选过的优先）
        scored.sort(key=lambda x: (x[0], x[1]))
        out, seen = [], set()
        for rank, sub, c in scored:
            if not c or c in seen:
                continue
            seen.add(c)
            out.append(c)
        # 用户习惯：选过的词往前挪，但局限在候选内部稳定排序
        out.sort(key=lambda c: -self.user.get(c, 0))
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
