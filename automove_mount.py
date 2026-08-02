import argparse
import configparser
import os
import sys
import threading
import time

from adxl_http import DualInclinometerHTTP
from inclinometer_nav import compute_nav_state, load_nav_config


AXIS_RA = 0
AXIS_DEC = 1
TARGETS = ("park", "marks")


class StopRequested(Exception):
    pass


class AcceptRARequested(Exception):
    pass


def _base_dir():
    return os.path.dirname(os.path.abspath(__file__))


def _read_config(path):
    cfg = configparser.ConfigParser()
    loaded = cfg.read(path, encoding="utf-8")
    if not loaded:
        raise FileNotFoundError(path)
    return cfg


def _axis_id(name):
    name = name.strip().lower()
    if name == "ra":
        return AXIS_RA
    if name == "dec":
        return AXIS_DEC
    raise ValueError(f"Bad ASCOM axis name: {name}")


def _axis_label(axis):
    return {AXIS_RA: "RA", AXIS_DEC: "DEC"}[axis]


def _direction_mapping(cfg):
    section = cfg["direction_map"]
    vertical_axis = _axis_id(section["vertical_axis"])
    vertical_direction = section.getint("vertical_direction")
    horizontal_axis = _axis_id(section["horizontal_axis"])
    horizontal_direction = section.getint("horizontal_direction")

    if vertical_direction not in (-1, 1):
        raise ValueError("vertical_direction must be +1 or -1")
    if horizontal_direction not in (-1, 1):
        raise ValueError("horizontal_direction must be +1 or -1")

    return {
        "up": (vertical_axis, vertical_direction),
        "down": (vertical_axis, -vertical_direction),
        "right": (horizontal_axis, horizontal_direction),
        "left": (horizontal_axis, -horizontal_direction),
    }


def _connect_telescope(prog_id):
    import win32com.client

    telescope = win32com.client.Dispatch(prog_id)
    telescope.Connected = True
    return telescope


def _stop_all(telescope):
    telescope.MoveAxis(AXIS_RA, 0.0)
    telescope.MoveAxis(AXIS_DEC, 0.0)


def _sleep_interruptible(seconds, stop_event, accept_ra_event=None):
    end_time = time.monotonic() + seconds
    while time.monotonic() < end_time:
        if stop_event is not None and stop_event.is_set():
            raise StopRequested()
        if accept_ra_event is not None and accept_ra_event.is_set():
            raise AcceptRARequested()
        time.sleep(0.05)


def _move_pulse(telescope, axis, rate, pulse_s, stop_event,
                accept_ra_event=None):
    _stop_all(telescope)
    if stop_event is not None and stop_event.is_set():
        raise StopRequested()

    telescope.MoveAxis(axis, rate)
    try:
        _sleep_interruptible(pulse_s, stop_event, accept_ra_event)
    finally:
        telescope.MoveAxis(axis, 0.0)


def _fine_rate_and_pulse(direction, cfg):
    section = cfg["fine_pulses"]
    return (section.getfloat(f"{direction}_rate"),
            section.getfloat(f"{direction}_pulse")
            )


def _rate_and_pulse(error_2_target, direction, cfg):
    control = cfg["control"]
    if abs(error_2_target) > control.getfloat("fast_threshold"):
        return (control.getfloat("fast_rate"),
                control.getfloat("fast_pulse")
                )
    return _fine_rate_and_pulse(direction, cfg)


def _resolve_positions_path(cfg, positions_path):
    if positions_path is None:
        positions_path = cfg["files"]["positions_file"]
    if (not os.path.isabs(positions_path)
            and not positions_path.startswith("\\\\")):
        positions_path = os.path.join(_base_dir(), positions_path)
    return positions_path


def _valid_sensor_snapshot(sensor):
    snapshot = sensor.get_snapshot()
    if not snapshot["comm_ok"]:
        detail = snapshot["fatal_error"] or snapshot["last_error"] or "no data"
        raise RuntimeError(f"Inclinometer not valid: {detail}")

    payload = snapshot["payload"]
    if not payload.get("ok", False):
        raise RuntimeError("Inclinometer payload not valid")
    if not payload["tbbox"].get("ok", False):
        raise RuntimeError("TBBOX not valid")
    if not payload["rabox"].get("ok", False):
        raise RuntimeError("RABOX not valid")

    sensors = snapshot["sensors"]
    if sensors["tbbox"] is None or sensors["rabox"] is None:
        raise RuntimeError("No valid dual-sensor reading")

    return snapshot


