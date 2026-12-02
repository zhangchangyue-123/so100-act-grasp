#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""积木摆放对齐工具（终端版）：把积木推到演示数据的标准位置。

原理：
  打开俯视相机（自动按设备名 "USB 2.0 Camera" 识别索引，不怕重枚举），
  HSV 阈值检测红色积木的最大连通域质心，与演示训练帧的标准质心
  (519, 203) 对比，实时显示像素偏差。推着积木走，偏差归零即可。

用法（Jetson）：
  cd ~/arm-project
  ~/arm-env/bin/python scripts/align_block.py          # 实时循环，Ctrl+C 退出
  ~/arm-env/bin/python scripts/align_block.py --once   # 单次读取（脚本用）

摆好后建议：用胶带沿积木贴一个方框，以后每轮直接放进框里，秒级复位。
"""

import argparse
import sys
import time
from pathlib import Path

import cv2
import numpy as np

TARGET_X, TARGET_Y = 519, 203   # 演示帧 train_phone 中积木质心
TOL = 12                        # 容差（像素），约 ±5mm


def find_phone_index():
    """按设备名找俯视相机（USB 2.0 Camera）的可采集节点。"""
    for i in range(8):
        p = Path(f"/sys/class/video4linux/video{i}/name")
        if p.exists() and p.read_text().strip().startswith("USB 2.0 Camera"):
            cap = cv2.VideoCapture(i)
            if cap.isOpened():
                ok, frame = cap.read()
                cap.release()
                if ok and frame is not None:
                    return i
    return None


def detect_block(img):
    """返回最大红色连通域 (area, cx, cy, w, h)；找不到返回 None。"""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    mask = cv2.bitwise_or(
        cv2.inRange(hsv, (0, 70, 60), (10, 255, 255)),
        cv2.inRange(hsv, (170, 70, 60), (180, 255, 255)),
    )
    mask[:, :280] = 0   # 排除左半边（机械臂与红色线缆区）
    n, _, stats, cents = cv2.connectedComponentsWithStats(mask, 8)
    best = None
    for i in range(1, n):
        area = stats[i, cv2.CC_STAT_AREA]
        if area < 400:          # 积木至少 ~1800px，过滤碎屑
            continue
        if best is None or area > best[0]:
            best = (area, int(cents[i][0]), int(cents[i][1]),
                    stats[i, cv2.CC_STAT_WIDTH], stats[i, cv2.CC_STAT_HEIGHT])
    return best


def main() -> int:
    ap = argparse.ArgumentParser(description="积木摆放对齐")
    ap.add_argument("--cam", type=int, default=None, help="俯视相机 index（默认自动识别）")
    ap.add_argument("--once", action="store_true", help="只读一次并退出")
    ap.add_argument("--wait", type=float, default=None, metavar="SEC",
                    help="实时引导模式：对齐成功立即返回0；超时未对准返回2")
    args = ap.parse_args()

    idx = args.cam if args.cam is not None else find_phone_index()
    if idx is None:
        print("找不到俯视相机（USB 2.0 Camera）")
        return 1
    cap = cv2.VideoCapture(idx)
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
    for _ in range(60):          # 等自动曝光收敛（这批相机首帧会过曝）
        cap.read()
    print(f"俯视相机 index={idx}，目标质心 ({TARGET_X},{TARGET_Y}) ±{TOL}px")
    print("推着积木移动，看着 dx/dy 归零；Ctrl+C 退出")

    first = True
    deadline = (time.time() + args.wait) if args.wait else None
    try:
        while True:
            ok, img = cap.read()
            if not ok:
                print("读帧失败"); time.sleep(0.5); continue
            blob = detect_block(img)
            if blob is None:
                line = "!! 没检测到红色积木（在视野里吗？被遮挡了吗？）"
                aligned = False
            else:
                _, cx, cy, w, h = blob
                dx, dy = cx - TARGET_X, cy - TARGET_Y
                aligned = abs(dx) <= TOL and abs(dy) <= TOL
                hint = ""
                if not aligned:
                    mv = []
                    if dy > TOL: mv.append("往画面【上】推(远离底边)")
                    elif dy < -TOL: mv.append("往画面【下】拉")
                    if dx > TOL: mv.append("往画面【左】推")
                    elif dx < -TOL: mv.append("往画面【右】推")
                    hint = " → " + "、".join(mv)
                line = (f"积木质心 ({cx},{cy}) 尺寸{w}x{h}  偏差 dx={dx:+4d} dy={dy:+4d}"
                        + ("  ✅ OK 位置正确" if aligned else hint))
            if args.once:
                print(line)
                cap.release()
                return 0 if aligned else 2
            if not first:
                sys.stdout.write("\x1b[1A")
            first = False
            if deadline is not None:
                left = deadline - time.time()
                if aligned:
                    sys.stdout.write("\x1b[K" + line + "\n")
                    sys.stdout.flush()
                    cap.release()
                    return 0
                if left <= 0:
                    sys.stdout.write("\x1b[K" + line + "  ⏰ 超时\n")
                    sys.stdout.flush()
                    cap.release()
                    return 2
                line += f"  [剩余 {max(left, 0):.0f}s]"
            sys.stdout.write("\x1b[K" + line + "\n")
            sys.stdout.flush()
            time.sleep(0.15)
    except KeyboardInterrupt:
        print("\n已退出")
    finally:
        cap.release()
    return 0


if __name__ == "__main__":
    sys.exit(main())
