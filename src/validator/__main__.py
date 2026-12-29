#!/usr/bin/env python

import signal
import sys

from ._core import Validator
from .logger import logger, stop_sending


def main() -> None:
    # Turn `docker stop` into a normal exit, so that the last logs are sent.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        Validator().run()
    except Exception:
        logger.exception("Validator crashed")
        sys.exit(1)
    finally:
        stop_sending()


if __name__ == "__main__":
    main()
