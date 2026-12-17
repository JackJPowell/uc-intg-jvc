"""
This module implements the JVC Projector communication of the Remote Two/3 integration driver.

"""

import asyncio
import logging
import math
from asyncio import AbstractEventLoop
from collections.abc import Coroutine
from copy import copy
from typing import Any

from jvcprojector import JvcProjector
from jvcprojector import command as jvc_cmd
from jvcprojector.command.base import Command as JvcCommand
from jvcprojector.command.base import LaserPowerParameter
from jvcprojector.command.command import SPECIFICATIONS
from jvcprojector.error import JvcProjectorConnectionError, JvcProjectorError, JvcProjectorTimeoutError
from ucapi import EntityTypes, media_player
from ucapi.number import Attributes as NumberAttributes
from ucapi.number import States as NumberStates
from ucapi.select import States as SelectStates
from ucapi.sensor import States as SensorStates
from ucapi_framework import (
    BaseConfigManager,
    BaseIntegrationDriver,
    EntitySource,
    ExternalClientDevice,
    create_entity_id,
)
from ucapi_framework.helpers import (
    MediaPlayerAttributes,
    SelectAttributes,
    SensorAttributes,
)

from const import SELECTS, SENSORS, JVCConfig, NumberConfig, SelectConfig, SensorConfig

_LOG = logging.getLogger(__name__)

SENSOR_POLL_INTERVAL = 30
SOURCE_SETTLE_DELAY = 5
WARMUP_SENSOR_DELAY = 60


