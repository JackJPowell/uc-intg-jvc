# Licenses

To generate the license overview file for remote-ui, [pip-licenses](https://pypi.org/project/pip-licenses/) is used
to extract the license information in JSON format. The output JSON is then transformed in a Markdown file with a
custom script.

Install the locked runtime and packaging tools (the `build` group includes pip-licenses):
```shell
uv sync --locked --no-dev --group build
```

Gather licenses from the runtime packages, excluding packaging tools:
```shell
uv run --locked --no-dev --group build pip-licenses \
  --ignore-packages pip-licenses prettytable wcwidth pyinstaller pyinstaller-hooks-contrib altgraph packaging setuptools \
  --with-description --with-urls \
  --with-license-file --no-license-path \
  --with-notice-file \
  --format=json > licenses.json
```

Transform:
```shell
cd tools
node transform-pip-licenses.js ../licenses.json licenses.md
```
