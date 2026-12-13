"""Worker process entry point; queue polling is implemented in the worker step."""

import logging
from threading import Event


logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def main() -> None:
    logger.info("Worker service scaffold started; queue polling is not active yet.")
    Event().wait()


if __name__ == "__main__":
    main()