class JVCProjector(ExternalClientDevice):
    """Representing a JVC Projector Device."""

    driver: BaseIntegrationDriver | None

    def __init__(
        self,
        device_config: JVCConfig,
        loop: AbstractEventLoop | None,
        config_manager: BaseConfigManager | None = None,
        driver: BaseIntegrationDriver | None = None,
    ) -> None:
        """Create instance with external client device base."""
        self._device_config: JVCConfig
        super().__init__(
            device_config=device_config,
            loop=loop,
            enable_watchdog=True,
            watchdog_interval=30,
            reconnect_delay=10,
            max_reconnect_attempts=3,
            config_manager=config_manager,
            driver=driver,
        )
        self._projector_lock = asyncio.Lock()
        self._tasks: set[asyncio.Task[None]] = set()
        self._closing = False
        self._sensor_poll_task: asyncio.Task | None = None
        self._source_update_task: asyncio.Task | None = None
        self._warmup_update_task: asyncio.Task | None = None
        self._source_list: list[str] = ["HDMI1", "HDMI2"]
        self._capabilities: dict[str, Any] = {}
        self._capabilities_retrieved = False

        # Entity metadata; current readings live in _state_values.
        self.sensors: dict[str, SensorConfig] = {}
        self.selects: dict[str, SelectConfig] = {}
        self.numbers: dict[str, NumberConfig] = {}

        # Single source-of-truth state dict keyed by logical name.
        # Reserved keys: "power" (media_player.States), "input" (str).
        # All sensor/select/number IDs share the same namespace.
        self._state_values: dict[str, Any] = {
            "power": None,
            "input": "",
        }
        if device_config.capabilities:
            # Convert list to dict format (same as jp.capabilities() returns)
            self._capabilities = {cmd: None for cmd in device_config.capabilities}
            self._capabilities_retrieved = bool(device_config.spec)
            # Build entities immediately from cached capabilities
            if device_config.use_sensors:
                self._build_sensors_from_capabilities()
            self._build_selects_from_capabilities()
            self._build_numbers_from_capabilities()

    @property
    def identifier(self) -> str:
        """Return the device identifier."""
        return self._device_config.identifier

    @property
    def name(self) -> str:
        """Return the device name."""
        return self._device_config.name

    @property
    def address(self) -> str | None:
        """Return the device address."""
        return self._device_config.address

    @property
    def source(self) -> str:
        """Return the current input source."""
        return self._state_values.get("input") or ""

    @property
    def source_list(self) -> list[str]:
        """Return the list of available input sources."""
        return self._source_list

    @property
    def state(self) -> media_player.States | None:
        """Return the current power state."""
        return self._state_values.get("power")

    @property
    def log_id(self) -> str:
        """Return a log identifier."""
        return self._device_config.name if self._device_config.name else self._device_config.identifier

    # ─────────────────────────────────────────────────────────────────
    # ExternalClientDevice abstract methods
    # ─────────────────────────────────────────────────────────────────

    async def create_client(self) -> Any:
        """Create the JVC projector client instance."""

        return JvcProjector(
            host=self._device_config.address,
            password=self._device_config.password,
            timeout=5.0,
        )

    async def connect_client(self) -> None:
        """Finish required initialization before the framework publishes readiness."""
        self._closing = False
        try:
            _LOG.debug(
                "[%s] Attempting to connect to projector at %s",
                self.name,
                self.address,
            )
            async with self._projector_lock:
                await self._client.connect()
            _LOG.debug("[%s] Connection established successfully", self.name)
        except JvcProjectorError as err:
            _LOG.error(
                "[%s] Failed to connect to projector: %s",
                self.name,
                err,
            )
            raise

        # Get initial power state
        try:
            _LOG.debug("[%s] Querying power state", self.name)
            async with self._projector_lock:
                power_str = await self._client.get(jvc_cmd.Power)
            self._state_values["power"] = self._convert_power_state(str(power_str))
            _LOG.debug("[%s] Power state: %s", self.name, self._state_values["power"])
        except JvcProjectorError as err:
            _LOG.error(
                "[%s] Failed to get power state: %s",
                self.name,
                err,
            )
            raise

        await self._initialize_entities()

        # Get input if projector is on
        if self._state_values["power"] == media_player.States.ON:
            async with self._projector_lock:
                input_value = await self._client.get(jvc_cmd.Input)
                if input_value:
                    self._state_values["input"] = input_value.upper()

        # Always monitor operational health, including standby and sensor-disabled devices.
        # JvcLib deliberately closes idle sockets, so socket existence is not health.
        self._sensor_poll_task = self._start_task(self._poll_sensors())
        self.push_update()

    async def _initialize_entities(self) -> None:
        """Discover required entity metadata once the projector can answer it."""
        if not self._capabilities_retrieved and self._state_values["power"] == media_player.States.ON:
            await self.discover_capabilities()
            self._store_capabilities_and_spec_in_config()
            # Only create sensor entities if use_sensors is enabled
            if self.driver and self._device_config.use_sensors:
                # Import here to avoid circular dependency
                from sensor import JVCSensor

                # Create sensor entities and register them
                self.driver.add_entities(
                    [JVCSensor(self.device_config, self, sensor_config) for sensor_config in self.sensors.values()]
                )

            # Create select entities
            if self.driver and self.selects:
                # Import here to avoid circular dependency
                from select_entity import JVCSelect

                # Create select entities and register them
                self.driver.add_entities(
                    [JVCSelect(self.device_config, self, select_config) for select_config in self.selects.values()]
                )

            if self.driver and self.numbers:
                # Import here to avoid circular dependency
                from number_entity import JVCNumber

                self.driver.add_entities(
                    [JVCNumber(self.device_config, self, config) for config in self.numbers.values()]
                )
            self._capabilities_retrieved = True

    async def disconnect_client(self) -> None:
        """Stop integration workers before closing the library-owned transport."""
        self._closing = True
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._sensor_poll_task = None
        self._source_update_task = None
        self._warmup_update_task = None
        try:
            # An in-flight foreground command owns this lock until its I/O ends.
            # Queued commands check _closing after acquiring it and cannot reopen I/O.
            async with self._projector_lock:
                if self._client is not None:
                    await self._client.disconnect()
        finally:
            self._clear_readings()
            self.push_update()

    def check_client_connected(self) -> bool:
        """Health means initialized and monitored, independent of projector power."""
        task = self._sensor_poll_task
        return (
            not self._closing
            and self._client is not None
            and task is not None
            and not task.done()
            and not task.cancelling()
        )

    def _require_client(self) -> None:
        """Reject direct or queued commands outside the initialized lifecycle."""
        if not self.check_client_connected():
            raise JvcProjectorError("Projector is not connected")

    def _clear_readings(self) -> None:
        self._state_values = dict.fromkeys(self._state_values)
        self._state_values["power"] = media_player.States.UNAVAILABLE
        self._state_values["input"] = ""

    def _connection_failed(self) -> None:
        """Make transport failures visible to the framework watchdog immediately."""
        for task in self._tasks:
            if task is not asyncio.current_task():
                task.cancel()
        self._clear_readings()
        self.push_update()

    def _start_task(self, coroutine: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        """Retain every worker, including replaced timers, until it has finished."""
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)

        def finished(done: asyncio.Task[None]) -> None:
            self._tasks.discard(done)
            if not done.cancelled() and (error := done.exception()) is not None:
                _LOG.error("[%s] Projector worker failed", self.name, exc_info=error)

        task.add_done_callback(finished)
        return task

    def send_command_background(self, command: str, **kwargs: Any) -> None:
        """Own long lens operations while allowing the Remote to receive an ACK."""
        self._require_client()
        self._start_task(self.send_command(command, **kwargs))

    # ─────────────────────────────────────────────────────────────────
    # Device command handling
    # ─────────────────────────────────────────────────────────────────

    async def send_command(self, command: str, *args: Any, **kwargs: Any) -> None:
        """
        Send a command to the projector and emit state updates.

        For stateless devices, emits the updated state after command execution
        via DeviceEvents.UPDATE.

        :param command: Command to send
        :param args: Positional arguments
        :param kwargs: Keyword arguments
        """
        try:
            _LOG.debug(
                "[%s] Sending command: %s, args: %s, kwargs: %s",
                self.name,
                command,
                args,
                kwargs,
            )

            # Acquire lock to serialize access to projector
            async with self._projector_lock:
                self._require_client()
                match command:
                    case "powerOn":
                        power = await self._client.get(jvc_cmd.Power)
                        # Normalize power state from API
                        power_state = self._convert_power_state(str(power))
                        if power_state in [
                            media_player.States.STANDBY,
                            media_player.States.OFF,
                        ]:
                            await self._client.set(jvc_cmd.Power, jvc_cmd.Power.ON)
                        self._state_values["power"] = media_player.States.ON
                        self.push_update()
                        # Delay sensor updates for 60 seconds to allow projector to warm up
                        self._schedule_warmup_sensor_update()
                    case "powerOff":
                        power = await self._client.get(jvc_cmd.Power)
                        # Normalize power state from API
                        power_state = self._convert_power_state(str(power))
                        if power_state == media_player.States.ON:
                            await self._client.set(jvc_cmd.Power, jvc_cmd.Power.OFF)
                        self._state_values["power"] = media_player.States.STANDBY
                        self.push_update()
                    case "powerToggle":
                        power = await self._client.get(jvc_cmd.Power)
                        # Normalize power state from API
                        power_state = self._convert_power_state(str(power))
                        if power_state == media_player.States.ON:
                            await self._client.set(jvc_cmd.Power, jvc_cmd.Power.OFF)
                            self._state_values["power"] = media_player.States.STANDBY
                            self.push_update()
                        elif power_state in [
                            media_player.States.STANDBY,
                            media_player.States.OFF,
                        ]:
                            await self._client.set(jvc_cmd.Power, jvc_cmd.Power.ON)
                            self._state_values["power"] = media_player.States.ON
                            self.push_update()
                            self._schedule_warmup_sensor_update()
                        else:
                            self._state_values["power"] = power_state
                            self.push_update()

                    case "setInput":
                        source = (kwargs.get("source") or "HDMI1").upper()
                        remote_cmd = jvc_cmd.Remote.HDMI1  # Default to HDMI1
                        if source == "HDMI2":
                            remote_cmd = jvc_cmd.Remote.HDMI2
                        await self._client.remote(remote_cmd)
                        self._state_values["input"] = source
                        self.push_update()
                        self._schedule_source_update()

                    case "remote":
                        code = kwargs.get("code")
                        if code:
                            # For Remote commands, just check if Remote class is supported
                            # Individual remote values don't need separate support checks
                            if not self._client.supports(jvc_cmd.Remote):
                                _LOG.warning(
                                    "[%s] Remote commands not supported",
                                    self.name,
                                )
                                return
                            await self._client.remote(code)

                    case "operation":
                        cmd_class = kwargs.get("cmd_class")
                        value = kwargs.get("value")
                        if cmd_class and value is not None:
                            # Operation commands use set() with command class and value
                            if not self._client.supports(cmd_class):
                                _LOG.warning(
                                    "[%s] Operation command %s not supported",
                                    self.name,
                                    cmd_class.__name__,
                                )
                                return

                            await self._client.set(cmd_class, value)

                            # Single write covers sensor, select, and any other entity
                            # sharing the same key in _state_values
                            for sensor_id, sensor_config in self.sensors.items():
                                if sensor_config.query_command == cmd_class:
                                    self._state_values[sensor_id] = str(value)
                                    self.push_update()
                                    break

                    case _:
                        _LOG.warning("[%s] Unknown command: %s", self.name, command)

        except KeyError as err:
            _LOG.error(
                "[%s] Missing parameter for command %s: %s",
                self.name,
                command,
                err,
            )
            raise
        except (JvcProjectorConnectionError, JvcProjectorTimeoutError, OSError):
            self._connection_failed()
            raise
        except JvcProjectorError as err:
            _LOG.error(
                "[%s] Error sending command %s: %s",
                self.name,
                command,
                err,
            )
            raise

    async def discover_capabilities(self) -> None:
        """Discover projector capabilities and build dynamic sensor/select lists.

        This must be called after connection is established.
        """
        try:
            async with self._projector_lock:
                # Get capabilities and projector info
                self._capabilities = self._client.capabilities()

                # Get spec and model if not already stored
                if not self._device_config.spec:
                    self._device_config.spec = self._client.spec
                    self._device_config.model = self._client.model
                    _LOG.info(
                        "[%s] Detected spec: %s, model: %s",
                        self.name,
                        self._device_config.spec,
                        self._device_config.model,
                    )

            # Build sensor list from supported queryable commands
            if self._device_config.use_sensors:
                self._build_sensors_from_capabilities()

            # Build select list from supported operation commands
            self._build_selects_from_capabilities()
            self._build_numbers_from_capabilities()

        except JvcProjectorError as err:
            _LOG.error(
                "[%s] Error discovering capabilities: %s",
                self.name,
                err,
            )
            raise

    def _build_sensors_from_capabilities(self) -> None:
        """Filter SENSORS dict based on projector capabilities."""
        new_sensors = {}

        # Add sensors for discovered capabilities
        for cmd_name in self._capabilities:
            if cmd_name in SENSORS:
                # Create a copy to avoid sharing instances between devices
                sensor_config = copy(SENSORS[cmd_name])
                sensor_id = sensor_config.identifier
                _LOG.debug(
                    "[%s] Adding sensor: %s (command: %s)",
                    self.name,
                    sensor_id,
                    cmd_name,
                )
                new_sensors[sensor_id] = sensor_config

        self.sensors = new_sensors

    def _build_selects_from_capabilities(self) -> None:
        """Filter SELECTS dict based on projector capabilities and populate options."""
        new_selects = {}

        # Add selects for discovered capabilities
        for cmd_name in self._capabilities:
            if cmd_name in SELECTS:
                # Create a copy to avoid sharing instances between devices
                select_config = copy(SELECTS[cmd_name])
                select_id = select_config.identifier

                # Extract options from command description
                try:
                    options = self._extract_command_options(select_config.command_class)
                    if options:
                        select_config.options = options
                        _LOG.debug(
                            "[%s] Adding select: %s (command: %s, options: %d)",
                            self.name,
                            select_id,
                            cmd_name,
                            len(options),
                        )
                        new_selects[select_id] = select_config
                    else:
                        _LOG.warning(
                            "[%s] No options found for select %s, skipping",
                            self.name,
                            select_id,
                        )
                except JvcProjectorError as err:
                    _LOG.warning(
                        "[%s] Failed to get options for %s: %s",
                        self.name,
                        select_id,
                        err,
                    )

        self.selects = new_selects

    def _build_numbers_from_capabilities(self) -> None:
        """Offer laser adjustment only for a supported numeric read/write parameter."""
        self.numbers = {}
        command_class = jvc_cmd.LaserPower
        if (
            command_class.__name__ not in self._capabilities
            or not command_class.reference
            or not command_class.operation
            or not self._device_config.spec
        ):
            return

        spec_name = self._device_config.spec.split("-")[0]
        # Resolve from the library's per-spec parameter map without changing its
        # global command cache (other connected projectors may use another spec).
        parameters = command_class.parameter
        if not isinstance(parameters, dict):
            return
        for specs, parameter in parameters.items():
            specs = specs if isinstance(specs, tuple) else (specs,)
            if any(spec.name == spec_name for spec in specs):
                if isinstance(parameter, LaserPowerParameter):
                    # LaserPowerParameter reads/writes 0..1, rounded to 0.01.
                    # Expose that same range and resolution as percent in the UI.
                    self.numbers["laser_power"] = NumberConfig(
                        identifier="laser_power",
                        name="Laser Power",
                        command_class=command_class,
                        minimum=0,
                        maximum=100,
                        step=1,
                        unit="%",
                        scale=100,
                    )
                return

    def get_number_attributes(self, number_id: str) -> dict[str, Any] | None:
        """Return the numeric readback, clearing unavailable or unknown values."""
        config = self.numbers.get(number_id)
        if config is None:
            return None
        value = self._state_values.get(number_id)
        available = (
            self.state == media_player.States.ON
            and isinstance(value, (int, float))
            and math.isfinite(value)
            and config.minimum <= value * config.scale <= config.maximum
        )
        return {
            NumberAttributes.STATE: NumberStates.ON if available else NumberStates.UNAVAILABLE,
            NumberAttributes.VALUE: round(value * config.scale, 6)
            if isinstance(value, (int, float)) and available
            else None,
        }

    async def set_number_value(self, number_id: str, value: float, *, relative: bool = False) -> bool:
        """Serialize adjustment and readback, using the projector's actual value."""
        config = self.numbers.get(number_id)
        if config is None or self._client is None or self.state != media_player.States.ON:
            return False
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            return False
        if not relative and not config.minimum <= value <= config.maximum:
            return False
        try:
            async with self._projector_lock:
                if not self.check_client_connected() or self.state != media_player.States.ON:
                    return False
                if relative:
                    current = float(await self._client.get(config.command_class)) * config.scale
                    if not math.isfinite(current) or not config.minimum <= current <= config.maximum:
                        raise ValueError("Invalid laser power reading")
                    value = max(config.minimum, min(config.maximum, current + value))
                value = config.minimum + round((value - config.minimum) / config.step) * config.step
                await self._client.set(config.command_class, value / config.scale)
                # Read back instead of assuming the requested value was applied.
                actual = float(await self._client.get(config.command_class))
                if not math.isfinite(actual) or not config.minimum <= actual * config.scale <= config.maximum:
                    raise ValueError("Invalid laser power readback")
                self._state_values[number_id] = actual
            self.push_update()
            return True
        except (JvcProjectorError, OSError, TypeError, ValueError) as err:
            if isinstance(err, (JvcProjectorConnectionError, JvcProjectorTimeoutError, OSError)):
                self._connection_failed()
            _LOG.warning("[%s] Failed to adjust %s: %s", self.name, number_id, err)
            self._state_values[number_id] = None
            self.push_update()
            return False

    def _extract_command_options(self, command_class: Any) -> list[str]:
        """Extract valid options from a command class for the connected projector's spec.

        Resolves command parameters statically using the stored spec — no live
        client connection required.

        Args:
            command_class: The command class (e.g., command.PictureMode)

        Returns:
            List of valid option strings for this command, or empty list if
            no spec is available or the command is not supported by this model.
        """
        spec_name = self._device_config.spec
        if not spec_name:
            _LOG.debug(
                "[%s] No spec stored yet; cannot resolve options for %s",
                self.name,
                command_class.__name__,
            )
            return []

        # Strip any model suffix (spec string may be e.g. "CS20241-B8A1")
        base_spec_name = spec_name.split("-")[0]
        spec = next((s for s in SPECIFICATIONS if s.name == base_spec_name), None)
        if spec is None:
            _LOG.warning(
                "[%s] Unknown spec '%s'; cannot resolve options for %s",
                self.name,
                spec_name,
                command_class.__name__,
            )
            return []

        try:
            getattr(command_class, "_resolve")(spec)
            resolved = getattr(command_class, "_parameter", None)
            if not resolved or not resolved.supported():
                return []
            description = command_class.describe()
            param = description.get("parameter", {})
            if isinstance(param, dict) and "write" in param:
                return list(param["write"].values())
            return []
        except (AttributeError, KeyError, TypeError, ValueError) as err:
            _LOG.warning(
                "[%s] Failed to resolve options for %s: %s",
                self.name,
                command_class.__name__,
                err,
            )
            return []
        finally:
            # Unload so the resolved _parameter doesn't bleed across device instances
            # (Command._parameter is a class-level attribute shared globally)
            JvcCommand.unload()

    async def select_option(self, select_id: str, option: str) -> bool:
        """Send a select option command to the projector and update state.

        Args:
            select_id: The select identifier (e.g., 'picture_mode')
            option: The option value to select

        Returns:
            True if the command succeeded, False otherwise.
        """
        if select_id not in self.selects:
            _LOG.warning("[%s] Unknown select '%s'", self.name, select_id)
            return False

        select_config = self.selects[select_id]
        try:
            async with self._projector_lock:
                self._require_client()
                await self._client.set(select_config.command_class, option)
            self._state_values[select_id] = option
            self.push_update()
            _LOG.info("[%s] Select '%s' set to: %s", self.name, select_id, option)
            return True
        except (JvcProjectorError, OSError) as err:
            if isinstance(err, (JvcProjectorConnectionError, JvcProjectorTimeoutError, OSError)):
                self._connection_failed()
            _LOG.error(
                "[%s] Failed to set select '%s' to '%s': %s",
                self.name,
                select_id,
                option,
                err,
            )
            return False

    def _store_capabilities_and_spec_in_config(self) -> None:
        """Store discovered capabilities, spec, and model in config for future use."""
        if not self._capabilities or not self._config_manager:
            return

        capabilities_list = list(self._capabilities.keys())
        self._device_config.capabilities = capabilities_list
        self.update_config()
        _LOG.info(
            "[%s] Stored %d capabilities, spec: %s, model: %s in config",
            self.name,
            len(capabilities_list),
            self._device_config.spec,
            self._device_config.model,
        )

    async def _update_all_sensors(self) -> None:
        """Update all sensor values with delays between queries."""
        try:
            if not self._has_configured_sensors():
                _LOG.debug(
                    "[%s] Skipping sensor value queries - no configured sensors",
                    self.name,
                )
                return

            # Only query sensor values if projector is on
            if self.state == media_player.States.ON:
                configured_sensors = self._get_configured_sensors()
                # Acquire lock to serialize access to projector
                async with self._projector_lock:
                    self._require_client()
                    # Query configured sensors that have query commands
                    # Note: sensors are only created for supported commands, so no need to check supports_command
                    for sensor_id, sensor_config in configured_sensors.items():
                        if sensor_config.query_command:
                            try:
                                value = await self._get_sensor_value(sensor_config)

                                # Single write — all entities (sensor, select, media player)
                                # that share this key will read the updated value
                                self._state_values[sensor_id] = value

                                await asyncio.sleep(0.25)
                            except (JvcProjectorConnectionError, JvcProjectorTimeoutError, OSError):
                                raise
                            except (JvcProjectorError, TypeError, ValueError) as err:
                                self._state_values[sensor_id] = None
                                _LOG.warning(
                                    "[%s] Error querying sensor '%s': %s",
                                    self.name,
                                    sensor_id,
                                    err,
                                )
                _LOG.debug("[%s] All sensor values updated", self.name)
            else:
                _LOG.debug(
                    "[%s] Skipping sensor value queries - projector state is %s",
                    self.name,
                    self.state,
                )

            # Push a single update to notify all subscribed entities
            self.push_update()

        except (JvcProjectorConnectionError, JvcProjectorTimeoutError, OSError):
            self._connection_failed()
            raise

    async def _poll_sensors(self) -> None:
        """Probe power for health and external changes, then refresh optional readings."""
        try:
            await self._update_all_sensors()
            while True:
                await asyncio.sleep(SENSOR_POLL_INTERVAL)
                async with self._projector_lock:
                    self._require_client()
                    power = await self._client.get(jvc_cmd.Power)
                    self._state_values["power"] = self._convert_power_state(power)
                    if self.state == media_player.States.ON:
                        self._state_values["input"] = (await self._client.get(jvc_cmd.Input)).upper()
                await self._initialize_entities()
                await self._update_all_sensors()
                self.push_update()
        except asyncio.CancelledError:
            raise
        except Exception:
            # Termination makes check_client_connected() false. The framework
            # owns retries and replaces this worker together with the failed client.
            self._connection_failed()
            raise

    def _has_configured_sensors(self) -> bool:
        """Return whether any sensors or numeric controls need polling."""
        return bool(self._get_configured_sensors())

    def _get_configured_sensors(self) -> dict[str, SensorConfig]:
        """Return readback queries for configured sensors and numeric controls."""
        readings = dict(self.sensors)
        for number_id, config in self.numbers.items():
            readings[number_id] = SensorConfig(
                identifier=number_id,
                name=config.name,
                query_command=config.command_class,
                value_type=float,
            )
        if not self.driver:
            return readings

        configured_ids = {
            entity.id
            for entity_type in (EntityTypes.SENSOR, EntityTypes.NUMBER)
            for entity in self.driver.filter_entities_by_type(entity_type, source=EntitySource.CONFIGURED)
        }
        return {
            reading_id: config
            for reading_id, config in readings.items()
            if (
                reading_id in self.sensors
                and create_entity_id(EntityTypes.SENSOR, self.identifier, reading_id) in configured_ids
            )
            or (
                reading_id in self.numbers
                and create_entity_id(EntityTypes.NUMBER, self.identifier, reading_id) in configured_ids
            )
        }

    async def _get_sensor_value(self, sensor_config: SensorConfig) -> str | int | float:
        """Query a sensor value, applying a timeout override when configured."""
        if sensor_config.query_timeout is None:
            return sensor_config.value_type(await self._client.get(sensor_config.query_command))

        device = getattr(self._client, "_device", None)
        conn = getattr(device, "_conn", None)
        if conn is None or not hasattr(conn, "_timeout"):
            return sensor_config.value_type(
                await asyncio.wait_for(
                    self._client.get(sensor_config.query_command),
                    timeout=sensor_config.query_timeout,
                )
            )

        original_timeout = conn._timeout
        conn._timeout = sensor_config.query_timeout
        try:
            return sensor_config.value_type(await self._client.get(sensor_config.query_command))
        finally:
            conn._timeout = original_timeout

    async def _delayed_sensor_update(self, delay: int) -> None:
        """Update sensors after a delay.

        Args:
            delay: Delay in seconds before updating sensors
        """
        _LOG.debug(
            "[%s] Delaying sensor update for %d seconds (projector warming up)",
            self.name,
            delay,
        )
        await asyncio.sleep(delay)
        _LOG.debug("[%s] Starting delayed sensor update", self.name)
        await self._update_all_sensors()

    def _schedule_source_update(self) -> None:
        """Refresh signal information after an input change has settled."""
        if not self.check_client_connected():
            return
        if self._source_update_task and not self._source_update_task.done():
            self._source_update_task.cancel()
        self._source_update_task = self._start_task(self._delayed_sensor_update(SOURCE_SETTLE_DELAY))

    def _schedule_warmup_sensor_update(self) -> None:
        """Refresh sensors after the projector has warmed up."""
        if not self.check_client_connected():
            return
        if self._warmup_update_task and not self._warmup_update_task.done():
            self._warmup_update_task.cancel()
        self._warmup_update_task = self._start_task(self._delayed_sensor_update(WARMUP_SENSOR_DELAY))

    def get_media_player_attributes(self) -> MediaPlayerAttributes:
        """Return current media player attributes built from _state_values."""
        return MediaPlayerAttributes(
            STATE=self._state_values.get("power"),
            SOURCE=self._state_values.get("input", ""),
            SOURCE_LIST=self._source_list,
        )

    def get_sensor_attributes(self, sensor_id: str) -> SensorAttributes | None:
        """Return current sensor attributes for the given sensor_id.

        Args:
            sensor_id: Sensor identifier (e.g., 'picture_mode')

        Returns:
            SensorAttributes or None if sensor_id is not known.
        """

        if sensor_id not in self.sensors:
            return None
        sensor_config = self.sensors[sensor_id]
        value = self._state_values.get(sensor_id)
        state = (
            SensorStates.ON
            if value is not None and self._state_values.get("power") == media_player.States.ON
            else SensorStates.UNAVAILABLE
        )
        return SensorAttributes(
            STATE=state,
            VALUE=value if value is not None else sensor_config.default,
            UNIT=sensor_config.unit,
        )

    def get_select_attributes(self, select_id: str) -> SelectAttributes | None:
        """Return current select attributes for the given select_id.

        Args:
            select_id: Select identifier (e.g., 'picture_mode')

        Returns:
            SelectAttributes or None if select_id is not known.
        """

        if select_id not in self.selects:
            return None
        state = (
            SelectStates.ON if self._state_values.get("power") == media_player.States.ON else SelectStates.UNAVAILABLE
        )
        return SelectAttributes(
            STATE=state,
            CURRENT_OPTION=self._state_values.get(select_id, ""),
            OPTIONS=self.selects[select_id].options or [],
        )

    def _convert_power_state(self, power: str) -> media_player.States:
        """Convert JVC power state string to ucapi media_player.States."""
        power_lower = power.lower()
        if power_lower in ["on", "warming"]:
            return media_player.States.ON
        elif power_lower in ["cooling", "standby", "off"]:
            return media_player.States.STANDBY
        else:
            _LOG.warning("Unknown power state: %s, defaulting to UNKNOWN", power)
            return media_player.States.UNKNOWN
