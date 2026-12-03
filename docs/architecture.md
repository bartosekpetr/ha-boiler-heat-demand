# Architecture — the components of `boiler_heat_demand` and how data moves between them

What this integration is made of, which surface each module owns, and which way
data flows across every edge — from a thermostatic radiator valve's `climate`
state to a relay service call, and back.

*Diagram current as of `b3e372c` — 2026-12-03.* Kept up to date by the
"Architecture diagram upkeep — HA boiler demand" routine, which re-checks this
file against the commits made since that baseline whenever work happens in the
project.

Derived entirely from this repository: `custom_components/boiler_heat_demand/`,
`tests/`, `scripts/`, `.github/workflows/` (`validate.yml`, `release.yml`,
`release-rc.yml`), `README.md`, `docs/releases.md`, `AGENTS.md` and
`CONTRIBUTING.md` at commit `b3e372c` ("Release candidate 0.6.2-rc.2";
`manifest.json` version `0.6.2-rc.2`). Since the previous baseline
`b837a74` the control loop did not change at all: the only commit touching
integration code is `f225753`, which adds `learning.describe_model` and publishes
its output as attributes on the *Rooms learned* sensor (§4.3, §4.6). What did
change is outside the loop and is new to this document — a **release pipeline
that publishes this repository to the world with nobody acting** (§5.1).

That pipeline has since run on its own. The whole of `9a41cbf..b3e372c` is two
`github-actions[bot]` commits that rewrite one quoted version string, and the two
annotated tags `v0.6.2-rc.1` and `v0.6.2-rc.2` that now sit on `main` — the first
output of the mechanism §5.1 describes, produced with nobody in the repository
acting. No component, responsibility or edge changed, so §1–§4 and §6 are carried
forward byte-for-byte; what moved is §8's confidence rows for the pipeline, now
that two candidates exist to read, and one property of §5.1 that re-checking the
triggers made sharper — `Validate` has no path filter, so **this very commit, which
changes nothing but this file, is releasable**. **No live
Home Assistant, boiler, relay or valve was touched.** Every edge below is
marked `measured-by-test`, `observed-only` or
`inferred` in §8, and the places that were never probed are named there rather
than drawn as if they had been.

**Ten Python modules plus one browser module, one config entry per relay, one
Home Assistant device ("Automated Boiler"), eleven entities, zero runtime
dependencies** (`manifest.json` `"requirements": []`). The control
loop is a single `async` evaluation, serialised behind a lock, that reads the
Home Assistant state machine and writes exactly one thing: a `turn_on` /
`turn_off` service call on a relay entity. Two further Python files live in
`scripts/`: they are release tooling, never imported by the integration and
never loaded by Home Assistant (§2, §5.1).

---

## 1. The whole system

```
  OUTSIDE THIS INTEGRATION — each line below is a Home Assistant entity or service
  ┌──────────────────────────────────────────────────────────────────────────┐
  │  TRV integration (Zigbee2MQTT / ZHA / Z-Wave / Matter / anything)        │
  │      climate.*   hvac_mode · hvac_action · current/target temperature    │
  │      sensor.* %  the device's PID heating demand, if it has one          │
  │  Room sensor (optional)      sensor.*, device_class temperature          │
  │  Outdoor sensor (optional)   sensor.* or weather.*                       │
  │  Relay                       switch.*  or  input_boolean.*               │
  │  notify.<service> (optional) critical-alert delivery                     │
  │  GAS BOILER                  behind the contact — NEVER read, NEVER      │
  │                              addressed. The loop ends at the relay.      │
  └─────┬──────────────────────────────────────┴─────────────────┴───────────┘
        │ states                               ▲ turn_on/off     ▲ notify
        ▼                                      │                 │
  ┌─────┬──────────────────────────────────────┴─────────────────┴───────────┐
  │  HOME ASSISTANT CORE                                                     │
  │  state machine + state_change events · entity/device/area registries     │
  │  Store  .storage/boiler_heat_demand.<entry_id>.learning                  │
  │  persistent_notification · issue_registry (Repairs) · http · frontend    │
  └─────┬──────────────────────────────────────┴─────────────────┴───────────┘
        │ tracked state changes +              ▲ service call,   ▲ alert
        │ a 30 s tick                          │ store, issues   │
        ▼                                      │                 │
  ┌─────┬──────────────────────────────────────┴─────────────────┴───────────┐
  │  controller.py — BoilerController            ONE PER CONFIG ENTRY        │
  │  the ONLY component that reads HA state and writes the relay             │
  │                                                                          │
  │  start() ──┬─ async_track_state_change_event  (entity list FIXED here)   │
  │            ├─ async_track_time_interval 30 s                             │
  │            └─ async_at_started  (defers the first run at boot)           │
  │                                                                          │
  │  async_evaluate() ─ asyncio.Lock ─ _guarded_evaluate()  catches ALL      │
  │         │                                                                │
  │         ├──▶ demand.py    PURE, no HA imports                            │
  │         │      _snapshot ▸ aggregate_room ▸ demand_met ▸ decide          │
  │         ├──▶ learning.py  PURE, no HA imports                            │
  │         │      observe() ▸ learned_call()  — refines, never overrides    │
  │         ├──▶ devices.py   pid_entity_for_climate, EVERY cycle            │
  │         │                                                                │
  │         ├─ _command()      ──▶ relay service call                        │
  │         ├─ _check_relay()  ──▶ relay_unavailable / relay_stuck alerts    │
  │         ├─ _raise_alert()  ──▶ notification + Repairs + notify.<service> │
  │         ├─ Store.async_delay_save  300 s models / 1 s last command       │
  │         └─ _publish()      ──▶ listener callbacks                        │
  └─────┬────────────────────────────────────────────────────────────────────┘
        │ down: add_listener ▸ async_write_ha_state
        ▼ up:   the four buttons call back into the controller
  ┌─────┬────────────────────────────────────────────────────────────────────┐
  │  binary_sensor.py (1)   sensor.py (6)              button.py (4)         │
  │  Heat demand            Rooms calling for heat     Boiler on             │
  │                         Rooms learned              Boiler off            │
  │                         Max room temp deficit      Resume automatic      │
  │                         Maximum PID demand         Reset learning        │
  │                         Cumulative PID demand                            │
  │                         Cumulative temp delta                            │
  │  sensor.py ALSO imports learning.describe_model directly (§4.6)          │
  │  all 11 under ONE device: 'Automated Boiler'  (DOMAIN, entry_id)         │
  └─────┬────────────────────────────────────────────────────────────────────┘
        │ down: states over the HA websocket
        ▼ up:   hass.callService('button', 'press') — the only write
  ┌─────┬────────────────────────────────────────────────────────────────────┐
  │  frontend/boiler-heat-demand-card.js  — runs in the BROWSER              │
  │  boiler-heat-demand-card + its editor                                    │
  │  ll-strategy-dashboard-boiler-heat-demand  (dashboard strategy)          │
  │  served at /boiler_heat_demand/...js?v=<version>, once per HA START      │
  └──────────────────────────────────────────────────────────────────────────┘

  setup / options path, not part of the loop:
      config_flow.py ──▶ devices.py ──▶ entity/device/area registries
      valve DEVICES ▸ climate entities ▸ areas ▸ rooms; stored only as
      valve_entities, so every earlier config entry still loads unchanged

  publication path, not part of the loop and not inside Home Assistant at all:
      Validate green on main ──▶ release-rc.yml ──▶ manifest bump + v*-rc.N tag
      pushed to main ──▶ GitHub pre-release ──▶ HACS, but only on a controller
      that enabled Marketplace's own 'Pre-release' switch              (§5.1)
```

Same graph in Mermaid, with every direction made explicit:

