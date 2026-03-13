"""
config.py — Merkezi konfigürasyon dosyası.

Tüm sabitler, risk limitleri, API ayarları ve çevre değişkenleri burada toplanır.
Magic number kullanımını önlemek için her parametre burada tanımlıdır.
"""

import os
from dotenv import load_dotenv

load_dotenv()

# ── Risk Limitleri ──────────────────────────────────────────────────────────
MAX_RISK_PER_TRADE = 0.02          # Tek trade'de bakiyenin maks %2'si
MAX_TOTAL_EXPOSURE = 0.20          # Toplam açık pozisyon bakiyenin maks %20'si
DAILY_MAX_DRAWDOWN = 0.05          # Günlük maks kayıp %5 → bot durur
MAX_CONSECUTIVE_LOSSES = 5         # Art arda kayıp limiti → bot durur

# ── Market Filtreleri ───────────────────────────────────────────────────────
ALLOWED_CATEGORIES = ["crypto", "macro", "election"]
MIN_LIQUIDITY = 5_000.0            # Minimum likidite (USDC)
MAX_SPREAD = 0.03                  # Maksimum spread (%3)
MAX_POSITIONS_PER_EVENT_CLUSTER = 2  # Aynı olay kümesinden maks pozisyon

# ── Ana Döngü ──────────────────────────────────────────────────────────────
SCAN_INTERVAL_SECONDS = 300        # 5 dakika

# ── Polymarket API ─────────────────────────────────────────────────────────
POLYMARKET_API_BASE_URL = "https://clob.polymarket.com"
POLYMARKET_GAMMA_API_URL = "https://gamma-api.polymarket.com"

# ── Anthropic / Claude ─────────────────────────────────────────────────────
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-4-20250514")

# ── Loglama ────────────────────────────────────────────────────────────────
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
LOG_FORMAT = "%(asctime)s | %(name)s | %(levelname)s | %(message)s"
LOG_FILE = os.getenv("LOG_FILE", "trading_bot.log")

# ── Bakiye (mock) ──────────────────────────────────────────────────────────
INITIAL_MOCK_BALANCE = float(os.getenv("INITIAL_MOCK_BALANCE", "1000.0"))
