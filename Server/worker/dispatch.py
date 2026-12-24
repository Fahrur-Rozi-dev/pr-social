from __future__ import annotations

from typing import Any

import requests


class DispatchClient:
    """Client for the Next.js dashboard worker API.

    The dashboard owns jobs and account tokens. This worker only claims one
    job at a time, executes it with the browser, and reports the result.
    """

    def __init__(self, base_url: str, worker_token: str, worker_id: str, timeout: int = 30) -> None:
        self._base_url = base_url.rstrip("/")
        self._worker_id = worker_id
        self._timeout = timeout
        self._session = requests.Session()
        self._session.headers.update(
            {
                "Content-Type": "application/json",
                "X-Worker-Token": worker_token,
            }
        )

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        try:
            response = self._session.post(
                f"{self._base_url}{path}", json=body, timeout=self._timeout
            )
        except requests.RequestException as exc:
            return {"error": f"request_failed: {exc}"}
        try:
            data = response.json()
        except ValueError:
            return {"error": f"http_{response.status_code}"}
        return data if isinstance(data, dict) else {"error": "invalid_response"}

    def heartbeat(self, **fields: Any) -> dict[str, Any]:
        payload = {"worker_id": self._worker_id, **fields}
        return self._post("/api/worker/heartbeat", payload)

    def event(self, message: str, level: str = "info", job_id: int | None = None,
              account_id: int | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "worker_id": self._worker_id,
            "level": level,
            "message": message,
        }
        if job_id is not None:
            payload["job_id"] = job_id
        if account_id is not None:
            payload["account_id"] = account_id
        return self._post("/api/worker/event", payload)

    def next_job(self) -> dict[str, Any] | None:
        data = self._post("/api/worker/next-job", {"worker_id": self._worker_id})
        job = data.get("job")
        return job if isinstance(job, dict) else None

    def result(self, job_id: int, order_id: Any, result: str, detail: str | None = None,
               url: str = "", action: str = "", reward: Any = None,
               retryable: bool | None = None, retry_after: int | None = None) -> dict[str, Any]:
        return self._post(
            "/api/worker/result",
            {
                "worker_id": self._worker_id,
                "job_id": job_id,
                "order_id": str(order_id),
                "result": result,
                "detail": detail,
                "url": url,
                "action": action,
                "reward": reward,
                "retryable": retryable,
                "retry_after": retry_after,
            },
        )
