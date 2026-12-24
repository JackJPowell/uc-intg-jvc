# JVC integration for Remote Two Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## v1.4.4

### Improvements

- Adopted Advanced Setup Flow

## v1.4.3

### Fixed

- Updated pyjvcprojector library which includes some power transition fixes
- Various fixes

## 1.4.2

### Fixed

- Use `/opt/venv/bin/python` for Docker startup and development reloads, forward entrypoint arguments, and verify runtime imports during image builds. Existing deployments should clear or update custom startup commands while preserving their `/config` volume.

### Changed

- Migrate Build & Release to `uc-intg-build@v1`, using its default `uc-intg-jvc-<version>-aarch64.tar.gz` archive name and retaining the existing Docker image name; manual publishing now requires an existing release tag.
- Align development dependency groups and Ruff, mypy, and pytest defaults with uc-intg-demo.

## v1.4.1

### Fixed

- Fixed a circular import between the projector and Laser Power number entity that prevented the driver from starting.

## v1.4.0

### Added

- Added a Laser Power number entity on supported CS20241 and CS20242 models, with a 0–100% slider in 1% steps, increment/decrement commands, and readback of the applied value.
- Added regression tests for numeric entities, model capability discovery, polling, and command handling without a physical projector.

### Changed

- Light Time now reports a numeric duration in hours so the Remote can format it as a time span; existing entity IDs are preserved.
- Replaced the Laser Power sensor with the number entity. Replace any configured Laser Power sensor after upgrading; number entities require core / Simulator 0.82.0 or newer.
- Numeric controls are discovered and polled even when optional sensors are disabled.

### Fixed

- Fixed a circular import between the projector and Laser Power number entity that prevented the driver from starting.
- Clear stale readings when sensor queries fail and mark Laser Power unavailable when the projector is off or its reading is invalid.

## v1.3.6 - 2026-07-11

### Fixed

- Added recurring sensor polling so signal information stays current when the projector's input signal changes.
- Added a delayed sensor refresh after input selection to allow the projector's signal information to settle.

---

## v1.3.5 - 2026-07-05

### Fixed

- Fixed configured sensor filtering so delayed sensor refreshes no longer fail with a `'set' object is not subscriptable` error.
- Switched HDMI source selection to JVC remote input commands to avoid read timeouts from the `Input (IP)` setter path.
- Hardened sensor refresh tasks so unexpected sensor update errors are logged instead of surfacing as unhandled task exceptions.

---

## v1.3.4 - 2026-07-02

### Added

- Added a `Hide` simple command that sends the JVC remote `HIDE` command from both media player and remote entities.

### Fixed

- Skipped sensor refreshes when no sensor entities are configured on the Remote.
- Limited sensor refreshes to only the configured sensor entities instead of querying every supported sensor.
- Increased the timeout for low latency sensor checks to avoid read timeout warnings on slower projector responses.

---

## v1.3.1 - 2026-03-11

### Fixed

- Corrected a bug where select entity would trigger connection timeouts

### Changed

- Updated JVC projector library to extend support for additional projector models

---

## v1.3.0 - 2026-03-09

#### Select Entities

Select entities allow you to view and change projector settings directly from the remote UI. Available selects are dynamically enabled based on your projector's capabilities.

### Added

- **Picture Mode** — Select from all supported picture modes (Film, Cinema, Natural, HDR10, THX, User 1-6, HLG, HDR10+, Frame Adapt HDR, PANA PQ, etc.)
- **Lens Aperture** — Control the intelligent lens aperture (Off, Auto 1, Auto 2)
- **Color Profile** — Select the active color profile
- **Anamorphic** — Set the anamorphic mode (Off, A, B, C, D)
- **Low Latency Mode** — Toggle low latency mode on or off
- **Mask** — Set the screen mask (Off, Custom 1, Custom 2, Custom 3)
- **Lamp Power** — Set lamp/laser power level (Low, Mid, High)
- **Installation Mode** — Select the lens memory / installation mode (Memory 1–10)
- **Content Type** — Set the content type (Auto, SDR, HDR10, HDR10+, HLG)

---

## v0.1.0 - 2024-03-31

### Added

- First version.
