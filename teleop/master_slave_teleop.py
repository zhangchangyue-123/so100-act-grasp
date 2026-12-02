#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""主从六轴机械臂遥操作：主端实时读取，从端同步模仿。

端口配置（跨平台）：
  Windows 默认 COM5(主) / COM6(从)；
  Linux 默认按硬件序列号绑定的 /dev/serial/by-id/... 路径（换 USB 口不漂移）。
  环境变量覆盖：TELEOP_MASTER_PORT / TELEOP_SLAVE_PORT / TELEOP_BAUDRATE

安全行为（相对旧版的改动）：
  * 启动时序：主端力矩关闭（保证能用手推动）→ 从端先把“当前位置”写为目标 →
    再从端上力矩。杜绝旧版盲写中位 2048 导致的开机甩臂。
  * 软接入：最初 1 秒低通系数 0.15 缓慢贴合主端姿态，之后恢复 0.7 正常跟随。
  * 退出（Ctrl+C / SIGTERM / --duration 到时）：自动关闭从端力矩，臂可手掰。

用法：
  python master_slave_teleop.py                 # 一直运行，Ctrl+C 停止
  python master_slave_teleop.py --duration 30   # 运行 30 秒自动退出
"""

import argparse
import os
import signal
import sys
import time
from pathlib import Path

import serial.tools.list_ports

# 飞特 SDK（优先仓库自带 third_party，其次已 pip 安装的 scservo_sdk）
SDK_DIR = Path(__file__).resolve().parent.parent / "third_party" / "scservo_sdk"
SDK_PARENT = SDK_DIR.parent
if SDK_PARENT.is_dir() and str(SDK_PARENT) not in sys.path:
    sys.path.insert(0, str(SDK_PARENT))

from scservo_sdk import (  # type: ignore
    COMM_SUCCESS,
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
    # 与 lerobot so100.yaml 一致：按 CH343 硬件序列号绑定
    _DEF_MASTER = "/dev/serial/by-id/usb-1a86_USB_Single_Serial_5C63050342-if00"  # 主端(原COM5)
    _DEF_SLAVE = "/dev/serial/by-id/usb-1a86_USB_Single_Serial_5C63050346-if00"   # 从端(原COM6)

MASTER_PORT = os.environ.get("TELEOP_MASTER_PORT", _DEF_MASTER)
SLAVE_PORT = os.environ.get("TELEOP_SLAVE_PORT", _DEF_SLAVE)
BAUDRATE = int(os.environ.get("TELEOP_BAUDRATE", "1000000"))

# 关节映射：列表每一项 -> (主端servo_id, 从端servo_id, 方向系数, 零位补偿)
#   master : 主端读取该舵机的位置
#   slave  : 从端写入该舵机的目标位置
#   scale  : +1 同向跟随 / -1 反向（镜像）跟随
#   offset : 额外位置补偿，用于消除中位误差（单位：位置单位 0~4095）
#   ratio  : 比例系数，用于校准主从舵机的机械误差（默认1.0）
#   校准方法：将主端放到某个已知位置，读取从端实际位置，offset = 主端位置 - 从端位置
JOINTS = [
    {"master": 1, "slave": 1, "scale": 1, "offset": 0, "ratio": 1.0},   # 关节1
    {"master": 2, "slave": 2, "scale": 1, "offset": 0, "ratio": 1.0},   # 关节2
    {"master": 3, "slave": 3, "scale": 1, "offset": 0, "ratio": 1.0},   # 关节3
    {"master": 4, "slave": 4, "scale": 1, "offset": 0, "ratio": 1.0},   # 关节4
    {"master": 5, "slave": 5, "scale": 1, "offset": 0, "ratio": 1.0},   # 关节5
    {"master": 6, "slave": 6, "scale": 1, "offset": 0, "ratio": 1.0},   # 关节6
]

FOLLOW_SPEED = 2047   # 从端运动速度(0~2047)，2047=最快
FOLLOW_ACC = 253      # 从端加速度(0~253)，253=最快响应
DEADBAND = 1          # 死区：主从角度差小于该值时不写，防止抖动
LOWPASS = 0.7         # 低通滤波系数(0~1)，越大响应越快；0=关闭（纯绝对跟随建议0.7~1.0）
ENGAGE_LOWPASS = 0.15 # 软接入阶段的低通系数（缓慢贴合主端，防甩臂）
ENGAGE_TICKS = 30     # 软接入持续的周期数（30 x 0.03s ≈ 1 秒）

POLL_INTERVAL = 0.03  # 刷新周期(秒)，越快跟随越跟手，建议 0.03~0.1
# ───────────────────────── 到此为止 ─────────────────────────

COUNTS_PER_REVOLUTION = 4096
POSITION_DATA_LENGTH = 2
MID = 2048  # 中位（飞特中位校准后的 0 度）

_STOP = {"flag": False}


def _on_signal(signum, frame):
    _STOP["flag"] = True


def clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def pick_port(default: str, hint: str) -> str | None:
    """选择串口。

    默认串口存在（含 Linux by-id 符号链接）则直接使用；
    否则列出系统串口让用户手动选择。找不到任何串口返回 None。
    """
    if default and os.path.exists(default):
        return default
    ports = sorted(
        serial.tools.list_ports.comports(), key=lambda p: p.device.lower()
    )
    if not ports:
        print(f"[{hint}] 未发现任何串口")
        return None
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


def set_torque(pkt, ids, value: int) -> None:
    """批量开/关力矩。"""
    for sid in ids:
        pkt.write1ByteTxRx(sid, SMS_STS_TORQUE_ENABLE, value)


def seed_goals_to_current(slave_pkt, slave_ids) -> dict[int, int]:
    """把从端“当前位置”写为目标位置。

    必须在从端上力矩之前执行：STS 系列上力矩瞬间会冲向 Goal 寄存器里的
    旧值，若旧值是上次运行残留，机械臂会突然甩动。
    返回 {id: 当前位置}，同时用作跟随循环的输出种子。
    """
    pos = {}
    for sid in slave_ids:
        p, result, err = slave_pkt.ReadPos(sid)
        if result != COMM_SUCCESS:
            raise RuntimeError(f"读取从端 {sid} 当前位置失败 (err=0x{err:02X})")
        pos[sid] = int(p)
    for sid, p in pos.items():
        slave_pkt.WritePosEx(sid, p, 400, 50)   # 慢速写入当前位置，无位移
    return pos


def main() -> int:
    ap = argparse.ArgumentParser(description="SO-100 主从臂遥操作")
    ap.add_argument("--duration", type=float, default=None,
                    help="运行 N 秒后自动退出（默认一直运行到 Ctrl+C）")
    args = ap.parse_args()

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    master_port = pick_port(MASTER_PORT, "主端")
    slave_port = pick_port(SLAVE_PORT, "从端")
    if master_port is None or slave_port is None:
        return 1
    if master_port == slave_port:
        print("主端和从端不能是同一个串口")
        return 1

    master_ph = PortHandler(master_port)
    slave_ph = PortHandler(slave_port)

    if not master_ph.openPort():
        print(f"主端串口 {master_port} 打开失败")
        return 1
    if not master_ph.setBaudRate(BAUDRATE):
        print(f"主端串口 {master_port} 设置波特率 {BAUDRATE} 失败")
        master_ph.closePort()
        return 1

    if not slave_ph.openPort():
        print(f"从端串口 {slave_port} 打开失败")
        master_ph.closePort()
        return 1
    if not slave_ph.setBaudRate(BAUDRATE):
        print(f"从端串口 {slave_port} 设置波特率 {BAUDRATE} 失败")
        slave_ph.closePort()
        master_ph.closePort()
        return 1

    master_pkt = sms_sts(master_ph)
    slave_pkt = sms_sts(slave_ph)
    master_ids = [j["master"] for j in JOINTS]
    slave_ids = [j["slave"] for j in JOINTS]

    print(f"主端 {master_port} / 从端 {slave_port} @ {BAUDRATE}")

    try:
        # ── 安全上力矩时序 ──
        set_torque(master_pkt, master_ids, 0)               # 主端松开（可手推）
        seed = seed_goals_to_current(slave_pkt, slave_ids)  # 从端目标=当前位置
        set_torque(slave_pkt, slave_ids, 1)                 # 从端上力矩（不会跳）
        print(f"从端已上力矩，起始位置 {seed}")

        master_reader = GroupSyncRead(master_pkt, SMS_STS_PRESENT_POSITION_L, POSITION_DATA_LENGTH)
        for servo_id in master_ids:
            master_reader.addParam(servo_id)

        slave_writer_group = slave_pkt.groupSyncWrite
        slave_writer_group.clearParam()

        low_pass = dict(seed)     # 低通滤波状态，从实际位置起步
        last_output = dict(seed)  # 上次写入值，配合死区减少无谓写入
        print("开始跟随。Ctrl+C 退出（自动释放从端力矩）")

        tick = 0
        master_fail_ticks = 0
        t_start = time.perf_counter()
        while not _STOP["flag"]:
            if args.duration is not None and (time.perf_counter() - t_start) >= args.duration:
                break

            # 1) 一次同步读主端所有关节
            master_reader.txRxPacket()

            # 2) 逐关节换算目标位置
            targets: dict[int, int] = {}
            master_reads = []
            master_ok = 0
            for joint in JOINTS:
                mid_, sid_ = joint["master"], joint["slave"]
                avail = master_reader.isAvailable(mid_, SMS_STS_PRESENT_POSITION_L, POSITION_DATA_LENGTH)
                if isinstance(avail, tuple):   # 仓库自带 SDK 的 isAvailable 返回 (bool, error)
                    avail = avail[0]
                if not avail:
                    master_reads.append(f"M{mid_}:xx")
                    targets[sid_] = last_output[sid_]
                    continue

                master_ok += 1
                raw = master_reader.getData(mid_, SMS_STS_PRESENT_POSITION_L, POSITION_DATA_LENGTH)
                master_pos = master_pkt.scs_tohost(raw, 15)
                master_reads.append(f"M{mid_}:{master_pos}")

                desired = int(master_pos * joint["ratio"] * joint["scale"] + joint["offset"])
                desired = clamp(desired, 0, COUNTS_PER_REVOLUTION - 1)

                # 软接入：最初 ENGAGE_TICKS 个周期用更小的低通系数
                coeff = ENGAGE_LOWPASS if tick < ENGAGE_TICKS else LOWPASS
                smoothed = int(coeff * desired + (1 - coeff) * low_pass[sid_])
                smoothed = clamp(smoothed, 0, COUNTS_PER_REVOLUTION - 1)
                low_pass[sid_] = smoothed
                targets[sid_] = smoothed

            # 主端总线看门狗：连续 ~1.5 秒一个关节都读不到 → 明确报错退出
            # （典型原因：主臂 12V 没供电 / 信号线松 / 适配器故障）
            if master_ok == 0:
                master_fail_ticks += 1
                if master_fail_ticks >= 50:
                    raise RuntimeError(
                        "主端总线 1.5 秒无应答。请检查："
                        "① 主臂 12V 电源砖指示灯与 DC 插头 "
                        "② 适配器与臂上第一颗舵机之间的 3 芯信号线 "
                        "③ 仍不明则做适配器交换测试（见 docs/01-hardware-setup.md 排障节）"
                    )
            else:
                master_fail_ticks = 0

            tick += 1

            # 3) 死区过滤 + 批量写入
            targets_written = 0
            slave_writer_group.clearParam()
            for joint in JOINTS:
                sid_ = joint["slave"]
                target = targets.get(sid_)
                if target is None:
                    continue
                if abs(target - last_output[sid_]) < DEADBAND:
                    continue
                pos_enc = slave_pkt.scs_toscs(target, 15)
                txpacket = [
                    FOLLOW_ACC,
                    slave_pkt.scs_lobyte(pos_enc),
                    slave_pkt.scs_hibyte(pos_enc),
                    0, 0,
                    slave_pkt.scs_lobyte(FOLLOW_SPEED),
                    slave_pkt.scs_hibyte(FOLLOW_SPEED),
                ]
                slave_writer_group.addParam(sid_, txpacket)
                last_output[sid_] = target
                targets_written += 1

            if targets_written:
                slave_writer_group.txPacket()

            # 诊断：实时显示主端读到的位置（覆盖本行）
            diag = " | ".join(master_reads)
            print(f"{diag} \033[K", end="\r")

            time.sleep(POLL_INTERVAL)

        print("\n已停止，正在释放从端力矩...")
        return 0
    except Exception as e:
        print(f"\n运行异常: {type(e).__name__}: {e}")
        return 1
    finally:
        try:
            set_torque(slave_pkt, slave_ids, 0)   # 退出必松力矩
        except Exception:
            pass
        slave_ph.closePort()
        master_ph.closePort()


if __name__ == "__main__":
    sys.exit(main())
