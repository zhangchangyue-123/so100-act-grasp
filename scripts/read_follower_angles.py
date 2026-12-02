#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""读取 follower（从臂）六轴当前角度——独立检测/调试工具。

输出每个关节的：标定后角度（度，与数据集/策略同坐标系）、原始计数（0~4095）、
力矩状态，并附与演示标准起始位的偏差供参考。

用法（Jetson）：
  cd ~/arm-project
  ~/arm-env/bin/python scripts/read_follower_angles.py            # 读一次
  ~/arm-env/bin/python scripts/read_follower_angles.py --watch    # 连续刷新，Ctrl+C 退出
  ~/arm-env/bin/python scripts/read_follower_angles.py --json     # JSON 输出（供脚本调用）

  --port   follower 串口（默认 Jetson by-id 路径，可用 FOLLOWER_PORT 环境变量覆盖）
  --calib  校准文件（默认 ~/arm-work/.cache/calibration/so100/main_follower.json）

Windows：
  python scripts\\read_follower_angles.py --port COM6 --calib <lerobot>\\.cache\\calibration\\so100\\main_follower.json

注意：只读不写（不会动臂、不改力矩），可放心随时运行；
      与遥操作/录制同时运行会因串口独占而打开失败，属正常现象。
"""

import argparse
import json
import os
import sys
import time

import numpy as np

NAMES = ["shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper"]
# 50 条演示 episode 第 0 帧均值（仅作参考对比，不参与任何写入）
DEMO_START = np.array([7.5, 94.3, -100.0, -99.5, -1.1, 93.3])

DEFAULT_PORT = "/dev/serial/by-id/usb-1a86_USB_Single_Serial_5C63050346-if00"
DEFAULT_CALIB = os.path.expanduser("~/arm-work/.cache/calibration/so100/main_follower.json")


def read_raw_and_deg(bus, calib):
    """一次读齐：原始计数、力矩、标定角度。

    bus.read() 在 set_calibration 之后会自动应用校准，所以读原始值前
    需临时摘掉校准（纯读操作，不写舵机，安全）。
    """
    bus.calibration = None
    raw = np.asarray(bus.read("Present_Position"), dtype=float)
    torque = np.asarray(bus.read("Torque_Enable"), dtype=int)
    if calib is not None:
        bus.set_calibration(calib)
        deg = np.asarray(bus.read("Present_Position"), dtype=float)
    else:
        deg = raw.copy()
    return raw, torque, deg


def main() -> int:
    ap = argparse.ArgumentParser(description="读取 follower 六轴角度（只读，不动臂）")
    ap.add_argument("--port", default=os.environ.get("FOLLOWER_PORT", DEFAULT_PORT))
    ap.add_argument("--calib", default=DEFAULT_CALIB)
    ap.add_argument("--watch", action="store_true", help="连续刷新（约 5Hz）")
    ap.add_argument("--json", action="store_true", help="单次 JSON 输出")
    args = ap.parse_args()

    from lerobot.common.robot_devices.motors.feetech import FeetechMotorsBus

    motors = {name: (i + 1, "sts3215") for i, name in enumerate(NAMES)}
    bus = FeetechMotorsBus(port=args.port, motors=motors)
    bus.connect()
    try:
        calib = None
        if os.path.exists(args.calib):
            with open(args.calib, encoding="utf-8") as f:
                calib = json.load(f)
        have_calib = calib is not None
        raw, torque, deg = read_raw_and_deg(bus, calib)

        if args.json:
            print(json.dumps({
                "degrees": [round(float(x), 2) for x in deg],
                "raw": [int(x) for x in raw],
                "torque": [int(x) for x in torque],
                "calibrated": have_calib,
                "names": NAMES,
            }, ensure_ascii=False))
            return 0

        def render() -> str:
            lines = []
            tstate = "锁定" if torque.any() else "松开"
            lines.append(f"follower @ {os.path.basename(args.port)}   力矩: {tstate}   校准: {'已加载' if have_calib else '未找到(显示原始值)'}")
            lines.append(f"{'关节':<14}{'角度(°)':>9}{'原始计数':>9}{'力矩':>5}{'距演示起始':>11}")
            for i, name in enumerate(NAMES):
                dev = deg[i] - DEMO_START[i] if have_calib else float('nan')
                dev_s = f"{dev:+7.1f}°" if have_calib else "   --   "
                lines.append(f"{name:<14}{deg[i]:>+9.1f}{int(raw[i]):>9}{int(torque[i]):>5}{dev_s:>11}")
            if have_calib:
                ok = bool(np.all(np.abs(deg - DEMO_START) <= 4.0))
                lines.append("判定: ✅ 在演示起始位 ±4° 内" if ok else "判定: 偏离演示起始位 >4°（评估前建议用 align_start_pose.py 对齐）")
            return "\n".join(lines)

        if not args.watch:
            print(render())
            return 0

        first = True
        nlines = 0
        while True:
            raw, torque, deg = read_raw_and_deg(bus, calib)
            text = render()
            nlines = text.count("\n") + 1
            if not first:
                sys.stdout.write(f"\x1b[{nlines}A")
            first = False
            sys.stdout.write("\x1b[J" + text + "\n")
            sys.stdout.flush()
            time.sleep(0.2)
    except KeyboardInterrupt:
        print("\n已退出")
        return 0
    except (ConnectionError, OSError) as e:
        print(f"读取失败: {e}")
        print("提示：串口被占用（遥操作/录制在跑）或适配器未插好时会这样")
        return 1
    finally:
        try:
            bus.disconnect()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