def _wait_first_sensor(sensor, required_samples, stop_event, timeout_s=15.0):
    end_time = time.monotonic() + timeout_s
    while time.monotonic() < end_time:
        if stop_event is not None and stop_event.is_set():
            raise StopRequested()

        snapshot = sensor.get_snapshot()
        if snapshot["comm_ok"]:
            sensors = snapshot["sensors"]
            if all(sensors[name] is not None
                   and sensors[name]["sample_count"] >= required_samples
                   for name in ("tbbox", "rabox")):
                return
        time.sleep(0.10)

    raise TimeoutError("No complete filtered inclinometer reading")


def _wait_new_filtered_reading(sensor, samples, stop_event, timeout_s=15.0):
    initial = _valid_sensor_snapshot(sensor)["sensors"]
    initial_seq = {name: initial[name]["seq"]
                   for name in ("tbbox", "rabox")}

    end_time = time.monotonic() + timeout_s
    while time.monotonic() < end_time:
        if stop_event is not None and stop_event.is_set():
            raise StopRequested()

        snapshot = _valid_sensor_snapshot(sensor)
        sensors = snapshot["sensors"]
        if all(sensors[name]["seq"] - initial_seq[name] >= samples
               for name in ("tbbox", "rabox")):
            return
        time.sleep(0.10)

    raise TimeoutError("No new filtered inclinometer reading after pulse")


def _centering_parameters(cfg, target_name):
    section = cfg["centering"]
    return (section.getfloat("threshold"),
            section.getfloat(f"{target_name}_deadband"),
            section.getfloat(f"{target_name}_pulse")
            )


