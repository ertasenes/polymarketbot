"""
claude_interface.py — Claude LLM arayüzü.

Anthropic API üzerinden Claude'a prompt gönderir ve yanıtları parse eder.
İki ana kullanım alanı:
  1. Trade analizi ve karar önerisi (claude_analyze_and_propose)
  2. Sentiment analizi (claude_analyze_sentiment)

Güvenlik: JSON parse hatası veya kurallara uymayan karar → trade yok.
"""

import json
import logging
import re

import anthropic

import config

logger = logging.getLogger(__name__)

# ── Anthropic Client ────────────────────────────────────────────────────

_client: anthropic.Anthropic | None = None


def _get_client() -> anthropic.Anthropic:
    """Lazy-init Anthropic client."""
    global _client
    if _client is None:
        if not config.ANTHROPIC_API_KEY:
            raise RuntimeError(
                "ANTHROPIC_API_KEY ayarlanmamış. .env dosyasını kontrol edin."
            )
        _client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    return _client


# ── Trade Analizi ve Karar Önerisi ──────────────────────────────────────

def claude_analyze_and_propose(
    markets: list[dict],
    balance: float,
    positions: list[dict],
    social_sentiment: dict,
) -> dict:
    """
    Market verisi + sentiment özetini Claude'a gönderir ve JSON karar seti alır.

    Prompt şablonu tüm kuralları, risk limitlerini ve çıktı formatını içerir.
    Bozuk JSON veya kurallara uymayan karar durumunda boş karar döner.

    Returns:
        {
            "decisions": [...],
            "summary": "kısa açıklama",
        }
    """
    prompt = _build_trading_prompt(markets, balance, positions, social_sentiment)

    try:
        client = _get_client()
        response = client.messages.create(
            model=config.CLAUDE_MODEL,
            max_tokens=4096,
            messages=[{"role": "user", "content": prompt}],
        )
        raw_text = response.content[0].text
    except Exception as exc:
        logger.error("Claude API trade analizi başarısız: %s", exc)
        return {"decisions": [], "summary": f"LLM API hatası: {exc}"}

    # JSON parse
    parsed = _safe_parse_json(raw_text)
    if parsed is None:
        logger.warning("Claude yanıtı geçerli JSON değil. Trade yapılmayacak.")
        return {"decisions": [], "summary": "JSON parse hatası — güvenli tarafta kalınıyor."}

    # Karar doğrulama
    decisions = parsed.get("decisions", [])
    validated: list[dict] = []
    for d in decisions:
        if _validate_decision(d, balance):
            validated.append(d)
        else:
            logger.warning("Geçersiz karar atlandı: %s", json.dumps(d, ensure_ascii=False))

    return {
        "decisions": validated,
        "summary": parsed.get("summary", ""),
    }


# ── Sentiment Analizi ──────────────────────────────────────────────────

def claude_analyze_sentiment(text_data: str, source: str = "unknown") -> dict | None:
    """
    Sosyal medya metnini Claude'a gönderir ve sentiment analizi alır.

    Args:
        text_data: Formatlanmış tweet/post metni.
        source: "twitter" veya "reddit".

    Returns:
        {
            "score": float,          # -1 ile +1
            "confidence": float,     # 0 ile 1
            "signal_type": str,      # "hype" | "informational" | "mixed"
            "key_arguments": list[str],
            "manipulation_flag": bool,
        }
        veya parse hatası durumunda None.
    """
    prompt = _build_sentiment_prompt(text_data, source)

    try:
        client = _get_client()
        response = client.messages.create(
            model=config.CLAUDE_MODEL,
            max_tokens=2048,
            messages=[{"role": "user", "content": prompt}],
        )
        raw_text = response.content[0].text
    except Exception as exc:
        logger.error("Claude API sentiment analizi başarısız (%s): %s", source, exc)
        return None

    return _safe_parse_json(raw_text)


# ── Prompt Şablonları ──────────────────────────────────────────────────

