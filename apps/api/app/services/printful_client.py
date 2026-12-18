from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

import httpx

from app.config import settings


class PrintfulError(RuntimeError):
    pass


class PrintfulClient:
    BASE_URL = "https://api.printful.com"

    def __init__(self) -> None:
        self._client = httpx.Client(timeout=30.0)

    def close(self) -> None:
        self._client.close()

    def create_order(
        self,
        *,
        external_id: str,
        recipient: dict[str, Any],
        variant_id: int,
        shipping: str | None = None,
        file_url: str | None = None,
        file_data: bytes | None = None,
        filename: str | None = None,
        confirm: bool,
    ) -> dict[str, Any]:
        if settings.print_provider == "fake_printful":
            return {
                "id": f"fakepf_{external_id}",
                "status": "submitted" if confirm else "draft",
                "recipient": recipient,
            }
        file_ref = self._file_ref(file_url=file_url, file_data=file_data, filename=filename)
        payload = {
            "external_id": external_id,
            "recipient": recipient,
            "items": [
                {
                    "variant_id": variant_id,
                    "quantity": 1,
                    "files": [file_ref],
                }
            ],
            "confirm": False,
        }
        if shipping:
            payload["shipping"] = shipping
        response = self._client.post(self._url("/orders"), headers=self._headers(), json=payload)
        try:
            data = self._decode_response(response)
        except PrintfulError as exc:
            if not self._is_duplicate_external_id_error(exc):
                raise
            result = self.get_order_by_external_id(external_id)
            if not result.get("id"):
                raise
            if confirm and settings.printful_confirm_orders:
                self.confirm_order(str(result["id"]))
                result["status"] = "submitted"
            return result
        result = data.get("result") or {}
        if not isinstance(result, dict) or not result.get("id"):
            raise PrintfulError("Printful order creation did not return an order id.")
        if confirm and settings.printful_confirm_orders:
            self.confirm_order(str(result["id"]))
            result["status"] = "submitted"
        return result

    def shipping_rates(
        self,
        *,
        recipient: dict[str, Any],
        variant_id: int,
        currency: str = "USD",
    ) -> list[dict[str, Any]]:
        if settings.print_provider == "fake_printful":
            today = datetime.now(UTC).date()
            return [
                {
                    "id": "STANDARD",
                    "shipping": "STANDARD",
                    "name": "Flat Rate",
                    "shipping_method_name": "Flat Rate",
                    "rate": "4.99",
                    "currency": currency,
                    "min_delivery_days": 5,
                    "max_delivery_days": 7,
                    "min_delivery_date": (today + timedelta(days=6)).isoformat(),
                    "max_delivery_date": (today + timedelta(days=8)).isoformat(),
                },
                {
                    "id": "STANDARD_CO2_OFFSET",
                    "shipping": "STANDARD_CO2_OFFSET",
                    "name": "Standard rate with CO2 offsetting",
                    "shipping_method_name": "Standard rate with CO2 offsetting",
                    "rate": "5.08",
                    "currency": currency,
                    "min_delivery_days": 5,
                    "max_delivery_days": 7,
                    "min_delivery_date": (today + timedelta(days=6)).isoformat(),
                    "max_delivery_date": (today + timedelta(days=8)).isoformat(),
                },
            ]
        payload = {
            "recipient": recipient,
            "items": [{"variant_id": variant_id, "quantity": 1}],
            "currency": currency,
        }
        response = self._client.post(self._url("/shipping/rates"), headers=self._headers(), json=payload)
        decoded = self._decode_response(response)
        rates = decoded.get("result") or decoded.get("data") or []
        if not isinstance(rates, list):
            raise PrintfulError("Printful shipping rates returned an unexpected payload.")
        return [rate for rate in rates if isinstance(rate, dict)]

    @staticmethod
    def amount_to_cents(amount: Any) -> int:
        try:
            return int((Decimal(str(amount)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        except (InvalidOperation, ValueError) as exc:
            raise PrintfulError("Printful shipping rate amount was invalid.") from exc

    def upload_file(self, *, filename: str, data: bytes) -> dict[str, Any]:
        if settings.print_provider == "fake_printful":
            return {"id": f"fake-file-{filename}", "filename": filename}
        payload = {
            "type": "default",
            "filename": filename,
            "visible": False,
            "data": base64.b64encode(data).decode("ascii"),
        }
        response = self._client.post(self._url("/files"), headers=self._headers(), json=payload)
        decoded = self._decode_response(response)
        result = decoded.get("result") or {}
        if not isinstance(result, dict) or not result.get("id"):
            raise PrintfulError("Printful file upload did not return a file id.")
        return result

    def confirm_order(self, provider_order_id: str) -> dict[str, Any]:
        if settings.print_provider == "fake_printful":
            return {"id": provider_order_id, "status": "submitted"}
        response = self._client.post(
            self._url(f"/orders/{provider_order_id}/confirm"),
            headers=self._headers(),
        )
        data = self._decode_response(response)
        return data.get("result") or {}

    def get_order(self, provider_order_id: str) -> dict[str, Any]:
        if settings.print_provider == "fake_printful":
            return {"id": provider_order_id, "status": "draft"}
        response = self._client.get(self._url(f"/orders/{provider_order_id}"), headers=self._headers())
        data = self._decode_response(response)
        result = data.get("result") or {}
        if not isinstance(result, dict):
            raise PrintfulError("Printful order lookup returned an unexpected payload.")
        return result

    def get_order_by_external_id(self, external_id: str) -> dict[str, Any]:
        return self.get_order(f"@{external_id}")

    def _headers(self) -> dict[str, str]:
        if not settings.printful_api_key:
            raise PrintfulError("Printful API key is not configured.")
        headers = {
            "Authorization": f"Bearer {settings.printful_api_key}",
            "Content-Type": "application/json",
        }
        if settings.printful_store_id:
            headers["X-PF-Store-Id"] = settings.printful_store_id
        return headers

    def _file_ref(
        self,
        *,
        file_url: str | None,
        file_data: bytes | None,
        filename: str | None,
    ) -> dict[str, Any]:
        if file_data is not None:
            uploaded = self.upload_file(filename=filename or "dog-portrait-print.jpg", data=file_data)
            return {"type": "default", "id": uploaded["id"]}
        if file_url:
            return {"type": "default", "url": file_url}
        raise PrintfulError("Printful order creation requires a print file.")

    @staticmethod
    def _url(path: str) -> str:
        return f"{PrintfulClient.BASE_URL}{path}"

    @staticmethod
    def _decode_response(response: httpx.Response) -> dict[str, Any]:
        try:
            payload = response.json()
        except ValueError as exc:
            raise PrintfulError("Printful returned a non-JSON response.") from exc
        if response.is_error:
            error = payload.get("error") or {}
            message = error.get("message") or payload.get("message") or response.text
            raise PrintfulError(f"Printful API error: {message}")
        return payload

    @staticmethod
    def _is_duplicate_external_id_error(exc: PrintfulError) -> bool:
        message = str(exc).lower()
        return "external id" in message and "already exists" in message