```mermaid
graph TB
    subgraph external["Outside the integration"]
        TRV["TRV integration<br/>climate.* entities"]
        PIDS["Per-device PID sensor<br/>sensor.*, unit %"]
        ROOMS["Optional room sensor<br/>sensor.*, device_class temperature"]
        OUT["Optional outdoor sensor<br/>sensor.* or weather.*"]
        RELAY["Relay entity<br/>switch.* or input_boolean.*"]
        NOTIFY["notify.* service"]
        BOILER["GAS BOILER<br/>never read, never addressed"]
        HACS["HACS / Marketplace<br/>install + update<br/>owns the Pre-release switch"]
        CI["GitHub Actions<br/>validate · release · release-rc"]
        REL["GitHub Releases<br/>stable + pre-release assets"]
    end

    subgraph core["Home Assistant core"]
        SM["State machine<br/>+ state_change events"]
        REG["entity / device / area registries"]
        STORE["Store<br/>.storage/boiler_heat_demand.&lt;entry&gt;.learning"]
        PN["persistent_notification"]
        IR["issue_registry (Repairs)"]
        HTTP["http static path<br/>+ frontend extra_js_url"]
    end

    subgraph integ["custom_components/boiler_heat_demand"]
        INIT["__init__.py<br/>setup / unload / remove<br/>card route, device_info"]
        FLOW["config_flow.py<br/>config + options flow"]
        DEV["devices.py<br/>registry glue"]
        CTRL["controller.py<br/>BoilerController — the loop"]
        DEMAND["demand.py<br/>PURE decision logic"]
        LEARN["learning.py<br/>PURE thermal learner"]
        CONST["const.py<br/>keys + defaults"]
        ENT["binary_sensor.py · sensor.py · button.py<br/>11 entities, one device"]
    end

    CARD["frontend/boiler-heat-demand-card.js<br/>card + editor + dashboard strategy<br/>runs in the browser"]

    TRV --> SM
    PIDS --> SM
    ROOMS --> SM
    OUT --> SM
    RELAY --> SM
    SM -->|"states + tracked state_change events"| CTRL
    CTRL -->|"switch.turn_on/off or<br/>homeassistant.turn_on/off"| RELAY
    RELAY -.->|"dry contact — outside HA,<br/>never confirmed back"| BOILER
    CTRL -->|"calls on alert, fire-and-forget"| NOTIFY
    CTRL -->|"async_delay_save 300 s / 1 s"| STORE
    STORE -->|"async_load at setup:<br/>models + last relay command"| CTRL
    CTRL --> PN
    CTRL --> IR
    CTRL -->|"snapshots, aggregates, decides"| DEMAND
    DEMAND --> CTRL
    CTRL -->|"observe / learned_call"| LEARN
    LEARN --> CTRL
    CONST --> CTRL
    CONST --> FLOW
    CTRL -->|"_publish → listener callbacks"| ENT
    ENT -->|"sensor.py imports describe_model —<br/>the ONE entity→pure edge, §4.6"| LEARN
    ENT -->|"async_write_ha_state"| SM
    ENT -->|"button.press → async_set_manual_override<br/>async_resume_automatic, async_reset_learning"| CTRL
    INIT -->|"creates, async_load, start/stop"| CTRL
    INIT -->|"registers card once per HA start"| HTTP
    INIT -->|"DeviceInfo 'Automated Boiler'"| ENT
    FLOW -->|"valve devices → climate entities<br/>areas → rooms"| DEV
    DEV --> REG
    FLOW -->|"entry.data / entry.options"| INIT
    CTRL -->|"pid_entity_for_climate, every cycle"| DEV
    HTTP -->|"/boiler_heat_demand/...js?v=version"| CARD
    SM -->|"hass.states / entities / devices<br/>over the websocket"| CARD
    CARD -->|"callService button.press"| SM
    HACS -->|"installs / updates the whole folder"| integ
    CI -->|"ruff, pytest, compileall, hassfest, HACS,<br/>no-house-data gate"| integ
    CI -->|"release-rc: bumps the manifest, tags main,<br/>publishes a pre-release — §5.1"| REL
    REL -->|"stable to everyone; a pre-release only to<br/>a controller that opted in"| HACS
```

---

## 2. Module → responsibility, and the explicit negatives

| module | owns | depends on HA? |
|---|---|---|
| `demand.py` | **all decision logic**: temperature/percentage parsing, staleness, valve→room aggregation, demand modes, min on/off and manual/safety arbitration (`decide`), area grouping, PID source scoring | **no** — zero HA imports, by design |
| `learning.py` | the per-room thermal model (`RoomModel`), its observation state machine (`RoomLearner`), and `learned_call`'s early-stop / pre-start refinement | **no** |
| `controller.py` | the only component that **reads HA state and writes a relay**. Subscriptions, the 30 s tick, per-valve snapshots, learner feeding, relay command + verification, alerts, persistence, publishing to entities | yes |
| `devices.py` | registry glue only: device→`climate`, `climate`→device, device→PID `sensor`, entity/device→area | yes |
| `config_flow.py` | setup and options: relay pick, valve **devices** (+ orphan climate entities), all tuning numbers, and the room-confirmation steps | yes |
| `__init__.py` | entry lifecycle, the `Automated Boiler` `DeviceInfo`, the card's static route and `extra_js_url`, and relay-off on **deletion** | yes |
| `binary_sensor.py` / `sensor.py` / `button.py` | 11 entities. Views over `BoilerController` attributes plus four command buttons — except that since `f225753` `sensor.py` also imports `learning.describe_model` directly (§4.6) | yes |
| `const.py` | config keys, defaults, `STORAGE_VERSION`, `SAVE_DELAY_S`, `RELAY_VERIFY_SECONDS`, `PLATFORMS` | no |
| `frontend/…card.js` | the Lovelace card, its editor, and the dashboard strategy. Plain web components, no build step, **no privileged access** — it is an ordinary frontend client | browser only |
| `scripts/rc_version.py` · `scripts/check_no_house_data.py` | release tooling: the next `X.Y.Z-rc.N` from the git tags, and the gate that refuses to publish anything of the house. Standard library only, so the workflows need no install step | **no** — and never imported by the integration either |

**What is *not* part of this system.** The boiler's own controls, the relay
hardware, the TRVs and their PID algorithms, the integrations that publish those
entities, the room and outdoor sensors, and the `notify` platform. This
integration owns **one** piece of state in the world: the commanded on/off of a
relay entity. It computes a request for heat; it does not modulate, it does not
sequence a pump, it does not implement DHW priority, and it has no concept of
flow temperature. Boiler safety stays with the boiler (`README.md`,
`manifest.json` `iot_class: calculated`).

**Nor is the update channel.** The *Pre-release* switch that puts a controller on
the candidate channel (`README.md`, `docs/releases.md`, §5.1) is an entity of
**HACS/Marketplace's own device**, not of *Automated Boiler*. Looking for it
among the eleven entities below is the first thing a reader gets wrong: this
integration ships no update entity, no version entity, and has no awareness of
which channel installed it.

**What survives a component being removed.**

- Remove `learning.py` (or set *Self-learning* off): demand still works from the
  fixed rules. Learning is strictly a refinement layer on top of `base_calling`.
- Remove the card file: `async_setup` raises the `card_file_missing` Repairs
  issue and **returns `True` anyway** — boiler control is untouched. The YAML
  fallback in `README.md` reproduces the information with built-in cards.
- Remove the dashboard strategy: the card still works standalone; remove the
  card too and the eleven entities are still usable from built-in cards.
- Remove `controller.py`: nothing is left. It is the only writer.
- Remove the relay entity (it goes `unavailable`): the loop keeps evaluating,
  publishes demand, and after `relay_timeout_minutes` raises `relay_unavailable`
  — but it can no longer influence the boiler at all.
- Remove `scripts/`: every installed controller runs exactly as before, and
  **nothing new can ever be published** — Validate fails at its house-data step
  and both release workflows fail at theirs. The widest blast radius in the
  repository and the narrowest effect on a house.

---

## 3. The load-bearing path — valve state to relay

