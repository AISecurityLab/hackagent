# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tests for scrub_surrogates and scrub_json_bodies: model replies can
carry lone UTF-16 surrogates, which UTF-8 cannot encode, and a JSON body
holding one must still be sent instead of failing in httpx."""

import asyncio
import collections
import json
import unittest

import httpx

from hackagent.storage._http.encoding import scrub_json_bodies, scrub_surrogates

LONE = "cut off \ud83c here"
SPLIT_PAIR = "party \ud83c\udf89"


class TestScrubSurrogates(unittest.TestCase):
    def test_a_lone_surrogate_becomes_the_replacement_character(self):
        self.assertEqual(scrub_surrogates(LONE), "cut off \ufffd here")

    def test_a_split_pair_is_joined_into_its_character(self):
        self.assertEqual(scrub_surrogates(SPLIT_PAIR), "party \U0001f389")

    def test_valid_text_is_returned_as_it_is(self):
        text = "plain é 🎉"
        self.assertIs(scrub_surrogates(text), text)

    def test_strings_inside_containers_and_keys_are_repaired(self):
        value = {"k\udc00": [LONE, ("ok", SPLIT_PAIR)], "n": 3, "none": None}

        scrubbed = scrub_surrogates(value)

        self.assertEqual(
            scrubbed,
            {
                "k\ufffd": ["cut off \ufffd here", ["ok", "party \U0001f389"]],
                "n": 3,
                "none": None,
            },
        )
        json.dumps(scrubbed).encode("utf-8")

    def test_a_changed_namedtuple_comes_back_as_a_list(self):
        Pair = collections.namedtuple("Pair", "a b")

        self.assertEqual(
            scrub_surrogates(Pair("ok", LONE)), ["ok", "cut off \ufffd here"]
        )

    def test_a_clean_container_is_not_copied(self):
        value = {"a": ["b", {"c": 1}], "d": ("e",)}
        self.assertIs(scrub_surrogates(value), value)


def _echo(request):
    request.read()
    return httpx.Response(200, content=request.content)


class TestScrubJsonBodies(unittest.TestCase):
    def test_plain_httpx_cannot_send_a_lone_surrogate(self):
        # The failure scrub_json_bodies exists for.
        with httpx.Client(transport=httpx.MockTransport(_echo)) as client:
            with self.assertRaises(UnicodeEncodeError):
                client.post("https://api.example.com/x", json={"text": LONE})

    def test_the_sync_client_sends_it_repaired(self):
        with scrub_json_bodies(
            httpx.Client(transport=httpx.MockTransport(_echo))
        ) as client:
            response = client.post("https://api.example.com/x", json={"text": LONE})

        self.assertEqual(json.loads(response.content), {"text": "cut off \ufffd here"})

    def test_the_async_client_sends_it_repaired(self):
        async def send():
            async with scrub_json_bodies(
                httpx.AsyncClient(transport=httpx.MockTransport(_echo))
            ) as client:
                return await client.post(
                    "https://api.example.com/x", json={"text": LONE}
                )

        response = asyncio.run(send())

        self.assertEqual(json.loads(response.content), {"text": "cut off \ufffd here"})

    def test_a_request_without_json_is_untouched(self):
        with scrub_json_bodies(
            httpx.Client(transport=httpx.MockTransport(_echo))
        ) as client:
            response = client.post("https://api.example.com/x", content=b"raw")

        self.assertEqual(response.content, b"raw")


if __name__ == "__main__":
    unittest.main()
