"""
main.py — Polymarket Trading Bot ana döngüsü.

Akış:
  1. Balance ve open positions al.
  2. Polymarket'ten market listesini çek.
  3. İlgili marketler için orderbook al.
  4. Sosyal medya sentiment analizi (şimdilik dummy veri).
  5. select_candidate_markets ile filtrele.
  6. claude_analyze_and_propose ile JSON karar seti al.
  7. Her karar için risk kontrolleri → place_order (sadece log).
  8. Sonuçları log_trade_result ile kaydet.
  9. SCAN_INTERVAL_SECONDS kadar bekle ve tekrarla.
"""

import json
import logging
import sys
import time

import config
from claude_interface import claude_analyze_sentiment
from polymarket_client import PolymarketClient
from risk_manager import RiskManager
from social_sentiment import (
    analyze_reddit_sentiment,
    analyze_twitter_sentiment,
    combine_sentiment,
)
from strategy import propose_trades, select_candidate_markets

# ── Loglama Kurulumu ────────────────────────────────────────────────────


def setup_logging():
    """Loglama konfigürasyonu — konsol + dosya."""
    root_logger = logging.getLogger()
    root_logger.setLevel(getattr(logging, config.LOG_LEVEL, logging.INFO))

    formatter = logging.Formatter(config.LOG_FORMAT)

    # Konsol handler
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(formatter)
    root_logger.addHandler(console)

    # Dosya handler
    file_handler = logging.FileHandler(config.LOG_FILE, encoding="utf-8")
    file_handler.setFormatter(formatter)
    root_logger.addHandler(file_handler)


logger = logging.getLogger(__name__)

# ── Dummy Sosyal Medya Verisi ───────────────────────────────────────────


def _generate_dummy_tweets() -> list[dict]:
    """
    Dummy tweet verisi — gerçek X API entegrasyonu sen ekleyeceksin.

    Beklenen format:
        {"text": str, "timestamp": str, "likes": int,
         "retweets": int, "account_age_days": int}
    """
    return [
        {
            "text": "Bitcoin prediction markets looking interesting on Polymarket. "
            "Strong institutional buying signals based on ETF flow data.",
            "timestamp": "2025-01-15T10:00:00Z",
            "likes": 245,
            "retweets": 67,
            "account_age_days": 1200,
        },
        {
            "text": "Macro indicators suggest Fed will hold rates. "
            "Treasury yields stabilizing, good for risk assets.",
            "timestamp": "2025-01-15T11:30:00Z",
            "likes": 189,
            "retweets": 42,
            "account_age_days": 800,
        },
        {
            "text": "TO THE MOON 🚀🚀🚀 BUY BUY BUY!!!",
            "timestamp": "2025-01-15T12:00:00Z",
            "likes": 5,
            "retweets": 1,
            "account_age_days": 3,
        },
    ]


def _generate_dummy_reddit_posts() -> list[dict]:
    """
    Dummy Reddit verisi — gerçek Reddit API entegrasyonu sen ekleyeceksin.

    Beklenen format:
        {"title": str, "body": str, "upvotes": int,
         "comment_count": int, "account_age_days": int, "subreddit": str}
    """
    return [
        {
            "title": "Analysis: Polymarket crypto markets vs on-chain data",
            "body": "I've been tracking the correlation between Polymarket prediction "
            "prices and actual on-chain metrics. The data suggests that markets "
            "with >$10k liquidity tend to be more accurate predictors. Key finding: "
            "whale wallet movements correlate with price shifts 48h before resolution.",
            "upvotes": 342,
            "comment_count": 87,
            "account_age_days": 1500,
            "subreddit": "polymarket",
        },
        {
            "title": "Election market update — latest polling data",
            "body": "New polling aggregates show a tightening race. "
            "Polymarket prices haven't fully adjusted yet, which may "
            "present an opportunity for informed traders.",
            "upvotes": 156,
            "comment_count": 45,
            "account_age_days": 900,
            "subreddit": "predictit",
        },
    ]


