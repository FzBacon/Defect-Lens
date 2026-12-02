"""Compatibility wrapper for callers that still import ``LLMService``."""

from typing import Any

from .arkts_pipeline import analyze_issue


class LLMService:
    def __init__(self, api_key: str | None = None, base_url: str | None = None):
        self.api_key = api_key
        self.base_url = base_url

    async def analyze(self, issue: str, project_path: str) -> dict[str, Any]:
        """Use the same local pipeline as the packaged HTTP service."""
        config = {"openai": {"api_key": self.api_key, "base_url": self.base_url}}
        return analyze_issue(project_path, issue, config)
