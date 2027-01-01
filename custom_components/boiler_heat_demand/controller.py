"""Evaluates valve demand and drives the boiler relay."""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Callable
from datetime import timedelta

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import CoreState, Event, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    CONF_DEMAND_MODE,
    CONF_HYSTERESIS,
    CONF_LEARNING,
    CONF_MANUAL_TIMEOUT,
    CONF_MIN_OFF,
    CONF_MIN_ON,
    CONF_MIN_VALVES,
    CONF_NOTIFY,
    CONF_OUTDOOR,
    CONF_PID_ATTRIBUTE,
    CONF_PID_START,
    CONF_PID_STOP,
    CONF_RELAY,
    CONF_RELAY_TIMEOUT,
    CONF_ROOMS,
    CONF_SAFETY_MIN_TEMP,
    CONF_START_DEFICIT,
    CONF_STOP_DEFICIT,
    CONF_VALVE_FAILSAFE,
    CONF_VALVE_TIMEOUT,
    CONF_VALVES,
    DEFAULT_DEMAND_MODE,
    DEFAULT_HYSTERESIS,
    DEFAULT_LEARNING,
    DEFAULT_MANUAL_TIMEOUT,
    DEFAULT_MIN_OFF,
    DEFAULT_MIN_ON,
    DEFAULT_MIN_VALVES,
    DEFAULT_PID_START,
    DEFAULT_PID_STOP,
    DEFAULT_RELAY_TIMEOUT,
    DEFAULT_SAFETY_MIN_TEMP,
    DEFAULT_START_DEFICIT,
    DEFAULT_STOP_DEFICIT,
    DEFAULT_VALVE_FAILSAFE,
    DEFAULT_VALVE_TIMEOUT,
    DOMAIN,
    RELAY_VERIFY_SECONDS,
    SAVE_DELAY_S,
    STORAGE_VERSION,
)
from .demand import (
    FAILSAFE_HEAT,
    FAILSAFE_HOLD,
    MODE_DEFICIT,
    Decision,
    RoomConfig,
    ValveState,
    aggregate_room,
    build_rooms,
    decide,
    demand_met,
    detect_pid_attribute,
    manual_override_expired,
    parse_percentage,
    parse_temperature,
    sensor_timeout_seconds,
    valve_report_is_stale,
)
from .devices import pid_entity_for_climate
from .learning import RoomLearner, RoomModel, learned_call

_LOGGER = logging.getLogger(__name__)


