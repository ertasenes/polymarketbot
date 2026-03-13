"""
risk_manager.py — Risk yönetimi modülü.

Her trade öncesi bakiye, maruziyet ve drawdown kontrolü yapar.
Günlük kayıp limiti aşıldığında botu otomatik durdurur.

İlk versiyonda mock/dummy veri ile çalışır.
Yorum satırlarında gerçek zincir entegrasyonu nereye ekleneceği belirtilmiştir.
"""

import json
import logging
from datetime import date, datetime
from typing import Optional

import config

logger = logging.getLogger(__name__)


class Position:
    """Açık pozisyon temsili."""

    def __init__(
        self,
        market_id: str,
        side: str,
        size_usdc: float,
        entry_price: float,
        timestamp: Optional[str] = None,
    ):
        self.market_id = market_id
        self.side = side
        self.size_usdc = size_usdc
        self.entry_price = entry_price
        self.timestamp = timestamp or datetime.utcnow().isoformat()

    def to_dict(self) -> dict:
        return {
            "market_id": self.market_id,
            "side": self.side,
            "size_usdc": self.size_usdc,
            "entry_price": self.entry_price,
            "timestamp": self.timestamp,
        }


class TradeRecord:
    """
    Tek bir trade kaydı — hem önerilen hem de gerçekleşen bilgiyi tutar.

    Bu yapı ileride backtest ve istatistik çıkarmayı kolaylaştırır.
    """

    def __init__(
        self,
        market_id: str,
        side: str,
        proposed_size_usdc: float,
        proposed_limit_price: float,
        reason: str = "",
        sentiment_summary: Optional[dict] = None,
    ):
        # ── Önerilen (proposed) trade bilgileri ─────────────────────
        self.market_id = market_id
        self.side = side
        self.proposed_size_usdc = proposed_size_usdc
        self.proposed_limit_price = proposed_limit_price
        self.reason = reason
        self.sentiment_summary = sentiment_summary or {}
        self.proposed_at = datetime.utcnow().isoformat()

        # ── Gerçekleşme durumu ──────────────────────────────────────
        self.status = "proposed"  # proposed | executed | rejected | failed
        self.rejection_reason: Optional[str] = None

        # ── Gerçekleşen (executed) trade bilgileri ──────────────────
        self.executed_size_usdc: Optional[float] = None
        self.executed_price: Optional[float] = None
        self.executed_at: Optional[str] = None

        # ── Sonuç (çıkış sonrası) ──────────────────────────────────
        self.exit_price: Optional[float] = None
        self.pnl: Optional[float] = None
        self.closed_at: Optional[str] = None

    def mark_executed(self, executed_size: float, executed_price: float):
        """Trade gerçekleştirildi olarak işaretle."""
        self.status = "executed"
        self.executed_size_usdc = executed_size
        self.executed_price = executed_price
        self.executed_at = datetime.utcnow().isoformat()

    def mark_rejected(self, reason: str):
        """Trade reddedildi olarak işaretle (risk manager vb. tarafından)."""
        self.status = "rejected"
        self.rejection_reason = reason

    def mark_failed(self, reason: str):
        """Trade başarısız olarak işaretle (API hatası vb.)."""
        self.status = "failed"
        self.rejection_reason = reason

    def mark_closed(self, exit_price: float, pnl: float):
        """Pozisyon kapatıldığında sonucu kaydet."""
        self.exit_price = exit_price
        self.pnl = pnl
        self.closed_at = datetime.utcnow().isoformat()

    def to_dict(self) -> dict:
        return {
            "market_id": self.market_id,
            "side": self.side,
            "proposed_size_usdc": self.proposed_size_usdc,
            "proposed_limit_price": self.proposed_limit_price,
            "reason": self.reason,
            "sentiment_summary": self.sentiment_summary,
            "proposed_at": self.proposed_at,
            "status": self.status,
            "rejection_reason": self.rejection_reason,
            "executed_size_usdc": self.executed_size_usdc,
            "executed_price": self.executed_price,
            "executed_at": self.executed_at,
            "exit_price": self.exit_price,
            "pnl": self.pnl,
            "closed_at": self.closed_at,
        }


