"""`python -m pincontract ...` 入口（等价于 `python -m pincontract.cli ...`）。

在 `src/pin-contract-agent` 目录下运行即可，免去记长模块名：
    python -m pincontract all --input data/samples/esp8266_fixed_netlist.json --sign judge
"""
from __future__ import annotations

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
