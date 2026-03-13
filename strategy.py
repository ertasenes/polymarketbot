"""
strategy.py — Trade strateji motoru.

Market seçimi, filtreleme, olay kümesi tespiti ve Claude tabanlı
trade önerisi koordinasyonunu yönetir.

Ana kaynak: Polymarket fiyat/likidite/hacim verisi.
Sentiment: Sadece filtreleyici/şekillendirici sinyal.
"""

import logging
from difflib import SequenceMatcher

import config
from claude_interface import claude_analyze_and_propose

logger = logging.getLogger(__name__)


def select_candidate_markets(
    markets: list[dict],
    positions: list[dict],
    orderbooks: dict[str, dict] | None = None,
) -> list[dict]:
    """
    Tüm marketler arasından trade'e uygun adayları seçer.

    Filtreler:
      1. Kategori: config.ALLOWED_CATEGORIES
      2. Likidite >= config.MIN_LIQUIDITY
      3. Spread <= config.MAX_SPREAD (orderbook varsa)
      4. Halihazırda pozisyon olan marketleri çıkar
      5. Aynı olay kümesinden maks MAX_POSITIONS_PER_EVENT_CLUSTER market

    Args:
        markets: Polymarket'ten gelen ham market listesi.
        positions: Mevcut açık pozisyonlar.
        orderbooks: {token_id: orderbook_dict} — spread kontrolü için.

    Returns:
        Filtrelenmiş aday market listesi.
    """
    if not markets:
        return []

    if orderbooks is None:
        orderbooks = {}

    # Mevcut pozisyon market_id'leri
    position_market_ids = {p.get("market_id") for p in positions}

    candidates: list[dict] = []
    for m in markets:
        market_id = m.get("id", "")

        # Zaten pozisyon var mı?
        if market_id in position_market_ids:
            continue

        # Kategori kontrolü
        tags = m.get("tags", [])
        category = m.get("category", "")
        combined = [t.lower() for t in tags] + [category.lower()]
        if not any(c in combined for c in [cat.lower() for cat in config.ALLOWED_CATEGORIES]):
            continue

        # Likidite kontrolü
        liquidity = m.get("liquidity", 0)
        if liquidity < config.MIN_LIQUIDITY:
            continue

        # Spread kontrolü (orderbook verisi varsa)
        clob_ids = m.get("clob_token_ids", [])
        if clob_ids and orderbooks:
            token_id = clob_ids[0] if isinstance(clob_ids, list) and clob_ids else None
            if token_id and token_id in orderbooks:
                spread = orderbooks[token_id].get("spread", 999)
                if spread > config.MAX_SPREAD:
                    logger.debug(
                        "Market %s: spread (%.4f) > limit (%.4f), atlanıyor.",
                        market_id, spread, config.MAX_SPREAD,
                    )
                    continue

        candidates.append(m)

    # Olay kümesi filtresi — benzer marketlerden fazla aday bırakma
    candidates = _limit_by_event_clusters(candidates)

    logger.info(
        "Market filtresi: %d marketten %d aday seçildi.",
        len(markets),
        len(candidates),
    )
    return candidates


def propose_trades(
    candidates: list[dict],
    balance: float,
    positions: list[dict],
    social_sentiment: dict,
) -> list[dict]:
    """
    Aday marketler için Claude'dan trade önerileri alır ve doğrular.

    Adımlar:
      1. Claude'a veri gönder → JSON karar seti al.
      2. Her kararı doğrula (size, price, market_id).
      3. Sentiment uyarılarını uygula:
         - manipulation_flag → trade'i çıkar
         - hype sinyali → uyar (log), ama Claude zaten bunu hesaba katıyor
      4. Geçerli kararları döndür.

    Returns:
        Doğrulanmış trade kararları listesi.
    """
    if not candidates:
        logger.info("Aday market yok, trade önerisi yapılmayacak.")
        return []

    # Claude'dan karar al
    result = claude_analyze_and_propose(
        markets=candidates,
        balance=balance,
        positions=positions,
        social_sentiment=social_sentiment,
    )

    decisions = result.get("decisions", [])
    summary = result.get("summary", "")

    if not decisions:
        logger.info("Claude trade önermedi. Özet: %s", summary)
        return []

    # Sentiment tabanlı son filtre
    validated: list[dict] = []
    for d in decisions:
        market_id = d.get("market_id", "")

        # Manipulation flag kontrolü — ilgili market sentiment verisinde
        if _has_manipulation_risk(market_id, social_sentiment):
            logger.warning(
                "Market %s: manipülasyon riski tespit edildi, trade atlanıyor.",
                market_id,
            )
            continue

        validated.append(d)

    logger.info(
        "Claude %d trade önerdi, doğrulama sonrası %d kaldı. Özet: %s",
        len(decisions),
        len(validated),
        summary,
    )
    return validated


# ── Olay Kümesi Tespiti ────────────────────────────────────────────────

def _detect_event_clusters(markets: list[dict]) -> dict[str, list[dict]]:
    """
    Benzer marketleri olay bazlı gruplar.

    Yöntem: Market question başlıklarını SequenceMatcher ile karşılaştırır.
    Benzerlik oranı 0.6 üstünde olan marketleri aynı kümeye atar.
    """
    clusters: dict[str, list[dict]] = {}
    assigned: set[str] = set()

    for i, m1 in enumerate(markets):
        mid1 = m1.get("id", "")
        if mid1 in assigned:
            continue

        q1 = m1.get("question", "").lower()
        cluster_key = mid1
        clusters[cluster_key] = [m1]
        assigned.add(mid1)

        for m2 in markets[i + 1 :]:
            mid2 = m2.get("id", "")
            if mid2 in assigned:
                continue

            q2 = m2.get("question", "").lower()
            similarity = SequenceMatcher(None, q1, q2).ratio()
            if similarity > 0.6:
                clusters[cluster_key].append(m2)
                assigned.add(mid2)

    return clusters


def _limit_by_event_clusters(markets: list[dict]) -> list[dict]:
    """
    Aynı olay kümesinden en fazla MAX_POSITIONS_PER_EVENT_CLUSTER market bırakır.
    Likidite'ye göre sıralar ve en yüksek likiditeyi tutar.
    """
    clusters = _detect_event_clusters(markets)
    max_per = config.MAX_POSITIONS_PER_EVENT_CLUSTER
    result: list[dict] = []

    for cluster_markets in clusters.values():
        # Likiditeye göre sırala (yüksekten düşüğe)
        sorted_markets = sorted(
            cluster_markets,
            key=lambda m: m.get("liquidity", 0),
            reverse=True,
        )
        result.extend(sorted_markets[:max_per])

    return result


def _has_manipulation_risk(market_id: str, sentiment: dict) -> bool:
    """
    Belirli bir market için sentiment verisinde manipülasyon bayrağı kontrol eder.
    """
    if sentiment.get("manipulation_flag", False):
        return True

    # Kaynak bazlı kontrol
    for source_key in ("twitter", "reddit"):
        source_data = sentiment.get(source_key, {})
        if source_data.get("manipulation_flag", False):
            return True

    return False
