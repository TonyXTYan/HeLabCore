"""Plugins: installed packages that add a command to HeLab, off until a person turns them on.

A plugin is a Python distribution installed in HeLab's environment with an entry point in the group
``helab.plugins``. The entry point's name is the plugin's ID and its command: ``helab <id> …``. It points at a
``Plugin`` (``helab.plugins.api``). ``registry`` finds plugins, says which are on and runs one.

No plugin code runs in HeLab's window: finding plugins reads the packages' metadata and imports nothing, and a
plugin is imported only in the process of its own command. A plugin is ordinary Python with the person's
permissions, so install only what you trust.
"""
