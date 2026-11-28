"""Stands in for claude/grok/opencode in tests.

Prints its prompt and HOME, creates a file in cwd, sleeps FAKE_SLEEP, exits FAKE_EXIT.
"""

import os
import sys
import time
from pathlib import Path

prompt = sys.argv[1] if len(sys.argv) > 1 else ""
print(f"PROMPT={prompt}")
print(f"HOME={os.environ.get('HOME')}")
print(f"CWD={os.getcwd()}", flush=True)
Path("made-by-agent.txt").write_text(prompt[-40:] + "\n")
time.sleep(float(os.environ.get("FAKE_SLEEP", "0")))
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
