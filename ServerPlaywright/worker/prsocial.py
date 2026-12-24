from __future__ import annotations

from typing import Any

import requests

API_BASE = "https://api.pr.social/api/v1"


class PrSocialClient:
    """Small Worker API client. It mirrors the response shapes already proven
    by the desktop app, including single-mode ``{"response": {"id": ...}}``."""

    def __init__(self, token: str, timeout: int = 30) -> None:
        self._token = token
        self._timeout = timeout
        self._session = requests.Session()
        self._session.headers.update({"Content-Type": "application/json"})

    def call(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        query = {"api_token": self._token}
        if params:
            query.update(params)
        try:
            response = self._session.request(
                method, f"{API_BASE}{path}", params=query, json=body, timeout=self._timeout
            )
        except requests.RequestException as exc:
            return {"error": f"request_failed: {exc}"}
        try:
            data = response.json()
        except ValueError:
            return {"error": f"http_{response.status_code}"}
        return data if isinstance(data, dict) else {"error": "invalid_response"}

    def accounts(self) -> list[dict[str, Any]]:
        data = self.call("GET", "/accounts", {"page": 1, "limit": 25})
        accounts = data.get("accounts")
        return accounts if isinstance(accounts, list) else []

    def limits(self, ig_username: str) -> dict[str, Any]:
        return self.call("GET", "/accounts/limits", {"usernames": ig_username})

    def services(self) -> list[dict[str, Any]]:
        data = self.call("GET", "/services")
        services = data.get("services")
        return services if isinstance(services, list) else []

    def get_order_single(self, service_id: int, ig_username: str) -> dict[str, Any] | None:
        data = self.call(
            "GET",
            "/getOrder",
            {"service_id": service_id, "account_identity": ig_username},
        )
        candidate = data.get("order") or data.get("response") or data
        if isinstance(candidate, dict) and (candidate.get("order_id") or candidate.get("id")):
            order = dict(candidate)
            order["order_id"] = order.get("order_id") or order.get("id")
            order.setdefault("account", ig_username)
            order.setdefault("requested_account", ig_username)
            return order
        return None

    def check(self, order_id: Any, ig_username: str) -> dict[str, Any]:
        return self.call(
            "GET",
            "/check",
            {"order_id": order_id, "account_identity": ig_username},
        )

    def ignore(self, order_id: Any, ig_username: str) -> dict[str, Any]:
        # The live API expects GET here; POST returned 404 during testing.
        return self.call(
            "GET",
            "/ignore",
            {"order_id": order_id, "account_identity": ig_username},
        )
