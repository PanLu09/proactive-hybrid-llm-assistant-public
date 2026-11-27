"""Load the a3-assistant plugin package for the cron scripts in this folder.

Hermes runs cron scripts from <HERMES_HOME>/scripts/ with its own Python (cron/scheduler_script.py),
so the plugin is imported from <HERMES_HOME>/plugins/a3-assistant, the copy Hermes itself loads.
"""
import importlib.util
import os
import sys


def load_plugin():
    if "a3_assistant" in sys.modules:  # already loaded (tests load it from the repository)
        return sys.modules["a3_assistant"]
    home = os.environ.get("HERMES_HOME") or os.path.expanduser("~/.hermes")
    plugin_dir = os.path.join(home, "plugins", "a3-assistant")
    spec = importlib.util.spec_from_file_location(
        "a3_assistant", os.path.join(plugin_dir, "__init__.py"), submodule_search_locations=[plugin_dir])
    module = importlib.util.module_from_spec(spec)
    sys.modules["a3_assistant"] = module
    spec.loader.exec_module(module)
    return module
