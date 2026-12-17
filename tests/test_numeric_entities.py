"""Regression tests for duration readings and capability-driven laser controls."""

import asyncio
import math
import subprocess
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from jvcprojector import command
from jvcprojector.error import JvcProjectorError
from ucapi import EntityTypes, StatusCodes, media_player
from ucapi.number import Commands, Options, States
from ucapi.sensor import DeviceClasses
from ucapi_framework import create_entity_id

from const import SELECTS, SENSORS, JVCConfig
from number_entity import JVCNumber
from projector import JVCProjector
from sensor import JVCSensor


class DriverImportTests(unittest.TestCase):
    """Check startup imports in a fresh interpreter without cached modules."""

    def test_driver_import(self):
        result = subprocess.run(
            [sys.executable, "-c", "import driver"],
            cwd=Path(__file__).resolve().parents[1] / "intg-jvc",
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class NumericEntityTests(unittest.IsolatedAsyncioTestCase):
    """Exercise model selection, real entity definitions and mocked projector IO."""

    def device(self, spec="CS20241", capabilities=None, use_sensors=True):
        """Create a device without opening a network connection."""
        config = JVCConfig(
            "projector",
            "Projector",
            "127.0.0.1",
            spec=spec,
            capabilities=capabilities if capabilities is not None else ["LaserPower", "LightTime"],
            use_sensors=use_sensors,
        )
        device = JVCProjector(config, asyncio.get_running_loop())
        device._client = SimpleNamespace(get=AsyncMock(return_value="0.5"), set=AsyncMock(), disconnect=AsyncMock())
        # Entity unit tests use a monitored client; lifecycle tests exercise real startup.
        device._sensor_poll_task = device._start_task(asyncio.Event().wait())
        self.addAsyncCleanup(device.disconnect_client)
        device._state_values["power"] = media_player.States.ON
        device.push_update = Mock()
        return device

    def number(self, device):
        """Create the actual framework number entity."""
        return JVCNumber(device.device_config, device, device.numbers["laser_power"])

    async def test_duration_is_numeric_hours_and_other_sensors_stay_text(self):
        device = self.device(capabilities=["LightTime", "PictureMode"])
        device._client.get.side_effect = ["1234", "cinema"]
        await device._update_all_sensors()
        attrs = device.get_sensor_attributes("light_time")
        self.assertIs(type(attrs.VALUE), int)
        self.assertEqual(attrs.VALUE, 1234)
        self.assertEqual(attrs.UNIT, "h")
        self.assertEqual(device._state_values["picture_mode"], "cinema")
        entity = JVCSensor(device.device_config, device, device.sensors["light_time"])
        self.assertEqual(entity.device_class, DeviceClasses.DURATION)
        self.assertIs(type(entity.attributes["value"]), int)

    async def test_duration_timeout_paths_preserve_numeric_type(self):
        device = self.device()
        config = SENSORS["LightTime"]

        config = replace(config, query_timeout=10)
        device._client.get.return_value = "42"
        self.assertEqual(await device._get_sensor_value(config), 42)
        conn = SimpleNamespace(_timeout=5)
        device._client._device = SimpleNamespace(_conn=conn)
        self.assertEqual(await device._get_sensor_value(config), 42)
        self.assertEqual(conn._timeout, 5)
        device._client.get.side_effect = JvcProjectorError("query failed")
        with self.assertRaises(JvcProjectorError):
            await device._get_sensor_value(config)
        self.assertEqual(conn._timeout, 5)

    async def test_models_and_cached_spec_suffix(self):
        for spec in ["CS20241", "CS20242", "CS20241-B8A1"]:
            with self.subTest(spec=spec):
                device = self.device(spec)
                entity = self.number(device)
                self.assertEqual(entity.options[Options.MIN], 0)
                self.assertEqual(entity.options[Options.MAX], 100)
                self.assertEqual(entity.options[Options.STEP], 1)
                self.assertEqual(entity.options[Options.UNIT], "%")
                self.assertIsNone(entity.attributes["value"])
                self.assertNotIn("laser_power", device.sensors)
        for spec in ["CS20221", "CS20171", "unknown", None]:
            with self.subTest(spec=spec):
                self.assertFalse(self.device(spec).numbers)
        self.assertFalse(self.device(capabilities=["LightTime"]).numbers)
        self.assertTrue(self.device("CS20242").numbers)
        self.assertFalse(self.device("CS20221").numbers)

    async def test_discrete_modes_remain_selects(self):
        device = self.device("CS20171", ["LightPower", "IntelligentLensAperture"])
        self.assertIn("lamp_power", device.selects)
        self.assertIn("lens_aperture", device.selects)
        self.assertNotIn("LaserPower", SELECTS)
        self.assertEqual(device.selects["lens_aperture"].options, ["off", "auto-1", "auto-2"])

    async def test_number_polls_when_sensors_disabled_and_only_number_configured(self):
        device = self.device(use_sensors=False)
        device._driver = Mock()
        entity = SimpleNamespace(id=create_entity_id(EntityTypes.NUMBER, device.identifier, "laser_power"))
        device.driver.filter_entities_by_type.side_effect = lambda kind, **_: (
            [entity] if kind == EntityTypes.NUMBER else []
        )
        self.assertFalse(device.sensors)
        self.assertEqual(list(device._get_configured_sensors()), ["laser_power"])
        await device._update_all_sensors()
        self.assertEqual(device.get_number_attributes("laser_power")["value"], 50)
        device._client.get.assert_awaited_once_with(command.LaserPower)
        device.driver.filter_entities_by_type.side_effect = lambda *_, **__: []
        device._client.get.reset_mock()
        await device._update_all_sensors()
        device._client.get.assert_not_awaited()

    async def test_set_value_scales_and_publishes_actual_readback(self):
        device = self.device()
        entity = self.number(device)
        device._client.get.return_value = "0.74"
        result = await entity.number_cmd_handler(entity, Commands.SET_VALUE, {"value": 75})
        self.assertEqual(result, StatusCodes.OK)
        device._client.set.assert_awaited_once_with(command.LaserPower, 0.75)
        self.assertEqual(device.get_number_attributes("laser_power")["value"], 74)
        device.push_update.assert_called_once()
        entity.update = Mock()
        await entity.sync_state()
        self.assertEqual(entity.update.call_args.args[0]["value"], 74)

    async def test_zero_and_boundaries(self):
        for value in [0, 100]:
            device = self.device()
            device._client.get.return_value = str(value / 100)
            entity = self.number(device)
            self.assertEqual(
                await entity.number_cmd_handler(entity, Commands.SET_VALUE, {"value": value}), StatusCodes.OK
            )
            device._client.set.assert_awaited_once_with(command.LaserPower, value / 100)

    async def test_increment_decrement_fresh_readback_and_clamping(self):
        for cmd, params, current, expected in [
            (Commands.INCREMENT, None, "0.50", 0.51),
            (Commands.DECREMENT, {"step": 5}, "0.50", 0.45),
            (Commands.INCREMENT, {"step": 5}, "0.99", 1.0),
            (Commands.DECREMENT, None, "0.0", 0.0),
        ]:
            with self.subTest(cmd=cmd, current=current):
                device = self.device()
                device._client.get.side_effect = [current, str(expected)]
                entity = self.number(device)
                self.assertEqual(await entity.number_cmd_handler(entity, cmd, params), StatusCodes.OK)
                device._client.set.assert_awaited_once_with(command.LaserPower, expected)

    async def test_invalid_commands_do_not_write(self):
        device = self.device()
        entity = self.number(device)
        for value in [None, "50", True, math.nan, math.inf, -1, 101]:
            with self.subTest(value=value):
                self.assertEqual(
                    await entity.number_cmd_handler(entity, Commands.SET_VALUE, {"value": value}),
                    StatusCodes.BAD_REQUEST,
                )
        for step in [0, -1, "1", True, math.nan]:
            self.assertEqual(
                await entity.number_cmd_handler(entity, Commands.INCREMENT, {"step": step}), StatusCodes.BAD_REQUEST
            )
        self.assertEqual(await entity.number_cmd_handler(entity, "unknown", None), StatusCodes.NOT_IMPLEMENTED)
        device._client.set.assert_not_awaited()

    async def test_power_off_and_query_errors_clear_number_value(self):
        device = self.device()
        entity = self.number(device)
        device._state_values["laser_power"] = 0.5
        device._state_values["power"] = media_player.States.STANDBY
        self.assertEqual(device.get_number_attributes("laser_power"), {"state": States.UNAVAILABLE, "value": None})
        self.assertEqual(
            await entity.number_cmd_handler(entity, Commands.SET_VALUE, {"value": 50}), StatusCodes.SERVICE_UNAVAILABLE
        )
        device._client.set.assert_not_awaited()
        device._state_values["power"] = media_player.States.ON
        device._client.get.side_effect = JvcProjectorError("read failed")
        self.assertEqual(
            await entity.number_cmd_handler(entity, Commands.SET_VALUE, {"value": 50}), StatusCodes.SERVER_ERROR
        )
        self.assertIsNone(device.get_number_attributes("laser_power")["value"])

    async def test_concurrent_increments_accumulate(self):
        device = self.device()
        current = 0.5

        async def read(_command):
            return str(current)

        async def write(_command, value):
            nonlocal current
            await asyncio.sleep(0)
            current = value

        device._client.get.side_effect = read
        device._client.set.side_effect = write
        entity = self.number(device)
        results = await asyncio.gather(
            entity.number_cmd_handler(entity, Commands.INCREMENT, None),
            entity.number_cmd_handler(entity, Commands.INCREMENT, None),
        )
        self.assertEqual(results, [StatusCodes.OK, StatusCodes.OK])
        self.assertEqual(current, 0.52)
        self.assertEqual(device.get_number_attributes("laser_power")["value"], 52)

    async def test_malformed_readings_never_publish_text_or_nonfinite_numbers(self):
        device = self.device()
        device._client.get.side_effect = ["invalid hours", "nan"]
        await device._update_all_sensors()
        self.assertEqual(device.get_sensor_attributes("light_time").STATE, "UNAVAILABLE")
        self.assertIs(type(device.get_sensor_attributes("light_time").VALUE), int)
        self.assertEqual(device.get_number_attributes("laser_power"), {"state": "UNAVAILABLE", "value": None})
        for value in ["nan", "inf", "1.5", "bad"]:
            device._client.get.return_value = value
            device._client.get.side_effect = None
            self.assertFalse(await device.set_number_value("laser_power", 50))
            self.assertIsNone(device.get_number_attributes("laser_power")["value"])

    async def test_number_discovery_does_not_mutate_library_command_cache(self):
        from jvcprojector.command.base import Command
        from jvcprojector.command.command import CS20241

        command.LaserPower(CS20241)
        parameter = command.LaserPower._parameter
        self.device("CS20242")
        self.device("CS20171")
        self.assertIs(command.LaserPower._parameter, parameter)
        Command.unload()

    async def test_number_discovery_skips_commands_without_per_model_parameters(self):
        from jvcprojector.command.base import Parameter

        with patch.object(command.LaserPower, "parameter", Parameter()):
            self.assertFalse(self.device().numbers)

    async def test_live_discovery_registers_number_with_sensors_disabled(self):
        device = self.device(spec=None, capabilities=[], use_sensors=False)
        device._driver = Mock()
        device._client.connect = AsyncMock()
        device._client.spec = "CS20242"
        device._client.model = "test-model"
        device._client.capabilities = Mock(return_value={"LaserPower": {}})
        device._client.get.side_effect = ["on", "hdmi1"]
        with patch.object(device, "_poll_sensors", new_callable=AsyncMock):
            await device.connect_client()
            self.assertTrue(device.numbers)
            registered = [entity for call in device.driver.add_entities.call_args_list for entity in call.args[0]]
            self.assertTrue(any(isinstance(entity, JVCNumber) for entity in registered))
            await device.disconnect_client()


if __name__ == "__main__":
    unittest.main()
