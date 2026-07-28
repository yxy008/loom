"""MCP 配置加载。

对应任务：从 JSON 文件加载 MCP 服务器配置。

配置文件格式（默认路径 .loom/mcp.json）：
{
  "servers": [
    {
      "name": "github",
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-github"],
      "env": {"GITHUB_TOKEN": "ghp_xxx"},
      "cwd": "/path/to/project",
      "enabled": true
    }
  ]
}

设计依据：
- 文件不存在或格式非法时返回空列表，不抛异常（不阻断启动）
- 字段宽容解析：缺失字段用默认值，类型不匹配时跳过该项
- 仅依赖标准库 json / os，零额外依赖
"""

from __future__ import annotations

import json
import os
from typing import Any

from src.mcp.types import MCPServerConfig


# 默认配置文件路径
DEFAULT_CONFIG_PATH = os.path.join(".loom", "mcp.json")


def load_mcp_config(
    config_path: str = DEFAULT_CONFIG_PATH,
) -> list[MCPServerConfig]:
    """从 JSON 文件加载 MCP 服务器配置。

    文件不存在时返回空列表。格式非法或单项解析失败时跳过该项，
    不抛异常（保证不阻断 CLI 启动）。

    Args:
        config_path: 配置文件路径，默认为 .loom/mcp.json。

    Returns:
        MCPServerConfig 列表（可能为空）。
    """
    if not os.path.isfile(config_path):
        return []

    try:
        with open(config_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        # 文件读取或解析失败，返回空列表（不阻断启动）
        return []

    if not isinstance(data, dict):
        return []

    servers_data = data.get("servers", [])
    if not isinstance(servers_data, list):
        return []

    configs: list[MCPServerConfig] = []
    for item in servers_data:
        config = _parse_server_item(item)
        if config is not None:
            configs.append(config)
    return configs


def _parse_server_item(item: Any) -> MCPServerConfig | None:
    """解析单个服务器配置项。

    Args:
        item: 配置项（应为 dict）。

    Returns:
        MCPServerConfig 实例，解析失败（非 dict 或缺 name）时返回 None。
    """
    if not isinstance(item, dict):
        return None
    name = str(item.get("name", "")).strip()
    if not name:
        return None

    # 解析 args（应为 list[str]）
    raw_args = item.get("args", [])
    if isinstance(raw_args, list):
        args = [str(arg) for arg in raw_args]
    else:
        args = []

    # 解析 env（应为 dict[str, str]）
    raw_env = item.get("env", {})
    if isinstance(raw_env, dict):
        env = {str(k): str(v) for k, v in raw_env.items()}
    else:
        env = {}

    # 解析 cwd（可选）
    raw_cwd = item.get("cwd")
    cwd = str(raw_cwd) if isinstance(raw_cwd, str) and raw_cwd else None

    return MCPServerConfig(
        name=name,
        command=str(item.get("command", "")),
        args=args,
        env=env,
        cwd=cwd,
        transport=str(item.get("transport", "stdio")),
        enabled=bool(item.get("enabled", True)),
    )