This is the chain the installation depends on. It runs end to end on **every**
tracked state change and every 30 s, for every configured room.

```mermaid
graph LR
    A["climate.* state<br/>hvac_mode, hvac_action,<br/>current_temperature, temperature"] -->|"gate 1: available?<br/>not unavailable/unknown"| B["_snapshot"]
    B -->|"gate 2: valve_report_is_stale<br/>last_reported vs valve_timeout"| C["ValveState"]
    C -->|"gate 3: parse_temperature<br/>finite, -50..60 C, unit converted"| D["aggregate_room"]
    ROOMSENSOR["Room sensor<br/>(optional)"] -->|"gate 3b: valid AND fresh<br/>within max(valve_timeout, 2 h)"| D
    D -->|"temp = sensor else MEDIAN of active valves<br/>target = MAX of active valves"| E["RoomState"]
    E -->|"gate 4: available? active?"| F["base demand<br/>hvac_action or hysteresis"]
    F -->|"gate 5: learned_call<br/>only if model.ready (3 cycles)"| G["calling rooms"]
    G -->|"gate 6: demand_met<br/>mode-specific hysteresis"| H["demand: bool"]
    H -->|"gate 7: decide<br/>min_on / min_off lockout"| I["Decision.boiler_on"]
    SAFE["Low-temperature safety<br/>force_on"] -->|"bypasses min_off,<br/>beats manual OFF"| I
    MANUAL["Manual override<br/>in memory only"] -->|"bypasses BOTH lockouts"| I
    I -->|"only if it differs from<br/>the relay's current state"| J["_command"]
    J -->|"switch.turn_on/off if id starts 'switch.',<br/>else homeassistant.turn_on/off"| K["Relay entity"]
    K -.->|"NOT OBSERVED"| L["Gas boiler"]
    K -->|"state read back next cycle"| M["_check_relay<br/>60 s verify window"]
```

Six properties of this chain decide whether an installation behaves:

1. **The loop closes on the relay *entity*, not on the boiler.** `_check_relay`
   compares what was commanded against what the relay entity reports. A relay
   that answers `on` while its contact is welded, or a boiler that ignores a
   closed contact, is **invisible to every alert in this integration**. There is
   no flow-temperature, flame or current feedback anywhere in the design.
2. **The subscription set is a snapshot taken in `start()`; demand is recomputed
   every cycle.** `start()` subscribes to the valves, the relay, the configured
   room sensors, and the PID sensors *resolvable at that moment*. But
   `_async_evaluate` re-resolves `pid_entity_for_climate` for every valve on
   every cycle. So a PID sensor that appears later (firmware update, re-pair) is
   **used** by the demand logic but is **not a wake source** until the entry is
   reloaded — its value only lands on the next 30 s tick.
3. **The outdoor sensor is read but never subscribed.** It is not in `start()`'s
   entity list at all; `_outdoor_temp` is called inside `_async_evaluate`. It
   also skips the staleness check (`_sensor_temp` is called without `now`), so a
   frozen outdoor reading is used indefinitely for cooling-rate prediction.
4. **"No valve state at all" is not "no demand".** If every configured valve has
   no state object, `_async_evaluate` returns *before* touching the relay and
   before arming any lockout. That is what stops a Home Assistant restart from
   switching a running boiler off while entities are still loading.
5. **PID mode degrades silently to valve count.** `demand_met` falls back to
   `calling_count >= min_valves` whenever no active valve yields a valid value.
   No alert, no attribute flag — the only hint is `pid_source_by_valve` on
   *Maximum PID demand* going empty.
6. **Three sources race for each valve's PID value, in a fixed order** — a
   legacy `pid_demand_attribute` from an old config entry, then the device's PID
   `sensor`, then an auto-detected climate attribute. The first that parses to a
   number in `[0, 100]` wins, per valve, per cycle. Valves can therefore switch
   source between cycles.

### Direction asymmetries — where the obvious mental model is wrong

**`Heat demand` is not the relay.** The binary sensor publishes
`Decision.demand`, which is `demand or force_on`. When the relay is
*unavailable*, the controller publishes `Decision(demand or too_cold, False, …)`
and returns — so demand can read `on` while nothing was commanded, and
`boiler_on` reads `False` while the relay may well be stuck on. **No entity in
this integration reports the relay's actual state**; that is the relay entity's
own job.

```mermaid
graph LR
    EVAL["_async_evaluate"] -->|"demand or force_on"| BS["binary_sensor<br/>Heat demand"]
    EVAL -->|"only when relay_ok AND<br/>decision differs from state"| CMD["_command"]
    CMD --> RLY["Relay entity"]
    RLY -->|"its own state, read by the user"| UI["Dashboard"]
    BS -->|"NOT the relay state"| UI
```

**`pid_source_by_valve` over-reports.** In `_async_evaluate` the source is
recorded for every available valve with a parsed value, but the value is only
appended to `pid_demands` when `hvac_mode not in (None, "off")`. A valve switched
off therefore appears in `pid_source_by_valve` while contributing nothing to
*Maximum PID demand* or *Cumulative PID demand*.

**Learning is keyed by room *name*.** `self.learners[name]`, persisted under
`rooms` in the store. The name is the configured room name, or — for a valve with
no room — **the valve's entity id**. Renaming an area and re-detecting rooms, or
renaming a `climate` entity, creates a new key: the old model is orphaned in the
store and the room starts from zero cycles. Nothing reports this.

**The store carries two unrelated things with different urgencies.** Learned
models are debounced by `SAVE_DELAY_S = 300`; the relay's last command is saved
with a 1 s delay so a reload right after a switch still sees it. `Reset learning`
calls `async_remove()` on the whole store and then re-saves only the relay
record — deliberately keeping the lockout while dropping every model. But it
re-saves that record **only if `_last_command` is set**, and `_last_command` is
populated by `_command`, never by `async_load`. Pressing *Reset learning* after a
restart but before this controller has switched the relay therefore deletes the
persisted lockout outright: the running controller still honours the lockout it
restored into `_last_change`, and the next reload starts with none.

**The lockout is stored in wall-clock time and restored into monotonic time.**
`_command` records `dt_util.utcnow().timestamp()`; the restore turns it into an
age and backdates `time.monotonic()`. The age is clamped at `0`, so a system
clock that stepped *backwards* during the downtime re-arms the full lockout,
while one that stepped forwards shortens or cancels it. The restore is also a
one-shot, and it sits **after** both early returns — so it survives cycles where
no valve has loaded yet or the relay is unavailable, but the first cycle that
does reach it consumes `_restored_change` and arms nothing at all if the relay no
longer reports the state that was commanded.

**Removal and reload are not the same operation.** `async_unload_entry` stops
the controller and leaves the relay exactly as it is; `async_remove_entry` turns
an **on** relay off, because nothing will manage it afterwards. An options change
is a reload, so it never touches the relay.

**Card registration is per Home Assistant *start*, not per entry setup.** The
static route lives in `async_setup`, because registering the same path twice
raises and `async_setup_entry` runs again on every reload. The route stays at the
bare URL; only the URL handed to `add_extra_js_url` carries `?v=<version>`. A
reload therefore never updates the card a browser has cached.

---

## 4. Per-component data flow

### 4.1 `controller.py` — `BoilerController`

The whole control loop, and the only writer.

| | |
|---|---|
| **In** | `hass.states` for valves, relay, room sensors, PID sensors, outdoor sensor; `entry.data` merged under `entry.options` (`_cfg`); the store (`rooms`, `last_command`); button presses via three `async_*` methods |
| **Out** | `switch.turn_on/off` or `homeassistant.turn_on/off` on the relay; `notify.<service>`; `persistent_notification`; `issue_registry` issues; `Store.async_delay_save`; listener callbacks to the eleven entities |
| **Wake sources** | `async_track_state_change_event` over a **fixed** entity list, `async_track_time_interval(30 s)`, `async_at_started` at boot, and each button press |
| **Concurrency** | one `asyncio.Lock`; every evaluation runs as an `entry.async_create_background_task`, cancelled on unload; `_stopped` blocks both a late evaluation and a late `_command` |
| **Failure containment** | `_guarded_evaluate` catches **everything** and raises the critical `evaluation_failed` alert, cleared on the next good run. `_publish` wraps each listener so one broken entity cannot block the others |

