#!/usr/bin/env python3
"""Legacy entry point for the coordinated updater; it does not create gap markers."""
try:
    from update_epg import main
except ImportError:
    from scripts.update_epg import main


if __name__ == "__main__":
    main()
