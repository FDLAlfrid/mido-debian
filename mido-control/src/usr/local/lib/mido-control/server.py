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

BAT_DIR = "/sys/class/power_supply/qcom-battery"
USB_DIR = "/sys/class/power_supply/qcom-smbchg-usb"
CAP = BAT_DIR + "/capacity"
STATUS = BAT_DIR + "/status"
CURRENT = BAT_DIR + "/current_now"
VOLTAGE = BAT_DIR + "/voltage_now"
POWER = BAT_DIR + "/power_now"
LIMIT = USB_DIR + "/input_current_limit"
ONLINE = USB_DIR + "/online"
CHARGE_LOG = "/var/log/mido-charge-history.log"
SOURCE_FILES = ["/etc/apt/sources.list"]
HISTORY = []          # 最近 12 小时的采样: {t, cap, cur, st}
HISTORY_LOCK = threading.Lock()
_SVC_CACHE = {"t": 0, "active": False}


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


def sysnum(path):
    try:
        return int(float(sysread(path, "0")))
    except Exception:
        return 0


def charge_fix_active():
    """缓存查询 charge-fix.service 是否在运行（它会每秒覆写电流限值）。"""
    now = time.time()
    if now - _SVC_CACHE["t"] < 60:
        return _SVC_CACHE["active"]
    active = False
    try:
        r = subprocess.run(["systemctl", "is-active", "charge-fix.service"],
                           capture_output=True, text=True, timeout=3)
        active = r.stdout.strip() == "active"
    except Exception:
        pass
    _SVC_CACHE["t"] = now
    _SVC_CACHE["active"] = active
    return active


def charge_summary():
    """根据实测电流判断是否在充电，并计算近 10 分钟电量变化。"""
    cap = sysnum(CAP)
    cur = sysnum(CURRENT)
    st = sysread(STATUS)
    online = sysnum(ONLINE) > 0
    if cur > 1000:
        flow = "charging"
    elif online and cap >= 100:
        flow = "full"
    elif online:
        flow = "idle"
    else:
        flow = "unplugged"
    trend = None
    with HISTORY_LOCK:
        samples = list(HISTORY)
    if samples:
        now = samples[-1]["t"]
        old = next((s for s in samples if now - s["t"] >= 600), samples[0])
        if old is not None and samples[-1]["t"] > old["t"]:
            trend = {
                "minutes": round((samples[-1]["t"] - old["t"]) / 60.0, 1),
                "delta": samples[-1]["cap"] - old["cap"],
                "samples": len(samples),
            }
    return {
        "current_now": cur,
        "voltage_now": sysnum(VOLTAGE),
        "power_now": sysnum(POWER),
        "charger_online": online,
        "flow": flow,
        "trend": trend,
        "charge_fix": charge_fix_active(),
    }


def charge_monitor_loop():
    """每 30 秒记录一次真实电流与电量，用于趋势判断和事后核对。"""
    while True:
        try:
            row = {
                "t": int(time.time()),
                "cap": sysnum(CAP),
                "cur": sysnum(CURRENT),
                "st": sysread(STATUS),
                "limit": sysnum(LIMIT),
            }
            with HISTORY_LOCK:
                HISTORY.append(row)
                if len(HISTORY) > 1440:
                    del HISTORY[:len(HISTORY) - 1440]
            with open(CHARGE_LOG, "a") as f:
                f.write("%s cap=%s cur=%s st=%s limit=%s\n" %
                        (time.strftime("%F %T", time.localtime(row["t"])),
                         row["cap"], row["cur"], row["st"], row["limit"]))
        except Exception as e:
            log("charge_monitor: %s" % e)
        time.sleep(30)


def get_status():
    bl = backlight_path()
    br = mx = None
    if bl:
        br = sysread(os.path.join(bl, "brightness"))
        mx = sysread(os.path.join(bl, "max_brightness"))
    d = {
        "capacity": sysread(CAP),
        "status": sysread(STATUS),
        "limit": sysread(LIMIT),
        "brightness": br,
        "max_brightness": mx,
        "config": load_conf(),
    }
    d.update(charge_summary())
    return d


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