Five alert keys exist. Four are per-entry and appear in the *Heat demand*
`alerts` attribute: `relay_unavailable`, `relay_stuck`, `relay_command_failed`,
`evaluation_failed`. The fifth, `card_file_missing`, is raised in `__init__.py`
at the **integration** level and is **not** in that attribute — a dashboard
reading only `alerts` will never show it.

Retry is implicit, not scheduled: `_command` runs whenever the decision differs
from the relay's state, so a failed switch is re-sent on the next cycle, while
`_mark_commanded` keeps the original timestamp so `RELAY_VERIFY_SECONDS = 60`
measures from the *first* attempt.

### 4.2 `demand.py` — the pure core

| | |
|---|---|
| **In** | plain values only: `ValveState` dataclasses, floats, mappings, `datetime`s |
| **Out** | `RoomState`, `Decision`, booleans, parsed floats, `RoomConfig` lists, a chosen PID entity id |
| **Interface** | ordinary Python calls. No HA imports, so it is unit-tested directly (`tests/test_demand.py`, 40 tests) |

The arbitration order in `decide` is worth stating exactly, because three
mechanisms can disagree: `demand = demand or force_on`; `target = manual_override
if set else demand`; then `force_on` forces `True` regardless; then the min on/off
lockout applies **only when `manual_override is None`** and not when `force_on`
is driving on. So: **frost protection > manual > lockout > computed demand.**

`parse_temperature` is the single funnel for every temperature in the system —
finite, boolean-rejecting, `°F`/`K` converted, unknown units rejected, and
clamped to −50…60 °C. A hostile or faulty sensor cannot disable frost protection
by reporting `nan`; it falls back to the valves.

### 4.3 `learning.py` — the per-room learner

| | |
|---|---|
| **In** | one `observe(now, temp, target, heating, outdoor, start_deficit)` per room per cycle. `heating` is `boiler_is_on AND room.calling` |
| **Out** | a mutated `RoomModel`; `learned_call` returns a refined boolean; `anticipation` the early-stop margin; `start_threshold` and `describe_model` the same arithmetic in a shape the *Rooms learned* sensor can publish |
| **Persistence** | `RoomModel.to_dict` / `from_dict`. **Every** stored field is re-validated and clamped on load, and a non-`int` `cycles` is dropped |
| **Gates** | rate samples need a 15 min–2 h window; `ready` needs 3 complete coast cycles **and** a non-`None` `heat_rate`; a coast rise or overshoot above 10 °C is discarded as a sensor glitch, not learned |

`learned_call` is a refinement, never an override of safety: it only changes
`base_calling`, and everything in §3 gate 6–7 still runs on top.

`describe_model` (added at `f225753`) is **presentation, not decision** — nothing
in the control loop reads it, and `start_threshold` is a named copy of the
expression already inside `learned_call` rather than a new rule. Two things about
its output mislead if read at face value. `starts_below_target_c` is
`max(start_deficit + start_adj, anticipation + 0.2, 0.2)`, so it depends on the
**currently configured** start threshold and not only on what the room learned:
editing that option moves the published number for every room without a single
new cycle being observed. And both `stops_before_target_c` and
`starts_below_target_c` are computed for models that are **not** `ready`, where
`learned_call` returns `base_calling` and uses neither — they describe what the
room *would* do once it is ready. Only the `summary` string says that the fixed
rules are still the ones in force.

### 4.4 `devices.py` — registry glue

| | |
|---|---|
| **In** | `entity_registry`, `device_registry`, `area_registry` |
| **Out** | device→`climate` entity ids, `climate`→device ids, device→PID `sensor` id, valve→`(area_id, area name)` |
| **Used by** | `config_flow.py` at setup/options time, and `controller.py` on **every cycle** for `pid_entity_for_climate` |

The area rule is a precedence, not a union: the entity's own area wins over its
device's area. The PID sensor is scored by `demand.find_pid_entity` against
`translation_key`, `name`, the entity-id suffix and `unique_id`, and anything
measured in a unit other than `%` (or no unit) is rejected outright — which is
what makes a renamed entity id keep working.

### 4.5 `config_flow.py` — setup and options

```mermaid
graph TB
    U["async_step_user / async_step_init<br/>relay · valve DEVICES · orphan climate · tuning"] -->|"PID start < stop?"| ERR1["error invalid_pid_thresholds"]
    U -->|"_resolve_valves"| ERR2["error device_without_climate / no_valves"]
    U -->|"stores ONLY valve_entities"| RS["_start_rooms<br/>detect_rooms via areas"]
    RS -->|"areas found"| CONF["confirm_rooms<br/>use detected? default YES"]
    RS -->|"no area anywhere"| MAN["rooms<br/>manual grouping"]
    CONF -->|"yes → manual step only for<br/>valves with no area"| MAN
    CONF -->|"no → manual step for ALL valves"| MAN
    MAN -->|"nothing left to assign"| FIN["_finish<br/>data/options + rooms"]
    CONF -->|"every valve had an area"| FIN
    OPT["Options: edit_rooms checkbox"] -->|"unchecked → keep stored rooms"| FIN
    OPT -->|"checked"| RS
```

| | |
|---|---|
| **In** | user input; the registries via `devices.py`; the existing entry (`{**data, **options}`) |
| **Out** | `entry.data` on create, `entry.options` on update — both merged by the controller, options winning |
| **Stored valve format** | **always `valve_entities` (climate entity ids)**. `valve_devices` is a *form* field only: it is resolved and `pop`ped, never persisted. That is what lets config entries from every earlier version load unchanged, and why the options form re-derives its device pre-selection from the stored entity ids |
| **Uniqueness** | `async_set_unique_id(relay_entity)` — one config entry per relay |
| **Re-entry** | any options save triggers `_reload`, which fully reloads the entry: new controller, learners **and the relay lockout** re-read from the store, **in-memory manual override and relay verify window discarded** |

### 4.6 The entity layer — `binary_sensor.py`, `sensor.py`, `button.py`

Eleven entities, all under one `DeviceInfo` identified by
`(DOMAIN, entry.entry_id)` and named **Automated Boiler**. Unique ids are
`f"{entry.entry_id}_{suffix}"` and are a stability contract (`AGENTS.md`).

| entity | reads from the controller | notes |
|---|---|---|
| `binary_sensor` **Heat demand** | `decision.demand`, `decision.calling`, `max_deficit`, `safety_override`, `manual_override`, `manual_override_seconds_left`, `alerts` | the card's and strategy's anchor entity |
| `sensor` **Rooms calling for heat** | `len(decision.calling)` | |
| `sensor` **Rooms learned** (diagnostic) | count of ready models + the full per-room model as attributes, and since `f225753` `describe_model`'s `stops_before_target_c`, `starts_below_target_c`, `cycles_needed` and `summary` | the only window into `learning.py`; the two derived degrees are partly a function of **config**, and are published even for a model that is not `ready` (§4.3) |
| `sensor` **Maximum room temperature deficit** (diagnostic) | `max_deficit`; attributes `demand_mode`, `effective_temperature_deficit`, `start_deficit`, `stop_deficit`, `manual_override` | raw `target − current`, not learning-adjusted |
| `sensor` **Maximum PID demand** | `max_pid_demand`; attribute `pid_source_by_valve` | pre-existing identity; must stay intact |
| `sensor` **Cumulative PID demand** | `cumulative_pid_demand` | live **sum**, can exceed 100 %; not a time integral |
| `sensor` **Cumulative temperature delta** | `cumulative_temp_delta` | live sum of `max(0, target − current)`; not a time integral |
| 4 × `button` | `async_set_manual_override(True/False)`, `async_resume_automatic()`, `async_reset_learning()` | the **only write surface** into the controller |

