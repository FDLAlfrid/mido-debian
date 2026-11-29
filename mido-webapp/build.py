#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""在 Windows(无 dpkg-deb) 上构建 mido-webapp 的 Debian .deb 包。
deb = ar 归档，含 debian-binary / control.tar.gz / data.tar.gz。
"""
import os, io, tarfile, gzip

ROOT = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(ROOT, "src")
DEBIAN = os.path.join(ROOT, "DEBIAN")
OUT = os.path.join(ROOT, "mido-webapp_1.3_all.deb")

EXECUTABLES = {"webapp-launcher", "postinst", "prerm"}


def tar_gz_of(folder):
    """必须包含所有父目录条目，否则 dpkg 解压时报"没有那个文件或目录"。"""
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode="w", format=tarfile.GNU_FORMAT) as tar:

            def add_dir(arc):
                info = tarfile.TarInfo(arc)
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                info.size = 0
                info.mtime = 0
                info.uid = 0; info.gid = 0
                info.uname = "root"; info.gname = "root"
                tar.addfile(info)

            add_dir("./")
            for base, dirs, files in os.walk(folder):
                dirs.sort(); files.sort()
                rel_base = os.path.relpath(base, folder)
                if rel_base != ".":
                    add_dir("./" + rel_base.replace(os.sep, "/"))
                for name in files:
                    full = os.path.join(base, name)
                    rel = os.path.relpath(full, folder).replace(os.sep, "/")
                    info = tarfile.TarInfo("./" + rel)
                    info.size = os.path.getsize(full)
                    info.mtime = 0
                    info.uid = 0; info.gid = 0
                    info.uname = "root"; info.gname = "root"
                    info.mode = 0o755 if name in EXECUTABLES else 0o644
                    with open(full, "rb") as f:
                        tar.addfile(info, f)
    return buf.getvalue()


def build_control_tar():
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode="w", format=tarfile.GNU_FORMAT) as tar:
            for name in sorted(os.listdir(DEBIAN)):
                full = os.path.join(DEBIAN, name)
                if not os.path.isfile(full):
                    continue
                info = tarfile.TarInfo("./" + name)
                info.size = os.path.getsize(full)
                info.mtime = 0
                info.uid = 0; info.gid = 0
                info.uname = "root"; info.gname = "root"
                info.mode = 0o755 if name in ("postinst", "prerm") else 0o644
                with open(full, "rb") as f:
                    tar.addfile(info, f)
    return buf.getvalue()


def ar_header(name, size):
    n = (name + "/").ljust(16)
    return (n + "0".ljust(12) + "0".ljust(6) + "0".ljust(6) +
            "100644".ljust(8) + str(size).ljust(10) + "`\n").encode()


def build_ar(members):
    out = io.BytesIO()
    out.write(b"!<arch>\n")
    for name, data in members:
        out.write(ar_header(name, len(data)))
        out.write(data)
        if len(data) % 2 == 1:
            out.write(b"\n")
    return out.getvalue()


def main():
    members = [
        ("debian-binary", b"2.0\n"),
        ("control.tar.gz", build_control_tar()),
        ("data.tar.gz", tar_gz_of(SRC)),
    ]
    data = build_ar(members)
    with open(OUT, "wb") as f:
        f.write(data)
    print("built:", OUT, len(data), "bytes")


if __name__ == "__main__":
    main()
