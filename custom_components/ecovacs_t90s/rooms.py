"""Room names and outlines, and which room a position is in.

The robot sends the outlines in ``MapInfo_V2`` as compressed JSON: a list of
layers, each starting with its type. In the room layer every other item is one
room, ``"<room id>;x,y;x,y;..."``, in the same map millimetres as the robot
position.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final

from deebot_client.models import Room
from deebot_client.rs.util import decompress_base64_data
import orjson

_LAYER_ROOMS: Final = "2"
_MIN_CORNERS: Final = 3
_ROOM_WORD: Final = {"nl": "Kamer"}

type Point = tuple[float, float]


@dataclass(frozen=True)
class RoomOutline:
    """Outline of one room in map millimetres."""

    room_id: int
    corners: tuple[Point, ...]

    def contains(self, x: float, y: float) -> bool:
        """Return True if the point is inside (even-odd rule)."""
        inside = False
        previous_x, previous_y = self.corners[-1]
        for corner_x, corner_y in self.corners:
            if (corner_y > y) != (previous_y > y) and x < (
                (previous_x - corner_x) * (y - corner_y) / (previous_y - corner_y)
                + corner_x
            ):
                inside = not inside
            previous_x, previous_y = corner_x, corner_y
        return inside


def room_name(room: Room, language: str) -> str:
    """Return the room name, or "Room <id>" for rooms without a name."""
    if name := room.name.strip():
        return name
    word = _ROOM_WORD.get(language.split("-", maxsplit=1)[0].lower(), "Room")
    return f"{word} {room.id}"


def _parse_outline(raw: str) -> RoomOutline | None:
    """Parse one room; return None if it is unusable."""
    room_id, *points = [part for part in raw.split(";") if part] or [""]
    try:
        corners = tuple(
            (float(x), float(y)) for x, y, *_ in (point.split(",") for point in points)
        )
        outline = RoomOutline(int(room_id), corners)
    except ValueError:
        return None
    return outline if len(corners) >= _MIN_CORNERS else None


def parse_room_outlines(info: str) -> list[RoomOutline]:
    """Return the usable room outlines of a ``MapInfo_V2`` info value.

    Raises ValueError if the value cannot be read at all.
    """
    layers = orjson.loads(decompress_base64_data(info))
    if not isinstance(layers, list):
        return []
    return [
        outline
        for layer in layers
        if isinstance(layer, list) and layer and layer[0] == _LAYER_ROOMS
        for raw in layer[1:]
        if isinstance(raw, str) and (outline := _parse_outline(raw)) is not None
    ]


def find_room_id(outlines: Iterable[RoomOutline], x: float, y: float) -> int | None:
    """Return the id of the room the point is in, or None."""
    return next(
        (outline.room_id for outline in outlines if outline.contains(x, y)), None
    )
