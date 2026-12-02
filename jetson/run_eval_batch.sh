#!/bin/bash
# 批量抓取评估：bash run_eval_batch.sh 5
# 每轮：自动校正相机索引 → go_home 复位 → 积木位置检测 → 录制一轮（20 s）
N=${1:-5}
cd "$HOME/arm-work" || exit 1
export PYTHONPATH="$HOME/arm-work"
PY="$HOME/arm-env/bin/python"

echo "== 相机索引自动校正 =="
"$PY" "$HOME/arm-project/scripts/fix_camera_yaml.py" || { echo "相机校正失败，中止"; exit 1; }

for i in $(seq 1 $N); do
  echo ""
  echo "════════ 第 $i / $N 轮 ════════"
  echo "-- 自动复位机械臂 --"
  "$PY" "$HOME/arm-project/scripts/go_home.py" || echo "!! 复位未到位，请检查后再继续"
  echo "-- 积木位置检测（俯视，目标 ±12 px）--"
  "$PY" "$HOME/arm-project/scripts/align_block.py" --once 2>/dev/null | tail -n 1
  read -p ">>> 积木摆到位后按回车开始（臂将自动运动 20 秒）..."
  "$PY" lerobot/scripts/control_robot.py record \
    --robot-path lerobot/configs/robot/so100.yaml --robot-overrides "~leader_arms" \
    --fps 30 --root data --repo-id "pick/eval_orin_b$i" \
    --warmup-time-s 3 --episode-time-s 20 --reset-time-s 1 --num-episodes 1 \
    --run-compute-stats 0 --push-to-hub 0 --force-override 1 \
    --policy-overrides "policy.n_action_steps=10" \
    -p outputs/train/act_so100_50eps/checkpoints/last/pretrained_model 2>&1 | tail -n 3
  echo ">>> 第 $i 轮结束（下一轮开始时会自动复位，无需手掰）"
done
echo ""
echo "全部完成：数据集在 data/pick/eval_orin_b1..b$N"