Every entity is `should_poll = False` and refreshed by `_publish`. They are
views: the attributes are read at render time from live controller fields, so two
entities can never disagree about a cycle.

**One module in this layer is no longer only a view.** `f225753` gave `sensor.py`
a direct `from .learning import describe_model`, and `LearningSensor` calls it
inside `extra_state_attributes` with `self._controller.start_deficit`. Every
other entity module imports nothing but `device_info` and `const`, so this is the
**only edge from the entity layer into the pure core that does not pass through
`controller.py`** — visible in the §1 diagrams as `ENT → LEARN`. The practical
consequence is a new break path: a change to `describe_model`'s signature or to
`controller.start_deficit` can fail an entity's attribute render with
`controller.py`'s own logic untouched. It is contained but not harmless. The
render happens inside `async_write_ha_state`, so when the controller drives it
`_publish`'s per-listener `try` (§4.1) does catch the raise — the boiler keeps
switching, *Rooms learned* silently stops updating, and the only trace is one
`Updating a Boiler Heat Demand entity failed` traceback in the log. The writes
Home Assistant makes itself, such as the first one when the entity is added,
are **outside** that guard.

### 4.7 `frontend/boiler-heat-demand-card.js` — card and dashboard strategy

```mermaid
graph LR
    INIT["__init__.async_setup"] -->|"StaticPathConfig, cache_headers False"| ROUTE["/boiler_heat_demand/boiler-heat-demand-card.js"]
    INIT -->|"add_extra_js_url '?v=version'"| LL["Lovelace loads the module"]
    ROUTE --> LL
    LL --> DEF["customElements.define<br/>card · editor · ll-strategy-dashboard-*"]
    DEF --> CARD["boiler-heat-demand-card"]
    DEF --> STRAT["dashboard strategy"]
    HASS["hass object<br/>states · entities · devices"] --> CARD
    HASS --> STRAT
    CARD -->|"resolveSiblings by device_id,<br/>config override wins"| IDS["sibling entity ids"]
    STRAT -->|"findBoilers: platform==domain,<br/>else calling_rooms attribute"| IDS
    CARD -->|"callService button.press"| HASS
    STRAT -->|"emits a markdown Jinja banner<br/>that survives the card failing"| LL
```

| | |
|---|---|
| **In** | only the `hass` object it is handed — `hass.states`, `hass.entities`, `hass.devices`. It never calls the integration directly and has no privileged channel |
| **Out** | DOM, and exactly one write: `hass.callService("button", "press", …)` |
| **Entity discovery** | `resolveSiblings` matches by `device_id` + slug/friendly-name suffix, shared by the card and the strategy so both resolve identically. Explicit card config always wins |
| **Degradation** | `setConfig` never throws (a bad config renders a hint); the strategy's `generate` never throws (it returns a markdown error view); a missing button entity hides just that button; the strategy's plain-markdown status banner keeps alerts and the frost-protection state readable **even if the custom card fails to load** |
| **Tested by** | `tests/test_frontend.py` (route + stamp + `card_file_missing`) and `tests/test_status_banner.py`, which drives the real shipped strategy through `node` and renders its Jinja through Home Assistant's own template engine — specifically so the template cannot drift from a copy in a test |

Two deliberate shapes: *Reset learning* is kept out of **Details** and placed in
its own **Maintenance** section behind a confirmation dialog, and the strategy
does **not** appear in HA's *Add dashboard* picker — there is no registry through
which a custom strategy can advertise itself, so the user pastes two lines of
YAML once.

---

## 5. Change exposure — what moves with nobody acting

| what can change unattended | blast radius | rollback |
|---|---|---|
| **A TRV integration update** renames, re-units or removes the per-device PID sensor, or renames a climate attribute | the PID source is re-resolved **every cycle**, so demand can change source or lose it mid-operation and silently fall back to valve count | none in this integration; re-detection is automatic in both directions |
| **A Home Assistant core upgrade.** `manifest.json` declares `"requirements": []` and only `http` + `frontend` dependencies; `hacs.json` pins a **minimum** `2024.12.0` and no maximum | every HA API used is unpinned: `last_reported`, selector configs, `er.async_entries_for_device`, `add_extra_js_url`, `StaticPathConfig`, the Lovelace strategy contract, `async_create_background_task` | HA snapshot only |
| **A HACS / Marketplace auto-update of this integration** | replaces the whole folder, card file included. Until HA is **restarted** the card route is not re-registered, and until the browser refetches, **a live browser can run a card from a different version than the backend** | reinstall the previous release |
| **An HA area rename or reassignment** | nothing, until someone ticks *Re-detect rooms*. Stored `rooms` is a snapshot. When it is re-run, renamed rooms get new learner keys and **start learning from zero** | none — the old models are orphaned, not restored |
| **A `climate` entity-id rename** for a valve with no room | same: that valve's room key changes, its model is orphaned | none |
| **Any commit to `main` whose Validate run goes green** — `Validate` is `on: push` with **no path filter**, so a README or docs-only commit qualifies exactly as a code merge does | `release-rc.yml` bumps `manifest.json`, commits that bump to `main` as `github-actions[bot]`, tags `vX.Y.Z-rc.N` and publishes a **public pre-release**, a couple of minutes after the merge, with nobody approving the publication | the release can be deleted; the published **asset cannot be unpublished**. §5.1 |
| **Dependabot** bumps the SHA-pinned CI actions and `pytest-homeassistant-custom-component==0.13.375` | CI only; actions are SHA-pinned and the HA test dep is version-pinned, deliberately **not** a runtime requirement | revert the PR |
| **A GitHub Actions runner image**, or the `git`, `gh` and `python3` inside it | all three workflows shell out to unpinned tooling; only the `actions/*` steps are SHA-pinned. `setup-python` asks for `3.14` | none — the image is GitHub's |
| **A valve or sensor simply going quiet** | after `valve_timeout_minutes` it is treated as unavailable; a whole room unresponsive follows the configured failsafe (`ignore` / `call_for_heat` / `hold_last`) | n/a — this is designed behaviour |

**No rollback at all** for four things, worth knowing before touching them:

- **Anything published.** This repository is public, so a release asset is
  world-readable permanently: deleting the release does not unpublish what has
  already been fetched. That is the whole reason
  `scripts/check_no_house_data.py` exists and why it runs three times — on every
  pull request, and again inside each release workflow on the exact tree being
  published (`AGENTS.md`: do not relax the gate to make a commit pass).
- **`Reset learning`** calls `Store.async_remove()`. Every room's model is gone
  immediately; the relay lockout record is rewritten only if this controller has
  commanded the relay since it loaded (§3). There is no backup.
- **Deleting the config entry** turns an `on` relay **off** as a side effect of
  removal.
- **Learning written up to 5 minutes late.** `SAVE_DELAY_S = 300`, so an abrupt
  Home Assistant kill loses up to five minutes of learning progress — bounded
  and harmless, but it means "the model updated" and "the model is on disk" are
  not the same claim.

### 5.1 The release pipeline — the part that acts with nobody acting

New since the `b837a74` baseline, and the only component in this repository that
reaches the outside world by itself. It runs entirely on GitHub; no part of it
is inside Home Assistant, and nothing in the control loop knows it exists.

