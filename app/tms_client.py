import os
import threading
import time
from urllib.parse import quote

import httpx
from dotenv import load_dotenv


class TMSAPIError(RuntimeError):
    """Raised when the TMS request fails."""


class TMSClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        min_request_interval: float = 2.1,
        max_attempts: int = 4,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.min_request_interval = min_request_interval
        self.max_attempts = max_attempts
        self._last_request_at = 0.0
        self._rate_lock = threading.Lock()
        self._http = httpx.Client(timeout=20.0)

    @classmethod
    def from_env(cls):
        load_dotenv()
        base_url = os.getenv("TMS_BASE_URL")
        api_key = os.getenv("TMS_API_KEY")

        if not base_url or not api_key:
            raise TMSAPIError("TMS_BASE_URL and TMS_API_KEY must be set in .env")

        return cls(base_url=base_url, api_key=api_key)

    def close(self):
        self._http.close()

    def _wait_for_rate_limit(self):
        # The sandbox allows 30 requests per minute per key.
        with self._rate_lock:
            elapsed = time.monotonic() - self._last_request_at
            wait_for = self.min_request_interval - elapsed
            if wait_for > 0:
                time.sleep(wait_for)
            self._last_request_at = time.monotonic()

    @staticmethod
    def _backoff_seconds(attempt: int) -> float:
        return min(8.0, 0.5 * (2 ** (attempt - 1)))

    def _request(
        self,
        method: str,
        path: str,
        *,
        params=None,
        payload=None,
        idempotency_key=None,
    ):
        method = method.upper()

        if method in {"POST", "PUT", "PATCH", "DELETE"} and not idempotency_key:
            raise ValueError("TMS writes require an Idempotency-Key")

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json",
        }
        if payload is not None:
            headers["Content-Type"] = "application/json"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key

        url = f"{self.base_url}{path}"

        for attempt in range(1, self.max_attempts + 1):
            self._wait_for_rate_limit()

            try:
                response = self._http.request(
                    method,
                    url,
                    params=params,
                    json=payload,
                    headers=headers,
                )
            except httpx.RequestError as exc:
                if attempt == self.max_attempts:
                    raise TMSAPIError(
                        f"TMS request failed after {attempt} attempts: {method} {path}"
                    ) from exc
                time.sleep(self._backoff_seconds(attempt))
                continue

            if response.status_code == 429 or 500 <= response.status_code <= 599:
                if attempt == self.max_attempts:
                    raise TMSAPIError(
                        f"TMS returned HTTP {response.status_code}: {method} {path}"
                    )

                retry_after = response.headers.get("Retry-After")
                try:
                    delay = float(retry_after) if retry_after else 0.0
                except ValueError:
                    delay = 0.0

                time.sleep(max(delay, self._backoff_seconds(attempt)))
                continue

            if not response.is_success:
                raise TMSAPIError(
                    f"TMS returned HTTP {response.status_code}: {method} {path}"
                )

            if not response.content:
                return {}

            try:
                return response.json()
            except ValueError as exc:
                raise TMSAPIError(
                    f"TMS returned invalid JSON: {method} {path}"
                ) from exc

        raise TMSAPIError(f"TMS request exhausted retries: {method} {path}")

    def get_open_ndrs(self, per_page: int = 50):
        """Fetch every open NDR page and return the records in one list."""
        records = []
        page = 1

        while page is not None:
            result = self._request(
                "GET",
                "/v1/ndr",
                params={
                    "status": "open",
                    "page": page,
                    "per_page": per_page,
                },
            )
            records.extend(result.get("data", []))
            page = result.get("next_page")

        return records

    def get_shipment(self, awb: str):
        return self._request(
            "GET",
            f"/v1/shipments/{quote(awb, safe='')}",
        )

    def check_pincode(self, pincode: str):
        return self._request(
            "GET",
            f"/v1/pincodes/{quote(pincode, safe='')}",
        )

    def schedule_reattempt(
        self,
        awb: str,
        date: str,
        slot: str,
        note: str,
        idempotency_key: str,
    ):
        return self._request(
            "POST",
            f"/v1/shipments/{quote(awb, safe='')}/reattempt",
            payload={"date": date, "slot": slot, "note": note},
            idempotency_key=idempotency_key,
        )

    def update_address(
        self,
        awb: str,
        line1: str,
        landmark: str,
        city: str,
        pincode: str,
        idempotency_key: str,
    ):
        return self._request(
            "POST",
            f"/v1/shipments/{quote(awb, safe='')}/address",
            payload={
                "line1": line1,
                "landmark": landmark,
                "city": city,
                "pincode": pincode,
            },
            idempotency_key=idempotency_key,
        )

    def switch_to_prepaid(self, awb: str, idempotency_key: str):
        return self._request(
            "POST",
            f"/v1/shipments/{quote(awb, safe='')}/payment-mode",
            payload={"mode": "prepaid"},
            idempotency_key=idempotency_key,
        )

    def mark_rto(self, awb: str, reason: str, idempotency_key: str):
        return self._request(
            "POST",
            f"/v1/shipments/{quote(awb, safe='')}/rto",
            payload={"reason": reason},
            idempotency_key=idempotency_key,
        )

    def opt_out(self, awb: str, idempotency_key: str):
        return self._request(
            "POST",
            f"/v1/shipments/{quote(awb, safe='')}/opt-out",
            payload={},
            idempotency_key=idempotency_key,
        )
