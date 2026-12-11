import logging
from typing import Tuple
from db import db
from strategy import TradeDecision
from wallet import wallet_manager

logger = logging.getLogger(__name__)


class RiskManager:
    async def check_buy(self, decision: TradeDecision, bypass_limits: bool = False) -> Tuple[bool, str]:
        limits = await db.get_limits()

        if not bypass_limits:
            if limits.get("global_enabled") != "true":
                return False, "Глобальный stop-switch выключен"
            if limits.get("buy_enabled") != "true":
                return False, "Покупки остановлены (buy_enabled=false)"

            market_flag = f"market_{decision.market}_enabled"
            if limits.get(market_flag) != "true":
                return False, f"Площадка {decision.market} отключена в настройках"

            use_wl = limits.get("use_whitelist_only") == "true"
            allowed = await db.is_collection_allowed(decision.slug, use_wl)
            if not allowed:
                return False, f"Коллекция {decision.slug} заблокирована (blacklist/whitelist)"

            max_trade = float(limits.get("max_trade_ton", 10.0))
            if decision.buy_price_ton > max_trade:
                return False, f"Цена {decision.buy_price_ton} > макс. сделки {max_trade} TON"

            daily_limit = float(limits.get("daily_limit_ton", 50.0))
            spent_today = await db.get_daily_spent_ton()
            if spent_today + decision.buy_price_ton > daily_limit:
                return False, f"Превышен дневной лимит ({spent_today:.2f} + {decision.buy_price_ton} > {daily_limit} TON)"

        if decision.market == "getgems":
            bal = await wallet_manager.get_balance_ton()
            ceiling = float(limits.get("cold_reserve_ceiling_ton", 0.0))
            effective_cap = min(bal, ceiling) if ceiling > 0 else bal
            if decision.buy_price_ton + 0.1 > effective_cap:
                return False, f"Недостаточно средств на кошельке ({effective_cap:.2f} TON доступно)"

        return True, "OK"

    async def check_sell(self, market: str) -> Tuple[bool, str]:
        limits = await db.get_limits()
        if limits.get("global_enabled") != "true":
            return False, "Глобальный stop-switch выключен"
        if limits.get("sell_enabled") != "true":
            return False, "Продажи остановлены (sell_enabled=false)"
        return True, "OK"


risk_manager = RiskManager()
