"""
This module implements a Remote Two integration driver for JVC Projector devices.

:copyright: (c) 2025 by Jack Powell.
:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

import asyncio

from ucapi_framework import BaseConfigManager, BaseIntegrationDriver, get_config_path

from const import JVCConfig
from discover import JVCProjectorDiscovery
from media_player import JVCMediaPlayer
from number_entity import JVCNumber
from projector import JVCProjector
from remote import JVCRemote
from select_entity import JVCSelect
from sensor import JVCSensor
from setup import JVCSetupFlow


async def main() -> None:
    """Start the Remote Two integration driver."""
    BaseIntegrationDriver.configure_logging()

    driver = BaseIntegrationDriver(
        device_class=JVCProjector,
        entity_classes=[
            JVCMediaPlayer,
            JVCRemote,
            lambda cfg, dev: [JVCSensor(cfg, dev, sensor_config) for sensor_config in dev.sensors.values()],
            lambda cfg, dev: [JVCNumber(cfg, dev, number_config) for number_config in dev.numbers.values()],
            lambda cfg, dev: [JVCSelect(cfg, dev, select_config) for select_config in dev.selects.values()],
        ],
    )
    driver.config_manager = BaseConfigManager(
        get_config_path(driver.api.config_dir_path),
        driver.on_device_added,
        driver.on_device_removed,
        config_class=JVCConfig,
    )

    try:
        await driver.register_all_configured_devices()
        discovery = JVCProjectorDiscovery(timeout=1, search_pattern="JVC")
        setup_handler = JVCSetupFlow.create_handler(driver, discovery=discovery)
        await driver.api.init("driver.json", setup_handler)
        await driver.run()
    finally:
        await driver.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
