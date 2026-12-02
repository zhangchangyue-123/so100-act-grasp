#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""go_home：把 follower 臂自动复位到演示数据的标准起始位姿。

背景：
  ACT 策略对起始位姿强条件化（eval_orin_02 因 shoulder_pan 超演示范围 4.5σ 而失败）。
  每轮评估前必须回到 50 条演示的起始均值位姿。本脚本自动完成，无需手掰。

安全设计：
  * 两阶段运动：若大臂低于 SAFE_LIFT，先单独抬大臂（避免拖着肘/腕扫过桌面），
    再全关节同步插值到目标。
  * 限速插值：每 tick 最多 --speed 度（默认 1.5°/tick @30Hz ≈ 45°/s），平滑无甩动。
  * Ctrl+C / SIGTERM 随时中断：中断后保持力矩，臂停在当前位置不掉落。
  * 只写 follower，不碰 leader。

用法（Jetson）：
  cd ~/arm-project
  ~/arm-env/bin/python scripts/go_home.py              # 自动复位（到位后保持力矩锁定）
  ~/arm-env/bin/python scripts/go_home.py --release    # 到位后松力矩（方便手掰微调）
  ~/arm-env/bin/python scripts/go_home.py --dry-run    # 只读当前位置并打印计划，不动臂
  ~/arm-env/bin/python scripts/go_home.py --json       # JSON 结果（供 Supervisor 调用）

退出码：0=到位(全部关节误差<=6°)  2=未到位  1=硬件/通讯错误
"""

import argparse
import json
import os
import signal
import sys
import time

import numpy as np

NAMES = ["shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper"]
# 50 条演示 episode 第 0 帧均值 = 标准起始位
HOME = np.array([7.5, 94.3, -100.0, -99.5, -1.1, 93.3])
SAFE_LIFT = 40.0     # 阶段1：大臂先抬到此角度以上再动其他关节
LIFT_IDX = 1

DEFAULT_PORT = "/dev/serial/by-id/usb-1a86_USB_Single_Serial_5C63050346-if00"
DEFAULT_CALIB = os.path.expanduser("~/arm-work/.cache/calibration/so100/main_follower.json")

_STOP = {"flag": False}


def _on_signal(signum, frame):
    _STOP["flag"] = True


def move_to(bus, start, target, speed, fps=30):
    """限速插值运动到 target；被信号中断则立即返回当前指令位置。"""
    pos = np.array(start, dtype=float)
    dt = 1.0 / fps
    while not _STOP["flag"]:
        diff = target - pos
        if np.all(np.abs(diff) <= speed):
            break
        pos = pos + np.clip(diff, -speed, speed)
        bus.write("Goal_Position", pos)
        time.sleep(dt)
    if not _STOP["flag"]:
        bus.write("Goal_Position", target)
    return pos


def main() -> int:
    ap = argparse.ArgumentParser(description="follower 自动复位到演示标准起始位")
    ap.add_argument("--port", default=os.environ.get("FOLLOWER_PORT", DEFAULT_PORT))
    ap.add_argument("--calib", default=DEFAULT_CALIB)
    ap.add_argument("--speed", type=float, default=1.5, help="每 tick 最大角度(度)，默认1.5≈45°/s")
    ap.add_argument("--release", action="store_true", help="到位后松力矩")
    ap.add_argument("--dry-run", action="store_true", help="只读位置打印计划，不动臂")
    ap.add_argument("--json", action="store_true", help="JSON 输出")
    ap.add_argument("--timeout", type=float, default=30.0, help="总超时秒数")
    args = ap.parse_args()

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    from lerobot.common.robot_devices.motors.feetech import FeetechMotorsBus

    motors = {name: (i + 1, "sts3215") for i, name in enumerate(NAMES)}
    bus = FeetechMotorsBus(port=args.port, motors=motors)
    try:
        bus.connect()
    except Exception as e:
        print(f"串口打开失败: {e}")
        return 1
    try:
        if not os.path.exists(args.calib):
            print(f"找不到校准文件: {args.calib}")
            return 1
        with open(args.calib, encoding="utf-8") as f:
            bus.set_calibration(json.load(f))

        cur = np.asarray(bus.read("Present_Position"), dtype=float)
        err0 = cur - HOME

        if args.dry_run:
            print("dry-run：当前位置与复位计划（未动臂）")
            for i, n in enumerate(NAMES):
                print(f"  {n:<14} {cur[i]:+7.1f}° -> {HOME[i]:+7.1f}°  (差 {err0[i]:+6.1f}°)")
            lift_first = cur[LIFT_IDX] < SAFE_LIFT
            print(f"计划：{'先抬大臂至 %.0f°，再' % SAFE_LIFT if lift_first else ''}全关节插值归位，限速 {args.speed*30:.0f}°/s")
            return 0

        t0 = time.time()
        bus.write("Torque_Enable", 1)
        time.sleep(0.1)

        # 阶段1：大臂低于安全角则先单独抬起
        if cur[LIFT_IDX] < SAFE_LIFT and not _STOP["flag"]:
            t1 = cur.copy()
            t1[LIFT_IDX] = SAFE_LIFT
            cur = move_to(bus, cur, t1, args.speed)

        # 阶段2：全关节同步归位
        if not _STOP["flag"]:
            cur = move_to(bus, cur, HOME, args.speed)

        # 等待物理到位并读回验证
        deadline = t0 + args.timeout
        while time.time() < deadline and not _STOP["flag"]:
            time.sleep(0.4)
            pos = np.asarray(bus.read("Present_Position"), dtype=float)
            if np.all(np.abs(pos - HOME) <= 6.0):
                break
        final = np.asarray(bus.read("Present_Position"), dtype=float)
        err = final - HOME
        ok = bool(np.all(np.abs(err) <= 6.0)) and not _STOP["flag"]

        if args.release or not ok:
            bus.write("Torque_Enable", 0)   # 松力矩：--release 或 失败时(防堵转发热)

        if args.json:
            print(json.dumps({
                "ok": ok, "degrees": [round(float(x), 2) for x in final],
                "error": [round(float(x), 2) for x in err],
                "seconds": round(time.time() - t0, 1),
            }, ensure_ascii=False))
        else:
            for i, n in enumerate(NAMES):
                mark = "OK" if abs(err[i]) <= 6.0 else ">>"
                print(f"  [{mark}] {n:<14} {final[i]:+7.1f}°  (目标 {HOME[i]:+7.1f}°, 误差 {err[i]:+5.1f}°)")
            if _STOP["flag"]:
                print("被中断：臂保持当前位置（力矩锁定）")
            elif ok:
                print(f"✅ 已复位到标准起始位（{time.time()-t0:.1f}s，力矩{'已松开' if args.release else '保持锁定'}）")
            else:
                print("⚠️ 未完全到位（误差>6°），已松力矩，请检查是否卡线/被挡")
        return 0 if ok else 2
    except (ConnectionError, OSError) as e:
        print(f"通讯错误: {e}")
        return 1
    finally:
        try:
            bus.disconnect()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
