"""Load the a3-assistant Hermes plugin as a package, the way Hermes' plugin loader does.

Kept out of conftest.py because router/tests has its own conftest module.
"""
import importlib.util
import os
import sys

HW3 = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN_DIR = os.path.join(HW3, "hermes", "plugins", "a3-assistant")


def load_plugin():
    if "a3_assistant" in sys.modules:
        return sys.modules["a3_assistant"]
    spec = importlib.util.spec_from_file_location(
        "a3_assistant", os.path.join(PLUGIN_DIR, "__init__.py"), submodule_search_locations=[PLUGIN_DIR])
    module = importlib.util.module_from_spec(spec)
    sys.modules["a3_assistant"] = module
    spec.loader.exec_module(module)
    return module