class RiskManager:
    """
    Risk yöneticisi — bakiye, maruziyet, drawdown ve trade tarihçesi yönetimi.

    İlk versiyonda mock veriyle çalışır.
    Gerçek entegrasyon noktaları yorum ile belirtilmiştir.
    """

    def __init__(self, initial_balance: float = config.INITIAL_MOCK_BALANCE):
        self._balance = initial_balance
        self._start_of_day_balance = initial_balance
        self._open_positions: list[Position] = []
        self._trade_history: list[TradeRecord] = []
        self._today = date.today()

        # Günlük metrikler
        self._daily_pnl = 0.0
        self._consecutive_losses = 0
        self._paused = False

    # ── Bakiye ──────────────────────────────────────────────────────────

    def get_balance(self) -> float:
        """
        Mevcut bakiyeyi döner.

        TODO — Gerçek entegrasyon:
            web3.py ile Polygon USDC bakiyesi sorgulama:
            usdc_contract.functions.balanceOf(wallet_address).call()
        """
        return self._balance

    # ── Açık Pozisyonlar ────────────────────────────────────────────────

    def get_open_positions(self) -> list[dict]:
        """
        Açık pozisyon listesini döner.

        TODO — Gerçek entegrasyon:
            Polymarket CLOB API /positions endpoint'inden
            veya zincir üstü token bakiyelerinden sorgulanacak.
        """
        return [p.to_dict() for p in self._open_positions]

    def add_position(self, position: Position):
        """Mock: yeni pozisyon ekle."""
        self._open_positions.append(position)

    def remove_position(self, market_id: str):
        """Mock: pozisyon kapat/çıkar."""
        self._open_positions = [
            p for p in self._open_positions if p.market_id != market_id
        ]

    # ── Maruziyet Hesabı ────────────────────────────────────────────────

    def calculate_total_exposure(self) -> float:
        """Toplam açık pozisyon değeri (USDC)."""
        return sum(p.size_usdc for p in self._open_positions)

    # ── Pozisyon Açılabilir mi? ─────────────────────────────────────────

    def can_open_new_position(self, size_usdc: float) -> tuple[bool, str]:
        """
        Yeni pozisyon açma koşullarını kontrol eder.

        Kontroller:
          1. Bot pause durumunda mı?
          2. size_usdc <= bakiye * MAX_RISK_PER_TRADE
          3. (mevcut exposure + size_usdc) <= bakiye * MAX_TOTAL_EXPOSURE

        Returns:
            (izin_var_mı: bool, neden: str)
        """
        if self._paused:
            return False, "Bot şu anda pause durumunda (drawdown limiti aşıldı)."

        balance = self.get_balance()
        max_single = balance * config.MAX_RISK_PER_TRADE
        if size_usdc > max_single:
            return False, (
                f"Trade boyutu ({size_usdc:.2f}) tek trade limitini aşıyor "
                f"(maks {max_single:.2f} USDC = bakiye * {config.MAX_RISK_PER_TRADE})."
            )

        current_exposure = self.calculate_total_exposure()
        max_exposure = balance * config.MAX_TOTAL_EXPOSURE
        if (current_exposure + size_usdc) > max_exposure:
            return False, (
                f"Toplam maruziyet limiti aşılıyor: mevcut={current_exposure:.2f}, "
                f"yeni={size_usdc:.2f}, limit={max_exposure:.2f} USDC."
            )

        return True, "OK"

    # ── Bot Durdurulmalı mı? ────────────────────────────────────────────

    def should_pause_trading(self) -> bool:
        """
        Günlük drawdown ve art arda kayıp kontrolü.
        Aşağıdaki koşullardan biri sağlanırsa True döner ve botu durdurur:
          - Günlük P&L <= -(bakiye * DAILY_MAX_DRAWDOWN)
          - Art arda kayıp sayısı >= MAX_CONSECUTIVE_LOSSES
        """
        self._check_day_rollover()

        # Drawdown kontrolü
        drawdown_limit = self._start_of_day_balance * config.DAILY_MAX_DRAWDOWN
        if self._daily_pnl <= -drawdown_limit:
            if not self._paused:
                logger.warning(
                    "GÜNLÜK DRAWDOWN LİMİTİ AŞILDI! P&L=%.2f, limit=-%.2f → Bot duruyor.",
                    self._daily_pnl,
                    drawdown_limit,
                )
                self._paused = True
            return True

        # Art arda kayıp kontrolü
        if self._consecutive_losses >= config.MAX_CONSECUTIVE_LOSSES:
            if not self._paused:
                logger.warning(
                    "ART ARDA KAYIP LİMİTİ! %d ardışık kayıp → Bot duruyor.",
                    self._consecutive_losses,
                )
                self._paused = True
            return True

        return False

    # ── Trade Sonucu Kaydet ─────────────────────────────────────────────

    def log_trade_result(
        self,
        market_id: str,
        side: str,
        proposed_size_usdc: float,
        proposed_limit_price: float,
        reason: str = "",
        sentiment_summary: Optional[dict] = None,
        status: str = "executed",
        rejection_reason: Optional[str] = None,
        executed_size: Optional[float] = None,
        executed_price: Optional[float] = None,
        pnl: Optional[float] = None,
    ) -> TradeRecord:
        """
        Trade sonucunu kaydet — hem önerilen hem gerçekleşen bilgiyi tutar.

        Bu fonksiyon her trade önerisi için çağrılır:
          - Trade gerçekleştiyse: status="executed", pnl ile
          - Trade reddedildiyse: status="rejected", rejection_reason ile
          - Trade başarısız olduysa: status="failed", rejection_reason ile

        Returns:
            TradeRecord objesi.
        """
        record = TradeRecord(
            market_id=market_id,
            side=side,
            proposed_size_usdc=proposed_size_usdc,
            proposed_limit_price=proposed_limit_price,
            reason=reason,
            sentiment_summary=sentiment_summary,
        )

        if status == "executed":
            record.mark_executed(
                executed_size=executed_size or proposed_size_usdc,
                executed_price=executed_price or proposed_limit_price,
            )
            # P&L güncelle (mock — simülasyonda pnl parametreden gelir)
            if pnl is not None:
                record.mark_closed(
                    exit_price=executed_price or proposed_limit_price,
                    pnl=pnl,
                )
                self._update_daily_pnl(pnl)
        elif status == "rejected":
            record.mark_rejected(rejection_reason or "unknown")
        elif status == "failed":
            record.mark_failed(rejection_reason or "unknown")

        self._trade_history.append(record)

        # Tek satır JSON log — backtest/analiz için
        logger.info("TRADE_RECORD %s", json.dumps(record.to_dict(), ensure_ascii=False))

        return record

    # ── Günlük Özet ─────────────────────────────────────────────────────

    def get_daily_summary(self) -> dict:
        """Günlük trade özeti ve metrikleri."""
        today_records = [
            r for r in self._trade_history
            if r.proposed_at.startswith(str(self._today))
        ]
        executed = [r for r in today_records if r.status == "executed"]
        rejected = [r for r in today_records if r.status == "rejected"]

        return {
            "date": str(self._today),
            "total_proposed": len(today_records),
            "total_executed": len(executed),
            "total_rejected": len(rejected),
            "daily_pnl": round(self._daily_pnl, 4),
            "consecutive_losses": self._consecutive_losses,
            "balance": round(self._balance, 4),
            "total_exposure": round(self.calculate_total_exposure(), 4),
            "paused": self._paused,
        }

    def get_trade_history(self) -> list[dict]:
        """Tüm trade tarihçesini döner (backtest/istatistik için)."""
        return [r.to_dict() for r in self._trade_history]

    # ── Gün Değişimi ────────────────────────────────────────────────────

    def reset_daily_metrics(self):
        """Günlük metrikleri sıfırlar (yeni gün başlangıcı)."""
        logger.info(
            "Günlük metrikler sıfırlanıyor. Önceki gün P&L: %.4f",
            self._daily_pnl,
        )
        self._daily_pnl = 0.0
        self._consecutive_losses = 0
        self._start_of_day_balance = self._balance
        self._paused = False
        self._today = date.today()

    # ── Dahili Yardımcılar ──────────────────────────────────────────────

    def _check_day_rollover(self):
        """Gün değiştiyse metrikleri otomatik sıfırla."""
        today = date.today()
        if today != self._today:
            self.reset_daily_metrics()

    def _update_daily_pnl(self, pnl: float):
        """Günlük P&L ve ardışık kayıp sayacını güncelle."""
        self._daily_pnl += pnl
        self._balance += pnl

        if pnl < 0:
            self._consecutive_losses += 1
        else:
            self._consecutive_losses = 0

        logger.info(
            "P&L güncellendi: bu trade=%.4f, günlük toplam=%.4f, bakiye=%.4f, ardışık kayıp=%d",
            pnl,
            self._daily_pnl,
            self._balance,
            self._consecutive_losses,
        )
