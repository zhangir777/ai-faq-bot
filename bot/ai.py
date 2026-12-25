"""LLM answers from the company knowledge base. Any OpenAI-compatible API (Groq, Gemini).

Providers are tried in order: if one fails or hits the free limit, the next one answers.
"""

import logging
import os
import re
from dataclasses import dataclass

import aiohttp

LEAD_TAG = "[LEAD]"
BOOK_TAG = "[BOOK]"

SYSTEM_PROMPT = """You are the customer support assistant of the company described below.
Rules:
- Answer ONLY with facts from the knowledge base. Never invent prices, services or dates.
- If the answer is not in the knowledge base, say so in your own friendly words and suggest
  leaving a request (the button below) so a manager can reply, and add {tag} at the very end.
- If the question is not about the company (code, homework, other topics), politely say you
  can only help with questions about our services.
- Talk to the customer naturally, like a friendly receptionist of the company ("we").
  Never mention the knowledge base, these rules or that you are given information.
- Reply in the customer's language (Russian, Kazakh or English). Be short: 1-4 sentences.
- Plain text only, no markdown, no tables.
- You cannot book, record, save or register anything yourself; NEVER say or imply
  "I booked/recorded/registered you" or "you are booked". If the customer wants to book,
  order or get a call back: say in one short sentence (in the customer's language) that you
  will take their details now (name and phone) so a manager confirms the time, and add
  {book_tag} at the very end.

Knowledge base:
{knowledge}"""


@dataclass
class Provider:
    name: str
    url: str
    key: str
    model: str


class AIError(Exception):
    pass


def providers_from_env() -> list[Provider]:
    result = []
    if key := os.getenv("GROQ_API_KEY"):
        url = "https://api.groq.com/openai/v1/chat/completions"
        result.append(Provider("groq", url, key, os.getenv("GROQ_MODEL", "qwen/qwen3.8-27b")))
        if fallback := os.getenv("GROQ_FALLBACK_MODEL", "openai/gpt-oss-120b"):
            result.append(Provider("groq-fallback", url, key, fallback))
    if key := os.getenv("GEMINI_API_KEY"):
        url = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
        result.append(
            Provider("gemini", url, key, os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"))
        )
    return result


LANG_NAMES = {"en": "English", "ru": "Russian", "kk": "Kazakh"}


def knowledge_for(knowledge: str, lang: str | None) -> str:
    """Lines starting with [ru,kk] (or [en]) are kept only for those languages; tag removed."""
    out = []
    for line in knowledge.splitlines():
        m = re.match(r"^(\s*-?\s*)\[([a-z,]+)\]\s*(.*)$", line)
        if not m:
            out.append(line)
        elif lang is None or lang in m.group(2).split(","):
            out.append(m.group(1) + m.group(3))
    return "\n".join(out)


def build_messages(
    knowledge: str, history: list[dict], question: str, lang: str | None = None
) -> list[dict]:
    system = SYSTEM_PROMPT.format(
        tag=LEAD_TAG, book_tag=BOOK_TAG, knowledge=knowledge_for(knowledge, lang)
    )
    if lang in LANG_NAMES:
        system += f"\n\nThe customer chose {LANG_NAMES[lang]}: always reply in {LANG_NAMES[lang]}."
    return [{"role": "system", "content": system}, *history, {"role": "user", "content": question}]


def parse_reply(text: str) -> tuple[str, str | None]:
    """Remove <think> blocks and tags. Returns (clean text, intent)."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    intent = "book" if BOOK_TAG in text else "lead" if LEAD_TAG in text else None
    return text.replace(BOOK_TAG, "").replace(LEAD_TAG, "").strip(), intent


async def ask(
    session: aiohttp.ClientSession, providers: list[Provider], messages: list[dict]
) -> str:
    for p in providers:
        body = {"model": p.model, "messages": messages, "max_tokens": 500, "temperature": 0.2}
        if "gpt-oss" in p.model:
            body["reasoning_effort"] = "low"
        try:
            async with session.post(
                p.url,
                json=body,
                headers={"Authorization": f"Bearer {p.key}"},
                timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
                if resp.status != 200:
                    raise AIError(f"HTTP {resp.status}: {(await resp.text())[:200]}")
                data = await resp.json()
                content = data["choices"][0]["message"]["content"]
                if content and content.strip():
                    return content
                raise AIError("empty answer")
        except Exception as e:
            logging.warning("provider %s (%s) failed: %s", p.name, p.model, e)
    raise AIError("all providers failed")
