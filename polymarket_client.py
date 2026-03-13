"""
polymarket_client.py — Polymarket CLOB & Gamma API istemcisi.

Public API üzerinden market listesi, fiyat, likidite, hacim ve orderbook
verilerini çeker. On-chain trade fonksiyonları şimdilik sadece log yazar;
gerçek cüzdan/zincir entegrasyonu ileride eklenecektir.
"""

import json
import logging
from typing import Optional

import httpx

import config

logger = logging.getLogger(__name__)


class PolymarketClient:
    """Polymarket public API'ye erişim sağlayan istemci."""

    def __init__(
        self,
        base_url: str = config.POLYMARKET_API_BASE_URL,
        gamma_url: str = config.POLYMARKET_GAMMA_API_URL,
        timeout: float = 30.0,
    ):
        self._base_url = base_url.rstrip("/")
        self._gamma_url = gamma_url.rstrip("/")
        self._http = httpx.Client(timeout=timeout)

    # ── Market Listesi ──────────────────────────────────────────────────

    def list_markets(
        self,
        category_filters: Optional[list[str]] = None,
        min_liquidity: float = config.MIN_LIQUIDITY,
    ) -> list[dict]:
        """
        Polymarket Gamma API'den aktif marketleri çeker ve filtreler.

        Dönen her market dict'i şu alanları içerir:
            id, question, category, outcomes, outcome_prices,
            volume_24h, liquidity, end_date, active
        """
        if category_filters is None:
            category_filters = config.ALLOWED_CATEGORIES

        try:
            resp = self._http.get(
                f"{self._gamma_url}/markets",
                params={"active": True, "limit": 100},
            )
            resp.raise_for_status()
            raw_markets = resp.json()
        except httpx.HTTPError as exc:
            logger.error("Market listesi alınamadı: %s", exc)
            return []

        filtered: list[dict] = []
        for m in raw_markets:
            # Kategori filtresi
            tags = [t.lower() for t in (m.get("tags") or [])]
            category = m.get("category", "").lower()
            combined_cats = tags + ([category] if category else [])

            if category_filters:
                if not any(cf.lower() in combined_cats for cf in category_filters):
                    continue

            # Likidite filtresi
            liquidity = float(m.get("liquidity", 0) or 0)
            if liquidity < min_liquidity:
                continue

            # Fiyat bilgisini parse et
            outcome_prices_raw = m.get("outcomePrices", "[]")
            if isinstance(outcome_prices_raw, str):
                try:
                    outcome_prices = json.loads(outcome_prices_raw)
                except (json.JSONDecodeError, TypeError):
                    outcome_prices = []
            else:
                outcome_prices = outcome_prices_raw

            filtered.append({
                "id": m.get("id", ""),
                "condition_id": m.get("conditionId", ""),
                "question": m.get("question", ""),
                "category": category,
                "tags": tags,
                "outcomes": m.get("outcomes", []),
                "outcome_prices": [float(p) for p in outcome_prices] if outcome_prices else [],
                "volume_24h": float(m.get("volume24hr", 0) or 0),
                "liquidity": liquidity,
                "end_date": m.get("endDate", ""),
                "active": m.get("active", False),
                "clob_token_ids": m.get("clobTokenIds", []),
            })

        logger.info(
            "Toplam %d market çekildi, filtre sonrası %d market kaldı.",
            len(raw_markets),
            len(filtered),
        )
        return filtered

    # ── Orderbook ───────────────────────────────────────────────────────

    def get_orderbook(self, token_id: str) -> dict:
        """
        Belirli bir CLOB token için orderbook verisini döner.

        Dönüş:
            {
                "bids": [{"price": float, "size": float}, ...],
                "asks": [{"price": float, "size": float}, ...],
                "spread": float,
                "mid_price": float,
            }
        """
        try:
            resp = self._http.get(
                f"{self._base_url}/book",
                params={"token_id": token_id},
            )
            resp.raise_for_status()
            data = resp.json()
        except httpx.HTTPError as exc:
            logger.error("Orderbook alınamadı (token=%s): %s", token_id, exc)
            return {"bids": [], "asks": [], "spread": 999.0, "mid_price": 0.0}

        bids = [
            {"price": float(o.get("price", 0)), "size": float(o.get("size", 0))}
            for o in data.get("bids", [])
        ]
        asks = [
            {"price": float(o.get("price", 0)), "size": float(o.get("size", 0))}
            for o in data.get("asks", [])
        ]

        best_bid = bids[0]["price"] if bids else 0.0
        best_ask = asks[0]["price"] if asks else 1.0
        spread = best_ask - best_bid
        mid_price = (best_bid + best_ask) / 2.0 if (best_bid + best_ask) > 0 else 0.0

        return {
            "bids": bids,
            "asks": asks,
            "spread": spread,
            "mid_price": mid_price,
            "best_bid": best_bid,
            "best_ask": best_ask,
        }

    # ── Tarihsel Fiyat ──────────────────────────────────────────────────

    def get_historical_prices(
        self, market_id: str, lookback_hours: int = 24
    ) -> list[dict]:
        """
        Tarihsel fiyat verisi döner.

        TODO: Polymarket'in public tarihsel veri endpoint'i sınırlıdır.
              İleride Gamma API /timeseries veya CLOB trades endpoint'i
              kullanılarak gerçek veri entegre edilecek.
              Şimdilik boş liste döner.
        """
        logger.debug(
            "Tarihsel fiyat henüz implemente değil (market=%s, hours=%d).",
            market_id,
            lookback_hours,
        )
        # TODO: Gerçek implementasyon — aşağıdaki gibi bir endpoint kullanılabilir:
        # GET {gamma_url}/markets/{market_id}/timeseries?interval=1h
        return []

    # ── Order Yerleştirme (SADECE LOG) ──────────────────────────────────

    def place_order(
        self,
        market_id: str,
        side: str,
        size_usdc: float,
        limit_price: float,
        reason: str = "",
        sentiment_summary: Optional[dict] = None,
    ) -> dict:
        """
        Simüle edilmiş order yerleştirme — GERÇEK İŞLEM YAPMAZ.

        Tüm input'ları tek satır JSON olarak loglar, böylece ileride
        kolayca parse edilip analiz edilebilir.

        Gerçek entegrasyon adımları (ileride):
        ─────────────────────────────────────
        1. py-clob-client veya web3.py ile Polygon USDC approve işlemi.
        2. Polymarket CLOB API'ye POST /order isteği:
           - tokenID (market outcome token)
           - side (BUY/SELL)
           - price (limit fiyat, 0-1 arası)
           - size (USDC miktarı)
           - feeRateBps
           - nonce, expiration, signature (EIP-712)
        3. Cüzdan private key ile imzalama (ASLA kodda hardcode edilmemeli,
           .env veya hardware wallet üzerinden).
        4. Yanıttaki order_id ile order durumu takibi.

        Returns:
            {"status": "simulated", "order_id": None, ...}
        """
        order_log = {
            "event": "place_order",
            "market_id": market_id,
            "side": side,
            "size_usdc": size_usdc,
            "limit_price": limit_price,
            "reason": reason,
            "sentiment_summary": sentiment_summary or {},
            "execution": "SIMULATED_ONLY",
        }
        logger.info("ORDER_LOG %s", json.dumps(order_log, ensure_ascii=False))

        return {
            "status": "simulated",
            "order_id": None,
            "market_id": market_id,
            "side": side,
            "size_usdc": size_usdc,
            "limit_price": limit_price,
        }

    # ── Cleanup ─────────────────────────────────────────────────────────

    def close(self):
        """HTTP client'ı temizle."""
        self._http.close()