```
  a human merges to main
         │
         ▼
  ┌──────────────────────────────┐  ruff · pytest · compileall
  │ Validate   (push and PR)     │  check_no_house_data · hassfest · HACS
  └──────┬───────────────────────┘
         │ (1) workflow_run: completed, head branch main
         ▼
  ┌────────────────────────────────────────────────────────────────────────┐
  │ release-rc.yml                                                         │
  │   checks out main's TIP ── not the commit that triggered this run      │
  │   tip already carries a v* tag?     ── yes ──▶ skip, ::notice:: only   │
  │   Validate green for the TIP?       ── no  ──▶ skip, ::notice:: only   │
  │   check_no_house_data on the exact tree about to be published          │
  │   rc_version.py: newest stable tag + 1 patch, or the manifest when     │
  │                  it is already ahead          ──▶  X.Y.Z-rc.N          │
  │   bump manifest ▸ commit ▸ tag ▸ git push --atomic  main + tag         │
  └──────┬─────────────────────────────────────────┬───────────────────────┘
         │ (2) gh release create --prerelease      │ (3) that push uses the
         ▼                                         │ built-in GITHUB_TOKEN, so
  ┌──────────────────────────┐                     │ it triggers NO workflow:
  │ GitHub pre-release       │                     │ no Validate, no Release
  │ vX.Y.Z-rc.N              │                     ▼
  └──────┬───────────────────┘            loop guard, and the reason
         │                                Release never double-publishes
         │ (4) the other lane: a v* tag pushed BY A HUMAN
         │     release.yml ▸ manifest-matches-tag ▸ gate taken from MAIN
         │     ▸ gh release create          ──▶  stable GitHub release
         ▼
  ┌────────────────────────────────────────────────────────────────────────┐
  │ HACS / Marketplace                                                     │
  │   a stable release  ──▶ every controller                               │
  │   a pre-release     ──▶ ONLY a controller whose own Marketplace        │
  │                         'Pre-release' switch is on — a HACS entity,    │
  │                         not one of this integration's eleven (§2)      │
  └──────┬─────────────────────────────────────────────────────────────────┘
         │ (5) replaces custom_components/boiler_heat_demand wholesale;
         ▼     the card route is re-registered only at the next HA START
  the installation
```

```mermaid
flowchart TB
    MERGE["A human merges to main"] -->|"push"| VAL["Validate<br/>ruff · pytest · compileall<br/>check_no_house_data · hassfest · HACS"]
    VAL -->|"(1) workflow_run completed,<br/>head branch main"| RC["release-rc.yml"]
    CRON["cron 02:41 UTC<br/>backstop only"] -.->|"hours late or dropped —<br/>observed-only, §8"| RC
    RC -->|"tip already v*-tagged → skip<br/>::notice::, not a failure"| SKIP["No candidate published"]
    RC -->|"Validate not green for the TIP → skip"| SKIP
    RC -->|"check_no_house_data on the published tree"| GATE["scripts/check_no_house_data.py"]
    GATE -->|"any finding → the job fails"| SKIP
    RC -->|"next version from the git tags"| RCV["scripts/rc_version.py<br/>X.Y.Z-rc.N"]
    RCV -->|"bump manifest, commit, tag,<br/>git push --atomic main + tag"| PUSH["main + refs/tags/vX.Y.Z-rc.N"]
    PUSH -->|"(3) pushed with GITHUB_TOKEN:<br/>triggers NO workflow"| NOOP["No Validate, no Release<br/>— the loop guard"]
    RC -->|"(2) gh release create --prerelease"| PRE["GitHub pre-release"]
    HUMANTAG["A v* tag pushed by a human"] -->|"(4) manifest must match the tag;<br/>gate fetched from main, not the tag"| RELW["release.yml"]
    RELW -->|"gh release create"| STABLE["GitHub stable release"]
    PRE -->|"only if the controller's own<br/>Pre-release switch is on"| HACS2["HACS / Marketplace"]
    STABLE -->|"to every controller"| HACS2
    HACS2 -->|"(5) replaces the whole folder;<br/>card route waits for an HA start"| INST["The installation"]
```

Six properties of this pipeline are not what the picture suggests:

1. **A candidate is cut from `main`'s tip, not from the commit that woke the
   workflow.** The checkout step passes no `ref`, so it takes the default
   branch's tip, which can already be newer than the commit whose Validate run
   fired the `workflow_run` event. The green-Validate check is therefore re-run
   **against the tip** rather than inherited from the event. The result is
   self-consistent — nothing is ever published without a green Validate for that
   exact tree — but "the commit that turned green" and "the commit that got
   released" are two different commits, and the release notes range
   (`PREVIOUS..HEAD^`) is computed against the tip.
2. **The bump commit is deliberately invisible to CI, and three things rest on
   that.** It is pushed with the built-in `GITHUB_TOKEN`, and GitHub does not
   start workflows for such pushes. That single property terminates the loop,
   stops `release.yml` from publishing the rc tag a second time, and means
   **`main`'s tip can carry a `manifest.json` that no Validate run has ever
   tested.** The tree is identical to the validated one apart from one quoted
   version string — but the guarantee is "one `re.subn` with a `count != 1`
   check", not a test run.
3. **`release.yml` runs the gate from `main`, not from the tag it is
   publishing.** Deliberate, and stated in the workflow: tags older than the gate
   do not contain it, and a release of such a tag still has to be checked. The
   consequence is that the rule applied to a stable release is whatever `main`
   says *today*, so the gate can tighten or loosen under an old tag with nothing
   about that tag changing.
4. **The version a user sees installed is as often chosen by the workflow as by
   a person.** `rc_version.py` normally bases candidates on the next patch of the
   newest stable tag, but a `manifest.json` already *ahead* of that tag wins —
   which is how writing `0.7.0` by hand yields `0.7.0-rc.1` instead of
   `0.6.2-rc.1`. Between stable releases, `main`'s manifest carrying an `-rc.N`
   suffix is the normal state, not a mistake (`AGENTS.md`).
5. **Not publishing is a green run, not a red one.** Both guards exit through
   `::notice::` and `proceed=false`, because Validate reports its own result and
   a commit with nothing releasable is not a failure. Nothing anywhere turns red
   to announce "no candidate today" — the signal is the absence of a release,
   which is exactly the signal a reader is least likely to go looking for.
6. **What the commit contained is never consulted.** `Validate` is `on: push`
   with no `paths` filter, and `release-rc.yml` keys only off that workflow's
   conclusion and head branch. So **a commit that touches nothing but this
   document cuts a public release candidate** just as a change to `decide` would.
   Nothing in the pipeline distinguishes a behaviour change from a copy edit, and
   the guard against a flood of candidates is only the `v*`-tag check on the tip —
   which the previous commit's own bump satisfies. The practical rule for anyone
   working in this repository: a docs-only change still lands through a pull
   request, because merging it publishes a version.

The `workflow_run` trigger replaced a cron at `9a41cbf` for a measured reason,
not a stylistic one: scheduled runs on this repository started 4 to 7.5 hours
after the cron for twelve consecutive days, and on 2026-12-01 both were dropped
entirely. The cron is kept as a backstop with every guard unchanged. That
measurement is someone else's, about those dates — see §8.

---

## 6. Restart, reload and config change — the three resets that are not alike

The task these diagrams exist for: knowing what is kept and what is dropped.

| state | Home Assistant restart | entry reload (options save) | entry delete |
|---|---|---|---|
| learned `RoomModel`s | **kept** (store, validated and clamped on load) | kept | **deleted with the store** |
| min on/off lockout (`_last_change`) | **kept** since `651ead3`, re-armed from the stored `last_command` — if all three conditions below hold | **kept**, same three conditions | n/a |
| manual override + its timer | **lost**, returns to automatic | **lost** | n/a |
| alerts (`self.alerts`) | **lost**; re-raised on the next bad cycle. Repairs issues and notifications were created in HA and persist | lost, same | Repairs issues outlive the controller unless cleared |
| `_commanded` / verify window | lost | lost | n/a |
| relay | untouched; `async_at_started` defers the first evaluation, and "no valve state at all" returns before switching | untouched | **turned off if on** |
| the card's static route | re-registered once in `async_setup` | **not** re-registered | route stays until restart |

Row 2 is what changed at `651ead3`, and it is a conditional "kept", not an
unconditional one. All three must hold for the lockout to carry over:

