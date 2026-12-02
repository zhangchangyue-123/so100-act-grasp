#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""起始位姿对齐工具：把 follower 臂摆回演示数据采集时的标准起始位。

背景：
  ACT 策略对 observation.state（follower 六轴角）强条件化。eval_orin_02 失败的
  主因就是起始 shoulder_pan=-16.9°，超出 50 条演示的起始范围（-7.9°~+17.7°，
  均值 +7.5°，σ=5.4°）达 4.5σ，策略在分布外状态下动作犹豫、20 秒没走完流程。
  本工具实时读取 follower 当前角并显示与标准起始位的偏差，指导手动摆放。

用法（Jetson）：
  cd ~/arm-project
  PYTHONPATH=~/arm-work ~/arm-env/bin/python scripts/align_start_pose.py
  # 启动后 follower 力矩被关闭，直接用手掰动从臂；
  # 六个关节全部进入容差后显示 ALIGNED，Ctrl+C 退出。

  --once   只读一次并退出（脚本/冒烟测试用），退出码 0=已对齐 2=未对齐
  --tol    每关节容差（度），默认 4.0
  --port   follower 串口，默认 Jetson by-id 路径（可用 FOLLOWER_PORT 环境变量）
  --calib  校准文件，默认 ~/arm-work/.cache/calibration/so100/main_follower.json

Windows：
  python scripts\\align_start_pose.py --port COM6 --calib <lerobot>\\.cache\\calibration\\so100\\main_follower.json
"""

import argparse
import json
import os
import sys
import time

import numpy as np

# 关节顺序与 so100.yaml / 校准文件一致
NAMES = ["shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper"]
# 50 条演示 episode 第 0 帧的均值（标定后度数）
TARGET = np.array([7.5, 94.3, -100.0, -99.5, -1.1, 93.3])

DEFAULT_PORT = "/dev/serial/by-id/usb-1a86_USB_Single_Serial_5C63050346-if00"
DEFAULT_CALIB = os.path.expanduser("~/arm-work/.cache/calibration/so100/main_follower.json")


def main() -> int:
    ap = argparse.ArgumentParser(description="SO-100 follower 起始位姿对齐")
    ap.add_argument("--port", default=os.environ.get("FOLLOWER_PORT", DEFAULT_PORT))
    ap.add_argument("--calib", default=DEFAULT_CALIB)
    ap.add_argument("--tol", type=float, default=4.0, help="每关节容差（度）")
    ap.add_argument("--once", action="store_true", help="只读一次并退出")
    args = ap.parse_args()

    from lerobot.common.robot_devices.motors.feetech import FeetechMotorsBus

    motors = {name: (i + 1, "sts3215") for i, name in enumerate(NAMES)}
    bus = FeetechMotorsBus(port=args.port, motors=motors)
    bus.connect()
    try:
        with open(args.calib, encoding="utf-8") as f:
            bus.set_calibration(json.load(f))

        bus.write("Torque_Enable", 0)  # 松开 follower，允许手掰
        print("follower 力矩已关闭——用手把它掰到标准起始位（Ctrl+C 退出）")

        first = True
        while True:
            pos = np.asarray(bus.read("Present_Position"), dtype=float)
            delta = pos - TARGET
            aligned = bool(np.all(np.abs(delta) <= args.tol))

            lines = []
            for name, p, t, d in zip(NAMES, pos, TARGET, delta):
                mark = "OK " if abs(d) <= args.tol else ">> "
                lines.append(f"{mark}{name:<14} 当前 {p:+7.1f}°  目标 {t:+7.1f}°  偏差 {d:+6.1f}°")
            banner = "ALIGNED 全部就位，可以开始采集/评估" if aligned else f"继续调整（每关节容差 ±{args.tol:.0f}°）"
            block = "\n".join(lines + [banner])

            if args.once:
                print(block)
                return 0 if aligned else 2

            if not first:
                sys.stdout.write(f"\x1b[{len(lines) + 1}A")
            first = False
            sys.stdout.write("\x1b[J" + block + "\n")
            sys.stdout.flush()
            time.sleep(0.2)
    except KeyboardInterrupt:
        print("\n已退出（follower 力矩保持关闭，可继续手摆）")
        return 0
    finally:
        try:
            bus.disconnect()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
