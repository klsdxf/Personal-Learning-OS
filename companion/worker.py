"""Run the event consumer and due-reminder worker independently of the API."""

import logging
import time

from .events import poll
from .scheduler import tick


def cycle():
    for job in (poll, tick):
        try:
            job()
        except Exception:
            logging.getLogger(__name__).exception(
                "Companion worker failed in %s", job.__name__
            )


if __name__ == "__main__":
    while True:
        cycle()
        time.sleep(10)
