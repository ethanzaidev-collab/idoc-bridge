# IDoc bridge

[![tests](https://github.com/ethanzaidev-collab/idoc-bridge/actions/workflows/tests.yml/badge.svg)](https://github.com/ethanzaidev-collab/idoc-bridge/actions/workflows/tests.yml)

An integration bridge between an ERP that speaks IDoc and a warehouse system that speaks REST. Deliveries go out, goods issues and stock corrections come back, and a lost answer, a repeat, a wrong order of arrival or a killed process neither loses a shipment nor makes a second one. Python, FastAPI and OpenUI5.

> *This is a personal demo project on synthetic data.* **It has never been connected to a real SAP system or to SAP Integration Suite.** The ERP and the warehouse are stand-ins written for it. What was run is under [Results](#results), what was not under [Known limits](#known-limits). There is no AI in it.

## Demo

![The list of deliveries: each one drawn as a line with stations, broken where it is stuck](docs/images/deliveries.png)

`python -m demo` plays a morning with twelve deliveries in which most things go wrong once, up to a bridge that is killed halfway. The page then shows how far each one got.

| A dead letter: what came in, what goes out, what was tried | Three sides, line by line |
|---|---|
| ![Dead letter](docs/images/dead_letter.png) | ![Reconciliation](docs/images/reconciliation.png) |

## What it does

- **Reads and writes IDocs** as XML and as flat files: `SHPORD` and `SHPCON` on `DELVRY03`, `MBGMCR03`, and status records. It is a [documented subset](docs/idoc-subset.md), with a source for every field. An error names the line or the position, the field and the reason.
- **Translates** plant, storage location, warehouse number and units with a value mapping. A value without an entry is not guessed; the message waits for a person.
- **Counts exactly.** Quantities are fractions, never floats. 55 of 60 pieces are 4.58333… cartons, which an IDoc field with three decimals cannot hold, so that goes to a person and is not rounded.
- **Keeps the order** within one delivery and works on different ones in parallel. A change that arrives before the order it changes still wins.
- **Tries again** with growing pauses, then puts the message with the dead letters, where it can be looked at and sent again.
- **Reports back** to the ERP how far each IDoc has come, as `EDI_DS40` records with the usual status values.
- **Reconciles** what the ERP wants, what the warehouse shipped and what the ERP has posted.
- **Shows it all** in an OpenUI5 monitor: every delivery's way, original and translation, history, mappings, refused files, audit trail.

[A page of its own](docs/integration-suite.md) compares these mechanisms with those of SAP Integration Suite, and says where a similar name means something else.

## How it works

```
 ERP                       bridge                              warehouse
  │  SHPORD, ORI/CHA/DEL     │                                     │
  ├─────────────────────────►│ store, then answer 202              │
  │                          │ translate, store the request        │
  │                          ├── PUT /v1/orders/{ref}, revision ──►│ one order per ref
  │◄── status record 12 ─────┤                                     │
  │                          │◄──────────── shipment.confirmed ────┤
  │◄── SHPCON, PGI ──────────┤ store, then answer 202              │
  │◄── MBGMCR ───────────────┤◄──────────────── stock.adjusted ────┤
```

Everything is in one SQLite database. "The order was accepted" and "tell the ERP" are committed in one transaction. Workers take messages under a lease. When one dies, another takes over after the lease has run out; if the first was only frozen, its late result is not written.

What is sent on is **fixed and stored before the first attempt**, together with what the receiver recognises it by: reference and revision for the warehouse, a message ID for the ERP. Every further attempt sends the same again.

### What is guaranteed, and on what it rests

Between two systems there is no "exactly once" delivery. What there is:

1. **Nothing accepted is lost.** After a 202, a message ends as delivered, as replaced by a newer one, or in front of a person. This needs senders that repeat until they get the 202, and the database file to survive.
2. **Everything is delivered at least once.** After a lost answer, the bridge has to ask again.
3. **The receiver makes it happen once.** The warehouse must keep one order per reference, change nothing when the same revision comes again, refuse older ones, and remember that after shipping. The ERP must recognise a repeated message ID. For a goods movement nothing else protects you: its data does not show that it is a repeat.

If your warehouse creates a new order with every request, point 3 is gone, and no bridge can bring it back. The crash test includes such a warehouse, and it ships twice.

## Safety

| What could go wrong | What stops it |
|---|---|
| The answer to an order is lost | The same reference and revision are sent again; the warehouse has the order already. |
| All answers are lost and the message is given up, but the goods leave | The confirmation of the shipment proves that the order had arrived. The dead letter settles itself. |
| Somebody corrects a mapping and replays an order that had arrived after all | The new content gets a new revision, which replaces the order instead of adding one. After the shipment it is refused. |
| The same, for a goods movement | As long as it may have arrived, exactly the same document is sent, not a new translation. |
| Two events confirm one delivery | One goods issue is posted, the other event waits for a person. |
| A message kills every worker that touches it | After a set number of attempts it is a dead letter. |
| Hostile XML | A document type declaration is refused, so there are no entities to expand or fetch. Size, depth, text length and number of segments are limited. |
| A segment moves in another release | A flat file with a segment version whose layout was not confirmed is refused, not misread. |
| Hostile text on the page | Every control escapes; the Content-Security-Policy allows no inline script. Four hostile texts are tried in Chrome on every page. |
| The wrong person replays | Four roles with separate rights, tokens stored as hashes. A test tries every route with every role. An ERP's token can only send for its own partner number. |
| Nobody knows who changed the mapping | Replays, closings and mapping changes need a reason. The audit table refuses updates and deletions. |

## Results

Measured on 26 December 2026 with Python 3.14 on Linux. Every number comes from the command named above it.

### Killed at every moment

`python -m evals.crash` runs eight scenarios undisturbed and notes every moment they pass: before and after each commit, before each request, after each answer. Then it runs them once per moment and kills the process there with SIGKILL. A new process carries on, and the end must equal that of the undisturbed run. The judge is [a check](evals/check.py) that sees only the records of the two stand-ins and imports nothing from the bridge.

<!-- crash: start -->
| Killed | Same end | Runs |
|---|---:|---:|
| Before a commit | 128 | 128 |
| After a commit | 128 | 128 |
| Request about to be sent | 36 | 36 |
| Request carried out, answer on its way | 36 | 36 |
| Answer received, not stored | 32 | 32 |
| At one to three random times | 80 | 80 |
| **All** | 440 | 440 |

| Scenario | Same end | Runs |
|---|---:|---:|
| Ordered, shipped, posted | 41 | 41 |
| Two flat files, one shipped short, everything sent twice | 65 | 65 |
| Changed, then deleted | 66 | 66 |
| The change arrives before the order | 43 | 43 |
| Two stock corrections | 34 | 34 |
| Mapping missing, added, replayed | 56 | 56 |
| Refused by the warehouse, corrected, replayed | 59 | 59 |
| Order arrived, all answers lost, given up, replayed | 76 | 76 |

440 runs, 527 kills, 0 with another end than undisturbed. In 225 of them the warehouse got a request a second time.
<!-- crash: end -->

A test like this is worth what it notices. `python -m evals.crash --weakened` runs two of the scenarios with one rule taken out. Undisturbed, each of these versions is right; under the kills each must go wrong:

<!-- weakened: start -->
| Weakened: one rule taken out | Wrong ends | Runs | For example |
|---|---:|---:|---|
| Answers before it has stored | 1 | 55 | never arrived at the warehouse |
| Marks a message as sent before sending it | 10 | 65 | posted 0 times |
| A new message ID for every attempt | 9 | 55 | posted 2 times |
| Never takes over from a dead worker | 33 | 77 | not finished after 12 seconds |
| A warehouse that starts a new order with every request | 3 | 55 | 2 orders at the warehouse |
<!-- weakened: end -->

### Everything at once

`python -m evals.storm` plays random mixtures of repeats, reordering, faults, deaths and replays in one process, where a death is an exception and only the database survives:

> 2,000 storms: 7,874 deliveries, 6,756 changes and deletions, 4,079 shipments, 7,878 stock corrections; 97,898 repeats, 24,092 faults, 6,556 deaths, 1,035 replays. **0 with something lost, doubled or wrong.**

`python -m evals.fuzz` damages valid IDocs and feeds them to both parsers. A file must be refused with a readable reason, or understood and survive being written and read again in both formats:

> 200,000 damaged files: 176,901 refused with a reason, 23,099 still understood, **0 neither.**

### Do the tests notice?

`python -m evals.mutants` breaks one rule at a time in a copy of the source: 54 mutants in deduplication, order, retries, dead letters, replay, reconciliation, quantities, parsers and access. The tests notice all of them. In the first round four survived. One was harmless, because a second check caught it. For the other three, tests were added or widened, for example for a web page that answers in place of the receiver and for an IDoc created later with a lower number.

**Found on the way:** when the ERP changed a delivery after it had been shipped, the confirmation did not mark the quantity as different, and the ERP stand-in refused to post it. A test of the reconciliation brought it up.

**Not measured:** throughput, very large databases, loss of power.

## Run it

Needs Python 3.11 or newer. No keys, no Docker, no SAP system.

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python -m demo --once          # the whole story in the terminal, in about ten seconds
```

The page is built from the `@openui5` packages on npm, without a CDN. This needs Node 22 and about 400 MB of disk:

```bash
(cd ui && npm ci && npm run build)
python -m demo                 # then open http://127.0.0.1:8320 with one of the tokens it prints
```

There, add the mapping for `DE03/0002`, then send deliveries 80007, 80008 and 80009 again.

As a service: `python -m idoc_bridge token erp-800 --role erp --partner ERPCLNT800` and the same with `--role warehouse`, `viewer` or `operator` issue tokens, `python -m idoc_bridge serve` starts it. The settings are in [.env.example](.env.example). IDocs go to `POST /idocs`, events of the warehouse to `POST /warehouse/events`.

## Tests

```bash
pip install -r requirements-dev.txt
ruff check . && ruff format --check . && mypy
python -m pytest -q
python -m evals.crash && python -m evals.crash --weakened
python -m evals.storm && python -m evals.fuzz && python -m evals.mutants
```

458 tests, among them all 24 orders in which four messages about one delivery can arrive, each twice, and all 21,632 cases of a small world in which the reconciliation is compared with rules written down a second time. The page has 9 more in Chrome: `pip install -r requirements-e2e.txt && python -m pytest -q tests/e2e`.

## Known limits

- **No real SAP system.** Nothing here shows that a real system would post these IDocs. Its inbound processing checks more than the stand-in does.
- **SAP's help pages were not read.** They refuse automated access. The IDoc facts come from public copies of the data dictionary and from interface descriptions of companies that use these IDocs; [the list](docs/idoc-subset.md) also names what could not be confirmed.
- **Both stand-ins have the same author as the bridge.** The ERP's writes IDocs with code and offsets of its own, but a shared misunderstanding would show nowhere.
- **The transport is a plain HTTP POST.** A real ERP sends through one of its ports (RFC, HTTP or file), and that connection is not here.
- **A small part of `DELVRY03`:** no handling units, batch splits, serial numbers or partial shipments. One delivery per IDoc, one confirmation per delivery. `DELVRY07` with its long material number is not read. Flat files must be UTF-8.
- **A change is taken for the complete delivery.** If your ERP sends only what changed, this logic is wrong.
- **An IDoc that was stored but not posted** (status 51) is known to the ERP only. The bridge does not hear of it; the reconciliation shows it.
- **Reconciliation reads two complete lists,** which a real ERP would have to provide.
- **SQLite and one machine.** Workers in several processes can share the database, machines cannot.
- **Nothing is ever deleted,** ship-to addresses included, and the database is not encrypted.
- **Tokens do not expire,** and there is no TLS and no limit on the number of requests. Put a proxy in front.

## Adapting it to your business

- **Values:** `config/mapping.toml` fills an empty database, after that they are changed in the monitor.
- **Another warehouse:** `idoc_bridge/client.py` has one method for orders. What the other side must promise is [above](#what-is-guaranteed-and-on-what-it-rests). If it cannot, look the order up before you send it again, and accept the gap that remains.
- **More fields or segments:** a line in `idoc_bridge/idoc/layout.py`, with the length from your own system (transaction WE60), and its use in `documents.py`.
- **`WHSORD` and `WHSCON`:** other message types on the same basic type, two constants in `layout.py`.

## Project layout

```
idoc_bridge/
  idoc/            layout.py (records, segments, fields), xml.py, flat.py, model.py (structure and errors)
  documents.py     what the IDocs mean: shipping order, confirmation, goods movement
  mapping.py       values and units, there and back, control totals
  engine.py        the queue: accept, translate, send, retry, dead letters, replay
  client.py        requests, and what an answer or its absence means
  reconcile.py     three sides, line by line
  api.py, access.py, views.py, store.py, faults.py (the moments a crash is tried at)
mocks/             the stand-ins for ERP and warehouse, and the ways they can misbehave
evals/             crash.py, weakened.py, storm.py, fuzz.py, mutants.py, check.py (the independent judge)
demo/              the story
ui/                the OpenUI5 app
docs/              the IDoc subset with sources, the comparison with Integration Suite
```

## License

MIT, see [LICENSE](LICENSE). The page is built with OpenUI5 (Apache 2.0) from npm; no SAP package is part of this repository.

SAP and other SAP products are trademarks of SAP SE. This project is not affiliated with or endorsed by SAP.
