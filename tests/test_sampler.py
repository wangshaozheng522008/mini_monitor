import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from extension import sample


class SamplerTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def write(self, path, value):
        path = self.root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value, encoding="ascii")
        return path

    def test_cpu_usage_counts_only_non_idle_ticks_and_excludes_duplicate_guest_ticks(self):
        stat = self.write("proc/stat", "cpu  50 0 30 100 10 0 0 0 25 0\n")
        previous = sample.cpu_times(stat)
        self.write("proc/stat", "cpu  75 0 35 158 22 0 0 0 48 0\n")
        current = sample.cpu_times(stat)
        self.assertEqual(sample.cpu_usage(previous, current), 30)
        self.assertIsNone(sample.cpu_usage(None, current))
        self.assertIsNone(sample.cpu_usage(current, previous))

    def test_memory_counts_reclaimable_cache_as_available(self):
        meminfo = self.write("proc/meminfo", "MemTotal: 16000 kB\nMemFree: 1000 kB\nMemAvailable: 4000 kB\nShmem: 2000 kB\n")
        self.assertEqual(sample.memory_usage(meminfo), {
            "usage": 75, "used_kib": 12000, "total_kib": 16000, "shared_kib": 2000,
        })

    def test_shared_memory_can_be_read_independently_of_physical_memory(self):
        for total_field, total in (("", None), ("MemTotal: 0 kB\n", None), ("MemTotal: 16000 kB\n", 16000)):
            with self.subTest(total_field=total_field):
                meminfo = self.write("proc/meminfo", total_field + "Shmem: 0 kB\n")
                self.assertEqual(sample.memory_usage(meminfo), {
                    "usage": None, "used_kib": None, "total_kib": total, "shared_kib": 0,
                })

    def test_missing_or_invalid_shared_memory_preserves_physical_readings(self):
        for shmem in ("", "Shmem: -1 kB\n", "Shmem: invalid\n"):
            with self.subTest(shmem=shmem):
                meminfo = self.write("proc/meminfo", "MemTotal: 16000 kB\nMemAvailable: 4000 kB\n" + shmem)
                self.assertEqual(sample.memory_usage(meminfo), {
                    "usage": 75, "used_kib": 12000, "total_kib": 16000, "shared_kib": None,
                })

    def test_disk_usage_preserves_space_available_to_the_current_user(self):
        with patch.object(sample.shutil, "disk_usage", return_value=(1000, 600, 350)) as read_usage:
            self.assertEqual(sample.disk_usage("/"), {
                "total_bytes": 1000, "used_bytes": 600, "available_bytes": 350,
            })
        read_usage.assert_called_once_with("/")

    def test_disk_usage_is_unavailable_for_a_missing_path(self):
        self.assertIsNone(sample.disk_usage(self.root / "missing"))

    def test_cpu_temperature_averages_valid_core_readings(self):
        self.write("sys/class/hwmon/hwmon0/name", "nvme\n")
        self.write("sys/class/hwmon/hwmon0/temp1_label", "Core 0\n")
        self.write("sys/class/hwmon/hwmon0/temp1_input", "90000\n")
        self.write("sys/class/hwmon/hwmon1/name", "coretemp\n")
        self.write("sys/class/hwmon/hwmon1/temp1_label", "Package id 0\n")
        self.write("sys/class/hwmon/hwmon1/temp1_input", "59000\n")
        self.write("sys/class/hwmon/hwmon1/temp2_label", "Core 0\n")
        self.write("sys/class/hwmon/hwmon1/temp2_input", "60000\n")
        self.write("sys/class/hwmon/hwmon1/temp3_label", "Core 1\n")
        self.write("sys/class/hwmon/hwmon1/temp3_input", "63000\n")
        self.write("sys/class/hwmon/hwmon1/temp4_label", "Core 2\n")
        self.write("sys/class/hwmon/hwmon1/temp4_input", "invalid\n")
        self.assertEqual(sample.cpu_temperature(self.root / "sys"), 61.5)

    def test_cpu_temperature_is_unavailable_without_core_readings(self):
        self.write("sys/class/hwmon/hwmon0/name", "k10temp\n")
        self.write("sys/class/hwmon/hwmon0/temp1_label", "Tdie\n")
        self.write("sys/class/hwmon/hwmon0/temp1_input", "59000\n")
        self.write("sys/class/thermal/thermal_zone0/type", "x86_pkg_temp\n")
        self.write("sys/class/thermal/thermal_zone0/temp", "61000\n")
        self.assertIsNone(sample.cpu_temperature(self.root / "sys"))

    def test_hybrid_gpu_readings_keep_zero_and_missing_values_distinct(self):
        self.add_gpu("card0", "0000:01:00.0", "0x10de")
        amd = self.add_gpu("card1", "0000:05:00.0", "0x1002")
        (amd / "gpu_busy_percent").write_text("18\n")
        self.write("sys/devices/0000:05:00.0/hwmon/hwmon0/temp1_input", "45000\n")
        self.add_gpu("card2", "0000:00:02.0", "0x8086")
        with patch.object(sample.shutil, "which", return_value=None), patch.object(sample, "nvidia_readings") as nvidia:
            nvidia.return_value = {"0000:01:00.0": {"name": "NVIDIA GPU", "usage": 0, "temperature": 63}}
            sampler = sample.Sampler(sysfs=self.root / "sys")
            self.assertEqual(sampler.gpus(), [
                {"id": "0000:01:00.0", "name": "NVIDIA GPU", "usage": 0, "temperature": 63},
                {"id": "0000:05:00.0", "name": "AMD GPU", "usage": 18, "temperature": 45},
                {"id": "0000:00:02.0", "name": "Intel GPU", "usage": None, "temperature": None},
            ])

    def add_gpu(self, card, address, vendor):
        device = self.write(f"sys/devices/{address}/vendor", vendor).parent
        drm = self.root / "sys/class/drm" / card
        drm.mkdir(parents=True)
        (drm / "device").symlink_to(device, target_is_directory=True)
        return device

    def test_intel_accepts_split_json_and_uses_busiest_engine(self):
        gpu = sample.IntelGpu.__new__(sample.IntelGpu)
        gpu.decoder = json.JSONDecoder()
        partial = gpu._parse_samples('[\n{"engines":{"Render/3D":{"busy":12.5},')
        self.assertEqual(gpu._parse_samples(partial + '"Video":{"busy":43.1}}},\n'), "")
        self.assertEqual(gpu.last_usage, 43.1)
