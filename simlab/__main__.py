"""支持 `python -m simlab` 直接调用。"""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
