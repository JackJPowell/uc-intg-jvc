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

Images run the locked dependencies with `/opt/venv/bin/python`, even if a
deployment preserves an older `PATH`. After upgrading an existing deployment,
remove any persisted custom startup command to use the image default, or replace
it with `/opt/venv/bin/python -u intg-jvc/driver.py` (and any existing arguments).
Update development reload overrides to use that interpreter in nodemon's `--exec`
as well. When recreating containers, keep the existing host directory or named
volume mounted at `/config`; do not delete the configuration volume.


### Local development

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then run:

```shell
uv sync --locked
uv run --locked python intg-jvc/driver.py
```

Python 3.14 is selected by `.python-version`. Runtime dependencies live in
`pyproject.toml`; `dev` includes the `test`, `lint`, `typing`, and `build` groups.
Use `uv add LIBRARY` or `uv add --group GROUP TOOL`, and commit both `pyproject.toml` and
`uv.lock`. See [code guidelines](docs/code_guidelines.md) for tool commands and
[lifecycle notes](docs/lifecycle.md) for connection, recovery, and cleanup behavior.

For the simulator and reload-on-change development container:

```shell
docker compose -f dev/docker-compose.yml up --build
```

Rebuild after dependency changes. Dependencies are installed at image build time
in `/opt/venv`, which remains available when the source is mounted at `/app`.
When upgrading Python, change `.python-version` and both Docker base images together.

### Building and releasing

Builds use the same [uc-intg-build reusable workflow](https://github.com/JackJPowell/uc-intg-build)
as uc-intg-demo, pinned to `v1.0.1`. It reads Python 3.14 from
`.python-version` and installs locked dependencies from `uv.lock`. Tests, Ruff
lint/format checks, and ty must pass before packaging. `pyproject.toml` scopes
Ruff to `intg-jvc` and `tests` and ty to `intg-jvc`.

Keep `driver.json` and `pyproject.toml` versions aligned, and add the version's notes
to `CHANGELOG.md`. Run `./setup.sh` to enable the existing tag version check hook.
Pushing a matching `v<version>` tag builds and publishes the release and Docker image.
For a manual **Build & Release** run, select the intended commit/ref and supply its
existing tag (including `v`) as `release-tag` to publish. Leave `release-tag` blank
to build and validate without publishing, or select `dry-run` to suppress all
publication even when a tag is supplied. Manual runs no longer create tags from a
version input.

The shared workflow builds a native ARM64 installation archive on `ubuntu-24.04-arm`
and rejects bundles requiring GLIBC symbols newer than 2.38. The repository name
provides the default integration name, `jvc`, producing
`uc-intg-jvc-<version>-aarch64.tar.gz`; its checksum asset remains
`jvc_projector_driver.hash`. The shared checksum format is `<digest>  <archive filename>`.
Matching changelog notes are used when available, otherwise GitHub generates notes.
Docker builds retain `ghcr.io/jackjpowell/uc-intg-jvc` for amd64/arm64. Stable
releases receive their version tag and `latest`; prereleases receive only their
version tag. The release waits for successful packaging and Docker publication.

To build locally on a compatible ARM64 host:

```shell
DRIVER_ID=$(jq -r .driver_id driver.json)
uv run --locked --no-dev --group build pyinstaller \
  --clean --strip --onedir --name "intg-${DRIVER_ID}" \
  --collect-all zeroconf intg-jvc/driver.py
```

CI packages the onedir output as
`uc-intg-jvc-<version>-aarch64.tar.gz`, with `driver.json` and
`bin/driver` at the archive root and libraries in `bin/_internal/`.
Local checks must not publish images, tags, or releases. Before accepting a release,
verify the native ARM64 CI build, glibc symbol requirements of the interpreter,
bootloader and bundled libraries (all must be at most 2.38), both Docker
architectures, and actual startup/control on a glibc 2.38 device. A local x86_64
build cannot establish target compatibility.
