"""
context_compressor.py — H20.3 Runtime context compression (+ hermes Phase 2).

For long sessions, keep the recent turns verbatim and **intelligently evict**
the older ones — summarizing them (via an injectable summarizer, deferred LLM)
or, offline, keeping the most important older turns as a deterministic digest.
This is the *hot-path* compressor (distinct from the nightly consolidation of
H5.15); it ties into the "sleep-time compute" theme. Pure and offline-testable;
the LLM summarizer is injected.

Phase 2 (hermes migration, 2026-07-07 — all opt-in, defaults byte-identical):
``keep_first`` protects the leading turns verbatim (the session's original ask
survives every eviction); ``structured=True`` wraps the evicted transcript in
hermes's Historical context / Pending asks / Remaining work summary template
before calling the summarizer; ``compress(..., prior=...)`` merges a previous
compression's summary so the summarizer only reads turns it hasn't seen yet
(iterative summary-merge). A summarizer failure always degrades to a deterministic
digest: the previous summary, when there is one, with a digest of every older turn
it does not cover. The result then says ``summary_failed``, so the caller keeps its
last good summary and has those turns read again later (D43).

Compaction policy (2026-09-06): the compressor had a budget but no *policy*, so a
24/7 run on a local 32–128k window died after about twenty screenshots. A policy
is what decides when to act and what to give up first, and every rule here is
chosen against a way of losing something that mattered:

* **Two tiers, not one threshold.** ``soft`` (0.6 of the window) drops what is
  cheap to lose; ``hard`` (0.85) summarises. A single threshold means the first
  compaction is always the aggressive one, which throws away detail that a
  cheaper move would have saved.
* **Images go first, and the accounting says so.** A screenshot is worth
  thousands of tokens and almost nothing after the turn it was taken in — the
  text that described what was seen survives it. Dropping images before touching
  any text is what makes a long operator run possible at all.
* **The head and the tail are never summarised.** The head is the session's
  original ask, and losing it is how a run drifts into doing something adjacent
  to what was requested. The tail is what is actually happening now.
* **Below soft, nothing changes at all.** Not "a cheap pass that usually no-ops"
  — byte-identical, because a compressor that rewrites a transcript it did not
  need to touch is a compressor nobody can debug.
* **A lineage row, or the compaction is unexplainable.** Each compaction emits
  ``{parent_session_id, summary_sha256, …}`` so a later reader can ask what a
  summary replaced. A summary with no provenance is a claim about a conversation
  nobody can check.
* **The tighter of the two bounds wins.** The owner's own token budget
  (``memory.compression_max_tokens``) still applies; a model window can only make
  compaction happen sooner, never later. Letting the window override the budget
  would make a shipped setting inert for anyone who had turned it down on purpose.
* **Per-model windows.** 32k and 200k are different products; one threshold in
  tokens would be wrong for both. The window is looked up per model with a
  conservative default, because guessing high is how a run gets truncated by the
  provider instead of by us — and that truncation takes the *tail*, which is the
  half we most need.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

from . import turn_status
from .security.rag_guard import (
    COMPRESSION_CONTEXT_MAX_CHARS,
    COMPRESSION_TURN_MAX_CHARS,
    sanitize_compression_context,
)

logger = logging.getLogger("jarvis.context_compaction")

# Hermes's structured carry-over template (background: agent/context_compressor.py
# in hermes-agent, MIT). The three sections keep a merged summary stable across
# repeated compressions instead of drifting into free prose.
SUMMARY_PROMPT = """Summarize the earlier conversation so it can be carried forward as context.
Structure the summary EXACTLY as three short sections:
Historical context: <what was discussed / established>
Pending asks: <questions or requests not yet answered>
Remaining work: <tasks agreed but not yet done>
Do not invent details. Keep it under 150 words total.
{prior_block}Conversation to fold in:
{block}"""



# Context windows, in tokens, for the models a local install actually runs and
# for the cloud families a route can be pointed at. The default is deliberately
# the SMALLEST plausible window rather than an average: guessing high means the
# provider truncates instead of us, and a provider truncates the tail — which is
# the half that says what is happening now. The local default stays conservative
# on purpose; only a *named* cloud family earns its larger figure.
DEFAULT_WINDOW = 32_000

# Hermes absorption 5c: the date the cloud figures below were checked against the
# vendors' own model pages. A budget that is wrong-large on a cloud route is a
# provider truncation of the tail, so a figure nobody has re-read for a while
# should be re-read — this date is what says how stale the table is.
WINDOWS_VERIFIED = "2026-09-07"

# The two halves are kept apart on purpose (Hermes absorption 5c): the
# conservative-default test measures DEFAULT_WINDOW against the LOCAL half
# only, so the cloud figures can never drag the local default upward.
LOCAL_WINDOWS: Mapping[str, int] = {
    # ── local families (LM Studio / Ollama) ──
    "llama3": 8_192, "llama3.1": 128_000, "llama3.2": 128_000,
    "qwen2.5": 32_768, "qwen3": 32_768,
    "mistral": 32_768, "mixtral": 32_768,
    "gemma2": 8_192, "gemma3": 128_000,
    "phi3": 128_000, "phi4": 16_384,
    "deepseek-r1": 65_536, "command-r": 128_000,
    # Ollama publishes Llama 4 as "llama4:scout" / "llama4:maverick" (no
    # hyphen), so the cloud spelling below never matches a local tag. Ollama's
    # library page lists 1M for the 128x17b build and 10M for the rest; the
    # family figure is the smaller, so a Scout route is wrong-small.
    "llama4": 1_000_000,
    # NOT listed: "qwen3-235b". The Qwen3-235B-A22B model card says 32,768
    # natively and 131,072 only with YaRN enabled on the server; a local route
    # ("qwen/qwen3-235b-a22b" in LM Studio) must not be budgeted against a
    # window it only has when the owner opted in, so the qwen3 figure applies.
}

CLOUD_WINDOWS: Mapping[str, int] = {
    # ── cloud families (Hermes absorption 5c; verified WINDOWS_VERIFIED) ──
    # Anthropic model overview page: every Claude 3.x / 4.x model lists 200k.
    "claude-opus-4": 200_000, "claude-sonnet-4": 200_000,
    "claude-haiku-4": 200_000, "claude-3": 200_000,
    # Google AI "Gemini models" page: 2.0 / 2.5 / 3 list 1,048,576 input tokens.
    "gemini-2.5": 1_048_576, "gemini-3": 1_048_576, "gemini-2.0": 1_048_576,
    # OpenAI model pages: GPT-5 400k, GPT-4.1 1,047,576, GPT-4o 128k,
    # o3 / o4 200k. gpt-5-chat-latest is the exception on its own page:
    # 128k, so the longer key keeps it from inheriting the 400k figure.
    "gpt-5": 400_000, "gpt-5-chat": 128_000, "gpt-4.1": 1_047_576,
    "gpt-4o": 128_000,
    "o3": 200_000, "o4": 200_000,
    # DeepSeek API "Models & Pricing" page: V3 / chat / reasoner list 128k.
    # "deepseek-reasoner" is the cloud name; the local "deepseek-r1" family
    # above keeps its own smaller figure — the longest prefix keeps them apart.
    "deepseek-v3": 128_000, "deepseek-chat": 128_000, "deepseek-reasoner": 128_000,
    # xAI model page: Grok 4 lists 256k.
    "grok-4": 256_000,
    # Meta Llama 4 model card: Scout lists 10M and Maverick 1M; the family
    # figure is the smaller of the two, so a Scout route is wrong-small, not
    # wrong-large.
    "llama-4": 1_000_000,
}

# The lookup table window_for() walks. Longest prefix wins, so a local key and
# a cloud key that share a stem ("deepseek-r1" / "deepseek-reasoner") stay apart.
MODEL_WINDOWS: Mapping[str, int] = {**LOCAL_WINDOWS, **CLOUD_WINDOWS}

# How much of one older turn a digest keeps, and how short an older user message is cut
# when the rolling view has no room left for it word for word.
DIGEST_LINE_CHARS = 160

#: H646: what the fixed digest may spend on the sentences that hold a name, a number, a date, a file
#: or a link its first lines do not have.
DIGEST_FACT_BYTES = 4_000

# What an image costs, in the same units the rest of this module counts in. The
# figure is deliberately a floor: undercounting an image is how the accounting
# says a transcript fits when it does not.
IMAGE_TOKEN_COST = 1_500


def window_for(model: str | None) -> int:
    """The context window for a model name, matched on its family prefix.

    Unknown models get ``DEFAULT_WINDOW``, not a large guess: being wrong small
    costs a summarisation nobody needed; being wrong large costs the tail.
    """
    name = str(model or "").strip().lower()
    if not name:
        return DEFAULT_WINDOW
    # Hermes absorption 5c: a routed cloud model often arrives as
    # "vendor/model" ("anthropic/claude-opus-4-1"); the vendor segment would
    # otherwise hide the family prefix and drop a 200k model to the default.
    name = name.rsplit("/", 1)[-1]
    # Longest prefix wins, so "llama3.1" is not matched by "llama3".
    for family in sorted(MODEL_WINDOWS, key=len, reverse=True):
        if name.startswith(family):
            return MODEL_WINDOWS[family]
    return DEFAULT_WINDOW


@dataclass(frozen=True)
class UsageAnchor:
    """The provider's own token count for a prefix of the transcript (H673).

    ``prompt_tokens`` is what the provider said the last main-loop request cost
    on the way in: system prompt, tool schemas and history together, measured
    rather than guessed. ``covers`` is how many leading turns of the transcript
    that number accounts for, so only what has been appended since is still
    estimated.

    That is the whole point. A chars/4 estimate errs across the *entire*
    conversation and the error compounds; anchoring shrinks the error window to
    one turn and re-anchors on every response. On a 32k local window a 10%
    error decides between compacting a turn too early — losing detail nobody
    needed to lose — and being truncated by the provider, which cuts the TAIL,
    i.e. what is happening right now.

    A zero ``prompt_tokens`` means no provider ever reported one; every local
    backend is in that case, so the estimator remains the fallback and not a
    deprecated path.
    """

    prompt_tokens: int = 0
    covers: int = 0

    @property
    def usable(self) -> bool:
        return int(self.prompt_tokens) > 0


@dataclass(frozen=True)
class CompactionPolicy:
    """When to compact, and what to give up first.

    ``soft`` and ``hard`` are fractions of the model's window. Below ``soft``
    nothing happens; between them images are dropped; at or above ``hard`` the
    older text is summarised as well.
    """

    soft: float = 0.6
    hard: float = 0.85
    protect_head: int = 2
    protect_last_n: int = 6
    per_model: Mapping[str, int] = field(default_factory=dict)
    output_reserve: int = 0

    def __post_init__(self) -> None:
        for name, value in (("soft", self.soft), ("hard", self.hard)):
            if not 0.0 < float(value) <= 1.0:
                raise ValueError(f"{name} must be a fraction in (0, 1]")
        if float(self.soft) > float(self.hard):
            # A soft tier above the hard one would summarise before dropping
            # images — the expensive move before the cheap one, every time.
            raise ValueError("soft must not exceed hard")
        # The effective pair and the target must agree with the hard safety cap.
        object.__setattr__(self, "hard", min(0.85, float(self.hard)))
        object.__setattr__(self, "soft", min(float(self.soft), self.hard))
        for name, value in (("protect_head", self.protect_head),
                            ("protect_last_n", self.protect_last_n)):
            if int(value) < 0:
                raise ValueError(f"{name} must not be negative")

    def window(self, model: str | None) -> int:
        name = str(model or "").strip().lower()
        for family, size in (self.per_model or {}).items():
            if name.startswith(str(family).lower()):
                return max(1, int(size) - max(0, int(self.output_reserve)))
        return max(1, window_for(name) - max(0, int(self.output_reserve)))

    def tier(self, used_tokens: int, model: str | None) -> str:
        """``"none"`` | ``"images"`` | ``"summarize"`` for a token count."""
        window = max(1, self.window(model))
        ratio = float(used_tokens) / float(window)
        if ratio >= min(0.85, float(self.hard)):
            return "summarize"
        if ratio >= float(self.soft):
            return "images"
        return "none"


def _has_image(turn: Mapping[str, Any]) -> bool:
    if turn.get("image") or turn.get("image_base64") or turn.get("images"):
        return True
    content = turn.get("content")
    return isinstance(content, str) and content.startswith("data:image/")


def _strip_image(turn: Mapping[str, Any]) -> dict[str, Any]:
    """The same turn without its image, and honest about the hole.

    The placeholder is not decoration: a reader (or a later summariser) that sees
    a turn with no image and no note cannot tell whether one was dropped or never
    existed, and those are different conversations.
    """
    stripped = {k: v for k, v in turn.items() if k not in {"image", "image_base64", "images"}}
    content = stripped.get("content")
    if isinstance(content, str) and content.startswith("data:image/"):
        stripped["content"] = "[image dropped to fit the context window]"
    elif isinstance(content, str) and content:
        stripped["content"] = content + "\n[image dropped to fit the context window]"
    else:
        stripped["content"] = "[image dropped to fit the context window]"
    stripped["image_dropped"] = True
    return stripped


def lineage_row(
    *,
    session_id: str,
    summary: str,
    evicted: int,
    images_dropped: int,
    tier: str,
    model: str | None = None,
    method: str = "",
    fallback: str = "",
    written_by: str = "",
    prior_summary: str = "",
    kept_details: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """What a compaction leaves behind so it can be explained later.

    A summary with no provenance is a claim about a conversation nobody can
    check. The hash is over the summary text, so a stored summary can be matched
    back to the row that recorded it even after the session is gone.

    H390: *method* says where the text comes from (``model``, ``digest``: the fixed one,
    ``reused``: the summary there was already, ``left_out``: a count of messages, "" when no
    turn left), *fallback* why the fixed digest stands in for a model
    (``compaction_lineage.FALLBACKS``, or ``late``), *written_by* on which tier the model ran,
    and *prior_summary* is the summary this one was built on. H646: *kept_details* is the count
    of the names, numbers, dates, files and links of the messages that left, and of those that
    are still in the request (``context_quality.retention``).
    """
    digest = hashlib.sha256((summary or "").encode("utf-8")).hexdigest()
    return {
        "schema": "nerva.context-compaction.v1",
        "parent_session_id": str(session_id or "")[:128],
        "summary_sha256": digest,
        "summary_chars": len(summary or ""),
        "evicted_turns": int(evicted),
        "images_dropped": int(images_dropped),
        "tier": tier,
        "model": str(model or "")[:64],
        "method": method,
        "fallback": fallback,
        "written_by": written_by,
        "prior_summary_sha256": hashlib.sha256(prior_summary.encode("utf-8")).hexdigest() if prior_summary else "",
        **({"details": int(kept_details["details"]), "details_kept": int(kept_details["kept"])}
           if kept_details else {}),
    }


class ContextCompressor:
    """Token-budgeted compression: keep recent turns, digest/summarize the rest."""

    def __init__(self, summarizer: Optional[Callable[[str], Awaitable[str]]] = None,
                 max_tokens: int = 2000, keep_recent: int = 4,
                 keep_first: int = 0, structured: bool = False,
                 checkpoint: Optional[Callable[["list[dict]", "list[dict]"], Awaitable[Any]]] = None,
                 gate: Optional[Callable[[Callable[[], Awaitable[str]], int], Awaitable[Optional[str]]]] = None,
                 untrusted_history: bool = False,
                 max_context_chars: int = COMPRESSION_CONTEXT_MAX_CHARS,
                 ) -> None:
        self._summarize = summarizer
        self.max_tokens = max_tokens
        self.keep_recent = keep_recent
        self.keep_first = max(0, int(keep_first))
        self.structured = structured
        self.untrusted_history = untrusted_history
        self.max_context_chars = max(1, int(max_context_chars))
        # H427: awaited with exactly the turns about to be summarised away (and the whole
        # transcript) before the summary replaces them; CheckpointAborted keeps them.
        self._checkpoint = checkpoint
        # H674: how long the turn may wait for the summarizer. ``gate(make, covered)``
        # answers the summary, or None when the turn must go on without it (the
        # summary is still being written, for the next turn); None here = wait.
        self._gate = gate

    @staticmethod
    def estimate_tokens(text: str) -> int:
        return max(1, len(text or "") // 4)   # rough chars/4 heuristic

    def _turn_tokens(self, turn: dict) -> int:
        return self.estimate_tokens(turn.get("content", ""))

    def _importance(self, turn: dict) -> float:
        c = turn.get("content", "") or ""
        score = min(1.0, len(c) / 400.0)        # longer = more content
        if "?" in c:
            score += 0.3                          # questions matter
        if turn.get("role") == "user":
            score += 0.1
        return score

    def _sanitize_turn_text(self, text: Any, limit: int = COMPRESSION_TURN_MAX_CHARS) -> str:
        raw = str(text or "")
        return sanitize_compression_context(raw, max_chars=min(limit, self.max_context_chars))

    def _fallback_digest(self, older: "list[dict]", *, facts: int = 0) -> str:
        """Deterministic digest: the most important older turns, first sentence each. *facts* is
        the room, in bytes, for the sentences that hold a detail those lines do not have (H646);
        a digest never takes more than a third of what it replaces for them."""
        ranked = sorted(older, key=self._importance, reverse=True)[:5]
        lines = []
        for t in ranked:
            cleaned = self._sanitize_turn_text(t.get("content", ""))
            first = re.split(r"(?<=[.!?])\s", cleaned.strip())[0]
            lines.append(f"- {t.get('role', '')}: {first[:DIGEST_LINE_CHARS]}")
        digest = "[summary of earlier conversation]\n" + "\n".join(lines)
        room = min(facts, DIGEST_FACT_BYTES, self.max_context_chars - len(digest),
                   sum(len(str(t.get("content") or "")) for t in older) // 3)
        if room > 0:
            from .context_quality import fact_lines

            kept = fact_lines([{**t, "content": self._sanitize_turn_text(t.get("content", ""))} for t in older],
                              digest, room, DIGEST_LINE_CHARS)
            digest = "\n".join([digest, *kept])
        return sanitize_compression_context(digest, max_chars=self.max_context_chars)

    def micro_summary(self, covered: "list[dict]", *, prior: str,
                      new_turns: "list[dict]", defrag_threshold_tokens: int,
                      keep_prior: bool = False) -> str:
        """Absorb one completed exchange; rebuild from source when the marker grows.

        *keep_prior*: the summarizer is on and failed, so a rebuild keeps the start of
        *prior* (the last text a model wrote) in front of the digest.

        Only replies are folded. The user's own messages are not in the text: the prompt
        takes them from the saved conversation (:meth:`micro_view`)."""
        covered = [row for row in covered if row.get("role") != "user"]
        new_turns = [row for row in new_turns if row.get("role") != "user"]
        threshold = (defrag_threshold_tokens if type(defrag_threshold_tokens) is int
                     and defrag_threshold_tokens >= 1 else 2000)
        if not prior:
            return self._fallback_digest(new_turns, facts=threshold)
        clean_prior = sanitize_compression_context(prior, max_chars=self.max_context_chars)
        lines = [
            f"- {row.get('role', '')}: {self._sanitize_turn_text(row.get('content', ''))[:DIGEST_LINE_CHARS]}"
            for row in new_turns
        ]
        candidate = clean_prior.rstrip() + "\n" + "\n".join(lines)
        if self.estimate_tokens(candidate) >= threshold or len(candidate.encode("utf-8")) > 8192:
            # Together at most half of what makes it grow again, so that it is not rebuilt at every
            # turn, and with *prior* in front never more than a stored view may hold (8,192 bytes).
            room = min(2 * threshold - 5 * DIGEST_LINE_CHARS, 500 if keep_prior else 3000)
            rebuilt = self._fallback_digest(covered, facts=room)
            if not keep_prior:
                return rebuilt
            start = clean_prior.encode("utf-8")[:min(threshold * 2, 4000)].decode("utf-8", "ignore")
            return f"{start.rstrip()}\n{rebuilt}"
        return sanitize_compression_context(candidate, max_chars=self.max_context_chars)

    def micro_view(self, turns: "list[dict]", micro: Mapping[str, Any],
                   budget_tokens: int) -> "tuple[list[dict], int]":
        """The turns as a rolling view shows them, and how many leading rows nothing may fold.

        Order: the protected head, the user's older messages, the summary of the older
        replies, the recent turns. The user's messages stay word for word, newest first, in
        what the other rows leave of *budget_tokens*, up to half of it (and never less than
        an eighth, so a long reply cannot push them all out). One that does not fit is cut to
        its first ``DIGEST_LINE_CHARS`` characters and marked; the ones without room even for
        that are counted in the summary."""
        protected, covered = int(micro["protected_count"]), int(micro["covered_count"])
        head, recent = list(turns[:protected]), list(turns[covered:])
        asked = [row for row in turns[protected:covered] if row.get("role") == "user"]
        summary = str(micro["summary"])
        # 56: the summary's label, the line that says what it is and the one that counts what was left out.
        taken = self.estimate_tokens(summary) + 56 + sum(self._cost(row) + 4 for row in (*head, *recent))
        room = max(budget_tokens // 8, min(budget_tokens // 2, budget_tokens - 1 - taken))
        kept: list[dict] = []
        for row in reversed(asked):
            text = str(row.get("content", "") or "")
            for shown in (text, text[:DIGEST_LINE_CHARS] + " … [message shortened]"):
                cost = self.estimate_tokens(shown) + 4          # its "[user]: " label
                if cost <= room:
                    room -= cost
                    kept.append({**row, "content": shown})
                    break
        kept.reverse()
        left_out = len(asked) - len(kept)
        if left_out:
            summary += f"\n[{left_out} older user message{'s' if left_out > 1 else ''} left out for length]"
        rows = [*head, *kept,
                {"role": "assistant", "agent_id": "summary", "content": summary, "synthetic_summary": True},
                *recent]
        return rows, len(head) + len(kept) + 1

    def _block(self, turns: "list[dict]") -> str:
        texts = [self._sanitize_turn_text(turn.get("content", "")) for turn in turns]
        if sum(map(len, texts)) > self.max_context_chars:
            # Long turns are cut to an equal share, so none is dropped whole from the middle.
            share = max(40, self.max_context_chars // len(texts) - 40)
            texts = [text if len(text) <= share else
                     self._sanitize_turn_text(turn.get("content", ""), share) if share >= 200 else text[:share]
                     for turn, text in zip(turns, texts, strict=True)]
        if self.untrusted_history:
            from .foreign_history import render_turn
            rendered = "\n".join(
                render_turn({**turn, "content": text}, tainted=True)
                for turn, text in zip(turns, texts, strict=True)
            )
            return sanitize_compression_context(rendered, max_chars=self.max_context_chars)
        rendered = "\n".join(
            f"{t.get('role', '')}: {text}" for t, text in zip(turns, texts, strict=True))
        return sanitize_compression_context(rendered, max_chars=self.max_context_chars)

    def _summarizer_input(self, new_older: "list[dict]", prior_summary: str) -> str:
        block = self._block(new_older)
        clean_prior = (
            sanitize_compression_context(prior_summary, max_chars=self.max_context_chars)
            if prior_summary
            else ""
        )
        if self.structured:
            if clean_prior and self.untrusted_history:
                from .foreign_history import render_summary
                clean_prior = render_summary(clean_prior, tainted=True)
            prior_block = (f"Previous summary (fold it in, do not repeat verbatim):\n"
                           f"{clean_prior}\n" if clean_prior else "")
            return SUMMARY_PROMPT.format(prior_block=prior_block, block=block)
        if clean_prior:
            if self.untrusted_history:
                from .foreign_history import render_summary
                clean_prior = render_summary(clean_prior, tainted=True)
            return f"[previous summary]\n{clean_prior}\n{block}"
        return block

    def _cost(self, turn: Mapping[str, Any]) -> int:
        """A turn's token cost, images included.

        Counting only the text is how the accounting says a transcript fits when
        it does not — which is the failure that ends a long operator run.
        """
        cost = self.estimate_tokens(str(turn.get("content", "") or ""))
        if _has_image(turn):
            cost += IMAGE_TOKEN_COST
        return cost

    def _used(
        self,
        rows: "list[dict]",
        anchor: "UsageAnchor | None" = None,
        *,
        dropped_in_prefix: int = 0,
    ) -> int:
        """What the transcript costs, measured where a provider measured it (H673).

        Without an anchor this is the estimate it always was, so every local
        backend and every first turn behaves exactly as before.

        With one, the anchored prefix contributes the provider's own number and
        only the turns appended since are estimated. The anchor also covers what
        the transcript does not contain at all — the system prompt and the tool
        schemas — which is why it is normally *larger* than the estimate of the
        same turns, and why taking the estimate instead silently under-counts a
        request by everything that is not conversation.

        ``dropped_in_prefix`` records that images left the measured prefix but
        cannot quantify their provider cost. After such a removal, its cost is
        unknown. Keep the full provider measurement as a conservative upper
        bound until the next response re-anchors; subtracting the flat image
        estimate would misstate an unmeasured saving as observed occupancy.
        The plain estimate still floors the anchor, so a measured request can
        only make compaction happen sooner or at the same point.
        """
        if anchor is None or not anchor.usable:
            return sum(self._cost(t) for t in rows)
        covers = max(0, min(int(anchor.covers), len(rows)))
        prefix_estimate = sum(self._cost(t) for t in rows[:covers])
        return max(prefix_estimate, int(anchor.prompt_tokens)) + sum(
            self._cost(t) for t in rows[covers:]
        )

    async def compact(
        self,
        turns: "list[dict]",
        *,
        model: str | None = None,
        policy: CompactionPolicy | None = None,
        session_id: str = "",
        prior: Optional[dict] = None,
        sink: Callable[[dict], Any] | None = None,
        anchor: "UsageAnchor | None" = None,
        force_target_tokens: int | None = None,
    ) -> dict:
        """Fit a transcript into a model's window, giving up the cheapest thing first.

        Returns the compressor's own result shape plus ``tier``,
        ``images_dropped`` and ``lineage``, so a caller that only knows
        :meth:`compress` reads the same fields it always did.

        Below the soft threshold this returns the turns **byte-identical**: a
        compressor that rewrites a transcript it did not need to touch is one
        nobody can debug, and "usually a no-op" is not the same promise.
        """
        rows = list(turns or [])
        pol = policy or CompactionPolicy()
        used = self._used(rows, anchor)
        tier = pol.tier(used, model)
        forced = type(force_target_tokens) is int and force_target_tokens > 0
        if forced:
            tier = "summarize"
        # The tighter of the two bounds wins. ``max_tokens`` is the owner's own
        # budget (``memory.compression_max_tokens``) and predates this policy;
        # letting the model's window silently override it would make a shipped
        # setting inert for anyone who had turned it down on purpose. A window
        # can only ever make compaction happen SOONER, never later.
        if self.max_tokens and used > self.max_tokens:
            tier = "summarize"
        if tier == "none" or not rows:
            return {
                "compressed": False, "kept": rows, "kept_first": [], "summary": "",
                "evicted": 0, "tokens": used, "covered": 0,
                "tier": "none", "images_dropped": 0, "lineage": None,
            }

        # ── tier one: images ─────────────────────────────────────────────
        # A screenshot is worth thousands of tokens and almost nothing after the
        # turn it was taken in; the text that described what was seen survives it.
        head = max(0, int(pol.protect_head))
        tail = max(0, int(pol.protect_last_n))
        dropped = 0
        working: list[dict] = []
        dropped_in_prefix = 0
        covered = max(0, min(int(anchor.covers), len(rows))) if (
            anchor is not None and anchor.usable) else 0
        for index, turn in enumerate(rows):
            in_tail = index >= len(rows) - tail if tail else False
            if _has_image(turn) and not in_tail:
                # The most recent images are kept: they are what the next step is
                # about. Older ones have already been described in text.
                working.append(_strip_image(turn))
                dropped += 1
                if index < covered:
                    dropped_in_prefix += 1
            else:
                working.append(dict(turn))
        used_after = self._used(working, anchor, dropped_in_prefix=dropped_in_prefix)

        under_budget = not self.max_tokens or used_after <= self.max_tokens
        if not forced and (tier == "images" or (under_budget and pol.tier(used_after, model) == "none")):
            row = lineage_row(
                session_id=session_id, summary="", evicted=0,
                images_dropped=dropped, tier="images", model=model,
            ) if dropped else None
            self._emit(sink, row)
            return {
                "compressed": bool(dropped), "kept": working, "kept_first": [],
                "summary": "", "evicted": 0, "tokens": used_after, "covered": 0,
                "tier": "images", "images_dropped": dropped, "lineage": row,
            }

        # ── tier two: summarise the middle ───────────────────────────────
        # The head is the session's original ask — losing it is how a run drifts
        # into doing something adjacent to what was requested — and the tail is
        # what is happening now. Neither is ever summarised.
        # compress() has its own budget check and would refuse a transcript that
        # is over the model's WINDOW but under the owner's token budget — the two
        # bounds disagreeing is how a compaction silently does nothing. So the
        # target for this call is the soft threshold: compact down to the tier
        # where the cheap moves are enough, not merely to the edge of the window.
        window = pol.window(model)
        target = min(int(float(pol.soft) * window),
                     math.ceil(float(pol.hard) * window) - 1)
        if self.max_tokens:
            target = min(target, self.max_tokens)
        if forced:
            target = min(target, force_target_tokens)
        previous = (self.keep_first, self.keep_recent, self.max_tokens)
        self.keep_first, self.keep_recent = head, max(1, tail)
        self.max_tokens = max(1, target)
        try:
            result = await self.compress(working, prior=prior)
        finally:
            self.keep_first, self.keep_recent, self.max_tokens = previous
        if result.get("checkpoint_aborted"):
            # H427 — fail closed: no turn is summarised away. Dropping old images evicts
            # no turn, so that tier stands, and the caller refuses only what still does not fit.
            row = lineage_row(
                session_id=session_id, summary="", evicted=0,
                images_dropped=dropped, tier="images", model=model,
            ) if dropped else None
            self._emit(sink, row)
            return {
                "compressed": bool(dropped), "kept": working, "kept_first": [],
                "summary": "", "evicted": 0, "tokens": used_after, "covered": 0,
                "tier": "images", "images_dropped": dropped, "lineage": row,
                "checkpoint_aborted": result["checkpoint_aborted"], "window": window,
            }

        if result.get("summary_deferred") and under_budget and pol.tier(used_after, model) != "summarize":
            # H674 — the summary is still being written and the turns, their old images
            # dropped, still fit the window under the owner's budget: send them
            # verbatim rather than a lossy digest. The summary seeds the next turn.
            row = lineage_row(
                session_id=session_id, summary="", evicted=0,
                images_dropped=dropped, tier="images", model=model,
            ) if dropped else None
            self._emit(sink, row)
            return {
                "compressed": bool(dropped), "kept": working, "kept_first": [],
                "summary": "", "evicted": 0, "tokens": used_after, "covered": 0,
                "tier": "images", "images_dropped": dropped, "lineage": row,
                "summary_deferred": True,
            }
        row = lineage_row(
            session_id=session_id, summary=result.get("summary", ""),
            evicted=int(result.get("evicted", 0)), images_dropped=dropped,
            tier="summarize", model=model,
            method=str(result.get("summary_method") or "digest") if result.get("compressed") else "",
            fallback=str(result.get("summary_fallback") or ""),
            written_by=(str(getattr(self._summarize, "tier", "") or "")
                        if result.get("summary_method") == "model" else ""),
            prior_summary=str(result.get("summary_prior") or ""),
            kept_details=(await self._kept_details(working[head:len(working) - max(1, tail)], result)
                          if result.get("compressed") else None),
        ) if (dropped or result.get("compressed")) else None
        self._emit(sink, row)
        return {**result, "tier": "summarize", "images_dropped": dropped, "lineage": row}

    async def _kept_details(self, left: "list[dict]", result: Mapping[str, Any]) -> dict | None:
        """H646: how many details of the messages that left are still in the text of the request."""
        from .context_quality import View, retention

        def count() -> dict:
            shown = [result.get("summary"), *(row.get("content") for part in ("kept_first", "kept")
                                              for row in result.get(part) or ())]
            return retention(left, View("\n".join(str(text or "") for text in shown)))

        try:
            return await asyncio.to_thread(count)
        except Exception:  # noqa: BLE001 — a count never costs a turn
            logger.debug("what a compaction kept was not counted", exc_info=True)
            return None

    @staticmethod
    def _emit(sink: Callable[[dict], Any] | None, row: dict | None) -> None:
        """Write the lineage row. A failing sink never fails a compaction: losing
        the record of what happened is bad, and losing the conversation is worse."""
        if sink is None or row is None:
            return
        try:
            sink(row)
        except Exception:
            logger.warning("context compaction lineage sink failed", exc_info=True)

    async def _held_back(self, leaving: "list[dict]", turns: "list[dict]", total: int) -> dict | None:
        """H427: the checkpoint for the messages about to leave the prompt. The answer to give
        instead of compressing when a required one did not land, else None."""
        if self._checkpoint is None:
            return None
        from .memory.precompress import CheckpointAborted
        turn_status.say(turn_status.COMPACTION, "checkpoint",
                        "Making sure that the older messages are kept before they are summarised")
        try:
            await self._checkpoint(list(leaving), list(turns))
        except CheckpointAborted as exc:
            return {"compressed": False, "kept": list(turns), "kept_first": [],
                    "summary": "", "evicted": 0, "tokens": total, "covered": 0,
                    "checkpoint_aborted": str(exc)}
        return None

    async def compress(self, turns: "list[dict]", prior: Optional[dict] = None) -> dict:
        total = sum(self._turn_tokens(t) for t in (turns or []))
        protected = self.keep_first + self.keep_recent
        if total <= self.max_tokens or len(turns or []) <= protected:
            return {"compressed": False, "kept": list(turns or []), "kept_first": [],
                    "summary": "", "evicted": 0, "tokens": total, "covered": 0}
        first = turns[:self.keep_first]
        recent = turns[-self.keep_recent:]
        older = turns[self.keep_first:-self.keep_recent]
        if all(t.get("synthetic_summary") for t in older):
            # Only a summary this turn already wrote is left to fold: nothing to gain.
            return {"compressed": False, "kept": list(turns), "kept_first": [],
                    "summary": "", "evicted": 0, "tokens": total, "covered": 0}

        # Iterative merge: a valid prior summary lets the summarizer read only
        # the older turns it hasn't folded in yet. A stale prior (history was
        # cleared/shrank so `covered` overshoots) is discarded, not trusted.
        prior_summary, covered = "", 0
        if isinstance(prior, dict):
            c = int(prior.get("covered", 0) or 0)
            s = str(prior.get("summary", "") or "")
            if s and 0 < c <= len(older):
                prior_summary, covered = s, c
        new_older = older[covered:]

        held = await self._held_back(older, turns, total)
        if held is not None:
            return held

        summary = ""
        raw_summary_tokens = 0
        deferred = failed = False
        method = fallback = ""          # H390: who wrote the text, and why a digest had to
        if prior_summary and not new_older:
            # The summary at hand already covers every older turn: nothing new to write.
            method = "reused"
            summary = sanitize_compression_context(prior_summary, max_chars=self.max_context_chars)
        elif self._summarize is not None:
            request = self._summarizer_input(new_older, prior_summary)
            turn_status.say(turn_status.COMPACTION, "summarising", "A model is writing the summary of about "
                            f"{sum(self._turn_tokens(t) for t in new_older):,} tokens of older messages")

            async def _run_sanitized_summary() -> str:
                nonlocal raw_summary_tokens
                raw_text = str(await self._summarize(request) or "")
                raw_summary_tokens = self.estimate_tokens(raw_text) if raw_text else 0
                clean = sanitize_compression_context(raw_text, max_chars=self.max_context_chars)
                if not clean.strip():
                    raise ValueError("the summarizer returned nothing")
                return clean

            try:
                if self._gate is None:
                    summary = await _run_sanitized_summary()
                else:
                    held = await self._gate(_run_sanitized_summary, len(older))
                    deferred = held is None
                    summary = held or ""
                method, fallback = "model", "late" if deferred else ""
            except Exception as exc:
                logger.info("no summary for this turn (%s); it uses a digest", type(exc).__name__)
                summary = ""
                raw_summary_tokens = 0
                failed = True
                from .compaction_lineage import FALLBACKS, fallback_reason
                fallback = fallback_reason(exc)
                turn_status.say(turn_status.COMPACTION, "digest",
                                f"{FALLBACKS[fallback]}; the hub writes a fixed digest instead")
        if not summary:
            method = "digest"
            # The digest stands beside the last good summary, never in place of it: together
            # they cover ALL older turns, and turns that already left the window as well.
            # The details get what the kept turns, an earlier summary and the first lines leave of the
            # budget (chars/4 per token), or the most there is where nothing sets one.
            taken = sum(self._turn_tokens(t) for t in (*first, *recent)) + len(prior_summary) // 4
            room = 4 * (self.max_tokens - taken) - 5 * DIGEST_LINE_CHARS if self.max_tokens else DIGEST_FACT_BYTES
            summary = await asyncio.to_thread(self._fallback_digest, new_older, facts=room)
            if prior_summary:
                title, _, lines = summary.partition("\n")
                summary = sanitize_compression_context(
                    f"{title}\n{prior_summary}\n{lines}", max_chars=self.max_context_chars)
            raw_summary_tokens = self.estimate_tokens(summary)
        summary_tokens_for_salvage = max(self.estimate_tokens(summary), raw_summary_tokens)
        kept_tokens = (sum(self._turn_tokens(t) for t in first)
                       + sum(self._turn_tokens(t) for t in recent)
                       + self.estimate_tokens(summary))
        if (sum(self._turn_tokens(t) for t in first)
                + sum(self._turn_tokens(t) for t in recent)
                + summary_tokens_for_salvage) >= total:
            # Salvage (hermes-agent salvage_grown_transcript, v2026.8.27): a
            # "compression" that grew the transcript — e.g. a rambling summary
            # over few/short evicted turns — must never replace the original.
            salvaged = {"compressed": False, "kept": list(turns), "kept_first": [],
                        "summary": "", "evicted": 0, "tokens": total, "covered": 0}
            if deferred:
                salvaged["summary_deferred"] = True
            if failed:
                salvaged["summary_failed"] = True
            return salvaged
        result = {"compressed": True, "kept": recent, "kept_first": first,
                  "summary": summary, "evicted": len(older), "tokens": kept_tokens,
                  "covered": len(older)}
        if deferred:
            result["summary_deferred"] = True
        if failed:
            result["summary_failed"] = True
        if self._summarize is not None:         # H390: for the lineage row
            result.update(summary_method=method, summary_fallback=fallback, summary_prior=prior_summary)
        return result
