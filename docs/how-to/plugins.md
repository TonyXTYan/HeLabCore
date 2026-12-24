# Use plugins

A plugin is an installed Python package that adds a command to HeLab. It runs in a process of its own, never in
HeLab's window. For an analysis you don't need one: [write a script](write-a-script.md).

HeLab comes with one, off until you turn it on: `agent`, which [lets an AI agent analyse runs](agents.md).

!!! warning "A plugin is ordinary Python"
    It runs with your account's permissions, and installing any package can already run code. Install and turn on only
    what you trust. HeLab never installs or turns on a plugin by itself.

## Install one and turn it on

1. Quit HeLab, and install the package into HeLab's environment with uv, from HeLab's folder:

    ```bash
    source venv/bin/activate        # Windows: venv\Scripts\activate
    uv pip install THE-PACKAGE
    ```

2. Start HeLab, open Settings › **Plugins**, tick the plugin and press **Save**.
3. Run its command in a terminal: `helab NAME …`. `helab plugins` lists the names.

The choice is for that package: if another package later uses the same name, it is off. If two installed packages use
one name, neither runs until you remove one.

If a plugin fails, its command says why, and Settings › **Plugins** shows the last failure. The rest is in HeLab's log
(Help › Show log folder).

The downloaded app can't install packages, so it has only the plugin built into it, the agent server.

## Write one

!!! note "This interface is new"
    It does one thing so far: a command. It may change until HeLab 1.0; `PLUGIN_API` says which version a plugin was
    made for, and HeLab refuses one made for another.

Point an entry point in the group `helab.plugins` at a `Plugin`. The entry point's name is the command:

```toml
# pyproject.toml
[project.entry-points."helab.plugins"]
count = "my_package:PLUGIN"
```

```python
# my_package.py
from helab.plugins.api import Plugin


def main(arguments, host):
    from helab.headless.session import RunRequest
    with host.headless() as headless:
        outcome = headless.run(RunRequest(arguments[0], "helab.counts_per_shot"))
    print(outcome.column("counts", "counts").sum())
    return 0


PLUGIN = Plugin("count", "Count events", main)
```

`helab count FOLDER` then prints the events in a run. `host` gives a plugin what it may use of HeLab:

- `host.version`: HeLab's version;
- `host.data_folder()`: a folder of the plugin's own, for its files;
- `host.headless()`: analyses without the window, on data that is only read.
- `host.enabled()`: whether the plugin is still turned on. A command that runs on asks now and then, and ends when not.
