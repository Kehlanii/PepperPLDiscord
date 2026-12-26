import datetime
from dataclasses import dataclass


@dataclass(frozen=True)
class Deal:
    """Price 0 is free and None is not given; temperature None is unknown."""

    thread_id: int
    title: str
    link: str
    posted_at: datetime.datetime
    price: float | None = None
    previous_price: float | None = None
    merchant: str | None = None
    description: str = ""
    picture: str | None = None
    category: str | None = None
    temperature: float | None = None
    expired: bool | None = None
    voucher_code: str | None = None
