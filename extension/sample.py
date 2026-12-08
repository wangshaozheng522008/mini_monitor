"""Send one JSON line per sample to the GNOME Shell extension."""

import argparse
import csv
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
from threading import Event
import time


def read_text(path):
    try:
        return path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return ""


def number(value):
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def percent(value):
    value = number(value)
    return value if value is not None and 0 <= value <= 100 else None


def temperature(path):
    value = number(read_text(path))
    return value / 1000 if value is not None and -50_000 <= value <= 200_000 else None


def cpu_times(path):
    stat = read_text(path).split("\n", 1)[0].split()
    if len(stat) < 6 or stat[0] != "cpu":
        return None
    # guest and guest_nice are already included in user and nice.
    ticks = [int(field) for field in stat[1:9] if field.isdecimal()]
    if len(ticks) != len(stat[1:9]):
        return None
    return sum(ticks), ticks[3] + ticks[4]


def cpu_usage(previous, current):
    if previous is None or current is None or current[0] <= previous[0]:
        return None
    total = current[0] - previous[0]
    idle = max(0, current[1] - previous[1])
    return max(0, total - idle) / total * 100


def memory_usage(path):
    fields = {}
    for line in read_text(path).splitlines():
        key, _, value = line.partition(":")
        if key in ("MemTotal", "MemAvailable", "Shmem"):
            fields[key] = number(value.strip().removesuffix(" kB"))
    total = fields.get("MemTotal")
    available = fields.get("MemAvailable")
    shared = fields.get("Shmem")
    usage = used = None
    if total is not None and available is not None and total > 0 and 0 <= available <= total:
        used = total - available
        usage = used / total * 100
    else:
        total = None
    return {
        "usage": usage,
        "used_kib": used,
        "total_kib": total,
        "shared_kib": shared if shared is not None and shared >= 0 else None,
    }


def cpu_temperature(sysfs):
    preferred = []
    fallback = []
    for hwmon in (sysfs / "class/hwmon").glob("hwmon*"):
        driver = read_text(hwmon / "name")
        if driver not in ("coretemp", "k10temp", "zenpower", "k8temp", "cpu_thermal"):
            continue
        for sensor in hwmon.glob("temp*_input"):
            label = read_text(sensor.with_name(sensor.name.replace("_input", "_label")))
            value = temperature(sensor)
            if value is None:
                continue
            if label.startswith("Package id") or label in ("Tdie", "CPU"):
                preferred.append(value)
            elif not label.startswith("Tccd"):
                fallback.append(value)

    if not preferred and not fallback:
        for zone in (sysfs / "class/thermal").glob("thermal_zone*"):
            if read_text(zone / "type") in ("x86_pkg_temp", "cpu-thermal", "cpu_thermal", "cpu-therm"):
                value = temperature(zone / "temp")
                if value is not None:
                    fallback.append(value)
    return max(preferred or fallback, default=None)


