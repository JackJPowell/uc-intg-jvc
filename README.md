[![Discord](https://badgen.net/discord/online-members/zGVYf58)](https://discord.gg/zGVYf58)
![GitHub Release](https://img.shields.io/github/v/release/jackjpowell/uc-intg-jvc)
![GitHub Downloads (all assets, all releases)](https://img.shields.io/github/downloads/jackjpowell/uc-intg-jvc/total)
<a href="#"><img src="https://img.shields.io/maintenance/yes/2026.svg"></a>
[![Buy Me A Coffee](https://img.shields.io/badge/Buy_Me_A_Coffee&nbsp;☕-FFDD00?logo=buy-me-a-coffee&logoColor=white&labelColor=grey)](https://buymeacoffee.com/jackpowell)

# JVC Projector integration for Remote Two

Using [uc-integration-api](https://github.com/aitatoi/integration-python-library)

The driver lets you enter the IP address of your JVC Projector and control it via your Unfolded Circle Remote.

## Media Player
Supported attributes:
- State
- Input

Supported commands:
- Turn on & off
- Back
- Directional pad navigation and select
- Top menu
- All supported JVC commands

## Remote
- Preconfigured UI with all available JVC Projector commands
- Preconfigured button layout to navigate the projector's UI

## Sensors and controls

Light Time is a duration sensor reporting a numeric value in hours (`h`), so the
Remote can format it as a time span. Other text sensors retain their existing
format.

On models whose command specification supports readable and writable numeric
Laser Power (currently CS20241 and CS20242), Laser Power is a number entity with
a 0–100% slider in 1% steps. It supports setting a value and increment/decrement,
and reads back the applied value from the projector. Numeric controls work even
when optional sensors are disabled. Lamp Power modes and automatic Lens Aperture
modes remain selects.

After updating, replace any configured Laser Power sensor with the new Laser
Power number entity. Existing Light Time entity IDs are preserved. Number entities
require core / Simulator 0.82.0 or newer; see the
[official integration compatibility notes](https://github.com/unfoldedcircle/integration-home-assistant#supported-entities).

## Usage
The simpliest way to get started is by uploading this integration to your unfolded circle remote. You'll find the option on the integration tab in the web configurator. Simply upload the .tar.gz file attached to the release. This option is nice and doesn't require a separate docker instance to host the package. However, upgrading is a fully manual process. To help with this, a docker image is also provided that allows you to run it externally from the remote and easily upgrade when new versions are released. 

### Install on Remote

- Download tar.gz file from Releases section of this repository
- Upload the file to the remove via the integrations tab (Requires Remote firmware >= 2.0.0)

### Docker
```
docker run -d --name=uc-intg-jvc --network host -v $(pwd)/<local_directory>:/config --restart unless-stopped ghcr.io/jackjpowell/uc-intg-jvc:latest
```

### Docker Compose
```
services:
  uc-intg-jvc:
     image: ghcr.io/jackjpowell/uc-intg-jvc:latest
     container_name: uc-intg-jvc
     network_mode: host
     volumes:
       - ./<local_directory>:/config
     environment:
       - UC_INTEGRATION_HTTP_PORT=9090
     restart: unless-stopped
```


### Local development

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then run:

```shell
uv sync --locked
uv run --locked python intg-jvc/driver.py
```

Python 3.14 is selected by `.python-version`. Runtime dependencies live in
`pyproject.toml`; development tools are in `dev`, and packaging tools in `build`.
Use `uv add LIBRARY` or `uv add --dev TOOL`, and commit both `pyproject.toml` and
`uv.lock`. See [code guidelines](docs/code_guidelines.md) for tool commands.

For the simulator and reload-on-change development container:

```shell
docker compose -f dev/docker-compose.yml up --build
```

Rebuild after dependency changes. Dependencies are installed at image build time
in `/opt/venv`, which remains available when the source is mounted at `/app`.
When upgrading Python, change `.python-version` and both Docker base images together.

### Building and releasing

Keep `driver.json` and `pyproject.toml` versions aligned, and add the version's notes
to `CHANGELOG.md`. Run `./setup.sh` to enable the existing tag version check hook.
Push a `v<version>` tag, or run **Build & Release** manually with a version such as
`1.4.0` (without `v`). Both paths create a public release tagged `v<version>` with
changelog notes, an ARM64 installation archive, and `jvc_projector_driver.hash`.
The GHCR image keeps its existing destination and `latest` tag, plus `v<version>`
for both tag and manual releases. Docker amd64/arm64 builds run alongside the
binary build; the release waits for both.

The native binary job uses `ubuntu-22.04-arm` (glibc 2.35) and Python 3.14 for
Remote devices with glibc 2.38. See the [GitHub runner reference](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)
and [PyInstaller compatibility guidance](https://www.pyinstaller.org/en/stable/usage.html#making-gnu-linux-apps-forward-compatible).
To build locally on a compatible ARM64 host:

```shell
DRIVER_ID=$(jq -r .driver_id driver.json)
uv run --locked --no-dev --group build pyinstaller \
  --clean --strip --onedir --name "intg-${DRIVER_ID}" \
  --collect-all zeroconf intg-jvc/driver.py
```

CI packages the onedir output as
`uc-intg-jvc_projector_driver-<version>-aarch64.tar.gz`, with `driver.json` and
`bin/driver` at the archive root and libraries in `bin/_internal/`. The checksum
line retains the installer format `sha256  <digest>  <archive filename>`.
Local checks must not publish images, tags, or releases. Before accepting a release,
verify the native ARM64 CI build, glibc symbol requirements of the interpreter,
bootloader and bundled libraries (all must be at most 2.38), both Docker
architectures, and actual startup/control on a glibc 2.38 device. A local x86_64
build cannot establish target compatibility.
