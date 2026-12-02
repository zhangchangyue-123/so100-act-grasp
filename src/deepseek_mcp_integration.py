# 结合DeepSeek API和MCP客户端的集成代码
# 需要安装依赖: pip install openai mcp -i https://pypi.tuna.tsinghua.edu.cn/simple

import asyncio
import json
import os

from openai import OpenAI
from mcp import ClientSession
from mcp.client.sse import sse_client


class DeepSeekMCPIntegration:
    def __init__(self, api_key: str, mcp_server_url: str = "http://localhost:8000/sse"):
        """初始化 LLM 与 MCP 客户端。

        LLM 后端可用环境变量切换：
          LLM_BASE_URL  默认 https://api.deepseek.com；本地 ollama 用 http://127.0.0.1:11434/v1
          LLM_MODEL     默认 deepseek-chat；本地可用 deepseek-r1:14b 等
        """
        self.base_url = os.environ.get("LLM_BASE_URL", "https://api.deepseek.com")
        self.model = os.environ.get("LLM_MODEL", "deepseek-chat")
        self.deepseek_client = OpenAI(
            api_key=api_key,
            base_url=self.base_url,
        )
        self.mcp_server_url = mcp_server_url
        self.available_tools = []
    
    async def get_mcp_tools(self):
        """获取MCP服务器可用的工具"""
        async with sse_client(url=self.mcp_server_url) as streams:
            async with ClientSession(*streams) as session:
                await session.initialize()
                tools = await session.list_tools()
                self.available_tools = tools.tools
                return self.available_tools
    
    async def call_mcp_tool(self, tool_name: str, arguments: dict):
        """调用MCP服务器的工具"""
        async with sse_client(url=self.mcp_server_url) as streams:
            async with ClientSession(*streams) as session:
                await session.initialize()
                result = await session.call_tool(tool_name, arguments=arguments)
                return result.content[0].text if result.content else None
    
    def format_tools_for_deepseek(self):
        """将MCP工具格式化为DeepSeek可理解的格式"""
        formatted_tools = []
        for tool in self.available_tools:
            formatted_tool = {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description or f"调用{tool.name}工具",
                    "parameters": {
                        "type": "object",
                        "properties": {},
                        "required": []
                    }
                }
            }
            
            # 如果工具有输入模式，添加参数信息
            if hasattr(tool, 'inputSchema') and tool.inputSchema:
                formatted_tool["function"]["parameters"] = tool.inputSchema
            
            formatted_tools.append(formatted_tool)
        
        return formatted_tools
    
    async def chat_with_tools(self, user_message: str, system_message: str = "你是一个有用的助手，可以使用工具来帮助用户。"):
        """与DeepSeek聊天并支持工具调用"""
        # 获取可用工具
        await self.get_mcp_tools()
        tools = self.format_tools_for_deepseek()
        
        messages = [
            {"role": "system", "content": system_message},
            {"role": "user", "content": user_message}
        ]
        
        # 调用DeepSeek API
        response = self.deepseek_client.chat.completions.create(
            model=self.model,
            messages=messages,
            tools=tools if tools else None,
            tool_choice="auto" if tools else None,
            stream=False
        )
        
        assistant_message = response.choices[0].message
        
        # 如果DeepSeek想要调用工具
        if assistant_message.tool_calls:
            messages.append({
                "role": "assistant",
                "content": assistant_message.content,
                "tool_calls": [{
                    "id": tool_call.id,
                    "type": "function",
                    "function": {
                        "name": tool_call.function.name,
                        "arguments": tool_call.function.arguments
                    }
                } for tool_call in assistant_message.tool_calls]
            })
            
            # 执行工具调用
            for tool_call in assistant_message.tool_calls:
                tool_name = tool_call.function.name
                try:
                    arguments = json.loads(tool_call.function.arguments)
                    tool_result = await self.call_mcp_tool(tool_name, arguments)
                    
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tool_call.id,
                        "content": str(tool_result)
                    })
                except Exception as e:
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tool_call.id,
                        "content": f"工具调用失败: {str(e)}"
                    })
            
            # 再次调用DeepSeek获取最终回复
            final_response = self.deepseek_client.chat.completions.create(
                model=self.model,
                messages=messages,
                stream=False
            )
            
            return final_response.choices[0].message.content
        else:
            return assistant_message.content


async def main():
    """主函数示例"""
    base_url = os.environ.get("LLM_BASE_URL", "https://api.deepseek.com")
    api_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not api_key:
        if "127.0.0.1" in base_url or "localhost" in base_url:
            api_key = "ollama"   # 本地服务不需要真实 key，占位即可
        else:
            raise SystemExit("请先设置环境变量 DEEPSEEK_API_KEY，或用 LLM_BASE_URL 指向本地 ollama")
    if not api_key.isascii() or " " in api_key:
        raise SystemExit(
            f"DEEPSEEK_API_KEY 含非 ASCII 字符（{api_key[:16]!r}）——"
            "常见于把示例占位符原样写入 ~/.bashrc，请替换为 platform.deepseek.com 的真实密钥"
        )

    # 初始化集成客户端
    integration = DeepSeekMCPIntegration(api_key=api_key)
    
    print("=== DeepSeek + MCP 集成示例 ===")
    
    # 获取可用工具
    print("\n1. 获取MCP服务器可用工具:")
    try:
        tools = await integration.get_mcp_tools()
        for tool in tools:
            print(f"  - {tool.name}: {tool.description}")
    except Exception as e:
        print(f"连接MCP服务器失败: {e}")
        print("请确保MCP服务器正在运行 (python mcp_server.py)")
        return
    
    # 测试对话
    print("\n2. 测试DeepSeek调用MCP工具:")
    test_messages = [
        "请帮我计算 15 + 27 的结果",
        "能帮我算一下 100 加 200 等于多少吗？",
        "你好，请介绍一下你自己"
    ]
    
    for message in test_messages:
        print(f"\n用户: {message}")
        try:
            response = await integration.chat_with_tools(message)
            print(f"助手: {response}")
        except Exception as e:
            print(f"处理消息时出错: {e}")


if __name__ == "__main__":
    asyncio.run(main())