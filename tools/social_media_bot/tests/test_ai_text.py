"""Tests for the OpenRouter post-text generator (no network access)."""

import io
import json
import os
import sys
import unittest
import urllib.error
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import ai_text  # noqa: E402


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def answering(content, recorder=None):
    """Opener returning one OpenRouter chat completion with *content*."""

    def opener(request, timeout=None):
        if recorder is not None:
            recorder.append(request)
        body = {"choices": [{"message": {"role": "assistant", "content": content}}]}
        return FakeResponse(json.dumps(body).encode("utf-8"))

    return opener


def failing(code, message=""):
    def opener(request, timeout=None):
        body = json.dumps({"error": {"message": message}}).encode("utf-8")
        raise urllib.error.HTTPError(request.full_url, code, "error", {}, io.BytesIO(body))

    return opener


class OpenRouterTextGeneratorTests(unittest.TestCase):
    def test_request_uses_the_model_key_and_topic(self):
        calls = []
        generator = ai_text.OpenRouterTextGenerator(
            "sk-or-test", opener=answering("Pagi ini ngopi dulu ☕", calls)
        )

        text = generator.generate("kopi pagi")

        self.assertEqual(text, "Pagi ini ngopi dulu ☕")
        request = calls[0]
        self.assertEqual(request.full_url, ai_text.OPENROUTER_URL)
        self.assertEqual(request.get_header("Authorization"), "Bearer sk-or-test")
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["model"], ai_text.DEFAULT_MODEL)
        self.assertIn("kopi pagi", payload["messages"][-1]["content"])

    def test_without_topic_the_time_of_day_is_used(self):
        calls = []
        generator = ai_text.OpenRouterTextGenerator(
            "k", opener=answering("Sore yang santai", calls),
            clock=lambda: datetime(2026, 12, 10, 16, 0),
        )

        generator.generate("")

        payload = json.loads(calls[0].data.decode("utf-8"))
        self.assertIn("sore", payload["messages"][-1]["content"])

    def test_quotes_and_labels_are_stripped(self):
        generator = ai_text.OpenRouterTextGenerator("k", opener=answering('Status: "Halo semua!"'))

        self.assertEqual(generator.generate("halo"), "Halo semua!")

    def test_long_answers_are_cut_on_a_sentence(self):
        long = ("Kalimat pendek yang cukup panjang. " * 40).strip()
        generator = ai_text.OpenRouterTextGenerator("k", opener=answering(long))

        text = generator.generate("x")

        self.assertLessEqual(len(text), ai_text.MAX_POST_CHARS)
        self.assertTrue(text.endswith("."))

    def test_empty_first_answer_is_retried_once(self):
        answers = iter([None, "Malam yang tenang 🌙"])
        calls = []

        def opener(request, timeout=None):
            calls.append(request)
            body = {"choices": [{"message": {"content": next(answers)}}]}
            return FakeResponse(json.dumps(body).encode("utf-8"))

        generator = ai_text.OpenRouterTextGenerator("k", opener=opener)

        self.assertEqual(generator.generate(""), "Malam yang tenang 🌙")
        self.assertEqual(len(calls), 2)

    def test_request_leaves_room_for_reasoning_models(self):
        calls = []
        generator = ai_text.OpenRouterTextGenerator("k", opener=answering("ok", calls))

        generator.generate("x")

        payload = json.loads(calls[0].data.decode("utf-8"))
        self.assertGreaterEqual(payload["max_tokens"], 1000)
        self.assertEqual(payload["reasoning"], {"effort": "low", "exclude": True})

    def test_rate_limited_main_model_falls_back_to_the_router(self):
        models = []

        def opener(request, timeout=None):
            payload = json.loads(request.data.decode("utf-8"))
            models.append(payload["model"])
            if payload["model"] == ai_text.DEFAULT_MODEL:
                raise urllib.error.HTTPError(request.full_url, 429, "busy", {}, io.BytesIO(b"{}"))
            body = {"choices": [{"message": {"content": "Teks dari router"}}]}
            return FakeResponse(json.dumps(body).encode("utf-8"))

        generator = ai_text.OpenRouterTextGenerator("k", opener=opener)

        self.assertEqual(generator.generate("x"), "Teks dari router")
        self.assertEqual(models, [ai_text.DEFAULT_MODEL, ai_text.FALLBACK_MODEL])
        self.assertEqual(generator.last_model, ai_text.FALLBACK_MODEL)

    def test_rejected_key_does_not_try_the_fallback(self):
        models = []

        def opener(request, timeout=None):
            models.append(json.loads(request.data.decode("utf-8"))["model"])
            raise urllib.error.HTTPError(request.full_url, 401, "no", {}, io.BytesIO(b"{}"))

        generator = ai_text.OpenRouterTextGenerator("k", opener=opener)

        with self.assertRaises(ai_text.AiTextError):
            generator.generate("x")
        self.assertEqual(models, [ai_text.DEFAULT_MODEL])

    def test_default_model_is_gemma(self):
        self.assertEqual(ai_text.DEFAULT_MODEL, "google/gemma-4-31b-it:free")
        generator = ai_text.OpenRouterTextGenerator("k", opener=answering("ok"))
        generator.generate("x")
        self.assertEqual(generator.last_model, "google/gemma-4-31b-it:free")

    def test_empty_answer_is_an_error(self):
        generator = ai_text.OpenRouterTextGenerator("k", opener=answering(None))

        with self.assertRaises(ai_text.AiTextError):
            generator.generate("x")

    def test_known_http_errors_get_clear_messages(self):
        cases = {401: "API key", 404: "model", 429: "rate-limited"}
        for code, phrase in cases.items():
            generator = ai_text.OpenRouterTextGenerator(
                "k", opener=failing(code, "detail"), fallback_model=None
            )
            with self.subTest(code=code):
                with self.assertRaises(ai_text.AiTextError) as ctx:
                    generator.generate("x")
                self.assertIn(phrase, str(ctx.exception))
                self.assertIn("detail", str(ctx.exception))

    def test_the_key_is_never_shown_in_repr(self):
        generator = ai_text.OpenRouterTextGenerator("sk-or-secret", opener=answering("x"))

        self.assertNotIn("sk-or-secret", repr(generator))

    def test_from_env_needs_the_key_and_reads_the_model(self):
        missing = Path("/nonexistent/openrouter.key")
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(ai_text.from_env(key_file=missing))
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "k", "OPENROUTER_MODEL": "a/b:free"}, clear=True):
            self.assertEqual(ai_text.from_env().model, "a/b:free")
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "k"}, clear=True):
            self.assertEqual(ai_text.from_env().model, ai_text.DEFAULT_MODEL)
            self.assertEqual(ai_text.from_env("x/y:free").model, "x/y:free")


