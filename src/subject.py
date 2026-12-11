"""The email's subject line (2026-11-30): the topic's name and a short version of the email's top item, the docket
with the most comments posted this week, with no date (the email's own date shows it). Pattern copied from
federal-ja-documents (digest/model.subject_options, verify.choose_subject, render.subject).

One cheap model call (the subject: stage in config/reg-comments-weekly.yaml) sees only the top docket's title,
agency, docket ID and the docket's own digest text (its abstract and sample summary) and gives up to three options,
best first. An option is used only if the whole subject fits subject.max_chars, passes the mechanical checks below
(empty list = fine), and a second model call (the judge) says everything it claims is supported by that same text.
Plain words the text doesn't use are fine; there is no vocabulary list.
* no digits at all (house rule: no counts in the subject), no question or exclamation marks;
* "proposed", "final", "interim", "rule", "regulation", "request" only when the title says so;
* no counting, hype, reader-advice, input-talk or commenters'-stance words (opening.py's lists), "the most
  comments" aside, which is what makes it the top item.
If no option passes, the model is asked once more. Still none (or no API key, or a failed call): the subject is the
docket's title cut at a word, with no ellipsis and no dangling small word, and a send is held (newsletter.py) so a
raw title never goes to subscribers. With no top item the subject is the name alone.
"""
from __future__ import annotations

import json
import re

from opening import ADVICE, HYPE, META, MOST_COMMENTS, QUANTITY, STANCE, norm
from report import T
import spend
from settings import CONFIG

_CFG = CONFIG["subject"]
MODEL = _CFG["model"]
MAX_CHARS = _CFG["max_chars"]
PRICES = {k: tuple(v) for k, v in _CFG["prices"].items()}
ATTEMPTS = 2   # rounds of options before the fallback
KIND = re.compile(r"\b(propos\w*|final|interim|rules?|regulations?|requests?)\b", re.I)
# Words a shortened subject should not end on ("... under unusual and" reads as broken); from federal-ja-documents.
DANGLING = frozenset({"a", "an", "and", "or", "of", "the", "for", "on", "in", "to", "at", "by", "with", "under",
                      "after", "from", "as", "its", "their", "while", "amid", "up"})
SCHEMA = {"type": "object", "properties": {"options": {"type": "array", "items": {"type": "string"}}},
          "required": ["options"], "additionalProperties": False}
JUDGE_SCHEMA = {"type": "object", "properties": {"supported": {"type": "boolean"}, "unsupported": {"type": "string"}},
                "required": ["supported", "unsupported"], "additionalProperties": False}


def prefix() -> str:
    """The subject up to the written part: the name, a colon and a space."""
    return T["email_subject"].format(name=T["name"], top="")


def room() -> int:
    return MAX_CHARS - len(prefix())


def clean_title(title: str) -> str:
    """The title as the digest shows it, without the '...' report.py adds to a long one."""
    return " ".join(title.split()).rstrip(".…").strip()


def card(top: dict) -> str:
    text = _CFG["card"].format(title=clean_title(top["title"]), agency=top["agency"], code=top["code"],
                               docket=top["docket"])
    return text + ("\nAbout (the digest's own text): " + top["about"] if top.get("about") else "")


def cut(s: str, n: int) -> str:
    """s cut at a word boundary to at most n characters, no ellipsis, no dangling small word or punctuation at the
    end. A single word longer than n is cut at n."""
    s = " ".join(s.split()).rstrip(".…").strip()
    if len(s) <= n:
        return s
    words = s[:n + 1].rsplit(" ", 1)[0].split() if " " in s[:n + 1] else [s[:n]]
    while len(words) > 1 and (words[-1].lower().strip(",;:") in DANGLING or words[-1] in {"—", "-", "–", "&"}):
        words.pop()
    return " ".join(words).rstrip(",;:—–-& ")


def problems(text: str, top: dict) -> list[str]:
    """What the mechanical checks find wrong with a model-written subject (without the prefix) for the top docket."""
    out = []
    if re.search(r"\d", text):
        out.append("has a number")
    if re.search(r"[!?]", text):
        out.append("question or exclamation mark")
    rest = MOST_COMMENTS.sub(" ", text)
    for name, rx in (("counting word", QUANTITY), ("hype word", HYPE), ("advice or reader address", ADVICE),
                     ("prose about the input", META), ("commenters' stance", STANCE)):
        if m := rx.search(rest):
            out.append(f"{name}: {m.group(0)!r}")
    title = norm(clean_title(top["title"]))
    for m in KIND.finditer(text):
        if m.group(0).casefold()[:6] not in title:
            out.append(f"calls it {m.group(0)!r}, which its title doesn't")
    return out


