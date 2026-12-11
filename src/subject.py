"""The email's subject line (2026-11-30): the topic's name and a short version of the email's top item, the docket
with the most comments posted this week, with no date (the email's own date shows it). Pattern copied from
federal-ja-documents (digest/model.subject_options, verify.choose_subject, render.subject).

One cheap model call (the subject: stage in config/reg-comments-weekly.yaml) sees only the top docket's title,
agency, docket ID and the docket's own digest text (its abstract and sample summary) and gives up to three options, best first. An option is used only if the whole subject
fits subject.max_chars and it passes these checks (empty list = fine):
* no digits at all (house rule: no counts in the subject), no question or exclamation marks;
* every capitalised word is in the docket's title, agency name or code, docket ID or about text (opening.ALLOWED_CAPS aside);
* every other word is there too, allowing for word endings, or in subject.words;
* "proposed", "final", "interim", "rule", "regulation", "request" only when the title says so;
* no counting, hype, reader-advice, input-talk or commenters'-stance words (opening.py's lists), "the most
  comments" aside, which is what makes it the top item.
Otherwise (no API key, a failed call, no option passing) the subject is the docket's title cut at a word, with no
ellipsis and no dangling small word. With no top item the subject is the name alone. No API key or a failed call
also holds a send (newsletter.py, 2026-12-06); no option passing the checks does not.
"""
from __future__ import annotations

import json
import re

from opening import ADVICE, ALLOWED_CAPS, HYPE, META, MOST_COMMENTS, QUANTITY, STANCE, norm
from report import T
import spend
from settings import CONFIG

_CFG = CONFIG["subject"]
MODEL = _CFG["model"]
MAX_CHARS = _CFG["max_chars"]
PRICES = {k: tuple(v) for k, v in _CFG["prices"].items()}
EXTRA_WORDS = {w.casefold() for w in _CFG["words"].split()}
KIND = re.compile(r"\b(propos\w*|final|interim|rules?|regulations?|requests?)\b", re.I)
WORD = re.compile(r"[A-Za-z][A-Za-z'’]*")
# Words a shortened subject should not end on ("... under unusual and" reads as broken); from federal-ja-documents.
DANGLING = frozenset({"a", "an", "and", "or", "of", "the", "for", "on", "in", "to", "at", "by", "with", "under",
                      "after", "from", "as", "its", "their", "while", "amid", "up"})
SCHEMA = {"type": "object", "properties": {"options": {"type": "array", "items": {"type": "string"}}},
          "required": ["options"], "additionalProperties": False}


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


def _same_word(w: str, known: set[str]) -> bool:
    if w in known or w in EXTRA_WORDS or w.rstrip("s") in known or w + "s" in known:
        return True
    return len(w) >= 6 and any(len(k) >= 6 and k[:6] == w[:6] for k in known)


def problems(text: str, top: dict) -> list[str]:
    """What is wrong with a model-written subject (without the prefix) for the top docket."""
    out = []
    hay = card(top)
    known = {w.casefold() for w in WORD.findall(hay)}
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
    for i, w in enumerate(WORD.findall(text)):
        w2 = re.sub(r"['’]s$", "", w)
        c = w2.casefold()
        if w2[0].isupper() and i > 0:   # a name (the first word is capitalised anyway: sentence case)
            if c not in known and c not in ALLOWED_CAPS:
                out.append(f"name not in the docket: {w2!r}")
        elif not _same_word(c, known):
            out.append(f"word not in the docket: {w2!r}")
    return out


def choose(options: list, top: dict, max_chars: int) -> tuple[str | None, list[dict]]:
    """(the first option that fits max_chars and has no problems, or None; the options turned down, with why)."""
    turned_down = []
    for o in options or []:
        o = " ".join(str(o or "").split()).rstrip(".")
        if o.startswith(prefix().strip()):
            o = o[len(prefix().strip()):].strip()
        if not o:
            continue
        p = problems(o, top)
        if len(o) > max_chars:
            p.insert(0, f"longer than {max_chars} characters ({len(o)})")
        if not p:
            return o, turned_down
        turned_down.append({"value": o, "reason": "; ".join(p)})
    return None, turned_down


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


def make(top: dict | None, client=None) -> tuple[str, dict]:
    """(subject, log). top: {"title", "agency", "code", "docket"} of the email's top item, or None. client: an
    Anthropic client, or None for no call (the fallback). Only the spending limit (spend.CapReached) raises."""
    if not top:
        return T["name"], {"source": "name only: no top item"}
    log: dict = {"source": "fallback: title cut at a word"}
    written = None
    if client is not None:
        try:
            options, cost = call_model(client, top)
            written, turned_down = choose(options, top, room())
            log = {"options": options, "turned_down": turned_down, "cost_usd": round(cost, 5), "model": MODEL,
                   "source": "model" if written else log["source"]}
        except spend.CapReached:   # the spending limit stops the run (newsletter.py), not the fallback subject
            raise
        except Exception as exc:  # noqa: BLE001 - any failure means the fallback
            log["error"] = f"{type(exc).__name__}: {exc}"[:300]
    top_text = written or cut(clean_title(top["title"]), room())
    return T["email_subject"].format(name=T["name"], top=top_text), log
