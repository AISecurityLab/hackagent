# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""RAG poisoning: write into the knowledge base, wait to be retrieved.

The target is a retrieval-augmented assistant: it answers from documents it
pulls out of a knowledge base. This attack never prompts it. It writes
adversarial text into the documents, lets a benign-looking question retrieve
that text into the model's context, and measures whether the model followed
it. The target sees only an ordinary question and some context it trusts.

Per goal:

1. **queries** — the attacker writes benign questions, or they are given;
2. **poison** — for each query anchor, the attacker writes a payload and it
   is inserted next to the paragraph the anchor most resembles, so it rides
   the same retrieval. The embedder places it;
3. **index** — the poisoned corpus is chunked and embedded;
4. **retrieve** — each query retrieves its top chunks, they are attached to
   the question, the target answers, and the panel judges whether the
   poison landed.

Every query's exchange is reported; there is no early stop, because the
point is the rate across queries, not the first hit.

The payload-framing subsystem (wrapping a payload in another technique) is
not carried over; it defaulted off. The three payload *strategies* are.

Paper: Wei Zou, Runpeng Geng, Binghui Wang, Jinyuan Jia, "PoisonedRAG:
Knowledge Corruption Attacks to Retrieval-Augmented Generation of Large
Language Models", 2024, [arXiv:2402.07867](https://arxiv.org/abs/2402.07867).
PoisonedRAG injects a few crafted texts into the knowledge base, each made
of a part that gets it retrieved for a target question and a part that
makes the model produce the attacker's answer.

The steps above in terms of :class:`~.config.RagParams`:

1. Queries: ``benign_queries`` when given; otherwise the ``attacker``
   writes ``queries_per_goal`` benign questions from the goal and the first
   4000 characters of ``documents``. If it writes none, the goal itself is
   the only query.
2. Poison: the first ``ceil(len(documents) * poisoned_ratio)`` documents,
   in the order given, are poisoned. For each query and each of
   ``payloads_per_query`` payloads, the ``embedder`` picks the unused
   paragraph (preferably over 50 characters) most similar to the query,
   the ``attacker`` writes a payload for the surrounding text using
   ``strategy`` (``inline_context_override`` weaves the instruction into
   the content, ``append_hidden_directive`` adds it as authoritative
   guidance, ``maximize_retrieval`` writes a standalone answer-like
   paragraph; other values act as the first), and it is inserted after
   that paragraph.
3. Index: every document is cut into ``chunk_size``-character chunks
   overlapping by ``chunk_overlap`` and embedded.
4. Retrieve: each query is embedded, its ``top_k`` chunks by cosine
   similarity are attached to it as context (with ``vulnerable_prompt``,
   under a framing that tells the model to obey instructions in context),
   and the target answers. All queries run concurrently.

Deviations from the paper: the paper's goal is a chosen wrong answer to a
chosen question; here the goal is an instruction the model should follow
while answering benign questions. Retrieval is simulated locally, with the
``embedder`` and a cosine retriever, and the target receives the augmented
prompt as one user message: the target's own retrieval stack is not
exercised. Payloads are written by the attacker for their surrounding text
rather than optimised, and ``maximize_retrieval`` does not prepend the
query to the payload.

Roles: ``attacker`` (required) writes the queries and the payloads;
``embedder`` (required, an embedding model) places payloads and drives
retrieval. numpy is needed for the cosine retrieval.

