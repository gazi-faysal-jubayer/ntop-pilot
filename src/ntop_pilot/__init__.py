"""ntop-pilot: design and run nTop notebooks from an MCP client."""
import os
from pathlib import Path

_INSTALL = Path(os.environ.get("NTOP_DIR", r"C:\Program Files\nTopology\nTopology"))
NTOPCL = _INSTALL / "ntopcl.exe"
NTOP = _INSTALL / "ntop.exe"
SHIPPED = Path(os.environ.get("NTOP_DATA", r"C:\ProgramData\nTopology"))  # docs, examples, toolkits
DATA = Path(os.environ.get("NTOP_PILOT_HOME", Path(os.environ.get("LOCALAPPDATA", Path.home())) / "ntop-pilot"))
# extra folders of your own notebooks to harvest block signatures from, ";"-separated
SCAN = [SHIPPED] + [Path(p) for p in os.environ.get("NTOP_PILOT_SCAN", "").split(";") if p]


class PilotError(Exception):
    """An error the user can act on: where it is, why, and what to do."""

    def __init__(self, cause, fix, section=None, block=None, **extra):
        super().__init__(cause)
        self.info = {k: v for k, v in dict(section=section, block=block, cause=cause, fix=fix, **extra).items() if v}
        self.all = [self.info]  # apply collects every problem of a spec here

    @classmethod
    def many(cls, infos):
        e = cls(infos[0]["cause"], infos[0].get("fix"))
        e.info, e.all = infos[0], infos
        return e
