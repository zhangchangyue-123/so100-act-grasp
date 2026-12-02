#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""按设备名自动校正 so100.yaml 的 camera_index。

背景：Jetson 上 USB 重新枚举后 /dev/video 索引会漂移（已发生多次），
而 lerobot 配置用的是裸索引，漂了策略就会拿到交换过的两路画面。
本工具按设备名识别（名字烧在相机固件里，永不漂移）：
    laptop(侧视) = "USB Camera"        phone(俯视) = "USB 2.0 Camera"
找到可出帧的采集节点后，把索引写回 yaml。任何 USB 插拔后跑一次即可。

用法（Jetson）：
  ~/arm-env/bin/python scripts/fix_camera_yaml.py
  ~/arm-env/bin/python scripts/fix_camera_yaml.py --yaml /path/to/so100.yaml
"""

import argparse
import re
import sys
from pathlib import Path

import cv2

DEFAULT_YAML = "/home/combest/arm-work/lerobot/configs/robot/so100.yaml"
# 角色 -> 设备名前缀（注意顺序无关："USB 2.0 Camera" 不会匹配 startswith("USB Camera")）
ROLES = {"laptop": "USB Camera", "phone": "USB 2.0 Camera"}


def find_index(prefix: str):
    """返回设备名以 prefix 开头、且能实际出帧的最小 video 索引。"""
    for i in range(8):
        p = Path(f"/sys/class/video4linux/video{i}/name")
        if not (p.exists() and p.read_text().strip().startswith(prefix)):
            continue
        cap = cv2.VideoCapture(i)
        try:
            if not cap.isOpened():
                continue
            for _ in range(5):
                cap.read()
            ok, frame = cap.read()
            if ok and frame is not None:
                return i
        finally:
            cap.release()
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--yaml", default=DEFAULT_YAML)
    args = ap.parse_args()

    found = {}
    for role, prefix in ROLES.items():
        idx = find_index(prefix)
        found[role] = idx
        print(f"{role}({prefix}) -> index {idx}")
    if found["laptop"] is None or found["phone"] is None:
        print("!! 有相机没找到/出不了帧，检查 USB 连接")
        return 1
    if found["laptop"] == found["phone"]:
        print("!! 两个角色映射到同一索引，设备名异常")
        return 1

    y = Path(args.yaml)
    src = y.read_text(encoding="utf-8")
    old = re.findall(r"camera_index: (\d+)", src)
    for role, idx in found.items():
        src = re.sub(rf"({role}:\n(?:.*\n)*?\s+camera_index: )\d+", rf"\g<1>{idx}", src)
    y.write_text(src, encoding="utf-8")
    new = re.findall(r"camera_index: (\d+)", src)
    print(f"yaml camera_index: {old} -> {new}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