def _build_trading_prompt(
    markets: list[dict],
    balance: float,
    positions: list[dict],
    sentiment: dict,
) -> str:
    """
    Trade analizi için detaylı prompt şablonu.

    İçerir:
      - Tüm risk kuralları ve limitleri
      - Market verileri (fiyat, likidite, hacim, orderbook)
      - Mevcut pozisyonlar
      - Sentiment özeti
      - Beklenen JSON çıktı formatı
    """
    markets_json = json.dumps(markets, ensure_ascii=False, indent=2)
    positions_json = json.dumps(positions, ensure_ascii=False, indent=2)
    sentiment_json = json.dumps(sentiment, ensure_ascii=False, indent=2)

    return f"""Sen bir Polymarket tahmin piyasası trading analistisin.
Aşağıdaki verileri analiz et ve trade kararları öner.

═══════════════════════════════════════════════════════════════
KESİN KURALLAR (İHLAL EDİLEMEZ):
═══════════════════════════════════════════════════════════════
1. Tek trade'de bakiyenin en fazla %{config.MAX_RISK_PER_TRADE * 100:.0f}'sini riske at.
   → Mevcut bakiye: {balance:.2f} USDC → Maks tek trade: {balance * config.MAX_RISK_PER_TRADE:.2f} USDC
2. Toplam açık pozisyon bakiyenin %{config.MAX_TOTAL_EXPOSURE * 100:.0f}'sini geçemez.
3. Kaldıraç KULLANMA.
4. Minimum likidite: {config.MIN_LIQUIDITY:.0f} USDC.
5. Maksimum spread: %{config.MAX_SPREAD * 100:.0f}.
6. Sadece şu kategoriler: {config.ALLOWED_CATEGORIES}.
7. Aynı olay kümesinden en fazla {config.MAX_POSITIONS_PER_EVENT_CLUSTER} pozisyon.
8. Şüpheli veya verisi zayıf marketlerde trade YAPMA.
9. Uygun trade yoksa boş "decisions" döndür — trade yapmamak her zaman kabul edilebilir.

═══════════════════════════════════════════════════════════════
SENTIMENT KULLANIM KURALLARI:
═══════════════════════════════════════════════════════════════
- Ana kaynak her zaman Polymarket fiyat/likidite/hacim verisidir.
- Sentiment (X/Reddit) sadece filtreleyici/şekillendirici sinyaldir.
- "informational" sinyal → trade'e ek destek (+puan).
- "hype" sinyal → pozisyon boyutunu küçült veya trade yapma (-puan).
- Sentiment fiyatla tamamen zıtsa → agresif işlem açma, küçült veya vazgeç.
- Kısa sürede sentiment patlaması + düşük likidite → "manipülasyon riski" → trade YAPMA.
- manipulation_flag=true ise → o markette kesinlikle trade YAPMA.

═══════════════════════════════════════════════════════════════
VERİLER:
═══════════════════════════════════════════════════════════════

BAKIYE: {balance:.2f} USDC

MEVCUT POZİSYONLAR:
{positions_json}

MARKET LİSTESİ:
{markets_json}

SENTIMENT ÖZETİ:
{sentiment_json}

═══════════════════════════════════════════════════════════════
BEKLENEN ÇIKTI (SADECE JSON, BAŞKA BİR ŞEY YAZMA):
═══════════════════════════════════════════════════════════════
{{
  "decisions": [
    {{
      "market_id": "string",
      "side": "YES veya NO",
      "size_usdc": 10.0,
      "limit_price": 0.54,
      "reason": "kısa açıklama (İngilizce)",
      "sentiment_support": {{
        "twitter_score": 0.3,
        "reddit_score": 0.1,
        "signal_type": "informational veya hype",
        "notes": "1-2 cümle özet"
      }}
    }}
  ],
  "summary": "Genel durumu özetleyen 1-2 cümle"
}}

Uygun trade yoksa:
{{
  "decisions": [],
  "summary": "Neden trade önerilmediğinin kısa açıklaması"
}}
"""


def _build_sentiment_prompt(text_data: str, source: str) -> str:
    """Sentiment analizi için prompt şablonu."""
    return f"""Aşağıdaki {source} verilerini analiz et ve sentiment değerlendirmesi yap.

VERİ:
{text_data}

ANALİZ TALİMATLARI:
1. Genel sentiment: pozitif/negatif/nötr → sayısal skor (-1 ile +1 arası)
2. Bu sentiment ne kadar güvenilir? → confidence (0 ile 1 arası)
3. İçerik türü:
   - "informational": Somut veri, kanıt, analiz içeren paylaşımlar
   - "hype": Meme, slogan, FOMO, abartılı iddialar
   - "mixed": Karışık
4. Öne çıkan 3-5 somut argüman → key_arguments listesi
5. Koordineli kampanya/manipülasyon işareti var mı? → manipulation_flag (true/false)
   İpuçları: Aynı mesajın kopyaları, çok yeni hesaplar, doğal olmayan zamanlama

SADECE JSON DÖNDÜR, BAŞKA BİR ŞEY YAZMA:
{{
  "score": 0.0,
  "confidence": 0.0,
  "signal_type": "informational",
  "key_arguments": ["arg1", "arg2"],
  "manipulation_flag": false
}}
"""


# ── JSON Parse ve Doğrulama ────────────────────────────────────────────

def _safe_parse_json(response_text: str) -> dict | None:
    """
    Claude yanıtından JSON çıkarır. Parse hatası durumunda None döner.

    Önce tüm metni dener, başarısız olursa ``` blokları veya {{ }} arar.
    """
    text = response_text.strip()

    # Doğrudan dene
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # ```json ... ``` bloğu ara
    code_block = re.search(r"```(?:json)?\s*\n?(.*?)\n?```", text, re.DOTALL)
    if code_block:
        try:
            return json.loads(code_block.group(1).strip())
        except json.JSONDecodeError:
            pass

    # İlk { ... son } arasını dene
    first_brace = text.find("{")
    last_brace = text.rfind("}")
    if first_brace != -1 and last_brace > first_brace:
        try:
            return json.loads(text[first_brace : last_brace + 1])
        except json.JSONDecodeError:
            pass

    logger.warning("JSON parse edilemedi. Ham yanıt (ilk 500 karakter): %s", text[:500])
    return None


def _validate_decision(decision: dict, balance: float) -> bool:
    """
    Tek bir trade kararını doğrular.

    Kontroller:
      - market_id var mı?
      - side = "YES" veya "NO" mu?
      - size_usdc > 0 ve <= bakiye * MAX_RISK_PER_TRADE mu?
      - limit_price 0 ile 1 arasında mı?
    """
    if not decision.get("market_id"):
        return False

    side = decision.get("side", "").upper()
    if side not in ("YES", "NO"):
        return False

    size = decision.get("size_usdc", 0)
    if not isinstance(size, (int, float)) or size <= 0:
        return False
    if size > balance * config.MAX_RISK_PER_TRADE:
        logger.warning(
            "size_usdc (%.2f) tek trade limitini aşıyor (%.2f). Karar reddedildi.",
            size,
            balance * config.MAX_RISK_PER_TRADE,
        )
        return False

    price = decision.get("limit_price", -1)
    if not isinstance(price, (int, float)) or not (0 < price < 1):
        return False

    return True
