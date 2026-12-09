"""CLI profile commands share the hub inventory and validate the launch port."""

import argparse

from agents.core.local_profiles import ProfileError, create, list_profiles, status

__all__ = ["ProfileError", "create", "list_profiles", "status", "valid_port"]


def valid_port(value: str) -> int:
    if not value.isascii() or not value.isdecimal() or len(value) > 5 or not 1 <= int(value) <= 65535:
        raise argparse.ArgumentTypeError("port must be a number from 1 to 65535")
    return int(value)
