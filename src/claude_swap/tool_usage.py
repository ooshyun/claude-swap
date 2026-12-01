"""Display-only usage from tools that are not Claude switch targets."""

from dataclasses import dataclass

from claude_swap.usage_store import UsageEntry


@dataclass(frozen=True)
class ToolSection:
    label: str | None
    entry: UsageEntry


@dataclass(frozen=True)
class ToolUsage:
    key: str
    name: str
    plan: str
    sections: tuple[ToolSection, ...]
    note: str | None
