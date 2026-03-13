"""
social_sentiment.py — Sosyal medya sentiment analiz modülü.

X (Twitter) ve Reddit'ten gelen ham veriyi analiz eder:
  - Genel sentiment skoru (-1 / +1)
  - Güven seviyesi (0–1)
  - Öne çıkan argümanlar
  - Signal tipi: "hype" vs "informational"
  - Spam / manipülasyon tespiti

LLM analizi claude_interface.py üzerinden yapılır; bu modül veri
hazırlama, noise filtreleme ve sonuç birleştirme sorumluluğundadır.

ÖNEMLİ: Sentiment sonucu tek başına trade tetiklemez;
         sadece filtreleyici / şekillendirici sinyal olarak kullanılır.
"""

import logging
from typing import Callable, Optional

logger = logging.getLogger(__name__)

# ── Noise / Spam Filtreleme Eşikleri ────────────────────────────────────
MIN_ACCOUNT_AGE_DAYS = 30       # 30 günden genç hesaplar → şüpheli
MIN_TEXT_LENGTH = 20            # Çok kısa mesajlar → muhtemelen noise
MAX_EMOJI_RATIO = 0.5           # Metnin yarısından fazlası emoji → noise
DUPLICATE_THRESHOLD = 0.8       # Benzerlik oranı bu üstündeyse kopya


def _filter_noise(items: list[dict], source: str = "unknown") -> list[dict]:
    """
    Spam, bot ve noise içerikleri filtreler.

    Filtreleme kriterleri:
      - Hesap yaşı < MIN_ACCOUNT_AGE_DAYS → çıkar
      - Metin uzunluğu < MIN_TEXT_LENGTH → çıkar
      - Emoji oranı > MAX_EMOJI_RATIO → çıkar
      - Tekrar eden (neredeyse aynı) mesajlar → sadece birini tut

    Args:
        items: Ham sosyal medya kayıtları listesi.
        source: "twitter" veya "reddit" (loglama için).

    Returns:
        Filtrelenmiş kayıt listesi.
    """
    if not items:
        return []

    cleaned: list[dict] = []
    seen_texts: set[str] = set()

    for item in items:
        # Hesap yaşı kontrolü
        account_age = item.get("account_age_days", 999)
        if account_age < MIN_ACCOUNT_AGE_DAYS:
            continue

        # Metin al
        text = item.get("text", "") or item.get("body", "") or item.get("title", "")
        text = text.strip()

        # Çok kısa metin
        if len(text) < MIN_TEXT_LENGTH:
            continue

        # Emoji oranı
        emoji_count = sum(1 for ch in text if not ch.isascii() and not ch.isspace())
        if len(text) > 0 and (emoji_count / len(text)) > MAX_EMOJI_RATIO:
            continue

        # Tekrar eden mesaj kontrolü (basitleştirilmiş)
        normalized = text.lower().strip()
        if normalized in seen_texts:
            continue
        seen_texts.add(normalized)

        cleaned.append(item)

    removed = len(items) - len(cleaned)
    if removed > 0:
        logger.info(
            "[%s] Noise filtresi: %d/%d kayıt çıkarıldı.",
            source, removed, len(items),
        )

    return cleaned


