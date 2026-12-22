# Home Assistant Messages Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A daily summary and urgent alerts on the phone, and events on the Home Assistant bus.

**Architecture:** `meshlens/notify.py` holds pure rules (when, what) and a small `Messenger` that reads the database, sends and
remembers what was sent. The engine starts it in its own thread after each poll.

**Tech Stack:** Python stdlib, SQLite `meta` table, plain JavaScript, pytest.

**Spec:** docs/superpowers/specs/2026-12-22-insights-and-home-assistant-design.md (PR 2)

## Global Constraints

- Settings `reports.daily_notify`, `reports.alert_notify` (notify services) and `reports.ha_events` (bool), all off by default.
- Daily summary from 08:07 local, once per local day, score plus top three insights, never in quiet hours.
- Alerts after 5 minutes: unit or watched device not answering; watched device at a quarter of its usual speed or less.
- Quiet 22:00 to 07:30. A problem still open at 07:30 is sent then. One message per problem until it clears; at most one speed
  message per device in 24 hours, since link speed also falls when a device is idle.
- Events: `meshlens_channel_change`, `meshlens_mass_drop`, `meshlens_issue_opened`, `meshlens_issue_cleared` (high severity).
- A failed send is logged, retried after 5 minutes, and never blocks polling. The token is never logged.

## Review Focus

- MeshLens's own connection down, or its pings paused: no alerts.
- A unit that leaves the mesh and stops being pinged: still counts as down.
- A watched device that never answers ping: no alert.
- First run, or a restart: no burst of old events, no repeated alerts.
- A channel "change" to the same channel: no event.

### Task 1: rules

**Files:** Create `meshlens/notify.py`, `tests/test_notify.py`

**Produces:** `quiet(now)`, `daily_due(now, last_day)`, `daily_message(analysis) -> (title, text)`,
`offline(pings, targets, now, open_keys) -> set[key]`, `slow(samples, rates, now) -> {mac: spell}`,
`step(state, current, now) -> (state, to_send)`, `new_events(state, analysis, changes) -> (state, [(type, data)])`.

- [x] Failing tests, implement, pass

### Task 2: sending

**Files:** Modify `config.py`, `weekly.py` (`_post` can skip the certificate check), `engine.py`; test `tests/test_notify.py`

**Produces:** `Messenger(cfg, analysis, token, poster=None).run(now) -> None`

- [x] Failing tests: off by default, once a day, alert once, retry after failure, events only when on; implement, pass

### Task 3: settings, help and docs

**Files:** Modify `app.js`, `help.html`, `CHANGELOG.md`, `docs/10-decisions.md`, `docs/13-development.md`

- [x] Settings page saves the three settings; full test suite; try it against a local stand-in for Home Assistant; pull request
