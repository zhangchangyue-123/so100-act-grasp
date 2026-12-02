# Jetson AGX Orin 运维脚本

这些脚本是在 Jetson 上日常使用的一键脚本，复制到 `~`（家目录）后执行。
默认目录约定：

| 路径 | 内容 |
|---|---|
| `~/arm-env` | Python 虚拟环境（torch / lerobot 依赖 / openai / mcp） |
| `~/arm-work` | lerobot 修改版 fork（含数据集 `data/`、训练产物 `outputs/`） |
| `~/arm-project` | 本仓库的拷贝（脚本被 `mcp_start.sh` 等引用） |

完整环境构建与工作流见 [docs/06-jetson-workflow.md](../docs/06-jetson-workflow.md)。

## 脚本一览

| 脚本 | 作用 |
|---|---|
| `mcp_start.sh` | 后台启动 MCP 工具服务端（`127.0.0.1:8000`），已在跑则跳过 |
| `mcp_stop.sh` | 停止 MCP 服务端 |
| `mcp_chat.sh` | 一键对话控臂：服务端没起会自动拉起，再进入 `chat_client.py` |
| `run_eval_batch.sh [N]` | 批量抓取评估：自动校正相机索引 → `go_home` 复位 → 积木位置检测 → 录制一轮（每轮 20 s） |
| `run_eval_30.sh [N]` | 30 轮长评估：`go_home` 复位 → 33 s 摆积木（回车跳过）→ 3 s 安全倒数 → 最长 30 s 抓取；带 `max_relative_target=10` 抗抖 |

## 使用

```bash
cp jetson/*.sh ~/ && chmod +x ~/mcp_*.sh ~/run_eval_*.sh

bash ~/mcp_chat.sh            # 对话控臂
bash ~/run_eval_batch.sh 5    # 5 轮评估
```

## 注意事项

- **串口独占**：遥操作 / MCP 对话 / 评估录制三者不能同时运行，同一时刻只能有一个程序持有串口。
- **串口用 by-id 路径**：`/dev/serial/by-id/usb-1a86_USB_Single_Serial_5C63050342-if00`（leader）
  和 `...5C63050346-if00`（follower）；可用环境变量 `ARM_PORT` 覆盖 MCP 服务端的舵机串口。
- **相机索引会漂**：USB 重枚举后 `/dev/video*` 编号会变，评估脚本每次启动都会先跑
  `scripts/fix_camera_yaml.py` 按设备名重新映射；手动调试时也建议先跑它。
- 评估前建议用 `scripts/align_block.py --wait 45` 确认积木在演示位置（俯视画面 ±12 px 内）。
