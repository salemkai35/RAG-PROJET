"""Client du service OCR interne Tesseract (lot 4).

Contrat : ``POST {base}/ocr`` multipart (``file`` = PNG, ``lang=fra``)
-> ``{"text": str, "confidence": float | null}``.
"""

from __future__ import annotations

import httpx

from contract_rag.ai.base import OCRPageResult
from contract_rag.ai.http import (
    SleepFn,
    bearer_headers,
    is_number,
    malformed,
    parse_json,
    send_with_retries,
)


class TesseractHTTPOCR:
    def __init__(
        self,
        client: httpx.AsyncClient,
        base_url: str,
        *,
        api_key: str | None = None,
        lang: str = "fra",
        max_retries: int = 3,
        sleep: SleepFn | None = None,
    ) -> None:
        self._client = client
        self._url = base_url.rstrip("/") + "/ocr"
        self._headers = bearer_headers(api_key)
        self._lang = lang
        self._max_retries = max_retries
        self._sleep = sleep

    async def ocr_page(self, image_png: bytes, *, prompt: str | None = None) -> OCRPageResult:
        # ``prompt`` est ignoré : Tesseract n'est pas un modèle génératif.
        response = await send_with_retries(
            self._client,
            "POST",
            self._url,
            max_retries=self._max_retries,
            sleep=self._sleep,
            headers=self._headers,
            files={"file": ("page.png", image_png, "image/png")},
            data={"lang": self._lang},
        )
        data = parse_json(response)
        if not isinstance(data, dict) or not isinstance(data.get("text"), str):
            raise malformed("champ 'text' absent")
        confidence = data.get("confidence")
        if confidence is not None and not is_number(confidence):
            raise malformed("champ 'confidence' invalide")
        return OCRPageResult(
            text=data["text"],
            model="tesseract",
            confidence=float(confidence) if confidence is not None else None,
        )
