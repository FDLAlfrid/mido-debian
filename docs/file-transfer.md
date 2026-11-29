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

## 串口传输结论

串口（ZMODEM/XMODEM）在 MobaXterm v26 下实测无法建立握手，不作为传输方案。**串口只用来敲命令，文件传输走网络**。如果手机没有 WiFi，应先打通 USB 网络共享（gadget 加 ECM/RNDIS 功能），再走 HTTP。

## 可用方案对比
