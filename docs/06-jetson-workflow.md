# Jetson AGX Orin 端侧部署与工作流

本文档记录把整套系统（MCP 语言控制 + ACT 抓取 + 主从遥操作）迁移到 **Jetson AGX Orin** 的
环境构建、日常运行流程、实测数字与排障索引。所有数字均为真机实测。

---

## 1. 平台与目录约定

| 项目 | 配置 |
|---|---|
| 硬件 | Jetson AGX Orin 64GB Developer Kit（12 核 A78AE，61 GB 统一内存） |
| 系统 | JetPack 6.2.1（L4T R36.4.7），Ubuntu 22.04.5，Python 3.10.12，CUDA 12.6 |
| 存储 | eMMC 57 GB 作系统盘；NVMe 仅作数据盘（本项目不依赖 NVMe） |

| 路径 | 内容 |
|---|---|
| `~/arm-env` | Python 虚拟环境：torch 2.5.0a0+nv24.08、torchvision 0.20.0（打过 ABI 补丁）、numpy 1.26.4、opencv、pyserial、hydra-core、datasets、feetech-servo-sdk、openai、mcp(<2) 等 |
| `~/arm-work` | lerobot 修改版 fork（数据 `data/`、训练产物 `outputs/`、校准 `.cache/calibration/`） |
| `~/arm-project` | 本仓库拷贝（`scripts/`、`teleop/`、`jetson/` 脚本都从这里调用） |

> **为什么不用系统自带 torch**：JetPack 6.2 自带 torch 2.3.0a0+nv24.4 依赖 cuDNN 8，
> 而 JetPack 6.2 只带 cuDNN 9，导入即报 `libcudnn.so.8: cannot open shared object file`。
> 处理方式：独立 venv + NVIDIA 官方 aarch64 wheel（`jp/v61`，torch 2.5.0a0+nv24.08）。
> torchvision 官方 aarch64 manylinux 轮子与 NVIDIA torch 存在 ABI 不兼容
> （`undefined symbol: _ZNK5torch8autograd4Node4nameEv`），修复方式见 [patches.md](patches.md) 附录说明。

## 2. 环境构建要点（一次性）

```bash
# 1) 虚拟环境
python3 -m venv ~/arm-env
~/arm-env/bin/pip install --upgrade pip

# 2) torch：NVIDIA 官方 Jetson 轮子（JetPack 6.2 / py3.10 / aarch64）
pip install "numpy<2"          # 必须先钉，torch 2.5 NV 版与 numpy 2.x 不兼容
pip install torch-2.5.0a0+872d972e41.nv24.08-cp310-cp310-linux_aarch64.whl
pip install torchvision==0.20.0

# 3) 其余依赖（清华镜像加速）
pip install -i https://pypi.tuna.tsinghua.edu.cn/simple opencv-python pyserial hydra-core \
  omegaconf datasets pyarrow av safetensors feetech-servo-sdk h5py gymnasium imageio \
  pynput termcolor einops openai "mcp<2"
```

注意：
- **`mcp` 必须钉 `<2`**：2.x 把 `FastMCP` 改名并调整了客户端 API，本仓库 `src/` 是 v1 API。
- 串口权限：`sudo usermod -aG dialout $USER`（重新登录生效）。
- 串口一律用 **by-id 路径**：
  - leader：`/dev/serial/by-id/usb-1a86_USB_Single_Serial_5C63050342-if00`
  - follower：`/dev/serial/by-id/usb-1a86_USB_Single_Serial_5C63050346-if00`
- 相机索引会随 USB 重枚举漂移，**不要硬编码**，运行 `scripts/fix_camera_yaml.py` 按设备名自动校正：
  - `USB Camera` = 侧视（laptop）
  - `USB 2.0 Camera` = 俯视（phone，装在臂上）

## 3. 实测数字（Orin）

| 项目 | 数值 |
|---|---|
| ACT 单次推理 | **p50 2.5 ms / p95 3.2 ms**，显存 **285 MiB**（fp32，与 4060 上 2.3 ms 同量级） |
| 端到端控制环 | **27 Hz**（双相机 640×480@30fps 并发采集 + 串口同步读写 + 策略推理 + PNG 落盘） |
| 锁频前 | 24.7–25.9 Hz（`jetson_clocks` 后稳定 27.1 Hz；建议评估前执行 `sudo nvpmodel -m 0 && sudo jetson_clocks`） |
| 双相机并发 | 30 + 30 fps（同型号 UVC，640×480 YUYV，同一 USB 总线） |
| 串口 6 轴同步读 | 1.0 ms |

