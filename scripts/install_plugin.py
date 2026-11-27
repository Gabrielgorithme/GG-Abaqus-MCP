# -*- coding: utf-8 -*-
"""
Copy the Abaqus plug-in to %USERPROFILE%\\abaqus_plugins\\claude_bridge.
Abaqus/CAE loads it at its next start.

    python scripts/install_plugin.py

(Same as copying abaqus_plugin/claude_bridge into that folder by hand.)
"""

import os
import shutil

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "abaqus_plugin", "claude_bridge")
DST = os.path.join(os.path.expanduser("~"), "abaqus_plugins", "claude_bridge")

if __name__ == "__main__":
    os.makedirs(DST, exist_ok=True)
    for name in os.listdir(SRC):
        if name.endswith(".py"):
            shutil.copy2(os.path.join(SRC, name), os.path.join(DST, name))
    print("Plug-in installed in", DST)
    print("Restart Abaqus/CAE: the message area should show "
          "'Claude bridge listening on 127.0.0.1:48230'.")
