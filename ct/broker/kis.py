"""KIS broker adapter for US stocks — adapted from QTS."""

from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path

import httpx

from ct.broker.base import BaseBroker
from ct.types import Holding, OrderRequest, OrderResult, Portfolio


class KISAuth:
    """KIS OAuth2 token management."""

    def __init__(self, app_key: str, app_secret: str, base_url: str, token_path: Path):
        self.app_key = app_key
        self.app_secret = app_secret
        self.base_url = base_url
        self.token_path = token_path
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        self._token_data: dict | None = None

    def get_token(self) -> str:
        if self._token_data and self._is_valid(self._token_data):
            return self._token_data["access_token"]
        if self.token_path.exists():
            cached = json.loads(self.token_path.read_text())
            if self._is_valid(cached):
                self._token_data = cached
                return cached["access_token"]
        self._token_data = self._request_new()
        self.token_path.write_text(json.dumps(self._token_data, indent=2))
        self.token_path.chmod(0o600)
        return self._token_data["access_token"]

    def get_headers(self, tr_id: str) -> dict[str, str]:
        return {
            "Content-Type": "application/json; charset=utf-8",
            "authorization": f"Bearer {self.get_token()}",
            "appkey": self.app_key,
            "appsecret": self.app_secret,
            "tr_id": tr_id,
            "custtype": "P",
        }

    def _request_new(self) -> dict:
        resp = httpx.post(
            f"{self.base_url}/oauth2/tokenP",
            json={"grant_type": "client_credentials", "appkey": self.app_key, "appsecret": self.app_secret},
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
        data["expires_at"] = time.time() + data.get("expires_in", 86400)
        return data

    def _is_valid(self, data: dict) -> bool:
        return time.time() < (data.get("expires_at", 0) - 1800)


class KISBroker(BaseBroker):
    """KIS broker for US overseas stocks/ETFs."""

    _PRICE_EXCHANGE = {"NASD": "NAS", "NYSE": "NYS", "AMEX": "AMS"}

    def __init__(self, config: dict):
        self.env = config.get("environment", "paper")
        base_url = config["base_url"]
        self.auth = KISAuth(
            app_key=config["app_key"],
            app_secret=config["app_secret"],
            base_url=base_url,
            token_path=Path(config.get("token_path", "~/.ct/kis_token.json")).expanduser(),
        )
        self._http = httpx.Client(base_url=base_url, timeout=30)
        self.account_no = config["account_number"].replace("-", "")[:8]
        self.account_product = config.get("account_product_code", "01")
        self.tr_ids = config["tr_ids"]
        self.exchange_map: dict[str, str] = config.get("exchange_map", {})

    def _exchange_for(self, ticker: str) -> str:
        return self.exchange_map.get(ticker, "NASD")

    def _price_exchange(self, ticker: str) -> str:
        code = self._exchange_for(ticker)
        return self._PRICE_EXCHANGE.get(code, code)

    def get_price(self, ticker: str) -> float:
        for _ in range(3):
            headers = self.auth.get_headers(self.tr_ids["price"])
            params = {"AUTH": "", "EXCD": self._price_exchange(ticker), "SYMB": ticker}
            resp = self._http.get("/uapi/overseas-price/v1/quotations/price", headers=headers, params=params)
            resp.raise_for_status()
            data = resp.json()
            if data.get("rt_cd") != "0":
                time.sleep(1)
                continue
            output = data.get("output", {})
            return float(output.get("last", 0) or output.get("stck_prpr", 0) or 0)
        return 0.0

    def submit_order(self, order: OrderRequest) -> OrderResult:
        side_key = "buy" if order.side == "BUY" else "sell"
        tr_id = self.tr_ids.get(f"{self.env}_{side_key}", "")
        headers = self.auth.get_headers(tr_id)

        if order.order_type == "MOC" or order.limit_price is None:
            ord_dvsn, price_str = "01", "0"
        else:
            ord_dvsn, price_str = "00", f"{order.limit_price:.2f}"

        body = {
            "CANO": self.account_no,
            "ACNT_PRDT_CD": self.account_product,
            "OVRS_EXCG_CD": self._exchange_for(order.ticker),
            "PDNO": order.ticker,
            "ORD_QTY": str(order.quantity),
            "OVRS_ORD_UNPR": price_str,
            "ORD_SVR_DVSN_CD": "0",
            "ORD_DVSN": ord_dvsn,
        }
        resp = self._http.post("/uapi/overseas-stock/v1/trading/order", headers=headers, json=body)
        data = resp.json()
        output = data.get("output", {})

        if data.get("rt_cd") == "0":
            return OrderResult(
                order_id=output.get("ODNO", ""), ticker=order.ticker, side=order.side,
                quantity=order.quantity, status="submitted", message=data.get("msg1", ""),
                timestamp=output.get("ORD_TMD", ""),
            )
        return OrderResult(
            order_id="", ticker=order.ticker, side=order.side,
            quantity=order.quantity, status="rejected",
            message=data.get("msg1", data.get("msg_cd", "Unknown")),
        )

    def get_portfolio(self) -> Portfolio:
        tr_id = self.tr_ids[f"balance_{self.env}"]
        holdings: list[Holding] = []
        cash = 0.0
        seen: set[str] = set()

        for exchange in ["NASD", "NYSE", "AMEX"]:
            try:
                h, c = self._balance_for(tr_id, exchange)
                for holding in h:
                    if holding.ticker not in seen:
                        holdings.append(holding)
                        seen.add(holding.ticker)
                cash = max(cash, c)
            except Exception:
                pass
            time.sleep(0.5)

        total = sum(h.market_value for h in holdings) + cash
        return Portfolio(
            holdings=holdings, cash=cash, total_value=total,
            currency="USD", as_of=datetime.now().isoformat(),
        )

    def _balance_for(self, tr_id: str, exchange: str) -> tuple[list[Holding], float]:
        headers = self.auth.get_headers(tr_id)
        params = {
            "CANO": self.account_no, "ACNT_PRDT_CD": self.account_product,
            "OVRS_EXCG_CD": exchange, "TR_CRCY_CD": "USD",
            "CTX_AREA_FK200": "", "CTX_AREA_NK200": "",
        }
        resp = self._http.get("/uapi/overseas-stock/v1/trading/inquire-balance", headers=headers, params=params)
        data = resp.json()

        holdings = []
        for item in data.get("output1", []):
            ticker = item.get("ovrs_pdno", "")
            qty = int(item.get("ovrs_cblc_qty", 0) or 0)
            if qty <= 0 or not ticker:
                continue
            avg_cost = float(item.get("pchs_avg_pric", 0) or 0)
            current = float(item.get("now_pric2", 0) or item.get("ovrs_now_pric1", 0) or 0)
            mkt_val = float(item.get("ovrs_stck_evlu_amt", 0) or qty * current)
            pnl = float(item.get("evlu_pfls_rt", 0) or 0)
            holdings.append(Holding(ticker=ticker, quantity=qty, avg_cost=avg_cost,
                                    current_price=current, market_value=mkt_val, pnl_pct=pnl))

        output2 = data.get("output2", {})
        if isinstance(output2, list) and output2:
            output2 = output2[0]
        cash_val = float(output2.get("frcr_dncl_amt_2", 0) or output2.get("frcr_evlu_amt2", 0) or 0)
        return holdings, cash_val
