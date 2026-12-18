#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""主从六轴机械臂遥操作 v3 —— 高刷新率 + 自适应平滑（速度与平滑兼顾版）。

v2 实测反馈：默认参数过于保守（speed 600、每 tick 20 counts ≈ 58°/s），跟手慢；
固定死区在慢速时产生"一格一格"的步进感。

v3 的核心改变：
  1) 控制环 30Hz -> 100Hz（--poll 0.01）：每 tick 步长降到 1/3，
     伺服不再"跳大台阶"，同样手速下平滑度显著提升；
  2) 速率限制改用物理单位 counts/s（--max-vel，默认 1500 ≈ 132°/s），
     不再依赖控制频率，调参更直观；
  3) 速度门控平滑：静止时强平滑(alpha=0.20)+死区；移动时弱平滑(alpha=0.85)，
     既压手抖又不拖慢；
  4) 速度前馈（--ff，默认 1 tick）：用估计速度补偿串口+伺服延迟，
     消除"跟随落后一手"的迟滞感；
  5) 伺服速度/加速度 1500/100（介于 v1 的 2047/253 与 v2 的 600/40 之间）。

调参顺序（按症状）：
  觉得慢 -> --max-vel 2000 / --speed 1800 / --ff 1.5
  还抖   -> --speed 1200 / --acc 60 / --alpha-move 0.7
  高频细抖 -> --alpha-still 0.12 / --deadband 5
  步进感 -> --deadband 2 或 1

用法（Windows 默认 COM5/COM6；Jetpack/Linux 默认自动用 /dev/serial/by-id，
     也可用环境变量 TELEOP_MASTER_PORT / TELEOP_SLAVE_PORT 覆盖）：
  python master_slave_teleop_v3.py --measure
  # 客观对比：同一种手部动作跑 30s，比较 J1..J6 的"抖动均值/反转次数"
