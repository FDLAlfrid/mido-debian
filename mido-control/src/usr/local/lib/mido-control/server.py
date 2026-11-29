#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""mido 控制中心 - root 后台服务
以 root 运行，监听 127.0.0.1，处理亮度/充电/apt/软件源等需要提权的操作。
前端(GUI)以普通用户运行，通过本地 HTTP + token 调用，全程无密码弹窗。
"""
import os, sys, json, time, re, subprocess, threading, signal
import urllib.request, urllib.error
try:
    import pwd
except Exception:
    pwd = None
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
    "autoclean": "0",
    "autoclean_threshold": "0",        # 0=不看内存；否则 RSS 超过这个(KB)才清理
    "autoclean_blacklist": (
        "gnome-software,evolution-alarm-notify,evolution-source-registry,"
        "evolution-calendar-factory,evolution-addressbook-factory,chatty,gnome-calls,"
        "blueman-applet,blueman-tray,packagekitd,fwupd,geoclue,gnome-weather,gnome-maps"
    ),
    "autoclean_whitelist": "phosh,phoc,squeekboard,systemd,gnome-shell,dbus-daemon,gnome-session-b",
}
OLD_BLACKLIST = "gnome-software"   # 1.3.5 旧默认值，升级时迁移到新完整列表

# 绝对不能杀的关键进程（含系统/桌面/输入/我们自己的服务）
PROTECTED_PROC = {
    "systemd", "init", "kthreadd", "phosh", "phoc", "squeekboard",
    "mido-control", "gnome-shell", "dbus-daemon", "dbus-daemon-launch-helper",
    "sshd", "getty", "login", "NetworkManager", "wpa_supplicant",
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
    # 升级迁移：旧版只清 gnome-software，自动扩展到新完整列表
    if d.get("autoclean_blacklist") == OLD_BLACKLIST:
        d["autoclean_blacklist"] = DEFAULT["autoclean_blacklist"]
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


# ---------------- 后台进程监控 / 清理 ----------------

def proc_list():
    """列出用户进程，按 RSS 内存降序。只保留有名字的进程，标注是否可安全清理。"""
    procs = []
    try:
        r = subprocess.run(
            ["ps", "-eo", "pid=,user=,rss=,comm=,args="],
            capture_output=True, text=True, timeout=20)
    except Exception as e:
        log("proc_list: %s" % e)
        return []
    conf = load_conf()
    wl = set(x.strip() for x in conf.get("autoclean_whitelist", "").split(",") if x.strip())
    for line in r.stdout.splitlines():
        parts = line.strip().split(None, 4)
        if len(parts) < 4:
            continue
        try:
            pid = int(parts[0]); rss = int(parts[2])
        except Exception:
            continue
        user = parts[1]
        comm = parts[3]
        args = parts[4] if len(parts) > 4 else comm
        # 内核线程等没有实际命令行的跳过
        if not comm or pid <= 2:
            continue
        safe = comm in PROTECTED_PROC or comm in wl
        procs.append({
            "pid": pid, "user": user, "rss": rss,
            "name": comm, "cmd": args[:160],
            "protected": safe,
        })
    procs.sort(key=lambda x: -x["rss"])
    return procs


def system_metrics():
    """系统负载/内存/温度，用于后台页顶部概览。"""
    d = {}
    try:
        for line in open("/proc/meminfo"):
            if line.startswith("MemTotal:"):
                d["mem_total"] = int(line.split()[1])
            elif line.startswith("MemAvailable:"):
                d["mem_available"] = int(line.split()[1])
            elif line.startswith("SwapTotal:"):
                d["swap_total"] = int(line.split()[1])
            elif line.startswith("SwapFree:"):
                d["swap_free"] = int(line.split()[1])
        la = os.getloadavg()
        d["load"] = [round(x, 2) for x in la]
    except Exception:
        pass
    d["temp"] = sysnum("/sys/class/thermal/thermal_zone0/temp") / 1000.0
    return d


def kill_proc(pid, force=False):
    """结束一个进程。受保护名单和白名单拦截，防止杀掉桌面/系统。"""
    try:
        pid = int(pid)
    except Exception:
        return {"ok": False, "error": "bad pid"}
    if pid <= 2 or pid == os.getpid():
        return {"ok": False, "error": "禁止结束系统关键进程"}
    try:
        r = subprocess.run(["ps", "-p", str(pid), "-o", "comm="],
                           capture_output=True, text=True, timeout=5)
        comm = r.stdout.strip().splitlines()[0].strip() if r.stdout.strip() else ""
    except Exception:
        comm = ""
    conf = load_conf()
    wl = set(x.strip() for x in conf.get("autoclean_whitelist", "").split(",") if x.strip())
    if comm in PROTECTED_PROC or comm in wl:
        return {"ok": False, "error": "受保护进程，拒绝结束: " + comm}
    try:
        os.kill(pid, signal.SIGKILL if force else signal.SIGTERM)
        log("kill pid=%s comm=%s force=%s" % (pid, comm, force))
        return {"ok": True, "pid": pid, "comm": comm}
    except ProcessLookupError:
        return {"ok": False, "error": "进程已不存在"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# 进程分类知识库: (命令行关键字, 类别, 说明)
# core=桌面/系统核心不可动; optional=Phosh 手机上基本没用; extra=看需求
PROC_RULES = [
    ("gnome-software", "optional", "GNOME 软件中心守护，Phosh 上没用，内存大户"),
    ("evolution-alarm-notify", "optional", "日历闹钟通知，不用日历可关"),
    ("evolution-source-registry", "optional", "邮件/日历账户同步，没配邮箱可关"),
    ("evolution-calendar-factory", "optional", "日历服务，不用日历可关"),
    ("evolution-addressbook-factory", "optional", "通讯录服务，不用通讯录可关"),
    ("chatty", "optional", "短信 App 守护，没 SIM 卡可关"),
    ("gnome-calls", "optional", "电话 App 守护，没 SIM 卡可关"),
    ("blueman-applet", "extra", "蓝牙管理托盘，不用蓝牙可关"),
    ("blueman-tray", "extra", "蓝牙状态图标，不用蓝牙可关"),
    ("packagekitd", "extra", "包管理守护，我们用 apt 直连可关"),
    ("fwupd", "extra", "固件更新守护，基本用不到"),
    ("geoclue", "extra", "定位服务，不需要定位可关"),
    ("gnome-contacts", "extra", "联系人 App 守护"),
    ("gnome-weather", "extra", "天气 App 守护"),
    ("gnome-maps", "extra", "地图 App 守护"),
]
PROC_CATEGORY = {r[0]: r[1] for r in PROC_RULES}
PROC_DESC = {r[0]: r[2] for r in PROC_RULES}

AUTOSTART_DIRS = ["/etc/xdg/autostart", "/home/user/.config/autostart"]


def analyze_procs():
    """分析后台进程：分类 + 说明 + 可省内存统计。"""
    out = []
    total_save = 0
    for p in proc_list():
        cmd = p["cmd"].lower()
        match = next((k for k in PROC_RULES if k[0] in cmd), None)
        if p["protected"]:
            cat, desc = "core", "系统/桌面核心，不能结束"
        elif match:
            cat, desc = match[1], match[2]
        else:
            cat, desc = "unknown", "未分类，需自己判断"
        p["category"] = cat
        p["desc"] = desc
        if cat in ("optional", "extra"):
            total_save += p["rss"]
        out.append(p)
    return {"procs": out, "save_kb": total_save}


def autostart_list():
    """列出 autostart 项，标注是否已被 Hidden=true 覆盖禁用。"""
    entries = {}
    for d in AUTOSTART_DIRS:
        try:
            for fn in sorted(os.listdir(d)):
                if not fn.endswith(".desktop"):
                    continue
                path = os.path.join(d, fn)
                info = read_desktop(path)
                if info.get("NoDisplay", "").lower() == "true":
                    continue
                hidden = info.get("Hidden", "").lower() == "true"
                entries.setdefault(fn, {
                    "file": fn, "name": info.get("Name", fn[:-8]),
                    "exec": info.get("Exec", ""), "hidden": hidden,
                    "path": path,
                })
        except Exception:
            pass
    # 用户级覆盖优先
    userdir = AUTOSTART_DIRS[1]
    try:
        for fn in os.listdir(userdir):
            if not fn.endswith(".desktop"):
                continue
            info = read_desktop(os.path.join(userdir, fn))
            if info.get("Hidden", "").lower() == "true" and fn in entries:
                entries[fn]["hidden"] = True
    except Exception:
        pass
    return sorted(entries.values(), key=lambda x: x["file"])


def set_autostart(fn, disable):
    """在用户级 autostart 目录创建/删除 Hidden=true 覆盖，禁用/启用开机自启。"""
    if not re.fullmatch(r"[A-Za-z0-9_.+\-]+\.desktop", fn):
        return {"ok": False, "error": "bad filename"}
    d = AUTOSTART_DIRS[1]
    try:
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, fn)
        if disable:
            with open(path, "w") as f:
                f.write("[Desktop Entry]\nType=Application\nHidden=true\n")
            # root 写的文件要还给 user，否则桌面会话改不了
            try:
                import pwd as _pwd
                u = _pwd.getpwnam("user")
                os.chown(path, u.pw_uid, u.pw_gid)
            except Exception:
                pass
        else:
            if os.path.exists(path):
                os.remove(path)
        return {"ok": True, "file": fn, "disabled": disable}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def optimize_procs():
    """一键优化：禁用无用进程的开机自启，并结束当前运行的实例。"""
    disabled, killed = [], []
    for p in proc_list():
        cmd = p["cmd"].lower()
        match = next((k for k in PROC_RULES if k[0] in cmd and k[1] in ("optional", "extra")), None)
        if not match:
            continue
        # 结束当前进程
        r = kill_proc(p["pid"])
        if r.get("ok"):
            killed.append(p["name"])
        # 找对应 autostart 并禁用
        key = match[0]
        for e in autostart_list():
            if key in e["exec"].lower() or key in e["file"].lower():
                if not e["hidden"]:
                    sr = set_autostart(e["file"], True)
                    if sr.get("ok"):
                        disabled.append(e["file"])
    return {"ok": True, "killed": killed, "disabled": disabled}


def autoclean_loop():
    """自动清理：定期结束黑名单里的后台进程。默认关闭。
    只按显式黑名单，不按内存阈值，避免误杀正在使用的 WebKit 应用。"""
    while True:
        try:
            conf = load_conf()
            if conf.get("autoclean", "0") == "1":
                blacklist = set(x.strip() for x in
                                conf.get("autoclean_blacklist", "").split(",") if x.strip())
                try:
                    threshold = int(conf.get("autoclean_threshold", "0"))
                except Exception:
                    threshold = 0
                killed = []
                for p in proc_list():
                    if p["protected"] or p["name"] not in blacklist:
                        continue
                    if threshold > 0 and p["rss"] < threshold:
                        continue
                    r = kill_proc(p["pid"])
                    if r.get("ok"):
                        killed.append("%s(%sKB)" % (p["name"], p["rss"]))
                if killed:
                    log("autoclean killed: " + ", ".join(killed))
        except Exception as e:
            log("autoclean_loop: %s" % e)
        time.sleep(120)


# ---------------- 在线更新（GitHub Release） ----------------
UPDATE_API = "https://api.github.com/repos/FDLAlfrid/mido-debian/releases/latest"
MIRRORS = ["", "https://ghproxy.net/", "https://ghfast.top/", "https://gh-proxy.com/"]
_rel_cache = {"t": 0, "data": None}


def ver_tuple(v):
    """'1.3.6' -> (1,3,6)，用于版本比较。"""
    try:
        return tuple(int(x) for x in re.findall(r"\d+", v))
    except Exception:
        return (0,)


def fetch_release(force=False):
    """拉取最新 Release 的资产列表，缓存 10 分钟（GitHub API 限额 60/h）。"""
    now = time.time()
    if not force and _rel_cache["data"] is not None and now - _rel_cache["t"] < 600:
        return _rel_cache["data"]
    try:
        req = urllib.request.Request(UPDATE_API, headers={
            "User-Agent": "mido-control", "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=20) as r:
            j = json.loads(r.read().decode("utf-8"))
        assets = []
        for a in j.get("assets", []):
            name = a.get("name", "")
            if not name.endswith(".deb"):
                continue
            # 文件名格式 mido-xxx_1.2.3_all.deb
            parts = name[:-4].split("_")
            if len(parts) < 2:
                continue
            assets.append({
                "name": name, "pkg": parts[0], "version": parts[1],
                "url": a.get("browser_download_url", ""), "size": a.get("size", 0),
            })
        data = {"ok": True, "tag": j.get("tag_name", ""), "published": j.get("published_at", ""), "assets": assets}
    except Exception as e:
        log("fetch_release: %s" % e)
        data = {"ok": False, "error": str(e)}
        # 拉取失败时保留旧缓存，至少能查到上一次的清单
        if _rel_cache["data"]:
            old = dict(_rel_cache["data"])
            old["stale"] = True
            return old
    _rel_cache["t"] = now
    _rel_cache["data"] = data
    return data


def check_update(pkg=""):
    """返回指定包（或全部 mido-* 包）的最新版本与本地版本对比。"""
    rel = fetch_release()
    if not rel.get("ok"):
        return {"ok": False, "error": rel.get("error", "无法连接 GitHub")}
    # 每个包取版本最高的资产
    best = {}
    for a in rel["assets"]:
        if not a["pkg"].startswith("mido-"):
            continue
        if pkg and a["pkg"] != pkg:
            continue
        cur = best.get(a["pkg"])
        if cur is None or ver_tuple(a["version"]) > ver_tuple(cur["version"]):
            best[a["pkg"]] = a
    out = []
    for name, a in sorted(best.items()):
        try:
            r = subprocess.run(["dpkg-query", "-W", "-f=${Version}", name],
                               capture_output=True, text=True, timeout=10)
            local = r.stdout.strip() if r.returncode == 0 else ""
        except Exception:
            local = ""
        out.append({
            "pkg": name, "local": local, "remote": a["version"],
            "deb": a["name"], "size": a["size"],
            "available": bool(local) and ver_tuple(a["version"]) > ver_tuple(local),
            "installed": bool(local),
        })
    return {"ok": True, "tag": rel["tag"], "stale": rel.get("stale", False), "items": out}


def download_deb(deb_name):
    """下载指定资产：GitHub 直连优先，失败依次尝试镜像。返回本地路径。"""
    rel = fetch_release()
    asset = next((a for a in rel.get("assets", []) if a["name"] == deb_name), None)
    if not asset:
        return {"ok": False, "error": "资产不在清单中: " + deb_name}
    url = asset["url"]
    if not re.fullmatch(r"[A-Za-z0-9_.+\-]+\.deb", deb_name):
        return {"ok": False, "error": "bad deb name"}
    tmp = "/tmp/" + deb_name
    errs = []
    for prefix in MIRRORS:
        target = prefix + url if prefix else url
        try:
            req = urllib.request.Request(target, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=45) as r:
                data = r.read()
            if data[:4] != b"!<ar":
                errs.append((prefix or "direct") + ": not a deb")
                continue
            with open(tmp, "wb") as f:
                f.write(data)
            log("download ok %s via %s (%d bytes)" % (deb_name, prefix or "direct", len(data)))
            return {"ok": True, "path": tmp, "size": len(data), "via": prefix or "direct"}
        except Exception as e:
            errs.append((prefix or "direct") + ": " + str(e)[:80])
    return {"ok": False, "error": "下载失败 " + " | ".join(errs)}


def install_deb(deb_name):
    """下载并用 dpkg 安装。调用方需持有 APT_LOCK。"""
    d = download_deb(deb_name)
    if not d.get("ok"):
        return d
    env = dict(os.environ)
    env["DEBIAN_FRONTEND"] = "noninteractive"
    try:
        r = subprocess.run(["dpkg", "-i", d["path"]], capture_output=True,
                           text=True, env=env, timeout=600)
        out = (r.stdout + "\n" + r.stderr).strip()
        log("dpkg -i %s rc=%s" % (deb_name, r.returncode))
        return {"ok": r.returncode == 0, "output": out[-4000:], "rc": r.returncode,
                "via": d.get("via")}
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
        elif p == "/procs":
            self.reply({"ok": True, "data": proc_list(), "metrics": system_metrics()})
        elif p == "/analyze":
            a = analyze_procs()
            a["autostart"] = autostart_list()
            self.reply({"ok": True, **a})
        elif p == "/autoclean":
            c = load_conf()
            self.reply({"ok": True, "data": {
                "enabled": c.get("autoclean", "0") == "1",
                "blacklist": c.get("autoclean_blacklist", ""),
                "threshold": c.get("autoclean_threshold", "0"),
            }})
        elif p == "/update/check":
            try:
                from urllib.parse import urlparse, parse_qs
                pkg = parse_qs(urlparse(self.path).query).get("pkg", [""])[0]
            except Exception:
                pkg = ""
            self.reply(check_update(pkg))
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

            elif p == "/proc/kill":
                r = kill_proc(d.get("pid"), force=bool(d.get("force")))
                self.reply(r)

            elif p == "/update/check":
                # POST 可带 force=1 强制刷新 Release 缓存
                if d.get("force"):
                    fetch_release(force=True)
                self.reply(check_update(str(d.get("pkg", ""))))

            elif p == "/update/install":
                deb = str(d.get("deb", "")).strip()
                if not deb:
                    return self.reply({"ok": False, "error": "缺少 deb 文件名"})
                if not APT_LOCK.acquire(blocking=False):
                    return self.reply({"ok": False,
                                       "error": "另一个 apt/安装操作正在进行中，请稍后再试"})
                try:
                    res = install_deb(deb)
                finally:
                    APT_LOCK.release()
                self.reply(res)

            elif p == "/proc/optimize":
                self.reply(optimize_procs())

            elif p == "/autostart":
                fn = str(d.get("file", ""))
                disable = bool(d.get("disable", True))
                self.reply(set_autostart(fn, disable))

            elif p == "/autoclean":
                c = load_conf()
                if "enabled" in d:
                    c["autoclean"] = "1" if d.get("enabled") else "0"
                if "blacklist" in d:
                    # 允许逗号/空格分隔，strip 掉空白，禁止换行防止注入配置
                    items = re.split(r"[,，\s]+", str(d.get("blacklist", "")))
                    c["autoclean_blacklist"] = ",".join(x for x in items if re.fullmatch(r"[A-Za-z0-9_\-]+", x))
                if "threshold" in d:
                    try:
                        c["autoclean_threshold"] = str(max(0, int(d["threshold"])))
                    except Exception:
                        pass
                save_conf(c)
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
    threading.Thread(target=autoclean_loop, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    log("listening on 127.0.0.1:%d" % PORT)
    srv.serve_forever()


if __name__ == "__main__":
    main()
