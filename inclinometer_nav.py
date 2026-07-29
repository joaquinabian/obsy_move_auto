import json
import math
from dataclasses import dataclass


EXPECTED_SCHEMA = "dual_inclinometer_positions_v1"
DIRECTIONS = ("left", "right", "up", "down")
SENSORS = ("tbbox", "rabox")


@dataclass(frozen=True)
class PositionTarget:
    tbbox_target: tuple[float, float, float]
    rabox_target: tuple[float, float, float]
    tolerance: float
    movement_vectors: dict[str, dict[str, tuple[float, float, float]]]


@dataclass(frozen=True)
class NavState:
    reached: bool
    tbbox_error: float
    rabox_error: float
    tbbox_direction: str | None
    rabox_direction: str | None
    distance_norm: float


def _vector3(values, name):
    vector = tuple(float(value) for value in values)
    if len(vector) != 3 or not all(math.isfinite(value) for value in vector):
        raise ValueError(f"Invalid vector: {name}")
    return vector


def _norm(vector):
    return math.sqrt(sum(value * value for value in vector))


def _dot(first, second):
    return sum(a * b for a, b in zip(first, second))


def _unit(vector, name):
    vector = _vector3(vector, name)
    length = _norm(vector)
    if length == 0.0:
        raise ValueError(f"Zero vector: {name}")
    return tuple(value / length for value in vector)


def _movement_vectors(position):
    movements = {}
    for direction in DIRECTIONS:
        sensor_vectors = {}
        values = position["movement_vectors"][direction]
        for sensor, vector in values.items():
            if sensor in SENSORS:
                name = f"movement_vectors.{direction}.{sensor}"
                sensor_vectors[sensor] = _vector3(vector, name)
        movements[direction] = sensor_vectors
    return movements


def load_nav_config(path, prefix="park"):
    with open(path, "r", encoding="utf-8") as file:
        data = json.load(file)

    schema = data.get("schema")
    if schema != EXPECTED_SCHEMA:
        raise ValueError(f"Unsupported positions schema: {schema!r}")

    position = data["positions"][prefix]
    tolerance = float(position["tolerance_deg"])
    if tolerance <= 0.0:
        raise ValueError("tolerance must be > 0")

    tbbox_target = _unit(position["tbbox_target"], "tbbox_target")
    rabox_target = _unit(position["rabox_target"], "rabox_target")
    target = PositionTarget(tbbox_target=tbbox_target,
                            rabox_target=rabox_target,
                            tolerance=tolerance,
                            movement_vectors=_movement_vectors(position)
                            )

    return {"url": data["url"],
            "poll_interval": float(data["poll_interval_s"]),
            "http_timeout": float(data["http_timeout_s"]),
            "filter_samples": int(data["filter_samples"]),
            "target": target
            }


def _sensor_movement(target, direction, sensor):
    movement = target.movement_vectors[direction].get(sensor)
    if movement is None:
        raise ValueError(f"Missing movement vector: {direction}.{sensor}")
    return movement


def _axis_tangent(target_vector, negative_movement, positive_movement, name):
    negative = _unit(negative_movement, f"{name}.negative")
    positive = _unit(positive_movement, f"{name}.positive")
    axis = tuple(pos - neg for pos, neg in zip(positive, negative))
    radial_component = _dot(axis, target_vector)
    tangent = tuple(value - radial_component * target
                    for value, target in zip(axis, target_vector))
    return _unit(tangent, f"{name}.tangent")


def _axis_error(current, target_vector, negative_movement,
                positive_movement, name):
    tangent = _axis_tangent(target_vector, negative_movement,
                            positive_movement, name)
    along_axis = _dot(current, tangent)
    toward_target = _dot(current, target_vector)
    error = -math.degrees(math.atan2(along_axis, toward_target))
    if abs(error) < 1e-12:
        return 0.0
    return error


def _compensate_tbbox_ra(tbbox, rabox, target):
    rabox_delta = tuple(current - objective
                        for current, objective
                        in zip(rabox, target.rabox_target))
    best_score = 0.0
    best_prediction = None

    for direction in ("left", "right"):
        sensor_vectors = target.movement_vectors[direction]
        rabox_response = sensor_vectors.get("rabox")
        tbbox_response = sensor_vectors.get("tbbox")
        if rabox_response is None or tbbox_response is None:
            continue

        denominator = _dot(rabox_response, rabox_response)
        if denominator == 0.0:
            continue

        projection = _dot(rabox_delta, rabox_response)
        score = projection / math.sqrt(denominator)
        if score <= best_score:
            continue

        scale = projection / denominator
        best_score = score
        best_prediction = tuple(scale * value for value in tbbox_response)

    if best_prediction is None:
        return tbbox

    corrected = tuple(value - predicted
                      for value, predicted in zip(tbbox, best_prediction))
    return _unit(corrected, "RA-compensated TBBOX")


def _direction_from_error(error, negative_direction, positive_direction):
    if error > 0.0:
        return positive_direction
    if error < 0.0:
        return negative_direction
    return None


def compute_nav_state(tbbox, rabox, target):
    tbbox = _unit(tbbox, "tbbox")
    rabox = _unit(rabox, "rabox")
    corrected_tbbox = _compensate_tbbox_ra(tbbox, rabox, target)

    rabox_error = _axis_error(rabox, target.rabox_target,
                              _sensor_movement(target, "left", "rabox"),
                              _sensor_movement(target, "right", "rabox"),
                              "RA"
                              )
    tbbox_error = _axis_error(corrected_tbbox, target.tbbox_target,
                              _sensor_movement(target, "down", "tbbox"),
                              _sensor_movement(target, "up", "tbbox"),
                              "DEC"
                              )

    reached = (abs(rabox_error) <= target.tolerance
               and abs(tbbox_error) <= target.tolerance)
    distance_norm = max(abs(rabox_error), abs(tbbox_error)) / target.tolerance

    tbbox_direction = _direction_from_error(tbbox_error, "down", "up")
    rabox_direction = _direction_from_error(rabox_error, "left", "right")
    return NavState(reached=reached, tbbox_error=tbbox_error,
                    rabox_error=rabox_error,
                    tbbox_direction=tbbox_direction,
                    rabox_direction=rabox_direction,
                    distance_norm=distance_norm
                    )
