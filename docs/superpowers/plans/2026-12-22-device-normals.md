# Device normals Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Judge each device against its own learned normal, add rough patches / leftover listings / struggling-unit joins / 6 GHz edge, merge paired addresses, explain any moment ("what happened at"), and produce a weekly report.

**Architecture:** Pure modules over dicts (`normals.py`, `episodes.py`, `story.py`, `weekly.py`), tested without a DB like `journeys.py`. Normals are learned hourly into `device_normals` and read by `analysis.analyse`. Web adds endpoints and device-page / report-page sections.

**Tech Stack:** Python 3.12, aiohttp, SQLite, vanilla JS (existing UI kit), pytest (`.venv\Scripts\python -m pytest`).

**Spec:** `docs/superpowers/specs/2026-12-22-device-normals-design.md`

## Global Constraints

- Read-only towards the router (D-04). No new router commands.
- Normals need >= 7 days of daily summaries before they change any issue; learning window 28 days.
- Mobile "well above normal" = period count >= 3x its median per day AND > its 90th percentile AND >= 2x the fixed threshold.
- Rough patch = >= 3 joins within 120 s, merged when they touch.
- Leftover listing = same device on 2 units in the same poll (±30 s) for >= 3 polls running, old unit's connected_s rising.
- Struggling unit = ping loss >= 3 of 30 or p95 > 150 ms in that minute; medium when >= 5 joins in the period.
- 6 GHz edge = on 6 GHz at <= -72 dBm, then on 2.4 GHz within 10 min.
- Regular pattern = >= 4 bursts starting at the same minute past the hour (±2 min).
- Weekly phone message off by default; Monday 08:07 local, once per ISO week.
- Plain-English copy, British spelling, same tone as existing issues.

## Review Focus

1. Device with < 7 days of history (new phone): must fall back to today's fixed rules except mobile flapping, which is suppressed — test in Task 3.
2. Paired-address merge must not merge two different phones that happen to share a name ("iPhone") — require adjacent last byte AND same first five bytes AND randomised — test in Task 1.
3. Story for a time with no data (MeshLens down): says so instead of an empty list — test in Task 5.
4. Old `daily_device_summary` rows without `patches` (NULL) must not crash learning — test in Task 2.
5. Unit names missing (unit removed from mesh) in episodes/story: fall back to the MAC — test in Task 4.

---

### Task 1: Kinds and paired addresses (`normals.py` part 1)

**Files:** Create `meshlens/normals.py`; Test `tests/test_normals.py`

**Interfaces — Produces:**
- `device_kind(dev: dict) -> str` returning `"mobile" | "fixed" | "gadget" | "unknown"`; `user_type` wins, then `dtype`, name, vendor.
- `address_pairs(devices: list[dict]) -> dict[str, str]` alias mac -> canonical mac (canonical = more `samples`/later `last_seen`).
- `canonicalise(rows: Iterable[dict], pairs: dict[str, str]) -> list[dict]` rewrites `mac`.

- [ ] Tests: `test_kind_phone_from_dtype` ("phone / tablet" -> mobile), `test_kind_user_type_wins`, `test_kind_roku_fixed`, `test_kind_lwip_gadget`, `test_pairs_mlo_adjacent` (…a8:ec/…a8:ed, same name, randomised -> paired), `test_pairs_not_same_name_only` (two "iPhone" with unrelated MACs -> not paired), `test_pairs_not_if_not_randomised`.
- [ ] Run, fail; implement; run, pass; commit.

### Task 2: Learning normals + storage

**Files:** Modify `meshlens/normals.py`, `meshlens/store/db.py`, `meshlens/engine.py`; Test `tests/test_normals.py`

**Interfaces — Produces:**
- `learn(daily: list[dict], samples: list[dict], patches: dict[str, list[float]], now: float) -> dict[str, dict]` per mac: `days, disc_median, disc_p90, patch_median, patch_p90, units {mac: share}, bands {band: share}, rssi_median, hours [24 shares online], patch_hours [24 counts], ready (days>=7)`.
- db: `device_normals_get() -> dict[str, dict]`, `device_normals_put(normals: dict, now: float)`, `daily_device_summary.patches` column (ALTER if missing), `station_samples_window(since, step=300)` thinned sample rows.
- engine: `learn_normals()` called hourly from `_loop`, and once at start if table empty.

- [ ] Tests: `test_learn_medians`, `test_learn_not_ready_under_7_days`, `test_learn_null_patches_ok`, `test_learn_unit_shares_sum_to_1`.
- [ ] Run, fail; implement; run, pass; commit.

### Task 3: Rules consult kind and normal

**Files:** Modify `meshlens/analysis.py`, `meshlens/engine.py`; Test `tests/test_analysis.py`

