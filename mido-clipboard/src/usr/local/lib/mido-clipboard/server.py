#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""mido-clipboard - 手机剪贴板接收服务
PC 浏览器打开 http://<手机IP>:8777，输入文字点发送 -> 手机剪贴板。
手机端任意输入框长按即可粘贴中文。依赖 wl-clipboard (Wayland)。
"""
import json
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 8777

PAGE = """<!doctype html>
<html lang="zh">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>mido 剪贴板搬运</title>
<style>
 body { font-family: sans-serif; max-width: 640px; margin: 24px auto; padding: 0 12px; }
 h1 { font-size: 20px; }
 textarea { width: 100%%; height: 180px; font-size: 18px; }
 button { font-size: 18px; padding: 12px 32px; margin-top: 10px; }
 #st { margin-top: 10px; color: #2a7; }
</style>
</head>
<body>
<h1>发送文字到手机剪贴板</h1>
<p>在这里打字（PC 输入法随便用），点发送后到手机上长按输入框选「粘贴」。</p>
<textarea id="t" placeholder="在此输入要发送的文字…"></textarea><br>
<button onclick="send()">发送到手机</button>
<div id="st"></div>
<script>
async function send() {
  const t = document.getElementById('t').value;
  const st = document.getElementById('st');
  if (!t.trim()) { st.textContent = '先输入文字'; return; }
  try {
    const r = await fetch('/set', { method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ text: t }) });
    const j = await r.json();
    st.textContent = j.ok ? '已发送到手机剪贴板，去手机粘贴吧' : '发送失败';
  } catch (e) { st.textContent = '网络错误：' + e; }
}
</script>
</body>
</html>
"""


def set_clipboard(text):
    try:
        p = subprocess.run(["wl-copy", text], timeout=10,
                           capture_output=True)
        return p.returncode == 0
    except Exception as e:
        print("wl-copy failed:", e)
        return False


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        print(fmt % args)

    def do_GET(self):
        body = PAGE.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path != "/set":
            self.send_error(404)
            return
        n = int(self.headers.get("Content-Length", 0) or 0)
        try:
            data = json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            data = {}
        ok = set_clipboard(data.get("text", ""))
        body = json.dumps({"ok": ok}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    print("mido-clipboard listening on 0.0.0.0:%d" % PORT)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
