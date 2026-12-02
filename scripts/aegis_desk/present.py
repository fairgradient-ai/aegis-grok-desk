"""The posted look of a card message: the plain text ``cards.py`` builds, laid out in Markdown for the chat.

Pure: no I/O. ``cards.py`` builds a plain message and ``alert_lint.check_recommendation`` proves every number in it;
:func:`markdown` then only arranges those same lines for a chat that renders Markdown (Grok does): the header and
the card titles in bold, the open P/L as a heading, each card's lines as a list with its labels in bold, the reply
codes as code, the broker alerts one per line under their stock, and the status line set apart at the end. It adds
no number, drops none and changes none: :func:`markdown` returns the plain text unchanged when the numbers of its
result differ from the numbers of its input (:func:`numbers_of`), so a layout bug can never change what you read.

A message in Markdown is never posted inside a code block: a code block shows the marks instead of the layout.

The desk never places, modifies or cancels orders: a card is advice you act on in your brokerage account.
"""

from __future__ import annotations

import re
from typing import List, Optional, Sequence, Tuple

DOT = " · "
CLOSING_LINE = "You place every trade yourself."
HEADER_RE = re.compile(r"^(AEGIS (?:PLAN|CHECK [0-9]{2}:[0-9]{2}|CLOSE|WEEKLY|STATUS|[A-Z]+))( · .*)?$")
CARD_RE = re.compile(r"^#([0-9]+)  (.*)$")
REPLY_RE = re.compile(r"^[0-9]+[a-z] ")
REPLY_CODE_RE = re.compile(r"\b([0-9]+[a-z])\b")
LABEL_RE = re.compile(r"^([A-Z][A-Za-z -]{0,24}):(?= )")
STATUS_KEY = "Next certain:"
STOPPED_RE = re.compile(r"(no message by .* means stopped)")
ALERTS_HEAD = ("New broker alerts", "Broker alerts to set", "Broker alerts")
ACTION_WORDS = frozenset(("ROLL", "CLOSE", "LET ASSIGN", "LET EXERCISE", "HOLD", "DECIDE"))
ORDER_RE = re.compile(r"^(Buy back|Buy|Sell) (.+?) and (buy back|buy|sell) (.+?)( as one order)?$")
VERB_RE = re.compile(r"^(Buy back|Buy|Sell|Net)(?= )")
_NUMBER_RE = re.compile(r"[0-9]+(?:[.,][0-9]+)*")
_ESCAPE_RE = re.compile(r"([\\`*_\[\]<>|])")


def numbers_of(text: str) -> List[str]:
    """Every run of digits in ``text`` (with its inner dots and commas), sorted: what :func:`markdown` keeps."""
    return sorted(_NUMBER_RE.findall(text))


def escape(text: str) -> str:
    """Markdown's marks in a line's own words shown as themselves (a rule id with ``_`` never turns italic)."""
    return _ESCAPE_RE.sub(r"\\\1", text)


def _labelled(text: str) -> str:
    """``Why: your DTE21 fired`` -> ``**Why:** your DTE21 fired``, ``Net 0.05 credit`` -> ``**Net** 0.05 credit``;
    a line with neither is only escaped."""
    match = LABEL_RE.match(text)
    if not match:
        verb = VERB_RE.match(text)
        if verb:
            return "**%s**%s" % (verb.group(1), escape(text[verb.end():]))
        return escape(text)
    return "**%s:**%s" % (escape(match.group(1)), escape(text[match.end():]))


def _card_lines(text: str) -> List[str]:
    """One card line as list items: ``Buy 2 WMT Nov 20 105C and sell 2 WMT Jan 15 115C as one order`` becomes a Buy
    item and a Sell item, as the mockup shows the two legs; any other line is one labelled item."""
    order = ORDER_RE.match(text)
    if not order:
        return ["- " + _labelled(text)]
    second = order.group(3)[:1].upper() + order.group(3)[1:]
    return ["- **%s** %s" % (order.group(1), escape(order.group(2))),
            "- **%s** %s%s" % (second, escape(order.group(4)), escape(order.group(5) or ""))]


def _card_title(number: str, rest: str) -> str:
    """``#41  WMT covered call · ROLL · by Fri Nov 13`` -> ``**#41 WMT covered call** · `ROLL` · by Fri Nov 13``."""
    parts = rest.split(DOT)
    out = ["**#%s %s**" % (number, escape(parts[0]))]
    for part in parts[1:]:
        out.append("`%s`" % part if part in ACTION_WORDS else escape(part))
    return DOT.join(out)


def _replies(text: str) -> str:
    """``41d did it · 41s skip · 41c choices`` -> ``Reply `41d` did it · `41s` skip · `41c` choices``."""
    return "Reply " + REPLY_CODE_RE.sub(lambda m: "`%s`" % m.group(1), escape(text))


def _header(text: str) -> str:
    match = HEADER_RE.match(text)
    if not match:
        return escape(text)
    return "**%s**%s" % (escape(match.group(1)), escape(match.group(2) or ""))


def _status(text: str) -> str:
    """``Quiet checks 11:45, 14:15 · Next certain: Close · no message by Tue 17:30 ET means stopped``: the key in
    bold and the stop clause in italics."""
    before, _key, after = text.partition(STATUS_KEY)
    out = escape(before) + "**%s**" % STATUS_KEY + escape(after)
    return STOPPED_RE.sub(lambda m: "_%s_" % m.group(1), out, count=1)


