"""Logging helper shared by server, client and tools."""
import logging
import os
import sys

_FMT = "%(asctime)s.%(msecs)03d %(levelname)-7s %(name)s: %(message)s"
_DATEFMT = "%H:%M:%S"


def setup_logging(name, log_file=None, level="INFO", console=True):
    """Return a configured logger. Safe to call repeatedly (handlers are not duplicated)."""
    logger = logging.getLogger(name)
    logger.setLevel(getattr(logging, str(level).upper(), logging.INFO))
    logger.propagate = False
    if logger.handlers:
        return logger
    fmt = logging.Formatter(_FMT, _DATEFMT)
    if not console and not log_file:
        logger.addHandler(logging.NullHandler())  # silent unless the caller configures it
    if console:
        ch = logging.StreamHandler(sys.stderr)
        ch.setFormatter(fmt)
        logger.addHandler(ch)
    if log_file:
        os.makedirs(os.path.dirname(os.path.abspath(log_file)), exist_ok=True)
        fh = logging.FileHandler(log_file)
        fh.setFormatter(fmt)
        logger.addHandler(fh)
    return logger