def analyze_twitter_sentiment(
    tweets: list[dict],
    claude_fn: Optional[Callable] = None,
) -> dict:
    """
    Twitter/X tweet listesini analiz eder ve sentiment sonucu döner.

    Beklenen tweet formatı:
        {
            "text": str,
            "timestamp": str (ISO 8601),
            "likes": int,
            "retweets": int,
            "account_age_days": int,
            "followers": int,          # opsiyonel
            "verified": bool,          # opsiyonel
        }

    Claude'a gönderilen prompt mantığı (claude_fn üzerinden):
    ──────────────────────────────────────────────────────────
    1. Filtrelenmiş tweet'leri toplu metin olarak sun.
    2. Şu soruları yanıtlamasını iste:
       - Genel sentiment: bullish / bearish / neutral → skor (-1 ile +1)
       - Bu sentiment ne kadar güvenilir? → confidence (0–1)
       - Öne çıkan 3-5 somut argüman → key_arguments listesi
       - İçerik türü: hype/meme mi yoksa bilgi/analiz mi → signal_type
       - Koordineli kampanya / manipülasyon işareti var mı?
    3. JSON formatında yanıt iste.

    Args:
        tweets: Ham tweet listesi.
        claude_fn: claude_interface.claude_analyze_sentiment fonksiyonu.

    Returns:
        {
            "source": "twitter",
            "score": float,          # -1 ile +1
            "confidence": float,     # 0 ile 1
            "signal_type": str,      # "hype" | "informational" | "mixed"
            "key_arguments": list[str],
            "sample_size": int,
            "filtered_count": int,
            "manipulation_flag": bool,
        }
    """
    default_result = {
        "source": "twitter",
        "score": 0.0,
        "confidence": 0.0,
        "signal_type": "hype",
        "key_arguments": [],
        "sample_size": 0,
        "filtered_count": 0,
        "manipulation_flag": False,
    }

    if not tweets:
        return default_result

    filtered = _filter_noise(tweets, source="twitter")
    default_result["sample_size"] = len(tweets)
    default_result["filtered_count"] = len(filtered)

    if not filtered:
        logger.warning("Twitter: tüm tweet'ler noise olarak filtrelendi.")
        return default_result

    # Claude LLM analizi
    if claude_fn is not None:
        text_block = _format_tweets_for_llm(filtered)
        try:
            llm_result = claude_fn(text_block, source="twitter")
            if llm_result:
                default_result.update({
                    "score": float(llm_result.get("score", 0.0)),
                    "confidence": float(llm_result.get("confidence", 0.0)),
                    "signal_type": llm_result.get("signal_type", "hype"),
                    "key_arguments": llm_result.get("key_arguments", []),
                    "manipulation_flag": bool(llm_result.get("manipulation_flag", False)),
                })
        except Exception as exc:
            logger.error("Twitter sentiment LLM analizi başarısız: %s", exc)

    return default_result


def analyze_reddit_sentiment(
    posts: list[dict],
    claude_fn: Optional[Callable] = None,
) -> dict:
    """
    Reddit post/yorum listesini analiz eder ve sentiment sonucu döner.

    Beklenen post formatı:
        {
            "title": str,
            "body": str,
            "upvotes": int,
            "comment_count": int,      # opsiyonel
            "account_age_days": int,
            "subreddit": str,          # opsiyonel
        }

    Claude prompt mantığı twitter ile aynıdır; ek olarak:
    - Upvote/downvote oranına göre topluluk konsensüsünü değerlendir.
    - Uzun, kaynaklı, analitik post'ları "informational" olarak ağırlıklandır.
    - Kısa slogan tarzı post'ları "hype" olarak işaretle.

    Returns:
        Aynı yapı (source: "reddit").
    """
    default_result = {
        "source": "reddit",
        "score": 0.0,
        "confidence": 0.0,
        "signal_type": "hype",
        "key_arguments": [],
        "sample_size": 0,
        "filtered_count": 0,
        "manipulation_flag": False,
    }

    if not posts:
        return default_result

    filtered = _filter_noise(posts, source="reddit")
    default_result["sample_size"] = len(posts)
    default_result["filtered_count"] = len(filtered)

    if not filtered:
        logger.warning("Reddit: tüm gönderiler noise olarak filtrelendi.")
        return default_result

    if claude_fn is not None:
        text_block = _format_reddit_for_llm(filtered)
        try:
            llm_result = claude_fn(text_block, source="reddit")
            if llm_result:
                default_result.update({
                    "score": float(llm_result.get("score", 0.0)),
                    "confidence": float(llm_result.get("confidence", 0.0)),
                    "signal_type": llm_result.get("signal_type", "hype"),
                    "key_arguments": llm_result.get("key_arguments", []),
                    "manipulation_flag": bool(llm_result.get("manipulation_flag", False)),
                })
        except Exception as exc:
            logger.error("Reddit sentiment LLM analizi başarısız: %s", exc)

    return default_result