def nvidia_readings(command):
    if not command:
        return {}
    try:
        result = subprocess.run(
            [command, "--query-gpu=pci.bus_id,name,utilization.gpu,temperature.gpu",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=1, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return {}

    readings = {}
    for line in csv.reader(result.stdout.splitlines(), skipinitialspace=True):
        if len(line) != 4:
            continue
        address, name, usage, temp = (field.strip() for field in line)
        # nvidia-smi uses an eight-digit PCI domain, while sysfs uses four.
        readings[address.lower()[-12:]] = {
            "name": name, "usage": percent(usage), "temperature": number(temp),
        }
    return readings


class IntelGpu:
    def __init__(self, command, card):
        self.process = subprocess.Popen(
            [command, "-J", "-s", "1000", "-d", f"drm:/dev/dri/{card}"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env={**os.environ, "LC_ALL": "C"},
        )
        os.set_blocking(self.process.stdout.fileno(), False)
        self.buffer = bytearray()
        self.decoder = json.JSONDecoder()
        self.last_usage = None
        self.last_sample = 0

    def read(self):
        if self.process.poll() is not None:
            return None
        data = self.process.stdout.read(65536)
        if data:
            self.buffer.extend(data)
            consumed = self._parse_samples(self.buffer.decode("utf-8", errors="replace"))
            self.buffer[:] = consumed.encode("utf-8")
            if len(self.buffer) > 1024 * 1024:
                self.buffer.clear()
        return self.last_usage if time.monotonic() - self.last_sample <= 4 else None

    def _parse_samples(self, data):
        # IGT versions emit either an open JSON array or a stream of objects.
        data = data.lstrip("[,\r\n\t ")
        while data.startswith("{"):
            try:
                sample, end = self.decoder.raw_decode(data)
            except ValueError:
                return data
            engines = sample.get("engines", {})
            engine_usage = [percent(engine.get("busy")) for engine in engines.values()]
            self.last_usage = max((value for value in engine_usage if value is not None), default=None)
            self.last_sample = time.monotonic()
            data = data[end:].lstrip(",\r\n\t ")
        return ""

    def close(self):
        self.process.terminate()
        try:
            self.process.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.process.stdout.close()


class Sampler:
    def __init__(self, proc=Path("/proc"), sysfs=Path("/sys")):
        self.proc = proc
        self.sysfs = sysfs
        self.previous_cpu = None
        self.nvidia = shutil.which("nvidia-smi")
        self.intel_command = shutil.which("intel_gpu_top")
        self.intel_gpus = {}

    def sample(self):
        current_cpu = cpu_times(self.proc / "stat")
        snapshot = {
            "cpu": {"usage": cpu_usage(self.previous_cpu, current_cpu),
                    "temperature": cpu_temperature(self.sysfs)},
            "memory": memory_usage(self.proc / "meminfo"),
            "gpus": self.gpus(),
        }
        self.previous_cpu = current_cpu
        return snapshot

    def gpus(self):
        readings = nvidia_readings(self.nvidia)
        for card in sorted((self.sysfs / "class/drm").glob("card*")):
            if not re.fullmatch(r"card[0-9]+", card.name):
                continue
            device = card / "device"
            vendor = read_text(device / "vendor")
            name = {"0x10de": "NVIDIA GPU", "0x1002": "AMD GPU", "0x8086": "Intel GPU"}.get(vendor)
            if name is None:
                continue

            address = device.resolve().name
            reading = readings.setdefault(address, {"name": name, "usage": None, "temperature": None})
            usage = percent(read_text(device / "gpu_busy_percent"))
            if usage is None and vendor == "0x8086" and self.intel_command:
                usage = self.intel_usage(card.name, address)
            if reading["usage"] is None:
                reading["usage"] = usage
            if reading["temperature"] is None:
                reading["temperature"] = next(
                    (value for sensor in sorted(device.glob("hwmon/hwmon*/temp1_input"))
                     if (value := temperature(sensor)) is not None), None,
                )

        return [{"id": address, **reading} for address, reading in readings.items()]

    def intel_usage(self, card, address):
        if address not in self.intel_gpus:
            try:
                self.intel_gpus[address] = IntelGpu(self.intel_command, card)
            except OSError:
                self.intel_gpus[address] = None
        reader = self.intel_gpus[address]
        return reader.read() if reader else None

    def close(self):
        for reader in self.intel_gpus.values():
            if reader is not None:
                reader.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="print a single sample and exit")
    args = parser.parse_args()

    # Wake promptly on termination while letting any in-flight GPU query finish.
    stop = Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    sampler = Sampler()
    try:
        if args.once:
            sampler.previous_cpu = cpu_times(sampler.proc / "stat")
            stop.wait(0.2)
        while not stop.is_set():
            start = time.monotonic()
            print(json.dumps(sampler.sample(), allow_nan=False), flush=True)
            if args.once:
                return
            stop.wait(max(0, start + 2 - time.monotonic()))
    except BrokenPipeError:
        pass
    finally:
        sampler.close()


if __name__ == "__main__":
    main()
