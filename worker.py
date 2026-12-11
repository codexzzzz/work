import asyncio
import logging
import signal
from typing import Any, Dict
from db import db
from exec_registry import ADAPTERS
from floor_engine import floor_engine
from risk_manager import risk_manager
from seetg_client import SeeTGClient
from strategy import evaluate_event
from tma_auth import tma_auth
from wallet import wallet_manager

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("worker")

active_transactions = 0


def normalize_market(raw_market: str) -> str:
    m = (raw_market or "").lower().strip()
    if "getgems" in m:
        return "getgems"
    if "portal" in m:
        return "portals"
    if "mrkt" in m:
        return "mrkt"
    return "native"


async def handle_seetg_event(event: Dict[str, Any]):
    global active_transactions
    event_type = (event.get("type") or event.get("event") or "").lower()
    payload = event.get("data") or event

    market = normalize_market(payload.get("market", ""))
    slug = str(payload.get("slug") or payload.get("collection") or "").lower()
    gift_ref = str(payload.get("gift_ref") or payload.get("ref") or payload.get("id") or "")
    price_raw = payload.get("price_ton") or payload.get("price") or 0

    try:
        price_ton = float(price_raw)
    except (ValueError, TypeError):
        price_ton = 0.0

    if not slug or not gift_ref:
        return

    current_floor = floor_engine.get_floor(market, slug)

    if event_type in ("delisting", "sale"):
        floor_engine.on_delisting(market, gift_ref)
        return

    if event_type in ("listing", "price"):
        limits = await db.get_limits()
        multiplier = float(limits.get("profit_multiplier", 1.15))

        decision = evaluate_event(
            event_type=event_type,
            market=market,
            slug=slug,
            gift_ref=gift_ref,
            price_ton=price_ton,
            current_floor=current_floor,
            profit_multiplier=multiplier,
        )

        floor_engine.on_listing(market, slug, gift_ref, price_ton)

        if decision.action != "buy":
            return

        allowed, reason = await risk_manager.check_buy(decision)
        if not allowed:
            logger.debug(f"Skip {gift_ref} ({market}): {reason}")
            return

        trade_id = await db.try_lock_buy_trade(
            gift_ref=gift_ref,
            market=market,
            price_ton=decision.buy_price_ton,
            target_sell_ton=decision.target_sell_ton,
        )
        if not trade_id:
            logger.info(f"Гонка предотвращена: {gift_ref} уже обрабатывается другой задачей.")
            return

        adapter = ADAPTERS.get(market)
        if not adapter:
            await db.update_trade(trade_id, "failed", error_msg=f"Нет адаптера для {market}")
            return

        logger.info(
            f"ПОКУПКА #{trade_id}: {gift_ref} на {market} за {decision.buy_price_ton} TON "
            f"(флор: {decision.floor_ton}, цель продажи: {decision.target_sell_ton})"
        )
        active_transactions += 1
        try:
            await db.update_trade(trade_id, "sent")
            res = await adapter.buy(gift_ref, max_price_ton=decision.buy_price_ton, meta=payload)

            if not res.success:
                await db.update_trade(trade_id, "failed", error_msg=res.error)
                await db.audit("worker", "buy_failed", {"trade_id": trade_id, "gift_ref": gift_ref, "error": res.error})
                logger.warning(f"Ошибка покупки #{trade_id}: {res.error}")
                return

            await db.update_trade(trade_id, "confirmed", tx_hash=res.tx_hash)
            floor_engine.on_delisting(market, gift_ref)
            await db.audit("worker", "buy_confirmed", {"trade_id": trade_id, "gift_ref": gift_ref, "tx": res.tx_hash})
            logger.info(f"Покупка #{trade_id} подтверждена! TX: {res.tx_hash}")

            sell_ok, sell_reason = await risk_manager.check_sell(market)
            if sell_ok:
                sell_id = await db.create_sell_trade(gift_ref, market, decision.target_sell_ton)
                sell_res = await adapter.list_for_sale(gift_ref, decision.target_sell_ton, meta=payload)
                if sell_res.success:
                    await db.update_trade(sell_id, "confirmed", tx_hash=sell_res.tx_hash)
                    logger.info(f"Выставлен на продажу #{sell_id}: {gift_ref} за {decision.target_sell_ton} TON")
                else:
                    await db.update_trade(sell_id, "failed", error_msg=sell_res.error)
                    logger.error(f"Ошибка выставления #{sell_id}: {sell_res.error}")
            else:
                logger.warning(f"Авто-продажа пропущена ({sell_reason}) для {gift_ref}")

        except Exception as e:
            await db.update_trade(trade_id, "failed", error_msg=str(e))
            await db.audit("worker", "unhandled_error", {"trade_id": trade_id, "error": str(e)})
            logger.exception(f"Необработанная ошибка в сделке #{trade_id}: {e}")
        finally:
            active_transactions -= 1


async def main():
    await db.connect()
    await wallet_manager.load_from_db()
    await tma_auth.init_client()

    client = SeeTGClient(on_event=handle_seetg_event)

    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()

    def _signal_handler():
        logger.info("Получен сигнал остановки. Ожидаем завершения активных транзакций...")
        client.stop()
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _signal_handler)
        except NotImplementedError:
            pass

    ws_task = asyncio.create_task(client.run_ws())
    await stop_event.wait()

    for _ in range(30):
        if active_transactions <= 0:
            break
        await asyncio.sleep(1)

    ws_task.cancel()
    await db.close()
    logger.info("Worker корректно остановлен.")


if __name__ == "__main__":
    asyncio.run(main())
