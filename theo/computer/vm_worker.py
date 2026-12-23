"""Child process for ``Vm(isolate=True)``: read one spec from stdin, run it, print the result as one JSON line.
The parent kills this process outright if it overruns, which no in-process limit can promise."""
from __future__ import annotations

import json
import sys

from theo.computer.vm import execute

if __name__ == "__main__":
    print(json.dumps(execute(json.loads(sys.stdin.read()))))
