#!/bin/bash
# 30 轮 ACT 自动抓取评估：bash run_eval_30.sh
# 每轮: go_home 自动复位 → 33 s 摆积木（回车跳过）→ 3 s 安全倒数 → 最长 30 s 抓取
# 抗抖: max_relative_target=10（演示数据全关节每 tick 最大变化 9.2°，10° 只削异常尖峰）
N=${1:-30}
cd "$HOME/arm-work" || exit 1
export PYTHONPATH="$HOME/arm-work"
PY="$HOME/arm-env/bin/python"

echo "== 相机索引自动校正 =="
"$PY" "$HOME/arm-project/scripts/fix_camera_yaml.py" || { echo "相机校正失败，中止"; exit 1; }

for i in $(seq 1 $N); do
  echo ""
  echo "════════ 第 $i / $N 轮 ════════"
  "$PY" "$HOME/arm-project/scripts/go_home.py" | tail -n 2
  read -t 33 -p ">>> 33 秒内摆放积木（回车=提前开跑）..." && echo "" || echo ">>> 时间到"
  echo ">>> 3 秒后开跑，手离开桌面！"
  sleep 3
  "$PY" lerobot/scripts/control_robot.py record \
    --robot-path lerobot/configs/robot/so100.yaml \
    --robot-overrides "~leader_arms" "max_relative_target=10" \
    --fps 30 --root data --repo-id "pick/eval_orin_c$i" \
    --warmup-time-s 3 --episode-time-s 30 --reset-time-s 1 --num-episodes 1 \
    --run-compute-stats 0 --push-to-hub 0 --force-override 1 \
    --policy-overrides "policy.n_action_steps=10" \
    -p outputs/train/act_so100_50eps/checkpoints/last/pretrained_model 2>&1 | tail -n 2
  echo ">>> 第 $i 轮结束"
done
echo ""
echo "════ 全部 $N 轮完成：data/pick/eval_orin_c1..c$N ════"