def call_model(client, top: dict) -> tuple[list[str], float]:
    prompt = _CFG["prompt"].replace("<<MAX>>", str(room())).replace("<<PREFIX>>", prefix())
    content = prompt + "\n" + card(top)
    spend.LEDGER.check(MODEL, content, _CFG["max_tokens"], "subject")   # spend.CapReached: no call
    r = client.messages.create(model=MODEL, max_tokens=_CFG["max_tokens"],
                               messages=[{"role": "user", "content": content}],
                               output_config={"effort": _CFG["effort"], "format": {"type": "json_schema", "schema": SCHEMA}})
    spend.LEDGER.add(MODEL, r.usage, "subject")
    pin, pout = PRICES[MODEL]
    cost = (r.usage.input_tokens * pin + r.usage.output_tokens * pout) / 1e6
    if r.stop_reason != "end_turn":
        raise RuntimeError(f"model stop_reason={r.stop_reason}")
    return [str(x) for x in json.loads("".join(b.text for b in r.content if b.type == "text"))["options"]], cost


def judge(client, top: dict, text: str) -> tuple[bool, str, float]:
    """(whether the subject says only what the docket's own text supports, what isn't supported, cost). A plain-words
    rewording of a supported fact passes; a place, action, name or claim the text doesn't support doesn't."""
    content = _CFG["judge_prompt"] + "\n" + card(top) + "\n\nSUBJECT: " + text
    spend.LEDGER.check(MODEL, content, _CFG["max_tokens"], "subject")
    r = client.messages.create(model=MODEL, max_tokens=_CFG["max_tokens"], messages=[{"role": "user", "content": content}],
                               output_config={"effort": _CFG["effort"], "format": {"type": "json_schema", "schema": JUDGE_SCHEMA}})
    spend.LEDGER.add(MODEL, r.usage, "subject")
    pin, pout = PRICES[MODEL]
    cost = (r.usage.input_tokens * pin + r.usage.output_tokens * pout) / 1e6
    if r.stop_reason != "end_turn":
        raise RuntimeError(f"judge stop_reason={r.stop_reason}")
    v = json.loads("".join(b.text for b in r.content if b.type == "text"))
    return bool(v["supported"]), str(v["unsupported"]), cost


def make(top: dict | None, client=None) -> tuple[str, dict]:
    """(subject, log). top: {"title", "agency", "code", "docket"} of the email's top item, or None. client: an
    Anthropic client, or None for no call (the fallback). Only the spending limit (spend.CapReached) raises."""
    if not top:
        return T["name"], {"source": "name only: no top item"}
    log: dict = {"source": "fallback: title cut at a word"}
    written = None
    if client is not None:
        try:
            options, turned_down, cost = [], [], 0.0
            for _ in range(ATTEMPTS):
                new, c = call_model(client, top)
                options += new
                cost += c
                for o in new:
                    o = " ".join(str(o or "").split()).rstrip(".")
                    if o.startswith(prefix().strip()):
                        o = o[len(prefix().strip()):].strip()
                    if not o:
                        continue
                    why = problems(o, top)
                    if len(o) > room():
                        why.insert(0, f"longer than {room()} characters ({len(o)})")
                    if not why:
                        ok, unsupported, c = judge(client, top, o)
                        cost += c
                        if ok:
                            written = o
                            break
                        why = [f"judge: {unsupported}"]
                    turned_down.append({"value": o, "reason": "; ".join(why)})
                if written:
                    break
            log = {"options": options, "turned_down": turned_down, "cost_usd": round(cost, 5), "model": MODEL,
                   "source": "model" if written else log["source"]}
            if not written:
                log["held"] = True   # a raw title is not a subject to send (newsletter.py holds)
        except spend.CapReached:   # the spending limit stops the run (newsletter.py), not the fallback subject
            raise
        except Exception as exc:  # noqa: BLE001 - any failure means the fallback
            log["error"] = f"{type(exc).__name__}: {exc}"[:300]
    top_text = written or cut(clean_title(top["title"]), room())
    return T["email_subject"].format(name=T["name"], top=top_text), log
