#!/bin/bash
# 启动 MCP 服务端（后台，日志 /tmp/mcp_server.log）；已在运行则直接退出
if ss -tln | grep -q ':8000 '; then
  echo "MCP 服务端已在运行 (127.0.0.1:8000)"
  exit 0
fi
cd "$HOME/arm-project/src" && nohup "$HOME/arm-env/bin/python" mcp_server.py > /tmp/mcp_server.log 2>&1 &
sleep 4
if ss -tln | grep -q ':8000 '; then
  echo "已启动，日志: /tmp/mcp_server.log"
else
  echo "启动失败，最近日志:"
  tail -n 15 /tmp/mcp_server.log
  exit 1
fi
