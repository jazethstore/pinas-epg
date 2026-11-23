#!/usr/bin/env python3
"""Compatibility entry point; gap markers are now part of update_epg's transaction."""
try:
    from update_epg import main
except ImportError:
    from scripts.update_epg import main


if __name__ == "__main__":
    main()
