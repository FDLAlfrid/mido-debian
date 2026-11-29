# PC → mido 文件传输与安装教程

设备连接方式：USB Gadget 串口（PC 端 COM 口，MobaXterm 终端），手机已接入 WiFi。

## 结论：推荐 HTTP over WiFi

手机与 PC 同一局域网时，这是最快最稳的方案，30KB 的 deb 秒传：

**PC 端**（在文件所在目录起服务）：

```bash
python3 -m http.server 8000 --bind 0.0.0.0
```

查 PC 的局域网 IP（Windows）：

```powershell
Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -ne '127.0.0.1' }
```

**手机端**（串口执行）：

```bash
cd /tmp && wget -T 15 http://<PC的IP>:8000/包文件.deb -O 包文件.deb
md5sum 包文件.deb          # 与 PC 端 md5sum 对照，一致才算传对
dpkg -i /tmp/包文件.deb     # 或 apt install -y /tmp/包文件.deb（自动补依赖）
dpkg --configure -a         # 若之前有半安装状态，先执行这个
```

## 弯路记录：串口 ZMODEM 为什么不可行

1. 手机端 `lrzsz` 正常，`rz -be` 能发出 ZRQINIT 握手帧（终端显示 `**B0100000063f694` 乱码属正常协议帧）；
2. 但 **MobaXterm v26 便携版（新 MoTTY 引擎，`UseNewMoTTY=1`）对握手无响应**——既不自动弹出文件选择框，拖拽文件到终端也不触发传输，最终 rz 反复重发 `CCCC...` 后超时退出；
3. 无网兜底方案是 base64 分块 + 键盘注入敲进串口，仅作最后手段（慢且易乱码）。

教训：**串口只用来敲命令，文件传输走网络**。如果手机没有 WiFi，应先打通 USB 网络共享（gadget 加 ECM/RNDIS 功能），再走 HTTP。

## 其他传输方案对比

| 方案 | 可靠性 | 说明 |
|---|---|---|
| HTTP over WiFi | ⭐⭐⭐⭐⭐ | 推荐，配合 md5 校验 |
| USB 网络共享 (RNDIS/ECM) | ⭐⭐⭐⭐⭐ | 无 WiFi 时的正解，需改 gadget 配置 |
| ZMODEM over 串口 | ⭐ | MobaXterm v26 下实测不通 |
| base64 + 键盘注入 | ⭐⭐ | 万金油兜底，易乱码需校验 |
