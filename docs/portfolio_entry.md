# Portfolio entry

The fields below are kept within the limits of a typical portfolio form: a title of up to 70 characters, a role of up to 100, a description of up to 600, and up to five skills. For forms that take only 40 and 300 characters for title and description, a shorter pair is here as well. The figures come from the runs recorded in the README. Keep them and the test count in step with it.

## Title

IDoc to REST Bridge: ERP Deliveries to a Warehouse, Nothing Twice

(65 characters)

Shorter: IDoc Bridge between ERP and Warehouse (37 characters)

## Your role

Integration Developer (personal demo project, built end to end)

(63 characters)

## Description

A bridge between an ERP that speaks IDoc and a warehouse that speaks REST. Deliveries go out, goods issues and stock corrections come back. Lost answers, repeats, wrong order and crashes neither lose a shipment nor make a second one: 440 crash runs with real killed processes, each with the same end as undisturbed. IDocs as XML and flat file, value mapping, retries, dead letters with replay, three-way reconciliation, OpenUI5 monitor. 458 automated tests. Personal demo on synthetic data; both systems are stand-ins, no real SAP system was used.

(547 characters, plain text)

Shorter:

IDoc to REST bridge between an ERP and a warehouse: value mapping, retries, dead letters, reconciliation, OpenUI5 monitor. Killed at every step in 440 runs, nothing lost or shipped twice. Personal demo, synthetic data, stand-ins instead of a real SAP system.

(258 characters)

## Skills to tag

SAP IDoc, System Integration, Python, SAPUI5 / OpenUI5, REST API

Pick the closest names the form offers.

## Content, in this order

1. Cover image: `docs/images/deliveries.png` (every delivery drawn as a line, broken where it is stuck).
2. `docs/images/dead_letter.png` (what came in, what goes out, what was tried)
3. `docs/images/reconciliation.png` (three sides, line by line)
4. Link: https://github.com/ethanzaidev-collab/idoc-bridge

All are 2880x1800 and taken from the running demo with `tools/screenshots.py`. The companies in them (Karstholm Climbing, Velrika Outdoor, Tarnfeld Sport, Osmund & Pike) are invented.

## Longer description

Too long for the portfolio form. For a proposal, a cover letter or a profile that allows more.

**Problem.** An ERP sends deliveries to a warehouse system and waits for the goods issue. Between them, networks fail, answers get lost, messages come twice or in the wrong order, and processes die. Then a shipment is missing, or it leaves twice, and nobody can say where it went wrong.

**Solution.** The bridge stores every IDoc before it answers, translates it with a value mapping, and fixes the request before the first attempt, so that every further attempt is recognisable as the same one. Messages about one delivery keep their order, others run in parallel. A value without a mapping, a refusal or a quantity that cannot be expressed exactly goes to a person, who corrects the cause and sends the message again; that is recorded with name and reason and does not ship twice. A reconciliation compares what the ERP wants, what the warehouse shipped and what the ERP posted, line by line.

**Result.** The process was killed at every commit and every request of eight scenarios, 440 runs in all, and each ended as the undisturbed run did, judged by a check that only sees the records of the two systems outside. Five weakened versions, each with one rule taken out, fail the same test. 2,000 random storms of faults, repeats and crashes lost and doubled nothing. 54 deliberate bugs were all noticed by the 458 tests. The guarantee rests on a warehouse that keeps one order per reference; the documentation says so, and a test shows what happens without it.

**Stack.** Python, FastAPI, SQLite, IDoc (SHPORD, SHPCON, MBGMCR as XML and flat file), OpenUI5, Playwright, GitHub Actions.

This is a personal demo project on synthetic data. The ERP and the warehouse are stand-ins written for it. It has not been connected to a real SAP system or to SAP Integration Suite.