def combine_sentiment(twitter_result: dict, reddit_result: dict) -> dict:
    """
    Twitter ve Reddit sentiment sonuçlarını ağırlıklı ortalama ile birleştirir.

    Kurallar:
      - Ağırlık: her kaynağın confidence değerine göre (güvenilir kaynak
        daha ağırlıklı).
      - İki kaynak zıt yöndeyse (biri pozitif, diğeri negatif):
        → combined_confidence düşürülür (çelişki penaltısı).
      - Herhangi birinde manipulation_flag varsa → combined'da da True.
      - signal_type: her iki kaynak "informational" ise "informational",
        her ikisi "hype" ise "hype", karışıksa "mixed".

    Returns:
        {
            "combined_score": float,
            "combined_confidence": float,
            "signal_type": str,
            "key_arguments": list[str],
            "twitter": dict,           # orijinal twitter sonucu
            "reddit": dict,            # orijinal reddit sonucu
            "manipulation_flag": bool,
            "source_agreement": bool,  # iki kaynak aynı yönde mi?
        }
    """
    tw_score = twitter_result.get("score", 0.0)
    tw_conf = twitter_result.get("confidence", 0.0)
    rd_score = reddit_result.get("score", 0.0)
    rd_conf = reddit_result.get("confidence", 0.0)

    # Ağırlıklı ortalama (confidence tabanlı)
    total_conf = tw_conf + rd_conf
    if total_conf > 0:
        combined_score = (tw_score * tw_conf + rd_score * rd_conf) / total_conf
        combined_confidence = total_conf / 2.0  # normalize
    else:
        combined_score = 0.0
        combined_confidence = 0.0

    # Zıt yön kontrolü → güven düşür
    source_agreement = (tw_score >= 0 and rd_score >= 0) or (tw_score < 0 and rd_score < 0)
    if not source_agreement:
        combined_confidence *= 0.5  # çelişki penaltısı

    # Confidence'ı 0–1 arasında tut
    combined_confidence = max(0.0, min(1.0, combined_confidence))

    # Signal type birleştir
    tw_type = twitter_result.get("signal_type", "hype")
    rd_type = reddit_result.get("signal_type", "hype")
    if tw_type == rd_type:
        signal_type = tw_type
    else:
        signal_type = "mixed"

    # Argümanları birleştir
    key_arguments = (
        twitter_result.get("key_arguments", [])
        + reddit_result.get("key_arguments", [])
    )

    # Manipülasyon bayrağı
    manipulation_flag = (
        twitter_result.get("manipulation_flag", False)
        or reddit_result.get("manipulation_flag", False)
    )

    return {
        "combined_score": round(combined_score, 4),
        "combined_confidence": round(combined_confidence, 4),
        "signal_type": signal_type,
        "key_arguments": key_arguments,
        "twitter": twitter_result,
        "reddit": reddit_result,
        "manipulation_flag": manipulation_flag,
        "source_agreement": source_agreement,
    }


# ── Yardımcı Fonksiyonlar ──────────────────────────────────────────────

def _format_tweets_for_llm(tweets: list[dict]) -> str:
    """Tweet listesini LLM'e gönderilecek tek metin bloğuna çevirir."""
    lines: list[str] = []
    for i, tw in enumerate(tweets[:50], 1):  # en fazla 50 tweet
        likes = tw.get("likes", 0)
        retweets = tw.get("retweets", 0)
        text = tw.get("text", "")
        lines.append(f"[Tweet #{i}] (likes={likes}, RT={retweets}) {text}")
    return "\n".join(lines)


def _format_reddit_for_llm(posts: list[dict]) -> str:
    """Reddit post listesini LLM'e gönderilecek tek metin bloğuna çevirir."""
    lines: list[str] = []
    for i, p in enumerate(posts[:30], 1):  # en fazla 30 post
        upvotes = p.get("upvotes", 0)
        title = p.get("title", "")
        body = (p.get("body", "") or "")[:500]  # body'yi kısalt
        lines.append(f"[Post #{i}] (upvotes={upvotes}) {title}\n{body}")
    return "\n---\n".join(lines)
