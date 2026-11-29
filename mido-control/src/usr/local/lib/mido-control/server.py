#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""mido 控制中心 - root 后台服务
以 root 运行，监听 127.0.0.1，处理亮度/充电/apt/软件源等需要提权的操作。
前端(GUI)以普通用户运行，通过本地 HTTP + token 调用，全程无密码弹窗。
"""
import os, sys, json, time, re, subprocess, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CONF = "/etc/mido-control.conf"
TOKEN = "/etc/mido-control-token"
LOG = "/var/log/mido-control.log"
PORT = 8899
APT_LOCK = threading.Lock()  # 同一时刻只允许一个 apt 操作，防止撞 dpkg 系统锁

DEFAULT = {
    "normal_current": "2000000",
    "trickle_threshold": "90",
    "trickle_current": "300000",
    "interval": "30",
}

CAP = "/sys/class/power_supply/qcom-battery/capacity"
STATUS = "/sys/class/power_supply/qcom-battery/status"
LIMIT = "/sys/class/power_supply/qcom-smbchg-usb/input_current_limit"
SOURCE_FILES = ["/etc/apt/sources.list"]


def log(msg):
    try:
        with open(LOG, "a") as f:
            f.write(time.strftime("%F %T ") + str(msg) + "\n")
    except Exception:
        pass


def load_conf():
    d = dict(DEFAULT)
    try:
        with open(CONF) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                d[k.strip()] = v.strip()
    except Exception:
        pass
    return d


def save_conf(d):
    tmp = CONF + ".tmp"
    with open(tmp, "w") as f:
        for k, v in d.items():
            f.write("%s=%s\n" % (k, v))
    os.replace(tmp, CONF)


def read_token():
    try:
        with open(TOKEN) as f:
            return f.read().strip()
    except Exception:
        return ""


def backlight_path():
    base = "/sys/class/backlight"
    try:
        for d in sorted(os.listdir(base)):
            p = os.path.join(base, d)
            if os.path.exists(os.path.join(p, "brightness")):
                return p
    except Exception:
        pass
    return None


def sysread(path, default="?"):
    try:
        with open(path) as f:
            return f.read().strip()
    except Exception:
        return default


def syswrite(path, value):
    with open(path, "w") as f:
        f.write(str(value))


def get_status():
    bl = backlight_path()
    br = mx = None
    if bl:
        br = sysread(os.path.join(bl, "brightness"))
        mx = sysread(os.path.join(bl, "max_brightness"))
    return {
        "capacity": sysread(CAP),
        "status": sysread(STATUS),
        "limit": sysread(LIMIT),
        "brightness": br,
        "max_brightness": mx,
        "config": load_conf(),
    }


def charge_loop():
    """定期根据电量在快充/涓流之间自动切换。"""
    last = None
    while True:
        try:
            c = load_conf()
            cap = int(sysread(CAP, "0") or 0)
            st = sysread(STATUS, "")
            if "Charging" in st:
                th = int(c.get("trickle_threshold", "90"))
                hi = int(c.get("normal_current", "2000000"))
                lo = int(c.get("trickle_current", "300000"))
                target = lo if cap >= th else hi
                if target != last:
                    syswrite(LIMIT, target)
                    last = target
                    log("charge -> %s (cap=%s)" % (target, cap))
            else:
                last = None
        except Exception as e:
            log("charge_loop: %s" % e)
        try:
            iv = int(load_conf().get("interval", "30"))
        except Exception:
            iv = 30
        time.sleep(max(5, iv))


def list_sources():
    import glob
    files = []
    for p in SOURCE_FILES:
        if os.path.exists(p):
            files.append(p)
    files += sorted(glob.glob("/etc/apt/sources.list.d/*.list"))
    files += sorted(glob.glob("/etc/apt/sources.list.d/*.sources"))
    out = []
    for p in files:
        try:
            with open(p) as f:
                content = f.read()
        except Exception:
            content = ""
        out.append({"file": p, "content": content})
    return out


def parse_installed_size(s):
    """Installed-Size 解析为 KB 整数。
    dpkg 1.22+ 允许带单位后缀（如 "3 MB"、"1,024"），纯 int() 会解析失败。"""
    s = (s or "").strip().replace(",", "")
    m = re.match(r"^([\d.]+)\s*([kKmMgGtT]?)[iI]?[bB]?$", s)
    if not m:
        return 0
    try:
        val = float(m.group(1))
    except Exception:
        return 0
    mult = {"k": 1, "": 1, "m": 1024, "g": 1024 * 1024, "t": 1024 ** 3}
    return int(val * mult.get(m.group(2).lower(), 1))


def list_apps():
    try:
        r = subprocess.run(
            ["dpkg-query", "-W", "-f=${Package}\t${Version}\t${Installed-Size}\n"],
            capture_output=True, text=True, timeout=60,
        )
        apps = []
        for line in r.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) < 3:
                continue
            size = parse_installed_size(parts[2])
            apps.append({"name": parts[0], "version": parts[1], "size": size})
        apps.sort(key=lambda x: x["name"])
        return apps
    except Exception as e:
        log("list_apps: %s" % e)
        return []


def run_apt(action, name=""):
    env = dict(os.environ)
    env["DEBIAN_FRONTEND"] = "noninteractive"
    if action == "update":
        cmd = ["apt-get", "update"]
    elif action == "install":
        cmd = ["apt-get", "install", "-y", name]
    elif action == "remove":
        cmd = ["apt-get", "purge", "-y", name]
    elif action == "autoremove":
        cmd = ["apt-get", "autoremove", "--purge", "-y"]
    else:
        return {"ok": False, "error": "unknown action"}
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=900)
        out = (r.stdout + "\n" + r.stderr).strip()
        return {"ok": r.returncode == 0, "output": out[-6000:], "rc": r.returncode}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "timeout (>900s)"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _auth(self):
        return self.headers.get("X-Token", "") == read_token()

    def reply(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        try:
            n = int(self.headers.get("Content-Length", 0))
            return json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return {}

    def do_GET(self):
        if not self._auth():
            return self.reply({"ok": False, "error": "unauthorized"}, 403)
        p = self.path.split("?")[0]
        if p == "/status":
            self.reply({"ok": True, "data": get_status()})
        elif p == "/apps":
            self.reply({"ok": True, "data": list_apps()})
        elif p == "/sources":
            self.reply({"ok": True, "data": list_sources()})
        else:
            self.reply({"ok": False, "error": "not found"}, 404)

    def do_POST(self):
        if not self._auth():
            return self.reply({"ok": False, "error": "unauthorized"}, 403)
        p = self.path.split("?")[0]
        d = self.body()
        try:
            if p == "/brightness":
                bl = backlight_path()
                if not bl:
                    return self.reply({"ok": False, "error": "no backlight"})
                val = int(d.get("value"))
                mx = int(sysread(os.path.join(bl, "max_brightness"), "4095"))
                val = max(1, min(val, mx))
                syswrite(os.path.join(bl, "brightness"), val)
                self.reply({"ok": True, "value": val})

            elif p == "/charge":
                val = int(d.get("current"))
                syswrite(LIMIT, val)
                self.reply({"ok": True, "current": val})

            elif p == "/charge-config":
                c = load_conf()
                for k in ("normal_current", "trickle_current", "trickle_threshold", "interval"):
                    if k in d:
                        c[k] = str(int(d[k]))
                save_conf(c)
                # 立即应用一次
                cap = int(sysread(CAP, "0") or 0)
                target = int(c["trickle_current"]) if cap >= int(c["trickle_threshold"]) else int(c["normal_current"])
                syswrite(LIMIT, target)
                self.reply({"ok": True, "config": c, "applied": target})

            elif p == "/source":
                path = d.get("file", "")
                content = d.get("content", "")
                if not path.startswith("/etc/apt/"):
                    return self.reply({"ok": False, "error": "bad path"}, 400)
                # 备份
                try:
                    if os.path.exists(path):
                        with open(path) as f:
                            old = f.read()
                        with open(path + ".mido-bak", "w") as f:
                            f.write(old)
                except Exception:
                    pass
                with open(path, "w") as f:
                    f.write(content)
                self.reply({"ok": True})

            elif p in ("/apt-update", "/app/install", "/app/remove", "/app/autoremove"):
                if not APT_LOCK.acquire(blocking=False):
                    return self.reply({"ok": False,
                                       "error": "另一个 apt 操作正在进行中，请等它完成后再试"})
                try:
                    if p == "/apt-update":
                        res = run_apt("update")
                    elif p == "/app/install":
                        res = run_apt("install", str(d.get("name", "")).strip())
                    elif p == "/app/remove":
                        res = run_apt("remove", str(d.get("name", "")).strip())
                    else:
                        res = run_apt("autoremove")
                finally:
                    APT_LOCK.release()
                self.reply(res)

            else:
                self.reply({"ok": False, "error": "not found"}, 404)
        except Exception as e:
            log("handler %s: %s" % (p, e))
            self.reply({"ok": False, "error": str(e)}, 500)


def main():
    log("mido-control server starting")
    # 初始化配置/令牌（正常由 postinst 完成，这里兜底）
    if not os.path.exists(CONF):
        save_conf(DEFAULT)
    if not os.path.exists(TOKEN):
        with open(TOKEN, "w") as f:
            f.write("mido-control")
    threading.Thread(target=charge_loop, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    log("listening on 127.0.0.1:%d" % PORT)
    srv.serve_forever()


if __name__ == "__main__":
    main()