1. **The store holds a `last_command`.** It is written by `_command` with a 1 s
   debounce, so only if *this integration* has actually switched the relay since
   the store was last removed. A fresh install, or a *Reset learning* before the
   first switch, leaves no record.
2. **The record passes `async_load`'s validation** — a two-element list of a real
   `bool` and a finite, non-`bool` number. Anything else is ignored in silence
   and the entry starts with no lockout.
3. **The relay still reports the state that was commanded** (`was_on ==
   boiler_is_on`), tested on the first cycle that reaches the lockout code.

When all three hold, `_last_change` is backdated by the record's age, so the
minimum on/off time expires at the wall-clock moment it would have anyway — that
is what stops a tight reload loop from short-cycling the boiler. When any one
fails, the first evaluation sees `seconds_since_change is None`, which `decide`
reads as "no lockout applies", and the boiler may switch immediately.
`tests/test_ha_glue.py` holds both halves: `min_on_lockout_survives_a_reload`
for the carry-over,
`persisted_lockout_is_ignored_when_the_relay_changed_meanwhile` for condition 3,
and `restart_with_running_relay_and_missing_valves_does_not_switch_it_off` still
asserts `_last_change is None` on a cold start with no stored record.

**What is still not carried over is the verify window.** `_commanded` and
`_commanded_at` are in memory only (row 5). A command issued seconds before a
reload is therefore never checked against the relay by the new controller: the
lockout remembers that a switch happened, but nothing remembers that it was
unconfirmed, so a `relay_stuck` that was about to fire is quietly forgotten.

---

## 7. Failure attribution

Read the symptom, suspect the right component. Several rows are **not faults.**

| symptom | suspect | why |
|---|---|---|
| `Heat demand` is `on` but the radiators are cold | **not this integration** — the relay or the boiler | the loop closes on the relay entity; it has no feedback from the boiler. Check the relay entity's own state and the boiler |
| `Heat demand` is `on` while the relay is `off` | **relay unavailable** path | when the relay is unavailable the controller publishes `demand` with `boiler_on=False` and returns. Look for `relay_unavailable` |
| Repairs: *relay not following commands* | the relay entity or its integration | `_check_relay`: commanded ≠ reported for more than 60 s |
| Repairs: *relay unavailable* | the relay entity or its integration | unavailable for longer than `relay_timeout_minutes` (default 5) |
| Repairs: *Boiler control stopped* (`evaluation_failed`) | **`controller.py`** — a real bug | the only alert that means the integration itself failed. Relay keeps its last state. HA log has the traceback |
| *Maximum PID demand* is empty and demand looks like valve counting | **not a fault** — the PID fallback | no active valve yielded a value in `[0, 100]`; `demand_met` fell back to `calling_count >= min_valves`. Check `pid_source_by_valve` |
| A valve appears in `pid_source_by_valve` but never moves the maximum | **not a fault** | the source is recorded before the `hvac_mode != off` filter; an off valve contributes nothing |
| A room's `Rooms learned` entry reset to 0 cycles | **not a fault** — a key change | the room name or the valve's entity id changed; learners are keyed by room name |
| Learning never becomes `ready` | `learning.py` gates, or a coarse sensor | needs 3 complete coast cycles **and** a `heat_rate`, which needs a 15 min–2 h window with ≥ 0.05 °C/h rise. 0.5 °C-resolution sensors learn slowly |
| Boiler short-cycles right after a restart or a reload | **a missing or rejected `last_command` record** | the lockout is re-armed from the store, but only under the three conditions in §6 — most often the relay no longer reports the commanded state, or this integration had never switched it |
| The lockout survived reloads, then stopped after a *Reset learning* | **not a fault** — a documented trap | `async_remove()` drops the whole store and rewrites the relay record only if this controller had commanded the relay since loading; see §3 |
| A relay that did not follow a command raises no `relay_stuck` after a reload | **by design, and a real gap** | the verify window is in memory only; §6 |
| An outdoor-temperature change does nothing for up to 30 s | **not a fault** — by design | the outdoor sensor is read inside the evaluation and is **not** subscribed |
| A new PID sensor is ignored until a reload | **partly by design** | it is used by the demand logic from the next tick, but it is not a wake source until `start()` re-runs |
| `Custom element doesn't exist: boiler-heat-demand-card` | the browser cache, or `card_file_missing` | the route is registered once per HA **start**; a reload is not enough. Check the log line and Repairs. Boiler control is unaffected |
| The card shows the old layout after an update | **browser cache** | only the `?v=` URL changes, and only at HA start |
| A manual On/Off silently stopped after two hours | **not a fault** | `manual_override_minutes` default 120; `0` disables expiry |
| Manual OFF, but the boiler is heating | **not a fault** — frost protection | `force_on` beats a manual OFF by design; the card shows the *Low-temperature safety active* banner |
| Changing a valve's HA area did nothing | **not a fault** | stored `rooms` is a snapshot; tick *Re-detect rooms* in options |
| `Cumulative PID demand` over 100 % | **not a fault** | it is a live sum across active valves, not a percentage of anything and not a time integral |
| *Rooms learned* shows `starts_below_target_c` moving with no new cycles | **not a fault** | it is derived from the **configured** start threshold as well as from the model; §4.3 |
| *Rooms learned* shows `stops_before_target_c` for a room that is not `ready` | **not a fault** | the number is published for every model; an unready room is still on the fixed rules. Read its `summary` |
| *Rooms learned* froze while every other entity kept updating | **`sensor.py` → `learning.py`**, the §4.6 edge | its `extra_state_attributes` raised inside `async_write_ha_state`; `_publish` caught it so the boiler is unaffected. Grep the log for `Updating a Boiler Heat Demand entity failed` |
| A merge landed, Validate went green, no candidate appeared | **not a fault** — a skip | `release-rc.yml` publishes only when main's tip carries no `v*` tag *and* Validate is green for that tip. Both skips are `::notice::`, so the Actions list shows a green run that published nothing |
| A candidate was cut from a commit newer than the one whose Validate went green | **by design** | the checkout takes main's tip and re-checks Validate against it; §5.1 |
| A `v*` tag sits in the repository with no release | `release.yml` never ran for it — pushed before the workflow existed, or pushed with `GITHUB_TOKEN` | Actions → *Release* → **Run workflow** with the tag. It refuses if `manifest.json` does not match the tag |
| `main`'s `manifest.json` says `0.6.2-rc.3` | **not a fault** | between stable releases the bot's bump commit is on main; `rc_version.py` reads it as the base for the next candidate |
| A candidate was published for a commit that changed only docs or the README | **not a fault** — by design, and usually unwanted | `Validate` has no path filter and `release-rc.yml` never inspects the diff; §5.1 property 6. Land docs through a pull request if you do not want the version to move |
| A controller updated itself to an `-rc` version unasked | the controller's Marketplace *Pre-release* switch | that switch is a HACS entity, not one of this integration's eleven; §2 |
| Validate fails only at *Check no house data is publishable* | `scripts/check_no_house_data.py` — and read it as a real finding before anything else | it refuses controller addresses, tokens, `.storage`/registry/recorder paths, and data files shaped like a state pull. Do not relax the gate to make a commit pass (`AGENTS.md`) |

---

## 8. Confidence — what was measured, what was only read

This document was produced **read-only from the repository**. "Measured" here
means *exercised by a test in this repo that actually runs in CI* — not probed on
live hardware. No live Home Assistant, relay, boiler or valve was contacted.

