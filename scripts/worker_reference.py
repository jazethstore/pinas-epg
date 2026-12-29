"""Choose the actual expected published feed for Worker verification."""
from pathlib import Path
import subprocess
from time import sleep


def published_reference(refresh_outcome, *, read_local=None, git=None, pause=sleep):
    """Never compare the Worker with a local candidate that failed publication.

    A successful refresh must still match the exact local validated/pushed feed.
    If a refresh failed, it may have published successful sibling updates or
    stopped before committing. Fetch current main to distinguish these cases.
    A failed fetch is a verification failure, not permission to use local XML.
    """
    if read_local is None:
        read_local = lambda: Path("pinas_epg001.xml").read_bytes()
    if git is None:
        def git(args):
            return subprocess.check_output(["git", *args], timeout=90)
    if refresh_outcome == "success":
        return read_local(), "successful refresh XML"

    for attempt in range(3):
        try:
            git(["-c", "http.lowSpeedLimit=1000", "-c", "http.lowSpeedTime=60",
                 "fetch", "--no-tags", "origin", "refs/heads/main"])
            payload = git(["show", "FETCH_HEAD:pinas_epg001.xml"])
            if not payload:
                raise RuntimeError("Published main XML is empty")
            return payload, "published main XML after unsuccessful refresh"
        except (subprocess.SubprocessError, OSError, RuntimeError):
            if attempt == 2:
                raise
            pause(5 * (attempt + 1))
