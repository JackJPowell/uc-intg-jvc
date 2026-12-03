"""Numeric controls for supported JVC projector commands."""

import math
from typing import Any

from ucapi import EntityTypes, StatusCodes, media_player
from ucapi.number import Attributes, Commands, DisplayMode, Features, Options, States
from ucapi_framework import create_entity_id
from ucapi_framework.entities import NumberEntity

from const import JVCConfig, NumberConfig
from projector import JVCProjector


class JVCNumber(NumberEntity):
    """A numeric projector setting with model-specific bounds and readback."""

    def __init__(self, config_device: JVCConfig, device: JVCProjector, number_config: NumberConfig):
        """Create a numeric control for a supported projector setting."""
        self._device = device
        self._number_config = number_config
        self._entity_id = create_entity_id(EntityTypes.NUMBER, config_device.identifier, number_config.identifier)
        super().__init__(
            identifier=self._entity_id,
            name=number_config.name,
            features=[Features.VALUE],
            attributes={Attributes.STATE: States.UNAVAILABLE, Attributes.VALUE: None},
            options={
                Options.MIN: number_config.minimum,
                Options.MAX: number_config.maximum,
                Options.STEP: number_config.step,
                Options.DECIMALS: 0,
                Options.UNIT: number_config.unit,
                Options.DISPLAY_MODE: DisplayMode.SLIDER,
                Options.READABLE: True,
            },
            cmd_handler=self.number_cmd_handler,
        )
        self.subscribe_to_device(device)

    async def number_cmd_handler(
        self,
        _entity: NumberEntity,
        cmd_id: str,
        params: dict[str, Any] | None,
        _websocket: Any = None,
    ) -> StatusCodes:
        """Set a value or adjust it relative to a fresh projector reading."""
        if cmd_id not in (Commands.SET_VALUE, Commands.INCREMENT, Commands.DECREMENT):
            return StatusCodes.NOT_IMPLEMENTED
        config = self._number_config
        params = params or {}
        relative = cmd_id != Commands.SET_VALUE
        value = params.get("step", config.step) if relative else params.get("value")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            return StatusCodes.BAD_REQUEST
        if relative:
            if value <= 0:
                return StatusCodes.BAD_REQUEST
            if cmd_id == Commands.DECREMENT:
                value = -value
        elif not config.minimum <= value <= config.maximum:
            return StatusCodes.BAD_REQUEST
        if self._device.state != media_player.States.ON or not self._device.check_client_connected():
            return StatusCodes.SERVICE_UNAVAILABLE
        success = await self._device.set_number_value(config.identifier, value, relative=relative)
        return StatusCodes.OK if success else StatusCodes.SERVER_ERROR

    async def sync_state(self) -> None:
        """Publish current numeric state, including an explicit null when unavailable."""
        attrs = self._device.get_number_attributes(self._number_config.identifier)
        self.update(attrs or {Attributes.STATE: States.UNAVAILABLE, Attributes.VALUE: None})
