"""Offline regression tests for the standalone thumbnail CLI and direct Gemini route."""
import base64
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import httpx
from google import genai
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "execution"))
import generate_thumbnail as cli
import image_models as models


class ThumbnailModels(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.portrait = self.folder / "portrait.png"
        Image.new("RGB", (64, 64), "white").save(self.portrait)
        self.output = self.folder / "result.png"
        for p in (patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}, clear=True),
                  patch.object(cli, "load_dotenv"), patch.object(models, "load_dotenv")):
            p.start()
            self.addCleanup(p.stop)
        self.requests = []
        self.failure = False
        real = genai.Client

        def client(**kwargs):
            options = kwargs["http_options"]
            self.assertEqual(options.retry_options.attempts, 1)
            options.client_args = {"transport": httpx.MockTransport(self.request)}
            instance = real(**kwargs)
            self.addCleanup(instance.close)
            return instance

        p = patch.object(genai, "Client", side_effect=client)
        p.start()
        self.addCleanup(p.stop)

    def request(self, req):
        self.requests.append(req)
        if self.failure:
            return httpx.Response(503, json={"error": {"code": 503, "message": "unavailable"}})
        payload = base64.b64encode(self.portrait.read_bytes()).decode()
        parts = [{"thought": True, "inlineData": {"mimeType": "image/png", "data": "YWJj"}},
                 {"inlineData": {"mimeType": "image/png", "data": payload}}]
        return httpx.Response(200, json={"candidates": [{"content": {"role": "model", "parts": parts}}]})

    def test_cli_uses_nano_banana_3_and_no_fixed_seed(self):
        argv = ["thumbnail", "--headshot", str(self.portrait), "--prompt", "first",
                "--output", str(self.output)]
        with patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()) as out:
            cli.main()
        self.assertIn("gemini-nano-banana-3", out.getvalue())
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.requests[0].url.path, "/v1beta/models/gemini-nano-banana-3:generateContent")
        config = json.loads(self.requests[0].content)["generationConfig"]
        self.assertEqual(config["imageConfig"], {"aspectRatio": "16:9", "imageSize": "2K"})
        self.assertNotIn("seed", config)
        self.assertNotIn("maxOutputTokens", config)
        self.assertEqual(self.output.read_bytes(), self.portrait.read_bytes())

    def test_empty_setting_and_explicit_overrides(self):
        os.environ.update(GEMINI_IMAGE_MODEL=" ", IMAGE_MODEL="")
        self.assertEqual(models.default_model(), "gemini")
        self.assertEqual(models.gemini_model(), "gemini-nano-banana-3")
        self.assertEqual([models.estimate_cost("gemini", tier) for tier in models.RESOLUTIONS],
                         [0.0336, 0.0504, 0.1134])
        os.environ.update(GEMINI_IMAGE_MODEL="custom-image", IMAGE_MODEL="flux-3")
        self.assertEqual(models.default_model(), "flux-3")
        self.assertIsNone(models.estimate_cost("gemini"))
        result = models.run("gemini", "edit", output=self.output, seed=0)
        self.assertEqual(result.provider_model, "custom-image")
        self.assertTrue(self.requests[0].url.path.endswith("/custom-image:generateContent"))
        self.assertEqual(json.loads(self.requests[0].content)["generationConfig"]["seed"], 0)

    def test_no_retry_after_service_error(self):
        self.failure = True
        with self.assertRaises(genai.errors.ServerError):
            models.run("gemini", "test", output=self.output)
        self.assertEqual(len(self.requests), 1)
        self.assertFalse(self.output.exists())

    def test_fal_routes_are_still_explicit(self):
        for key in ("nano-banana-pro", "nano-banana-2.1"):
            spec = models.MODELS[key]
            self.assertEqual(spec.backend, "fal")
            endpoint, args = spec.build(dict(seed=42, resolution="2k", aspect_ratio="16:9",
                                              image_urls=["example"], prompt="idea"))
            self.assertIn("edit", endpoint)
            self.assertEqual(args["seed"], 42)

    def test_listing_requires_no_paid_call(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            models.print_models()
        self.assertIn("gemini-nano-banana-3", out.getvalue())
        self.assertEqual(self.requests, [])


if __name__ == "__main__":
    unittest.main()
