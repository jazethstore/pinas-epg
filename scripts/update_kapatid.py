#!/usr/bin/env python3
"""Compatibility entry point for the single coordinated EPG refresh.

Kapatid TV5 International is now refreshed by update_epg.py in the same
load/refresh/validate/save transaction as every other channel. Running this
legacy command delegates to that composition root instead of creating a
second XML writer.
"""
try:
    from update_epg import main
except ImportError:
    from scripts.update_epg import main


if __name__ == "__main__":
    main()
