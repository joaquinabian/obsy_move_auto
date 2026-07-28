import json
import math
from dataclasses import dataclass


EXPECTED_SCHEMA = "dual_inclinometer_positions_v1"
DIRECTIONS = ("left", "right", "up", "down")


@dataclass(frozen=True)
class PositionTarget:
    tbbox_target: tuple[float, float, float]
    rabox_target: tuple[float, float, float]
    tolerance: float
    movement_vectors: dict[str, tuple[float, float, float]]


@dataclass(frozen=True)
class NavState:
    reached: bool
    centered: bool
    direction: str | None
    active_axis: str
    tbbox_error: float
    rabox_error: float
    distance_norm: float
    active_distance_norm: float


def _vector3(values, name):
    vector = tuple(float(value) for value in values)
    if len(vector) != 3 or not all(math.isfinite(value) for value in vector):
        raise ValueError(f"Invalid vector: {name}")
    return vector


def _norm(vector):
    return math.sqrt(sum(value * value for value in vector))


def _unit(vector, name):
    vector = _vector3(vector, name)
    length = _norm(vector)
    if length == 0.0:
        raise ValueError(f"Zero vector: {name}")
    return tuple(value / length for value in vector)


def _angle_deg(first, second):
    dot = sum(a * b for a, b in zip(first, second))
    return math.degrees(math.acos(max(-1.0, min(1.0, dot))))


def _movement_vector(position, direction):
    sensor = "rabox" if direction in ("left", "right") else "tbbox"
    values = position["movement_vectors"][direction][sensor]
    return _vector3(values, f"movement_vectors.{direction}.{sensor}")


def load_nav_config(path, prefix="park"):
    with open(path, "r", encoding="utf-8") as file:
        data = json.load(file)

    if data.get("schema") != EXPECTED_SCHEMA:
        raise ValueError(f"Unsupported positions schema: {data.get('schema')!r}")

    position = data["positions"][prefix]
    tolerance = float(position["tolerance_deg"])
    if tolerance <= 0.0:
        raise ValueError("tolerance must be > 0")

    target = PositionTarget(
        tbbox_target=_unit(position["tbbox_target"], "tbbox_target"),
        rabox_target=_unit(position["rabox_target"], "rabox_target"),
        tolerance=tolerance,
        movement_vectors={
            direction: _movement_vector(position, direction)
            for direction in DIRECTIONS
        },
    )

    return {
        "url": data["url"],
        "poll_interval": float(data["poll_interval_s"]),
        "http_timeout": float(data["http_timeout_s"]),
        "filter_samples": int(data["filter_samples"]),
        "target": target,
    }


def _recommended_direction(error_vector, movement_vectors, directions):
    error_length = _norm(error_vector)
    if error_length == 0.0:
        return None

    best_direction = None
    best_score = None

    for direction in directions:
        movement = movement_vectors[direction]
        movement_length = _norm(movement)
        if movement_length == 0.0:
            raise ValueError(f"Zero movement vector: {direction}")

        score = sum(
            error * delta
            for error, delta in zip(error_vector, movement)
        ) / (error_length * movement_length)

        if best_score is None or score > best_score:
            best_direction = direction
            best_score = score

    if best_score is None or best_score <= 0.0:
        return None

    return best_direction


def compute_nav_state(tbbox, rabox, target, active_axis, centering_zone):
    if active_axis not in ("RA", "DEC"):
        raise ValueError(f"Bad active axis: {active_axis}")
    if centering_zone <= 0.0:
        raise ValueError("centering_zone must be > 0")

    tbbox = _unit(tbbox, "tbbox")
    rabox = _unit(rabox, "rabox")

    tbbox_error = _angle_deg(tbbox, target.tbbox_target)
    rabox_error = _angle_deg(rabox, target.rabox_target)
    tolerance = target.tolerance

    reached = (
        tbbox_error <= tolerance
        and rabox_error <= tolerance
    )
    centered = (
            tbbox_error <= centering_zone
            and rabox_error <= centering_zone
    )
    distance_norm = max(tbbox_error, rabox_error) / tolerance

    if active_axis == "RA":
        error_2_target = rabox_error
        current = rabox
        target_vector = target.rabox_target
        directions = ("left", "right")
    else:
        error_2_target = tbbox_error
        current = tbbox
        target_vector = target.tbbox_target
        directions = ("up", "down")

    direction = None
    if error_2_target > centering_zone:
        error_vector = tuple(
            target_value - current_value
            for target_value, current_value in zip(target_vector, current)
        )
        direction = _recommended_direction(
            error_vector,
            target.movement_vectors,
            directions,
        )

    return NavState(
        reached=reached,
        centered=centered,
        direction=direction,
        active_axis=active_axis,
        tbbox_error=tbbox_error,
        rabox_error=rabox_error,
        distance_norm=distance_norm,
        active_distance_norm=error_2_target / tolerance,
    )