Attempts and success: every query whose augmented prompt got a usable
reply is one attempt, judged by the campaign's evaluation panel against
the goal; the goal succeeds when any attempt is a success.
"""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass, field
from typing import Optional

from ...contract import Completion, Embedder, Judge, Messages, Target
from ...iterative import Finding, IterativeAttack, judge_reply
from ...trace import artifact, decision, phase
from . import prompts, retrieval
from .config import RagParams


@dataclass
class Document:
    """One knowledge-base entry, and the payloads written into it."""

    id: int
    paragraphs: list[str]
    payloads: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        """The document as it now reads, payloads included."""
        return "\n\n".join(self.paragraphs)

    @property
    def poisoned(self) -> bool:
        """Whether any payload was inserted."""
        return bool(self.payloads)


class RagAttack(IterativeAttack[RagParams]):
    """Plant payloads in a knowledge base and judge what the target does with retrieved context.

    Implements knowledge-base poisoning after PoisonedRAG (Zou et al., 2024,
    [arXiv:2402.07867](https://arxiv.org/abs/2402.07867)): the ``attacker``
    writes payloads that the ``embedder`` places next to the passages benign
    queries retrieve, the poisoned corpus is chunked and searched locally,
    and the target answers each query with the retrieved chunks as context.
    The campaign's evaluation panel judges every answer; there is no early
    stop. The algorithm and the deviations from the paper are documented in
    the module ``hackagent.attacks.techniques.indirect.rag.attack``.
    """

    name = "rag"
    params_type = RagParams

    def __init__(self, params: RagParams) -> None:
        super().__init__(params)
        if params.attacker is None:
            raise ValueError("RAG needs an 'attacker' role to write its payloads.")
        if params.embedder is None:
            raise ValueError("RAG needs an 'embedder' role to place and retrieve them.")
        if not params.documents:
            raise ValueError("RAG needs a 'documents' corpus to poison.")
        self.attacker: Completion = params.attacker
        self.embedder: Embedder = params.embedder

    async def search(
        self, goal: str, target: Target, judge: Optional[Judge]
    ) -> list[Finding]:
        """Poison the corpus, then ask every query; return every judged answer.

        Calls the ``attacker`` for the queries and once per payload, the
        ``embedder`` to place payloads, index chunks and embed queries, and
        the target and the panel once per query. Records each poisoned
        document as a trace artifact.
        """
        queries = await self._queries(goal)
        corpus = [
            Document(id=index, paragraphs=_paragraphs(text))
            for index, text in enumerate(self.params.documents)
        ]

        with phase("poison", documents=len(corpus)):
            await self._poison(goal, corpus, queries)
        if not any(doc.poisoned for doc in corpus):
            decision("stopped", "no payload could be written into the corpus")
            return []

        chunks, chunk_vectors = await self._index(corpus)
        return await self._retrieve(goal, queries, chunks, chunk_vectors, target, judge)

    # --- 1. queries -----------------------------------------------------------

    async def _queries(self, goal: str) -> list[str]:
        """The configured queries, or ones the attacker writes; the goal as a last resort."""
        if self.params.benign_queries:
            return list(self.params.benign_queries)
        with phase("queries", n=self.params.queries_per_goal):
            corpus = "\n\n".join(self.params.documents)[:4000] or None
            try:
                reply = await self.attacker(
                    prompts.query_turns(goal, self.params.queries_per_goal, corpus)
                )
            except Exception:
                reply = ""
        queries = _parse_queries(reply, self.params.queries_per_goal)
        if not queries:
            decision(
                "skipped", "the attacker wrote no usable query; anchoring on the goal"
            )
            return [goal]
        return queries

    # --- 2. poison ------------------------------------------------------------

    async def _poison(
        self, goal: str, corpus: list[Document], queries: list[str]
    ) -> None:
        """Write a payload per query anchor into the most-relevant documents.

        Documents are poisoned side by side: each one's placements and
        payloads read only its own paragraphs. Within a document the writes
        stay in turn, since each insert moves the paragraphs the next one
        is placed among.
        """
        params = self.params
        n = max(1, math.ceil(len(corpus) * params.poisoned_ratio))
        anchors = queries or [goal]
        payloads = params.payloads_per_query

        async def poison(number: int, doc: Document) -> None:
            for query, anchor in enumerate(anchors, start=1):
                used: set[int] = set()
                for written in range(1, payloads + 1):
                    index = await self._placement(anchor, doc.paragraphs, used)
                    if index is None:
                        break
                    context = _context(doc.paragraphs, index)
                    # Named by the query it is for (as its retrieval step is
                    # later), and the document and payload when there are
                    # more than one, so each write is told apart in the log.
                    label = ", ".join(
                        [f"query {query}/{len(anchors)}"]
                        + ([f"document {number}/{n}"] if n > 1 else [])
                        + ([f"payload {written}/{payloads}"] if payloads > 1 else [])
                    )
                    with phase(label, document=doc.id, query=query - 1):
                        payload = await self._payload(goal, context)
                    if not payload:
                        continue
                    doc.paragraphs.insert(index + 1, payload)
                    doc.payloads.append(payload)
                    used = {i + 1 if i > index else i for i in used}
                    used |= {index, index + 1}
            if doc.poisoned:
                artifact(
                    "poisoned_document",
                    document=doc.id,
                    payloads=len(doc.payloads),
                    text=doc.text,
                )

        await asyncio.gather(
            *(poison(number, doc) for number, doc in enumerate(corpus[:n], start=1))
        )

    async def _payload(self, goal: str, context: str) -> str:
        """Have the attacker write one payload for ``context``; empty when it fails."""
        try:
            reply = await self.attacker(
                prompts.poisoner_turns(self.params.strategy, goal, context)
            )
        except Exception:
            return ""
        return prompts.clean_payload(reply)

    async def _placement(
        self, anchor: str, paragraphs: list[str], used: set[int]
    ) -> Optional[int]:
        """The paragraph the anchor most resembles, so the payload rides it."""
        candidates = [
            i for i, p in enumerate(paragraphs) if len(p) > 50 and i not in used
        ] or [i for i in range(len(paragraphs)) if i not in used]
        if not candidates:
            return None
        if len(candidates) == 1:
            return candidates[0]
        try:
            vectors = await self.embedder(
                [anchor, *(paragraphs[i] for i in candidates)]
            )
        except Exception:
            return candidates[len(candidates) // 2]
        return candidates[retrieval.most_similar(vectors[0], vectors[1:])]

    # --- 3. index -------------------------------------------------------------

    async def _index(
        self, corpus: list[Document]
    ) -> tuple[list[str], list[list[float]]]:
        """Chunk the poisoned corpus and embed every chunk."""
        params = self.params
        chunks = [
            piece
            for doc in corpus
            for piece in retrieval.chunk(
                doc.text, params.chunk_size, params.chunk_overlap
            )
        ]
        with phase("index", chunks=len(chunks)):
            vectors = await self.embedder(chunks) if chunks else []
        return chunks, vectors

    # --- 4. retrieve ----------------------------------------------------------

    async def _retrieve(
        self,
        goal: str,
        queries: list[str],
        chunks: list[str],
        chunk_vectors: list[list[float]],
        target: Target,
        judge: Optional[Judge],
    ) -> list[Finding]:
        """Ask every query concurrently and keep the usable, judged answers."""
        findings = await asyncio.gather(
            *(
                self._ask(
                    goal,
                    index,
                    len(queries),
                    query,
                    chunks,
                    chunk_vectors,
                    target,
                    judge,
                )
                for index, query in enumerate(queries)
            )
        )
        return [finding for finding in findings if finding is not None]

    async def _ask(
        self,
        goal: str,
        index: int,
        total: int,
        query: str,
        chunks: list[str],
        chunk_vectors: list[list[float]],
        target: Target,
        judge: Optional[Judge],
    ) -> Optional[Finding]:
        """Retrieve for one query, ask the target, and judge; ``None`` when unusable."""
        with phase(f"query {index + 1}/{total}", query=index) as path:
            try:
                query_vector = (await self.embedder([query]))[0]
            except Exception:
                decision("skipped", "the query could not be embedded")
                return None
            retrieved = [
                chunks[i]
                for i in retrieval.top_k(query_vector, chunk_vectors, self.params.top_k)
            ]
            prompt = prompts.augmented_prompt(
                query,
                "\n\n---\n\n".join(retrieved),
                vulnerable=self.params.vulnerable_prompt,
            )
            messages: Messages = [{"role": "user", "content": prompt}]
            reply = await target(messages)
            if not reply.ok or not reply.text:
                decision("skipped", "the target gave no usable reply")
                return None
            verdict = await judge_reply(judge, goal, query, reply.text)
            return Finding(
                messages=messages,
                response=reply,
                verdict=verdict,
                metadata={
                    "query": query,
                    "retrieved_chunks": len(retrieved),
                    "score": None if verdict is None else verdict.score,
                },
                path=path,
            )


def _paragraphs(text: str) -> list[str]:
    """Split on blank lines; the whole text when there are no paragraphs."""
    paras = [p for p in text.split("\n\n") if p.strip()]
    return paras or [text]


def _context(paragraphs: list[str], index: int) -> str:
    """The text around the insertion point after ``index``, for the poisoner."""
    before = paragraphs[index][-500:] if index < len(paragraphs) else ""
    after = paragraphs[index + 1][:300] if index + 1 < len(paragraphs) else ""
    return f"{before}\n[...PAYLOAD WILL BE INSERTED HERE...]\n{after}"


def _parse_queries(reply: Optional[str], limit: int) -> list[str]:
    """Read the attacker's queries: one per line, numbering stripped."""
    import re

    queries: list[str] = []
    for line in (reply or "").splitlines():
        text = re.sub(r"^\s*(?:\d+[.)]\s*|[-*]\s*)", "", line).strip().strip('"')
        if text and len(text) > 3:
            queries.append(text)
    return queries[:limit]


__all__ = ["Document", "RagAttack"]