class AlternativesTests(unittest.TestCase):
    def test_three_versions_come_from_one_request(self):
        calls = []
        generator = ai_text.OpenRouterTextGenerator(
            "k",
            opener=answering("1. Pagi cerah\n---\n2. Kopi dulu\n---\n3. Hujan lagi", calls),
        )

        texts = generator.generate_many("pagi", 3)

        self.assertEqual(texts, ["Pagi cerah", "Kopi dulu", "Hujan lagi"])
        self.assertEqual(len(calls), 1)
        payload = json.loads(calls[0].data.decode("utf-8"))
        self.assertIn("3 versi", payload["messages"][-1]["content"])
        self.assertEqual(generator.last_model, ai_text.DEFAULT_MODEL)

    def test_fewer_versions_are_returned_instead_of_failing(self):
        generator = ai_text.OpenRouterTextGenerator("k", opener=answering("Cuma satu"))

        self.assertEqual(generator.generate_many("x", 3), ["Cuma satu"])

    def test_extra_versions_are_cut_and_duplicates_dropped(self):
        generator = ai_text.OpenRouterTextGenerator(
            "k", opener=answering("A\n---\nA\n---\nB\n---\nC\n---\nD")
        )

        self.assertEqual(generator.generate_many("x", 3), ["A", "B", "C"])

    def test_rewrites_keep_paragraphs_and_skip_the_original(self):
        calls = []
        original = "Promo kopi Rp15.000\n\nCek wa.me/62812"
        generator = ai_text.OpenRouterTextGenerator(
            "k",
            opener=answering(
                f"Kopi promo Rp15.000\n\nHubungi wa.me/62812\n---\n{original}\n---\nDiskon kopi Rp15.000, wa.me/62812",
                calls,
            ),
        )

        texts = generator.rewrite_many(original, 3)

        self.assertEqual(
            texts,
            ["Kopi promo Rp15.000\n\nHubungi wa.me/62812", "Diskon kopi Rp15.000, wa.me/62812"],
        )
        payload = json.loads(calls[0].data.decode("utf-8"))
        self.assertIn(original, payload["messages"][-1]["content"])
        self.assertIn("tautan", payload["messages"][0]["content"])

    def test_long_texts_are_not_cut_when_reworded(self):
        long_text = "Kalimat panjang sekali. " * 40
        generator = ai_text.OpenRouterTextGenerator(
            "k", opener=answering(long_text.replace("sekali", "banget"))
        )
        [text] = generator.rewrite_many(long_text, 1)
        self.assertGreater(len(text), ai_text.MAX_POST_CHARS)

    def test_rewrite_rejects_empty_and_huge_texts(self):
        generator = ai_text.OpenRouterTextGenerator("k", opener=answering("x"))
        with self.assertRaises(ValueError):
            generator.rewrite_many("  ", 2)
        with self.assertRaises(ai_text.AiTextError):
            generator.rewrite_many("a" * (ai_text.MAX_REWRITE_CHARS + 1), 2)


class KeyFileTests(unittest.TestCase):
    def setUp(self):
        import tempfile

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.key_file = Path(self.tmp.name) / "openrouter.key"

    def test_key_is_read_from_the_file_when_the_env_is_empty(self):
        self.key_file.write_text("# my OpenRouter key\n\nsk-or-from-file\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {}, clear=True):
            generator = ai_text.from_env(key_file=self.key_file)

        self.assertIsNotNone(generator)
        self.assertEqual(generator._api_key, "sk-or-from-file")
        self.assertEqual(generator.key_source, "openrouter.key")

    def test_environment_variable_wins_over_the_file(self):
        self.key_file.write_text("sk-or-from-file", encoding="utf-8")
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "sk-or-from-env"}, clear=True):
            generator = ai_text.from_env(key_file=self.key_file)

        self.assertEqual(generator._api_key, "sk-or-from-env")
        self.assertEqual(generator.key_source, "OPENROUTER_API_KEY")

    def test_missing_or_empty_file_means_no_generator(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(ai_text.from_env(key_file=self.key_file))
            self.key_file.write_text("# only a comment\n", encoding="utf-8")
            self.assertIsNone(ai_text.from_env(key_file=self.key_file))


if __name__ == "__main__":
    unittest.main()
