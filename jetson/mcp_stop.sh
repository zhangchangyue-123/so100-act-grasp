#!/bin/bash
# 停止 MCP 服务端
pkill -f "arm-project/src/mcp_server.py" && echo "已停止" || echo "本来就没在运行"
