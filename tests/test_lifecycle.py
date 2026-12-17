"""Exercise JVC ownership and the installed framework lifecycle without hardware."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from jvcprojector import command
from jvcprojector.error import JvcProjectorConnectionError, JvcProjectorError
from ucapi import EntityTypes, Events, media_player
from ucapi.remote import Commands as RemoteCommands
from ucapi_framework import BaseIntegrationDriver, DeviceEvents, create_entity_id

import driver as entrypoint
import projector
from const import JVCConfig, SimpleCommands
from media_player import JVCMediaPlayer
from remote import JVCRemote
from setup import JVCSetupFlow


@pytest.fixture
def rig(monkeypatch):
    devices, drivers = [], []

    def client():
        async def get(cmd):
            return "standby" if cmd is command.Power else "hdmi1"

        return SimpleNamespace(
            connect=AsyncMock(),
            disconnect=AsyncMock(),
            get=AsyncMock(side_effect=get),
            set=AsyncMock(),
            remote=AsyncMock(),
            supports=Mock(return_value=True),
            capabilities=Mock(return_value={"LaserPower": {}}),
            spec="CS20241",
            model="Test model",
        )

    def device(cached=True, watchdog=False, sensors=False):
        config = JVCConfig(
            "test",
            "Test",
            "192.0.2.1",
            spec="CS20241" if cached else None,
            capabilities=["LaserPower"] if cached else [],
            use_sensors=sensors,
        )
        dev = projector.JVCProjector(config, asyncio.get_running_loop())
        dev._enable_watchdog = watchdog
        dev._max_reconnect_attempts = 3 if watchdog else None
        dev.create_client = AsyncMock(return_value=client())
        devices.append(dev)
        return dev, dev.create_client.return_value

    with asyncio.Runner(debug=True) as runner:

        def run(scenario):
            return runner.run(asyncio.wait_for(scenario, 5))

        yield SimpleNamespace(device=device, client=client, drivers=drivers, run=run)

        async def cleanup():
            for drv in drivers:
                await drv.shutdown()
            for dev in devices:
                await dev.shutdown()
                await dev.events.wait_for_complete()
            # Any remaining integration worker is a leak, not routine test cleanup.
            assert not [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]

        runner.run(cleanup())


def test_overlapping_connects_publish_only_complete_readiness(rig):
    async def scenario():
        dev, client = rig.device(cached=False)
        entered, release = asyncio.Event(), asyncio.Event()
        client.get.side_effect = AsyncMock(side_effect=lambda cmd: "on" if cmd is command.Power else "hdmi1")
        original = client.connect

        async def connect():
            entered.set()
            await release.wait()
            await original()

        client.connect = AsyncMock(side_effect=connect)
        ready = []
        dev.events.on(
            DeviceEvents.CONNECTED,
            lambda *_: ready.append((dev.is_connected, dev.source, bool(dev.numbers), dev._capabilities_retrieved)),
        )
        first = asyncio.create_task(dev.connect())
        await entered.wait()
        assert not dev.is_connected and not ready
        second = asyncio.create_task(dev.connect())
        release.set()
        assert await asyncio.gather(first, second) == [True, True]
        assert ready == [(True, "HDMI1", True, True)]
        worker = dev._sensor_poll_task
        assert await dev.connect()
        assert dev._sensor_poll_task is worker
        dev.create_client.assert_awaited_once()
        client.connect.assert_awaited_once()
        assert len(dev._tasks) == 1

    rig.run(scenario())


@pytest.mark.parametrize("phase", ["connect", "power", "capabilities", "input"])
def test_initialization_failure_closes_client_and_never_announces_readiness(rig, phase):
    async def scenario():
        dev, client = rig.device(cached=False)
        client.get.side_effect = lambda cmd: "on" if cmd is command.Power else "hdmi1"
        failing = (
            {"connect": client.connect, "power": client.get, "capabilities": client.capabilities}[phase]
            if phase != "input"
            else None
        )
        if failing is not None:
            failing.side_effect = JvcProjectorError(f"failed {phase}")
        else:
            client.get.side_effect = ["on", JvcProjectorError("failed input")]
        ready, errors = Mock(), Mock()
        dev.events.on(DeviceEvents.CONNECTED, ready)
        dev.events.on(DeviceEvents.ERROR, errors)
        assert await dev.connect() is False
        ready.assert_not_called()
        errors.assert_called_once()
        client.disconnect.assert_awaited_once()
        assert dev._client is None and not dev.is_connected
        assert dev.state == media_player.States.UNAVAILABLE
        assert not dev._tasks
        dev.create_client.return_value = rig.client()
        assert await dev.connect()

    rig.run(scenario())


@pytest.mark.parametrize("interrupt", ["cancel", "disconnect"])
def test_interrupted_startup_closes_allocated_client_and_propagates_cancellation(rig, interrupt):
    async def scenario():
        dev, client = rig.device()
        entered = asyncio.Event()

        async def connect():
            entered.set()
            await asyncio.Future()

        client.connect.side_effect = connect
        ready = Mock()
        dev.events.on(DeviceEvents.CONNECTED, ready)
        connecting = asyncio.create_task(dev.connect())
        await entered.wait()
        if interrupt == "cancel":
            connecting.cancel()
        else:
            await dev.disconnect()
        with pytest.raises(asyncio.CancelledError):
            await connecting
        client.disconnect.assert_awaited_once()
        ready.assert_not_called()
        assert not dev.is_connected and dev._client is None
        dev.create_client.return_value = rig.client()
        assert await dev.connect()

    rig.run(scenario())


def test_reconnect_waits_for_cancelled_disconnect_callers_cleanup(rig):
    async def scenario():
        dev, client = rig.device()
        assert await dev.connect()
        entered, release, attempted = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def close():
            entered.set()
            await release.wait()

        client.disconnect.side_effect = close
        disconnecting = asyncio.create_task(dev.disconnect())
        await entered.wait()
        disconnecting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await disconnecting
        dev.create_client.return_value = rig.client()

        async def reconnect():
            attempted.set()
            return await dev.connect()

        reconnecting = asyncio.create_task(reconnect())
        await attempted.wait()
        assert not reconnecting.done()
        assert dev.create_client.await_count == 1
        release.set()
        assert await reconnecting
        assert dev.create_client.await_count == 2
        client.disconnect.assert_awaited_once()

    rig.run(scenario())


def test_failed_worker_does_not_skip_other_workers_or_client_closure(rig):
    async def scenario():
        dev, client = rig.device()
        assert await dev.connect()
        dev._schedule_source_update()
        old_timer = dev._source_update_task
        dev._schedule_source_update()
        dev._schedule_warmup_sensor_update()
        lens_entered, lens_stopped = asyncio.Event(), asyncio.Event()

        async def write(*_):
            lens_entered.set()
            try:
                await asyncio.Future()
            finally:
                lens_stopped.set()

        client.set.side_effect = write
        dev.send_command_background("operation", cmd_class=command.InstallationMode, value="1")
        await lens_entered.wait()
        assert old_timer in dev._tasks or old_timer.done()

        async def failed():
            raise RuntimeError("worker failed")

        failed_task = dev._start_task(failed())
        with pytest.raises(RuntimeError, match="worker failed"):
            await failed_task
        workers = set(dev._tasks)
        await asyncio.gather(dev.disconnect(), dev.disconnect())
        assert lens_stopped.is_set()
        assert all(task.done() for task in workers)
        assert not dev._tasks and not dev.is_connected
        client.disconnect.assert_awaited_once()
        with pytest.raises(JvcProjectorError, match="not connected"):
            dev.send_command_background("powerOn")
        with pytest.raises(JvcProjectorError, match="not connected"):
            await dev.send_command("powerOn")

    rig.run(scenario())


def test_foreground_command_finishes_before_close_and_queued_command_cannot_reopen(rig):
    async def scenario():
        dev, client = rig.device()
        assert await dev.connect()
        entered, release, closing = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def remote(*_):
            entered.set()
            await release.wait()

        client.remote.side_effect = remote
        sending = asyncio.create_task(dev.send_command("remote", code="UP"))
        await entered.wait()
        original = dev.disconnect_client

        async def disconnect_client():
            closing.set()
            await original()

        dev.disconnect_client = disconnect_client
        disconnecting = asyncio.create_task(dev.disconnect())
        await closing.wait()
        queued = asyncio.create_task(dev.send_command("remote", code="DOWN"))
        client.disconnect.assert_not_awaited()
        release.set()
        await sending
        await disconnecting
        with pytest.raises(JvcProjectorError, match="not connected"):
            await queued
        client.remote.assert_awaited_once_with("UP")
        client.disconnect.assert_awaited_once()

    rig.run(scenario())


@pytest.mark.parametrize("route", ["powerOff", "powerToggle"])
def test_power_off_does_not_deadlock_or_change_transport_health(rig, route):
    async def scenario():
        dev, client = rig.device()
        assert await dev.connect()
        client.get.side_effect = None
        client.get.return_value = "on"
        await dev.send_command(route)
        assert dev.state == media_player.States.STANDBY
        assert dev.is_connected
        assert dev.get_number_attributes("laser_power") == {"state": "UNAVAILABLE", "value": None}

    rig.run(scenario())


def test_poll_loss_and_watchdog_recovery_share_initialization_with_explicit_connect(rig, monkeypatch):
    async def scenario():
        dev, first = rig.device(watchdog=True)
        second = rig.client()
        retry_started, release = asyncio.Event(), asyncio.Event()
        lost, recovered = asyncio.Event(), asyncio.Event()
        attempts = 0

        async def create():
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return first
            retry_started.set()
            await release.wait()
            return second

        dev.create_client.side_effect = create
        dev._watchdog_interval = 0
        dev._reconnect_delay = 0
        monkeypatch.setattr(projector, "SENSOR_POLL_INTERVAL", 0)
        calls = 0

        async def get(cmd):
            nonlocal calls
            calls += 1
            if calls > 1:
                raise JvcProjectorConnectionError("connection lost")
            return "standby"

        first.get.side_effect = get
        dev.events.on(DeviceEvents.DISCONNECTED, lambda *_: lost.set())
        dev.events.on(DeviceEvents.CONNECTED, lambda *_: recovered.set() if attempts > 1 else None)
        assert await dev.connect()
        await lost.wait()
        await retry_started.wait()
        assert not dev.is_connected
        first.disconnect.assert_awaited_once()
        explicit_started = asyncio.Event()

        async def connect():
            explicit_started.set()
            return await dev.connect()

        explicit = asyncio.create_task(connect())
        await explicit_started.wait()
        assert not explicit.done()
        release.set()
        await recovered.wait()
        assert await explicit is True
        assert dev.is_connected and attempts == 2
        assert dev._client is second
        assert len(dev._tasks) == 1

    rig.run(scenario())


@pytest.mark.parametrize("command_kind", ["remote", "select", "number"])
def test_command_transport_failure_invalidates_health(rig, command_kind):
    async def scenario():
        dev, client = rig.device()
        assert await dev.connect()
        dev._state_values["power"] = media_player.States.ON
        failure = JvcProjectorConnectionError("unreachable")
        if command_kind == "remote":
            client.remote.side_effect = failure
            with pytest.raises(JvcProjectorConnectionError):
                await dev.send_command("remote", code="UP")
        elif command_kind == "number":
            client.set.side_effect = failure
            assert not await dev.set_number_value("laser_power", 50)
        else:
            from const import SELECTS

            dev.selects["picture_mode"] = SELECTS["PictureMode"]
            client.set.side_effect = failure
            assert not await dev.select_option("picture_mode", "cinema")
        assert not dev.check_client_connected()
        assert dev.state == media_player.States.UNAVAILABLE

    rig.run(scenario())


@pytest.mark.parametrize(
    "entity_class,handler", [(JVCMediaPlayer, "media_player_cmd_handler"), (JVCRemote, "command_handler")]
)
def test_lens_command_handlers_use_device_owned_background_work(rig, entity_class, handler):
    async def scenario():
        dev, _ = rig.device()
        entity = entity_class(dev.device_config, dev)
        dev.send_command_background = Mock()
        cmd, params = (
            (RemoteCommands.SEND_CMD, {"command": SimpleCommands.LENS_MEMORY_1})
            if entity_class is JVCRemote
            else (SimpleCommands.LENS_MEMORY_1, None)
        )
        await getattr(entity, handler)(entity, cmd, params)
        dev.send_command_background.assert_called_once_with(
            "operation",
            cmd_class=command.InstallationMode,
            value=command.InstallationMode.MEMORY_1,
        )

    rig.run(scenario())


@pytest.mark.parametrize(
    "suspend,resume", [("on_r2_enter_standby", "on_r2_exit_standby"), ("on_r2_disconnect_cmd", "on_r2_connect_cmd")]
)
def test_driver_retains_subscription_intent_and_definitions_through_suspend(rig, monkeypatch, suspend, resume):
    async def scenario():
        drv = BaseIntegrationDriver(projector.JVCProjector, [JVCMediaPlayer, JVCRemote])
        rig.drivers.append(drv)
        monkeypatch.setattr(drv.api, "set_device_state", AsyncMock())
        config = JVCConfig("driver_test", "Test", "192.0.2.2")
        drv.add_configured_device(config, connect=False)
        eid = create_entity_id(EntityTypes.MEDIA_PLAYER, config.identifier)
        entity = drv.api.available_entities.get(eid)
        dev = entity._device
        dev.create_client = AsyncMock(side_effect=rig.client)
        ready = asyncio.Event()
        dev.events.on(DeviceEvents.CONNECTED, lambda *_: ready.set())
        await getattr(drv, suspend)()
        await drv.on_subscribe_entities([eid])
        assert not dev.is_connected
        await getattr(drv, resume)()
        await drv.on_subscribe_entities([eid])
        await ready.wait()
        await dev.events.wait_for_complete()
        assert dev.create_client.await_count == 1
        assert drv.api.configured_entities.get(eid) is entity
        await getattr(drv, suspend)()
        await dev.events.wait_for_complete()
        assert not dev.is_connected
        assert drv.api.available_entities.get(eid) is entity
        ready.clear()
        await getattr(drv, resume)()
        await ready.wait()
        await dev.events.wait_for_complete()
        assert dev.create_client.await_count == 2
        assert drv.api.configured_entities.get(eid) is entity
        # Exercise ucapi's registered callbacks, which record client intent synchronously.
        unsubscribe = drv.api._events._events[Events.UNSUBSCRIBE_ENTITIES]
        callback = next(iter(unsubscribe.values()))
        drv.api.configured_entities.remove(eid)
        await callback([eid])
        assert not dev.is_connected
        assert drv.api.available_entities.get(eid) is entity

    rig.run(scenario())


@pytest.fixture
def entrypoint_driver(monkeypatch):
    """Mock entrypoint boundaries while keeping startup and cleanup sequencing real."""
    drv = Mock()
    drv.register_all_configured_devices = AsyncMock()
    drv.api.init = AsyncMock()
    drv.run = AsyncMock()
    drv.shutdown = AsyncMock()
    factory = Mock(return_value=drv)
    monkeypatch.setattr(entrypoint, "BaseIntegrationDriver", factory)
    monkeypatch.setattr(entrypoint, "BaseConfigManager", Mock())
    monkeypatch.setattr(entrypoint, "get_config_path", Mock(return_value="/tmp"))
    monkeypatch.setattr(entrypoint, "JVCProjectorDiscovery", Mock())
    monkeypatch.setattr(entrypoint.JVCSetupFlow, "create_handler", Mock())
    return drv


@pytest.mark.parametrize("phase", ["registration", "discovery", "setup", "api", "run"])
def test_entrypoint_awaits_shutdown_after_failure(rig, entrypoint_driver, phase):
    async def scenario():
        drv = entrypoint_driver
        failing = {
            "registration": drv.register_all_configured_devices,
            "discovery": entrypoint.JVCProjectorDiscovery,
            "setup": entrypoint.JVCSetupFlow.create_handler,
            "api": drv.api.init,
            "run": drv.run,
        }[phase]
        failing.side_effect = RuntimeError("startup")
        with pytest.raises(RuntimeError, match="startup"):
            await entrypoint.main()
        drv.shutdown.assert_awaited_once()
        if phase != "run":
            drv.run.assert_not_awaited()

    rig.run(scenario())


def test_entrypoint_initializes_before_run_and_awaits_shutdown_on_return(rig, entrypoint_driver):
    async def scenario():
        drv = entrypoint_driver

        async def run():
            drv.register_all_configured_devices.assert_awaited_once_with()
            entrypoint.BaseIntegrationDriver.configure_logging.assert_called_once_with()
            entrypoint.get_config_path.assert_called_once_with(drv.api.config_dir_path)
            entrypoint.BaseConfigManager.assert_called_once_with(
                "/tmp", drv.on_device_added, drv.on_device_removed, config_class=JVCConfig
            )
            assert drv.config_manager is entrypoint.BaseConfigManager.return_value
            entrypoint.JVCProjectorDiscovery.assert_called_once_with(timeout=1, search_pattern="JVC")
            entrypoint.JVCSetupFlow.create_handler.assert_called_once_with(
                drv, discovery=entrypoint.JVCProjectorDiscovery.return_value
            )
            drv.api.init.assert_awaited_once_with("driver.json", entrypoint.JVCSetupFlow.create_handler.return_value)
            drv.shutdown.assert_not_awaited()

        drv.run.side_effect = run
        await entrypoint.main()
        drv.run.assert_awaited_once_with()
        drv.shutdown.assert_awaited_once_with()

    rig.run(scenario())


def test_setup_cancellation_closes_its_temporary_client(rig, monkeypatch):
    async def scenario():
        client = rig.client()
        entered = asyncio.Event()

        async def connect():
            entered.set()
            await asyncio.Future()

        client.connect.side_effect = connect
        monkeypatch.setattr("setup.JvcProjector", Mock(return_value=client))
        flow = object.__new__(JVCSetupFlow)
        querying = asyncio.create_task(flow.query_device({"address": "192.0.2.1"}))
        await entered.wait()
        querying.cancel()
        with pytest.raises(asyncio.CancelledError):
            await querying
        client.disconnect.assert_awaited_once()

    rig.run(scenario())


def test_discovery_after_standby_preserves_sensor_disable_and_registers_once(rig, monkeypatch):
    async def scenario():
        dev, client = rig.device(cached=False)
        dev._driver = Mock()
        dev._driver.filter_entities_by_type.return_value = []
        registered, allow_on, next_poll = asyncio.Event(), asyncio.Event(), asyncio.Event()
        dev._driver.add_entities.side_effect = lambda *_: registered.set()
        power_calls = 0

        async def get(cmd):
            nonlocal power_calls
            if cmd is command.Power:
                power_calls += 1
                if power_calls == 1:
                    return "standby"
                if power_calls == 2:
                    await allow_on.wait()
                    return "on"
                next_poll.set()
                await asyncio.Future()
            return "hdmi2"

        client.get.side_effect = get
        monkeypatch.setattr(projector, "SENSOR_POLL_INTERVAL", 0)
        assert await dev.connect()
        assert dev.state == media_player.States.STANDBY and dev.is_connected
        assert not dev._capabilities_retrieved
        allow_on.set()
        await registered.wait()
        await next_poll.wait()
        assert dev._capabilities_retrieved and dev.numbers and not dev.sensors
        assert dev.source == "HDMI2"
        client.capabilities.assert_called_once()
        dev._driver.add_entities.assert_called_once()
        dev.create_client.assert_awaited_once()

    rig.run(scenario())


def test_failed_public_client_close_still_clears_readings_and_allows_reconnect(rig):
    async def scenario():
        dev, client = rig.device()
        assert await dev.connect()
        client.disconnect.side_effect = OSError("close failed")
        dev._state_values["laser_power"] = 0.5
        await dev.disconnect()
        assert dev._client is None and not dev._tasks and not dev.is_connected
        assert dev.get_number_attributes("laser_power")["value"] is None
        dev.create_client.return_value = rig.client()
        assert await dev.connect()

    rig.run(scenario())


@pytest.mark.parametrize("failure", ["initial", "terminated"])
def test_watchdog_recovers_failed_startup_or_terminated_poll_worker(rig, failure):
    async def scenario():
        dev, first = rig.device(watchdog=True)
        second = rig.client()
        recovered = asyncio.Event()
        dev.create_client.side_effect = [first, second]
        dev._watchdog_interval = 0
        dev._reconnect_delay = 0
        connections = 0

        def connected(*_):
            nonlocal connections
            connections += 1
            if connections == (1 if failure == "initial" else 2):
                recovered.set()

        dev.events.on(DeviceEvents.CONNECTED, connected)
        if failure == "initial":
            first.connect.side_effect = JvcProjectorError("startup failed")
            assert await dev.connect() is False
        else:
            assert await dev.connect()
            dev._sensor_poll_task.cancel()
            assert not dev.is_connected
        await recovered.wait()
        assert dev.is_connected and dev._client is second
        assert dev.create_client.await_count == 2
        first.disconnect.assert_awaited_once()

    rig.run(scenario())


def test_disconnect_during_watchdog_recovery_closes_new_client_without_late_restart(rig):
    async def scenario():
        dev, first = rig.device(watchdog=True)
        second = rig.client()
        entered = asyncio.Event()

        async def connect():
            entered.set()
            await asyncio.Future()

        second.connect.side_effect = connect
        dev.create_client.side_effect = [first, second]
        dev._watchdog_interval = 0
        dev._reconnect_delay = 0
        assert await dev.connect()
        dev._sensor_poll_task.cancel()
        await entered.wait()
        await dev.disconnect()
        assert not dev.is_connected and dev._client is None
        assert not dev._tasks
        first.disconnect.assert_awaited_once()
        second.disconnect.assert_awaited_once()
        assert dev.create_client.await_count == 2
        assert dev._watchdog_task is None

    rig.run(scenario())


def test_removal_and_client_disconnect_do_not_revive_stale_subscriptions(rig, monkeypatch):
    async def scenario():
        drv = BaseIntegrationDriver(projector.JVCProjector, [JVCMediaPlayer])
        rig.drivers.append(drv)
        monkeypatch.setattr(drv.api, "set_device_state", AsyncMock())
        config = JVCConfig("removed", "Removed", "192.0.2.3")
        drv.add_configured_device(config, connect=False)
        eid = create_entity_id(EntityTypes.MEDIA_PLAYER, config.identifier)
        dev = drv.api.available_entities.get(eid)._device
        client = rig.client()
        dev.create_client = AsyncMock(return_value=client)
        ready = asyncio.Event()
        dev.events.on(DeviceEvents.CONNECTED, lambda *_: ready.set())
        client_id = object()
        subscribe = next(iter(drv.api._events._events[Events.SUBSCRIBE_ENTITIES].values()))
        disconnected = next(iter(drv.api._events._events[Events.CLIENT_DISCONNECTED].values()))
        await drv.on_r2_enter_standby()
        await subscribe([eid], client_id)
        disconnected(client_id)
        await drv.on_r2_exit_standby()
        await ready.wait()
        await dev.events.wait_for_complete()
        assert drv.api.configured_entities.get(eid) is None
        assert await dev.connect()
        drv.remove_device(config.identifier)
        # Driver shutdown must await cleanup even after removal detached the device.
        await drv.shutdown()
        assert not dev.is_connected and dev._client is None
        assert drv.api.available_entities.get(eid) is None
        client.disconnect.assert_awaited_once()

    rig.run(scenario())


@pytest.mark.parametrize("phase", ["registration", "api", "run"])
def test_entrypoint_cancellation_runs_framework_shutdown(rig, entrypoint_driver, phase):
    async def scenario():
        entered = asyncio.Event()
        drv = entrypoint_driver

        async def block(*_):
            entered.set()
            await asyncio.Future()

        blocking = {"registration": drv.register_all_configured_devices, "api": drv.api.init, "run": drv.run}[phase]
        blocking.side_effect = block
        running = asyncio.create_task(entrypoint.main())
        try:
            await entered.wait()
            running.cancel()
            with pytest.raises(asyncio.CancelledError):
                await running
        finally:
            if not running.done():
                running.cancel()
            await asyncio.gather(running, return_exceptions=True)
        drv.shutdown.assert_awaited_once()
        if phase != "run":
            drv.run.assert_not_awaited()

    rig.run(scenario())


def test_owned_sensor_request_restores_timeout_when_cleanup_cancels_it(rig):
    async def scenario():
        from dataclasses import replace

        from const import SENSORS

        dev, client = rig.device()
        assert await dev.connect()
        dev._state_values["power"] = media_player.States.ON
        conn = SimpleNamespace(_timeout=5)
        client._device = SimpleNamespace(_conn=conn)
        sensor_config = replace(SENSORS["LightTime"], query_timeout=10)
        entered, stopped = asyncio.Event(), asyncio.Event()

        async def get(_):
            entered.set()
            assert conn._timeout == 10
            try:
                await asyncio.Future()
            finally:
                stopped.set()

        client.get.side_effect = get
        dev.sensors = {"light_time": sensor_config}
        dev.numbers = {}
        reading = dev._start_task(dev._update_all_sensors())
        await entered.wait()
        await dev.disconnect()
        assert stopped.is_set() and reading.cancelled()
        assert conn._timeout == 5
        client.disconnect.assert_awaited_once()

    rig.run(scenario())