| edge | status |
|---|---|
| `demand.py` decision logic: parsing, staleness, aggregation, all three demand modes, `decide` arbitration, area grouping, PID scoring | ✅ **measured-by-test** — `tests/test_demand.py`, 40 tests, pure functions |
| `learning.py` model, clamping on load, coast/overshoot gates | ✅ **measured-by-test** — `tests/test_learning.py`, 10 tests |
| `describe_model`'s two derived degrees, for a ready and a not-ready model | ✅ **measured-by-test** — `tests/test_learning.py::test_describe_model_not_ready_and_ready` |
| *Rooms learned* actually publishing those attributes through `LearningSensor` | ⚪ **inferred** — the test covers `describe_model`, not the sensor's `extra_state_attributes`, and nothing asserts that `controller.start_deficit` is the value handed to it |
| state machine → `_snapshot` → PID source resolution (device sensor, climate attribute, legacy entry) | ✅ **measured-by-test** — `tests/test_ha_glue.py` against real device/entity registries |
| `_command` → relay service call, and relay state read back | ✅ **measured-by-test** — PID-driven relay switching, failsafe, and "no evaluation commands the relay after `stop()`" |
| restart behaviour: deferred first evaluation, missing valves not switching a running relay off | ✅ **measured-by-test** |
| the restored relay lockout: carry-over under a frozen clock, and the rejection when the relay changed meanwhile | ✅ **measured-by-test** — the two §6 tests, both of which set `_restored_change` on the controller directly |
| the round trip that feeds it — `_command` → `_dump` → the `.storage` file → `async_load` → `_restored_change` | ⚪ **inferred** — no test writes and re-reads a `last_command`. The tolerant-loading test covers `RoomModel.from_dict`, not this record, so the validation in condition 2 of §6 is code-read only |
| frost protection with invalid / stale / offline sensors; unit conversion | ✅ **measured-by-test** |
| manual-override expiry and never-expire | ✅ **measured-by-test** |
| `evaluation_failed` raise/clear, and listener isolation in `_publish` | ✅ **measured-by-test** |
| tolerant store loading from corrupt data | ✅ **measured-by-test** |
| `async_remove_entry` turning a running relay off | ✅ **measured-by-test** |
| the eleven entities sharing one `Automated Boiler` device | ✅ **measured-by-test** |
| areas → room detection, and all three config-flow room branches | ✅ **measured-by-test** |
| card static route, the `?v=` stamp, and `card_file_missing` | ✅ **measured-by-test** — `tests/test_frontend.py` |
| the dashboard strategy's generated config and its Jinja status banner | ✅ **measured-by-test** — `tests/test_status_banner.py` drives the real module through `node`; skips if `node` is missing, and CI fails first if it is |
| the card's own rendering, editor, timer and `resolveSiblings` in a browser | 🟡 **observed-only** — only the strategy half of the JS is executed by CI. The card's DOM behaviour is code-read, never rendered in a test |
| `notify.<service>` delivery of a critical alert | ⚪ **inferred** — the call is fire-and-forget (`async_create_task`) and its failure is logged, not alerted. No test, no live send |
| relay entity → physical contact → **gas boiler** | ⚪ **out of reach by design** — the integration has no feedback path past the relay entity, and this routine is read-only with respect to live systems |
| behaviour against any specific TRV vendor (Zigbee2MQTT, ZHA, Z-Wave, Matter, Danfoss/Sonoff/Aqara attribute shapes) | ⚪ **inferred** — `PID_ATTRIBUTE_CANDIDATES` is a name list, not a measured compatibility matrix |
| reload/restart interaction with a live HA frontend and browser cache | ⚪ **inferred** — reasoned from `async_setup`, `add_extra_js_url` and `cache_headers=False`; never observed in a browser |
| config-flow behaviour against a large real installation (dozens of devices, mixed areas) | ⚪ **not probed** |
| `scripts/rc_version.py` version maths, including the manifest-ahead case | ✅ **measured-by-test** — `tests/test_rc_version.py` |
| `scripts/check_no_house_data.py` path, address, credential and state-pull rules | ✅ **measured-by-test** — `tests/test_no_house_data.py`, itself the one file exempt from the content rules so that it can contain what they refuse |
| `release-rc.yml`'s happy path — bump, commit as `github-actions[bot]`, annotated tag, `--atomic` push of both | 🟡 **observed-only, from the repository's own git history** — `9a41cbf..b3e372c` contains exactly two bot bump commits and the two annotated tags `v0.6.2-rc.1` / `v0.6.2-rc.2` resolving to them, on 2026-12-01 and 2026-12-02. That is the artefact of two real runs, read after the fact from `git log` and `git cat-file`; the runs themselves were not watched and no workflow was executed by this routine |
| `rc_version.py`'s output *in situ* — "newest stable tag + 1 patch", then `rc.N+1` | 🟡 **observed-only** — `v0.6.1` → `0.6.2-rc.1` → `0.6.2-rc.2` is what the tags show. Consistent with `tests/test_rc_version.py`, but this is the arithmetic having run for real rather than a test asserting it |
| `release-rc.yml`'s and `release.yml`'s remaining paths — both skip branches, `gh release create --prerelease`, the gate fetched from `main`, the release-notes range | ⚪ **inferred** — YAML and shell read only. Nothing in this repository executes a workflow, and **this routine did not query the GitHub Releases API**, so that a *pre-release object* exists for either tag is not established here: the tags are, the releases are not |
| `GITHUB_TOKEN` pushes not triggering workflows — the loop guard of §5.1 | ⚪ **still inferred from GitHub's documented behaviour.** The history is consistent with it — no candidate followed `a01dd7f` until a human merged `2686aa7` — but that proves nothing, because the `v*`-tag check on the tip would have stopped a re-trigger at exactly the same point. The two guards are **indistinguishable from the outside**, so observing no runaway does not confirm which one held |
| scheduled-run latency on this repository — 4 to 7.5 h late for twelve days, both runs dropped on 2026-12-01 | 🟡 **observed-only, and not this routine's measurement** — recorded in `release-rc.yml`'s header comment and `docs/releases.md` at `9a41cbf`. A fact about those dates, not a standing property of GitHub |
| HACS/Marketplace honouring the pre-release flag, and the *Pre-release* switch gating it | ⚪ **inferred** — read from HACS's documented behaviour and `README.md`. This routine installs nothing and contacted no controller |

Four gaps are worth closing if this diagram is ever used for change planning:
the card's browser-side rendering has no automated coverage at all (the strategy
does); the `notify` path — the one that is supposed to wake a human when the
relay is stuck — is the least exercised edge in the system; at `651ead3`, the
relay lockout's *decision* side is tested while its *persistence* side is not,
so a change to `_dump` or `async_load` could break the carry-over with every
existing test still green; and, since `9a41cbf`, the publication pipeline's
two Python components are well tested while **the workflows that wire them
together are not executed anywhere** — a YAML or shell mistake in `release-rc.yml`
surfaces as a candidate that is wrong or missing, with every test green.

The fourth gap has narrowed but not closed. Two candidates have now been cut for
real, so the happy path has been exercised once by the repository itself rather
than only read — but that is evidence about **one** path. Every branch a reader
would actually want assurance on is still unexecuted: both skips, the
house-data gate inside the release workflows, `release.yml`'s manifest-matches-tag
refusal, and the release-notes range. The one that would bite hardest is the gate,
because it is the step that exists precisely to stop something irreversible, and
the only occasion it ever runs in a release workflow is the run that publishes.

---

## 9. Read next

- `README.md` — the user-facing contract: options table, entity list, PID source
  resolution, dashboard setup and the security/safety notes
- `AGENTS.md` — the behaviour and entity contract this diagram must not drift
  from, plus the validation commands
- `CONTRIBUTING.md` — dev environment, the two local commands, PR conventions
- `docs/releases.md` — the two channels, how a candidate is cut, how to put one
  controller on the candidate channel, and why the trigger is not a clock (§5.1)
- `custom_components/boiler_heat_demand/demand.py` — read this before changing
  any decision; it is the whole state machine, in one file, with no HA imports
- `tests/test_ha_glue.py` — the honest statement of which §1 edges are actually
  held in place by a test
- `SECURITY.md` — reporting route; anything that can leave the relay stuck counts
