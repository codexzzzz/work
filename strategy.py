from dataclasses import dataclass
from typing import Optional


@dataclass
class TradeDecision:
    action: str
    reason: str
    gift_ref: str
    market: str
    slug: str
    buy_price_ton: float
    floor_ton: float
    target_sell_ton: float


def evaluate_event(
    event_type: str,
    market: str,
    slug: str,
    gift_ref: str,
    price_ton: float,
    current_floor: Optional[float],
    profit_multiplier: float = 1.15,
    manual_override: bool = False,
) -> TradeDecision:
    if event_type not in ("listing", "price"):
        return TradeDecision("skip", f"Игнорируем событие {event_type}", gift_ref, market, slug, price_ton, current_floor or 0.0, 0.0)

    if price_ton <= 0:
        return TradeDecision("skip", "Некорректная цена <= 0", gift_ref, market, slug, price_ton, current_floor or 0.0, 0.0)

    if current_floor is None or current_floor <= 0:
        if not manual_override:
            return TradeDecision("skip", "Флор коллекции ещё не сформирован в кэше", gift_ref, market, slug, price_ton, 0.0, 0.0)
        target_sell = round(price_ton * profit_multiplier, 4)
        return TradeDecision("buy", "Ручной режим без флора", gift_ref, market, slug, price_ton, 0.0, target_sell)

    if price_ton <= current_floor:
        target_sell = round(current_floor * profit_multiplier, 4)
        return TradeDecision(
            action="buy",
            reason=f"Цена {price_ton} TON <= флор {current_floor} TON",
            gift_ref=gift_ref,
            market=market,
            slug=slug,
            buy_price_ton=price_ton,
            floor_ton=current_floor,
            target_sell_ton=target_sell,
        )

    if manual_override:
        target_sell = round(price_ton * profit_multiplier, 4)
        return TradeDecision(
            action="buy",
            reason="Ручная покупка выше флора",
            gift_ref=gift_ref,
            market=market,
            slug=slug,
            buy_price_ton=price_ton,
            floor_ton=current_floor,
            target_sell_ton=target_sell,
        )

    return TradeDecision(
        action="skip",
        reason=f"Цена {price_ton} TON выше флора {current_floor} TON",
        gift_ref=gift_ref,
        market=market,
        slug=slug,
        buy_price_ton=price_ton,
        floor_ton=current_floor,
        target_sell_ton=0.0,
    )
