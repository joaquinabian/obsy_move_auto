# -*- coding: utf-8 -*-

from __future__ import annotations

import copy
import json
import math
import statistics
import threading
import time
import urllib.error
import urllib.request
from collections import deque

EXPECTED_SCHEMA = "adxl345_dual_v1"
SENSORS = ("tbbox", "rabox")


def _norm(vector):
    return math.sqrt(sum(value * value for value in vector))


def _unit(vector):
    vector = tuple(float(value) for value in vector)
    if len(vector) != 3 or not all(math.isfinite(value) for value in vector):
        raise ValueError("Invalid acceleration vector")
    length = _norm(vector)
    if length == 0.0:
        raise ValueError("Zero acceleration vector")
    return tuple(value / length for value in vector)


class _SensorHistory:
    def __init__(self, size):
        self.samples = deque(maxlen=size)
        self.seq = 0
        self.age_ms = 0

    def add(self, payload):
        self.samples.append(tuple(float(payload[key]) for key in ("ax_g", "ay_g", "az_g")))
        self.seq = int(payload["seq"])
        self.age_ms = int(payload["age_ms"])

    def snapshot(self):
        if not self.samples:
            return None
        instant = self.samples[-1]
        mean = tuple(statistics.fmean(sample[index] for sample in self.samples) for index in range(3))
        if len(self.samples) == 1:
            std = (0.0, 0.0, 0.0)
            norm_std = 0.0
        else:
            std = tuple(statistics.pstdev(sample[index] for sample in self.samples) for index in range(3))
            norm_std = statistics.pstdev(_norm(sample) for sample in self.samples)
        return {
            "instant": instant + (_norm(instant),),
            "mean": mean + (_norm(mean),),
            "std": std + (norm_std,),
            "unit_mean": _unit(mean),
            "seq": self.seq,
            "age_ms": self.age_ms,
            "sample_count": len(self.samples),
        }


class DualInclinometerHTTP:
    """Reads and filters both ADXL345 sensors over HTTP."""

    def __init__(self, url,
                 poll_interval=0.25,
                 http_timeout=1.0,
                 stale_after=1.5,
                 filter_samples=10,
                 ):
        self.url = str(url)
        self.poll_interval = float(poll_interval)
        self.http_timeout = float(http_timeout)
        self.stale_after = float(stale_after)
        self._histories = {
            name: _SensorHistory(max(1, int(filter_samples)))
            for name in SENSORS
        }
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread = None
        self._payload = None
        self._last_ok_time = None
        self._last_error = None
        self._fatal_error = None

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=1.5)

    def fetch_once(self):
        request = urllib.request.Request(self.url, method="GET")
        with urllib.request.urlopen(request, timeout=self.http_timeout) as response:
            if response.status != 200:
                raise OSError(f"HTTP status {response.status}")
            payload = json.loads(response.read().decode("utf-8"))
        self._validate_payload(payload)
        return payload

    @staticmethod
    def _validate_payload(payload):
        if not isinstance(payload, dict):
            raise ValueError("HTTP payload is not a JSON object")
        if payload.get("schema") != EXPECTED_SCHEMA:
            raise ValueError(f"Unsupported HTTP schema: {payload.get('schema')!r}")
        int(payload["sample_cycle_seq"])
        int(payload["rssi"])
        bool(payload["wifi_ok"])
        for name in SENSORS:
            sensor = payload[name]
            bool(sensor["ok"])
            int(sensor["seq"])
            int(sensor["age_ms"])
            values = tuple(float(sensor[key]) for key in ("ax_g", "ay_g", "az_g", "norm_g"))
            if not all(math.isfinite(value) for value in values):
                raise ValueError(f"{name} contains a non-finite value")

    def _worker(self):
        while not self._stop_event.is_set():
            try:
                payload = self.fetch_once()
                with self._lock:
                    self._payload = payload
                    self._last_ok_time = time.monotonic()
                    for name in SENSORS:
                        if payload[name]["ok"]:
                            self._histories[name].add(payload[name])
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
                with self._lock:
                    self._last_error = str(exc)
            except Exception as exc:
                with self._lock:
                    self._fatal_error = f"{type(exc).__name__}: {exc}"
                return
            self._stop_event.wait(self.poll_interval)

    def get_snapshot(self):
        with self._lock:
            payload = copy.deepcopy(self._payload)
            last_ok_time = self._last_ok_time
            last_error = self._last_error
            fatal_error = self._fatal_error
            sensors = {name: self._histories[name].snapshot() for name in SENSORS}
        age = None if last_ok_time is None else time.monotonic() - last_ok_time
        stale = age is None or age > self.stale_after
        return {
            "payload": payload,
            "sensors": sensors,
            "last_ok_age": age,
            "stale": stale,
            "comm_ok": payload is not None and not stale and fatal_error is None,
            "last_error": last_error,
            "fatal_error": fatal_error,
        }
