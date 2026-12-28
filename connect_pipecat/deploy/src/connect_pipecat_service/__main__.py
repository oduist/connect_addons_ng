import logging
import sys

import uvicorn
from loguru import logger

from .app import build_app
from .config import settings


def configure_logging(log_level):
    level = getattr(logging, log_level.upper(), logging.INFO)
    # Pipecat logs through loguru, which starts at DEBUG and would write
    # prompts and whole conversations to the container log.
    logger.remove()
    logger.add(sys.stderr, level=level)
    logging.basicConfig(
        level=level,
        format='%(asctime)s %(levelname)s %(name)s: %(message)s',
    )


def main():
    configure_logging(settings.log_level)
    uvicorn.run(
        build_app(settings), host=settings.host, port=settings.port,
        log_level=settings.log_level.lower(),
    )


if __name__ == '__main__':
    main()