## 4. 日常运行流程

```bash
# 相机索引自校正（USB 插拔后必须）
~/arm-env/bin/python ~/arm-project/scripts/fix_camera_yaml.py

# 机械臂自动复位到演示标准起始位（两阶段限速插值，45°/s）
~/arm-env/bin/python ~/arm-project/scripts/go_home.py

# 积木摆放实时对齐（俯视，dx/dy 归零即 OK；--wait N 对齐后自动退出）
~/arm-env/bin/python ~/arm-project/scripts/align_block.py --wait 45

# 单轮评估（不依赖 leader 臂 + 抗抖限幅）
cd ~/arm-work
PYTHONPATH=~/arm-work ~/arm-env/bin/python lerobot/scripts/control_robot.py record \
  --robot-path lerobot/configs/robot/so100.yaml \
  --robot-overrides "~leader_arms" "max_relative_target=10" \
  --fps 30 --root data --repo-id pick/eval_orin_01 \
  --warmup-time-s 3 --episode-time-s 20 --reset-time-s 1 --num-episodes 1 \
  --run-compute-stats 0 --push-to-hub 0 --force-override 1 \
  --policy-overrides "policy.n_action_steps=10" \
  -p outputs/train/act_so100_50eps/checkpoints/last/pretrained_model
```

批量评估直接用 [jetson/](../jetson/) 里的一键脚本（自动复位 + 积木检测 + 逐轮录制）。

## 5. 排障索引

| 现象 | 根因 | 处理 |
|---|---|---|
| 双开相机，第二台 `Can't capture color image`，内核日志 `usb x-x: Not enough bandwidth for altsetting` | USB2 等时带宽耗尽；带宽预留按**相机固件端点描述符**计算，强设 MJPG 也无法规避（已实测） | 两台要出流的相机不要共用同一个 hub 上行；优先使用与训练时同型号的原配相机；详细记录见 [patches.md](patches.md) 附录 |
| 画面正确但跑起来动作“错乱”、评估全失败 | USB 重枚举后 `/dev/video*` 编号漂移，侧视/俯视画面互换喂给策略 | `scripts/fix_camera_yaml.py`（脚本按设备名映射，与索引无关） |
| 探测截图全白 | 部分相机自动曝光需 ~1 s 收敛，首帧过曝 | 采集/探测工具已统一加 30 帧预热 |
| 串口能枚举但舵机零应答 | 12V 供电未到位 / 适配器损坏 | `scripts/probe_servo_bus.py` 分别探两根总线；**交换法**（互换两台适配器）2 分钟定位：好总线+坏适配器=哑、好适配器+坏臂=哑 |
| 评估不需要 leader 臂 | 策略评估只读 follower + 相机 | `--robot-overrides "~leader_arms"` |
| SSH 下无键盘快捷键（`→` 提前结束/`ESC` 重录不可用） | pynput 无显示环境 | 无头模式自动降级；让 episode 跑满 `--episode-time-s` 自然结束 |

## 6. 当前状态与局限（如实记录）

- **同一 40k checkpoint 在 Orin 上尚未验证抓取成功率**：夜间光照下连续 27 轮均未完成抓取
  （动作被执行器忠实执行 —— action 最低点与 state 最低点仅差 0.3°，但策略下探深度只有演示的
  约 60% 就提前合爪）。对照实验指向**光照域差距**（Windows 白天 47–67% vs Orin 夜间 0/27；
  画面白平衡差 2–3%、侧视亮度高 10–15%）。
- 改进路线（按优先级）：① 固定光照（同一盏台灯，位置/角度固定，白天黑夜一致）；
  ② 训练侧加色彩/亮度增强；③ 在 Orin 现场补录 15–20 条演示做微调（需 leader 臂适配器）。
- 控制环 27 Hz 与训练时 30 Hz 存在约 10% 的时间尺度差异，属平台开销（PNG 落盘 + Python 层），
  对成功率影响待验证。
