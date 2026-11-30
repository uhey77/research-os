"""Opt-in real Docker tests: RESEARCH_OS_TEST_IMAGE must be an immutable local ID."""

import os
import tempfile
import time
import unittest
from pathlib import Path

from research_os.infrastructures.docker.docker_runner import DockerAdapter, docker


@unittest.skipUnless(os.environ.get("RESEARCH_OS_TEST_IMAGE"), "real Docker test is opt-in")
class DockerIntegrationTests(unittest.TestCase):
    def test_timeout_stops_descendants(self):
        with tempfile.TemporaryDirectory() as folder:
            workspace = Path(folder).resolve()
            for name in ("code", "inputs", "output"):
                (workspace / name).mkdir()
            (workspace / "inputs.json").write_text('{"files":[]}')
            policy = {"image": os.environ["RESEARCH_OS_TEST_IMAGE"], "memory": "128m", "cpus": 1}
            child = 'import time; from pathlib import Path; p=Path("/output/heartbeat");\nwhile True:\n p.write_text(str(time.time())); time.sleep(.1)'
            code = f'import subprocess,time; subprocess.Popen(["python","-c",{child!r}],start_new_session=True); time.sleep(60)'
            adapter = DockerAdapter(policy, "synthetic", time.time() + 9)
            process = adapter.spawn(
                {"entrypoint": {"argv": ["python", "-c", code]}}, {"key": "timeout"}, workspace
            )
            try:
                deadline = time.time() + 15
                while process.poll() is None and time.time() < deadline:
                    time.sleep(0.2)
                self.assertIsNotNone(process.poll())
                self.assertNotEqual(process.poll(), 0)
                heartbeat = workspace / "output/timeout/heartbeat"
                before = heartbeat.read_text()
                time.sleep(0.4)
                self.assertEqual(heartbeat.read_text(), before)
            finally:
                docker("rm", "-f", process.name)
