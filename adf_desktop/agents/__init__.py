from __future__ import annotations

from typing import Callable

from .runner import AgentRunner, BaseAgent


def make_agent(defn: dict, project: str, model: str | None, context: Callable[[dict], str]) -> BaseAgent:
    kind = defn.get("kind")
    if kind == "claude_sdk":
        from .claude_sdk import ClaudeSdkAgent
        return ClaudeSdkAgent(project, model, context)
    if kind == "acp":
        from .acp import AcpAgent
        return AcpAgent(project, list(defn["cmd"]), model, context, defn.get("label", "AI"), defn.get("login", ""))
    if kind == "mock":
        from .mock import MockAgent
        return MockAgent(project)
    raise ValueError(f"未知的 AI 類型：{kind}")


__all__ = ["AgentRunner", "BaseAgent", "make_agent"]