class BoilerController:
    """Listens to valve states and switches the relay."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.decision = Decision(False, False, ())
        self._calling: set[str] = set()
        self._last_change: float | None = None
        # (relay on?, wall-clock time) of our last command; persisted across reloads.
        self._last_command: tuple[bool, float] | None = None
        self._restored_change: tuple[bool, float] | None = None
        self._commanded: bool | None = None
        self._commanded_at: float | None = None
        self._relay_bad_since: float | None = None
        self.alerts: set[str] = set()
        self.max_deficit: float | None = None
        self.effective_deficit: float | None = None
        self.demand_mode = DEFAULT_DEMAND_MODE
        self.start_deficit = DEFAULT_START_DEFICIT
        self.stop_deficit = DEFAULT_STOP_DEFICIT
        self.manual_override: bool | None = None
        self._manual_set_at: float | None = None
        self.max_pid_demand: float | None = None
        self.cumulative_temp_delta: float | None = None
        self.cumulative_pid_demand: float | None = None
        self.pid_sources: dict[str, str] = {}
        self.safety_override = False
        self.learners: dict[str, RoomLearner] = {}
        self._store = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}.learning"
        )
        self._listeners: list[Callable[[], None]] = []
        self._unsubs: list[Callable[[], None]] = []
        # Evaluations run one at a time and never after stop(), so none can command the relay late.
        self._eval_lock = asyncio.Lock()
        self._stopped = False

    async def async_load(self) -> None:
        data = await self._store.async_load()
        last = data.get("last_command") if isinstance(data, dict) else None
        if (
            isinstance(last, list)
            and len(last) == 2
            and isinstance(last[0], bool)
            and isinstance(last[1], (int, float))
            and not isinstance(last[1], bool)
            and math.isfinite(last[1])
        ):
            self._restored_change = (last[0], float(last[1]))
        rooms = data.get("rooms") if isinstance(data, dict) else None
        if not isinstance(rooms, dict):
            return
        for entity_id, model in rooms.items():
            if isinstance(entity_id, str):
                self.learners[entity_id] = RoomLearner(model=RoomModel.from_dict(model))

    def _learner(self, entity_id: str) -> RoomLearner:
        return self.learners.setdefault(entity_id, RoomLearner())

    def _schedule_save(self) -> None:
        self._store.async_delay_save(self._dump, SAVE_DELAY_S)

    def _dump(self) -> dict:
        data: dict = {"rooms": {k: v.model.to_dict() for k, v in self.learners.items()}}
        if self._last_command is not None:
            data["last_command"] = list(self._last_command)
        return data

    async def async_reset_learning(self) -> None:
        self.learners.clear()
        await self._store.async_remove()
        if self._last_command is not None:
            self._store.async_delay_save(
                self._dump, 1
            )  # keep the relay lockout, drop only the models
        self._publish(self.decision)

    async def async_set_manual_override(self, state: bool) -> None:
        self.manual_override = state
        self._manual_set_at = time.monotonic()
        await self.async_evaluate()

    async def async_resume_automatic(self) -> None:
        self.manual_override = None
        self._manual_set_at = None
        await self.async_evaluate()

    @property
    def manual_override_seconds_left(self) -> int | None:
        """Seconds until the manual override expires; None if none is active or it never expires."""
        timeout = self._manual_timeout_seconds()
        if self.manual_override is None or self._manual_set_at is None or timeout <= 0:
            return None
        return max(0, int(timeout - (time.monotonic() - self._manual_set_at)))

    def _manual_timeout_seconds(self) -> float:
        return float(self._cfg.get(CONF_MANUAL_TIMEOUT, DEFAULT_MANUAL_TIMEOUT)) * 60

    def _expire_manual_override(self) -> None:
        if manual_override_expired(
            self._manual_set_at, time.monotonic(), self._manual_timeout_seconds()
        ):
            _LOGGER.info(
                "Manual boiler override expired, returning to automatic control"
            )
            self.manual_override = None
            self._manual_set_at = None

    def _rooms(self, cfg: dict) -> list[RoomConfig]:
        return build_rooms(list(cfg[CONF_VALVES]), cfg.get(CONF_ROOMS))

    @property
    def _temperature_unit(self) -> str:
        return self.hass.config.units.temperature_unit

    def _sensor_temp(
        self, entity_id: str | None, now=None, timeout_seconds: float = 0
    ) -> float | None:
        """Plausible temperature in degC from a room sensor; None if missing, stale or invalid."""
        state = self.hass.states.get(entity_id) if entity_id else None
        if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return None
        if now is not None:
            last_reported = getattr(state, "last_reported", None) or state.last_updated
            if valve_report_is_stale(last_reported, now, timeout_seconds):
                return None
        return parse_temperature(
            state.state, state.attributes.get("unit_of_measurement")
        )

    def _outdoor_temp(self, cfg: dict) -> float | None:
        return self._sensor_temp(cfg.get(CONF_OUTDOOR))

    @property
    def _cfg(self) -> dict:
        return {**self.entry.data, **self.entry.options}

    def add_listener(self, cb: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(cb)
        return lambda: self._listeners.remove(cb)

    def start(self) -> None:
        cfg = self._cfg
        entities = [*cfg[CONF_VALVES], cfg[CONF_RELAY]]
        entities += [r.sensor for r in self._rooms(cfg) if r.sensor]
        entities += [e for e in map(self._pid_entity, cfg[CONF_VALVES]) if e]
        self._unsubs.append(
            async_track_state_change_event(self.hass, entities, self._on_change)
        )
        # Re-evaluate periodically so min on/off lockouts expire without a state change.
        self._unsubs.append(
            async_track_time_interval(self.hass, self._on_timer, timedelta(seconds=30))
        )
        # At boot the valves' states may not exist yet; wait until Home Assistant has started.
        if self.hass.state is CoreState.running:
            self._spawn_evaluation()
        else:
            self._unsubs.append(async_at_started(self.hass, self._on_started))

    def stop(self) -> None:
        self._stopped = True
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()

    def _spawn_evaluation(self) -> None:
        """Evaluate in a task tied to the config entry, so it is cancelled on unload."""
        self.entry.async_create_background_task(
            self.hass, self.async_evaluate(), f"{DOMAIN} evaluation"
        )

    @callback
    def _on_started(self, _hass: HomeAssistant) -> None:
        self._spawn_evaluation()

    @callback
    def _on_change(self, event: Event) -> None:
        self._spawn_evaluation()

    async def _on_timer(self, _now) -> None:
        await self.async_evaluate()

    def _pid_entity(self, climate_id: str) -> str | None:
        """PID heating demand sensor of the device that owns this valve, if it has one."""
        return pid_entity_for_climate(self.hass, climate_id)

    def _snapshot(
        self,
        entity_id: str,
        now,
        timeout_seconds: float,
        pid_attribute: str | None,
        pid_entity: str | None = None,
    ) -> ValveState:
        state = self.hass.states.get(entity_id)
        if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return ValveState(entity_id, False, None, None, None, None)
        last_reported = getattr(state, "last_reported", None) or state.last_updated
        if valve_report_is_stale(last_reported, now, timeout_seconds):
            return ValveState(entity_id, False, None, None, None, None)
        attrs = state.attributes
        pid_demand = None
        pid_source = None
        # 1) manual attribute from older versions, 2) the device's PID sensor, 3) auto-detected attribute
        if pid_attribute:
            pid_demand = parse_percentage(attrs.get(pid_attribute))
            pid_source = pid_attribute
        if pid_demand is None and pid_entity:
            pid_state = self.hass.states.get(pid_entity)
            if pid_state is not None and pid_state.state not in (
                STATE_UNAVAILABLE,
                STATE_UNKNOWN,
            ):
                pid_demand = parse_percentage(pid_state.state)
                pid_source = pid_entity
        if pid_demand is None:
            detected = detect_pid_attribute(attrs)
            if detected:
                pid_source, pid_demand = detected
        if pid_demand is None:
            pid_source = None
        unit = self._temperature_unit
        return ValveState(
            entity_id,
            True,
            state.state,
            attrs.get("hvac_action"),
            parse_temperature(attrs.get("current_temperature"), unit),
            parse_temperature(attrs.get("temperature"), unit),
            pid_demand,
            pid_source,
        )

    async def async_evaluate(self) -> None:
        """Run one control cycle; a failure raises a critical alert instead of silently stalling."""
        async with self._eval_lock:
            if self._stopped:
                return
            await self._guarded_evaluate()

    async def _guarded_evaluate(self) -> None:
        try:
            await self._async_evaluate()
        except Exception as err:  # noqa: BLE001 - the relay must never be left unmanaged silently
            _LOGGER.exception("Boiler control evaluation failed")
            self._raise_alert(
                "evaluation_failed",
                f"Boiler control failed: {err}. The relay {self._cfg.get(CONF_RELAY)} keeps its "
                "current state and is not being managed. Check the Home Assistant log.",
            )
        else:
            self._clear_alert("evaluation_failed")

    async def _async_evaluate(self) -> None:
        self._expire_manual_override()
        cfg = self._cfg
        relay = cfg[CONF_RELAY]
        if all(self.hass.states.get(v) is None for v in cfg[CONF_VALVES]):
            # No valve state exists at all: they have not loaded yet (e.g. right after a restart).
            # That is not "no demand", so leave the relay alone and do not arm any lockout.
            _LOGGER.debug("No valve state available yet, not switching %s", relay)
            return
        hysteresis = float(cfg.get(CONF_HYSTERESIS, DEFAULT_HYSTERESIS))
        timeout_seconds = float(cfg.get(CONF_VALVE_TIMEOUT, DEFAULT_VALVE_TIMEOUT)) * 60
        sensor_timeout = sensor_timeout_seconds(timeout_seconds)
        failsafe = cfg.get(CONF_VALVE_FAILSAFE, DEFAULT_VALVE_FAILSAFE)
        mode = cfg.get(CONF_DEMAND_MODE, DEFAULT_DEMAND_MODE)
        safety_temp = float(cfg.get(CONF_SAFETY_MIN_TEMP, DEFAULT_SAFETY_MIN_TEMP))
        min_valves = int(cfg.get(CONF_MIN_VALVES, DEFAULT_MIN_VALVES))
        start_deficit = float(cfg.get(CONF_START_DEFICIT, DEFAULT_START_DEFICIT))
        stop_deficit = float(cfg.get(CONF_STOP_DEFICIT, DEFAULT_STOP_DEFICIT))
        self.demand_mode = mode
        self.start_deficit = start_deficit
        self.stop_deficit = stop_deficit
        now = dt_util.utcnow()

        relay_state = self.hass.states.get(relay)
        relay_ok = relay_state is not None and relay_state.state not in (
            STATE_UNAVAILABLE,
            STATE_UNKNOWN,
        )
        boiler_is_on = relay_ok and relay_state.state == STATE_ON
        previously_calling = self._calling

        calling: list[str] = []
        failsafe_calling = False
        deficits: list[float] = []
        positive_deficits: list[float] = []
        effective: list[float] = []
        pid_demands: list[float] = []
        pid_sources: dict[str, str] = {}
        too_cold = False
        learning_on = bool(cfg.get(CONF_LEARNING, DEFAULT_LEARNING))
        outdoor = self._outdoor_temp(cfg)
        # Legacy override from older versions; normally the attribute is auto-detected per valve.
        pid_attribute = (cfg.get(CONF_PID_ATTRIBUTE) or "").strip() or None
        pid_start = float(cfg.get(CONF_PID_START, DEFAULT_PID_START))
        pid_stop = float(cfg.get(CONF_PID_STOP, DEFAULT_PID_STOP))
        mono = time.monotonic()
        for room_cfg in self._rooms(cfg):
            name = room_cfg.name
            snaps = [
                self._snapshot(
                    e, now, timeout_seconds, pid_attribute, self._pid_entity(e)
                )
                for e in room_cfg.valves
            ]
            sensor_temp = self._sensor_temp(room_cfg.sensor, now, sensor_timeout)
            room = aggregate_room(
                snaps,
                hysteresis,
                name in previously_calling,
                sensor_temp,
            )
            if not room.available:
                # A cold room sensor still triggers frost protection while its valves are offline.
                if (
                    safety_temp > 0
                    and sensor_temp is not None
                    and sensor_temp <= safety_temp
                ):
                    too_cold = True
                # Every valve of the room is unresponsive: apply the configured failsafe.
                if failsafe == FAILSAFE_HEAT or (
                    failsafe == FAILSAFE_HOLD and name in previously_calling
                ):
                    calling.append(name)
                    failsafe_calling = True
                continue
            if not room.active:
                continue
            for valve in snaps:
                if valve.available and valve.pid_demand is not None:
                    pid_sources[valve.entity_id] = valve.pid_source
                    if valve.hvac_mode not in (None, "off"):
                        pid_demands.append(valve.pid_demand)
            was_calling = name in previously_calling
            wants_heat = room.calling
            deficit = None
            if room.temp is not None and room.target is not None:
                deficit = room.target - room.temp
            contribution = deficit
            if learning_on and deficit is not None:
                learner = self._learner(name)
                learner.observe(
                    mono,
                    room.temp,
                    room.target,
                    boiler_is_on and room.calling,
                    outdoor,
                    start_deficit,
                )
                if mode == MODE_DEFICIT:
                    base = (
                        deficit > stop_deficit
                        if was_calling
                        else deficit >= start_deficit
                    )
                else:
                    base = room.calling
                wants_heat = learned_call(
                    learner.model,
                    base,
                    was_calling,
                    room.temp,
                    room.target,
                    outdoor,
                    start_deficit,
                )
                if learner.model.ready:
                    contribution = max(deficit, start_deficit) if wants_heat else 0.0
                self._schedule_save()
            if wants_heat:
                calling.append(name)
            if deficit is not None:
                deficits.append(deficit)
                positive_deficits.append(max(0.0, deficit))
                effective.append(contribution)
            if safety_temp > 0 and room.temp is not None and room.temp <= safety_temp:
                too_cold = True
        self._calling = set(calling)
        self.pid_sources = pid_sources
        self.max_deficit = max(deficits) if deficits else None
        self.max_pid_demand = max(pid_demands) if pid_demands else None
        self.cumulative_temp_delta = (
            sum(positive_deficits) if positive_deficits else None
        )
        self.cumulative_pid_demand = sum(pid_demands) if pid_demands else None
        self.safety_override = too_cold
        effective_deficit = max(effective) if effective else None
        self.effective_deficit = effective_deficit

        demand = demand_met(
            mode,
            len(calling),
            effective_deficit,
            min_valves,
            start_deficit,
            stop_deficit,
            boiler_is_on,
            failsafe_calling,
            self.max_pid_demand,
            pid_start,
            pid_stop,
        )

        if not relay_ok:
            _LOGGER.debug("Relay %s unavailable, not switching", relay)
            await self._check_relay(cfg, None, False)
            self._publish(Decision(demand or too_cold, False, tuple(sorted(calling))))
            return
        if self._last_change is None and self._restored_change is not None:
            # After a restart or reload, re-arm the lockouts from the persisted
            # time of our last command, if the relay is still in that state.
            was_on, changed_at = self._restored_change
            self._restored_change = None
            if was_on == boiler_is_on:
                age = dt_util.utcnow().timestamp() - changed_at
                # A negative age means the wall clock is behind the persisted
                # time (e.g. NTP not synced yet after a power cut). Treat the
                # lockout as expired rather than re-arming it for its full window.
                if age >= 0:
                    self._last_change = time.monotonic() - age
        since = None
        if self._last_change is not None:
            since = time.monotonic() - self._last_change

        decision = decide(
            calling,
            min_valves,
            boiler_is_on,
            since,
            float(cfg.get(CONF_MIN_ON, DEFAULT_MIN_ON)) * 60,
            float(cfg.get(CONF_MIN_OFF, DEFAULT_MIN_OFF)) * 60,
            demand=demand,
            force_on=too_cold,
            manual_override=self.manual_override,
        )
        if decision.boiler_on == boiler_is_on:
            # Relay already matches what we want (e.g. changed manually): nothing to verify.
            self._commanded = None
            self._commanded_at = None
        await self._check_relay(cfg, relay_state, boiler_is_on)
        if decision.boiler_on != boiler_is_on:
            await self._command(relay, decision.boiler_on)
        self._publish(decision)

    def _needs_retry(self, boiler_is_on: bool) -> bool:
        """True if a previous command did not take effect within the verify window."""
        return (
            self._commanded is not None
            and self._commanded != boiler_is_on
            and self._commanded_at is not None
            and time.monotonic() - self._commanded_at >= RELAY_VERIFY_SECONDS
        )

    async def _command(self, relay: str, on: bool) -> None:
        if self._stopped:
            return
        try:
            await self.hass.services.async_call(
                "switch" if relay.startswith("switch.") else "homeassistant",
                "turn_on" if on else "turn_off",
                {"entity_id": relay},
                blocking=True,
            )
        except Exception as err:  # noqa: BLE001 - any service failure must raise an alert
            _LOGGER.error("Switching relay %s failed: %s", relay, err)
            self._raise_alert(
                "relay_command_failed",
                f"Could not turn {relay} {'on' if on else 'off'}: {err}. "
                "The boiler relay may be stuck in its current state.",
            )
            self._mark_commanded(on)
            return
        if self._mark_commanded(on):
            self._last_change = time.monotonic()
            self._last_command = (on, dt_util.utcnow().timestamp())
            # Save soon: a reload right after a switch must still see it.
            self._store.async_delay_save(self._dump, 1)

    def _mark_commanded(self, on: bool) -> bool:
        """Record the command; keep the original timestamp when re-sending the same one."""
        if self._commanded == on:
            return False
        self._commanded, self._commanded_at = on, time.monotonic()
        return True

    async def _check_relay(self, cfg: dict, relay_state, boiler_is_on: bool) -> None:
        """Raise or clear critical alerts for an unresponsive or stuck relay."""
        relay = cfg[CONF_RELAY]
        timeout = float(cfg.get(CONF_RELAY_TIMEOUT, DEFAULT_RELAY_TIMEOUT)) * 60
        if relay_state is None:
            if self._relay_bad_since is None:
                self._relay_bad_since = time.monotonic()
            if time.monotonic() - self._relay_bad_since >= timeout:
                last = (
                    "on"
                    if self._commanded
                    else "off"
                    if self._commanded is False
                    else "unknown"
                )
                self._raise_alert(
                    "relay_unavailable",
                    f"Boiler relay {relay} has been unavailable for over "
                    f"{int(timeout // 60)} min (last commanded state: {last}). "
                    "It may be stuck ON. Check the boiler manually.",
                )
        else:
            self._relay_bad_since = None
            self._clear_alert("relay_unavailable")
            if self._needs_retry(boiler_is_on):
                self._raise_alert(
                    "relay_stuck",
                    f"Boiler relay {relay} is {'on' if boiler_is_on else 'off'} but was "
                    f"commanded {'on' if self._commanded else 'off'} more than "
                    f"{RELAY_VERIFY_SECONDS}s ago. It may be stuck.",
                )
            elif self._commanded is None or self._commanded == boiler_is_on:
                self._clear_alert("relay_stuck")
                self._clear_alert("relay_command_failed")

    def _raise_alert(self, key: str, message: str) -> None:
        if key in self.alerts:
            return
        self.alerts.add(key)
        _LOGGER.critical(message)
        title = "Boiler relay problem"
        notification_id = f"{DOMAIN}_{self.entry.entry_id}_{key}"
        persistent_notification.async_create(
            self.hass, message, title=title, notification_id=notification_id
        )
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            f"{self.entry.entry_id}_{key}",
            is_fixable=False,
            severity=ir.IssueSeverity.CRITICAL,
            translation_key=key,
            translation_placeholders={"relay": self._cfg[CONF_RELAY]},
        )
        service = (self._cfg.get(CONF_NOTIFY) or "").strip()
        if service:
            self.hass.async_create_task(self._send_notify(service, title, message))

    async def _send_notify(self, service: str, title: str, message: str) -> None:
        name = service.removeprefix("notify.")
        try:
            await self.hass.services.async_call(
                "notify",
                name,
                {
                    "title": title,
                    "message": message,
                    "data": {
                        "push": {
                            "sound": {"name": "default", "critical": 1, "volume": 1.0}
                        },
                        "ttl": 0,
                        "priority": "high",
                    },
                },
                blocking=True,
            )
        except Exception as err:  # noqa: BLE001 - notify service is user-configured and may be missing; a failed alert push must not break the evaluation
            _LOGGER.error("Critical notification via %s failed: %s", service, err)

    def _clear_alert(self, key: str) -> None:
        if key not in self.alerts:
            return
        self.alerts.discard(key)
        persistent_notification.async_dismiss(
            self.hass, f"{DOMAIN}_{self.entry.entry_id}_{key}"
        )
        ir.async_delete_issue(self.hass, DOMAIN, f"{self.entry.entry_id}_{key}")

    def _publish(self, decision: Decision) -> None:
        self.decision = decision
        for cb in list(self._listeners):
            try:
                cb()
            except Exception:  # noqa: BLE001 - one broken entity must not block the others
                _LOGGER.exception("Updating a Boiler Heat Demand entity failed")
