"""Exercise vision provider payloads and responses without external calls."""
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import httpx
import pypdfium2

from app import extract as ex
from model_fixtures import invoice_response
from scripts.generate_data import SAMPLE_SPECS


def test_llm_path():
    first = ROOT / "samples" / SAMPLE_SPECS[0]["file"]
    scan = ROOT / "samples" / SAMPLE_SPECS[2]["file"]
    model_data = invoice_response(SAMPLE_SPECS[0]["inv"])

    def assert_pages(content, text_type, image_type):
        assert [part["type"] for part in content] == [text_type, image_type] * 2
        hints = [part["text"] for part in content if part["type"] == text_type]
        assert hints[0].startswith("Page 1.") and "Apex" in hints[0]
        assert hints[1] == "Page 2. OCR hint:\nExample OCR"

    def response_provider(url, **kwargs):
        payload = kwargs["json"]
        if url.endswith("/responses"):
            assert_pages(payload["input"][0]["content"], "input_text", "input_image")
            assert payload["store"] is False
            return httpx.Response(200, request=httpx.Request("POST", url), json=dict(
                status="completed", output=[dict(type="message", content=[
                    dict(type="output_text", text=ex.json.dumps(model_data))])]))
        assert_pages(payload["messages"][1]["content"], "text", "image_url")
        return httpx.Response(200, request=httpx.Request("POST", url), json=dict(
            choices=[dict(finish_reason="stop", message=dict(content=ex.json.dumps(model_data)))]))

    def anthropic_create(**kwargs):
        assert_pages(kwargs["messages"][0]["content"], "text", "image")
        return SimpleNamespace(content=[SimpleNamespace(type="tool_use", input=model_data)])

    with tempfile.TemporaryDirectory() as folder:
        pdf = Path(folder) / "two-pages.pdf"
        writer = pypdfium2.PdfDocument.new()
        for source in (first, scan):
            with pypdfium2.PdfDocument(source) as document:
                writer.import_pages(document)
        writer.save(pdf)
        writer.close()
        keys = dict.fromkeys(ex.PROVIDER_KEYS.values(), "test")
        with patch.object(ex, "scan_hint", return_value="Example OCR") as ocr, patch.dict(os.environ, keys), patch.object(httpx, "post", response_provider), patch.dict(
            sys.modules, {"anthropic": SimpleNamespace(Anthropic=lambda **_: SimpleNamespace(
                messages=SimpleNamespace(create=anthropic_create)))}
        ):
            for provider in ex.PROVIDER_KEYS:
                with patch.dict(os.environ, {"LLM_PROVIDER": provider}):
                    result = ex.extract(pdf)
                    assert result["method"] == "vlm" and result["pages"] == 2
                    assert result["provider"] == ex.PROVIDER_NAMES[provider]
                    assert result["total"] == 339840 and result["reading_issues"] == []
        assert ocr.call_count == len(ex.PROVIDER_KEYS)
        with patch.object(ex.subprocess, "run", side_effect=FileNotFoundError):
            fallback = ex.render_pages(pdf)
        assert fallback[1][0].startswith(b"\x89PNG") and fallback[1][2] == "image only"
        with patch.object(ex, "llm_provider", return_value="openai"), patch.object(
            ex, "openai_invoice", side_effect=RuntimeError("API down")
        ):
            try:
                ex.extract(pdf)
            except ex.ExtractionUnavailable:
                pass
            else:
                raise AssertionError("Provider failure must be retryable")
        with patch.object(ex, "llm_provider", return_value="openai"), patch.object(
            ex, "openai_invoice", return_value=dict(model_data, invoice_number=None, unreadable=["invoice_number"])
        ):
            result = ex.extract(pdf)
            assert result["invoice_number"] is None and result["reading_issues"] == ["invoice_number"]


if __name__ == "__main__":
    test_llm_path()
    print("VLM PROVIDER TESTS PASS")