def _book(text: str) -> List[str]:
    """``2 to decide · open P/L +$4,097.00 (+3.67 % of cost) · closed this year +$425.00`` (the Plan, a check) or
    ``Open P/L ... · closed this year ...`` (the Close): the P/L becomes the heading, the rest one line under it."""
    parts = text.split(DOT)
    pl = [part for part in parts if part.lower().startswith(("open p/l", "p/l not available"))]
    if not pl:
        return [escape(text)]
    rest = [part for part in parts if part not in pl]
    heading = "### " + escape(pl[0][:1].upper() + pl[0][1:])
    if not rest:
        return [heading]
    first = rest[0]
    first = first[:1].upper() + first[1:]
    words = [("**%s**" % escape(first)) if first.endswith("to decide") else escape(first)]
    words.extend(escape(part) for part in rest[1:])
    return [heading, DOT.join(words)]


def _alert_item(symbol: Optional[str], text: str) -> str:
    """``NVDA option at 8.90 (your TP50)`` under **NVDA** -> ``option at **8.90** (your TP50)``."""
    body = text
    if symbol and body.startswith(symbol + " "):
        body = body[len(symbol) + 1:]
        if body.startswith("at "):
            body = "stock " + body
    match = re.match(r"^(.*?\bat )([0-9][0-9.,]*)(.*)$", body)
    if match:
        return "- %s**%s**%s" % (escape(match.group(1)), match.group(2), escape(match.group(3)))
    return "- " + _labelled(body)


def _alerts(head: str, items: Sequence[str]) -> List[str]:
    """The broker-alert block: its heading, then one line per level grouped under its stock, then the Change,
    Remove and standing lines as they are."""
    title, _colon, inline = head.partition(":")
    levels = [part.strip() for part in inline.split(DOT) if part.strip()] + [item for item in items
                                                                          if not LABEL_RE.match(item)
                                                                          and "standing" not in item]
    others = [item for item in items if LABEL_RE.match(item) or "standing" in item]
    out = ["**%s**" % escape(title.strip())]
    groups: List[Tuple[str, List[str]]] = []
    for level in levels:
        symbol = level.split(" ", 1)[0]
        if not re.match(r"^[A-Z][A-Z0-9.]{0,9}$", symbol):
            symbol = ""
        if groups and groups[-1][0] == symbol:
            groups[-1][1].append(level)
        else:
            groups.append((symbol, [level]))
    for symbol, members in groups:
        lines = [_alert_item(symbol or None, member) for member in members]
        out.append(("**%s**\n" % escape(symbol) if symbol else "") + "\n".join(lines))
    if others:
        out.append("\n".join("- " + _labelled(item) for item in others))
    if levels:
        out.append("_These fire even if the desk is down._")
    return out


def _blocks(lines: Sequence[str]) -> List[str]:
    out: List[str] = []
    index = 0
    status_seen = False
    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        indented = [item.strip() for item in _indented_after(lines, index)]
        if not stripped:
            index += 1
            continue
        if index == 0:
            out.append(_header(stripped))
        elif stripped.startswith(ALERTS_HEAD) and ":" in stripped and (indented or " at " in stripped):
            out.extend(_alerts(stripped, indented))
            index += len(indented)
        elif CARD_RE.match(stripped):
            number, rest = CARD_RE.match(stripped).groups()  # type: ignore[union-attr]
            if indented:
                out.append("---")
                out.append(_card_title(number, rest))
                body = [item for item in indented if not REPLY_RE.match(item)]
                reply = [item for item in indented if REPLY_RE.match(item)]
                if body:
                    out.append("\n".join(line for item in body for line in _card_lines(item)))
                out.extend(_replies(item) for item in reply)
                index += len(indented)
            else:
                out.append("**#%s**%s" % (number, " " + escape(rest)))
        elif STATUS_KEY in stripped:
            if not status_seen:
                out.append("---")
            status_seen = True
            out.append(_status(stripped))
        elif stripped == CLOSING_LINE:
            out.append("_%s_" % CLOSING_LINE)
        elif stripped.lower().startswith(("open p/l", "p/l not available")) or " to decide" in stripped.split(DOT)[0] \
                or stripped.startswith("nothing to decide"):
            out.extend(_book(stripped))
        elif stripped.startswith(("Book:", "Data:", "Desk was off:")):
            out.append("> " + _labelled(stripped))
        else:
            out.append(_labelled(stripped))
            if indented:
                out.append("\n".join("- " + _labelled(item) for item in indented))
                index += len(indented)
        index += 1
    return out


def _indented_after(lines: Sequence[str], index: int) -> List[str]:
    out = []
    for line in lines[index + 1:]:
        if line.startswith("   ") and line.strip():
            out.append(line)
        else:
            break
    return out


def markdown(text: str) -> str:
    """The plain card message laid out in Markdown, or ``text`` unchanged when the layout would change a number."""
    if not isinstance(text, str) or not text.strip():
        return text
    result = "\n\n".join(_blocks(text.split("\n")))
    if numbers_of(result) != numbers_of(text):
        return text
    return result
