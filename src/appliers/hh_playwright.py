"""Compatibility boundary. A browser cookie file never authorizes submission."""

from src.models import ApplyResult


class HHPlaywrightApplier:
    def __init__(self, settings):
        self.settings = settings

    def is_available(self) -> bool:
        return False

    async def apply_to_vacancy(self, **kwargs) -> ApplyResult:
        return ApplyResult(
            False, "Review and apply on HH manually.", requires_manual=True
        )