def read_desktop(path):
    d = {}
    try:
        in_main = False
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if line.startswith("["):
                    in_main = (line == "[Desktop Entry]")
                    continue
                if not in_main or "=" not in line or line.startswith("#"):
                    continue
                k, v = line.split("=", 1)
                d[k.strip()] = v.strip()
    except Exception:
        pass
    return d


def desktop_app_map():
    """包名 -> 桌面条目（判断哪些包是真正有图标的应用）。"""
    mapping = {}
    try:
        r = subprocess.run(["dpkg", "-S", "/usr/share/applications/*.desktop"],
                           capture_output=True, text=True, timeout=30)
        pairs = []
        for line in r.stdout.splitlines():
            if ": " not in line:
                continue
            owners, path = line.split(": ", 1)
            pairs.append((owners.split(",")[0].strip(), path))
        if not pairs:
            import glob
            for path in glob.glob("/usr/share/applications/*.desktop"):
                pairs.append((os.path.basename(path)[:-8], path))
        for pkg, path in pairs:
            d = read_desktop(path)
            if d.get("NoDisplay", "").lower() == "true" or d.get("Hidden", "").lower() == "true":
                continue
            if d.get("Type", "Application") != "Application" or not d.get("Name"):
                continue
            mapping.setdefault(pkg, {
                "appname": d.get("Name", ""),
                "icon": d.get("Icon", ""),
                "desktop": os.path.basename(path),
                "comment": d.get("Comment", ""),
                "categories": d.get("Categories", ""),
            })
    except Exception as e:
        log("desktop_app_map: %s" % e)
    return mapping


def package_descriptions():
    """从 /var/lib/dpkg/status 取包简介（第一段 Description）。"""
    out = {}
    try:
        text = open("/var/lib/dpkg/status", encoding="utf-8", errors="replace").read()
        for stanza in text.split("\n\n"):
            pkg = desc = None
            installed = False
            for line in stanza.splitlines():
                if line.startswith("Package:"):
                    pkg = line.split(":", 1)[1].strip()
                elif line.startswith("Status:"):
                    installed = "install ok installed" in line
                elif line.startswith("Description:") and desc is None:
                    desc = line.split(":", 1)[1].strip()
            if pkg and installed and desc:
                out[pkg] = desc
    except Exception as e:
        log("package_descriptions: %s" % e)
    return out


def held_packages():
    try:
        r = subprocess.run(["apt-mark", "showhold"], capture_output=True,
                           text=True, timeout=20)
        return set(x.strip() for x in r.stdout.splitlines() if x.strip())
    except Exception:
        return set()


def list_apps():
    try:
        r = subprocess.run(
            ["dpkg-query", "-W", "-f=${Package}\t${Version}\t${Installed-Size}\n"],
            capture_output=True, text=True, timeout=60,
        )
        desktops = desktop_app_map()
        descs = package_descriptions()
        holds = held_packages()
        apps = []
        for line in r.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) < 3:
                continue
            name = parts[0]
            info = dict(desktops.get(name, {}))
            info.update({
                "name": name,
                "version": parts[1],
                "size": parse_installed_size(parts[2]),
                "description": descs.get(name, ""),
                "hold": name in holds,
            })
            apps.append(info)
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
        elif p == "/charge-history":
            with HISTORY_LOCK:
                data = list(HISTORY[-120:])
            self.reply({"ok": True, "data": data})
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

            elif p == "/app/hold":
                name = str(d.get("name", "")).strip()
                action = d.get("action", "hold")
                if not re.fullmatch(r"[A-Za-z0-9.+\-:]+", name):
                    return self.reply({"ok": False, "error": "bad package name"}, 400)
                if action not in ("hold", "unhold"):
                    return self.reply({"ok": False, "error": "bad action"}, 400)
                r = subprocess.run(["apt-mark", action, name], capture_output=True,
                                   text=True, timeout=60)
                self.reply({"ok": r.returncode == 0,
                            "output": (r.stdout + r.stderr).strip()[-2000:]})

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
    threading.Thread(target=charge_monitor_loop, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    log("listening on 127.0.0.1:%d" % PORT)
    srv.serve_forever()


if __name__ == "__main__":
    main()