# ── Ana Döngü ──────────────────────────────────────────────────────────


def main():
    """Polymarket Trading Bot ana döngüsü."""
    setup_logging()
    logger.info("=" * 60)
    logger.info("Polymarket Trading Bot başlatılıyor...")
    logger.info("=" * 60)
    logger.info(
        "Konfigürasyon: risk/trade=%.0f%%, maks exposure=%.0f%%, "
        "günlük drawdown=%.0f%%, tarama aralığı=%ds",
        config.MAX_RISK_PER_TRADE * 100,
        config.MAX_TOTAL_EXPOSURE * 100,
        config.DAILY_MAX_DRAWDOWN * 100,
        config.SCAN_INTERVAL_SECONDS,
    )

    client = PolymarketClient()
    risk_mgr = RiskManager()

    try:
        _run_loop(client, risk_mgr)
    except KeyboardInterrupt:
        logger.info("Bot kullanıcı tarafından durduruldu (Ctrl+C).")
    finally:
        client.close()
        # Günlük özet yaz
        summary = risk_mgr.get_daily_summary()
        logger.info("GÜNLÜK ÖZET: %s", json.dumps(summary, ensure_ascii=False))


def _run_loop(client: PolymarketClient, risk_mgr: RiskManager):
    """Sonsuz trading döngüsü."""
    cycle = 0

    while True:
        cycle += 1
        logger.info("─" * 40)
        logger.info("Döngü #%d başlıyor...", cycle)

        # ── 1) Bot durdurulmalı mı? ────────────────────────────────
        if risk_mgr.should_pause_trading():
            logger.warning(
                "Bot PAUSE durumunda. Günlük özet: %s",
                json.dumps(risk_mgr.get_daily_summary(), ensure_ascii=False),
            )
            logger.info(
                "Bir sonraki taramaya %d saniye sonra bakılacak.",
                config.SCAN_INTERVAL_SECONDS,
            )
            time.sleep(config.SCAN_INTERVAL_SECONDS)
            continue

        # ── 2) Bakiye ve pozisyonlar ───────────────────────────────
        balance = risk_mgr.get_balance()
        positions = risk_mgr.get_open_positions()
        logger.info(
            "Bakiye: %.2f USDC | Açık pozisyon: %d | Toplam exposure: %.2f",
            balance,
            len(positions),
            risk_mgr.calculate_total_exposure(),
        )

        # ── 3) Market listesi ─────────────────────────────────────
        markets = client.list_markets(
            category_filters=config.ALLOWED_CATEGORIES,
            min_liquidity=config.MIN_LIQUIDITY,
        )
        if not markets:
            logger.info("Uygun market bulunamadı, bekleniyor...")
            time.sleep(config.SCAN_INTERVAL_SECONDS)
            continue

        # ── 4) Orderbook verisi ───────────────────────────────────
        orderbooks: dict[str, dict] = {}
        for m in markets[:20]:  # İlk 20 market için orderbook (rate limit koruma)
            clob_ids = m.get("clob_token_ids", [])
            if isinstance(clob_ids, list):
                for token_id in clob_ids[:1]:  # İlk outcome token
                    if token_id:
                        ob = client.get_orderbook(token_id)
                        orderbooks[token_id] = ob

        # ── 5) Sosyal medya sentiment ─────────────────────────────
        # TODO: Gerçek X ve Reddit API entegrasyonu buraya gelecek.
        #       Şimdilik dummy veri kullanıyoruz.
        dummy_tweets = _generate_dummy_tweets()
        dummy_posts = _generate_dummy_reddit_posts()

        twitter_sentiment = analyze_twitter_sentiment(
            tweets=dummy_tweets,
            claude_fn=claude_analyze_sentiment,
        )
        reddit_sentiment = analyze_reddit_sentiment(
            posts=dummy_posts,
            claude_fn=claude_analyze_sentiment,
        )
        combined_sent = combine_sentiment(twitter_sentiment, reddit_sentiment)

        logger.info(
            "Sentiment: combined_score=%.2f, confidence=%.2f, type=%s, manipulation=%s",
            combined_sent.get("combined_score", 0),
            combined_sent.get("combined_confidence", 0),
            combined_sent.get("signal_type", "unknown"),
            combined_sent.get("manipulation_flag", False),
        )

        # ── 6) Aday market seçimi ────────────────────────────────
        candidates = select_candidate_markets(markets, positions, orderbooks)
        if not candidates:
            logger.info("Filtreleme sonrası aday market kalmadı, bekleniyor...")
            time.sleep(config.SCAN_INTERVAL_SECONDS)
            continue

        # ── 7) Claude'dan trade önerisi al ────────────────────────
        decisions = propose_trades(
            candidates=candidates,
            balance=balance,
            positions=positions,
            social_sentiment=combined_sent,
        )

        if not decisions:
            logger.info("Bu döngüde trade önerisi yok.")
            time.sleep(config.SCAN_INTERVAL_SECONDS)
            continue

        # ── 8) Her karar için risk kontrolü ve order ──────────────
        for d in decisions:
            market_id = d.get("market_id", "")
            side = d.get("side", "")
            size_usdc = d.get("size_usdc", 0)
            limit_price = d.get("limit_price", 0)
            reason = d.get("reason", "")
            sentiment_support = d.get("sentiment_support", {})

            # Son risk kontrolü
            if risk_mgr.should_pause_trading():
                logger.warning("Drawdown limiti aşıldı, kalan kararlar atlanıyor.")
                risk_mgr.log_trade_result(
                    market_id=market_id,
                    side=side,
                    proposed_size_usdc=size_usdc,
                    proposed_limit_price=limit_price,
                    reason=reason,
                    sentiment_summary=sentiment_support,
                    status="rejected",
                    rejection_reason="daily_drawdown_limit",
                )
                break

            can_open, reject_reason = risk_mgr.can_open_new_position(size_usdc)
            if not can_open:
                logger.warning(
                    "Risk kontrolü başarısız (market=%s): %s",
                    market_id,
                    reject_reason,
                )
                risk_mgr.log_trade_result(
                    market_id=market_id,
                    side=side,
                    proposed_size_usdc=size_usdc,
                    proposed_limit_price=limit_price,
                    reason=reason,
                    sentiment_summary=sentiment_support,
                    status="rejected",
                    rejection_reason=reject_reason,
                )
                continue

            # Order yerleştir (SADECE LOG)
            order_result = client.place_order(
                market_id=market_id,
                side=side,
                size_usdc=size_usdc,
                limit_price=limit_price,
                reason=reason,
                sentiment_summary=sentiment_support,
            )

            # Trade sonucunu kaydet
            risk_mgr.log_trade_result(
                market_id=market_id,
                side=side,
                proposed_size_usdc=size_usdc,
                proposed_limit_price=limit_price,
                reason=reason,
                sentiment_summary=sentiment_support,
                status="executed",
                executed_size=size_usdc,
                executed_price=limit_price,
                # pnl şimdilik None — gerçek P&L pozisyon kapatıldığında hesaplanacak
            )

            logger.info(
                "TRADE_DECISION %s",
                json.dumps(
                    {
                        "cycle": cycle,
                        "market_id": market_id,
                        "side": side,
                        "size_usdc": size_usdc,
                        "limit_price": limit_price,
                        "reason": reason,
                        "sentiment": {
                            "combined_score": combined_sent.get("combined_score"),
                            "signal_type": combined_sent.get("signal_type"),
                        },
                        "order_status": order_result.get("status"),
                    },
                    ensure_ascii=False,
                ),
            )

        # ── 9) Bekleme ───────────────────────────────────────────
        logger.info(
            "Döngü #%d tamamlandı. %d saniye bekleniyor...",
            cycle,
            config.SCAN_INTERVAL_SECONDS,
        )
        time.sleep(config.SCAN_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
