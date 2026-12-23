"""Which compression packing uses, picked from measurements on the user's own files and drive.

``io_ops.zip_benchmark`` measures each ``CANDIDATES`` choice on a sample of a run (``Measured``); ``pick`` gives the three
presets: the smallest zip, the quickest to pack and the quickest to read. A difference smaller than a measurement's
own scatter decides nothing: among those within ``CLOSE`` of the quickest the smallest is taken, and among those within
``CLOSE_SIZE`` of the smallest the quickest to pack. Store is measured for comparison but is no preset, since it
compresses nothing. No Qt, no files.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import json
from typing import Any, Iterable

from helab.archive.methods import Compression

CANDIDATES = ("store", "deflate:1", "deflate:6", "deflate:9", "zstd:1", "zstd:3", "zstd:9", "zstd:19", "bzip2:9",
              "lzma:1", "lzma:6")
PRESETS = {"smallest": "Smallest zip", "fastest_pack": "Fastest to pack", "fastest_read": "Fastest to read"}
CLOSE, CLOSE_SIZE = 0.05, 0.005
VERSION = 1


@dataclass(frozen=True)
class Measured:
    """One choice on the sample: ``bytes`` of files packed into ``packed`` in ``pack_seconds`` (written to the drive
    included), and ``read_bytes`` of them read back in ``read_seconds``. ``from_disk``: not from the OS's memory."""
    compression: str
    files: int
    bytes: int
    packed: int
    pack_seconds: float
    read_bytes: int
    read_seconds: float
    from_disk: bool = True

    @property
    def ratio(self) -> float:
        """How many times smaller the zip is."""
        return self.bytes / self.packed if self.packed else 0.0

    @property
    def pack_speed(self) -> float:
        """Bytes of files a second."""
        return self.bytes / self.pack_seconds if self.pack_seconds > 0 else 0.0

    @property
    def read_speed(self) -> float:
        return self.read_bytes / self.read_seconds if self.read_seconds > 0 else 0.0

    @property
    def choice(self) -> Compression:
        return Compression.parse(self.compression)


def pick(measured: Iterable[Measured], everywhere: bool) -> dict[str, str]:
    """The presets' compressions (none without a measurement that qualifies). ``everywhere``: only methods Windows
    Explorer and macOS open by themselves."""
    those = [item for item in measured if item.compression != "store" and item.packed
             and (item.choice.kind.everywhere or not everywhere)]
    if not those:
        return {}

    def smallest(items: list[Measured]) -> Measured:
        best = max(item.ratio for item in items)
        return max((item for item in items if item.ratio >= best * (1 - CLOSE_SIZE)), key=lambda item: item.pack_speed)
    pack = max(item.pack_speed for item in those)
    read = max(item.read_speed for item in those)
    found = {"smallest": smallest(those),
             "fastest_pack": smallest([item for item in those if item.pack_speed >= pack * (1 - CLOSE)]),
             "fastest_read": smallest([item for item in those if item.read_speed >= read * (1 - CLOSE)])}
    return {name: item.compression for name, item in found.items()}


@dataclass(frozen=True)
class Presets:
    """The presets as saved in the settings, with what they were measured on."""
    choices: dict[str, str]
    measured: tuple[Measured, ...]
    everywhere: bool
    measured_at: float
    folder: str  # The run's name and the drive's folder, to say what the numbers stand for.
    drive: str

    def to_json(self) -> str:
        return json.dumps({"version": VERSION, **asdict(self)})

    @classmethod
    def from_json(cls, text: str) -> Presets | None:
        """None for nothing saved, or not readable (measure again)."""
        try:
            value: Any = json.loads(text)
            if value.pop("version") != VERSION:
                return None
            choices = {name: str(Compression.parse(value["choices"][name])) for name in PRESETS if name in value["choices"]}
            return cls(choices, tuple(Measured(**item) for item in value["measured"]), bool(value["everywhere"]),
                       float(value["measured_at"]), str(value["folder"]), str(value["drive"]))
        except (AttributeError, KeyError, TypeError, ValueError):
            return None

    def of(self, name: str) -> Measured | None:
        return next((item for item in self.measured if item.compression == self.choices.get(name)), None)


__all__ = ["CANDIDATES", "Measured", "PRESETS", "Presets", "pick"]