def run_move(target_name, config_path, positions_path=None, dry_run=False,
             stop_event=None, accept_ra_event=None, log=print):
    target_name = target_name.lower()
    if target_name not in TARGETS:
        raise ValueError(f"Bad target: {target_name}")

    cfg = _read_config(config_path)
    positions_path = _resolve_positions_path(cfg, positions_path)
    nav_cfg = load_nav_config(positions_path, prefix=target_name)

    target = nav_cfg["target"]
    filter_samples = nav_cfg["filter_samples"]
    control_cfg = cfg["control"]
    direction_map = _direction_mapping(cfg)
    centering_parameters = _centering_parameters(cfg, target_name)
    centering_threshold = centering_parameters[0]
    centering_deadband = centering_parameters[1]
    centering_pulse = centering_parameters[2]

    stale_after = cfg["sensor"].getfloat("stale_after")
    sensor = DualInclinometerHTTP(url=nav_cfg["url"],
                                   poll_interval=nav_cfg["poll_interval"],
                                   http_timeout=nav_cfg["http_timeout"],
                                   stale_after=stale_after,
                                   filter_samples=filter_samples
                                   )

    telescope = None
    stable_since = None
    active_axis = "RA"
    ra_accepted = False
    start_time = time.monotonic()

    log(f"Move to {target_name.upper()}")
    log(f"positions: {positions_path}")
    log(f"target tolerance={target.tolerance:.3f} deg "
        f"centering threshold={centering_threshold:.3f} deg "
        f"centering deadband={centering_deadband:.3f} deg "
        f"centering pulse={centering_pulse:.3f}s "
        f"filter_samples={filter_samples}"
        )

    try:
        sensor.start()
        _wait_first_sensor(sensor, filter_samples, stop_event)

        if not dry_run:
            telescope = _connect_telescope(cfg["ascom"]["prog_id"])
            _stop_all(telescope)
        else:
            log("DRY-RUN: ASCOM movement disabled")

        while True:
            if stop_event is not None and stop_event.is_set():
                raise StopRequested()

            elapsed = time.monotonic() - start_time
            if elapsed > control_cfg.getfloat("timeout"):
                raise TimeoutError("Move timeout")

            snapshot = _valid_sensor_snapshot(sensor)
            sensors = snapshot["sensors"]
            tbbox = sensors["tbbox"]["unit_mean"]
            rabox = sensors["rabox"]["unit_mean"]

            state = compute_nav_state(tbbox, rabox, target)

            if (target_name == "marks" and not ra_accepted
                    and accept_ra_event is not None
                    and accept_ra_event.is_set()):
                accept_ra_event.clear()
                ra_accepted = True
                active_axis = "DEC"
                stable_since = None
                if telescope is not None:
                    _stop_all(telescope)
                log(f"RA manually accepted: "
                    f"err_ra={state.rabox_error:+.3f}")

            if ra_accepted:
                active_axis = "DEC"
            elif (active_axis == "RA"
                  and abs(state.rabox_error) <= centering_deadband):
                active_axis = "DEC"
            elif (active_axis == "DEC"
                  and abs(state.tbbox_error) <= centering_deadband):
                if abs(state.rabox_error) > centering_deadband:
                    active_axis = "RA"

            ra_centered = (ra_accepted
                           or abs(state.rabox_error) <= centering_deadband)
            centered = (ra_centered
                        and abs(state.tbbox_error) <= centering_deadband)

            if active_axis == "RA":
                error_2_target = state.rabox_error
                direction = state.rabox_direction
            else:
                error_2_target = state.tbbox_error
                direction = state.tbbox_direction

            move_reached = (abs(state.tbbox_error) <= target.tolerance
                            and (ra_accepted
                                 or abs(state.rabox_error) <= target.tolerance))
            distance_norm = (abs(state.tbbox_error) / target.tolerance
                             if ra_accepted else state.distance_norm)

            if move_reached:
                if stable_since is None:
                    stable_since = time.monotonic()
                stable_elapsed = time.monotonic() - stable_since
            else:
                stable_since = None
                stable_elapsed = 0.0

            log(f"t={elapsed:6.1f}s "
                f"err_ra={state.rabox_error:+7.3f} "
                f"err_dec={state.tbbox_error:+7.3f} "
                f"dist={distance_norm:6.2f} "
                f"phase={active_axis} "
                f"dir={direction or '-'} "
                f"reached={int(move_reached)} "
                f"centered={int(centered)} "
                f"ra_accepted={int(ra_accepted)} "
                f"stable={stable_elapsed:.1f}"
                )

            settle_required = control_cfg.getfloat("settle_required")
            if move_reached and stable_elapsed >= settle_required:
                if telescope is not None:
                    _stop_all(telescope)
                suffix = "; RA manually accepted" if ra_accepted else ""
                log(f"MOVE OK: {target_name.upper()} stable{suffix}")
                return 0

            if centered:
                if telescope is not None:
                    _stop_all(telescope)
                _sleep_interruptible(control_cfg.getfloat("loop_sleep"),
                                     stop_event
                                     )
                continue

            if abs(error_2_target) <= centering_deadband:
                if telescope is not None:
                    _stop_all(telescope)
                _sleep_interruptible(control_cfg.getfloat("loop_sleep"),
                                     stop_event
                                     )
                continue

            if direction is None:
                message = (f"No useful {active_axis} direction "
                           "from movement vectors")
                raise RuntimeError(message)

            if abs(error_2_target) <= centering_threshold:
                rate, _ = _fine_rate_and_pulse(direction, cfg)
                pulse = centering_pulse
                pulse_mode = "centering"
            else:
                rate, pulse = _rate_and_pulse(error_2_target, direction, cfg)
                pulse_mode = "normal"

            axis, sign = direction_map[direction]
            signed_rate = sign * rate

            log(f"cmd={direction} mode={pulse_mode} "
                f"axis={_axis_label(axis)} "
                f"rate={signed_rate:+.3f} pulse={pulse:.3f}"
                )

            if dry_run:
                _sleep_interruptible(control_cfg.getfloat("loop_sleep"),
                                     stop_event
                                     )
                continue

            pulse_accept_event = (accept_ra_event
                                  if target_name == "marks"
                                  and active_axis == "RA"
                                  and not ra_accepted else None)
            try:
                _move_pulse(telescope, axis, signed_rate, pulse, stop_event,
                            pulse_accept_event)
            except AcceptRARequested:
                accept_ra_event.clear()
                ra_accepted = True
                active_axis = "DEC"
                stable_since = None
                log(f"RA manually accepted: "
                    f"err_ra={state.rabox_error:+.3f}")
                continue

            _sleep_interruptible(control_cfg.getfloat("post_pulse_sleep"),
                                 stop_event
                                 )
            _wait_new_filtered_reading(sensor, filter_samples, stop_event)

    finally:
        if telescope is not None:
            _stop_all(telescope)
        sensor.stop()


def main():
    description = "Move the mount to PARK or MARKS using two inclinometers."
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--target", choices=TARGETS, required=True)
    default_config = os.path.join(_base_dir(), "automove_config.ini")
    parser.add_argument("--config", default=default_config)
    parser.add_argument("--positions", default=None)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    stop_event = threading.Event()

    try:
        return run_move(args.target, args.config,
                        positions_path=args.positions,
                        dry_run=args.dry_run,
                        stop_event=stop_event,
                        )
    except KeyboardInterrupt:
        stop_event.set()
        print("MOVE STOPPED by user", file=sys.stderr, flush=True)
        return 130
    except StopRequested:
        print("MOVE STOPPED by user", file=sys.stderr, flush=True)
        return 130
    except Exception as exc:
        print(f"MOVE FAIL: {exc}", file=sys.stderr, flush=True)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
