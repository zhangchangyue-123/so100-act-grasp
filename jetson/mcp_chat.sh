#!/bin/bash
# 一键对话控臂：服务端没起会自动拉起，然后进入 chat_client.py
# 前置条件：环境变量 DEEPSEEK_API_KEY 已设置（写入 ~/.bashrc 即可）
ss -tln | grep -q ':8000 ' || bash "$HOME/mcp_start.sh" || exit 1
cd "$HOME/arm-project/src" && exec "$HOME/arm-env/bin/python" chat_client.py
