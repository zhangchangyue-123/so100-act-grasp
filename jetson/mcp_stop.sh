#!/bin/bash
# 停止 MCP 服务端
# 注意：mcp_start.sh 是 cd 到 src 后执行 "python mcp_server.py"，
# 进程命令行里没有 "arm-project/src/" 前缀，所以要按完整命令行精确匹配。
PIDS=$(pgrep -f "^$HOME/arm-env/bin/python mcp_server\.py$" || true)
if [ -z "$PIDS" ]; then
  echo "本来就没在运行"
else
  kill $PIDS 2>/dev/null || true
  sleep 1
  if pgrep -f "^$HOME/arm-env/bin/python mcp_server\.py$" >/dev/null; then
    kill -9 $PIDS 2>/dev/null || true
    sleep 1
  fi
  echo "已停止 MCP 服务端"
fi
if ss -tln 2>/dev/null | grep -q ':8000 '; then
  echo "警告：8000 端口仍被占用"
else
  echo "8000 端口已释放"
fi
