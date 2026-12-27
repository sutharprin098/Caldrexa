# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Launch the packaged desktop app and verify its local health endpoint."""
import subprocess
import time
import urllib.request


exe = r"D:\Caldrexa\dist\CaldrexaStudio.exe"
proc = subprocess.Popen([exe])
found = None
try:
    for _ in range(120):
        for port in range(8765, 8795):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=0.4) as response:
                    if response.status == 200:
                        found = port
                        break
            except Exception:
                pass
        if found is not None:
            break
        time.sleep(0.5)
    print(f"HEALTH_OK port={found}" if found is not None else "HEALTH_TIMEOUT")
finally:
    if proc.poll() is None:
        proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
raise SystemExit(0 if found is not None else 1)
