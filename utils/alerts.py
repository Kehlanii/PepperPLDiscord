from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .db import Database
from .deal import Deal
from .embeds import cut
from .phrases import MAX_PHRASE, matches, phrase_problem, rejection

MAX_ALERTS_PER_USER = 10

# (English, Polish)
PHRASE_PROBLEMS = {
    "too_long": (
        f"❌ Phrase too long: max {MAX_PHRASE} characters.",
        f"❌ Fraza jest za długa: najwyżej {MAX_PHRASE} znaków.",
    ),
    "no_words": (
        "❌ The phrase needs at least one letter or digit.",
        "❌ Fraza musi zawierać literę lub cyfrę.",
    ),
}


@dataclass(frozen=True)
class Judged:
    phrases: tuple[str, ...]
    refused: tuple[tuple[str, str], ...]  # (phrase, reason)


def judge(alerts: Sequence[Mapping[str, Any]], deal: Deal) -> Judged:
    phrases: list[str] = []
    refused: list[tuple[str, str]] = []
    for alert in alerts:
        query = str(alert["query"])
        if not matches(query, deal.title):
            continue
        reason = rejection(alert["max_price"], deal.price, deal.title)
        if reason is None:
            phrases.append(query)
        else:
            refused.append((query, reason))
    return Judged(tuple(phrases), tuple(refused))


def deals_title(count: int) -> str:
    if count == 1:
        noun = "nowa okazja"
    elif count % 10 in (2, 3, 4) and count % 100 not in (12, 13, 14):
        noun = "nowe okazje"
    else:
        noun = "nowych okazji"
    return f"🚨 {count} {noun}"


class AlertsManager:
    """Owns the alert commands: add, remove, list."""

    def __init__(self, db: Database):
        self.db = db

    async def add_alert(
        self, user_id: int, query: str, max_price: float | None = None, *, polish: bool = False,
    ) -> tuple[bool, str]:
        """Add alert with limit enforcement. Returns (success, user-facing message)."""
        problem = phrase_problem(query)
        if problem is not None:
            return False, PHRASE_PROBLEMS[problem][polish]

        current = await self.db.get_user_alerts(user_id)
        if len(current) >= MAX_ALERTS_PER_USER:
            return False, f"❌ Max {MAX_ALERTS_PER_USER} alerts. Remove some first."

        added = await self.db.add_alert(user_id, query, max_price)
        if not added:
            return False, "⚠️ Error adding alert."

        msg = f"✅ Watching: **{query}**"
        if max_price is not None:
            msg += f" (< {max_price} zł)"
        msg += "\n🔔 Checking every 15 minutes"
        return True, msg

    async def remove_alert(
        self, user_id: int, query: str, *, list_command: str = "p alerts",
    ) -> tuple[bool, str]:
        """Remove alert. Returns (success, user-facing message)."""
        removed = await self.db.remove_alert(user_id, query)
        if removed:
            return True, f"🗑️ Stopped watching: **{query}**"
        return False, (
            f"⚠️ Alert **{cut(query, MAX_PHRASE)}** not found.\n"
            f"Use `{list_command}` to see your list."
        )

    async def get_alerts(self, user_id: int) -> list[dict[str, Any]]:
        return await self.db.get_user_alerts(user_id)
