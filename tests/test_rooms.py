"""Room outlines and the current room sensor."""

import base64
from compression import zstd
import json

from deebot_client.device import Device
from deebot_client.events import CachedMapInfoEvent, PositionsEvent, RoomsEvent
from deebot_client.events.map import Map, MapInfoEvent, Position
from deebot_client.models import Room
from deebot_client.rs.map import PositionType, RotationAngle
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.ecovacs_t90s.rooms import (
    RoomOutline,
    find_room_id,
    parse_room_outlines,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er

from .conftest import DID, DOMAIN

MAP_ID = "100000001"
OTHER_MAP_ID = "100000002"
# Two rooms with a 200 mm wall between them; the study is L-shaped
HALL = "4;0,0;1000,0;1000,1000;0,1000"
STUDY = "7;1200,0;3000,0;3000,1000;2000,1000;2000,2000;1200,2000;"
IN_HALL = (500, 500)
IN_WALL = (1100, 500)
IN_STUDY = (1500, 1800)
# Inside the bounding box of the study, but not in the room
IN_STUDY_CORNER = (2500, 1500)


def _encode(layers: object) -> str:
    """Compress a map info value like the robot does."""
    return base64.b64encode(zstd.compress(json.dumps(layers).encode())).decode()


INFO = _encode([["1", "1;0,0,1;3000,0,1;3000,2000,1"], ["2", HALL, "", STUDY]])


def test_parse_room_outlines() -> None:
    """Only the room layer is read, with the id of every room."""
    outlines = parse_room_outlines(INFO)
    assert [outline.room_id for outline in outlines] == [4, 7]
    assert outlines[0].corners == ((0, 0), (1000, 0), (1000, 1000), (0, 1000))
    assert len(outlines[1].corners) == 6


def test_parse_skips_unusable_rooms() -> None:
    """A room that cannot be read does not lose the others."""
    assert parse_room_outlines(_encode({"a": 1})) == []
    info = _encode([[], ["2", "x;0,0;1,0;1,1", "5;0,0;1,1", "6;0;1;2", 3, HALL]])
    assert [outline.room_id for outline in parse_room_outlines(info)] == [4]


@pytest.mark.parametrize("info", ["", "no base64!"])
def test_parse_unreadable_info(info: str) -> None:
    """A value that is no map info raises ValueError."""
    with pytest.raises(ValueError):
        parse_room_outlines(info)


@pytest.mark.parametrize(
    ("point", "room_id"),
    [(IN_HALL, 4), (IN_WALL, None), (IN_STUDY, 7), (IN_STUDY_CORNER, None)],
)
def test_find_room_id(point: tuple[int, int], room_id: int | None) -> None:
    """The exact outline counts, not the bounding box."""
    assert find_room_id(parse_room_outlines(INFO), *point) == room_id


def test_outline_with_negative_coordinates() -> None:
    """The dock is the origin, so most rooms have negative coordinates."""
    outline = RoomOutline(1, ((-10, -10), (-5, -10), (-5, -5), (-10, -5)))
    assert outline.contains(-7, -7)
    assert not outline.contains(7, 7)


def _map(map_id: str, *, using: bool) -> Map:
    return Map(
        id=map_id, name=map_id, using=using, built=True, angle=RotationAngle.DEG_0
    )


async def _move(hass: HomeAssistant, device: Device, point: tuple[int, int]) -> None:
    device.events.notify(PositionsEvent([Position(PositionType.DEEBOT, *point, 0)]))
    await hass.async_block_till_done()


def _sensor(hass: HomeAssistant) -> State | None:
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{DID}_current_room"
    )
    return hass.states.get(entity_id) if entity_id else None


async def _send_map(hass: HomeAssistant, device: Device) -> None:
    device.events.notify(CachedMapInfoEvent({_map(MAP_ID, using=True)}))
    device.events.notify(MapInfoEvent(MAP_ID, INFO))
    device.events.notify(RoomsEvent(MAP_ID, [Room("Hall", 4, ""), Room("", 7, "")]))
    await hass.async_block_till_done()


async def test_current_room(hass: HomeAssistant, init_robot: MockConfigEntry) -> None:
    """The sensor follows the robot and keeps the last room in a doorway."""
    device = init_robot.runtime_data.devices[0]
    # Nothing to work with yet: no sensor
    assert _sensor(hass) is None

    await _send_map(hass, device)
    await _move(hass, device, IN_HALL)
    state = _sensor(hass)
    assert state.state == "Hall"
    assert state.attributes["room_id"] == 4

    await _move(hass, device, IN_WALL)
    assert _sensor(hass).state == "Hall"

    # Rooms without a name get the same name as in the vacuum's room list
    await _move(hass, device, IN_STUDY)
    assert _sensor(hass).state == "Room 7"

    # Renamed in the Ecovacs app
    device.events.notify(RoomsEvent(MAP_ID, [Room("Study", 7, "")]))
    await hass.async_block_till_done()
    assert _sensor(hass).state == "Study"


async def test_unreadable_outline_keeps_the_last_one(
    hass: HomeAssistant, init_robot: MockConfigEntry
) -> None:
    """A broken map message does not stop the sensor."""
    device = init_robot.runtime_data.devices[0]
    await _send_map(hass, device)
    await _move(hass, device, IN_HALL)
    # Not through the event bus: deebot-client itself raises on this value
    extras = init_robot.runtime_data.extras[DID]
    await extras._on_map_info(MapInfoEvent(MAP_ID, "no base64!"))
    await _move(hass, device, IN_STUDY)
    assert _sensor(hass).state == "Room 7"


async def test_other_map_does_not_keep_the_room(
    hass: HomeAssistant, init_robot: MockConfigEntry
) -> None:
    """After a map change the room of the old map is not held."""
    device = init_robot.runtime_data.devices[0]
    await _send_map(hass, device)
    await _move(hass, device, IN_HALL)
    device.events.notify(MapInfoEvent(OTHER_MAP_ID, _encode([["2", STUDY]])))
    device.events.notify(RoomsEvent(OTHER_MAP_ID, [Room("Attic", 7, "")]))
    await hass.async_block_till_done()
    # Not the active map yet
    assert _sensor(hass).state == "Hall"

    device.events.notify(
        CachedMapInfoEvent({_map(MAP_ID, using=False), _map(OTHER_MAP_ID, using=True)})
    )
    await hass.async_block_till_done()
    assert _sensor(hass).state == "unknown"
    await _move(hass, device, IN_STUDY)
    assert _sensor(hass).state == "Attic"