**Interfaces — Consumes:** Task 1–2. `analyse(..., normals: dict | None = None, pairs: dict | None = None)`.

- flapping becomes one issue per device: evidence lists count, bursts, first/last; `extra`: `bursts`, `vs_normal`.
- mobile: no flapping/weak_signal/slow_link unless well above normal → `"dropping_more"` (medium) "X is dropping far more than usual".
- fixed/gadget at its normal → low, evidence "This has been its normal for N days".
- regular pattern → evidence "drops every N h at :MM: looks like a timer or scheduled check"; `pattern` field.
- `moved_unit` (low) for fixed devices on a unit < 10% share for > 1 h.

- [ ] Tests: `test_phone_roaming_not_flagged`, `test_phone_far_above_normal_flagged`, `test_new_phone_no_normal_suppressed`, `test_flapping_grouped_once_per_device`, `test_fixed_at_normal_is_low`, `test_regular_pattern_detected`, `test_fixed_moved_unit`.
- [ ] Existing `test_analysis.py` still passes. Commit.

### Task 4: Episodes (`episodes.py`) and their issues

**Files:** Create `meshlens/episodes.py`; Modify `meshlens/analysis.py`; Test `tests/test_episodes.py`

**Interfaces — Produces:**
- `rough_patches(events) -> dict[mac, list[{from, to, joins, units, bands}]]`
- `leftover_listings(samples) -> list[{unit, mac, from, to}]`
- `struggling_joins(events, pings, unit_ip_label) -> list[{unit, mac, ts, lost, p95}]`
- `six_ghz_edge(samples) -> list[{unit, mac, ts, rssi, fell_at}]`
- analysis rules `rough_patches` (device), `leftover_listing` (unit, low), `joined_struggling_unit` (unit), `six_ghz_edge` (unit, low). Pings are mapped to units by node IP (`units[].ip`) or label.

- [ ] Tests: one positive + one negative per function, using the 20 Dec 17:54 shape (Garden → Main 5 → First Floor 2.4 in 76 s); `test_unknown_unit_name_falls_back`.
- [ ] Run, fail; implement; run, pass; commit.

### Task 5: What happened at (`story.py`) + API

**Files:** Create `meshlens/story.py`; Modify `meshlens/web/server.py`; Test `tests/test_story.py`, `tests/test_web.py`

**Interfaces — Produces:** `story(mac, at, span, events, samples, pings, units, names) -> {headline, steps: [{ts, text, tone}], units_health: [...], internet: {...}, no_data: bool}`; `GET /api/devices/{mac}/story?at=&span=` (span default 1800, max 7200), including paired addresses.

- [ ] Tests: `test_story_hops_headline` (3 hops in 76 s → headline mentions "changed units 3 times"), `test_story_no_data`, `test_story_struggling_unit_mentioned`, web `test_story_endpoint`.
- [ ] Run, fail; implement; run, pass; commit.

### Task 6: Device page UI

**Files:** Modify `meshlens/web/server.py` (device JSON gains `kind`, `normal`, `aliases`, `patches`), `meshlens/web/static/views.js`, `meshlens/web/static/guidance.js`, `meshlens/web/static/help.html`

- Kind selector (Mobile / Fixed / Smart gadget / Let MeshLens guess) writing `user_type` as `mobile|fixed|gadget|""`; "Normal for this device" card; rough patch list with Explain links; "What happened at…" date-time input + Explain → renders story.
- Help entries: `issue-dropping_more`, `issue-rough_patches`, `issue-leftover_listing`, `issue-joined_struggling_unit`, `issue-six_ghz_edge`, `issue-moved_unit`.
- [ ] Test `test_device_json_has_normal_and_kind` in `tests/test_web.py`; browser check against a scratch copy of the live DB. Commit.

### Task 7: Weekly report + optional HA message

**Files:** Create `meshlens/weekly.py`; Modify `meshlens/web/server.py`, `meshlens/web/static/report.js`, `meshlens/web/static/report.html`, overview link in `index.html`/`app.js`, `meshlens/config.py` (`ReportsConfig.weekly_notify: str = ""`), `meshlens/engine.py`, `docs/10-decisions.md` (D-40..D-42); Test `tests/test_weekly.py`

**Interfaces — Produces:** `weekly(daily_rows, issues_log, normals, patches, pings, unit_names, now) -> {headline, score_now, score_prev, above_normal: [...], worst: [...], units: [...], patch_hours: [24], new_issues, resolved}`; `GET /api/weekly`; engine sends `homeassistant` notify once per ISO week when `reports.weekly_notify` set.

- [ ] Tests: `test_weekly_headline`, `test_weekly_above_normal_lists_device`, `test_weekly_notify_once_per_week` (fake sender).
- [ ] Run, fail; implement; run, pass; full suite; commit.
