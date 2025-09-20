# health_monitor.py
import time
from collections import defaultdict


class HealthMonitor:

    def __init__(self):
        self.loop_status = defaultdict(
            lambda: {
                "last_run_start": 0,
                "last_success": 0,
                "error_count": 0,
                "is_running": False,
            })
        self.last_errors = defaultdict(list)
        self.max_errors_to_store = 5

    def loop_start(self, name: str):
        self.loop_status[name]["last_run_start"] = time.time()
        self.loop_status[name]["is_running"] = True

    def loop_success(self, name: str):
        self.loop_status[name]["last_success"] = time.time()
        self.loop_status[name]["is_running"] = False

    def loop_error(self, name: str, error_msg: str):
        self.loop_status[name]["error_count"] += 1
        self.loop_status[name]["is_running"] = False
        # Store the last few unique errors
        if error_msg not in self.last_errors[name]:
            self.last_errors[name].append(
                f"({time.strftime('%H:%M:%S')}) {error_msg}")
            if len(self.last_errors[name]) > self.max_errors_to_store:
                self.last_errors[name].pop(0)


# Global instance
monitor = HealthMonitor()
