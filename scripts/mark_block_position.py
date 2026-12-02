#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""侧视积木摆放对照图：在当前侧视画面上画出“积木应该在的位置”绿框。

标准框来自训练数据侧视帧（train_laptop.jpg，episode 0 frame 0）实测：
  bbox=(470,373,77,76)  质心=(509,412)   比例尺 ≈ 3cm/77px = 0.039 cm/px

功能：
  1. 打开侧视相机（按设备名 "USB Camera" 自动找 index，抗重枚举）
  2. 绿色框 = 演示标准位置（积木放这里）
  3. 检测当前红色积木 → 红框 + 箭头指向目标 + 偏移量（像素/厘米）
  4. 结果存 jpg，传到电脑上打开照着摆即可

用法（Jetson）：
  ~/arm-env/bin/python scripts/mark_block_position.py
  ~/arm-env/bin/python scripts/mark_block_position.py --out /tmp/guide.jpg

注意：侧视图只能对齐“左右+高低”两个方向；积木的前后（景深）位置
请用 align_block.py（俯视相机，带 dx/dy 数字反馈）精调。
"""

import argparse
import sys
import time
from pathlib import Path

import cv2
import numpy as np

TARGET_X, TARGET_Y, TARGET_W, TARGET_H = 470, 373, 77, 76
TARGET_CX, TARGET_CY = TARGET_X + TARGET_W // 2, TARGET_Y + TARGET_H // 2
CM_PER_PX = 3.0 / TARGET_W


def find_side_index():
    """侧视相机 = 设备名以 "USB Camera" 开头（俯视是 "USB 2.0 Camera"，不会误配）。"""
    for i in range(8):
        p = Path(f"/sys/class/video4linux/video{i}/name")
        if p.exists() and p.read_text().strip().startswith("USB Camera"):
            cap = cv2.VideoCapture(i)
            try:
                if cap.isOpened():
                    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
                    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
                    for _ in range(60):        # 等自动曝光收敛
                        cap.read()
                    ok, frame = cap.read()
                    if ok and frame is not None:
                        return i, frame
            finally:
                cap.release()
    return None, None


def detect_block(img):
    """找最像积木的红色连通域：够大、够实心、近方形；多个候选取离目标最近的。"""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    mask = cv2.bitwise_or(
        cv2.inRange(hsv, (0, 70, 60), (10, 255, 255)),
        cv2.inRange(hsv, (170, 70, 60), (180, 255, 255)),
    )
    n, _, stats, cents = cv2.connectedComponentsWithStats(mask, 8)
    best = None
    for i in range(1, n):
        x, y, w, h, a = stats[i]
        if a < 800:                      # 积木侧视约 5000px，太小的过滤
            continue
        if a / max(w * h, 1) < 0.55:     # 实心度低的是线缆等
            continue
        if not (0.4 < w / max(h, 1) < 2.5):
            continue
        d = (cents[i][0] - TARGET_CX) ** 2 + (cents[i][1] - TARGET_CY) ** 2
        if best is None or d < best[0]:
            best = (d, int(cents[i][0]), int(cents[i][1]), x, y, w, h)
    return best


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="/tmp/block_placement_guide.jpg")
    args = ap.parse_args()

    idx, frame = find_side_index()
    if frame is None:
        print("找不到侧视相机（USB Camera）")
        return 1
    print(f"侧视相机 index={idx}")

    img = frame.copy()
    # 目标绿框
    cv2.rectangle(img, (TARGET_X, TARGET_Y), (TARGET_X + TARGET_W, TARGET_Y + TARGET_H), (0, 200, 0), 2)
    cv2.putText(img, "TARGET", (TARGET_X, TARGET_Y - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 200, 0), 2)

    blob = detect_block(frame)
    if blob is None:
        cv2.putText(img, "BLOCK NOT FOUND", (30, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 255), 2)
        print("当前画面没检测到积木（在视野里吗？）")
        dist_txt = ""
    else:
        _, cx, cy, x, y, w, h = blob
        cv2.rectangle(img, (x, y), (x + w, y + h), (0, 0, 255), 2)
        cv2.putText(img, "NOW", (x, y - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 255), 2)
        cv2.arrowedLine(img, (cx, cy), (TARGET_CX, TARGET_CY), (255, 200, 0), 2, tipLength=0.08)
        dx, dy = TARGET_CX - cx, TARGET_CY - cy
        dist_txt = f"dx={dx:+d}px({dx*CM_PER_PX:+.1f}cm) dy={dy:+d}px({dy*CM_PER_PX:+.1f}cm)"
        ok = abs(dx) <= 15 and abs(dy) <= 15
        cv2.putText(img, dist_txt, (30, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255) if not ok else (0, 255, 0), 2)
        print(f"积木当前质心 ({cx},{cy})  目标 ({TARGET_CX},{TARGET_CY})  偏移 {dist_txt}" + ("  ✅ OK" if ok else ""))

    cv2.imwrite(args.out, img)
    print(f"对照图已保存: {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