"""

import argparse
import os
import sys
import time
from collections import deque
from pathlib import Path

import serial.tools.list_ports

_here = Path(__file__).resolve().parent
for cand in (_here.parent / "third_party", _here / "官方sdk依赖"):
    if (cand / "scservo_sdk").is_dir() and str(cand) not in sys.path:
        sys.path.insert(0, str(cand))

from scservo_sdk import (  # type: ignore
    COMM_SUCCESS,
    SMS_STS_ACC,
    SMS_STS_PRESENT_POSITION_L,
    SMS_STS_TORQUE_ENABLE,
    GroupSyncRead,
    PortHandler,
    sms_sts,
)

# ───────────────────────── 改这里 ─────────────────────────
if os.name == "nt":
    _DEF_MASTER, _DEF_SLAVE = "COM5", "COM6"
else:
    _DEF_MASTER = "/dev/serial/by-id/usb-1a86_USB_Single_Serial_5C63050342-if00"  # 主端(原COM5)
    _DEF_SLAVE = "/dev/serial/by-id/usb-1a86_USB_Single_Serial_5C63050346-if00"   # 从端(原COM6)
MASTER_PORT = os.environ.get("TELEOP_MASTER_PORT", _DEF_MASTER)
SLAVE_PORT = os.environ.get("TELEOP_SLAVE_PORT", _DEF_SLAVE)
BAUDRATE = int(os.environ.get("TELEOP_BAUDRATE", "1000000"))

JOINTS = [
    {"master": 1, "slave": 1, "scale": 1, "offset": 0, "ratio": 1.0},
    {"master": 2, "slave": 2, "scale": 1, "offset": 0, "ratio": 1.0},
    {"master": 3, "slave": 3, "scale": 1, "offset": 0, "ratio": 1.0},
    {"master": 4, "slave": 4, "scale": 1, "offset": 0, "ratio": 1.0},
    {"master": 5, "slave": 5, "scale": 1, "offset": 0, "ratio": 1.0},
    {"master": 6, "slave": 6, "scale": 1, "offset": 0, "ratio": 1.0},
]

# v3 默认参数
POLL = 0.010           # 控制周期 10ms = 100Hz（串口不够快时用 0.015）
MAX_VEL_CPS = 1500     # 命令最大速度 counts/s（≈132°/s @4096 counts/rev）
FOLLOW_SPEED = 1500    # 伺服速度档位(0~2047)
FOLLOW_ACC = 100       # 伺服加速度档位(0~253)
ALPHA_STILL = 0.20     # 静止时的 EMA 系数（强平滑）
ALPHA_MOVE = 0.85      # 移动时的 EMA 系数（弱平滑，保跟手）
V_LO = 2.0             # counts/tick，低于此视为静止
V_HI = 25.0            # counts/tick，高于此视为快速移动
FF_TICKS = 1.0         # 速度前馈提前量（tick 数）
DEADBAND = 3           # 静止死区(counts)
MEDIAN_WINDOW = 3
# ───────────────────────── 到此为止 ─────────────────────────

COUNTS_PER_REV = 4096
POS_LEN = 2


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def pick_port(default: str, hint: str):
    if default and os.path.exists(default):
        return default
    ports = sorted(serial.tools.list_ports.comports(), key=lambda p: p.device.lower())
    if not ports:
        print(f"[{hint}] 未发现任何串口")
        return None
    if all(p.device.upper() != default.upper() for p in ports):
        print(f"[{hint}] 未找到 {default}，可用端口：")
        for i, p in enumerate(ports):
            print(f"  [{i}] {p.device}  {p.description}")
        while True:
            raw = input(f"  请输入编号(0~{len(ports)-1})：").strip()
            try:
                idx = int(raw)
            except ValueError:
                print("  请输入数字")
                continue
            if 0 <= idx < len(ports):
                return ports[idx].device
            print("  编号越界")
    return default


def make_txpacket(pkt, position: int, speed: int, acc: int):
    position = pkt.scs_toscs(position, 15)
    return [
        acc,
        pkt.scs_lobyte(position),
        pkt.scs_hibyte(position),
        0,
        0,
        pkt.scs_lobyte(speed),
        pkt.scs_hibyte(speed),
    ]


def read_pos(pkt, sid: int):
    pos, result, _err = pkt.ReadPos(sid)
    return int(pos) if result == COMM_SUCCESS else None


def main() -> int:
    ap = argparse.ArgumentParser(description="主从遥操作 v3（100Hz + 自适应平滑）")
    ap.add_argument("--poll", type=float, default=POLL, help="控制周期(s)，默认 0.01")
    ap.add_argument("--max-vel", type=int, default=MAX_VEL_CPS, help="最大速度 counts/s")
    ap.add_argument("--speed", type=int, default=FOLLOW_SPEED)
    ap.add_argument("--acc", type=int, default=FOLLOW_ACC)
    ap.add_argument("--alpha-still", type=float, default=ALPHA_STILL)
    ap.add_argument("--alpha-move", type=float, default=ALPHA_MOVE)
    ap.add_argument("--ff", type=float, default=FF_TICKS, help="速度前馈提前量(tick)")
    ap.add_argument("--deadband", type=int, default=DEADBAND)
    ap.add_argument("--measure", action="store_true", help="统计从臂实际位置抖动")
    ap.add_argument("--enable-torque", action="store_true", help="启动时给从臂上力矩")
    args = ap.parse_args()

    master_port = pick_port(MASTER_PORT, "主端")
    slave_port = pick_port(SLAVE_PORT, "从端")
    if master_port is None or slave_port is None:
        return 1

    master_ph = PortHandler(master_port)
    slave_ph = PortHandler(slave_port)
    for ph, name in ((master_ph, "主端"), (slave_ph, "从端")):
        if not ph.openPort() or not ph.setBaudRate(BAUDRATE):
            print(f"[{name}] 打开串口或设置波特率失败")
            return 1

    master_pkt = sms_sts(master_ph)
    slave_pkt = sms_sts(slave_ph)

    master_reader = GroupSyncRead(master_pkt, SMS_STS_PRESENT_POSITION_L, POS_LEN)
    for j in JOINTS:
        master_reader.addParam(j["master"])

    slave_ids = [j["slave"] for j in JOINTS]

    if args.enable_torque:
        for sid in slave_ids:
            slave_pkt.write1ByteTxRx(sid, SMS_STS_TORQUE_ENABLE, 1)
        print("已为从臂 6 个舵机使能力矩")

    slave_reader = None
    if args.measure:
        slave_reader = GroupSyncRead(slave_pkt, SMS_STS_PRESENT_POSITION_L, POS_LEN)
        for sid in slave_ids:
            slave_reader.addParam(sid)

    # 安全启动：从实际位置起步
    seed = {}
    for sid in slave_ids:
        p = read_pos(slave_pkt, sid)
        seed[sid] = 2048 if p is None else p
    smoothed = {sid: float(seed[sid]) for sid in slave_ids}
    last_cmd = {sid: float(seed[sid]) for sid in slave_ids}
    last_written = dict(seed)
    medians = {sid: deque(maxlen=MEDIAN_WINDOW) for sid in slave_ids}
    prev_med = {sid: None for sid in slave_ids}
    vel = {sid: 0.0 for sid in slave_ids}      # counts/tick

    max_step = max(1, int(round(args.max_vel * args.poll)))  # counts/tick

    print(f"主端 {master_port} / 从端 {slave_port} @ {BAUDRATE}")
    print(f"参数: poll={args.poll*1000:.1f}ms max_vel={args.max_vel}cps(max_step={max_step}) "
          f"speed={args.speed} acc={args.acc} alpha={args.alpha_still}~{args.alpha_move} "
          f"ff={args.ff}tick deadband={args.deadband}")
    print("移动主端 → 从端平滑跟随。Ctrl+C 退出。\n")

    t_loop = time.perf_counter()
    next_t = t_loop
    n_ticks = n_writes = 0
    meas_prev = {sid: None for sid in slave_ids}
    meas_t = time.perf_counter()
    meas = {sid: {"sum_d": 0.0, "n": 0, "rev": 0, "last_d": 0} for sid in slave_ids}

    try:
        while True:
            master_reader.txRxPacket()
            slave_pkt.groupSyncWrite.clearParam()
            targets_written = 0
            diag = []

            for joint in JOINTS:
                mid, sid = joint["master"], joint["slave"]
                avail = master_reader.isAvailable(mid, SMS_STS_PRESENT_POSITION_L, POS_LEN)
                if isinstance(avail, tuple):
                    avail = avail[0]
                if not avail:
                    diag.append(f"M{mid}=--")
                    continue
                raw = master_reader.getData(mid, SMS_STS_PRESENT_POSITION_L, POS_LEN)
                mpos = master_pkt.scs_tohost(raw, 15)
                diag.append(f"M{mid}={mpos}")

                ratio = joint.get("ratio", 1.0)
                if joint["scale"] == 1:
                    desired = int(round(mpos * ratio))
                else:
                    desired = COUNTS_PER_REV - 1 - int(round(mpos * ratio))
                desired = clamp(desired + joint["offset"], 0, 4095)

                # ① 中值滤波
                medians[sid].append(desired)
                med = float(sorted(medians[sid])[len(medians[sid]) // 2])

                # ② 速度估计（counts/tick，用中值信号差分）
                if prev_med[sid] is not None:
                    inst = med - prev_med[sid]
                    vel[sid] = vel[sid] + 0.35 * (inst - vel[sid])
                prev_med[sid] = med

                # ③ 速度门控 EMA：静止强平滑，移动弱平滑
                sp = abs(vel[sid])
                k = clamp((sp - V_LO) / max(V_HI - V_LO, 1e-6), 0.0, 1.0)
                alpha = args.alpha_still + (args.alpha_move - args.alpha_still) * k
                smoothed[sid] = smoothed[sid] + alpha * (med - smoothed[sid])

                # ④ 速度前馈：按估计速度提前一点，抵消延迟
                target = smoothed[sid] + args.ff * vel[sid]

                # ⑤ 速率限制（counts/tick）
                diff = target - last_cmd[sid]
                step = clamp(diff, -max_step, max_step)
                cmd = int(round(last_cmd[sid] + step))
                cmd = clamp(cmd, 0, 4095)
                last_cmd[sid] = cmd

                # ⑥ 静止死区（移动时不启用）
                if sp < V_LO and abs(cmd - last_written[sid]) < max(args.deadband, 1):
                    continue

                slave_pkt.groupSyncWrite.addParam(
                    sid, make_txpacket(slave_pkt, cmd, args.speed, args.acc)
                )
                last_written[sid] = cmd
                targets_written += 1

            if targets_written:
                slave_pkt.groupSyncWrite.txPacket()
                n_writes += 1
            n_ticks += 1

            if args.measure and slave_reader is not None:
                slave_reader.txRxPacket()
                for sid in slave_ids:
                    av = slave_reader.isAvailable(sid, SMS_STS_PRESENT_POSITION_L, POS_LEN)
                    if isinstance(av, tuple):
                        av = av[0]
                    if not av:
                        continue
                    p = slave_reader.getData(sid, SMS_STS_PRESENT_POSITION_L, POS_LEN)
                    prev = meas_prev[sid]
                    if prev is not None:
                        d = p - prev
                        m = meas[sid]
                        m["sum_d"] += abs(d)
                        m["n"] += 1
                        if d != 0 and m["last_d"] != 0 and (d > 0) != (m["last_d"] > 0):
                            m["rev"] += 1
                        if d != 0:
                            m["last_d"] = d
                    meas_prev[sid] = p

            now = time.perf_counter()
            if now - t_loop >= 2.0:
                hz = n_ticks / (now - t_loop)
                line = f"[{hz:5.1f}Hz 写{n_writes:3d}/{n_ticks:3d}]"
                if args.measure:
                    for sid in slave_ids:
                        m = meas[sid]
                        if m["n"]:
                            avg = m["sum_d"] / m["n"]
                            rev = m["rev"] / (now - meas_t)
                            line += f" J{sid}:{avg:.1f}c/{rev:.1f}r"
                        meas[sid] = {"sum_d": 0.0, "n": 0, "rev": 0, "last_d": 0}
                print("\n" + line)
                t_loop, n_ticks, n_writes = now, 0, 0
                meas_t = now

            print("  ".join(diag) + " \033[K", end="\r")

            # 固定节拍
            next_t += args.poll
            remain = next_t - time.perf_counter()
            if remain > 0:
                time.sleep(remain)
            else:
                next_t = time.perf_counter()
    except KeyboardInterrupt:
        print("\n已停止")
        return 0
    finally:
        slave_ph.closePort()
        master_ph.closePort()


if __name__ == "__main__":
    sys.exit(main())
