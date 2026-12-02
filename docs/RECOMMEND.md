# Recommendations

From release 2.0 the desk can say what to do with each position you hold: roll, close, hold with one broker alert,
let an assignment happen, or decide yourself. It is one table over facts the desk already computes: the exit rules you
adopted (each fired rule's verdict and plan) and the roll analysis priced against your structuring criteria. There is
no model and no score.

This desk never places, modifies or cancels orders. An exit alert tells you which of your adopted rules fired and why; you act in your brokerage account.

## Off until you switch it on

Recommendations are off until both hold: `[recommend] enabled = true` in `structuring.toml`, and the `recommend-v1`
disclosure in `desk.toml`'s `disclosures_acknowledged`. Say "recommend on" to the Desk Lead: it runs
`rec.py recommend on --owner-tapped` (your tap) and then `ack.py config --owner-tapped`. "recommend off" switches it
back. Off, the same cards are posted as facts only: what fired, what the roll analysis found, and the broker alert,
with no action word.

```text
python3 /workspace/aegis-grok-desk/scripts/rec.py recommend on --owner-tapped --desk-root /workspace/aegis-desk
```

## The table

One action per held group, first match wins (`scripts/aegis_desk/recommend.py`, tested line by line in
`tests/fixtures/recommend/cases.csv`). "At risk" is an option leg inside the force window (`expiry_force_days`
trading days before its expiry) that is in the money, or whose moneyness is unknown.

| Row | When | Card |
| --- | --- | --- |
| 1 | the group is quarantined, or its quotes are worse than `min_quote_grade` outside the window | CHECK DATA |
| 2 | a fired rule's plan is close | CLOSE |
| 3, 4 | a short at risk tagged `#assign-ok`, or a long at risk tagged `#exercise-ok` | LET ASSIGN, LET EXERCISE |
| 4a | inside the window, the quotes or the stock price are unusable | DECIDE |
| 5, 6 | an exit signal (`exit_signal_action` close or decide) | CLOSE, DECIDE |
| 7 to 9 | a short at risk: a roll passed, rolls not priced, or no roll passes | ROLL, DECIDE, CLOSE |
| 10, 11 | a long at risk: a roll your rule asks for passed, else close | ROLL, CLOSE |
| 12 to 15 | a roll review: a roll passed, not priced, none passes (fallback close or hold) | ROLL, unpriced line, CLOSE, HOLD |
| 16 | a watch | HOLD |
| 17 | nothing fired | on track (one line) |

A card inside the force window is **forced**: it comes first, is posted at every run until you answer it, and cannot
be skipped. Its `s` reply means "let it happen", which asks your tap.

## The settings

All optional, in `[recommend]` of `structuring.toml`:

| Key | Default | What it does |
| --- | --- | --- |
| `enabled` | `false` | the switch above |
| `min_quote_grade` | `"C"` | quotes worse than this grade give a CHECK DATA card instead of advice |
| `expiry_force_days` | `1` | the force window, in trading days before expiry |
| `no_roll_fallback` | `"hold"` | a roll review where no roll passes: `hold` (one broker alert) or `close` |
| `exit_signal_action` | `"close"` | an exit signal whose plan is a hold review: `close` or `decide` |

## Your replies

Every card has a number that is never reused. Answer with the number and one letter:

| Reply | Means |
| --- | --- |
| `41d` | did it (the Desk Lead asks for both prices, the leg you close first: `41d 3.50 3.57`); on a HOLD card, alert set |
| `41s` | skip, until the card changes materially; on a forced card, let it happen (your tap) |
| `41c` | other choices (the roll analysis, read-only) |
| `41u` | undo your last reply on that card today (not "did it") |
| `45r` | retry an unpriced line |
| `41` | show the card again |

`rec.py reply` resolves your message and writes nothing; it never guesses a card you did not name, so a message of
prices alone is refused ("put the card first"). "Did it" drafts the `positions.csv` lines from the prices you give;
the Desk Lead saves them only through the positions save card. A part fill (`41d 1@3.50 3.57`) keeps the card open.
A net alone (`41d 0.07`) saves nothing and shows the code to type; `41d 0.07 est` splits it from the posted quote
(refused more than 0.50 a share from the card's net) and tags the rows `#split-est`.

## When a card comes back

One rule, `changed_materially`: a skipped card or a HOLD you set the alert for stays quiet until its action or reason
changes, or its net moves more than the larger of 0.10 a share and 20 % of the net you saw. A one-cent drift every
run never brings it back; a TP80 close skipped on Wednesday that becomes an expiry close on Friday does. The Close
lists every reply of the day with its undo code.

## Guardrails

- Routines never run `rec.py`; the step allowlist does not contain it.
- `rec.py done`, `rec.py let-happen` and `rec.py recommend` refuse without `--owner-tapped`: your tap signs them.
- No tool writes `positions.csv`. The draft is saved verbatim, after your tap, as any position change.
- Every number on a card is a number a tool printed, checked by the recommendation lint before the message posts.
